"""The e-paper driver against a simulated panel, without GPIO or SPI."""
import sys
import types
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

gpiod = types.ModuleType("gpiod")
gpiod.line = types.ModuleType("gpiod.line")
gpiod.line.Direction = gpiod.line.Value = types.SimpleNamespace(ACTIVE=1, INACTIVE=0)
with patch.dict(sys.modules, {"gpiod": gpiod, "gpiod.line": gpiod.line,
                              "spidev": types.ModuleType("spidev")}):
    sys.modules.pop("epaper_test", None)
    import epaper_test
    sys.modules.pop("display_epaper", None)
    import display_epaper
    # Other tests bring their own stand-ins for these two.
    sys.modules.pop("epaper_test")
    sys.modules.pop("display_epaper")
from epaper_panel import EpaperPanel

WHITE = (1 << 128 * 250) - 1


class FakePanel(epaper_test.Epaper):
    """Understands the commands of the real controller, down to each pixel."""

    def __init__(self):
        super().__init__()
        self.memory = {0x24: 0, 0x26: 0}
        self.visible = 0x5A5A           # unknown picture from before
        self.pushes = {}                # pixel -> times driven by the last quick refresh
        self.refreshes = []
        self.asleep = True
        self.address = None
        self.fail = False

    def gpio(self, pin, high):
        pass

    def wait_ready(self, timeout=30):
        if self.fail:
            raise TimeoutError("BUSY")

    def init(self):
        self.asleep = False
        super().init()

    def send(self, command, data=b""):
        assert not self.asleep, "command to a sleeping panel"
        if command == 0x4E:
            self.address = bytes(data)
        elif command in self.memory:
            assert self.address == b"\0" and len(data) == 4000
            self.memory[command] = int.from_bytes(data, "big")
            self.address = None
        elif command == 0x22:
            self.sequence = data[0]
        elif command == 0x20:
            new, old = self.memory[0x24], self.memory[0x26]
            if self.sequence == 0xF7:
                self.visible, self.driven = new, WHITE
            else:
                self.driven = new ^ old
                self.visible = (self.visible & ~self.driven) | (new & self.driven)
            self.refreshes.append(self.sequence)
        elif command == 0x10:
            self.asleep = True


def picture(*boxes):
    image = Image.new("1", (250, 122), 1)
    for box in boxes:
        ImageDraw.Draw(image).rectangle(box, fill=0)
    return image


class PanelTests(unittest.TestCase):
    def setUp(self):
        self.hardware = FakePanel()
        self.panel = EpaperPanel(lambda: self.hardware)

    def shows(self, image):
        return self.hardware.visible == int.from_bytes(self.hardware.getbuffer(image), "big")

    def test_buffer_matches_every_pixel(self):
        image = picture((3, 5, 40, 9), (249, 121, 249, 121), (0, 0, 0, 0), (100, 60, 130, 61))
        upright = image.rotate(90, expand=True)
        data = self.hardware.getbuffer(image)
        self.assertEqual(len(data), 4000)
        for y in range(250):
            for x in range(128):
                white = x >= 122 or upright.getpixel((x, y)) != 0
                self.assertEqual(bool(data[y * 16 + x // 8] & 0x80 >> x % 8), white, (x, y))
        with self.assertRaises(ValueError):
            self.hardware.getbuffer(Image.new("1", (10, 10)))

    def test_first_is_full_then_only_changes_are_driven(self):
        a, b = picture((0, 0, 50, 50)), picture((0, 0, 50, 50), (100, 10, 101, 11))
        self.assertEqual(self.panel.show(a), "full")
        self.assertTrue(self.shows(a))
        self.assertEqual(self.panel.show(a), "")
        self.assertEqual(self.panel.show(b), "quick")
        self.assertEqual(bin(self.hardware.driven).count("1"), 4)
        self.assertTrue(self.shows(b))
        self.assertEqual(self.hardware.refreshes, [0xF7, 0xFF])
        self.assertTrue(self.hardware.asleep)

    def test_no_pixel_is_left_behind_in_a_long_series(self):
        for n in range(60):
            image = picture((n, n, n + 30, n + 20), (240 - n * 3, 5, 245 - n * 3, 90))
            self.panel.show(image)
            self.assertTrue(self.shows(image), n)
        self.assertEqual(self.hardware.refreshes.count(0xF7), 1)

    def test_changes_get_a_second_push(self):
        self.panel.show(picture())
        self.panel.show(picture((10, 10, 11, 11)))
        first = self.hardware.driven
        self.assertTrue(self.panel.settle())
        self.assertEqual(self.hardware.driven, first)
        self.assertTrue(self.shows(picture((10, 10, 11, 11))))
        self.assertFalse(self.panel.settle())

    def test_error_leads_to_a_full_refresh(self):
        self.panel.show(picture())
        self.hardware.fail = True
        with self.assertRaises(TimeoutError):
            self.panel.show(picture((1, 1, 5, 5)))
        self.hardware.fail = False
        self.assertEqual(self.panel.show(picture((1, 1, 5, 5))), "full")
        self.assertTrue(self.shows(picture((1, 1, 5, 5))))


class ScreenTests(unittest.TestCase):
    STATE = {"printer_ok": True, "activity": "idle", "challenge_code": "123456"}

    def setUp(self):
        self.hardware = FakePanel()
        self.screen = display_epaper.Screen(EpaperPanel(lambda: self.hardware))

    def update(self, now, **changes):
        return self.screen.update(dict(self.STATE, **changes), 180, 3.0, now)

    def test_events_are_quick_and_not_too_close(self):
        self.assertEqual(self.update(100), "full")
        self.assertEqual(self.update(102, activity="nfc"), "")
        self.assertEqual(self.update(104, activity="nfc"), "quick")
        self.assertEqual(self.update(108), "quick")
        self.assertEqual(self.hardware.refreshes, [0xF7, 0xFF, 0xFF])

    def test_new_code_does_not_wait(self):
        self.update(100)
        self.assertEqual(self.update(100.5, challenge_code="654321"), "quick")

    def test_quiet_picture_settles_once(self):
        self.update(100)
        self.update(104, activity="nfc")
        self.assertEqual(self.update(110, activity="nfc"), "")
        self.assertEqual(self.update(125, activity="nfc"), "settled")
        self.assertEqual(self.update(150, activity="nfc"), "")

    def test_failed_refresh_is_tried_again(self):
        self.update(100)
        self.hardware.fail = True
        with self.assertRaises(TimeoutError):
            self.update(104, activity="nfc")
        self.hardware.fail = False
        self.assertEqual(self.update(104.5, activity="nfc"), "full")

    def test_settings(self):
        self.assertEqual(display_epaper.timing({}), (180, 3.0))
        self.assertEqual(display_epaper.timing({"display": {"rotation": 0, "activity_min_refresh_seconds": 0}}), (0, 2))


if __name__ == "__main__":
    unittest.main()
