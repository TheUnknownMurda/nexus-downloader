#!/usr/bin/env python3
"""
Build collection.json from the public Nexus Mods GraphQL API (no API key needed).

Usage:
    python fetch_collection.py --collection-slug qdurkx                # latest revision
    python fetch_collection.py --collection-slug qdurkx --revision 120
    python fetch_collection.py --manual  # where Vortex keeps the full collection.json

The API exposes no MD5 hashes, so download_mods.py can only check sizes against this
file. The collection.json Vortex saves (see --manual) has them: prefer it when you can.
"""
import argparse
import json
import os
import sys

import nexus

REVISION_FIELDS = """
    revisionNumber
    collection { name user { name } game { domainName } }
    modFiles {
        fileId optional updatePolicy version
        file { modId name version sizeInBytes uri mod { name author } }
    }
    externalResources { name author version optional resourceType resourceUrl }
"""


def fetch_collection(slug: str, revision: int | None, domain_name: str, api_key: str | None = None) -> dict:
    """Fetch a collection revision and shape it like Vortex's collection.json."""
    session = nexus.make_session()
    if revision is None:
        query = f"""query($slug: String!, $domain: String) {{
            collection(slug: $slug, domainName: $domain, viewAdultContent: true) {{
                latestPublishedRevision {{ {REVISION_FIELDS} }}
            }}
        }}"""
        data = nexus.graphql(session, query, {"slug": slug, "domain": domain_name}, api_key)
        rev = (data["collection"] or {}).get("latestPublishedRevision")
    else:
        query = f"""query($slug: String!, $rev: Int, $domain: String) {{
            collectionRevision(slug: $slug, revision: $rev, domainName: $domain, viewAdultContent: true) {{
                {REVISION_FIELDS}
            }}
        }}"""
        rev = nexus.graphql(session, query, {"slug": slug, "rev": revision, "domain": domain_name}, api_key)[
            "collectionRevision"
        ]
    if not rev:
        raise RuntimeError(f"collection {slug!r} (revision {revision or 'latest'}) not found")

    info = rev["collection"]
    domain = info["game"]["domainName"]
    mods = []
    for mf in rev["modFiles"]:
        f = mf["file"]
        if not f:
            print(f"Warning: file {mf['fileId']} is no longer on Nexus, skipped")
            continue
        source = {
            "type": "nexus",
            "modId": f["modId"],
            "fileId": mf["fileId"],
            "logicalFilename": f["name"],
            "updatePolicy": mf["updatePolicy"],
        }
        if f.get("sizeInBytes"):
            source["fileSize"] = int(f["sizeInBytes"])
        if os.path.splitext(f.get("uri") or "")[1].lower() in nexus.ARCHIVE_EXTS:
            source["fileName"] = f["uri"]
        mod = f.get("mod") or {}
        mods.append({
            "name": mod.get("name") or f["name"],
            "version": mf.get("version") or f.get("version"),
            "optional": mf["optional"],
            "domainName": domain,
            "source": source,
            "author": mod.get("author"),
        })
    for r in rev["externalResources"]:  # hosted by other sites, or shipped inside the collection's own archive
        # A "direct" link is left to the user like a "browse" one: more often than not it leads to a web page, and
        # the API gives no MD5 to notice it.
        source = {"type": "browse" if r["resourceType"] == "direct" else r["resourceType"]}
        if url := r["resourceUrl"]:
            source["url"] = url if "://" in url else f"https://{url}"
            name = nexus.url_file_name(source["url"])
            if os.path.splitext(name)[1].lower() in nexus.ARCHIVE_EXTS:
                source["fileName"] = name
        mods.append({
            "name": r["name"],
            "version": r["version"],
            "optional": r["optional"],
            "domainName": domain,
            "source": source,
            "author": r["author"],
        })

    return {
        "info": {
            "author": (info.get("user") or {}).get("name", ""),
            "authorUrl": "",
            "name": info["name"],
            "description": "",
            "installInstructions": "",
            "domainName": domain,
            "gameVersions": [],
            "revision": rev["revisionNumber"],
        },
        "mods": mods,
    }


def show_manual_instructions():
    """Where Vortex keeps the full collection.json (with MD5s) once a collection is added."""
    print(r"""
Vortex saves the full collection.json (with MD5 hashes) as soon as you add a collection,
free account or not:

1. On the collection page click "Add to Vortex" (or open it from Vortex's Collections tab).
2. Vortex downloads collection_<slug>_<revision>_<date>.7z into its download folder and
   unpacks it into the staging folder, by default:
     %APPDATA%\Vortex\<game>\mods\collection_<slug>_<revision>_<date>\collection.json
   (<game> is Vortex's id for the game, e.g. skyrimse.)
3. Give that folder to download_mods.py (globs work):
     python download_mods.py --collection "%APPDATA%\Vortex\skyrimse\mods\collection_qdurkx_120_*" ^
         --dest "%APPDATA%\Vortex\downloads\skyrimse"

Without Vortex, build one from the public API (sizes only, no MD5s):
     python fetch_collection.py --collection-slug qdurkx
""")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--collection-slug", help="slug from the collection URL (.../collections/<slug>)")
    ap.add_argument("--revision", type=int, help="revision number (default: latest published)")
    ap.add_argument("--api-key", default=os.environ.get("NEXUS_API_KEY"), help="optional Nexus API key")
    ap.add_argument("--domain-name", default="skyrimspecialedition", help="game domain name")
    ap.add_argument("--output", default="collection.json", help="output file path")
    ap.add_argument("--manual", action="store_true", help="show where Vortex keeps collection.json")
    args = ap.parse_args()

    if args.manual:
        show_manual_instructions()
        return 0

    if not args.collection_slug:
        print("Error: --collection-slug is required unless using --manual")
        ap.print_help()
        return 1

    try:
        print(f"Fetching collection {args.collection_slug} revision {args.revision or 'latest'}...")
        collection = fetch_collection(args.collection_slug, args.revision, args.domain_name, args.api_key)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(collection, f, indent=2, ensure_ascii=False)
        size = sum(m["source"].get("fileSize", 0) for m in collection["mods"])
        print(f"Saved {collection['info']['name']} (revision {collection['info']['revision']}) to {args.output}")
        print(f"Number of mods: {len(collection['mods'])} ({size / 1e9:.2f} GB)")
        return 0
    except Exception as e:
        print(f"Error: {e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
