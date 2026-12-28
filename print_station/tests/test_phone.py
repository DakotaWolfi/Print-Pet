from array import array
from contextlib import closing
import json
import math
from pathlib import Path
import queue
import re
import socket
import sqlite3
import struct
import tempfile
import threading
import time
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

import app
import challenge
import phone
import phone_sip as sip
import receipt_store


def sound(frequencies, seconds, level=6000):
    return array("h", [int(sum(level * math.sin(2 * math.pi * f * i / 8000) for f in frequencies))
                       for i in range(int(8000 * seconds))])


class AudioTests(unittest.TestCase):
    def test_g711_round_trip(self):
        samples = array("h", range(-32768, 32768, 11))
        for kind in (0, 8):
            for before, after in zip(samples, sip.decode(kind, sip.encode(kind, samples))):
                self.assertLessEqual(abs(before - after), max(16, abs(before) * 0.06))
        self.assertEqual(sip.decode(8, b"\xd5\x55"), array("h", [8, -8]))
        self.assertEqual(sip.decode(0, b"\xff\x00"), array("h", [0, -32124]))

    def test_keypad_tones_in_the_audio(self):
        reader, keys = sip.ToneReader(), ""
        for pair in ((697, 1209), (697, 1209), (941, 1477), (770, 1336)):
            samples = sound(pair, 0.12) + array("h", bytes(1600))
            keys += "".join(reader.feed(samples[i:i + 160]) for i in range(0, len(samples), 160))
        self.assertEqual(keys, "11#5")
        speech = sound((180, 360, 540, 720, 1300, 2100), 1, 3000)
        self.assertFalse(any(reader.feed(speech[i:i + 160]) for i in range(0, len(speech), 160)))

    def test_resample_keeps_pitch_and_length(self):
        for source, target in ((22050, 8000), (8000, 16000)):
            samples = array("h", [int(9000 * math.sin(2 * math.pi * 440 * i / source)) for i in range(source)])
            out = phone.resample(samples, source, target)
            self.assertAlmostEqual(len(out), target, delta=2)
            crossings = sum(a < 0 <= b for a, b in zip(out, out[1:]))
            self.assertAlmostEqual(crossings, 440, delta=2)


class MessageTests(unittest.TestCase):
    def test_login_answer_from_the_standard(self):
        with patch.object(sip.secrets, "token_hex", return_value="0a4f113b"):
            text = sip.authorization('Digest realm="testrealm@host.com", qop="auth,auth-int", '
                                     'nonce="dcd98b7102dd2f0e8b11d0f600bfb0c093", opaque="5ccc069c403ebaf9f0171e9517f40e41"',
                                     "GET", "/dir/index.html", "Mufasa", "Circle Of Life")
        self.assertIn('response="6629fae49393a05397450978507c4ef1"', text)
        with self.assertRaises(ValueError):
            sip.authorization('Digest realm="a", nonce="b", algorithm=SHA-256', "GET", "/", "a", "b")

    def test_caller_number(self):
        def number(*headers):
            return sip.caller_number(sip.Message("INVITE sip:1 SIP/2.0", list(headers)))
        self.assertEqual(number(("from", '"Wolf <x>" <sip:4242@example.org>;tag=1')), "4242")
        self.assertEqual(number(("from", '"a \\" <sip:1@x>" <sip:4242@example.org>;tag=1')), "4242")
        self.assertEqual(number(("from", "<sip:anonymous@anonymous.invalid>;tag=1")), "")
        self.assertEqual(number(("from", "<sip:1@x>"), ("p-asserted-identity", "<tel:+49401234;x=1>")), "+49401234")
        self.assertEqual(number(("from", "<sip:12\u200b34\n56@x>")), "123456")

    def test_offers(self):
        offer = (b"v=0\r\nc=IN IP4 10.0.0.9\r\nm=video 9 RTP/AVP 96\r\nm=audio 4000 RTP/AVP 9 0 8 97\r\n"
                 b"a=rtpmap:97 telephone-event/8000\r\n")
        media = sip.read_sdp(offer)
        self.assertEqual((media.host, media.port, media.codec, media.event), ("10.0.0.9", 4000, 0, 97))
        answer = sip.write_sdp("10.0.0.1", 5004, media).decode()
        self.assertIn("m=video 0 RTP/AVP 96\r\nm=audio 5004 RTP/AVP 0 97\r\n", answer)
        self.assertIsNone(sip.read_sdp(offer.replace(b"m=audio 4000 RTP/AVP", b"m=audio 4000 RTP/SAVP")))
        self.assertIsNone(sip.read_sdp(b"garbage"))


