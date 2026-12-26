import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import collar_lights
import friend
import led_strip


def said(mood, rssi=-60):
    return rssi, bytes([friend.VERSION, friend.MOODS.index(mood)])


class FriendTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "collar.json"
        patch = mock.patch.object(friend, "STATE", self.path)
        patch.start()
        self.addCleanup(patch.stop)
        self.nearby = friend.Nearby(self.path)

    def test_arrives_changes_mood_and_leaves(self):
        self.assertIsNone(friend.current(1000))
        self.nearby.heard([said("happy", -95)], 1000)           # too far away
        self.assertIsNone(friend.current(1000))
        self.nearby.heard([said("happy"), said("happy", -100), said("happy", -62)], 1010)
        self.assertEqual(friend.current(1012), {"mood": "happy", "hello": True})
        self.nearby.heard([said("curious", -85)], 1030)         # further away, still here
        self.assertEqual(friend.current(1030), {"mood": "curious", "hello": False})
        self.nearby.heard([], 1060)
        self.assertTrue(self.nearby.near)
        self.nearby.heard([], 1080)
        self.assertFalse(self.nearby.near or self.path.exists())

    def test_a_new_mood_shows_at_once(self):
        self.nearby.at_once(*said("startled"), 1000)            # arriving waits for the whole burst
        self.assertIsNone(friend.current(1000))
        self.nearby.heard([said("happy")], 1001)
        self.nearby.at_once(*said("startled"), 1002)
        self.assertEqual(friend.current(1002)["mood"], "startled")
        self.nearby.at_once(*said("curious", -95), 1003)        # too far away
        self.nearby.at_once(-60, bytes([9, 0]), 1003)
        self.assertEqual(friend.current(1003)["mood"], "startled")
        self.nearby.at_once(-50, bytes([1, friend.QUIET]), 1004)
        self.assertIsNone(friend.current(1004))

    def test_stealth_and_foreign_data(self):
        for data in (b"", b"\x01", bytes([9, 0]), bytes([1, 200])):
            self.nearby.heard([(-50, data)], 1000)
            self.assertFalse(self.nearby.near)
        self.nearby.heard([said("happy")], 1000)
        self.nearby.heard([(-50, bytes([1, friend.QUIET]))], 1010)
        self.assertIsNone(friend.current(1010))

    def test_broken_or_old_file_means_nobody(self):
        for text in ("", "[]", "{}", '{"at": "x", "since": 0, "mood": "idle"}',
                     '{"at": 1000, "since": 1000, "mood": "party"}'):
            self.path.write_text(text)
            self.assertIsNone(friend.current(1001), text)
        self.path.write_text(json.dumps({"at": 1000, "since": 900, "mood": "idle"}))
        self.assertIsNone(friend.current(1000 + friend.FORGET_SECONDS))

    def test_printing_and_problems_come_first(self):
        here = {"mood": "happy", "hello": False}
        self.assertEqual(led_strip.choose_mode({}, "idle", here), "friend")
        self.assertEqual(led_strip.choose_mode({}, "idle", {**here, "hello": True}), "friend_hello")
        self.assertEqual(led_strip.choose_mode({}, "idle"), "idle")
        self.assertEqual(led_strip.choose_mode(None, "idle", here), "offline")
        for status, activity, mode in (({"printing": True}, "idle", "printing"), ({"paper_near_end": True}, "idle", "paper_low"),
                                       ({"printer_state": "paper_empty"}, "idle", "paper_empty"),
                                       ({"printer_state": "cover_open"}, "idle", "fault"), ({}, "web_print", "web_print"),
                                       ({}, "nfc", "nfc"), ({}, "error", "error")):
            self.assertEqual(led_strip.choose_mode(status, activity, here), mode)

    def test_every_mode_becomes_a_state(self):
        for mode in led_strip.MODES:
            if not mode.startswith("friend"):
                self.assertIn(friend.our_state(mode), friend.STATES)
        self.assertEqual(friend.our_state("web_print"), "busy")
        self.assertEqual(friend.our_state("offline"), "trouble")
        self.assertEqual(set(friend.COLOURS), set(friend.MOODS))

    def test_white_becomes_the_colour_of_the_mood(self):
        config = self.path.with_name("config.json")
        config.write_text(json.dumps({"leds": {"enabled": True}}))
        monitor = led_strip.Monitor(config, None)
        monitor.collar, monitor.mode = {"mood": "happy", "hello": False}, "friend"
        self.assertEqual(monitor.scene()[1]["effect"], "collar happy")
        monitor.mode = "printing"               # and back again afterwards
        self.assertEqual(monitor.scene()[1]["effect"], "run")
        monitor.options = led_strip.settings({"leds": {"enabled": True, "states": {"friend": {"effect": "wag", "colour": "#ffffff"}}}})
        monitor.mode = "friend"
        self.assertEqual(monitor.scene()[1], {"effect": "wag", "colour": friend.COLOURS["happy"]})
        config.write_text(json.dumps({"leds": {"enabled": True, "states": {"friend": {"effect": "wave", "colour": "#00ff00"}}}}))
        monitor.options = led_strip.settings(json.loads(config.read_text()))
        self.assertEqual(monitor.scene()[1], {"effect": "wave", "colour": "#00ff00"})

    def test_every_mood_has_its_animation(self):
        self.assertEqual(set(collar_lights.MOODS), set(friend.MOODS))
        seen = set()
        for mood in friend.MOODS:
            frames = [led_strip.render(f"collar {mood}", "#ffffff", second / 5, 76) for second in range(200)]
            for frame in frames:
                self.assertEqual(len(frame), 76)
                self.assertTrue(all(type(value) is int and 0 <= value <= 255 for pixel in frame for value in pixel))
            self.assertGreater(max(map(max, frames[3])), 24, mood)
            self.assertGreater(len(set(map(tuple, frames))), 1, mood)
            seen.add(tuple(frames[7]))
        self.assertEqual(len(seen), len(friend.MOODS))
        self.assertEqual(len(led_strip.render("collar", "#ffffff", 1, 1)), 1)

    def test_music_uses_the_theme_of_the_collar(self):
        middle = lambda mood: led_strip.render(f"collar {mood}", "#ffffff", 1.5, 76)[38]
        red, green, blue = middle("music_fire")
        self.assertGreater(red, 3 * max(green, blue))
        red, green, blue = middle("music_ocean")
        self.assertGreater(blue, 3 * max(red, green))
        self.assertEqual(len(set(middle("music_mono"))), 1)
        rainbow = [led_strip.render("collar music_rainbow", "#ffffff", second, 76)[38] for second in range(6)]
        self.assertEqual(len({colour.index(max(colour)) for colour in rainbow}), 3)

    def test_printing_does_not_make_it_leave(self):
        self.nearby.heard([said("curious")], 1000)
        for second in range(1002, 1200, 2):     # a long print: we do not listen
            self.nearby.wait(second)
        self.assertEqual(friend.current(1200), {"mood": "curious", "hello": False})
        self.nearby.heard([], 1246)
        self.assertIsNone(friend.current(1246))
        self.nearby.wait(1300)                  # nobody appears by waiting
        self.assertFalse(self.nearby.near)

    def test_station_never_depends_on_it(self):
        root = Path(friend.__file__).parent
        for name in ("app.py", "printer_status.py"):
            self.assertNotIn("import friend", (root / name).read_text(encoding="utf-8"))
        unit = (root / "fmi-print-friend.service").read_text()
        for word in ("Requires", "PartOf", "Before=", "BindsTo"):
            self.assertNotIn(word, unit)


if __name__ == "__main__":
    unittest.main()
