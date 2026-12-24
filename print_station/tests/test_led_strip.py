"""LED strip encoding, power limit and state mapping (no LED hardware)."""
import json
import os
import random
from pathlib import Path
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

import app
import led_strip


def on_wire(data):
    """What the driver transmits: buf RGB is packed as (g << 16) | (r << 8) | b, high byte first."""
    return bytes(channel for i in range(0, len(data), 3) for channel in (data[i + 1], data[i], data[i + 2]))


class EncodingTests(unittest.TestCase):
    def test_colour_order_on_the_wire(self):
        self.assertEqual(led_strip.encode([(1, 2, 3)]), bytes((1, 2, 3)))
        for order in ("GRB", "RGB", "BRG", "RBG", "GBR", "BGR"):
            expected = bytes((1, 2, 3)["RGB".index(letter)] for letter in order)
            self.assertEqual(on_wire(led_strip.encode([(1, 2, 3)], order)), expected)

    def test_76_led_frame_size(self):
        self.assertEqual(len(led_strip.encode([led_strip.OFF] * 76)), 228)


class PowerTests(unittest.TestCase):
    def test_budget_holds_for_every_effect_at_full_brightness(self):
        for effect in led_strip.EFFECTS:
            for step in range(40):
                pixels = led_strip.render(effect, "#ffffff", step * .17, 76)
                self.assertEqual(len(pixels), 76)
                self.assertTrue(all(0 <= channel <= 255 for pixel in pixels for channel in pixel))
                self.assertLessEqual(led_strip.milliamps(led_strip.limit(pixels, 1, 500)), 500)

    def test_dim_frames_are_not_changed_by_the_limit(self):
        self.assertEqual(led_strip.limit([(100, 40, 0)], .5, 800), [(50, 20, 0)])
        self.assertEqual(led_strip.limit([(255, 255, 255)] * 300, 1, 100), [led_strip.OFF] * 300)


class EffectTests(unittest.TestCase):
    def test_effects_move_and_use_the_chosen_colour(self):
        for effect in led_strip.EFFECTS:
            for count in (1, 5, 76):
                frames = [led_strip.render(effect, "#0000ff", step / 20, count) for step in range(200)]
                with self.subTest(effect=effect, count=count):
                    if effect in led_strip.SHADES:
                        self.assertTrue(all(pixel[:2] == (0, 0) for frame in frames for pixel in frame))
                    if count == 76:
                        moving = any(frame != frames[0] for frame in frames)
                        self.assertEqual(moving, effect not in ("steady", "off"))
                        self.assertEqual(any(map(any, frames[100])), effect != "off")