class Server:
    """A phone server on localhost: login with password, then calls the Print Pet."""

    def __init__(self):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.settimeout(5)
        self.port = self.sock.getsockname()[1]
        self.phone = None

    def receive(self, want=""):
        while True:
            data, self.phone = self.sock.recvfrom(65535)
            if data.strip():
                message = sip.parse(data)
                if not want or want in message.start:
                    return message

    def reply(self, request, status, *headers):
        out = [("Via", request.get("via") + ";received=127.0.0.1"), ("From", request.get("from")), ("To", request.get("to") + ";tag=s"),
               ("Call-ID", request.get("call-id")), ("CSeq", request.get("cseq")), *headers]
        self.sock.sendto(sip.build("SIP/2.0 " + status, out), self.phone)

    def login(self):
        first = self.receive("REGISTER")
        self.reply(first, "401 Unauthorized", ("WWW-Authenticate", 'Digest realm="r", nonce="n", qop="auth"'))
        second = self.receive("REGISTER")
        self.reply(second, "200 OK", ("Contact", second.get("contact") + ";expires=120"))
        return first, second

    def send(self, method, call="c1", seq=1, body=b"", number="4242", to_tag="", sock=None, headers=()):
        (sock or self.sock).sendto(sip.build(f"{method} sip:100@127.0.0.1 SIP/2.0", [
            ("Via", f"SIP/2.0/UDP 127.0.0.1:{self.port};branch=z9hG4bK{call}{method}{seq};rport"),
            ("From", f"<sip:{number}@127.0.0.1>;tag=f"), ("To", "<sip:100@127.0.0.1>" + (f";tag={to_tag}" if to_tag else "")),
            ("Contact", f"<sip:{number}@127.0.0.1:{self.port}>"), ("Call-ID", call), ("CSeq", f"{seq} {method}"),
            *headers], body), self.phone)


