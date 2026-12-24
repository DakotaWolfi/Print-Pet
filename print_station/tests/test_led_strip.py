"""LED strip encoding, power limit and state mapping (no SPI hardware)."""
import sys
import threading
import types
import unittest
from unittest.mock import patch

import app
import led_strip


def decode(wire):
    """Read the SPI bit stream back the way a WS2812 does: by high-pulse length."""
    bits = "".join(f"{byte:08b}" for byte in wire).strip("0")
    bits += "0" * (-len(bits) % 4)
    symbols = [bits[i:i + 4] for i in range(0, len(bits), 4)]
    assert set(symbols) <= {"1000", "1110"}
    data = "".join("1" if symbol == "1110" else "0" for symbol in symbols)
    return bytes(int(data[i:i + 8], 2) for i in range(0, len(data), 8))


class EncodingTests(unittest.TestCase):
    def test_every_value_round_trips_in_grb_order(self):
        pixels = [(value, 255 - value, value ^ 0x55) for value in range(256)]
        expected = bytes(channel for r, g, b in pixels for channel in (g, r, b))
        self.assertEqual(decode(led_strip.encode(pixels)), expected)
        self.assertEqual(decode(led_strip.encode([(1, 2, 3)], "BRG")), bytes((3, 1, 2)))

    def test_timing_is_within_the_datasheet(self):
        bit = 1e9 / led_strip.SPI_HZ
        self.assertTrue(220 <= bit <= 380)
        self.assertTrue(580 <= bit * 3 <= 1000)
        self.assertGreater(len(led_strip.RESET) * 8 * bit, 280_000)

    def test_76_led_frame_fits_one_spidev_transfer(self):
        wire = led_strip.encode([(255, 255, 255)] * 76)
        self.assertEqual(len(wire), 76 * 12 + 2 * len(led_strip.RESET))
        self.assertLessEqual(len(led_strip.encode([led_strip.OFF] * 300)), 4096)


class PowerTests(unittest.TestCase):
    def test_budget_holds_for_every_mode_at_full_brightness(self):
        for mode in led_strip.MODES:
            for step in range(20):
                pixels = led_strip.render(mode, step * .17, 76)
                self.assertEqual(len(pixels), 76)
                self.assertTrue(all(0 <= channel <= 255 for pixel in pixels for channel in pixel))
                self.assertLessEqual(led_strip.milliamps(led_strip.limit(pixels, 1, 500)), 500)

    def test_dim_frames_are_not_changed_by_the_limit(self):
        self.assertEqual(led_strip.limit([(100, 40, 0)], .5, 800), [(50, 20, 0)])
        self.assertEqual(led_strip.limit([(255, 255, 255)] * 300, 1, 100), [led_strip.OFF] * 300)


class SettingsTests(unittest.TestCase):
    def test_defaults_are_off_with_76_leds_and_station_accepts_them(self):
        options = led_strip.settings(app.DEFAULT)
        self.assertEqual(options, led_strip.DEFAULTS)
        self.assertEqual((options["enabled"], options["count"]), (False, 76))

    def test_invalid_values(self):
        for bad in ({"count": 0}, {"count": True}, {"count": "76"}, {"brightness": 1.1}, {"brightness": True},
                    {"max_milliamps": 5}, {"order": "RGBW"}, {"order": 3}, {"enabled": 1}, {"pin": 26}, []):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                led_strip.settings({"leds": bad})


class ModeTests(unittest.TestCase):
    def test_priority(self):
        ready = {"printer_state": "ready"}
        for status, activity, expected in (
                (None, "printing", "offline"),
                ({"printer_state": "paper_empty", "printing": True}, "web", "paper_empty"),
                ({"printer_state": "cover_open"}, "printed", "fault"),
                ({"printer_state": "busy", "printing": True}, "web", "printing"),
                (ready, "nfc_print", "nfc_print"),
                ({**ready, "paper_near_end": True}, "idle", "paper_low"),
                (ready, "idle", "idle"), (ready, "something new", "idle")):
            with self.subTest(status=status, activity=activity):
                self.assertEqual(led_strip.choose_mode(status, activity), expected)

    def test_every_pet_activity_has_a_mode(self):
        import pet_activity
        self.assertLessEqual(pet_activity.ALLOWED, set(led_strip.MODES))

    def test_unreachable_station_is_offline(self):
        monitor = led_strip.Monitor(8767, threading.Event())
        monitor.mode = "idle"
        with patch.object(led_strip.urllib.request, "urlopen", side_effect=OSError):
            monitor.poll()
        self.assertEqual(monitor.mode, "offline")


class StripTests(unittest.TestCase):
    def setUp(self):
        self.sent = []
        self.opened = []
        test = self

        class SpiDev:
            def open(self, *device):
                test.opened.append(device)

            def writebytes2(self, data):
                test.sent.append(bytes(data))

            def close(self):
                test.opened.append("closed")
        self.enterContext(patch.dict(sys.modules, {"spidev": types.SimpleNamespace(SpiDev=SpiDev)}))

    def test_uses_cs1_not_the_display_and_blanks_on_close(self):
        strip = led_strip.Strip({**led_strip.DEFAULTS, "count": 2, "brightness": 1, "reverse": True})
        strip.show([(255, 0, 0), (0, 0, 255)])
        self.assertEqual(decode(self.sent[0]), bytes((0, 0, 255, 0, 255, 0)))
        strip.close()
        self.assertEqual(self.sent[-1], led_strip.encode([led_strip.OFF] * 2))
        self.assertEqual(self.opened, [(3, 1), "closed"])

    def test_animation_and_wiring_test_stop_promptly(self):
        strip = led_strip.Strip(led_strip.DEFAULTS)
        stop = threading.Event()

        def mode():
            if len(self.sent) == 2:
                stop.set()
            return "idle"
        led_strip.animate(strip, 76, mode, stop)
        self.assertEqual(len(self.sent), 3)
        with patch("builtins.print"):
            led_strip.test_sequence(strip, 76, stop)
        self.assertEqual(len(self.sent), 4)


if __name__ == "__main__":
    unittest.main()
