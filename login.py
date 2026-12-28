"""Sign in to Nexus Mods in a real browser window, then keep that session's cookies.

The window is Chrome or Edge on a profile of its own, showing the site's official sign-in page: the
password never goes through this program. The browser's DevTools port, open on 127.0.0.1 for as long
as the window is, only serves to read the nexusmods.com cookies once the user has left the sign-in form.
The profile is kept, so signing in again when the session expires is usually immediate.
"""
from __future__ import annotations

import base64
import json
import os
import secrets
import shutil
import socket
import struct
import subprocess
import threading
import time
import urllib.request
from urllib.parse import quote, urlparse

import requests

import nexus

DOMAIN = "nexusmods.com"
# Only shown to people who are signed in: the site sends anyone else to the sign-in page.
ACCOUNT = "https://users.nexusmods.com/account/security"
SIGN_IN = "https://users.nexusmods.com/auth/sign_in?redirect_url=" + quote(ACCOUNT, safe="")
NOT_YET = ("/auth/", "/register", "/article/")  # sign-in, sign-up and help pages: the user is still at it
PROFILE = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"), "Nexus Downloader", "browser")


def find_browser() -> str | None:
    """Chrome, or Edge (part of Windows)."""
    try:
        import winreg
    except ImportError:  # not on Windows
        return None
    for exe in ("chrome.exe", "msedge.exe"):
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                path = winreg.QueryValue(root, rf"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\{exe}")
            except OSError:
                continue
            if os.path.isfile(path):
                return path
    return None


class _DevTools:
    """Just enough of a WebSocket client to send DevTools commands to the browser."""

    def __init__(self, port: int) -> None:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/version", timeout=5) as r:
            path = json.load(r)["webSocketDebuggerUrl"].split("/", 3)[3]
        self._sock = socket.create_connection(("127.0.0.1", port), timeout=15)
        self._file = self._sock.makefile("rb")
        self._id = 0
        key = base64.b64encode(secrets.token_bytes(16)).decode()
        self._sock.sendall(
            f"GET /{path} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n".encode())
        if b" 101 " not in self._file.readline():
            raise ConnectionError("DevTools refused the connection")
        while self._file.readline().strip():
            pass

    def close(self) -> None:
        self._file.close()
        self._sock.close()

    def call(self, method: str, **params) -> dict:
        self._id += 1
        self._send(json.dumps({"id": self._id, "method": method, "params": params}).encode())
        while True:
            answer = json.loads(self._receive())
            if answer.get("id") == self._id:
                if "error" in answer:
                    raise ConnectionError(answer["error"].get("message"))
                return answer["result"]

    def _send(self, data: bytes) -> None:
        mask = secrets.token_bytes(4)
        size = bytes([0x80 | len(data)]) if len(data) < 126 else b"\xfe" + struct.pack(">H", len(data))
        self._sock.sendall(b"\x81" + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def _receive(self) -> bytes:
        message = b""
        while True:
            head, size = self._read(2)
            size &= 0x7F
            if size == 126:
                size = struct.unpack(">H", self._read(2))[0]
            elif size == 127:
                size = struct.unpack(">Q", self._read(8))[0]
            data = self._read(size)
            if head & 0x0F == 8:
                raise ConnectionError("browser closed")
            if head & 0x0F < 8:  # not a ping/pong
                message += data
                if head & 0x80:
                    return message

    def _read(self, n: int) -> bytes:
        data = self._file.read(n)
        if len(data) < n:
            raise ConnectionError("browser closed")
        return data


def _signed_in(cookies: dict[str, str]) -> bool:
    """Ask the site: having a session cookie proves nothing, every visitor gets one."""
    try:
        with nexus.make_session(cookies, retries=0) as session:
            return session.get(ACCOUNT, timeout=5, allow_redirects=False).status_code == 200
    except requests.RequestException:
        return False


def sign_in(stop: threading.Event) -> dict[str, str] | None:
    """Open the sign-in window and wait for the user: their nexusmods.com cookies once signed in.

    None if they closed the window first, or if `stop` was set.
    """
    browser = find_browser()
    if not browser:
        raise RuntimeError("neither Chrome nor Edge was found")
    os.makedirs(PROFILE, exist_ok=True)
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    process = subprocess.Popen([
        browser, f"--user-data-dir={PROFILE}", f"--remote-debugging-port={port}", "--no-first-run",
        "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--allow-browser-signin=false",
        "--window-size=1000,820", SIGN_IN])
    tools = None
    try:
        started = time.monotonic()
        while tools is None:
            if stop.wait(0.2):
                return None
            try:
                tools = _DevTools(port)
            except OSError:
                if process.poll() is not None or time.monotonic() - started > 60:
                    raise RuntimeError("the sign-in window did not open (is a previous one still open?)") from None
        asked, shown = float("-inf"), 0
        while not stop.wait(0.5):
            pages = [t["url"] for t in tools.call("Target.getTargets")["targetInfos"] if t["type"] == "page"]
            if not pages:
                return None
            # Asking the site any sooner would make it show an error message above the form being filled in.
            if not any((u.hostname or "").endswith(DOMAIN) and not u.path.startswith(NOT_YET) for u in map(urlparse, pages)):
                continue
            cookies = {c["name"]: c["value"] for c in tools.call("Storage.getCookies")["cookies"]
                       if c["domain"].endswith(DOMAIN)}
            if time.monotonic() - asked > 3:
                asked = time.monotonic()
                if _signed_in(cookies):
                    return cookies
            # The site may turn this program away, but not the browser: then what it keeps showing is the answer.
            shown = shown + 1 if any(url.startswith(ACCOUNT) for url in pages) else 0
            if shown > 4:
                return cookies
        return None
    except (ConnectionError, TimeoutError):
        return None  # the browser was closed
    finally:
        _close(process, tools)


def _close(process: subprocess.Popen, tools: _DevTools | None) -> None:
    if tools:
        try:
            tools.call("Browser.close")
        except (OSError, ValueError):
            pass
        tools.close()
    try:
        process.wait(5)
    except subprocess.TimeoutExpired:
        process.terminate()


def forget() -> None:
    """Delete the sign-in window's profile, and the Nexus session it remembers."""
    shutil.rmtree(PROFILE, ignore_errors=True)
