"""A pretend Nexus Mods on 127.0.0.1: download links (signed-in only) and a CDN with resume support.

install(nexus) makes every session of the app reach it instead of the real download endpoints; the
public GraphQL API can be answered from `graphql` or left to the real server (graphql = None).
"""
import json
import random
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlparse

MAGIC = {"zip": b"PK\x03\x04", "7z": b"7z\xbc\xaf\x27\x1c", "exe": b"MZ", "rar": b"Rar!\x1a\x07"}


class FakeNexus:
    def __init__(self):
        self.files = {}  # (game_id, file_id) -> {"name", "data"}
        self.session = "good"  # value of the nexusmods_session cookie that counts as signed in
        self.bytes_per_second = None
        self.log = []  # (what, detail)
        self.fail_cdn = 0  # answer that many CDN requests with 503... or drop the connection when negative
        self.withdrawn = set()
        self.graphql = None
        self.lock = threading.Lock()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def answer(self, code, body, ctype="application/json", **headers):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in headers.items():
                    self.send_header(k.replace("_", "-"), v)
                self.end_headers()
                self.wfile.write(body)

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.path.startswith("/graphql"):
                    q = json.loads(body)
                    fake.log.append(("graphql", q["variables"]))
                    return self.answer(200, json.dumps(fake.graphql(q["query"], q["variables"])).encode())
                form = {k: v[0] for k, v in parse_qs(body.decode()).items()}
                cookies = dict(p.strip().split("=", 1) for p in (self.headers.get("Cookie") or "").split(";") if "=" in p)
                key = int(form["game_id"]), int(form["fid"])
                fake.log.append(("link", key))
                if cookies.get("nexusmods_session") != fake.session or key in fake.withdrawn or key not in fake.files:
                    return self.answer(200, b"[]")
                url = f"https://cdn.fake.test/{key[0]}/{key[1]}/{quote(fake.files[key]['name'])}?token=1"
                self.answer(200, json.dumps({"url": url}).encode())

            def do_GET(self):
                if self.headers.get("Cookie"):
                    fake.log.append(("LEAK", self.path))  # the session must never reach the CDN
                game, file = map(int, urlparse(self.path).path.split("/")[1:3])
                data = fake.files[game, file]["data"]
                m = re.match(r"bytes=(\d+)-", self.headers.get("Range") or "")
                start = int(m[1]) if m else 0
                fake.log.append(("cdn", (game, file, start)))
                with fake.lock:
                    fail, fake.fail_cdn = fake.fail_cdn, max(fake.fail_cdn - 1, 0)
                if fail:
                    self.close_connection = True
                    self.connection.close()
                    return
                if start >= len(data):
                    return self.answer(416, b"")
                self.send_response(206 if m else 200)
                self.send_header("Content-Length", str(len(data) - start))
                if m:
                    self.send_header("Content-Range", f"bytes {start}-{len(data) - 1}/{len(data)}")
                self.end_headers()
                step = 1 << 16
                for i in range(start, len(data), step):
                    try:
                        self.wfile.write(data[i:i + step])
                    except OSError:
                        return
                    if fake.bytes_per_second:
                        time.sleep(step / fake.bytes_per_second)

        class Server(ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass  # a client hanging up mid-download is part of the tests

        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.base = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def add(self, game, file, name, size, kind="zip"):
        data = MAGIC[kind] + random.Random(file * 7 + game).randbytes(size - len(MAGIC[kind]))
        self.files[game, file] = {"name": name, "data": data}
        return data

    def install(self, nexus):
        """Reroute the app's sessions; cookies are still computed for the real host names."""
        fake, real_make = self, nexus.make_session

        class Rewire(nexus._Adapter):
            def send(self, request, **kw):
                u = request.url
                if u.startswith("https://www.nexusmods.com/Core/"):
                    request.url = fake.base + "/link"
                elif u.startswith("https://cdn.fake.test/"):
                    request.url = fake.base + u[len("https://cdn.fake.test"):]
                elif u == nexus.GRAPHQL_URL and fake.graphql:
                    request.url = fake.base + "/graphql"
                return super().send(request, **kw)

        def make_session(cookies=None, pool=8, retries=5):
            s = real_make(cookies, pool, retries)
            s.mount("https://", Rewire(max_retries=0, pool_connections=pool, pool_maxsize=pool))
            return s

        nexus.make_session = make_session
