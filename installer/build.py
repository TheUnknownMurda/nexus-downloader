"""Build dist/NexusDownloader-Setup-<version>.exe, on Windows with Inno Setup 6.

    pip install pyinstaller requests certifi pillow
    python installer/build.py
"""
from __future__ import annotations

import glob
import os
import re
import shutil
import subprocess
import sys
from importlib import metadata

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECT = os.path.dirname(HERE)
sys.path.insert(0, PROJECT)

import nexus  # noqa: E402

NAME = "Nexus Downloader"
# Never shipped: "cookies" is where someone may keep their Nexus session (see cookies.example.py).
EXCLUDED = ("cookies", "numpy", "unittest", "pydoc", "sqlite3", "PIL.ImageQt", "PIL._avif")
PACKAGES = ("certifi", "charset-normalizer", "idna", "pillow", "requests", "urllib3")


def find_inno_setup() -> str:
    folders = [os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs"), os.environ.get("ProgramFiles", ""),
               os.environ.get("ProgramFiles(x86)", "")]
    for folder in folders:
        for path in glob.glob(os.path.join(folder, "Inno Setup *", "ISCC.exe")):
            return path
    sys.exit("Inno Setup 6 was not found: https://jrsoftware.org/isdl.php")


def add_licenses(folder: str) -> None:
    """The notices to hand over with every copy: ours, Python's (Tcl/Tk and OpenSSL included) and the packages'."""
    os.makedirs(folder)
    shutil.copy(os.path.join(PROJECT, "LICENSE"), os.path.join(folder, f"{NAME}.txt"))
    shutil.copy(os.path.join(sys.base_prefix, "LICENSE.txt"), os.path.join(folder, "Python.txt"))
    for package in PACKAGES:
        for file in metadata.files(package) or ():
            if re.match("licen[cs]e|notice|copying", file.name, re.I):
                shutil.copy(file.locate(), os.path.join(folder, f"{package} - {file.name}"))


def main() -> None:
    compiler = find_inno_setup()
    build, dist = os.path.join(PROJECT, "build"), os.path.join(PROJECT, "dist")
    app = os.path.join(build, NAME)
    shutil.rmtree(app, ignore_errors=True)
    icon = os.path.join(PROJECT, "nexus_downloader.ico")
    subprocess.run([
        sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN", "--windowed", "--onedir",
        "--name", NAME, "--icon", icon, "--add-data", f"{icon}{os.pathsep}.",
        "--distpath", build, "--workpath", os.path.join(build, "work"), "--specpath", build,
        *(f"--exclude-module={module}" for module in EXCLUDED), os.path.join(PROJECT, "nexus_downloader.pyw"),
    ], check=True)
    add_licenses(os.path.join(app, "licenses"))
    subprocess.run([compiler, "/Q", f"/DVersion={nexus.APP_VERSION}", f"/DSource={app}",
                    os.path.join(HERE, "nexus-downloader.iss")], check=True)
    print(os.path.join(dist, f"NexusDownloader-Setup-{nexus.APP_VERSION}.exe"))


if __name__ == "__main__":
    main()
