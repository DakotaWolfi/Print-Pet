#!/usr/bin/env python3
"""Print Pet status lighting: 76 WS2812B LEDs driven directly from one pin.

Strip 5V to physical pin 2 or 4, GND to pin 6, DIN to pin 26 (PE4). The A733's
LED controller generates the signal, so Linux scheduling cannot disturb it.
print-pet-leds.dts hands pin 26 to that controller. See LEDS.md.
"""
import argparse
import glob
import json
import logging
import os
from pathlib import Path
import signal
import threading
import time
import urllib.request

from pet_activity import current as pet_activity

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("fmi.leds")

# Write only: reading this file makes the vendor driver play a test animation.
DEVICE_GLOB = "/sys/bus/platform/devices/*.ledc/light"

# Highest datasheet figures across WS2812-2020 revisions, so the estimate errs high.
CHANNEL_MA = 12
IDLE_MA = 1

DEFAULTS = {"enabled": False, "count": 76, "brightness": 0.25,
            "max_milliamps": 500, "reverse": False, "order": "GRB"}
# The vendor driver writes several kernel log lines per frame. Moving effects are
# therefore slow and brief; steady colours are sent once, then once a minute.
FPS = 8
REFRESH_SECONDS = 60
OFF = (0, 0, 0)

FAULTS = {"paper_empty", "cover_open", "printer_error", "recovery_required",
          "adapter_unavailable", "printer_unreachable", "printer_offline"}
# mode: (effect, colour, seconds per cycle)
MODES = {
    "idle": ("steady", (0, 60, 90), 1),
    "offline": ("steady", (60, 25, 0), 1),
    "fault": ("steady", (255, 0, 0), 1),
    "paper_empty": ("steady", (255, 70, 0), 1),
    "paper_low": ("steady", (160, 80, 0), 1),
    "printing": ("chase", (255, 255, 255), 3),
    "printed": ("steady", (0, 255, 40), 1),
    "error": ("steady", (255, 0, 0), 1),
    "web": ("steady", (0, 80, 255), 1),
    "web_print": ("steady", (0, 160, 255), 1),
    "nfc": ("steady", (150, 0, 255), 1),
    "nfc_print": ("steady", (200, 0, 255), 1),
    "pair": ("steady", (150, 0, 255), 1),
    "receiving": ("chase", (0, 200, 160), 3),
    "processing": ("rainbow", OFF, 4),
}


def settings(conf):
    """Merge and validate the optional "leds" section of config.json."""
    user = conf.get("leds", {})
    if not isinstance(user, dict) or set(user) - set(DEFAULTS):
        raise ValueError("leds must contain only: " + ", ".join(DEFAULTS))
    result = {**DEFAULTS, **user}
    if any(type(result[key]) is not bool for key in ("enabled", "reverse")):
        raise ValueError("leds enabled and reverse must be true or false")
    if type(result["count"]) is not int or not 1 <= result["count"] <= 300:
        raise ValueError("leds count must be 1-300")
    if type(result["brightness"]) not in (int, float) or not 0 <= result["brightness"] <= 1:
        raise ValueError("leds brightness must be 0-1")
    if type(result["max_milliamps"]) is not int or not 100 <= result["max_milliamps"] <= 10_000:
        raise ValueError("leds max_milliamps must be 100-10000")
    if not isinstance(result["order"], str) or sorted(result["order"]) != ["B", "G", "R"]:
        raise ValueError("leds order must arrange the letters R, G and B")
    return result


def choose_mode(status, activity):
    """Pick one mode. status is None while the station web app is unreachable."""
    if status is None:
        return "offline"
    connection = status.get("printer_state")
    if connection in FAULTS:
        return "paper_empty" if connection == "paper_empty" else "fault"
    if status.get("printing"):
        return "printing"
    if activity in MODES and activity != "idle":
        return activity
    return "paper_low" if status.get("paper_near_end") is True else "idle"


def wheel(position):
    position = position % 1 * 3
    part = int((position % 1) * 255)
    return ((255 - part, part, 0), (0, 255 - part, part), (part, 0, 255 - part))[int(position)]


