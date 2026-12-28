#!/usr/bin/env python3
"""Download any Nexus mod, or every archive of a collection (collection.json), into a folder.

Usage:
    python download_mods.py --mod https://www.nexusmods.com/stardewvalley/mods/2400
    python download_mods.py --collection collection.json --dest downloaded_mods
    python download_mods.py --check ...   # only report what is already there

--mod takes the page of any mod of any game (its main file is picked) or of one of its files.

--collection also takes the folder holding collection.json (globs allowed), e.g. the one
Vortex unpacks into its staging folder when you add a collection:
    "%APPDATA%/Vortex/skyrimse/mods/collection_qdurkx_120_*"

Archives already in --dest are recognised by size + md5 whatever their name and skipped,
so pointing --dest at Vortex's download folder for the game (default:
"%APPDATA%/Vortex/downloads/skyrimse") lets Vortex install the collection from them.

The same engine drives the graphical front end (nexus_downloader.pyw) through the Job class.
"""
from __future__ import annotations

import argparse
import functools
import glob
import itertools
import json
import os
import queue
import sys
import threading
import time
from concurrent.futures import FIRST_COMPLETED, Future, wait

import catalog
import config
import nexus
import vortex

CACHE_FILE = ".hash_cache.json"
MISSING_FILE = "missing_mods.txt"
ATTEMPTS = 3

_cache_lock = threading.Lock()
_files_lock = threading.Lock()
_files: dict[str, threading.Lock] = {}  # unfinished file -> held by the thread downloading it
_finished: dict[str, tuple[str, str]] = {}  # unfinished file -> the (path, md5) it became


def expand(path: str) -> str:
    path = os.path.expanduser(os.path.expandvars(path))
    matches = sorted(glob.glob(path)) if glob.has_magic(path) else []
    return matches[-1] if matches else path


def load_collection(path: str) -> dict:
    path = expand(path)
    if os.path.isdir(path):
        path = os.path.join(path, "collection.json")
    with open(path, encoding="utf-8") as f:
        collection = json.load(f)
    for mod in collection["mods"]:
        mod.setdefault("domainName", collection["info"]["domainName"])
    return collection


def collect_mods(links: list[str]) -> dict:
    """The file each Nexus mod link names (else the mod's main file), as one collection."""
    session = nexus.make_session()
    parts = []
    for text in links:
        link = catalog.resolve_link(session, text)
        if not link or link.kind != "mod":
            raise ValueError(f"not the link of a Nexus mod: {text}")
        mod = catalog.load_mod(session, link.domain, link.id)
        files = catalog.default_files(mod, link.part)
        if not files:
            raise ValueError(f"{mod['name']}: " + ("this file is no longer on Nexus" if link.part else
                                                   "no main file, use the link of one of its files"))
        parts.append(catalog.as_collection(mod, files))
    name = parts[0]["info"]["name"] if len(parts) == 1 else f"{len(parts)} mods"
    return {"info": {**parts[0]["info"], "name": name}, "mods": [m for p in parts for m in p["mods"]]}


def size_of(mod: dict) -> int:
    return mod["source"].get("fileSize") or 0


def fetchable(mod: dict) -> bool:
    """Whether this program can download a mod: its site may want a visit, or it ships inside the collection's archive."""
    return mod["source"].get("type") not in ("browse", "manual", "bundle")


def gb(n: int) -> str:
    return f"{n / 1e9:.2f} GB"


def mod_url(mod: dict) -> str:
    src = mod["source"]
    if "modId" not in src:
        return src.get("url", "")
    return f"https://www.nexusmods.com/{mod['domainName']}/mods/{src['modId']}?tab=files&file_id={src['fileId']}"


def cache_key(path: str, st: os.stat_result) -> str:
    return f"{os.path.abspath(path)}|{st.st_size}|{st.st_mtime_ns}"


