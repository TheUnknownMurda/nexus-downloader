"""Work with Vortex: find its folders and collections, and have it install archives and collections.

Vortex leaves a marker file in each folder it manages: __vortex_staging_folder (JSON with
the install's "instance" id and the "game") in mod staging folders, and
__vortex_downloads_folder (same "instance") at the root of the download folder. They are
looked for under %APPDATA%\\Vortex and under top-level "*Vortex*" folders of fixed drives.

It installs an archive given with --install-archive, and adds a collection given by its nxm:// link
with -d, whether it is already open or not.
"""
from __future__ import annotations

import glob
import json
import os
import re
import string
import subprocess
import threading
import time
from datetime import datetime, timezone

STAGING_MARKER = "__vortex_staging_folder"
DOWNLOADS_MARKER = "__vortex_downloads_folder"
# Nexus domain -> Vortex game id, where they differ.
GAME_IDS = {"skyrimspecialedition": "skyrimse", "newvegas": "falloutnv", "elderscrollsonline": "teso"}
START_TIMEOUT = 120  # seconds Vortex gets to start and open a game
INSTALL_TIMEOUT = 1800  # and to install a mod, questions to the user included
COLLECTION_TIMEOUT = 300  # and to add a collection, a small file, the user signing in included
# What its log tells: Vortex starts, is ready, and opens a game (or none).
LOG_RE = re.compile(rb'^(\S+Z) .*?\] (?:(Vortex Version)|(running checks \{"event":"startup")'
                    rb'|switched to no profile|changed game mode \{.*?"newMode":"([^"]+)")', re.M)

_install_lock = threading.Lock()


class OtherGame(RuntimeError):
    """Vortex is open on another game (`game`, None if none): it would install the mod for that one."""

    def __init__(self, game: str | None) -> None:
        super().__init__(f"Vortex has another game open: {game}")
        self.game = game


def _fixed_drives() -> list[str]:
    try:
        import ctypes
        kernel = ctypes.windll.kernel32
    except (ImportError, AttributeError):  # not on Windows
        return []
    mask = kernel.GetLogicalDrives()
    # Only fixed disks: probing an empty card reader or a dead network share stalls.
    return [f"{d}:\\" for i, d in enumerate(string.ascii_uppercase)
            if mask >> i & 1 and kernel.GetDriveTypeW(f"{d}:\\") == 3]


def _data() -> str:
    return os.path.join(os.environ.get("APPDATA", ""), "Vortex")


def _roots() -> list[str]:
    roots = [_data()]
    for drive in _fixed_drives():
        roots += glob.glob(os.path.join(drive, "*Vortex*"))
    return [r for r in roots if os.path.isdir(r)]


def _marked(root: str, marker: str, depth: int) -> list[str]:
    """Folders holding `marker`, from root down to `depth` levels (not descending into them)."""
    found, level = [], [root]
    for _ in range(depth + 1):
        below = []
        for d in level:
            if os.path.isfile(os.path.join(d, marker)):
                found.append(d)
                continue
            try:
                below += [e.path for e in os.scandir(d) if e.is_dir()]
            except OSError:
                pass
        level = below
    return found