class CallTests(unittest.TestCase):
    def setUp(self):
        self.server = Server()
        self.addCleanup(self.server.sock.close)
        self.calls, self.release = queue.Queue(), threading.Event()

        def on_call(call):
            self.calls.put(call)
            self.release.wait(8)
        self.phone = sip.Phone("127.0.0.1", "100", "secret", on_call, port=self.server.port, bind="127.0.0.1")
        self.phone.start()
        self.logins = self.server.login()
        self.assertTrue(self.phone.registered.wait(3))
        self.rtp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.rtp.bind(("127.0.0.1", 0))
        self.rtp.settimeout(3)
        self.addCleanup(self.rtp.close)

        def stop():
            self.release.set()
            self.phone.registered.clear()
            self.phone.closed.set()
            self.phone.call = None
            self.phone.sock.close()
        self.addCleanup(stop)

    def offer(self):
        return (f"v=0\r\nc=IN IP4 127.0.0.1\r\nm=audio {self.rtp.getsockname()[1]} RTP/AVP 8 101\r\n"
                "a=rtpmap:101 telephone-event/8000\r\n").encode()

    def begin(self):
        self.server.send("INVITE", body=self.offer())
        answer = self.server.receive("200 OK")
        self.server.send("ACK", to_tag=sip.tag_of(answer.get("to")))
        return answer, self.calls.get(timeout=3)

    def test_login_never_sends_the_password(self):
        first, second = self.logins
        self.assertEqual(first.get("authorization"), "")
        self.assertIn('username="100"', second.get("authorization"))
        self.assertNotIn("secret", second.get("authorization"))

    def test_call_with_audio_keys_and_hangup(self):
        answer, call = self.begin()
        self.assertEqual(call.number, "4242")
        media = sip.read_sdp(answer.body)
        data, _ = self.rtp.recvfrom(2048)
        self.assertEqual((data[1] & 127, len(data)), (8, 172))
        target = (media.host, media.port)
        call.audio.record(True)
        for number in range(3):  # one press is repeated in several packets
            self.rtp.sendto(struct.pack("!BBHII", 0x80, 101, number, 800, 7) + bytes([5, 0x80, 0, 160]), target)
        self.rtp.sendto(struct.pack("!BBHII", 0x80, 101, 4, 1600, 7) + bytes([11, 0x80, 0, 160]), target)
        self.rtp.sendto(struct.pack("!BBHII", 0x80, 8, 5, 2400, 7) + sip.encode(8, sound((440,), 0.02)), target)
        self.rtp.sendto(b"\x80", target)
        self.assertEqual([call.keys.get(timeout=2), call.keys.get(timeout=2)], ["5", "#"])
        time.sleep(0.2)
        self.assertTrue(call.keys.empty())
        self.assertEqual(len(call.audio.record(False)), 160)
        self.release.set()
        bye = self.server.receive("BYE")
        self.assertEqual(sip.tag_of(bye.get("to")), "f")
        self.assertEqual(sip.tag_of(bye.get("from")), sip.tag_of(answer.get("to")))
        self.server.reply(bye, "200 OK")
        self.assertTrue(call.ended.wait(2))

    def test_second_caller_hears_busy_and_first_can_hang_up(self):
        answer, call = self.begin()
        self.server.send("INVITE", call="c2", body=self.offer())
        self.server.receive("486 Busy")
        self.server.send("BYE", seq=2, to_tag=sip.tag_of(answer.get("to")))
        self.server.receive("200 OK")
        self.assertTrue(call.ended.wait(2))
        self.assertIsNone(self.phone.call)

    def test_repeated_invite_is_one_call(self):
        self.server.send("INVITE", body=self.offer())
        self.server.send("INVITE", body=self.offer())
        answer = self.server.receive("200 OK")
        self.assertEqual(self.server.receive("200 OK").get("to"), answer.get("to"))
        self.server.send("ACK", to_tag=sip.tag_of(answer.get("to")))
        self.calls.get(timeout=3)
        self.assertTrue(self.calls.empty())

    def test_strangers_and_unusable_calls(self):
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stranger:
            try:
                stranger.bind(("127.0.0.2", 0))
            except OSError:
                self.skipTest("Only one local address")
            self.server.send("INVITE", body=self.offer(), sock=stranger)
            stranger.settimeout(0.5)
            with self.assertRaises(OSError):
                stranger.recvfrom(100)
        self.server.send("INVITE", call="c3", body=self.offer().replace(b"RTP/AVP", b"RTP/SAVP"))
        self.server.receive("488 ")
        self.server.send("INVITE", call="c4", body=self.offer(), headers=[("Require", "100rel")])
        self.assertEqual(self.server.receive("420 ").get("unsupported"), "100rel")
        self.server.send("OPTIONS", call="c5")
        self.server.receive("200 OK")
        self.assertTrue(self.calls.empty())


class UnderstandTests(unittest.TestCase):
    def test_sentences(self):
        for text, expected in {
            "I want to report Max for stealing snacks.": ("Max", "Stealing snacks"),
            "Jenna, for howling without a licence": ("Jenna", "Howling without a licence"),
            "Ich möchte Max melden wegen zu lautem Heulen.": ("Max", "Zu lautem Heulen"),
            "Einen Strafzettel für Bob, weil er zu süß ist": ("Bob", "Er zu süß ist"),
            "Awoo! Please fine J3nn4 because she howled": ("J3nn4", "She howled"),
            "He ate all the pizza": (phone.NOBODY, "He ate all the pizza"),
        }.items():
            self.assertEqual(phone.understand(text), expected)

    def test_anything_fits_the_receipt(self):
        for text in ("", "for", "x" * 500, "a for " + "b" * 500, "\x1b@ evil\n for \x1dV\0", ", , ,", "for for for"):
            name, offence = phone.understand(text)
            self.assertTrue(1 <= len(name) <= 40 and len(offence) <= 80, text)
            self.assertTrue((name + offence).isprintable())


