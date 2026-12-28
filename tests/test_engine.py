"""Tests of the download engine, the sign-in and the work with Vortex, against pretend ones (no account, no Internet needed).

    python tests/test_engine.py
"""
import contextlib
import io
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
HOME = tempfile.mkdtemp(prefix="nexus-downloader-tests-")
os.chdir(HOME)  # cookies.txt and the hash cache of the tests land there

import download_mods as dm  # noqa: E402
import fetch_collection  # noqa: E402
import login  # noqa: E402
import nexus  # noqa: E402
import vortex  # noqa: E402
from fake_nexus import FakeNexus  # noqa: E402

fake = FakeNexus()
fake.install(nexus)
UUID = "5cf12056-068e-4752-8569-97533701567b"


def entry(file, size, domain="skyrimspecialedition", name=None, **source):
    return {"name": name or f"File {file}", "version": "1.0", "optional": False, "domainName": domain,
            "source": {"type": "nexus", "modId": 10, "fileId": file, "logicalFilename": f"File {file}",
                       "fileSize": size, **source}}


def coll(*mods, name="Test"):
    return {"info": {"name": name, "domainName": "skyrimspecialedition"}, "mods": list(mods)}


class Engine(unittest.TestCase):
    def setUp(self):
        self.dest = tempfile.mkdtemp(dir=HOME)
        for f in (dm.CACHE_FILE, dm.MISSING_FILE):
            if os.path.exists(f):
                os.remove(f)
        fake.files.clear(); fake.log.clear(); fake.withdrawn.clear()
        fake.session, fake.bytes_per_second, fake.fail_cdn = "good", None, 0
        fake.graphql = self.graphql
        self.events = []

    def tearDown(self):
        self.assertFalse([e for e in fake.log if e[0] == "LEAK"], "session cookie sent to the CDN")

    def graphql(self, query, variables):  # what catalog.withdrawn() asks
        mod = {"modId": int(variables["mod"]), "name": "M", "status": "published", "author": "A",
               "modRequirements": {"nexusRequirements": {"nodes": []}}, "game": {"domainName": "x"}}
        gone = {f for _, f in fake.withdrawn}
        files = [{"fileId": f, "category": "REMOVED" if f in gone else "MAIN", "date": 1} for _, f in fake.files]
        return {"data": {"mod": mod, "modFiles": files}}

    def on_event(self, kind, mod, **info):
        self.events.append((kind, mod and mod["name"], info))

    def stop_after_some_progress(self):
        stop, real = threading.Event(), self.on_event
        def on_event(kind, mod, **info):
            real(kind, mod, **info)
            if kind == "progress" and info["got"] > 600_000:
                stop.set()
        self.on_event = on_event
        return stop

    def kinds(self):
        return [k for k, _, _ in self.events if k != "progress"]

    def run_job(self, collection, session="good", workers=4, stop=None, pool=None, priority=0):
        job = dm.Job(collection, self.dest, stop=stop)
        s = nexus.make_session({"nexusmods_session": session})
        get = lambda *a: nexus.website_download_url(s, *a)
        job.download(s, get, pool or dm.Pool(workers), self.on_event, priority)
        return job, job.finish()

    def test_single_file_then_already_there(self):
        data = fake.add(1704, 1, "Mod-10-1-0-1700000000.zip", 700_000)
        c = coll(entry(1, 700_000, fileName="Mod-10-1-0-1700000000.zip"))
        job, missing = self.run_job(c)
        self.assertEqual((missing, os.listdir(self.dest)), ([], ["Mod-10-1-0-1700000000.zip"]))
        with open(os.path.join(self.dest, "Mod-10-1-0-1700000000.zip"), "rb") as f:
            self.assertEqual(f.read(), data)
        self.assertFalse(os.path.exists(self.dest + ".partial"))
        again = dm.Job(c, self.dest)
        self.assertEqual((again.have, again.todo), (1, []))

    def test_uuid_uploads_get_a_proper_name(self):
        for file, kind in ((1, "zip"), (2, "7z"), (3, "exe")):
            fake.add(1704, file, UUID, 5000 + file, kind)
        fake.add(1704, 4, UUID + ".zip", 5004)
        mods = [entry(1, 5001, fileName="A-10-1-0-17.zip"), entry(2, 5002, fileName="B 1.2-10-1-2-17.zip"),
                entry(3, 5003, fileName="Setup-10-2-6-17.zip"), entry(4, 5004)]
        _, missing = self.run_job(coll(*mods))
        self.assertEqual(missing, [])
        self.assertEqual(sorted(os.listdir(self.dest)),
                         ["A-10-1-0-17.zip", "B 1.2-10-1-2-17.7z", "File 4-10-1.0.zip", "Setup-10-2-6-17.exe"])
        self.assertEqual(dm.Job(coll(*mods), self.dest).have, 4)

    def test_author_names_are_kept(self):
        for file, name in ((1, "Tool-10-1.exe"), (2, "Mod v1.2.omod"), (3, "wrong.rar"), (4, "No type 1.2")):
            fake.add(1704, file, name, 4000 + file, "zip")
        self.run_job(coll(*(entry(i, 4000 + i) for i in range(1, 5))))
        self.assertEqual(sorted(os.listdir(self.dest)),
                         ["File 4-10-1.0.zip", "Mod v1.2.omod", "Tool-10-1.exe", "wrong.rar"])

    def test_expired_session_stops_at_once(self):
        for i in range(1, 13):
            fake.add(1704, i, f"m{i}.zip", 3000)
        t = time.monotonic()
        job, missing = self.run_job(coll(*(entry(i, 3000) for i in range(1, 13))), session="old")
        self.assertLess(time.monotonic() - t, 3)
        self.assertEqual((job.tally.gave_up, len(missing), os.listdir(self.dest)), ("refused", 12, []))
        self.assertIn("stopping", self.kinds())
        self.assertLessEqual(len([e for e in fake.log if e[0] == "link"]), 7)

    def test_expired_session_single_file(self):
        fake.add(1704, 1, "m.zip", 3000)
        job, missing = self.run_job(coll(entry(1, 3000)), session="old")
        self.assertEqual((job.tally.gave_up, len(missing), self.kinds()), ("refused", 1, ["failed", "stopping"]))

    def test_session_expiring_midway(self):
        for i in range(1, 9):
            fake.add(1704, i, f"m{i}.zip", 3000 - i)
        real, count = self.on_event, []
        def on_event(kind, mod, **info):
            real(kind, mod, **info)
            if kind == "progress":
                count.append(1)
                if len(count) == 2:
                    fake.session = "renewed"
        self.on_event = on_event
        job, missing = self.run_job(coll(*(entry(i, 3000 - i) for i in range(1, 9))), workers=1)
        self.assertEqual((job.tally.gave_up, job.tally.ok, len(missing)), ("refused", 2, 6))

    def test_withdrawn_files_do_not_look_like_an_expired_session(self):
        for i in range(1, 7):
            fake.add(1704, i, f"m{i}.zip", 3000 + i)
        fake.withdrawn = {(1704, i) for i in (3, 4, 5, 6)}  # the four biggest go first
        job, missing = self.run_job(coll(*(entry(i, 3000 + i) for i in range(1, 7))), workers=1)
        self.assertEqual((job.tally.gave_up, len(missing), job.tally.ok), ("", 4, 2))
        self.assertTrue(all("withdrawn" in r for r in job.reasons.values()))

    def test_stop_then_resume(self):
        data = fake.add(1704, 1, "big.zip", 3_000_000)
        fake.bytes_per_second = 4_000_000
        c, stop = coll(entry(1, 3_000_000)), self.stop_after_some_progress()
        job, missing = self.run_job(c, stop=stop)
        part = nexus.part_path(self.dest, "skyrimspecialedition-1")
        have = os.path.getsize(part)
        self.assertEqual((len(missing), job.tally.gave_up, os.listdir(self.dest)), (1, "", []))
        self.assertTrue(0 < have < 3_000_000)
        fake.bytes_per_second = None
        _, missing = self.run_job(c)
        self.assertEqual(missing, [])
        self.assertIn(("cdn", (1704, 1, have)), fake.log)  # resumed, not restarted
        with open(os.path.join(self.dest, "big.zip"), "rb") as f:
            self.assertEqual(f.read(), data)

    def test_discard_removes_unfinished_files(self):
        fake.add(1704, 1, "big.zip", 3_000_000)
        fake.bytes_per_second = 4_000_000
        job, _ = self.run_job(coll(entry(1, 3_000_000)), stop=self.stop_after_some_progress())
        self.assertTrue(os.path.exists(self.dest + ".partial"))
        self.assertGreater(dm.partial_size(job.todo[0], self.dest), 600_000)
        dm.discard(job.todo, self.dest)
        self.assertEqual(dm.partial_size(job.todo[0], self.dest), 0)
        self.assertFalse(os.path.exists(self.dest + ".partial"))

    def test_dropped_connection_is_retried(self):
        fake.add(1704, 1, "m.zip", 900_000)
        fake.fail_cdn = 1
        wait, dm.threading.Event.wait = threading.Event.wait, lambda self, t=None: wait(self, min(t or 0, 0.05) if t and t >= 10 else t)
        try:
            _, missing = self.run_job(coll(entry(1, 900_000)))
        finally:
            threading.Event.wait = wait
        self.assertEqual((missing, self.kinds()), ([], ["retry", "done"]))

    def test_connection_down_gives_up_without_blaming_the_session(self):
        for i in range(1, 9):
            fake.add(1704, i, f"m{i}.zip", 3000)
        fake.fail_cdn = 10_000
        wait = threading.Event.wait
        threading.Event.wait = lambda self, t=None: wait(self, 0.01 if t and t >= 10 else t)
        try:
            job, missing = self.run_job(coll(*(entry(i, 3000) for i in range(1, 9))))
        finally:
            threading.Event.wait = wait
        self.assertEqual((job.tally.gave_up, len(missing)), ("failing", 8))

    def test_single_mod_goes_before_the_rest_of_a_collection(self):
        for i in range(1, 9):
            fake.add(1704, i, f"m{i}.zip", 200_000)
        fake.bytes_per_second = 2_000_000
        pool, order = dm.Pool(1), []
        def on_event(kind, mod, **info):
            if kind == "done":
                order.append(mod["source"]["fileId"])
        self.on_event = on_event
        big = threading.Thread(target=self.run_job, args=(coll(*(entry(i, 200_000) for i in range(1, 8))),),
                               kwargs={"pool": pool, "priority": 1})
        big.start(); time.sleep(0.15)
        self.run_job(coll(entry(8, 200_000)), pool=pool, priority=0)
        self.assertLessEqual(len(order), 4); self.assertIn(8, order)
        big.join()
        self.assertEqual(sorted(order), list(range(1, 9)))

    def test_two_jobs_wanting_the_same_file_fetch_it_once(self):
        data = fake.add(1704, 1, "shared.zip", 2_000_000)
        fake.add(1704, 2, "other.zip", 1000)
        fake.bytes_per_second = 4_000_000
        pool, jobs = dm.Pool(4), []
        both = [threading.Thread(target=lambda c=c: jobs.append(self.run_job(c, pool=pool)))
                for c in (coll(entry(1, 2_000_000)), coll(entry(1, 2_000_000), entry(2, 1000)))]
        [t.start() for t in both]; [t.join() for t in both]
        self.assertEqual([m for _, m in jobs], [[], []])
        self.assertEqual(len([e for e in fake.log if e[0] == "cdn" and e[1][1] == 1]), 1)
        self.assertEqual(sorted(os.listdir(self.dest)), ["other.zip", "shared.zip"])
        for job, _ in jobs:
            path = job.files[id(job.mods[0])]
            with open(path, "rb") as f:
                self.assertEqual(f.read(), data)
        os.remove(path)  # deleted since: fetched again
        self.assertEqual(self.run_job(coll(entry(1, 2_000_000)))[1], [])
        self.assertTrue(os.path.isfile(path))

    def test_waiting_for_the_same_file_can_be_stopped(self):
        fake.add(1704, 1, "shared.zip", 3_000_000)
        fake.bytes_per_second = 2_000_000
        pool, stop, c = dm.Pool(4), threading.Event(), coll(entry(1, 3_000_000))
        first = threading.Thread(target=self.run_job, args=(c,), kwargs={"pool": pool})
        first.start(); time.sleep(0.2)
        threading.Timer(0.3, stop.set).start()
        t = time.monotonic()
        _, missing = self.run_job(c, pool=pool, stop=stop)
        self.assertLess(time.monotonic() - t, 1.3)
        self.assertEqual(len(missing), 1)
        first.join()
        self.assertEqual(os.listdir(self.dest), ["shared.zip"])

    def test_pool_can_grow_and_shrink(self):
        pool, running, most, lock = dm.Pool(2), [], [0], threading.Lock()
        def work():
            with lock:
                running.append(1); most[0] = max(most[0], len(running))
            time.sleep(0.05)
            with lock:
                running.pop()
        def highest(n=16):
            most[0] = 0
            for f in [pool.submit(0, work) for _ in range(n)]:
                f.result(5)
            return most[0]
        self.assertEqual(highest(), 2)
        pool.resize(6); self.assertEqual(highest(), 6)
        pool.resize(1); time.sleep(0.1); self.assertEqual(highest(6), 1)
        pool.resize(3); self.assertEqual(highest(), 3)

    def test_paths_of_the_files(self):
        fake.add(1704, 1, "a.zip", 3000); fake.add(1704, 2, "b.zip", 3100)
        c = coll(entry(1, 3000, fileName="a.zip"), entry(2, 3100, fileName="b.zip"))
        self.run_job(coll(c["mods"][0]))
        job, _ = self.run_job(c)
        self.assertEqual((job.have, [os.path.basename(job.files[id(m)]) for m in job.mods]), (1, ["a.zip", "b.zip"]))

    def test_same_file_id_in_two_games(self):
        a = fake.add(1704, 1, "same.zip", 2_000_000)
        b = fake.add(1303, 1, "same.zip", 2_000_000)
        fake.bytes_per_second = 8_000_000
        _, missing = self.run_job(coll(entry(1, 2_000_000), entry(1, 2_000_000, domain="stardewvalley")))
        self.assertEqual(missing, [])
        got = []
        for n in os.listdir(self.dest):
            with open(os.path.join(self.dest, n), "rb") as f:
                got.append(f.read())
        got.sort()
        self.assertEqual(got, sorted([a, b]))
        # the second one had to be renamed; both are recognised next time by name and size
        self.assertEqual(len(os.listdir(self.dest)), 2)

    def test_two_jobs_keep_each_others_hashes(self):
        for i in (1, 2):
            fake.add(1704, i, f"m{i}.zip", 5000 + i)
        jobs = [threading.Thread(target=self.run_job, args=(coll(entry(i, 5000 + i)),)) for i in (1, 2)]
        [j.start() for j in jobs]; [j.join() for j in jobs]
        self.assertEqual(sorted(k.split("|")[0].rsplit(os.sep, 1)[1] for k in dm.load_cache()), ["m1.zip", "m2.zip"])

    def test_md5_collection(self):
        import hashlib
        data = fake.add(1704, 1, "a.zip", 9000)
        fake.add(1704, 2, "b.zip", 9100)
        with open(os.path.join(self.dest, "renamed by the user.zip"), "wb") as f:
            f.write(data)
        c = coll(entry(1, 9000, md5=hashlib.md5(data).hexdigest()), entry(2, 9100, md5="0" * 32))
        wait = threading.Event.wait
        threading.Event.wait = lambda self, t=None: wait(self, 0.01 if t and t >= 10 else t)
        try:
            job, missing = self.run_job(c)
        finally:
            threading.Event.wait = wait
        self.assertEqual((job.have, [m["name"] for m in missing]), (1, ["File 2"]))
        self.assertIn("corrupt", job.reasons[id(missing[0])])
        job.write_report(missing)
        with open(dm.MISSING_FILE, encoding="utf-8") as f:
            self.assertIn("mods/10?tab=files&file_id=2", f.read())

    def test_files_of_other_sites(self):
        def other(name, kind, url, optional=False):
            return {"name": name, "author": None, "version": None, "optional": optional, "resourceType": kind, "resourceUrl": url}

        def graphql(query, variables):
            self.assertIn("externalResources", query)
            file = {"modId": 10, "name": "File 1", "version": "1.0", "sizeInBytes": "3000", "uri": "a.zip", "mod": None}
            return {"data": {"collection": {"latestPublishedRevision": {
                "revisionNumber": 3, "collection": {"name": "C", "user": None, "game": {"domainName": "skyrimspecialedition"}},
                "modFiles": [{"fileId": 1, "optional": False, "updatePolicy": "exact", "version": "1.0", "file": file}],
                "externalResources": [other("Page", "browse", "github.com/a/b/releases", optional=True),
                                      other("Straight", "direct", "https://example.com/files/Tool%20v2.7z?raw=1"),
                                      other("Settings", "bundle", None), other("Ask the author", "manual", None)]}}}}

        fake.graphql = graphql
        fake.add(1704, 1, "a.zip", 3000)
        c = fetch_collection.fetch_collection("slug", None, "skyrimspecialedition")
        self.assertEqual([(m["name"], m["source"]["type"], dm.mod_url(m)) for m in c["mods"][1:]],
                         [("Page", "browse", "https://github.com/a/b/releases"),
                          ("Straight", "browse", "https://example.com/files/Tool%20v2.7z?raw=1"),
                          ("Settings", "bundle", ""), ("Ask the author", "manual", "")])
        self.assertEqual([m["name"] for m in c["mods"] if dm.fetchable(m)], ["File 1"])
        job, missing = self.run_job(c)
        self.assertEqual((os.listdir(self.dest), job.expected), (["a.zip"], 1))
        self.assertEqual([m["name"] for m in missing], ["Page", "Straight", "Ask the author"])
        job.write_report(missing)
        with open(dm.MISSING_FILE, encoding="utf-8") as f:
            self.assertIn("# Page\nhttps://github.com/a/b/releases\n", f.read())
        with open(os.path.join(self.dest, "Tool v2.7z"), "wb") as f:  # the user got that one since
            f.write(b"7z")
        self.assertEqual([m["name"] for m in dm.Job(c, self.dest).manual], ["Page", "Ask the author"])
        self.assertEqual([m["name"] for m in dm.Job(c, self.dest, skip_optional=True).manual], ["Ask the author"])

    def test_direct_links_of_vortex_are_downloaded(self):  # its own files hold the MD5 of what they lead to
        import hashlib
        data = fake.add(1704, 5, "Tool.7z", 4000, "7z")
        tool = {"name": "Tool", "domainName": "skyrimspecialedition", "source": {
            "type": "direct", "url": "https://cdn.fake.test/1704/5/Tool.7z", "md5": hashlib.md5(data).hexdigest(), "fileSize": 4000}}
        _, missing = self.run_job(coll(tool), session="none needed")
        self.assertEqual((missing, os.listdir(self.dest), self.kinds()), ([], ["Tool.7z"], ["done"]))

    def test_command_line_single_mod(self):
        fake.add(1303, 77, "Tool-5-1-0-17.zip", 6000)
        def graphql(query, variables):
            self.assertEqual(variables, {"mod": "5", "game": "1303"})
            f = {"fileId": 77, "name": "Tool", "version": "1.0", "category": "MAIN", "primary": 1, "size": 6, "sizeInBytes": "6000",
                 "uri": "Tool-5-1-0-17.zip", "date": 17, "description": "", "detectedFileExtension": None, "scannedV2": "VERIFIED"}
            mod = {"modId": 5, "name": "Tool", "author": "A", "status": "published", "game": {"domainName": "stardewvalley"},
                   "modRequirements": {"nexusRequirements": {"nodes": []}}}
            return {"data": {"mod": mod, "modFiles": [{**f, "fileId": 76, "category": "OLD_VERSION"}, f]}}
        fake.graphql = graphql
        with open("cookies.txt", "w") as f:
            f.write("nexusmods_session=good")
        out, argv = io.StringIO(), sys.argv
        sys.argv = ["download_mods.py", "--mod", "https://www.nexusmods.com/stardewvalley/mods/5", "--dest", self.dest]
        try:
            with contextlib.redirect_stdout(out):
                code = dm.main()
        finally:
            sys.argv = argv
            os.remove("cookies.txt")
        self.assertEqual((code, os.listdir(self.dest)), (0, ["Tool-5-1-0-17.zip"]), out.getvalue())
        self.assertIn("Every archive is in place.", out.getvalue())


