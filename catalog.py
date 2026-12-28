"""Find any mod on Nexus Mods through its public API (no account needed): links, search, files."""
from __future__ import annotations

import html
import re
from typing import NamedTuple

import requests

import nexus

# File categories in the order of a mod's Files tab; "REMOVED" files can't be downloaded any more.
CATEGORIES = ("MAIN", "UPDATE", "OPTIONAL", "MISCELLANEOUS", "OLD_VERSION", "ARCHIVED")
OLD = ("OLD_VERSION", "ARCHIVED")

LINK_RE = re.compile(
    r"(?:nxm://|nexusmods\.com/(?:games/)?)(?P<domain>[\w-]+)/(?:"
    r"mods/(?P<mod>\d+)(?:/files/(?P<file>\d+))?"
    r"|collections/(?P<slug>\w+)(?:/revisions/(?P<revision>\d+))?)",
    re.I,
)
FILE_RE = re.compile(r"[?&](?:file_id|show_file)=(\d+)")
SHORT_RE = re.compile(r"nexusmods\.com/mods/(\w+)", re.I)  # "share" link of a file, redirects to it
MARKUP_RE = re.compile(
    r"<[^>]*>|\[/?(?:b|i|u|s|url|img|size|color|font|center|left|right|list|\*|quote|code|spoiler|youtube|line"
    r"|heading|email)(?:=[^\]]*)?\]", re.I)

GAME_FIELDS = "id name domainName modCount"
MOD_FIELDS = f"""modId name version author summary adultContent downloads thumbnailUrl thumbnailBlurredUrl
    game {{ {GAME_FIELDS} }}"""


class Link(NamedTuple):
    kind: str  # "mod" or "collection"
    domain: str
    id: int | str  # mod id, or collection slug
    part: int | None  # file id of a mod link, revision of a collection link


def parse_link(text: str) -> Link | None:
    """The mod or collection a Nexus (or nxm://) link points to."""
    m = LINK_RE.search(text)
    if not m:
        return None
    if m["slug"]:
        return Link("collection", m["domain"].lower(), m["slug"], m["revision"] and int(m["revision"]))
    file = FILE_RE.search(text, m.end())
    file_id = m["file"] or (file and file[1])
    return Link("mod", m["domain"].lower(), int(m["mod"]), file_id and int(file_id))


def resolve_link(session: requests.Session, text: str) -> Link | None:
    """parse_link(), also following the short nexusmods.com/mods/<code> links when the site lets us."""
    link = parse_link(text)
    if link is None and (m := SHORT_RE.search(text)):
        r = session.head(f"https://www.nexusmods.com/mods/{m[1]}", allow_redirects=False, timeout=30)
        link = parse_link(r.headers.get("location", ""))
    return link


def looks_like_link(text: str) -> bool:
    return bool(re.search(r"://|\bnexusmods\.com\b", text, re.I))


def plain(text: str | None) -> str:
    """Nexus text without its BBCode/HTML, on one line."""
    return " ".join(html.unescape(MARKUP_RE.sub(" ", text or "")).split())


def games(session: requests.Session, text: str = "") -> list[dict]:
    """Games whose name contains `text` (2 characters at least), or the most downloaded ones."""
    query = f"""query($f: GamesSearchFilter) {{
        games(filter: $f, sort: [{{downloads: {{direction: DESC}}}}], count: 80) {{ nodes {{ {GAME_FIELDS} }} }}
    }}"""
    where = {"name": [{"value": text, "op": "WILDCARD"}]} if len(text) > 1 else {}
    return nexus.graphql(session, query, {"f": where})["games"]["nodes"]


def search(session: requests.Session, text: str, domain: str | None = None, adult: bool = False,
           offset: int = 0, count: int = 20) -> dict:
    """Mods whose name holds every word of `text`, most downloaded first (all mods if it is empty).

    Returns {"mods": [...], "total", "hidden"}: `hidden` adult mods are left out unless `adult`.
    """
    query = f"""query($shown: ModsFilter, $every: ModsFilter, $offset: Int, $count: Int) {{
        shown: mods(filter: $shown, sort: [{{downloads: {{direction: DESC}}}}], offset: $offset, count: $count) {{
            totalCount nodes {{ {MOD_FIELDS} }}
        }}
        every: mods(filter: $every, count: 0) {{ totalCount }}
    }}"""
    every: dict = {}
    words = re.sub(r"[*?\\]", " ", text).split()  # wildcards of the API, not of its users
    if words:
        every["name"] = [{"value": " ".join(words), "op": "WILDCARD"}]
    if domain:
        every["gameDomainName"] = [{"value": domain, "op": "EQUALS"}]
    shown = every if adult else {**every, "adultContent": [{"value": False, "op": "EQUALS"}]}
    data = nexus.graphql(session, query, {"shown": shown, "every": every, "offset": offset, "count": count})
    total = data["shown"]["totalCount"]
    return {"mods": data["shown"]["nodes"], "total": total, "hidden": data["every"]["totalCount"] - total}


