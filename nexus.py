"""Shared Nexus Mods helpers: sessions, cookies, download links and verified downloads."""
from __future__ import annotations

import functools
import hashlib
import os
import re
import ssl
import threading
from typing import Callable
from urllib.parse import unquote, urlparse

import certifi
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

APP_NAME, APP_VERSION = "nexus-downloader", "1.0.4"
GRAPHQL_URL = "https://api.nexusmods.com/v2/graphql"
GAME_IDS = {"stardewvalley": 1303, "skyrimspecialedition": 1704}
UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
ARCHIVE_EXTS = {".7z", ".zip", ".rar"}
FILE_MAGIC = {b"7z\xbc\xaf\x27\x1c": ".7z", b"PK\x03\x04": ".zip", b"Rar!\x1a\x07": ".rar", b"MZ": ".exe"}
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
EXT_RE = re.compile(r"\.(7z|[a-z][a-z0-9]{1,6})", re.I)

_rename_lock = threading.Lock()


class Cancelled(Exception):
    """Raised inside a download when the caller asked to stop."""


class NotFound(RuntimeError):
    """The game, mod or collection asked for is not on Nexus (or is hidden)."""


class Refused(RuntimeError):
    """Nexus gave no download link: signed out, session expired, or file withdrawn."""


class PremiumRequired(Refused):
    """The API only hands out download links to Premium accounts."""


@functools.lru_cache(maxsize=1)  # loading the certificates takes a noticeable fraction of a second
def _ssl_context() -> ssl.SSLContext:
    """Trusts the OS certificate store as well as certifi, so HTTPS scanning by an antivirus
    (e.g. Avast Web Shield) or a corporate proxy doesn't fail certificate verification."""
    ctx = ssl.create_default_context()  # on Windows this loads the system store
    ctx.load_verify_locations(certifi.where())
    return ctx


class _Adapter(HTTPAdapter):
    def init_poolmanager(self, *args, **kwargs):
        kwargs.setdefault("ssl_context", _ssl_context())
        return super().init_poolmanager(*args, **kwargs)

    def proxy_manager_for(self, proxy, **kwargs):
        kwargs.setdefault("ssl_context", _ssl_context())
        return super().proxy_manager_for(proxy, **kwargs)


def make_session(cookies: dict[str, str] | None = None, pool: int = 8, retries: int = 5) -> requests.Session:
    """Pooled session retrying connection errors, 429 and 5xx with backoff (honours Retry-After)."""
    retry = Retry(
        total=retries,
        backoff_factor=2,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=None,
        respect_retry_after_header=True,
        raise_on_status=False,
    )
    adapter = _Adapter(max_retries=retry, pool_connections=pool, pool_maxsize=pool)
    s = requests.Session()
    s.mount("https://", adapter)
    s.mount("http://", adapter)
    s.headers.update({"User-Agent": UA, "accept-language": "en"})
    for name, value in (cookies or {}).items():
        # Cloudflare's own cookies belong to the browser that earned them: not reused.
        if name in ("cf_clearance", "__cf_bm", "__cflb"):
            continue
        # Scoped to nexusmods.com so the session never leaks to the CDN hosts.
        s.cookies.set(name, value, domain=".nexusmods.com")
    return s


def load_cookies(txt_path: str = "cookies.txt") -> dict[str, str]:
    """Cookies from cookies.txt if present, else from cookies.py."""
    if os.path.isfile(txt_path):
        with open(txt_path, encoding="utf-8-sig") as f:
            return parse_cookies(f.read())
    try:
        from cookies import cookies
    except ImportError:
        return {}
    return dict(cookies)


def save_cookies(cookies: dict[str, str], txt_path: str = "cookies.txt") -> None:
    with open(txt_path, "w", encoding="utf-8") as f:
        f.write("; ".join(f"{name}={value}" for name, value in cookies.items()) + "\n")