class SignIn(unittest.TestCase):
    """What sign_in() makes of the pages its browser window goes through, one list of them every half second."""

    def sign_in(self, *rounds, signed_in=lambda: False):
        """(cookies, number of times the site was asked); the window closes after the last round."""
        clock, rounds, asked = [0.0], list(rounds), []

        def call(method, **_):
            if method == "Target.getTargets":
                return {"targetInfos": [{"type": "page", "url": url} for url in (rounds.pop(0) if rounds else ())]}
            return {"cookies": [{"name": "nexusmods_session", "value": "abc", "domain": ".nexusmods.com"},
                                {"name": "tracker", "value": "x", "domain": ".example.com"}]}

        def wait(seconds):
            clock[0] += seconds

        def ask(cookies):
            asked.append(cookies)
            return signed_in()

        browser = SimpleNamespace(call=call, close=lambda: None)
        with mock.patch.multiple(login, find_browser=lambda: "browser", PROFILE=os.path.join(HOME, "profile"), _signed_in=ask,
                                 _DevTools=lambda port: browser, time=SimpleNamespace(monotonic=lambda: clock[0])), \
                mock.patch.object(login.subprocess, "Popen"):
            return login.sign_in(SimpleNamespace(wait=wait)), len(asked)

    def test_any_page_after_the_form_will_do(self):
        # The site once moved the page people were sent back to, and the window waited for it for ever.
        self.assertEqual(self.sign_in(*[[login.SIGN_IN]] * 60, ["https://www.nexusmods.com/vortex"], signed_in=lambda: True),
                         ({"nexusmods_session": "abc"}, 1))

    def test_already_signed_in(self):
        self.assertEqual(self.sign_in([login.ACCOUNT], signed_in=lambda: True), ({"nexusmods_session": "abc"}, 1))

    def test_site_turning_this_program_away(self):
        self.assertEqual(self.sign_in(*[[login.ACCOUNT]] * 9)[0], {"nexusmods_session": "abc"})

    def test_visitors_are_not_mistaken_for_members(self):
        passing_by = [login.ACCOUNT]  # shown for a moment, before the site sends them to the form
        self.assertEqual(self.sign_in(*[["https://www.nexusmods.com/"]] * 30, passing_by, *[[login.SIGN_IN]] * 30), (None, 5))

    def test_site_is_left_alone_until_the_form_is_done(self):
        for page in (login.SIGN_IN, "https://users.nexusmods.com/register", "https://help.nexusmods.com/article/18", "about:blank"):
            self.assertEqual(self.sign_in(*[[page]] * 30, signed_in=lambda: True), (None, 0), page)