class SettingsTests(unittest.TestCase):
    def test_defaults_are_off_with_76_leds_and_station_accepts_them(self):
        options = led_strip.settings(app.DEFAULT)
        self.assertEqual({**options, "states": {}}, led_strip.DEFAULTS)
        self.assertEqual(set(options["states"]), set(led_strip.MODES))
        self.assertEqual((options["enabled"], options["count"]), (False, 76))

    def test_invalid_values(self):
        for bad in ({"count": 0}, {"count": True}, {"count": "76"}, {"brightness": 1.1}, {"brightness": True},
                    {"max_milliamps": 5}, {"order": "RGBW"}, {"order": 3}, {"enabled": 1}, {"pin": 19}, [],
                    {"speed": 0}, {"speed": True}, {"states": []}, {"states": {"party": {}}}, {"states": {"idle": "run"}},
                    {"states": {"idle": {"effect": "party", "colour": "#ffffff"}}},
                    {"states": {"idle": {"effect": "run", "colour": "red"}}},
                    {"states": {"idle": {"effect": [], "colour": "#ffffff"}}}):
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

    def monitor(self, leds):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(led_strip, "PREVIEW", folder / "private" / "preview.json"))
        self.enterContext(patch.object(led_strip.urllib.request, "urlopen", side_effect=OSError))
        self.config = folder / "config.json"
        self.config.write_text(json.dumps({"leds": leds}))
        return led_strip.Monitor(self.config, threading.Event())

    def save(self, text):
        old = self.config.stat().st_mtime_ns
        self.config.write_text(text)
        os.utime(self.config, ns=(old + 10**9, old + 10**9))

    def test_unreachable_station_is_offline(self):
        monitor = self.monitor({"enabled": True})
        monitor.mode = "idle"
        monitor.poll()
        self.assertEqual(monitor.scene()[0], "offline")

    def test_saved_settings_apply_without_restart_and_broken_ones_are_ignored(self):
        monitor = self.monitor({"enabled": True})
        self.save(json.dumps({"leds": {"enabled": True, "brightness": .5}}))
        monitor.poll()
        self.assertEqual(monitor.options["brightness"], .5)
        for broken in ("{", json.dumps({"leds": {"brightness": 7}})):
            self.save(broken)
            with self.assertLogs("fmi.leds", "WARNING"):
                monitor.poll()
            self.assertEqual(monitor.options["brightness"], .5)
        self.save(json.dumps({"leds": {"enabled": False}}))
        monitor.poll()
        self.assertEqual(monitor.scene()[1]["effect"], "off")

    def test_preview_shows_even_when_off_and_ends_by_itself(self):
        monitor = self.monitor({"enabled": False})
        led_strip.request_preview("fill", "#00FF00")
        monitor.poll()
        name, shown, _ = monitor.scene()
        self.assertEqual((name, shown["effect"], shown["colour"]), ("preview", "fill", "#00ff00"))
        with patch.object(led_strip.time, "time", return_value=time.time() + led_strip.PREVIEW_SECONDS + 1):
            monitor.poll()
        self.assertEqual(monitor.scene()[0], "off")
        with self.assertRaises(ValueError):
            led_strip.request_preview("fill", "green")


class Driver:
    """The part of ledc-sunxi.c that matters: the result of a transfer is only cleared after success."""

    def __init__(self, wins_race=lambda: True):
        self.wins_race = wins_race      # does the interrupt of a short frame come before the driver looks?
        self.result = None
        self.fail_next = self.broken = False
        self.shown = None
        self.writes, self.sent = 0, []

    def write(self, fd, data):
        self.writes += 1
        self.sent.append(data)
        stale = self.result
        if self.broken:
            own = "error"
        elif len(data) > 32 * 3:
            own = "error" if stale or self.fail_next else "complete"    # a stale result stops the DMA
            self.fail_next = False
        else:
            own = "complete"
        in_time = stale is None or (own == "complete" and len(data) <= 32 * 3 and self.wins_race())
        seen = own if in_time else stale
        if own == "complete":
            self.shown = data
        self.result = own if own == "error" or not in_time else None
        if seen == "error" and in_time:
            self.result = "error"
        return 0 if seen == "complete" else 2**32 - 70      # an error passed through a u32