def parse_cookies(text: str) -> dict[str, str]:
    """Accepts a Cookie header, a Netscape cookies.txt, or a whole "Copy as cURL/PowerShell"."""
    lines = [ln.split("\t") for ln in text.splitlines()
             if ln.count("\t") >= 6 and (not ln.startswith("#") or ln.startswith("#HttpOnly_"))]
    if lines:  # Netscape format: domain, flag, path, secure, expiry, name, value
        return {f[5]: f[6].strip() for f in lines if "nexusmods" in f[0]}
    ps = re.findall(r'System\.Net\.Cookie\("([^"]+)",\s*"([^"]*)"', text)
    if ps:
        return dict(ps)
    if '^"' in text:  # cURL (cmd): ^ escapes the next character
        text = re.sub(r"\^(.)", r"\1", text, flags=re.S)
    m = re.search(r"""(?:^|\s)(?:-b|--cookie)\s+(['"])(.*?)\1""", text, re.S) or re.search(
        r"""-H\s+(['"])cookie:\s*(.*?)\1""", text, re.S | re.I
    )
    raw = m.group(2) if m else re.sub(r"^\s*cookie:\s*", "", text, flags=re.I)
    pairs = (part.strip().partition("=") for part in raw.split(";"))
    return {k.strip(): v.strip() for k, sep, v in pairs if sep and k.strip()}


def graphql(session: requests.Session, query: str, variables: dict | None = None,
            api_key: str | None = None) -> dict:
    headers = {"apikey": api_key} if api_key else {}
    r = session.post(GRAPHQL_URL, json={"query": query, "variables": variables or {}},
                     headers=headers, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"GraphQL -> {r.status_code}: {r.text[:200]}")
    data = r.json()
    if errors := data.get("errors"):
        missing = any(str(e.get("extensions", {}).get("code")).endswith("NOT_FOUND") for e in errors)
        text = "; ".join(str(e.get("message")) for e in errors)
        raise NotFound(text) if missing else RuntimeError(f"GraphQL errors: {text}")
    return data["data"]


def game_id(session: requests.Session, domain: str) -> int:
    """Numeric game id for a domain name, looked up on the API for games not in GAME_IDS."""
    if domain not in GAME_IDS:
        game = graphql(session, "query($d: String) { game(domainName: $d) { id } }", {"d": domain})["game"]
        if not game:
            raise NotFound(f"Unknown game domain: {domain}")
        GAME_IDS[domain] = int(game["id"])
    return GAME_IDS[domain]


def website_download_url(session: requests.Session, domain: str, mod_id: int, file_id: int) -> str:
    """CDN link the website's "Manual download" button asks for; needs logged-in cookies."""
    headers = {
        "referer": f"https://www.nexusmods.com/{domain}/mods/{mod_id}?tab=files&file_id={file_id}",
        "origin": "https://www.nexusmods.com",
        "x-requested-with": "XMLHttpRequest",
        "content-type": "application/x-www-form-urlencoded; charset=UTF-8",
    }
    data = {"fid": str(file_id), "game_id": str(game_id(session, domain))}
    r = session.post(
        "https://www.nexusmods.com/Core/Libs/Common/Managers/Downloads?GenerateDownloadUrl",
        headers=headers,
        data=data,
        timeout=30,
    )
    if r.status_code in (401, 403):
        raise Refused(f"GenerateDownloadUrl -> {r.status_code}: {r.text[:200]}")
    if r.status_code != 200:
        raise RuntimeError(f"GenerateDownloadUrl -> {r.status_code}: {r.text[:200]}")
    try:
        answer = r.json()
    except ValueError:
        answer = None
    url = answer.get("url") if isinstance(answer, dict) else None
    if not url:  # a signed-out visitor gets 200 and an empty list
        raise Refused(f"GenerateDownloadUrl gave no url (session expired?): {r.text[:200]}")
    return url


def api_download_url(session: requests.Session, api_key: str, domain: str, mod_id: int,
                     file_id: int) -> str:
    """CDN link from the official API; only Premium accounts get one this way."""
    r = session.get(
        f"https://api.nexusmods.com/v1/games/{domain}/mods/{mod_id}/files/{file_id}/download_link.json",
        headers={"apikey": api_key, "Application-Name": APP_NAME, "Application-Version": APP_VERSION},
        timeout=30,
    )
    if r.status_code == 403:
        raise PremiumRequired(f"download_link -> 403: {r.text[:200]}")
    if r.status_code != 200:
        raise RuntimeError(f"download_link -> {r.status_code}: {r.text[:200]}")
    return r.json()[0]["URI"]