class FakeAudio:
    def __init__(self):
        self.idle, self.last_packet, self.recorded = threading.Event(), time.monotonic(), array("h")
        self.idle.set()

    def play(self, samples):
        self.last_packet = time.monotonic()

    def stop(self):
        pass

    def record(self, on):
        self.recorded = sound((300,), 1) if on else self.recorded
        return self.recorded


class FakeCall:
    def __init__(self, number="4242"):
        self.number, self.audio, self.keys, self.ended = number, FakeAudio(), queue.Queue(), threading.Event()


class Script:
    """Presses a key as soon as a sentence with the given words is spoken."""
    def __init__(self, call, *steps):
        self.call, self.steps, self.said = call, list(steps), []

    def say(self, text):
        self.said.append(text)
        if self.steps and self.steps[0][0] in text:
            self.call.keys.put(self.steps.pop(0)[1])
        return array("h")


class FakeListener:
    ready = True

    def __init__(self, *texts):
        self.texts = list(texts)

    def text(self, samples):
        return self.texts.pop(0) if self.texts else ""


class FakeStation:
    def __init__(self, error=None):
        self.fines, self.error = [], error

    def fine(self, *values):
        if self.error:
            raise phone.PrintError(self.error)
        self.fines.append(values)
        return 7


class ConversationTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.object(phone, "PAUSE", 0.2))

    def talk(self, steps, listener, station=None, line=None, number="4242"):
        call = FakeCall(number)
        script, station = Script(call, *steps), station or FakeStation()
        line = line or phone.Line(dict(phone.DEFAULTS), voice=script, listener=listener, station=station)
        line.voice, line.listener, line.station = script, listener, station
        line.on_call(call)
        return script.said, station.fines, line

    def test_spoken_fine(self):
        said, fines, _ = self.talk([("I understood: Max, for Stealing snacks", "1")], FakeListener("Max, for stealing snacks."))
        self.assertEqual(fines, [("Max", "Stealing snacks", "4242", 'Caller said: "Max, for stealing snacks."')])
        self.assertIn("number will be printed", said[0])
        self.assertIn("Fine number 7", said[-1])

    def test_keypad_without_speech(self):
        listener = FakeListener()
        listener.ready = False
        said, fines, _ = self.talk([("Choose an offence", "3"), ("The offence is", "1")], listener)
        self.assertEqual(fines, [(phone.NOBODY, "Stealing snacks", "4242", "Reported by phone.")])
        self.assertFalse(any("After the tone" in text for text in said))

    def test_keypad_after_two_misunderstandings(self):
        _, fines, _ = self.talk([("Choose an offence", "5"), ("I understood: Bob", "1")], FakeListener("", "...", "Bob."))
        self.assertEqual(fines[0][:2], ("Bob", "Failure to AWOO"))

    def test_try_again_and_no_confirmation(self):
        _, fines, _ = self.talk([("understood: Max", "2"), ("understood: Bob", "1")], FakeListener("Max for A1", "Bob for B2"))
        self.assertEqual(fines[0][:2], ("Bob", "B2"))
        with patch.object(phone.Conversation, "_wait", return_value=""):
            said, fines, _ = self.talk([], FakeListener("Max for A1"))
        self.assertEqual(fines, [])
        self.assertIn("Nothing was printed", said[-1])

    def test_limit_per_caller(self):
        line = None
        for _ in range(3):
            _, fines, line = self.talk([("I understood", "1")], FakeListener("Max for A1"), line=line)
            self.assertEqual(len(fines), 1)
        said, fines, line = self.talk([("I understood", "1")], FakeListener("Max for A1"), line=line)
        self.assertEqual((len(said), fines), (1, []))
        _, fines, _ = self.talk([("I understood", "1")], FakeListener("Max for A1"), line=line, number="5555")
        self.assertEqual(len(fines), 1)

    def test_no_paper(self):
        said, _, line = self.talk([("I understood", "1")], FakeListener("Max for A1"), FakeStation("paper_empty"))
        self.assertIn("run out of paper", said[-1])
        self.assertTrue(line.allowed("4242"))

    def test_every_sentence_exists_in_both_languages(self):
        self.assertEqual(phone.SAY["en"].keys(), phone.SAY["de"].keys())
        for key, text in phone.SAY["en"].items():
            self.assertEqual(sorted(re.findall(r"{\w+}", text)), sorted(re.findall(r"{\w+}", phone.SAY["de"][key])))