class StripTests(unittest.TestCase):
    def setUp(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in (*led_strip.TIMING, "light"):
            (folder / name).write_text("300\n")
        self.folder, self.driver = folder, Driver()
        self.enterContext(patch.object(led_strip.glob, "glob", return_value=[str(folder / "light")]))
        self.enterContext(patch.object(led_strip.os, "write", side_effect=lambda fd, data: self.driver.write(fd, data)))
        self.enterContext(patch.object(led_strip.os, "sched_getaffinity", return_value={0, 1}, create=True))
        self.pinned = self.enterContext(patch.object(led_strip.os, "sched_setaffinity", create=True))
        self.enterContext(patch.object(led_strip.time, "sleep"))

    def test_zero_return_is_success_and_close_blanks(self):
        strip = led_strip.Strip({**led_strip.DEFAULTS, "count": 2, "brightness": 1, "reverse": True})
        strip.show([(255, 0, 0), (0, 0, 255)])
        self.assertEqual(self.driver.shown, bytes((0, 0, 255, 255, 0, 0)))
        strip.close()
        self.assertEqual(self.driver.shown, bytes(6))

    def test_driver_failure_is_reported(self):
        strip = led_strip.Strip(led_strip.DEFAULTS)
        self.driver.broken = True
        with self.assertRaisesRegex(RuntimeError, "transfer failed"):
            strip.show([led_strip.OFF] * 76)
        with self.assertLogs("fmi.leds", "WARNING"):
            strip.close()

    def test_recovers_from_the_stale_result(self):
        chances = random.Random(4)
        for wins in (lambda: True, lambda: chances.random() < .02):
            self.driver = Driver(wins)
            strip = led_strip.Strip({**led_strip.DEFAULTS, "brightness": 1, "max_milliamps": 5000})
            self.driver.fail_next = True
            with self.assertLogs("fmi.leds", "INFO") as logs:
                strip.show([(9, 9, 9)] * 76)
            self.assertIn("recovered", logs.output[0])
            self.assertEqual(self.driver.shown, bytes([9]) * 228)
            self.assertIsNone(self.driver.result)
            before = self.driver.writes
            for _ in range(5):
                strip.show([(8, 8, 8)] * 76)
            self.assertEqual(self.driver.writes, before + 5)
            strip.close()
        # The normal signal timing and all CPUs are back.
        self.assertEqual({(self.folder / name).read_text().strip() for name in led_strip.TIMING}, {"300"})
        self.assertEqual(self.pinned.call_args.args, (0, {0, 1}))

    def test_missing_controller_names_the_installer(self):
        with patch.object(led_strip.glob, "glob", return_value=[]), \
                self.assertRaisesRegex(RuntimeError, "install_leds.sh"):
            led_strip.Strip(led_strip.DEFAULTS)

    def run_effect(self, effect, seconds, quiet):
        """Run the loop on a fake clock and return the times at which frames were sent."""
        clock = [1000.0]
        stop = threading.Event()
        times = []

        def wait(delay):
            clock[0] += delay
            if clock[0] >= 1000 + seconds:
                stop.set()

        def write(fd, data):
            times.append(clock[0] - 1000)
            return 0
        options = led_strip.settings({"leds": {"enabled": True}})
        strip = led_strip.Strip(options)
        scene = ("idle", led_strip.look(effect, "#00ff00"), options)
        with patch.object(led_strip.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(stop, "wait", side_effect=wait), patch.object(led_strip.os, "write", side_effect=write), \
                patch.object(led_strip, "logs_quiet", return_value=quiet):
            led_strip.animate(strip, lambda: scene, stop)
        strip.close()
        return times

    def test_steady_light_rarely_writes(self):
        self.assertEqual(len(self.run_effect("steady", 119, True)), 2)

    def test_movement_stops_when_logs_are_not_filtered(self):
        for effect in ("run", "rainbow"):
            limited = self.run_effect(effect, 59, False)
            self.assertLess(max(limited), led_strip.MOTION_SECONDS + 1)
            self.assertLessEqual(len(limited), led_strip.MOTION_SECONDS * led_strip.LIMITED_FPS + 2)
            self.assertGreater(max(self.run_effect(effect, 59, True)), 58)

    def test_wiring_test_shows_colours_then_every_led(self):
        stop = threading.Event()
        strip = led_strip.Strip(led_strip.DEFAULTS)
        with patch("builtins.print"), patch.object(stop, "wait", return_value=False):
            led_strip.test_sequence(strip, 76, stop)
        self.assertEqual(len(self.driver.sent), 3 + 76)
        strip.close()


@unittest.skipUnless(shutil.which("dtc") and shutil.which("fdtoverlay"), "device-tree-compiler not installed")
class OverlayTests(unittest.TestCase):
    BASE = """/dts-v1/;
    / { soc { #address-cells = <1>; #size-cells = <0>;
      pins { spi3_pin_default: a { pins = "PE1","PE2","PE3","PE4","PE0"; function = "spi3"; };
             spi3_pin_sleep: b { pins = "PE1","PE2","PE3","PE4","PE0"; function = "gpio_in"; };
             ledc_pins_a: c { pins = "PE4"; function = "ledc"; }; };
      spi3: spi@3 { reg = <3>; #address-cells = <1>; #size-cells = <0>; status = "okay";
        spidev@0 { reg = <0>; }; spidev@1 { reg = <1>; }; };
      ledc: ledc@4 { reg = <4>; led_count = <34>; pinctrl-0 = <&ledc_pins_a>; status = "disabled"; }; }; };"""

    def test_pin_26_moves_to_the_led_controller_and_display_is_kept(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "base.dts").write_text(self.BASE)
        source = Path(led_strip.__file__).with_name("print-pet-leds.dts")

        def run(*command):
            return subprocess.run(command, check=True, capture_output=True, text=True, cwd=folder).stdout.strip()
        run("dtc", "-@", "-q", "-O", "dtb", "-o", "base.dtb", "base.dts")
        run("dtc", "-@", "-q", "-O", "dtb", "-o", "leds.dtbo", str(source))
        run("fdtoverlay", "-i", "base.dtb", "-o", "out.dtb", "leds.dtbo")
        for path, prop, expected in (
                ("/soc/pins/a", "pins", "PE1 PE2 PE3 PE0"), ("/soc/pins/b", "pins", "PE1 PE2 PE3 PE0"),
                ("/soc/spi@3", "status", "okay"), ("/soc/spi@3/spidev@1", "status", "disabled"),
                ("/soc/ledc@4", "status", "okay"), ("/soc/ledc@4", "led_count", "76")):
            self.assertEqual(run("fdtget", "out.dtb", path, prop), expected)

    def test_installer_on_a_fake_pi(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        source = Path(led_strip.__file__).parent
        station = root / "home/jenna/print-pet/print_station"
        for folder in (station, root / "boot/dtb/allwinner", root / "bin",
                       root / "proc/device-tree", root / "etc/systemd/system", root / "etc/rsyslog.d"):
            folder.mkdir(parents=True)
        for name in ("print-pet-leds.dts", "fmi-print-leds.service"):
            shutil.copy(source / name, station)
        config = station / "config.json"
        config.write_text('{"station_name": "Wolf", "leds": {"brightness": 0.1}}')
        config.chmod(0o600)
        (root / "proc/device-tree/compatible").write_bytes(b"xunlong,orangepi-4-pro\0arm,sun60iw2p1\0")
        release = root / "etc/orangepi-release"
        release.write_text('BOARD_NAME="Orange Pi Zero 3W"\n')
        settings = root / "boot/orangepiEnv.txt"
        original = "verbosity=1\noverlays=spi3-cs0-cs1-spidev\nuser_overlays=other"
        settings.write_text(original)
        # Stand in for root, account switching and systemd only.
        for name, body in (("id", "echo 0"), ("systemctl", "exit 0"), ("runuser", 'shift 3; exec "$@"')):
            (root / "bin" / name).write_text("#!/bin/bash\n" + body + "\n")
            (root / "bin" / name).chmod(0o755)
        env = {**os.environ, "LED_ROOT": str(root), "PATH": f"{root / 'bin'}:{os.environ['PATH']}"}
        board = root / "boot/dtb/allwinner/sun60i-a733-orangepi-zero3w.dtb"

        def install(base=self.BASE):
            subprocess.run(["dtc", "-@", "-q", "-O", "dtb", "-o", str(board)], input=base, text=True, check=True)
            return subprocess.run(["bash", str(source / "install_leds.sh")], env=env, capture_output=True, text=True)

        self.assertIn("Nothing was changed", install("/dts-v1/; / { };").stdout)
        release.write_text('BOARD_NAME="Orange Pi 4 Pro"\n')
        self.assertIn("only for", install().stdout)
        release.write_text('BOARD_NAME="Orange Pi Zero 3W"\n')
        self.assertEqual(settings.read_text(), original)
        self.assertFalse((root / "boot/overlay-user").exists())
        for _ in range(2):  # Safe to run again.
            result = install()
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(settings.read_text().strip(), original + " print-pet-leds")
        self.assertEqual((root / "boot/orangepiEnv.txt.before-leds").read_text(), original)
        self.assertTrue((root / "boot/overlay-user/print-pet-leds.dtbo").is_file())
        self.assertEqual(json.loads(config.read_text()),
                         {"station_name": "Wolf", "leds": {"brightness": 0.1, "enabled": True}})
        self.assertEqual(config.stat().st_mode & 0o777, 0o600)
        for path in led_strip.QUIET_FILES:
            self.assertTrue((root / str(path)[1:]).is_file(), path)


if __name__ == "__main__":
    unittest.main()
