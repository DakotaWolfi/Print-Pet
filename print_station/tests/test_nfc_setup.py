import contextlib
import io
import json
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "print_station"), str(ROOT / "nfc")]
for name, members in {"smbus2": ("SMBus", "i2c_msg"), "nfcv_dump": ("Reader", "decode_response"),
                      "nfcv_scan": ("encode_vcd",)}.items():
    try:
        __import__(name)
    except ImportError:         # NFC hardware modules, not needed here
        sys.modules[name] = types.SimpleNamespace(**{member: type(member, (), {}) for member in members})
import mailbox_host
import print_pet_mailbox
import pt35_wifi
import station_setup
from mailbox_protocol import pack, unpack
from setup_link import Client, Station

KEY = b"K" * 32
SECRET = "p;ss w\\rd: ä"
WIFI = {"do": "wifi", "ssid": "Den: 5G", "kind": "password", "password": SECRET}


class FakeNmcli:
    """NetworkManager with one known network."""

    def __init__(self, works=True):
        self.works, self.calls, self.current, self.gone = works, [], "home", []

    def __call__(self, *command, timeout=10):
        self.calls.append(command)
        line = " ".join(command)
        if command[0] == "ip":
            return json.dumps([{"addr_info": [{"family": "inet", "local": "151.217.1.2" if self.current != "home" else "192.168.200.7"}]}])
        if command[0] == "timedatectl":
            return "no\n"
        if "--active" in line:
            return f"Wired connection 1:enx0\n{self.current}:wlan0\nlo:lo\n"
        if "wifi list" in line:
            return "Den\\: 5G:80:WPA2\n40C3:60:WPA3 802.1X\nDen\\: 5G:30:WPA2\n:90:WPA2\n40C3-open:55:OWE-TM\n"
        if "NAME,TYPE" in line:
            return "home:802-11-wireless\nprintpet-old:802-11-wireless\nWired connection 1:802-3-ethernet\n"
        if "802-11-wireless.ssid" in line:
            return "Den: 5G\n"
        if " up " in line:
            if command[-1] != "home" and not self.works:
                raise RuntimeError("Error: Connection activation failed: Secrets were required")
            self.current = command[-1]
        if " delete " in line:
            self.gone.append(command[-1])
        return ""


class SetupTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.caddy = self.folder / "Caddyfile"
        self.caddy.write_text("http://old.example {\n}\n\nhttps://192.168.200.7 {\n    tls internal\n}\n")
        self.nmcli = FakeNmcli()
        for change in (patch.object(station_setup, "run", self.nmcli),
                       patch.object(station_setup, "PROFILES", self.folder),
                       patch.object(station_setup, "CADDYFILE", self.caddy),
                       patch.object(station_setup.time, "clock_settime", create=True),
                       patch.object(station_setup.time, "CLOCK_REALTIME", 0, create=True),
                       patch.object(station_setup, "LOG")):
            change.start()
            self.addCleanup(change.stop)
        self.setup_station = station_setup.Setup()
        self.station = Station(self.setup_station)
        self.air, self.lose = [], 0

    def exchange(self, packet, key=KEY):
        """The tag: everything on the air is recorded, every packet passes the size limit."""
        message = unpack(packet)
        if message["t"] == "status":
            return {"ok": True, "id": message["id"]}
        reply = pack("reply", message["id"], **self.station.process(message, key))
        self.air += [packet, reply]
        if self.lose:
            self.lose -= 1
            raise TimeoutError("lost")
        return unpack(reply)

    def pt35(self, wish, exchange=None, key=KEY):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = print_pet_mailbox.setup(exchange or self.exchange, key, wish if isinstance(wish, list) else [wish], pause=lambda _: time.sleep(.01))
        said = [json.loads(line[6:]) for line in out.getvalue().splitlines() if line.startswith("SETUP ")]
        self.steps = [line for line in said if "step" in line or "contact" in line]
        return code, [line for line in said if line not in self.steps]

    def test_connects_and_reports_the_new_address(self):
        code, said = self.pt35(WIFI)
        self.assertEqual((code, said[-1]["connected"], said[-1]["ip"]), (0, True, "151.217.1.2"))
        contents = next(self.folder.glob("printpet-*.nmconnection")).read_text(encoding="utf-8")
        self.assertIn("psk=p;ss\\sw\\\\rd:\\sä\n", contents)
        self.assertIn("ssid=68;101;110;58;32;53;71;\n", contents)
        self.assertEqual(self.nmcli.gone, ["printpet-old"])
        self.assertIn("https://151.217.1.2 {", self.caddy.read_text())
        self.assertIn("http://old.example {", self.caddy.read_text())

    def test_password_is_neither_on_the_air_nor_on_a_command_line(self):
        self.pt35({**WIFI, "password": "howlhowlhowl"})
        self.assertNotIn(b"howl", b"".join(self.air))
        self.assertNotIn("howl", str(self.nmcli.calls))

    def test_failure_returns_to_the_previous_wifi(self):
        self.nmcli.works = False
        code, said = self.pt35(WIFI)
        self.assertEqual(code, 2)
        self.assertIn("wrong password", said[-1]["error"])
        self.assertIn("Back on the previous", said[-1]["error"])
        self.assertEqual(self.nmcli.current, "home")
        self.assertEqual(len(self.nmcli.gone), 1)
        self.assertTrue(self.nmcli.gone[0].startswith("printpet-"))
        self.assertIn("https://192.168.200.7 {", self.caddy.read_text())

    def open_wifi(self, joins):
        """Connect to an open network that lets in only profiles for which joins(contents) is true."""
        tried = []
        def run(*command, timeout=10):
            if " up " in " ".join(command) and command[-1] != "home":
                contents = (self.folder / (command[-1] + ".nmconnection")).read_text(encoding="utf-8")
                tried.append("key-mgmt=owe" in contents)
                if not joins(contents):
                    raise RuntimeError("Error: Connection activation failed: The Wi-Fi network could not be found")
            return self.nmcli(*command, timeout=timeout)
        with patch.object(station_setup, "run", run):
            code, said = self.pt35({"do": "wifi", "ssid": "40C3-open", "kind": "open"})
        return code, said, tried

    def test_enhanced_open(self):
        code, said, tried = self.open_wifi(lambda contents: "key-mgmt=owe\npmf=3\n" in contents)
        self.assertEqual((code, said[-1]["connected"], tried), (0, True, [True]))

    def test_plain_open_after_enhanced_open(self):
        code, said, tried = self.open_wifi(lambda contents: "[wifi-security]" not in contents)
        self.assertEqual((code, said[-1]["connected"], tried), (0, True, [True, False]))
        self.assertTrue(self.nmcli.gone[0].startswith("printpet-"))

    def test_open_wifi_that_is_not_there(self):
        code, said, tried = self.open_wifi(lambda contents: False)
        self.assertEqual((code, tried, self.nmcli.current), (2, [True, False], "home"))
        self.assertIn("does not find this network", said[-1]["error"])
        self.assertIn("Back on the previous", said[-1]["error"])
        self.assertNotIn("password", said[-1]["error"])
        self.assertEqual(len(self.nmcli.gone), 2)

    def test_only_own_profiles_are_removed_and_the_cable_is_left_alone(self):
        self.pt35(WIFI)
        self.assertTrue(all(name.startswith("printpet-") for name in self.nmcli.gone))
        self.assertFalse([call for call in self.nmcli.calls if "Wired connection 1" in call])

    def test_search(self):
        code, said = self.pt35({"do": "scan"})
        self.assertEqual(code, 0)
        self.assertEqual(said[-1]["networks"], [["Den: 5G", 80, "password"], ["40C3", 60, "enterprise"], ["40C3-open", 55, "open"]])

    def test_congress_profile(self):
        text = station_setup.profile({"ssid": "40C3", "kind": "enterprise", "user": "guest", "password": "x",
                                      "server": "radius.c3noc.net"}, "printpet-1")
        for line in ("key-mgmt=wpa-eap", "eap=ttls;", "phase2-auth=pap", "altsubject-matches=DNS:radius.c3noc.net;", "identity=guest"):
            self.assertIn(line + "\n", text)

    def test_line_breaks_cannot_add_settings(self):
        for change in ({"ssid": "a\n[x]"}, {"password": "12345678\nx=1"}, {"kind": "vpn"}, {"password": "short"}, {"password": None}):
            with self.assertRaises(ValueError):
                station_setup.profile({**WIFI, **change}, "printpet-1")
            self.assertEqual(self.pt35({**WIFI, **change})[0], 2)
        self.assertEqual(list(self.folder.glob("*.nmconnection")), [])

    def test_other_key_gets_nothing(self):
        code, said = self.pt35(WIFI, key=b"Z" * 32)
        self.assertEqual((code, said[-1]["error"]), (2, "Wrong owner key"))
        self.assertEqual(self.nmcli.calls, [])
        code, said = self.pt35(WIFI, exchange=lambda packet: self.exchange(packet, key=None))
        self.assertEqual((code, said[-1]["error"]), (2, "NFC not paired"))

    def test_recording_cannot_be_replayed(self):
        self.pt35({"do": "scan"})
        recorded, before = self.air[::2], len(self.nmcli.calls)
        for packet in recorded:
            message = unpack(packet)
            self.station.process(message, KEY)
        self.assertEqual(len(self.nmcli.calls), before)

    def test_five_good_tests_in_a_row_before_anything_is_sent(self):
        results = iter([False, False, True, True, False] + [True] * 5)
        def exchange(packet):
            if unpack(packet)["t"] == "status" and not next(results):
                raise TimeoutError("no tag")
            return self.exchange(packet)
        self.assertEqual(self.pt35({"do": "info"}, exchange=exchange)[0], 0)
        steps = [(step["step"], step.get("good")) for step in self.steps]
        self.assertEqual(steps[:9], [("search", None), ("test", 1), ("test", 2), ("search", None),
                                     *(("test", good) for good in range(1, 6))])
        self.assertEqual({step for step, _ in steps[9:]}, {"send"})
        self.assertIsNone(next(results, None))

    def test_no_tag_changes_nothing(self):
        def exchange(packet):
            raise TimeoutError("no tag")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = print_pet_mailbox.setup(exchange, KEY, [WIFI], pause=lambda _: None, search=.05)
        self.assertEqual(code, 2)
        self.assertIn("Nothing was changed", out.getvalue())

    def test_contact_lost_while_sending_carries_on(self):
        calls = []
        def exchange(packet):
            calls.append(packet)
            if 10 < len(calls) < 40:
                raise TimeoutError("moved away")
            return self.exchange(packet)
        code, said = self.pt35(WIFI, exchange=exchange)
        self.assertEqual((code, said[-1]["connected"]), (0, True))
        self.assertEqual([step["contact"] for step in self.steps if "contact" in step], [False, True])
        self.assertEqual(len(list(self.folder.glob("*.nmconnection"))), 1)

    def test_guest_switch_and_wifi_in_one_go(self):
        order = []
        self.setup_station.guests = lambda on: order.append((on, self.nmcli.current)) or True
        code, said = self.pt35([{"do": "guests", "on": True}, WIFI])
        self.assertEqual((code, said[-1]["connected"]), (0, True))
        self.assertEqual(order[0], (True, "home"))

    def test_pt35_searches_itself(self):
        self.assertEqual([entry[0] for entry in pt35_wifi.networks()], ["Den: 5G", "40C3", "40C3-open"])
        self.assertNotIn("ifname", self.nmcli.calls[-1])
        self.assertEqual(self.air, [])

    def test_pt35_knows_saved_networks(self):
        def run(*command, timeout=10):
            line = " ".join(command)
            if "NAME,TYPE" in line:
                return "Den\\: 5G:802-11-wireless\nlo:loopback\ncongress:802-11-wireless\n"
            name = command[-1]
            return {("802-11-wireless.ssid", "Den: 5G"): "Den: 5G", ("802-11-wireless.ssid", "congress"): "40C3",
                    ("802-11-wireless-security.psk", "Den: 5G"): "pass: word ", ("802-1x.identity", "congress"): "wolf",
                    ("802-1x.password", "congress"): "x",
                    ("802-1x.altsubject-matches", "congress"): "DNS:radius.c3noc.net"}[command[5], name] + "\n"
        with patch.object(station_setup, "run", run):
            self.assertEqual(pt35_wifi.saved("Den: 5G", "password"), {"password": "pass: word "})
            self.assertEqual(pt35_wifi.saved("40C3", "enterprise"),
                             {"user": "wolf", "password": "x", "server": "radius.c3noc.net"})
            self.assertEqual(pt35_wifi.saved("elsewhere", "password"), {})
            self.assertEqual(pt35_wifi.saved("40C3-open", "open"), {})

    def test_guest_switch(self):
        asked = []
        self.setup_station.guests = lambda on: asked.append(on) or bool(on)
        self.assertEqual(self.pt35({"do": "guests", "on": True}), (0, [{"guests": True}]))
        self.assertEqual(self.pt35({"do": "guests", "on": "yes"})[0], 2)
        self.assertEqual(asked, [True])

    def test_longest_request_fits(self):
        wish = {"do": "wifi", "ssid": "s" * 32, "kind": "enterprise", "user": "u" * 100, "password": "p" * 100, "server": "r" * 96 + ".net"}
        self.assertEqual(self.pt35(wish)[0], 0)
        self.assertLessEqual(max(map(len, self.air)), 112)

    def test_clock_is_only_set_forward_and_without_network_time(self):
        clock = station_setup.time.clock_settime
        self.assertFalse(station_setup.set_clock(int(time.time()) - 500))
        self.assertFalse(station_setup.set_clock("soon"))
        clock.assert_not_called()
        self.assertTrue(station_setup.set_clock(int(time.time()) + 500))
        clock.assert_called_once()

    def test_address_is_restored_when_caddy_refuses(self):
        before = self.caddy.read_text()
        def run(*command, timeout=10):
            if command[0] == "systemctl":
                raise RuntimeError("reload failed")
            return json.dumps([{"addr_info": [{"family": "inet", "local": "10.0.0.9"}]}])
        with patch.object(station_setup, "run", run), self.assertRaises(RuntimeError):
            station_setup.follow_address()
        self.assertEqual(self.caddy.read_text(), before)

    def test_through_the_mailbox_service_with_lost_replies(self):
        """The real main loop; a lost reply is asked for again and nothing runs twice."""
        inbox, outbox, lost = [], [], []

        class Stop(BaseException):
            pass

        def exchange(packet):
            inbox.append(packet)
            for _ in range(500):
                if outbox:
                    reply = outbox.pop()
                    if len(lost) < 5 and packet not in lost and unpack(packet)["t"] != "status":
                        lost.append(packet)
                        raise TimeoutError("lost")
                    return unpack(reply)
                time.sleep(.005)
            raise TimeoutError("no reply")

        stop = []
        def receive(_bus):
            if stop:
                raise Stop
            return inbox.pop() if inbox else None

        import threading
        def host():
            with contextlib.suppress(Stop):
                mailbox_host.main()
        with patch.object(sys, "argv", ["mailbox_host.py", "--poll-interval", "0.1"]), \
                patch.object(mailbox_host, "read_key", return_value=KEY), patch.object(mailbox_host, "SMBus"), \
                patch.object(mailbox_host, "setup"), patch.object(mailbox_host, "receive", receive), \
                patch.object(mailbox_host, "respond", lambda _bus, data: outbox.append(data) or True), \
                patch.object(mailbox_host, "pet_report"), patch.object(mailbox_host, "keep_address"), \
                patch.object(mailbox_host, "ReplayGuard"), \
                patch.object(mailbox_host, "http_json", return_value={"event_guests": True}):
            thread = threading.Thread(target=host, daemon=True)
            thread.start()
            code, said = self.pt35({"do": "info"}, exchange=exchange)
            stop.append(True)
            thread.join(5)
        self.assertEqual((code, said), (0, [{"ssid": "Den: 5G", "ip": "192.168.200.7", "guests": True, "job": {"name": "", "state": "idle"}}]))
        self.assertEqual(len(lost), 5)
        self.assertEqual(len([call for call in self.nmcli.calls if "--active" in call]), 1)


if __name__ == "__main__":
    unittest.main()
