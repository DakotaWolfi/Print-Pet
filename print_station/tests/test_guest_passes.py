import concurrent.futures
from contextlib import closing
import json
from pathlib import Path
import queue
import sqlite3
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from unittest.mock import patch

import app
import print_pass
import receipt_store


class StoreTests(unittest.TestCase):
    def setUp(self):
        workspace = self.enterContext(tempfile.TemporaryDirectory())
        self.db = Path(workspace) / "history.sqlite3"
        self.enterContext(patch.object(receipt_store, "DB", self.db))

    def test_random_unique_tokens_and_hash_only(self):
        tokens = [print_pass.generate() for _ in range(10)]
        for token in tokens:
            self.assertEqual(len(token), 32)
            receipt_store.issue_pass(token, 3, 600)
        self.assertEqual(len(set(tokens)), len(tokens))
        with closing(sqlite3.connect(self.db)) as db, db:
            hashes = {r[0] for r in db.execute("SELECT token_hash FROM print_passes")}
            self.assertEqual(hashes, {print_pass.digest(token) for token in tokens})
        self.assertFalse(set(tokens) & set(str(row) for row in receipt_store.passes()))

    def test_exact_expiry_and_legacy_invalidation(self):
        token = print_pass.generate()
        deadline = receipt_store.issue_pass(token, 3, 600, now=100)["expires"]
        self.assertEqual(deadline, 700)
        with receipt_store.transaction() as db:
            print_pass.consume(db, token, now=699.999)
        self.assertEqual(receipt_store.passes(now=699.999)[0]["remaining"], 2)
        with receipt_store.transaction() as db, self.assertRaises(print_pass.InvalidPass) as error:
            print_pass.consume(db, token, now=700)
        self.assertEqual(error.exception.code, "pass_expired")
        with self.assertRaises(print_pass.InvalidPass):
            receipt_store.record("fine", {}, token="ABCDEFGH23")

    def test_revocation_and_reopen_persistence(self):
        token = print_pass.generate()
        new_pass = receipt_store.issue_pass(token, 5, 600)
        receipt_store.record("fine", {}, token=token)
        with closing(receipt_store.connection()) as db:
            self.assertEqual(db.execute("SELECT remaining FROM print_passes").fetchone()[0], 4)
        self.assertTrue(receipt_store.revoke_pass(new_pass["id"]))
        with self.assertRaises(print_pass.InvalidPass) as error:
            receipt_store.record("fine", {}, token=token)
        self.assertEqual(error.exception.code, "pass_revoked")

    def test_usage_is_atomic_with_persistent_receipt(self):
        token = print_pass.generate()
        receipt_store.issue_pass(token, 1, 600)
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            def accept(_):
                try:
                    return receipt_store.record("fine", {}, token=token)
                except print_pass.InvalidPass as exc:
                    return exc.code
            results = list(pool.map(accept, range(8)))
        self.assertEqual(results.count(1), 1)
        self.assertEqual(results.count("pass_exhausted"), 7)
        self.assertEqual(len(receipt_store.list_jobs()), 1)
        receipt_store.abandon_interrupted_jobs()
        self.assertEqual(receipt_store.get_job(1)["state"], "failed")
        self.assertEqual(receipt_store.passes()[0]["remaining"], 0)

    def test_non_expiring_pass_survives_reopening_until_exhausted(self):
        token = print_pass.generate()
        receipt_store.issue_pass(token, 2, None, now=100)
        with receipt_store.transaction() as db:
            print_pass.consume(db, token, now=1_000_000_000)
        self.assertEqual(receipt_store.passes(now=1_100_000_000)[0]["expires"], 0)
        self.assertEqual(receipt_store.passes(now=1_100_000_000)[0]["remaining"], 1)
        receipt_store.record("fine", {}, token=token)
        self.assertEqual(receipt_store.passes()[0]["state"], "exhausted")

    def test_failed_record_does_not_debit_pass(self):
        token = print_pass.generate()
        receipt_store.issue_pass(token, 3, 600)
        with self.assertRaises(sqlite3.IntegrityError):
            receipt_store.record("unknown kind", {}, token=token)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)

    def test_backup_keeps_prior_history_and_schema(self):
        with closing(sqlite3.connect(self.db)) as db, db:
            db.execute("""CREATE TABLE receipts (id INTEGER PRIMARY KEY, created INTEGER,
                finished INTEGER, kind TEXT, payload BLOB, state TEXT, error TEXT)""")
            db.execute("INSERT INTO receipts VALUES(1,1,2,'fine',?,'printed','')",
                       (receipt_store.encode({"message": "old receipt"}),))
        self.assertEqual(receipt_store.get_job(1)["receipt"]["message"], "old receipt")
        backup = self.db.with_suffix(".pre-creative-receipts.sqlite3")
        self.assertEqual(backup.stat().st_mode & 0o777, 0o600)
        with closing(sqlite3.connect(backup)) as db:
            tables = [row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        self.assertEqual(tables, ["receipts"])


class PassHTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.servers = []
        for admin in (False, True):
            handler = type("TestHandler", (app.Handler,), {"admin_listener": admin})
            server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            cls.servers.append(server)

    @classmethod
    def tearDownClass(cls):
        for server in cls.servers:
            server.shutdown()
            server.server_close()

    def setUp(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.conf = dict(app.DEFAULT, nfc_url="http://192.168.200.7:8767/", admin_token="test-operator",
                         global_min_interval_seconds=0, max_jobs_per_hour_per_ip=20)
        self.enterContext(patch.object(receipt_store, "DB", directory / "jobs.sqlite3"))
        for key, value in {"jobs": queue.Queue(8), "history": {}, "last_job_at": 0,
                           "statistics": {"queued": 0, "printed": 0, "failed": 0},
                           "PRINTER_RECOVERY_PATH": directory / "recover"}.items():
            self.enterContext(patch.object(app, key, value))
        for server in self.servers:
            server.RequestHandlerClass.conf = self.conf
            server.RequestHandlerClass.config_path = directory / "config.json"
        self.fine = {"name": "Wolf", "message": "Friendly fluff"}

    def request(self, path, data=None, *, admin=False, headers=None, raw=None):
        server = self.servers[admin]
        headers = dict(headers or {})
        if admin:
            headers.update({"X-Forwarded-Proto": "https", "X-FMI-Admin": "test-operator"})
        if raw is not None or data is not None:
            headers["Content-Type"] = "application/json"
        req = Request(f"http://127.0.0.1:{server.server_port}{path}", headers=headers,
                      data=raw if raw is not None else json.dumps(data).encode() if data is not None else None)
        try:
            response = urlopen(req, timeout=3)
        except HTTPError as error:
            response = error
        with response as response:
            return response.status, json.load(response)

    def issue(self):
        status, data = self.request("/api/bypass", {}, admin=True)
        self.assertEqual(status, 201)
        return data

    def test_default_three_and_expired_pass_with_challenge_disabled(self):
        issued = self.issue()
        self.assertEqual(issued["remaining"], 3)
        data = {**self.fine, "print_pass": issued["token"]}
        for _ in range(3):
            self.assertEqual(self.request("/api/print", data)[0], 202)
        status, error = self.request("/api/print", data)
        self.assertEqual((status, error["code"]), (403, "pass_exhausted"))
        self.assertTrue(issued["url"].endswith(issued["token"]))
        expired = print_pass.generate()
        receipt_store.issue_pass(expired, 3, 600, now=time.time() - 601)
        status, error = self.request("/api/print", {**self.fine,"print_pass":expired})
        self.assertEqual((status, error["code"]), (403, "pass_expired"))
        self.assertEqual(self.request("/api/print", self.fine)[0], 202)

    def test_invalid_input_and_full_queue_do_not_consume_pass(self):
        token = self.issue()["token"]
        self.assertEqual(self.request("/api/custom", {"print_pass": token})[0], 400)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)
        for _ in range(app.jobs.maxsize):
            app.jobs.put_nowait(None)
        status, error = self.request("/api/print", {**self.fine, "print_pass": token})
        self.assertEqual((status, error["code"]), (503, "queue_full"))
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)

    def test_admin_settings_issue_and_revoke_remain_https_only(self):
        self.assertEqual(self.request("/api/settings", {"pass_max_prints": "5", "pass_duration_minutes": "1"}, admin=True)[0], 200)
        issued = self.issue()
        self.assertEqual(issued["maximum"], 5)
        self.assertLessEqual(issued["expires"] - time.time(), 60)
        for path in ("/api/bypass", "/api/passes/revoke", "/api/diagnostics"):
            self.assertEqual(self.request(path, {}, headers={"X-Forwarded-Proto": "https", "X-FMI-Admin": "test-operator"})[0], 403)
        self.assertEqual(self.request("/api/passes/revoke", {"id": issued["id"]}, admin=True)[0], 200)
        status, error = self.request("/api/print", {**self.fine,"print_pass":issued["token"]})
        self.assertEqual((status, error["code"]), (403, "pass_revoked"))
        self.assertNotIn("token", self.request("/api/passes", admin=True)[1]["passes"][0])

    def test_per_pass_override_and_no_time_limit(self):
        status, record = self.request("/api/bypass", {"pass_max_prints": 4, "pass_duration_minutes": None}, admin=True)
        self.assertEqual((status, record["maximum"], record["expires"]), (201, 4, 0))
        self.assertEqual(self.conf["pass_max_prints"], 3)
        self.assertEqual(self.conf["pass_duration_minutes"], 10)
        self.assertEqual(self.request("/api/print", {**self.fine, "print_pass": record["token"]})[0], 202)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)

    def test_studio_uses_existing_holder_and_audit_queue(self):
        issued = self.issue()
        document = {"version": 1, "width": 512, "title": "Lab warning", "length": 0, "objects": [
            {"id": "one", "type": "text", "x": 80, "y": 40, "w": 140, "h": 55,
             "rotation": 0, "size": 24, "text": "KEEP OUT"}]}
        status, queued = self.request("/api/studio", {"design": document,"print_pass":issued["token"]})
        self.assertEqual(status, 202)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 2)
        record = receipt_store.get_job(queued["id"])["receipt"]
        self.assertEqual(record["design_mode"], "studio")
        self.assertEqual(record["design"]["objects"][0]["text"], "KEEP OUT")
        self.assertEqual(self.request("/api/history")[0], 403)
        self.assertEqual(self.request("/api/history", admin=True)[0], 200)

    def test_calibration_uses_admin_queue_without_consuming_guest_credentials(self):
        issued = self.issue()
        self.conf["challenge_enabled"] = True
        path = "/api/qr/calibration"
        self.assertEqual(self.request(path, {}, headers={"X-Forwarded-Proto": "https", "X-FMI-Admin": "test-operator"})[0], 403)
        self.assertEqual(self.request(path, {}, admin=True, headers={"Origin": "https://foreign.invalid"})[0], 403)
        self.assertEqual(self.request(path, {"print_pass": issued["token"]}, admin=True)[0], 400)
        for condition in ("cover_open", "recovery_required"):
            with patch.object(app, "printer_snapshot", return_value={"connection": condition}):
                self.assertEqual(self.request(path, {}, admin=True)[0], 503)
        self.assertTrue(app.jobs.empty())
        before = self.conf.copy()
        status, queued = self.request(path, {}, admin=True)
        self.assertEqual(status, 202)
        self.assertFalse(queued["guest_code_used"])
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)
        payload = receipt_store.get_job(queued["id"])["receipt"]
        self.assertEqual((payload["calibration"], payload["design_mode"]), ("qr", "studio"))
        self.assertEqual([item["module"] for item in payload["design"]["objects"] if item["type"] == "qr"], list(range(2, 7)))
        job_id, raw, config = app.jobs.get_nowait()
        self.assertEqual(job_id, queued["id"])
        self.assertIn(b"\x1d(L", raw)
        self.assertFalse(config["logo_enabled"])
        self.assertEqual(self.conf, before)

    def test_multi_copy_request_reserves_queue_and_pass_as_a_batch(self):
        token = self.issue()["token"]
        data = {**self.fine,"print_pass":token,"copies":2}
        self.conf["max_queue"] = 1
        self.assertEqual(self.request("/api/print", data)[0],503)
        self.assertEqual(receipt_store.passes()[0]["remaining"],3)
        self.conf["max_queue"] = 8
        self.conf["max_jobs_per_hour_per_ip"] = 3
        status, result = self.request("/api/print", data)
        self.assertEqual(status,202)
        self.assertEqual(app.jobs.qsize(),2)
        self.assertEqual(len(set(result["ids"])),2)
        self.assertEqual(receipt_store.passes()[0]["remaining"],1)
        self.assertEqual(self.request("/api/print", data)[0],429)
        self.assertEqual(self.request("/api/print", {**data,"copies":4})[0],400)
        self.assertEqual(self.request("/api/print", {**data,"copies":2.5})[0],400)
        for ident in result["ids"]:
            self.assertEqual(receipt_store.get_job(ident)["receipt"]["ticket_number"],f"{ident:05d}")
        with patch.object(app,"public_counts",{"meme":(2,140)}):
            public=self.request("/api/status")[1]
        self.assertEqual(public["counts"],{"successful":2,"memes":2,"receipts":0,"awoo":0,"estimated_paper_mm":140})
        self.assertNotIn("Friendly fluff",json.dumps(public))

    def test_printer_unavailability_is_json_and_does_not_debit(self):
        token = self.issue()["token"]
        for condition in ("printer_unreachable", "cover_open", "paper_empty", "recovery_required"):
            with patch.object(app, "printer_snapshot", return_value={"connection": condition}):
                status, error = self.request("/api/print", {**self.fine,"print_pass":token})
                self.assertEqual((status, error["code"]), (503, condition))
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)
        self.assertEqual(self.request("/api/print", raw=b"{")[1]["code"], "invalid_json")

    def test_valid_paired_owner_is_independent_of_challenge_and_pass(self):
        self.conf["challenge_enabled"] = True
        key = bytes(range(32))
        with patch("mailbox_auth.read_key", return_value=key):
            headers = {"X-FMI-NFC-Internal": key.hex()}
            status, _ = self.request("/api/print", {**self.fine, "print_pass": "invalid"}, headers=headers)
            self.assertEqual(status, 202)
            status, _ = self.request("/api/print", {**self.fine, "print_pass": "invalid"},
                                     headers={**headers, "X-Forwarded-For":"192.168.2.7"})
            self.assertEqual(status, 403)
