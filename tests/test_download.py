"""The download, against a small API of our own that behaves as the real one does. No network, no key.

    python -m unittest
"""
import io
import json
import os
import tempfile
import threading
import unittest
from contextlib import redirect_stderr, redirect_stdout
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import trackbias.__main__ as cli
from trackbias import api, store

END = date(2026, 8, 31)


def race(n: int, region: str = "GB", dogs: int = 6) -> dict:
    """Race n, the newest first, 20 a day. Trap 1 wins every other race, and the winner always led."""
    day = (END - timedelta(days=n // 20)).isoformat()
    trap = 1 if n % 2 else n // 2 % dogs + 1
    order = [trap, *(t for t in range(1, dogs + 1) if t != trap)]
    return {"race_id": n + 1, "status": "complete", "distance_m": 480, "field_size": dogs, "region": region, "date_local": day,
            "track": {"name": "Test Park", "region": region},
            "result": {"positions": [{"position": i + 1, "trap": t, "dog_id": t, "sectional_s": 4.5 + i / 10} for i, t in enumerate(order)]}}


class Api:
    """No more than 50 races a page, and a count that ends at 2,000, whatever is asked."""

    def __init__(self, races):
        self.races, self.asked, self.fail = races, [], {}
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                u = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(u.query).items()}
                status, body = outer.answer(u.path, q)
                raw = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("Content-Length", str(len(raw)))
                self.send_header("X-RateLimit-Limit", "6000000")
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1"

    def answer(self, path, q):
        if path == "/v1/usage":
            return 200, {"data": {"plan": "live", "minute": {"limit": 6000000}}}
        if path == "/v1/tracks":
            return 200, {"data": [{"name": "A", "region": "GB"}, {"name": "B", "region": "GB"}, {"name": "C", "region": "IE"}]}
        self.asked.append(q)
        if len(self.asked) in self.fail:
            status, code = self.fail[len(self.asked)]
            return status, {"error": {"code": code, "message": "Said no."}}
        size, page = min(50, int(q.get("limit", 50))), int(q.get("page", 0))
        at = int(q["cursor"][1:]) if "cursor" in q else max(0, page - 1) * size
        rows = [r for r in self.races if q["date_from"] <= r["date_local"] <= q["date_to"] and q.get("region") in (None, r["region"])]
        total = min(2000, len(rows))
        more = at + size < len(rows)
        meta = {"total": total, "total_capped": len(rows) > 2000, "total_pages": -(-total // size), "next_cursor": f"c{at + size}" if more else None}
        return 200, {"data": rows[at:at + size], "meta": meta}


class DownloadTests(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        before = (store.DATA_DIR, cli.DATA_DIR, store.KEY_FILE, api.BASE, api.WAITS, os.environ.get("GAPI_KEY"))

        def back():
            store.DATA_DIR, cli.DATA_DIR, store.KEY_FILE, api.BASE, api.WAITS = before[:5]
            cli.set_quiet(False)
            os.environ.pop("GAPI_KEY", None)
            if before[5]:
                os.environ["GAPI_KEY"] = before[5]

        self.addCleanup(back)
        store.DATA_DIR = cli.DATA_DIR = Path(self.dir.name) / "data"
        store.KEY_FILE = Path(self.dir.name) / "key"
        api.WAITS = (0, 0, 0)
        os.environ["GAPI_KEY"] = "gapi_test"

    def api(self, races):
        a = Api(races)
        self.addCleanup(a.server.server_close)
        self.addCleanup(a.server.shutdown)
        api.BASE = a.url
        return a

    def run_it(self, *args):
        out, err, code = io.StringIO(), io.StringIO(), 0
        cli.set_quiet(False)
        with redirect_stdout(out), redirect_stderr(err):
            try:
                cli.main(list(args))
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 1
        return code, out.getvalue(), err.getvalue()

    def as_json(self, *args):
        code, out, err = self.run_it("--format", "json", *args)
        self.assertEqual(code, 0, err)
        self.assertEqual(err, "")
        return json.loads(out)

    YEAR = ("2025-09-01", "2026-08-31")

    def test_more_races_than_the_api_counts(self):
        a = self.api([race(n) for n in range(5230)])
        d = self.as_json("--region", "GB", *self.YEAR)
        self.assertEqual(d["meta"]["races_analysed"], 5230)
        self.assertEqual(d["combinations"][0]["races"], 5230)
        self.assertEqual(len(a.asked), 105)
        self.assertTrue(all("page" not in q and q["limit"] == "50" and q["region"] == "GB" and q["date_from"] == "2025-09-01" for q in a.asked))
        # Asked again, nothing is fetched.
        self.as_json("--region", "GB", *self.YEAR)
        self.assertEqual(len(a.asked), 105)

    def test_the_count_is_not_given_as_the_total_when_it_is_capped(self):
        self.api([race(n) for n in range(2600)])
        self.assertIn("2,000 or more races", self.run_it("fetch", "--region", "GB", *self.YEAR)[1])
        self.api([race(n) for n in range(120)])
        out = self.run_it("fetch", "--region", "AU", *self.YEAR)[1]
        self.assertNotIn("or more", out)
        self.api([race(n) for n in range(120)])
        self.assertIn("3 page(s) of 50", self.run_it("fetch", "--region", "GB", "--refresh", *self.YEAR)[1])

    def test_files_of_the_earlier_version_are_not_used(self):
        a = self.api([race(n) for n in range(2600)])
        store.DATA_DIR.mkdir(parents=True)
        old = store.cache_path(*self.YEAR, "GB")
        old.write_text("".join(json.dumps(race(n)) + "\n" for n in range(2000)))
        old.with_suffix(".meta.json").write_text(json.dumps({"races": 2000, "complete_range": True}))
        code, _, err = self.run_it("bias")
        self.assertEqual(code, 1)
        self.assertIn("earlier version", err)
        self.assertIn("not used: 1 file(s)", self.run_it("status")[1])
        self.assertEqual(self.as_json("--region", "GB", *self.YEAR)["meta"]["races_analysed"], 2600)
        self.assertEqual(len(a.asked), 52)
        self.assertNotIn("not used", self.run_it("status")[1])

    def test_a_download_that_is_cut_off_goes_on(self):
        a = self.api([race(n) for n in range(1000)])
        a.fail = {8: (403, "nope")}
        code, _, err = self.run_it("fetch", "--region", "GB", *self.YEAR)
        self.assertEqual(code, 1)
        self.assertIn("350 races are kept", err)
        self.assertEqual(store.whole_files(), [])
        with store.cache_path(*self.YEAR, "GB").with_suffix(".part").open("a") as f:
            f.write('{"race_id": 99')  # half a line, as a power cut leaves
        self.assertEqual(self.as_json("--region", "GB", *self.YEAR)["meta"]["races_analysed"], 1000)
        self.assertEqual(len(a.asked), 8 + 13)
        rows = list(store.read_files(store.whole_files()))
        self.assertEqual([r["race_id"] for r in rows], list(range(1, 1001)))
        self.assertEqual(sorted(p.suffix for p in store.DATA_DIR.iterdir()), [".json", ".jsonl"])

    def test_a_place_the_api_no_longer_knows_starts_again(self):
        a = self.api([race(n) for n in range(500)])
        a.fail = {3: (403, "nope"), 4: (400, "bad_cursor")}
        self.run_it("fetch", "--region", "GB", *self.YEAR)
        self.assertEqual(self.as_json("--region", "GB", *self.YEAR)["meta"]["races_analysed"], 500)

    def test_a_server_error_is_tried_again(self):
        a = self.api([race(n) for n in range(450)])
        a.fail = {2: (502, "bad_gateway"), 3: (503, "busy")}
        self.assertEqual(self.as_json("--region", "GB", *self.YEAR)["meta"]["races_analysed"], 450)

    def test_only_the_range_that_was_asked_for_counts(self):
        self.api([race(n) for n in range(1500)])
        self.as_json("--region", "GB", *self.YEAR)
        d = self.as_json("--region", "GB", "--min-races", "1", "2026-08-01", "2026-08-31")
        self.assertEqual(d["meta"]["races_analysed"], 620)
        # Everything on disk, each race once.
        self.assertIn("620 races held in more than one file", self.run_it("bias")[1])

    def test_ireland(self):
        self.api([race(n, "IE") for n in range(450)])
        d = self.as_json("--region", "IE", *self.YEAR)
        self.assertEqual(d["combinations"][0]["region"], "IE")

    def test_the_choices_say_what_races_now(self):
        self.api([])
        client = api.Client("k")
        self.assertEqual([cli._racing(client, r) for r in ("GB", "AU", "IE")], ["2 tracks racing now", "", "1 track racing now"])


if __name__ == "__main__":
    unittest.main()