class Vortex(unittest.TestCase):
    """What Vortex is asked to do with a collection, and what is made of its log and of its folders."""

    LINK = ("-d", "nxm://skyrimspecialedition/collections/abc123/revisions/7")

    def setUp(self):
        self.data = os.path.join(tempfile.mkdtemp(dir=HOME), "Vortex")
        self.mods = os.path.join(self.data, "skyrimse", "mods")
        self.downloads = os.path.join(self.data, "downloads", "skyrimse")
        for folder in (self.mods, self.downloads, os.path.join(self.data, "skyrimse", "profiles")):
            os.makedirs(folder)
        for marker in (os.path.join(self.mods, vortex.STAGING_MARKER),
                       os.path.join(self.data, "downloads", vortex.DOWNLOADS_MARKER)):
            self.write(marker, '{"instance": "1", "game": "skyrimse"}')
        self.log('Vortex Version {"v":"2"}', 'changed game mode {"oldMode":"","newMode":"skyrimse"}',
                 'running checks {"event":"startup"}')
        self.asked, self.answer = [], ()
        for patch in (mock.patch.dict(os.environ, APPDATA=os.path.dirname(self.data)),
                      mock.patch.multiple(vortex, _fixed_drives=lambda: [], find_exe=lambda: "Vortex.exe", _running=lambda: True,
                                          _launch=self.launch, COLLECTION_TIMEOUT=5)):
            patch.start()
            self.addCleanup(patch.stop)

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(text)

    def log(self, *lines):
        self.lines = getattr(self, "lines", 0)
        for line in lines:
            self.lines += 1
            self.write(os.path.join(self.data, "vortex.log"), f"2026-01-01T00:00:{self.lines:02}.000Z [INFO] [RENDERER] {line}\n")

    def launch(self, *args):
        self.asked.append(args)
        if args:
            self.log(*self.answer)

    def install(self, revision=7):
        return vortex.install_collection("abc123", revision, "skyrimspecialedition", SimpleNamespace(wait=lambda seconds: False))

    def test_collection_is_given_by_its_link(self):
        other = 'finish mod install {"id":"collection_abc123_70_2026-01-01T00-00-00Z","outcome":"canceled"}'
        for outcome in ("success", "canceled", "failed"):
            self.answer = other, 'finish mod install {"id":"collection_abc123_7_2026-01-01T00-00-00Z","outcome":"%s"}' % outcome
            self.asked.clear()
            self.assertEqual((self.install(), self.asked), (outcome, [(), self.LINK]))

    def test_collection_vortex_cannot_get(self):
        for title in ("Failed to download collection", "Failed to add collection", "Log-in failed"):
            self.answer = (title + ' {"text":"no","wrap":true}',)
            self.assertEqual(self.install(), "failed", title)
        self.answer = ()  # its sign-in window was closed: the log doesn't tell
        with mock.patch.object(vortex, "COLLECTION_TIMEOUT", 0.05):
            self.assertEqual(self.install(), "")

    def test_collection_vortex_has_is_not_given_twice(self):
        self.write(os.path.join(self.mods, "collection_abc123_7_2026-01-01T00-00-00Z", "collection.json"), '{"info": {"name": "C"}}')
        self.assertEqual((self.install(), self.asked), ("present", [()]))
        self.answer = ('finish mod install {"id":"collection_abc123_8_2026-01-02T00-00-00Z","outcome":"success"}',)
        self.assertEqual(self.install(revision=8), "success")

    def test_collection_waits_for_its_game(self):
        self.log('changed game mode {"oldMode":"skyrimse","newMode":"fallout4"}')
        with self.assertRaises(vortex.OtherGame) as raised:
            self.install()
        self.assertEqual((raised.exception.game, self.asked), ("fallout4", [()]))

    def test_collections_vortex_can_install(self):
        by_link = os.path.join(HOME, "collections", "abc123-7.json")
        of_vortex = os.path.join(self.mods, "collection_abc123_7_2026-01-01T00-00-00Z", "collection.json")
        for path, folder, domain, expected in (
                (by_link, self.downloads, "skyrimspecialedition", True), (of_vortex, self.downloads, "skyrimspecialedition", True),
                (by_link, HOME, "skyrimspecialedition", False), (by_link, self.downloads, "fallout4", False),
                (os.path.join(HOME, "abc123-7.json"), self.downloads, "skyrimspecialedition", False)):
            self.assertEqual(vortex.takes_collection(path, folder, domain), expected, (path, folder, domain))


if __name__ == "__main__":
    try:
        unittest.main(verbosity=1)
    finally:
        os.chdir(HERE)
        shutil.rmtree(HOME, ignore_errors=True)
