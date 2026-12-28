#!/usr/bin/env python3
"""Download a list of Nexus mod URLs and install them into a Mods directory.

Usage:
    uv run python install_list.py --mods-file mods.txt --dest "<path/to/Mods>"

`mods.txt` is newline-delimited Nexus mod URLs. Lines starting with `#` and blanks
are ignored. URLs may or may not carry `?file_id=...`; if missing, the mod's main
file is used.
"""
from __future__ import annotations

import argparse
import os
import sys
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

import requests

import catalog
import nexus


def parse_url(url: str) -> tuple[str, int, int | None]:
    link = catalog.parse_link(url)
    if not link or link.kind != "mod":
        raise ValueError(f"Not the link of a Nexus mod: {url}")
    return link.domain, link.id, link.part


def resolve_main_file_id(game: str, mod_id: int) -> int:
    files = catalog.default_files(catalog.load_mod(nexus.make_session(), game, mod_id))
    if not files:
        raise RuntimeError(f"Mod {mod_id} has no main file: add ?file_id=... to its URL")
    return files[0]["fileId"]


def install_zip(zip_path: str, dest_dir: str) -> None:
    with zipfile.ZipFile(zip_path) as zf:
        zf.extractall(dest_dir)


def process(s: requests.Session, url: str, cache_dir: str, dest_dir: str) -> str:
    game, mod_id, file_id = parse_url(url)
    if file_id is None:
        file_id = resolve_main_file_id(game, mod_id)
        print(f"[mod {mod_id}] resolved main file_id={file_id}")
    dl_url = nexus.website_download_url(s, game, mod_id, file_id)
    fname = nexus.url_file_name(dl_url) or f"mod_{mod_id}_{file_id}.zip"
    zip_path = os.path.join(cache_dir, fname)
    if os.path.exists(zip_path):
        print(f"[mod {mod_id}] cached: {fname}")
    else:
        print(f"[mod {mod_id}] downloading: {fname}")
        zip_path, _ = nexus.download(s, dl_url, cache_dir, key=str(file_id))
    print(f"[mod {mod_id}] installing -> {dest_dir}")
    install_zip(zip_path, dest_dir)
    return os.path.basename(zip_path)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--mods-file", required=True, help="newline-delimited Nexus mod URLs")
    ap.add_argument("--dest", required=True, help="target Mods/ directory")
    ap.add_argument("--cache-dir", default="downloaded_mods", help="where to keep downloaded zips")
    ap.add_argument("--workers", type=int, default=4)
    args = ap.parse_args()

    cookies = nexus.load_cookies()
    if not cookies:
        sys.exit("ERROR: no cookies found. Paste your nexusmods.com cookies into cookies.txt (see README).")

    dest = os.path.expanduser(args.dest)
    if not os.path.isdir(dest):
        sys.exit(f"ERROR: --dest does not exist: {dest}")
    os.makedirs(args.cache_dir, exist_ok=True)

    with open(args.mods_file) as f:
        urls = [ln.strip() for ln in f if ln.strip() and not ln.lstrip().startswith("#")]
    if not urls:
        sys.exit(f"ERROR: no URLs found in {args.mods_file}")
    print(f"Processing {len(urls)} mods -> {dest}")

    s = nexus.make_session(cookies, pool=args.workers + 2)
    failures: list[tuple[str, BaseException]] = []
    with ThreadPoolExecutor(args.workers) as ex:
        futs = {ex.submit(process, s, u, args.cache_dir, dest): u for u in urls}
        for fut in as_completed(futs):
            u = futs[fut]
            try:
                fut.result()
            except Exception as e:
                failures.append((u, e))
                print(f"FAILED {u}: {e}")

    if failures:
        print(f"\n{len(failures)} failure(s):")
        for u, e in failures:
            print(f"  {u}\n    -> {e}")
        return 1
    print("\nAll mods installed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