def safe_name(name: str) -> str:
    """Make a file name valid on Windows."""
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip().rstrip(".")
    return name or "download"


def keyed_name(name: str, key: str) -> str:
    """Name a file gets when another one already has `name`."""
    stem, ext = split_ext(name)
    return f"{stem} ({key}){ext}"


def url_file_name(url: str) -> str:
    name = unquote(os.path.basename(urlparse(url).path))
    return safe_name(name) if name else ""


def md5_file(path: str) -> str:
    h = hashlib.md5()
    _hash_into(h, path)
    return h.hexdigest()


def part_path(dest_dir: str, key: str) -> str:
    """Where download() keeps the unfinished file `key` of dest_dir."""
    return os.path.join(os.path.normpath(dest_dir) + ".partial", f"{key}.part")


def _hash_into(h, path: str) -> None:
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)


def split_ext(name: str) -> tuple[str, str]:
    """os.path.splitext(), not fooled by the version in "Mod 1.2"."""
    stem, ext = os.path.splitext(name)
    return (stem, ext) if EXT_RE.fullmatch(ext) else (name, "")


def _final_name(url: str, part: str, fallback: str | None) -> str:
    name = url_file_name(url)
    stem, ext = split_ext(name)
    if ext and not UUID_RE.match(stem):
        return name
    # Newer uploads sit on the CDN under a bare uuid: use the fallback's name, and trust the
    # content rather than that name about the kind of archive.
    stem, ext = split_ext(fallback or name)
    if not ext or ext.lower() in ARCHIVE_EXTS:
        with open(part, "rb") as f:
            head = f.read(8)
        ext = next((e for magic, e in FILE_MAGIC.items() if head.startswith(magic)), ext)
    return safe_name(stem + ext)


def download(
    session: requests.Session,
    url: str,
    dest_dir: str,
    key: str,
    md5: str | None = None,
    size: int | None = None,
    fallback_name: str | None = None,
    stop: threading.Event | None = None,
    progress: Callable[[int], None] | None = None,
) -> tuple[str, str]:
    """Stream url into dest_dir, check size/md5 when given, return (path, md5).

    Data goes to <dest_dir>.partial/<key>.part first, so anything watching dest_dir (Vortex)
    only ever sees finished files, and an interrupted download resumes where it stopped.
    fallback_name (with its extension) names a file whose URL holds only a uuid.
    progress(bytes on disk so far) is called after each chunk.
    """
    part = part_path(dest_dir, key)
    os.makedirs(os.path.dirname(part), exist_ok=True)
    have = os.path.getsize(part) if os.path.exists(part) else 0
    if size and have > size:
        have = 0
    h = hashlib.md5()
    if have:
        _hash_into(h, part)
    headers = {"Range": f"bytes={have}-"} if have else {}
    with session.get(url, stream=True, timeout=(30, 120), headers=headers) as r:
        if not (have and r.status_code == 416):  # 416: the .part already holds everything
            r.raise_for_status()
            if r.status_code != 206:  # Range missing or ignored: start over
                have, h = 0, hashlib.md5()
            with open(part, "ab" if have else "wb") as f:
                for chunk in r.iter_content(1 << 18):
                    if stop is not None and stop.is_set():
                        raise Cancelled()
                    f.write(chunk)
                    h.update(chunk)
                    have += len(chunk)
                    if progress is not None:
                        progress(have)
    got = os.path.getsize(part)
    if size and got < size:
        raise IOError(f"incomplete download: {got}/{size} bytes")  # .part kept for resuming
    digest = h.hexdigest()
    if (size and got != size) or (md5 and digest != md5):
        os.remove(part)
        raise IOError(f"corrupt download: {got} bytes md5 {digest}, expected {size} bytes md5 {md5}")
    name = _final_name(url, part, fallback_name)
    with _rename_lock:
        path = os.path.join(dest_dir, name)
        if os.path.exists(path):  # never clobber a different file that has the same name
            path = os.path.join(dest_dir, keyed_name(name, key))
        os.replace(part, path)
    return path, digest