def find_game(session: requests.Session, domain: str) -> dict:
    query = f"query($d: String) {{ game(domainName: $d) {{ {GAME_FIELDS} }} }}"
    game = nexus.graphql(session, query, {"d": domain})["game"]
    if not game:
        raise nexus.NotFound(f"Unknown game domain: {domain}")
    return game


def load_mod(session: requests.Session, game: str | int, mod_id: int) -> dict:
    """A mod with its "files" (newest first within each category) and the "requires" mods it lists.

    `game` is its domain name, or its number as those "requires" give it.
    """
    query = f"""query($mod: ID!, $game: ID!) {{
        mod(modId: $mod, gameId: $game) {{
            {MOD_FIELDS} status
            modRequirements {{ nexusRequirements {{ nodes {{
                modId gameId modName url externalRequirement notes
            }} }} }}
        }}
        modFiles(modId: $mod, gameId: $game) {{
            fileId name version category primary size sizeInBytes uri date description
            detectedFileExtension scannedV2
        }}
    }}"""
    number = game if str(game).isdigit() else nexus.game_id(session, game)
    data = nexus.graphql(session, query, {"mod": str(mod_id), "game": str(number)})
    mod = data["mod"]
    mod["files"] = sorted((f for f in data["modFiles"] if f["category"] in CATEGORIES),
                          key=lambda f: (CATEGORIES.index(f["category"]), -f["date"]))
    mod["requires"] = mod.pop("modRequirements")["nexusRequirements"]["nodes"]
    return mod


def default_files(mod: dict, file_id: int | None = None) -> list[dict]:
    """The file a link names, or the mod's main file: the one its author made primary, else the newest.

    Empty when that file is gone, or when the mod has no main file.
    """
    if file_id:
        return [f for f in mod["files"] if f["fileId"] == file_id]
    main = [f for f in mod["files"] if f["category"] == "MAIN"]
    return [f for f in main if f["primary"]][:1] or main[:1]


def withdrawn(session: requests.Session, domain: str, mod_id: int, file_id: int) -> bool:
    """Whether Nexus stopped offering a file (removed, or its mod was hidden or deleted)."""
    try:
        mod = load_mod(session, domain, mod_id)
    except nexus.NotFound:
        return True
    return mod["status"] != "published" or not default_files(mod, file_id)


def file_name(f: dict, mod_id: int) -> str:
    """Name of a mod's file once downloaded.

    Newer uploads only have a uuid on the server; they get the name Nexus gives the others
    (".zip" standing in for a type Nexus doesn't know: nexus.download corrects it).
    """
    if "/" not in f["uri"] and nexus.split_ext(f["uri"])[1]:
        return nexus.safe_name(f["uri"])
    version = re.sub(r"\W+", "-", f["version"] or "").strip("-")
    stem = "-".join(str(p) for p in (f["name"].strip(), mod_id, version, f["date"]) if p)
    return nexus.safe_name(f"{stem}.{f['detectedFileExtension'] or 'zip'}")


def as_collection(mod: dict, files: list[dict]) -> dict:
    """Some files of a mod in the shape of a collection.json, for download_mods.Job."""
    domain = mod["game"]["domainName"]
    entries = []
    for f in files:
        source = {"type": "nexus", "modId": mod["modId"], "fileId": f["fileId"],
                  "logicalFilename": f["name"], "fileName": file_name(f, mod["modId"])}
        if f["sizeInBytes"]:
            source["fileSize"] = int(f["sizeInBytes"])
        entries.append({"name": f["name"], "version": f["version"], "optional": False,
                        "domainName": domain, "source": source, "author": mod["author"]})
    info = {"name": mod["name"], "author": mod["author"], "domainName": domain, "gameName": mod["game"].get("name")}
    return {"info": info, "mods": entries}