def render(mode, now, count):
    """Full-brightness RGB pixels for a moment in time. LED 0 is the data input end."""
    effect, colour, period = MODES[mode]
    phase = now / period % 1
    if effect == "rainbow":
        return [wheel(index / count + phase) for index in range(count)]
    if effect == "steady":
        return [colour] * count
    tail = max(4, count // 4)
    pixels = []
    for index in range(count):
        distance = (phase * count - index) % count
        level = max(.06, 1 - distance / tail)
        pixels.append(tuple(int(channel * level) for channel in colour))
    return pixels


def milliamps(pixels):
    return len(pixels) * IDLE_MA + sum(map(sum, pixels)) * CHANNEL_MA / 255


def limit(pixels, brightness, budget):
    """Apply brightness, then dim the whole frame if it would exceed the budget."""
    pixels = [tuple(int(channel * brightness) for channel in pixel) for pixel in pixels]
    idle = len(pixels) * IDLE_MA
    colour = milliamps(pixels) - idle
    if colour > max(0, budget - idle):
        scale = max(0, budget - idle) / colour
        pixels = [tuple(int(channel * scale) for channel in pixel) for pixel in pixels]
    return pixels


def encode(pixels, order="GRB"):
    """Bytes for the driver, which takes RGB and transmits green, red, blue."""
    first, second, third = ("RGB".index(letter) for letter in order)
    return bytes(channel for pixel in pixels for channel in (pixel[second], pixel[first], pixel[third]))


class Strip:
    def __init__(self, options):
        self.options = options
        paths = glob.glob(DEVICE_GLOB)
        if len(paths) != 1:
            raise RuntimeError("LED controller not enabled. Run install_leds.sh, then reboot.")
        self.fd = os.open(paths[0], os.O_WRONLY)

    def show(self, pixels):
        pixels = limit(pixels, self.options["brightness"], self.options["max_milliamps"])
        if self.options["reverse"]:
            pixels = pixels[::-1]
        # One raw write per frame. This driver returns 0 on success, which
        # buffered file objects would treat as "try again" forever.
        if os.write(self.fd, encode(pixels, self.options["order"])) != 0:
            raise RuntimeError("LED controller transfer failed. Reboot the Pi if this repeats.")

    def close(self):
        try:
            self.show([OFF] * self.options["count"])
        except (OSError, RuntimeError):
            LOG.warning("Could not switch the strip off")
        finally:
            os.close(self.fd)


class Monitor(threading.Thread):
    """Read station state away from the animation loop, so a slow reply never stutters."""

    def __init__(self, port, stop):
        super().__init__(daemon=True)
        self.url = f"http://127.0.0.1:{port}/api/status"
        self.stop = stop
        self.mode = "offline"

    def poll(self):
        try:
            with urllib.request.urlopen(self.url, timeout=2) as response:
                status = json.load(response)
        except (OSError, ValueError):
            status = None
        self.mode = choose_mode(status, pet_activity())

    def run(self):
        while not self.stop.is_set():
            try:
                self.poll()
            except Exception:
                LOG.exception("Could not read station state")
            self.stop.wait(1)


def animate(strip, count, get_mode, stop):
    shown = sent = None
    sent_at = 0
    while not stop.is_set():
        mode = get_mode()
        if mode != shown:
            LOG.info("LED mode: %s", mode)
            shown = mode
        now = time.monotonic()
        frame = render(mode, now, count)
        if frame != sent or now - sent_at >= REFRESH_SECONDS:
            strip.show(frame)
            sent, sent_at = frame, now
        stop.wait(1 / FPS)


def test_sequence(strip, count, stop):
    """Identify colour order, then walk one LED along the strip to show count and direction."""
    for name, colour in (("RED", (255, 0, 0)), ("GREEN", (0, 255, 0)), ("BLUE", (0, 0, 255))):
        print(f"All {count} LEDs should be {name}", flush=True)
        strip.show([colour] * count)
        if stop.wait(2):
            return
    print(f"One white LED walks from LED 1 to LED {count}", flush=True)
    for index in range(count):
        frame = [OFF] * count
        frame[index] = (255, 255, 255)
        strip.show(frame)
        if stop.wait(.12):
            return


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=str(ROOT / "config.json"))
    parser.add_argument("--test", action="store_true", help="run the wiring test, then switch off")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)
    conf = json.loads(Path(args.config).read_text(encoding="utf-8"))
    options = settings(conf)
    if not options["enabled"] and not args.test:
        LOG.info('Strip disabled. Set "enabled": true in the "leds" section of config.json.')
        return
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    strip = Strip(options)
    try:
        if args.test:
            test_sequence(strip, options["count"], stop)
        else:
            monitor = Monitor(int(conf.get("port", 8767)), stop)
            monitor.start()
            animate(strip, options["count"], lambda: monitor.mode, stop)
    finally:
        strip.close()


if __name__ == "__main__":
    main()
