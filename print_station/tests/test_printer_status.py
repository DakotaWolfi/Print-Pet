import socket
from threading import Event, Thread
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import app
from printer_status import AdapterUnavailable, Monitor, Reader, classify, confirm_process, identify, realtime


class Epson:
    def __init__(self, offline=0x12, paper=0x12):
        self.responses = bytearray()
        self.writes = []
        self.closed = False
        self.answers = {
            b"\x10\x04\x01": bytes([0x1a if offline != 0x12 else 0x12]),
            b"\x10\x04\x02": bytes([offline]),
            b"\x10\x04\x03": b"\x12",
            b"\x10\x04\x04": bytes([paper]),
            b"\x1da\x0e": b"\x10\x00\x00\x00",
            b"\x1dIC": b"_TM-T88VI\0",
            b"\x1dIA": b"\x10\0\0\0_40.20 ESC/POS\0",
            b"\x1dIB": b"_EPSON\0",
            b"\x1dI\x01": b"\x01",
        }
        for n, value in ((148, b"120"), (149, b"51"), (178, b"12000"), (198, b"75")):
            self.answers[b"\x1dg2\0" + bytes([n, 0])] = b"_" + value + b"\0"

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def settimeout(self, timeout):
        self.timeout = timeout

    def sendall(self, data):
        self.writes.append(data)
        self.responses.extend(self.answers.get(data, b""))

    def recv(self, _):
        if not self.responses:
            raise socket.timeout()
        data = bytes(self.responses[:2])
        del self.responses[:2]
        return data


class PrinterStatusTests(unittest.TestCase):
    def test_identification_partial_responses_and_unsolicited_status(self):
        connection = Epson()
        result = Monitor().refresh(lambda: (connection, {"ip": "10.88.77.30"}), "first", full=True)
        self.assertEqual(result["connection"], "ready")
        self.assertEqual(result["model"], "TM-T88VI")
        self.assertEqual(result["model_id"], 1)
        self.assertEqual(result["firmware"], "40.20 ESC/POS")
        self.assertTrue(result["asb"])
        self.assertEqual(result["counters"]["cuts"], 12000)
        self.assertEqual(result["paper_feed_m"], .51)
        self.assertTrue(connection.closed)

    def test_realtime_cover_and_paper_out(self):
        connection = Epson(offline=0x16, paper=0x72)
        reader = Reader(connection)
        realtime(reader)
        self.assertEqual(classify(reader.status), "cover_open")
        connection = Epson(offline=0x32, paper=0x72)
        reader = Reader(connection)
        realtime(reader)
        self.assertEqual(classify(reader.status), "paper_empty")

    def test_near_end_and_malformed_sensor_pair(self):
        for paper, near in ((0x1e, True), (0x12, False), (0x16, None)):
            connection = Epson(paper=paper)
            reader = Reader(connection)
            realtime(reader)
            self.assertIs(reader.status["paper_near_end"], near)

    def test_unsupported_response_and_timeout_stay_unknown(self):
        mock = Epson()
        mock.answers.clear()
        result = Monitor().refresh(lambda: (mock, {}), "first")
        self.assertEqual(result["connection"], "unknown")
        self.assertTrue(result["reachable"])
        self.assertNotIn("paper_out", result)
        self.assertNotIn("last_print", {key for key, value in result.items() if value})

    def test_eof_closes_cleanly_and_stays_unknown(self):
        mock = Epson()
        mock.recv = lambda size: b""
        result = Monitor().refresh(lambda: (mock, {}), "first")
        self.assertEqual(result["connection"], "unknown")
        self.assertTrue(mock.closed)

    def test_unavailable_adapter_and_disconnected_printer(self):
        def unplugged():
            raise AdapterUnavailable()
        def disconnected():
            raise ConnectionRefusedError()
        monitor = Monitor()
        self.assertEqual(monitor.refresh(unplugged, "unplugged")["connection"], "adapter_unavailable")
        self.assertEqual(monitor.refresh(disconnected, "disconnected")["connection"], "printer_unreachable")
        self.assertEqual(monitor.refresh(lambda: (Epson(), {}), "recovered")["connection"], "ready")
        self.assertIsNotNone(monitor.data["recovered_at"])

    def test_unknown_model_does_not_issue_extra_counters(self):
        connection = Epson()
        connection.answers[b"\x1dIC"] = b"_OTHER\0"
        result = {"counters": {}}
        identify(Reader(connection), result)
        self.assertEqual(result["model"], "OTHER")
        self.assertEqual(result["counters"], {})
        self.assertFalse(any(item.startswith(b"\x1dg2") for item in connection.writes))

    def test_diagnostics_cannot_interleave_with_print_wire(self):
        monitor = Monitor()
        started = Event()
        release = Event()

        def print_stream():
            with monitor.wire:
                started.set()
                release.wait(2)

        thread = Thread(target=print_stream)
        thread.start()
        try:
            self.assertTrue(started.wait(1))
            def should_not_connect():
                raise AssertionError("diagnostics attempted a concurrent connection")
            self.assertEqual(monitor.refresh(should_not_connect, "printer")["connection"], "busy")
        finally:
            release.set()
            thread.join(2)

    def test_process_confirmation_ignores_older_id_and_asb_frames(self):
        mock = Epson()
        mock.responses.extend(b'7"old1\0\x10\0\0\0' + b'7"abcd\0')
        confirm_process(mock, b"abcd")

    def test_failed_confirmation_keeps_recovery_marker_and_never_retries(self):
        address = {"ip": "10.88.77.30"}
        monitor = Monitor()
        monitor.data.update(model="TM-T88VI", **address)
        connection = Epson()
        with TemporaryDirectory() as tmp, patch.object(app, "printer", monitor), \
             patch.object(app, "PRINTER_RECOVERY_PATH", Path(tmp) / "required"), \
             patch.object(app, "connect_printer", return_value=(connection, address)) as connect:
            with self.assertRaises(TimeoutError):
                app.send_printer(b"Test ticket\n", dict(app.DEFAULT, dry_run=False))
            self.assertTrue(app.printer_recovery_required())
            self.assertEqual(len(connection.writes), 1)
            self.assertIn(b"\x1d(H\x06\x0000", connection.writes[0])
            with self.assertRaises(app.printer_status.PrinterError):
                app.send_printer(b"Next ticket\n", dict(app.DEFAULT, dry_run=False))
            connect.assert_called_once()
            self.assertIsNone(monitor.data.get("last_print"))

    def test_recovery_marker_prevents_diagnostic_commands(self):
        with patch.object(app, "printer_recovery_required", return_value=True), patch.object(app, "connect_printer") as connect:
            state = app.printer_snapshot(dict(app.DEFAULT, dry_run=False), refresh=True)
            self.assertEqual(state["connection"], "recovery_required")
            connect.assert_not_called()