def _marker(folder: str, marker: str) -> dict:
    try:
        with open(os.path.join(folder, marker), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def collection_id(path: str) -> tuple[str, int] | None:
    """Slug and revision of a collection.json: Vortex tells them in its folder's name, this program in the file's."""
    folder, name = os.path.split(path)
    m = re.match(r"collection_([a-z0-9]+)_(\d+)_", os.path.basename(folder))
    if not m and os.path.basename(folder) == "collections":
        m = re.fullmatch(r"(\w+)-(\d+)\.json", name)
    return (m[1], int(m[2])) if m else None


def find_collections() -> list[dict]:
    """Collections unpacked by Vortex, newest first.

    Each is {"name", "path" (its collection.json), "game", "instance", "slug", "revision"}.
    """
    found = []
    for root in _roots():
        for staging in _marked(root, STAGING_MARKER, depth=2):
            info = _marker(staging, STAGING_MARKER)
            for path in glob.glob(os.path.join(staging, "collection_*", "collection.json")):
                slug, revision = collection_id(path) or (None, None)
                try:
                    with open(path, encoding="utf-8") as f:
                        name = json.load(f)["info"]["name"]
                except (OSError, ValueError, KeyError):
                    continue
                found.append({
                    "name": name,
                    "path": path,
                    "game": info.get("game"),
                    "instance": info.get("instance"),
                    "slug": slug,
                    "revision": revision,
                })
    return sorted(found, key=lambda c: os.path.getmtime(c["path"]), reverse=True)


def downloads_folder(game: str, instance: str | None = None) -> str | None:
    """Vortex's download folder for a game (a Vortex game id or a Nexus domain), if found.

    With `instance`, only the download folder of that same Vortex install is accepted.
    """
    game = GAME_IDS.get(game, game)
    for root in _roots():
        for folder in _marked(root, DOWNLOADS_MARKER, depth=1):
            if instance is None or _marker(folder, DOWNLOADS_MARKER).get("instance") == instance:
                return os.path.join(folder, game)
    return None


def is_downloads_folder(folder: str) -> bool:
    """Whether a folder is one of Vortex's per-game download folders."""
    return os.path.exists(os.path.join(os.path.dirname(os.path.normpath(folder)), DOWNLOADS_MARKER))


# ---- installing through Vortex --------------------------------------------------------------


def find_exe() -> str | None:
    """Vortex.exe: the program opening nxm:// links, or the one in its usual folders."""
    paths = []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\nxm\shell\open\command") as key:
            paths = re.findall(r'"([^"]+\\Vortex\.exe)"', winreg.QueryValueEx(key, "")[0], re.I)
    except (ImportError, OSError):
        pass
    programs = os.environ.get("ProgramFiles", r"C:\Program Files")
    paths += [os.path.join(programs, d, "Vortex.exe") for d in ("Vortex", r"Black Tree Gaming Ltd\Vortex")]
    return next(filter(os.path.isfile, paths), None)


def manages(domain: str) -> bool:
    """Whether Vortex is installed and has a profile for a game (Nexus domain)."""
    game = GAME_IDS.get(domain, domain)
    return os.path.isdir(os.path.join(_data(), game, "profiles")) and find_exe() is not None


def takes_collection(path: str, folder: str, domain: str) -> bool:
    """Whether Vortex can install the collection of a collection.json, its mods being in a folder.

    It is told which collection by a link, and only looks for the mods in its own download folder.
    """
    return collection_id(path) is not None and is_downloads_folder(folder) and manages(domain)


def _launch(*args: str) -> None:
    exe = find_exe()
    if not exe:
        raise FileNotFoundError("Vortex.exe not found")
    subprocess.Popen([exe, *args], cwd=os.path.dirname(exe))


def show() -> None:
    """Start Vortex, or bring its window to the front."""
    _launch()


def _running() -> bool:
    found = subprocess.run(["tasklist", "/NH", "/FI", "IMAGENAME eq Vortex.exe"], capture_output=True,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return b"vortex.exe" in found.lower()


def _last_run() -> tuple[str | None, bytes, bytes, bytes]:
    """The game Vortex opened last, when it did, was last started, and last ready (ISO dates), from its log."""
    game, opened, started, ready = None, b"", b"", b""
    for name in ("vortex1.log", "vortex.log"):  # the previous one first: it moves on every 10 MB
        try:
            with open(os.path.join(_data(), name), "rb") as f:
                lines = LOG_RE.findall(f.read())
        except OSError:
            continue
        for when, start, checks, mode in lines:
            if start:
                started = when
            elif checks:
                ready = when
            else:
                game, opened = mode.decode() or None, when
    return game, opened, started, ready


def open_game(domain: str, stop: threading.Event | None = None) -> None:
    """Bring Vortex to the front, on a game (Nexus domain); OtherGame if it was already open on another."""
    game, since, switch = GAME_IDS.get(domain, domain), b"", False
    if _running():
        _launch()
    else:
        since = datetime.now(timezone.utc).isoformat(timespec="milliseconds").encode()
        switch = _last_run()[0] not in (game, None)
        _launch(*(("--game", game) if switch else ()))
    begin, quiet = time.monotonic(), 0
    while True:
        current, opened, started, ready = _last_run()
        if ready > started >= since:
            if opened > started:
                break
            quiet += 1
            if quiet > 20:  # it opened no game, or was on the one asked for already
                current = game if switch else None
                break
        if time.monotonic() - begin > START_TIMEOUT:
            raise TimeoutError("Vortex did not start")
        if (stop or threading.Event()).wait(1):
            raise InterruptedError
    if current != game:
        raise OtherGame(current)


def install(archive: str, domain: str, stop: threading.Event) -> str:
    """Have Vortex add an archive to its downloads and install it, for a game it manages.

    Returns the outcome once Vortex is done, which may take answers from the user in its window:
    "success", "canceled" or "failed"; "" if `stop` was set or nothing happened for a long time.
    Raises OtherGame when it is open on another game. The archive stays where it was if Vortex
    doesn't take it.
    """
    with _install_lock:  # one at a time: Vortex may have to start first
        open_game(domain, stop)
        position = _log_size()
        _hand_over(os.path.abspath(archive), stop)
    # Vortex names the install after the archive.
    name = json.dumps(os.path.splitext(os.path.basename(archive))[0].strip(), ensure_ascii=False)
    return _outcome(re.escape(name.encode()), position, INSTALL_TIMEOUT, stop)


def install_collection(slug: str, revision: int, domain: str, stop: threading.Event) -> str:
    """Have Vortex add a collection, for a game it manages; it then offers to install its mods.

    It takes them from its download folder when they are there. Returns the outcome of adding the
    collection, as install() does, or "present" if Vortex has this revision already: given again,
    it would be listed twice. Raises OtherGame when Vortex is open on another game.
    """
    with _install_lock:
        open_game(domain, stop)
        if any((c["slug"], c["revision"]) == (slug, revision) for c in find_collections()):
            return "present"
        position = _log_size()
        _launch("-d", f"nxm://{domain}/collections/{slug}/revisions/{revision}")
    return _outcome(rb'"collection_%s_%d_[^"]*"' % (slug.encode(), revision), position, COLLECTION_TIMEOUT, stop,
                    failure=rb"\] (?:Failed to (?:download|add) collection|Log-in failed)")


def _outcome(name: bytes, position: int, timeout: float, stop: threading.Event, failure: bytes = rb"(?!)") -> str:
    """How the install of `name` ended (a regular expression, like `failure`), from what the log says after `position`."""
    done = re.compile(rb'finish mod install \{"id":' + name + rb',"outcome":"(\w+)"|' + failure)
    deadline = time.monotonic() + timeout
    while not stop.wait(1) and time.monotonic() < deadline:
        if _log_size() < position:  # it moved on to a new file
            position = 0
        with open(_log_path(), "rb") as f:
            f.seek(position)
            if found := done.search(f.read()):
                return (found[1] or b"failed").decode()
    return ""


def _log_path() -> str:
    return os.path.join(_data(), "vortex.log")


def _log_size() -> int:
    try:
        return os.path.getsize(_log_path())
    except OSError:
        return 0


def _hand_over(archive: str, stop: threading.Event) -> None:
    folder, name = os.path.split(archive)
    if not is_downloads_folder(folder):
        _launch("--install-archive", archive)
        return
    # Vortex imports by copying. Given a file of its own download folder, it would offer to
    # "replace" it: delete it, then find nothing to copy. So the file steps out first.
    aside = os.path.join(folder + ".partial", name)
    size = os.path.getsize(archive)
    os.makedirs(os.path.dirname(aside), exist_ok=True)
    os.replace(archive, aside)
    try:
        stop.wait(1.5)  # Vortex takes a second to notice that the file is gone
        _launch("--install-archive", aside)
        deadline = time.monotonic() + 60 + size / 20e6
        while not (os.path.exists(archive) and os.path.getsize(archive) == size):
            if time.monotonic() > deadline or stop.wait(0.5):
                raise TimeoutError("Vortex did not take the archive")
    finally:
        _put_back(aside, archive)


def _put_back(aside: str, archive: str) -> None:
    """End of an install: drop the file Vortex copied, or return it to the folder if it didn't."""
    for _ in range(60):  # Vortex may still be reading it
        try:
            if os.path.exists(archive) and os.path.getsize(archive) == os.path.getsize(aside):
                os.remove(aside)
            else:
                os.replace(aside, archive)
            os.rmdir(os.path.dirname(aside))
        except PermissionError:
            time.sleep(1)
            continue
        except OSError:  # other files are in there
            pass
        return


def recover() -> None:
    """Return to Vortex's folders the archives an interrupted install() left aside."""
    for root in _roots():
        for folder in _marked(root, DOWNLOADS_MARKER, depth=1):
            for aside in glob.glob(os.path.join(glob.escape(folder), "*.partial", "*")):
                if not aside.endswith(".part"):
                    game = os.path.dirname(aside).removesuffix(".partial")
                    _put_back(aside, os.path.join(game, os.path.basename(aside)))