def load_cache() -> dict[str, str]:
    try:
        with open(CACHE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_cache(new: dict[str, str]) -> None:
    """Add md5s to the cache file, dropping those of files that changed or went away since."""
    def unchanged(key: str) -> bool:
        path = key.rsplit("|", 2)[0]
        try:
            return cache_key(path, os.stat(path)) == key
        except OSError:
            return False

    with _cache_lock:  # read again first: several jobs may finish at the same time
        kept = {k: v for k, v in load_cache().items() if unchanged(k)}
        with open(CACHE_FILE + ".tmp", "w", encoding="utf-8") as f:
            json.dump({**kept, **new}, f)
        os.replace(CACHE_FILE + ".tmp", CACHE_FILE)


def index_dest(dest: str, sizes: set[int], cache: dict[str, str], stop: threading.Event) -> dict[str, str]:
    """md5 -> name of each file in dest whose size is one we want (md5s cached by path/size/mtime)."""
    found = {}
    if not sizes:
        return found
    old = load_cache()
    for entry in os.scandir(dest):
        if stop.is_set():
            break
        if not entry.is_file():
            continue
        st = entry.stat()
        if st.st_size not in sizes:
            continue
        key = cache_key(entry.path, st)
        cache[key] = old.get(key) or nexus.md5_file(entry.path)
        found[cache[key]] = entry.name
    return found


def file_key(mod: dict) -> str:
    """Identifies an unfinished download (file ids are only unique within a game)."""
    src = mod["source"]
    if src.get("fileId"):
        return f"{mod['domainName']}-{src['fileId']}"
    return src.get("md5") or nexus.safe_name(mod["name"])


def fallback_name(mod: dict) -> str:
    """Name a download gets when its URL holds none: newer uploads sit on a bare uuid."""
    src = mod["source"]
    if src.get("fileName"):
        return src["fileName"]
    parts = (src.get("logicalFilename") or mod["name"], src.get("modId"), mod.get("version"))
    return nexus.safe_name("-".join(str(p) for p in parts if p)) + ".zip"  # nexus.download corrects the type


def find_present(mod: dict, by_md5: dict[str, str], dest: str) -> str | None:
    """Path of a mod's archive in dest, if it is there."""
    src = mod["source"]
    if src.get("md5"):
        name = by_md5.get(src["md5"])
        return name and os.path.join(dest, name)
    # No md5 (single mods, fetch_collection.py output, hand-made add-ons): look for the name the download got.
    stem, ext = nexus.split_ext(fallback_name(mod))
    kinds = nexus.FILE_MAGIC.values() if ext.lower() in nexus.ARCHIVE_EXTS else [ext]
    size = size_of(mod)  # 0 when the API gave no size: the name alone has to do
    for name in (stem + kind for kind in kinds):
        for path in (os.path.join(dest, name), os.path.join(dest, nexus.keyed_name(name, file_key(mod)))):
            if os.path.isfile(path) and (not size or os.path.getsize(path) == size):
                return path
    return None


def partial_size(mod: dict, dest: str) -> int:
    """Bytes of a mod's archive that an earlier, unfinished download left."""
    try:
        return os.path.getsize(nexus.part_path(dest, file_key(mod)))
    except OSError:
        return 0


def discard(mods: list[dict], dest: str) -> None:
    """Delete the unfinished files of downloads that won't be resumed."""
    for mod in mods:
        try:
            os.remove(nexus.part_path(dest, file_key(mod)))
        except OSError:
            pass
    _drop_partial_folder(dest)


def _drop_partial_folder(dest: str) -> None:
    try:
        os.rmdir(os.path.dirname(nexus.part_path(dest, "")))  # only goes away once empty
    except OSError:
        pass


class Pool:
    """Download threads shared by every job: lower priority numbers first, then first come, first served."""

    def __init__(self, workers: int) -> None:
        self._tasks: queue.PriorityQueue = queue.PriorityQueue()
        self._order = itertools.count()
        self._workers = 0
        self.resize(workers)

    def resize(self, workers: int) -> None:
        """Change the number of threads; those in excess end after the file they are on."""
        for _ in range(self._workers, workers):
            threading.Thread(target=self._work, daemon=True).start()
        for _ in range(workers, self._workers):
            self._tasks.put((-1, next(self._order), None, None, ()))
        self._workers = workers

    def submit(self, priority: int, fn, *args) -> Future:
        fut: Future = Future()
        self._tasks.put((priority, next(self._order), fut, fn, args))
        return fut

    def _work(self) -> None:
        while True:
            _, _, fut, fn, args = self._tasks.get()
            if fut is None:
                return
            if not fut.set_running_or_notify_cancel():
                continue
            try:
                result = fn(*args)
            except BaseException as e:
                fut.set_exception(e)
            else:
                fut.set_result(result)


class Tally:
    """Outcomes shared by a job's threads; trips `stop` when going on is pointless.

    `gave_up` then says why: "refused" (Nexus gives no links: session expired?) or "failing".
    """

    def __init__(self, stop: threading.Event, files: int) -> None:
        self.stop = stop
        self.ok = self.failed = self.refusals = 0
        self.gave_up = ""
        self._limit = min(3, files)
        self._lock = threading.Lock()

    def success(self) -> None:
        with self._lock:
            self.ok += 1
            self.refusals = 0

    def failure(self, error: Exception) -> None:
        if isinstance(error, nexus.NotFound):
            return  # that file is gone, which says nothing about the others
        with self._lock:
            self.failed += 1
            if isinstance(error, nexus.Refused):
                self.refusals += 1
            if isinstance(error, nexus.PremiumRequired) or self.refusals >= self._limit:
                self.gave_up = "refused"
            elif not self.ok and self.failed >= 3:
                self.gave_up = self.gave_up or "failing"
            if self.gave_up:
                self.stop.set()


def ask_link(get_link, mod: dict) -> str:
    """The CDN link of a mod's file; NotFound rather than Refused when the file is gone from Nexus."""
    src = mod["source"]
    if src.get("url"):
        return src["url"]
    where = mod["domainName"], src["modId"], src["fileId"]
    try:
        return get_link(*where)
    except nexus.PremiumRequired:
        raise
    except nexus.Refused:
        try:
            gone = catalog.withdrawn(nexus.make_session(), *where)
        except Exception:
            gone = False
        if gone:
            raise nexus.NotFound("file withdrawn from Nexus") from None
        raise


def fetch(mod: dict, get_link, session, dest: str, tally: Tally, on_event) -> tuple[str, str]:
    """(path, md5) of a mod's archive once downloaded; waits for it when another job is already on it."""
    part = os.path.normcase(os.path.abspath(nexus.part_path(dest, file_key(mod))))
    with _files_lock:
        lock = _files.setdefault(part, threading.Lock())
    while not lock.acquire(timeout=0.5):
        if tally.stop.is_set():
            raise nexus.Cancelled()
    try:
        path, md5 = _finished.get(part, ("", ""))
        if not (os.path.isfile(path) and md5 == (mod["source"].get("md5") or md5)):
            path, md5 = _finished[part] = _fetch(mod, get_link, session, dest, tally, on_event)
        return path, md5
    finally:
        lock.release()


def _fetch(mod: dict, get_link, session, dest: str, tally: Tally, on_event) -> tuple[str, str]:
    for attempt in range(1, ATTEMPTS + 1):
        if tally.stop.is_set():
            raise nexus.Cancelled()
        try:
            url = ask_link(get_link, mod)
            result = nexus.download(session, url, dest, file_key(mod), mod["source"].get("md5"),
                                    size_of(mod) or None, fallback_name(mod), tally.stop,
                                    lambda got: on_event("progress", mod, got=got))
            tally.success()
            return result
        except nexus.Cancelled:
            raise
        except Exception as e:
            if attempt == ATTEMPTS or isinstance(e, (nexus.Refused, nexus.NotFound)):
                tally.failure(e)
                raise
            on_event("retry", mod, attempt=attempt, error=str(e), delay=10 * attempt)
            if tally.stop.wait(10 * attempt):
                raise nexus.Cancelled() from None


def connect(auth: str | None, workers: int):
    """(session, get_link) for auth "cookies" or "api"; ValueError when credentials are missing.

    Without auth, the API is used when NEXUS_API_KEY is set, the website cookies otherwise.
    """
    api_key = os.environ.get("NEXUS_API_KEY")
    if (auth or ("api" if api_key else "cookies")) == "api":
        if not api_key:
            raise ValueError("set NEXUS_API_KEY (https://next.nexusmods.com/settings/api-keys).")
        session = nexus.make_session(pool=workers + 2)
        return session, functools.partial(nexus.api_download_url, session, api_key)
    cookies = nexus.load_cookies()
    if not cookies:
        raise ValueError("no cookies: paste your nexusmods.com cookies into cookies.txt (see README).")
    session = nexus.make_session(cookies, pool=workers + 2)
    return session, functools.partial(nexus.website_download_url, session)


class Job:
    """One pass over a collection: what is already in dest, what to download, and how it went.

    Building a Job indexes dest (hashing only files of a wanted size, cached between runs);
    setting `stop` interrupts that too.
    download() reports through on_event(kind, mod, **info), possibly from worker threads:
      "progress" (got=bytes so far), "retry" (attempt, error, delay), "done" (path),
      "failed" (error), "stopping" (gave_up: see Tally; empty when it was asked to stop).
    """

    def __init__(self, collection: dict, dest: str, skip_optional: bool = False,
                 stop: threading.Event | None = None) -> None:
        self.collection, self.dest = collection, dest
        self.mods = [m for m in collection["mods"] if not (skip_optional and m.get("optional"))]
        stop = stop or threading.Event()
        os.makedirs(dest, exist_ok=True)
        self.cache: dict[str, str] = {}
        by_md5 = index_dest(dest, {size_of(m) for m in self.mods if m["source"].get("md5")}, self.cache, stop)

        self.todo: list[dict] = []
        self.manual: list[dict] = []
        self.files: dict[int, str] = {}  # id(mod) -> its archive in dest
        for m in self.mods:
            if m["source"].get("type") == "bundle":  # nothing to look for
                continue
            if path := find_present(m, by_md5, dest):
                self.files[id(m)] = path
            else:
                (self.todo if fetchable(m) else self.manual).append(m)
        self.have = len(self.files)
        self.expected = self.have + len(self.todo)  # files in dest once everything is downloaded
        self.total = sum(map(size_of, self.todo))
        self.tally = Tally(stop, len(self.todo))
        self.reasons: dict[int, str] = {}

    @property
    def for_vortex(self) -> bool:
        """dest is one of Vortex's per-game download folders."""
        return vortex.is_downloads_folder(self.dest)

    def stop(self) -> None:
        """Ask the download threads to stop; unfinished files resume on the next run."""
        self.tally.stop.set()

    def download(self, session, get_link, pool: Pool, on_event, priority: int = 0) -> None:
        todo = sorted(self.todo, key=size_of, reverse=True)  # biggest first, so the tail is made of small files
        stopping = False
        futs = {pool.submit(priority, fetch, m, get_link, session, self.dest, self.tally, on_event): m
                for m in todo}
        pending = set(futs)
        try:
            while pending:
                # Short timeout so Ctrl+C is noticed on Windows too.
                finished, pending = wait(pending, timeout=1, return_when=FIRST_COMPLETED)
                for fut in finished:
                    m = futs[fut]
                    if fut.cancelled():
                        continue
                    try:
                        path, md5 = fut.result()
                    except nexus.Cancelled:
                        continue
                    except Exception as e:
                        self.reasons[id(m)] = str(e)
                        on_event("failed", m, error=str(e))
                        continue
                    self.files[id(m)] = path
                    self.cache[cache_key(path, os.stat(path))] = md5
                    on_event("done", m, path=path)
                if self.tally.stop.is_set() and not stopping:
                    stopping = True
                    on_event("stopping", None, gave_up=self.tally.gave_up)
                    for f in pending:
                        f.cancel()
        except BaseException:  # Ctrl+C included: let the threads close their files first
            self.stop()
            for f in pending:
                f.cancel()
            wait(pending)
            raise

    def finish(self) -> list[dict]:
        """Save the hash cache; returns the mods still missing."""
        save_cache(self.cache)
        _drop_partial_folder(self.dest)
        return [m for m in self.todo if id(m) not in self.files] + self.manual

    def write_report(self, missing: list[dict]) -> None:
        """List the missing mods in MISSING_FILE, or remove it when there are none."""
        if missing:
            # Same format as the mods.txt of install_list.py: comment line, then the file's page.
            with open(MISSING_FILE, "w", encoding="utf-8") as f:
                for m in missing:
                    why = f" - {self.reasons[id(m)]}" if id(m) in self.reasons else ""
                    size = f" ({size_of(m) / 1e6:.2f} MB)" if size_of(m) else ""
                    f.write(f"# {m['name']}{size}{why}\n{mod_url(m)}\n")
        elif os.path.exists(MISSING_FILE):
            os.remove(MISSING_FILE)


class Printer:
    """on_event handler for the command line: one line per finished archive."""

    def __init__(self, job: Job) -> None:
        self.job, self.done_bytes, self.start = job, 0, time.monotonic()

    def __call__(self, kind: str, mod: dict | None, **info) -> None:
        if kind == "retry":
            print(f"  retry {info['attempt']}/{ATTEMPTS - 1} in {info['delay']}s, {mod['name']}: {info['error']}")
        elif kind == "failed":
            print(f"FAILED {mod['name']}: {info['error']}")
        elif kind == "stopping" and info["gave_up"] == "refused":
            print("Stopping: Nexus refuses the downloads (cookies expired? --auth api on a free account?)")
        elif kind == "stopping" and info["gave_up"]:
            print("Stopping: nothing gets through (connection down?)")
        elif kind == "done":
            self.done_bytes += size_of(mod)
            rate = self.done_bytes / max(time.monotonic() - self.start, 1) / 1e6
            print(f"[{len(self.job.files)}/{self.job.expected}] {os.path.basename(info['path'])}"
                  f" ({size_of(mod) / 1e6:.1f} MB) - {gb(self.done_bytes)}/{gb(self.job.total)} at {rate:.1f} MB/s")


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace")  # mod names with emoji vs. a cp1252 console
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mod", action="append", metavar="LINK",
                    help="download this mod (or this file of a mod) instead of a collection; repeatable")
    ap.add_argument("--collection", default="collection.json", help="collection.json or the folder holding it")
    ap.add_argument("--dest", default=config.download_path, help="folder receiving the archives")
    ap.add_argument("--auth", choices=("cookies", "api"),
                    help="cookies: logged-in website session from cookies.txt / cookies.py; "
                         "api: NEXUS_API_KEY, Premium accounts only (default when it is set)")
    ap.add_argument("--workers", type=int, default=4, help="parallel downloads (default: 4)")
    ap.add_argument("--skip-optional", action="store_true", help="leave out the optional mods")
    ap.add_argument("--check", action="store_true", help="only report what is already in --dest")
    args = ap.parse_args()

    try:
        collection = collect_mods(args.mod) if args.mod else load_collection(args.collection)
    except (OSError, RuntimeError, ValueError) as e:
        sys.exit(f"ERROR: {e}")
    dest = expand(args.dest)
    print(f"Looking for archives already in {dest} ...")
    job = Job(collection, dest, args.skip_optional)
    print(f"{collection['info']['name']}: {len(job.mods)} mods, {job.have} already there, "
          f"{len(job.todo)} to download ({gb(job.total)})"
          + (f", {len(job.manual)} hosted elsewhere (download by hand)" if job.manual else ""))
    if job.todo and not args.check:
        try:
            session, get_link = connect(args.auth, args.workers)
        except ValueError as e:
            sys.exit(f"ERROR: {e}")
        try:
            job.download(session, get_link, Pool(args.workers), Printer(job))
        except KeyboardInterrupt:
            print("\nInterrupted; unfinished downloads resume on the next run.")

    missing = job.finish()
    job.write_report(missing)
    if missing:
        print(f"{len(missing)} archive(s) missing ({gb(sum(map(size_of, missing)))}), listed in {MISSING_FILE}.")
    else:
        print("Every archive is in place." if args.mod else "Every archive of the collection is in place.")
    if job.for_vortex:
        print("Vortex sees them in its Downloads tab: install "
              + ("them from there." if args.mod else "the collection from Vortex, it will use them."))
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