class DedicatedRouteTests(unittest.TestCase):
    def test_refuses_unrelated_network_even_when_statically_configured(self):
        conf = dict(app.DEFAULT, printer_mac=app.EPSON_MAC)
        with patch.object(app, "printer_interface", return_value="enx00e04c1f0e50"), \
             patch.object(app, "printer_destination", return_value=("192.168.1.40", 9100)), \
             patch.object(app.socket, "socket") as sock:
            with self.assertRaises(app.printer_status.PrinterError):
                app.connect_printer(conf)
            sock.assert_not_called()

    def test_refuses_route_pointing_to_wifi(self):
        conf = dict(app.DEFAULT, printer_mac=app.EPSON_MAC)
        with patch.object(app, "printer_interface", return_value="enx00e04c1f0e50"), \
             patch.object(app, "printer_destination", return_value=("10.88.77.30", 9100)), \
             patch.object(app.subprocess, "check_output", return_value='[{"dev":"wlan0","prefsrc":"10.88.77.1"}]'), \
             patch.object(app.socket, "socket") as sock:
            with self.assertRaises(app.printer_status.PrinterError):
                app.connect_printer(conf)
            sock.assert_not_called()

    def test_connect_binds_to_replacement_adapter(self):
        conf = dict(app.DEFAULT, printer_mac=app.EPSON_MAC)
        interface = "enx00e04c1f0e50"
        with patch.object(app, "printer_interface", return_value=interface), \
             patch.object(app, "printer_destination", return_value=("10.88.77.30", 9100)), \
             patch.object(app.subprocess, "check_output", return_value='[{"dev":"enx00e04c1f0e50","prefsrc":"10.88.77.1"}]'), \
             patch.object(app.socket, "socket") as sock:
            target, details = app.connect_printer(conf)
            target.setsockopt.assert_called_once_with(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode()+b"\0")
            target.bind.assert_called_once_with(("10.88.77.1", 0))
            target.connect.assert_called_once_with(("10.88.77.30", 9100))
            self.assertEqual(details["mac"], app.EPSON_MAC)
