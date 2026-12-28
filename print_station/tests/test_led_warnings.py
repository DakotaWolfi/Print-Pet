"""Warnings are blended over the normal animation of the LED strip."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import led_strip as led

READY = {"printer_state": "ready", "paper_near_end": False}
LOW = {**READY, "paper_near_end": True}
COLLAR = {"mood": "happy", "hello": False}


class Warnings(unittest.TestCase):
    def test_scenes(self):
        for status, activity, collar, expected in (
                (READY, "idle", None, ("idle", None)), (LOW, "idle", None, ("paper_low", "idle")),
                (LOW, "idle", COLLAR, ("paper_low", "friend")), (LOW, "web", None, ("paper_low", "web")),
                (READY, "web", None, ("web", None)), (None, "idle", COLLAR, ("offline", None)),
                ({**LOW, "printer_state": "cover_open"}, "idle", COLLAR, ("fault", "friend")),
                ({**LOW, "printer_state": "paper_empty"}, "web", None, ("paper_empty", "web")),
                (LOW, "error", None, ("error", "idle"))):
            self.assertEqual(led.choose_scene(status, activity, collar), expected)

    def test_stays_dim_while_printing(self):
        self.assertEqual(led.choose_scene({**LOW, "printing": True}, "web", None), ("printing", None))
        for activity in led.PRINTING:
            self.assertEqual(led.choose_scene(LOW, activity, COLLAR), (activity, None))

    def test_flash_covers_every_led_and_then_shows_the_normal_light(self):
        under = led.look("wave", "#0050ff")
        shown = {**led.look("alert", "#ff7800"), "under": under}
        frames = [(step / 20, led.compose(shown, step / 20, 76)) for step in range(80)]
        for index in range(76):
            self.assertGreater(max(frame[index][0] for _, frame in frames), 240)
        for seconds, frame in frames:
            self.assertEqual(len(frame), 76)
            self.assertTrue(all(0 <= channel <= 255 for pixel in frame for channel in pixel))
            if seconds > 2.6:
                normal = led.render("wave", "#0050ff", seconds, 76)
                self.assertTrue(all(abs(a - b) <= 1 for x, y in zip(frame, normal) for a, b in zip(x, y)))

    def test_every_effect_works_as_warning_and_below(self):
        names = [name for name in led.EFFECTS if name != led.COLLAR] + ["collar happy"]
        for top in names:
            for below in names:
                shown = {"effect": top, "colour": "#ff0000", "under": {"effect": below, "colour": "#00ff28"}}
                frame = led.compose(shown, 1.3, 76)
                self.assertEqual(len(led.encode(led.limit(frame, .25, 500))), 228)
                self.assertLessEqual(led.milliamps(led.limit(frame, 1, 500)), 500)


if __name__ == "__main__":
    unittest.main()