class StationTests(unittest.TestCase):
    """The unchanged print station accepts phone fines."""

    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(receipt_store, "DB", folder / "history.sqlite3"))
        self.key, self.code = folder / "challenge.key", folder / "guest-code.json"
        self.enterContext(patch.object(app, "history", {}))
        self.enterContext(patch.object(app, "last_job_at", 0.0))
        self.enterContext(patch.object(app, "jobs", queue.Queue()))
        self.enterContext(patch.object(app, "pet_report"))
        self.enterContext(patch.object(app, "printer_snapshot", return_value={"connection": "ready"}))
        self.enterContext(patch.object(app, "printer_recovery_required", return_value=False))
        self.enterContext(patch.object(app.challenge, "get_key", return_value=b"k" * 32))
        self.enterContext(patch.object(app.challenge, "check_display_code", return_value=False))
        self.rotate = self.enterContext(patch.object(app.challenge, "rotate_display_code"))
        self.conf = {**app.load_config(folder / "none.json"), "dry_run": True, "logo_enabled": False, "event_guests": False,
                     "global_min_interval_seconds": 0}
        handler = type("Station", (app.Handler,), {"conf": self.conf})
        server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.station = phone.Station(f"http://127.0.0.1:{server.server_port}", folder / "none.json")

    def test_number_on_the_receipt(self):
        ident = self.station.fine("Max", "Stealing snacks", "4242", 'Caller said: "Größe"')
        text = app.jobs.get_nowait()[1].decode("cp850")
        self.assertIn(f"Ticket {ident:05d}", text)
        for line in ("Offender: Max", "Issued by: Phone 4242", "Offence: Stealing snacks", 'Caller said: "Größe"', "FINE: CHF 350.00"):
            self.assertIn(line, text)
        self.assertEqual(receipt_store.passes(), [])

    def test_guest_code_stays_valid(self):
        self.conf["event_guests"] = True
        self.station.fine("Max", "Snacks", "", "Reported by phone.")
        self.assertIn("Phone, number withheld", app.jobs.get_nowait()[1].decode("cp850"))
        self.rotate.assert_not_called()
        self.assertEqual([entry["state"] for entry in receipt_store.passes()], ["exhausted"])

    def test_station_limits_apply(self):
        self.conf["max_jobs_per_hour_per_ip"] = 1
        self.station.fine("Max", "Snacks", "1", "x")
        with self.assertRaises(phone.PrintError) as error:
            self.station.fine("Max", "Snacks", "1", "x")
        self.assertEqual(error.exception.reason, "busy")

    def test_cooldown_is_waited_out(self):
        self.conf["global_min_interval_seconds"] = 3
        self.station.fine("Max", "Snacks", "1", "x")
        self.station.fine("Max", "Snacks", "1", "x")
        self.assertEqual(app.jobs.qsize(), 2)

    def test_printer_trouble_and_station_off(self):
        with patch.object(app, "printer_snapshot", return_value={"connection": "paper_empty"}):
            with self.assertRaises(phone.PrintError) as error:
                self.station.fine("Max", "Snacks", "1", "x")
        self.assertEqual(error.exception.reason, "paper_empty")
        with self.assertRaises(phone.PrintError):
            phone.Station("http://127.0.0.1:9").fine("Max", "Snacks", "1", "x")


class SettingsTests(unittest.TestCase):
    def test_saved_and_limited(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private" / "phone.json"
            self.assertEqual(phone.load_settings(path), phone.DEFAULTS)
            phone.save_settings({"server": "s", "record_seconds": 999, "language": "xx", "unknown": 1}, path)
            conf = phone.load_settings(path)
            self.assertEqual((conf["server"], conf["record_seconds"], conf["language"], "unknown" in conf), ("s", 30, "en", False))


if __name__ == "__main__":
    unittest.main()
