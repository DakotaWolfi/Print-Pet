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
        """A pass counts only while a code is required."""
        self.conf["challenge_enabled"] = True
        status, data = self.request("/api/bypass", {}, admin=True)
        self.assertEqual(status, 201)
        return data

    def test_led_panel_saves_validates_and_previews(self):
        config = self.servers[1].RequestHandlerClass.config_path
        config.write_text(json.dumps({"station_name": "Wolf", "leds": {"enabled": True, "count": 60}}))
        self.conf["leds"] = {"enabled": True, "count": 60}
        self.assertEqual(self.request("/api/leds")[0], 403)
        self.assertEqual(self.request("/api/leds", {"settings": {"enabled": False}})[0], 403)
        status, data = self.request("/api/leds", admin=True)
        self.assertEqual((status, data["settings"]["enabled"]), (200, True))
        looks = {**data["settings"]["states"], "idle": {"effect": "aurora", "colour": "#010203"}}
        status, data = self.request("/api/leds", {"settings": {"brightness": .4, "states": looks}}, admin=True)
        self.assertEqual((status, data["settings"]["states"]["idle"]["effect"]), (200, "aurora"))
        saved = json.loads(config.read_text())
        self.assertEqual((saved["station_name"], saved["leds"]["count"], saved["leds"]["brightness"]), ("Wolf", 60, .4))
        for bad in ({"settings": {"brightness": 9}}, {"settings": {"count": 5}}, {"settings": []}, {},
                    {"preview": {"effect": "party", "colour": "#ffffff"}}):
            with self.subTest(bad=bad):
                self.assertEqual(self.request("/api/leds", bad, admin=True)[0], 400)
        self.assertEqual(json.loads(config.read_text()), saved)
        with patch.object(app.led_strip, "PREVIEW", config.with_name("preview.json")):
            self.assertEqual(self.request("/api/leds", {"preview": {"effect": "run", "colour": "#ffffff"}}, admin=True)[0], 200)
            self.assertEqual(app.led_strip.read_preview()["effect"], "run")

    def test_unreadable_polkit_directory_does_not_break_service_health(self):
        manager = app.station_services
        with patch.object(manager, "POLICY") as policy, patch.object(manager.subprocess, "run", side_effect=OSError):
            policy.is_file.side_effect = PermissionError
            status, data = self.request("/api/services", admin=True)
            self.assertEqual((status, data["restart_configured"]), (200, True))
            with self.assertRaisesRegex(RuntimeError, "systemd rejected"):
                manager.restart("display")
            policy.is_file.side_effect = None
            policy.is_file.return_value = False
            self.assertFalse(manager.health()["restart_configured"])

    def event(self, network="151.217.0.0/18"):
        """The station's Wi-Fi at an event, and a display code that can be read."""
        import ipaddress
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        key, code = state / "challenge.key", state / "code.json"
        self.enterContext(patch.object(app.guest_access, "wifi_network", return_value=ipaddress.ip_network(network)))
        self.enterContext(patch.object(app, "WRONG_CODES", {}))
        # The files are default arguments, also used by calls inside the module.
        for name, defaults in {"get_key": (False, key), "init_print_code": (code,), "display_code": (code,),
                               "check_display_code": (code,), "rotate_display_code": (code,)}.items():
            self.enterContext(patch.object(getattr(app.challenge, name), "__defaults__", defaults))
        return lambda: app.challenge.display_code(app.challenge.get_key())

    def visitor(self, address, path="/", data=None):
        """A request on the guest page from this address."""
        server = self.servers[0]
        accept = server.get_request
        with patch.object(server, "get_request", lambda: (accept()[0], (address, 5555))):
            try:
                return self.request(path, data)
            except json.JSONDecodeError:
                return 200, None

    def switch(self, on):
        with patch("mailbox_auth.read_key", return_value=b"K" * 32):
            return self.request("/api/event-guests", {"on": on}, headers={"X-FMI-NFC-Internal": (b"K" * 32).hex()})

    def test_event_switch_lets_the_wifi_network_print_with_the_code(self):
        code = self.event()
        guest, other = "151.217.9.9", "151.217.200.1"
        self.assertEqual(self.visitor(guest)[0], 403)
        self.assertEqual(self.switch(True), (200, {"event_guests": True}))
        self.assertTrue(json.loads(self.servers[0].RequestHandlerClass.config_path.read_text())["event_guests"])
        self.assertEqual(self.visitor(guest)[0], 200)
        self.assertEqual(self.visitor(other)[0], 403)
        status = self.visitor(guest, "/api/status")[1]
        self.assertEqual((status["event_guests"], status["challenge_enabled"], status["admin_print"]), (True, True, False))
        self.assertEqual(self.visitor(guest, "/api/print", self.fine)[1]["code"], "guest_code_invalid")
        used = code()
        self.assertEqual(self.visitor(guest, "/api/print", {**self.fine, "challenge_code": used})[0], 202)
        self.assertEqual(self.visitor(guest, "/api/print", {**self.fine, "challenge_code": used})[0], 403)
        # The event may use the same private addresses as home: the code counts for everybody.
        self.assertEqual(self.visitor("192.168.1.5", "/api/print", self.fine)[0], 403)
        for path in ("/api/settings", "/api/history"):
            self.assertEqual(self.visitor(guest, path)[0], 403)
        self.assertEqual(self.switch(False)[0], 200)
        self.assertEqual(self.visitor(guest)[0], 403)
        self.assertEqual(self.visitor("192.168.1.5", "/api/print", self.fine)[0], 202)

    def test_event_range_reaches_guests_in_other_parts_of_the_event(self):
        self.event("151.218.232.0/22")
        self.conf["event_networks"] = ["151.218.0.0/16"]
        guest, outside = "151.218.131.197", "151.219.0.1"
        self.assertEqual(self.visitor(guest)[0], 403)       # the switch is still off
        self.switch(True)
        self.assertEqual(self.visitor(guest)[0], 200)
        self.assertEqual(self.visitor(guest, "/api/print", self.fine)[1]["code"], "guest_code_invalid")
        self.assertEqual(self.visitor(guest, "/api/settings")[0], 403)
        self.assertEqual(self.visitor(outside)[0], 403)

    def test_event_range_counts_only_while_the_station_is_in_it(self):
        self.event("203.0.113.0/24")
        self.conf["event_networks"] = ["151.218.0.0/16"]
        self.switch(True)
        self.assertEqual(self.visitor("151.218.131.197")[0], 403)

    def test_event_switch_belongs_to_the_paired_pt35(self):
        self.event()
        for request in (lambda: self.request("/api/event-guests", {"on": True}),
                        lambda: self.request("/api/event-guests", {"on": True}, admin=True),
                        lambda: self.visitor("192.168.1.5", "/api/event-guests", {"on": True})):
            self.assertEqual(request()[0], 403)
        self.assertEqual(self.switch("yes")[0], 400)
        self.assertFalse(self.conf["event_guests"])

    def test_wrong_codes_are_limited_per_visitor(self):
        code = self.event()
        self.switch(True)
        wrong = "000000" if code() != "000000" else "111111"
        for _ in range(app.WRONG_CODE_LIMIT):
            self.assertEqual(self.visitor("151.217.9.9", "/api/print", {**self.fine, "challenge_code": wrong})[0], 403)
        self.assertEqual(self.visitor("151.217.9.9", "/api/print", {**self.fine, "challenge_code": code()})[0], 429)
        self.assertEqual(self.visitor("151.217.9.8", "/api/print", {**self.fine, "challenge_code": code()})[0], 202)

    def test_https_page_is_no_way_around_the_guest_rule(self):
        self.event()
        stranger = {"X-Forwarded-For": "151.217.9.9", "X-Forwarded-Proto": "https"}
        with patch.object(app, "admin_allowed", return_value=False):
            self.assertEqual(self.request("/api/print", self.fine, admin=True, headers=stranger)[0], 403)
        self.assertEqual(self.request("/api/print", self.fine, admin=True, headers=stranger)[0], 202)

    def test_umlaut_fine_is_queued_and_audited(self):
        fine = {"name": "Jürg", "message": "Größe überschritten", "location": "Zürich"}
        status, result = self.request("/api/print", fine)
        self.assertEqual(status, 202, result)
        self.assertIn("Offender: Jürg", receipt_store.get_job(result["id"])["receipt"]["rendered_text"])
        self.assertIn("Größe".encode("cp850"), app.jobs.get_nowait()[1])

    def test_local_status_polls_are_not_logged(self):
        with patch("sys.stderr") as stderr:
            self.request("/api/status")
            self.assertFalse(stderr.write.called)
            self.request("/api/missing")
            self.assertTrue(stderr.write.called)

    def test_default_three_and_expired_pass(self):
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

    def test_pass_is_left_alone_while_no_code_is_required(self):
        token = self.issue()["token"]
        self.conf["challenge_enabled"] = False
        for value in (token, token, "outdated"):
            self.assertEqual(self.request("/api/print", {**self.fine, "print_pass": value})[0], 202)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)
        self.conf["challenge_enabled"] = True
        self.assertEqual(self.request("/api/print", {**self.fine, "print_pass": token})[0], 202)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 2)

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
        self.conf["challenge_enabled"] = True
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

    def test_queue_controls_are_https_admin_only_and_keep_private_history(self):
        token = self.issue()["token"]
        self.assertEqual(self.request("/api/queue")[0], 403)
        self.assertEqual(self.request("/api/queue", {"action": "clear_waiting"})[0], 403)
        self.enterContext(patch.object(app, "dispatch_paused", False))
        self.assertEqual(self.request("/api/queue", {"action": "pause"}, admin=True)[1], {"paused": True})
        accepted = self.request("/api/print", {**self.fine, "copies": 3, "print_pass": token})[1]["ids"]
        view = self.request("/api/queue", admin=True)[1]
        self.assertEqual([entry["position"] for entry in view["waiting"]], [1, 2, 3])
        self.assertNotIn(self.fine["message"], json.dumps(view))
        status, _ = self.request("/api/queue", {"action": "cancel", "id": accepted[1]}, admin=True)
        self.assertEqual(status, 200)
        self.assertEqual(receipt_store.passes()[0]["remaining"], 1)
        self.assertEqual(self.request("/api/queue", {"action": "cancel", "id": accepted[1]}, admin=True)[0], 409)
        view = self.request("/api/queue", admin=True)[1]
        self.assertEqual(view["results"][0]["state"], "cancelled")
        self.assertEqual(view["waiting"][0]["copies"], 3)
        self.assertEqual(self.request("/api/queue", {"action": "clear_waiting"}, admin=True)[1]["cancelled"],
                         [accepted[0], accepted[2]])
        self.assertEqual(receipt_store.passes()[0]["remaining"], 3)
        self.assertEqual(app.jobs.unfinished_tasks, 0)
        self.request("/api/queue", {"action": "clear_results"}, admin=True)
        self.assertEqual(self.request("/api/queue", admin=True)[1]["results"], [])
        self.assertEqual(len(receipt_store.list_jobs()), 3)
        self.assertEqual(self.request("/api/queue", {"action": "resume"}, admin=True)[1], {"paused": False})

    def test_active_calibration_transfer_failure_releases_busy_and_recovery_releases_wire(self):
        self.enterContext(patch.object(app, "dispatch_paused", False))
        self.enterContext(patch.object(app, "printer", app.printer_status.Monitor()))
        self.conf["dry_run"] = False
        with patch.object(app, "printer_snapshot", return_value={"connection": "ready"}):
            self.assertEqual(self.request("/api/qr/calibration", {"chart": "thermal"}, admin=True)[0], 202)
            failure = RuntimeError("Simulated optional telemetry failure")
            def uncertain(*args):
                app.mark_printer_uncertain()
                raise TimeoutError("Simulated Epson confirmation timeout")
            with patch.object(app, "send_printer", side_effect=uncertain) as send,                  patch.object(app, "pet_report", side_effect=failure):
                app.work_one()
                send.assert_called_once()
            self.assertFalse(app.printing_now)
            self.assertEqual(app.jobs.unfinished_tasks, 0)
            self.assertTrue(app.printer_recovery_required())
            self.assertIn("outcome uncertain", self.request("/api/queue", admin=True)[1]["results"][0]["error"])
            self.assertEqual(self.request("/api/printer/recovered", {}, admin=True)[0], 200)
            self.assertFalse(app.printer_recovery_required())
            with patch.object(app, "connect_printer", side_effect=AssertionError("Wire leaked")):
                self.assertTrue(app.printer.wire.acquire(timeout=.2))
                app.printer.wire.release()
            self.assertEqual(self.request("/api/qr/calibration", {"chart": "ruler"}, admin=True)[0], 202)
            with patch.object(app, "send_printer", return_value=True) as send:
                app.work_one()
                send.assert_called_once()
            self.assertEqual(self.request("/api/queue", admin=True)[1]["results"][0]["state"], "completed")

    def test_queue_claim_wins_race_against_cancellation_and_only_waiting_is_refunded(self):
        token = self.issue()["token"]
        self.enterContext(patch.object(app, "dispatch_paused", True))
        ids = self.request("/api/print", {**self.fine, "copies": 2, "print_pass": token})[1]["ids"]
        started, finish = threading.Event(), threading.Event()
        def transfer(*args):
            started.set()
            if not finish.wait(3):
                raise TimeoutError("Test did not release the transfer")
            return True
        with patch.object(app, "send_printer", side_effect=transfer):
            app.work_one()
            self.assertFalse(started.is_set())
            self.request("/api/queue", {"action": "resume"}, admin=True)
            runner = threading.Thread(target=app.work_one)
            runner.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertEqual(self.request("/api/queue", admin=True)[1]["active"]["id"], ids[0])
                self.assertEqual(self.request("/api/queue", {"action": "cancel", "id": ids[0]}, admin=True)[0], 409)
                self.assertEqual(self.request("/api/queue", {"action": "clear_waiting"}, admin=True)[1]["cancelled"], ids[1:])
                self.assertEqual(receipt_store.passes()[0]["remaining"], 2)
            finally:
                finish.set()
                runner.join(3)
        self.assertFalse(runner.is_alive())
        self.assertEqual(app.jobs.unfinished_tasks, 0)

    def test_restart_allowlist_and_active_print_confirmation(self):
        self.enterContext(patch.object(app, "dispatch_paused", False))
        self.enterContext(patch.object(app, "printing_now", True))
        with patch.object(app.station_services, "restart") as restart:
            path = "/api/services/restart"
            self.assertEqual(self.request("/api/services")[0], 403)
            self.assertEqual(self.request(path, {"target": "station"})[0], 403)
            self.assertEqual(self.request(path, {"target": "sshd.service"}, admin=True)[0], 400)
            self.assertEqual(self.request(path, {"target": ["station"]}, admin=True)[0], 400)
            self.assertEqual(self.request(path, {"target": "all"}, admin=True)[1]["code"], "active_transfer")
            restart.assert_not_called()
            self.assertEqual(self.request(path, {"target": "display"}, admin=True)[0], 202)
            self.assertFalse(app.dispatch_paused)
            self.assertEqual(self.request(path, {"target": "station", "interrupt": True}, admin=True)[0], 202)
            self.assertTrue(app.dispatch_paused)
            self.assertEqual([call.args[0] for call in restart.call_args_list], ["display", "station"])

    def test_service_restart_never_passes_request_data_as_a_command_or_unit(self):
        manager = app.station_services
        with patch.object(manager, "POLICY") as policy, patch.object(manager.subprocess, "run") as run:
            policy.is_file.return_value = True
            manager.restart("nfc")
            self.assertEqual(run.call_args.args[0], [manager.SYSTEMCTL, "--no-ask-password", "--no-block",
                                                    "restart", "fmi-print-nfc.service"])
            self.assertTrue(run.call_args.kwargs["check"])
            for invalid in ("--user", "fmi-print-display.service", "x; shutdown", {}, None):
                with self.assertRaises(ValueError):
                    manager.restart(invalid)
            run.assert_called_once()

    def test_startup_settles_waiting_and_interrupted_transfers_without_reprinting(self):
        token = self.issue()["token"]
        ids = self.request("/api/print", {**self.fine, "copies": 3, "print_pass": token})[1]["ids"]
        receipt_store.mark_dispatched(ids[0])
        app.mark_printer_uncertain()
        receipt_store.abandon_interrupted_jobs()
        receipt_store.abandon_interrupted_jobs()
        states = {job["id"]: job["state"] for job in receipt_store.queue_results()}
        self.assertEqual(states, {ids[0]: "failed", ids[1]: "cancelled", ids[2]: "cancelled"})
        self.assertEqual(receipt_store.passes()[0]["remaining"], 2)
        self.assertTrue(app.printer_recovery_required())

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
