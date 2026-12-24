#!/usr/bin/env python3
"""Print Pet status lighting: one strip of WS2812-2020 LEDs on SPI3 CS1.

Wiring (Orange Pi Zero 3W physical header pins), see LEDS.md:
  pin 19 SPI3 MOSI -> 74AHCT125 1A,  74AHCT125 1Y -> 330 ohm -> strip DIN
  pin 26 SPI3 CS1  -> 74AHCT125 1OE (active low)

The e-paper shares MOSI. The buffer passes data only while CS1 is low, so
display traffic never reaches the strip. Do not wire DIN straight to pin 19.
"""
import argparse
import json
import logging
import math
from pathlib import Path
import signal
import threading
import time
import urllib.request

from pet_activity import current as pet_activity

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("fmi.leds")

SPI_BUS, SPI_DEVICE = 3, 1
# Four SPI bits per LED bit at 3.2 MHz: 312 ns / 938 ns pulses, inside the
# WS2812-2020 limits (T0H 220-380 ns, T1H 580-1000 ns).
SPI_HZ = 3_200_000
RESET = bytes(SPI_HZ * 320 // 8_000_000)  # 320 us low; the LEDs need over 280 us
SYMBOLS = [bytes((0xE if value & high else 0x8) << 4 | (0xE if value & low else 0x8)
                 for high, low in ((128, 64), (32, 16), (8, 4), (2, 1)))
           for value in range(256)]

# Highest datasheet figures across WS2812-2020 revisions, so the estimate errs high.
CHANNEL_MA = 12
IDLE_MA = 1

DEFAULTS = {"enabled": False, "count": 76, "brightness": 0.25,
            "max_milliamps": 800, "reverse": False, "order": "GRB"}
FPS = 25
OFF = (0, 0, 0)

FAULTS = {"paper_empty", "cover_open", "printer_error", "recovery_required",
          "adapter_unavailable", "printer_unreachable", "printer_offline"}
# mode: (effect, colour, seconds per cycle). Nothing flashes faster than 1 Hz.
MODES = {
    "idle": ("breathe", (0, 110, 160), 6),
    "offline": ("breathe", (90, 40, 0), 4),
    "fault": ("breathe", (255, 0, 0), 2),
    "paper_empty": ("breathe", (255, 70, 0), 2),
    "paper_low": ("breathe", (255, 120, 0), 4),
    "printing": ("chase", (255, 255, 255), 1.5),
    "printed": ("breathe", (0, 255, 40), 1.5),
    "error": ("breathe", (255, 0, 0), 1.5),
    "web": ("chase", (0, 80, 255), 3),
    "web_print": ("chase", (0, 160, 255), 1.5),
    "nfc": ("chase", (150, 0, 255), 3),
    "nfc_print": ("chase", (200, 0, 255), 1.5),
    "pair": ("breathe", (150, 0, 255), 1.5),
    "receiving": ("chase", (0, 200, 160), 2),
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
    if effect == "breathe":
        level = .15 + .85 * (1 - math.cos(phase * math.tau)) / 2
        return [tuple(int(channel * level) for channel in colour)] * count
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
    """Expand RGB pixels to the SPI bit pattern, with a reset before and after."""
    channels = ["RGB".index(letter) for letter in order]
    return RESET + b"".join(SYMBOLS[pixel[channel]] for pixel in pixels for channel in channels) + RESET


class Strip:
    def __init__(self, options):
        import spidev
        self.options = options
        self.spi = spidev.SpiDev()
        self.spi.open(SPI_BUS, SPI_DEVICE)
        self.spi.max_speed_hz = SPI_HZ
        self.spi.mode = 0
        self.spi.bits_per_word = 8

    def show(self, pixels):
        pixels = limit(pixels, self.options["brightness"], self.options["max_milliamps"])
        if self.options["reverse"]:
            pixels = pixels[::-1]
        self.spi.writebytes2(encode(pixels, self.options["order"]))

    def close(self):
        try:
            self.show([OFF] * self.options["count"])
        finally:
            self.spi.close()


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
    shown = None
    while not stop.is_set():
        mode = get_mode()
        if mode != shown:
            LOG.info("LED mode: %s", mode)
            shown = mode
        strip.show(render(mode, time.monotonic(), count))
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
        if stop.wait(.06):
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
