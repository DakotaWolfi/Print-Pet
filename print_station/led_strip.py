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
import math
import os
from pathlib import Path
import re
import signal
import tempfile
import threading
import time
import urllib.request

import collar_lights
import friend
from pet_activity import current as pet_activity

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("fmi.leds")

# Write only: reading this file makes the vendor driver play a test animation.
DEVICE_GLOB = "/sys/bus/platform/devices/*.ledc/light"
TIMING = ("reset_ns", "t0h_ns", "t0l_ns", "t1h_ns", "t1l_ns")    # next to it

# Highest datasheet figures across WS2812-2020 revisions, so the estimate errs high.
CHANNEL_MA = 12
IDLE_MA = 1

DEFAULTS = {"enabled": False, "count": 76, "brightness": 0.25, "max_milliamps": 500,
            "reverse": False, "order": "GRB", "speed": 1.0, "states": {}}
# Settings the admin panel may change. count and order describe the hardware.
PANEL_KEYS = {"enabled", "brightness", "max_milliamps", "reverse", "speed", "states"}

# The vendor driver writes about seven kernel log lines per frame. install_leds.sh
# adds these two files, which drop them. Without the files, movement stops a while
# after each change so the logs cannot fill the Pi's small RAM disk.
QUIET_FILES = (Path("/etc/rsyslog.d/00-print-pet-leds.conf"),
               Path("/etc/systemd/journald.conf.d/print-pet-leds.conf"))
FPS, LIMITED_FPS = 20, 8
MOTION_SECONDS = 20
REFRESH_SECONDS = 60
PREVIEW = ROOT / ".private" / "led_preview.json"
PREVIEW_SECONDS = 8
OFF = (0, 0, 0)
# Draws whole frames, and the mood comes from the collar. A preview shows its idle mood.
COLLAR = "collar"

FAULTS = {"paper_empty", "cover_open", "printer_error", "recovery_required",
          "adapter_unavailable", "printer_unreachable", "printer_offline"}
# Drawn over the normal animation, which stays visible where the warning effect is dark.
WARNINGS = {"paper_low", "paper_empty", "error", "fault"}
# The LEDs share the power supply with the printer, so nothing flashes on top of these.
PRINTING = {"printing", "processing", "web_print", "nfc_print"}
# mode: (label, default effect, default colour)
MODES = {
    "idle": ("Ready", "breathe", "#003c5a"),
    "web": ("Web visitor", "wave", "#0050ff"),
    "web_print": ("Web receipt", "fill", "#00a0ff"),
    "nfc": ("NFC tap", "wag", "#9600ff"),
    "nfc_print": ("NFC receipt", "fill", "#c800ff"),
    "pair": ("NFC pairing", "theatre", "#9600ff"),
    "receiving": ("Receiving artwork", "run", "#00c8a0"),
    "processing": ("Checking artwork", "rainbow", "#ffffff"),
    "printing": ("Printing", "run", "#ffffff"),
    "printed": ("Printed", "twinkle", "#00ff28"),
    "paper_low": ("Paper low", "alert", "#ff7800"),
    "paper_empty": ("Paper empty", "alert", "#ff2800"),
    "error": ("Print error", "heartbeat", "#ff0000"),
    "fault": ("Printer fault", "alert", "#ff0000"),
    "offline": ("Station not answering", "steady", "#3c1900"),
    # Only while the station is idle. White stands for the colour of the collar's mood.
    "friend_hello": ("Collar Pet arrives", "confetti", "#ffffff"),
    "friend": ("Collar Pet nearby", COLLAR, "#ffffff"),
}


def noise(*key):
    """Repeatable value from 0 to 1, so every effect depends only on time."""
    return math.sin(sum(part * factor for part, factor in zip(key, (12.9898, 78.233)))) * 43758.5453 % 1


def wheel(position):
    position = position % 1 * 3
    part = int((position % 1) * 255)
    return ((255 - part, part, 0), (0, 255 - part, part), (part, 0, 255 - part))[int(position)]


def swing(cycles):
    return .5 + .5 * math.cos(2 * math.pi * cycles)


def heartbeat(t, i, n):
    beat = t % 1.4
    return max(.1, *(math.exp(-((beat - at) / .09) ** 2) for at in (.15, .45)))


def alert(t, i, n):
    """Two soft flashes from the middle to both ends, then a pause. Dark in between."""
    beat = t % 4 - .5 * abs(2 * i - n + 1) / n
    return max(math.exp(-((beat - at) / .16) ** 2) for at in (.4, 1.1))


def sparkle(t, i):
    """Brightness of one LED that lights up now and then, and a number naming that flash."""
    t = t / 1.6 + noise(i, 1)
    flash = int(t)
    return (math.sin(math.pi * (t % 1)) if noise(i, flash) > .6 else 0), flash


def flicker(t, i, n):
    step, mix = int(t * 7), t * 7 % 1
    group = i // 3
    return .25 + .75 * (noise(group, step) * (1 - mix) + noise(group, step + 1) * mix)


def dim(level, colour):
    return tuple(int(channel * min(1, level)) for channel in colour)


# Brightness of LED i of n after t seconds, from 0 to 1. These use the chosen colour.
SHADES = {
    "steady": ("Steady", lambda t, i, n: 1),
    "breathe": ("Breathe", lambda t, i, n: .15 + .85 * swing(t / 4)),
    "heartbeat": ("Heartbeat", heartbeat),
    "alert": ("Warning flashes", alert),
    "blink": ("Slow blink", lambda t, i, n: 1 if t % 1.6 < .8 else .06),
    "run": ("Running light", lambda t, i, n: max(.06, 1 - (t / 3 * n - i) % n / max(4, n // 4))),
    "wag": ("Tail wag", lambda t, i, n: max(.06, 1 - abs(i - swing(t / 2) * (n - 1)) / max(3, n / 8))),
    "fill": ("Fill up", lambda t, i, n: 1 if i < (t % 3) / 2.4 * n else .06),
    "theatre": ("Theatre lights", lambda t, i, n: 1 if (i - int(t * 4)) % 4 == 0 else .06),
    "wave": ("Wave", lambda t, i, n: .12 + .88 * swing(2 * i / n - t / 3)),
    "twinkle": ("Twinkle", lambda t, i, n: .12 + .88 * sparkle(t, i)[0]),
    "flicker": ("Fire flicker", flicker),
}
# These choose their own colours.
PAINTINGS = {
    "rainbow": ("Rainbow", lambda t, i, n: wheel(i / n - t / 4)),
    "aurora": ("Northern lights", lambda t, i, n: dim(
        .3 + .7 * swing(i / n * 1.5 + t / 7), wheel(.5 + .2 * math.sin(2 * math.pi * (i / n + t / 11))))),
    "confetti": ("Confetti", lambda t, i, n: dim(sparkle(t, i)[0], wheel(noise(i, sparkle(t, i)[1] + .5)))),
    "off": ("Off", lambda t, i, n: OFF),
}
EFFECTS = {**SHADES, **PAINTINGS, COLLAR: ("Same as the Collar Pet",)}


def look(effect, colour):
    """Validate one effect and "#rrggbb" colour."""
    if not isinstance(effect, str) or effect not in EFFECTS:
        raise ValueError("Unknown LED effect")
    if not isinstance(colour, str) or not re.fullmatch("#[0-9a-fA-F]{6}", colour):
        raise ValueError("LED colours must look like #00ff28")
    return {"effect": effect, "colour": colour.lower()}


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
    if type(result["speed"]) not in (int, float) or not .25 <= result["speed"] <= 3:
        raise ValueError("leds speed must be 0.25-3")
    states = result["states"]
    if not isinstance(states, dict) or set(states) - set(MODES) or any(
            not isinstance(state, dict) or set(state) != {"effect", "colour"} for state in states.values()):
        raise ValueError("leds states must give an effect and a colour for known states")
    result["states"] = {mode: look(**states[mode]) if mode in states else look(*default)
                        for mode, (_, *default) in MODES.items()}
    if not isinstance(result["order"], str) or sorted(result["order"]) != ["B", "G", "R"]:
        raise ValueError("leds order must arrange the letters R, G and B")
    return result


def choose_mode(status, activity, collar=None):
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
    if status.get("paper_near_end") is True:
        return "paper_low"
    if collar:
        return "friend_hello" if collar["hello"] else "friend"
    return "idle"


def choose_scene(status, activity, collar=None):
    """(mode, normal mode below it). The second is None unless a warning is drawn over it."""
    mode = choose_mode(status, activity, collar)
    if status is None:
        return mode, None
    if mode in WARNINGS:
        if activity in MODES and activity != "idle" and activity not in WARNINGS:
            return mode, activity
        calm = {**status, "printer_state": "ready", "printing": False, "paper_near_end": False}
        return mode, choose_mode(calm, "idle", collar)
    if status.get("paper_near_end") is True and mode not in PRINTING:
        return "paper_low", mode
    return mode, None


def compose(shown, seconds, count):
    """One frame of a look. With "under", a warning blends into the normal animation."""
    frame = render(shown["effect"], shown["colour"], seconds, count)
    under = shown.get("under")
    if not under or shown["effect"] not in SHADES:
        return frame
    shade, colour = SHADES[shown["effect"]][1], bytes.fromhex(shown["colour"][1:])
    mixed = []
    for index, normal in enumerate(render(under["effect"], under["colour"], seconds, count)):
        level = max(0, min(1, shade(seconds, index, count)))
        mixed.append(tuple(int(a * (1 - level) + b * level) for a, b in zip(normal, colour)))
    return mixed


def render(effect, colour, seconds, count):
    """Full-brightness RGB pixels after some seconds. LED 0 is the data input end."""
    if effect.startswith(COLLAR):
        return collar_lights.render(effect[len(COLLAR) + 1:], seconds, count)
    if effect in PAINTINGS:
        paint = PAINTINGS[effect][1]
        return [paint(seconds, index, count) for index in range(count)]
    rgb = bytes.fromhex(colour[1:])
    shade = SHADES[effect][1]
    return [dim(shade(seconds, index, count), rgb) for index in range(count)]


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
        self.path = paths[0]
        self.fd = os.open(self.path, os.O_WRONLY)

    def prepare(self, pixels):
        pixels = limit(pixels, self.options["brightness"], self.options["max_milliamps"])
        if self.options["reverse"]:
            pixels = pixels[::-1]
        return encode(pixels, self.options["order"])

    def write(self, data):
        # One raw write per frame. This driver returns 0 on success, which
        # buffered file objects would treat as "try again" forever.
        if os.write(self.fd, data) == 0:
            return
        rounds = self.recover(data)
        if not rounds:
            raise RuntimeError("LED controller transfer failed. Reboot the Pi if this repeats.")
        LOG.info("LED controller recovered from a failed transfer (round %d)", rounds)

    def recover(self, data):
        """Clear the driver's stale result. Returns the rounds it took, 0 for no success.

        The driver (ledc-sunxi.c) forgets to clear "result" after an error. From then on
        it no longer waits and stops the DMA of every frame at once, which fails again.
        Frames of up to 32 LEDs go without DMA, so they finish anyway and replace the
        error by "complete". A further short frame takes that away, if its interrupt comes
        before the driver looks. So send many, with the shortest signal timing (4 instead
        of 330 us) and on the CPU that handles the interrupt. Two good long frames are
        the proof: with a stale result the second one fails.
        """
        folder = Path(self.path).parent
        timing = {name: (folder / name).read_text().split()[0] for name in TIMING}
        cpus = os.sched_getaffinity(0)
        for attempt in range(1, 11):
            try:
                os.sched_setaffinity(0, {0})
                for name in TIMING:
                    (folder / name).write_text("84")
                for _ in range(100):
                    os.write(self.fd, bytes(3))
                    time.sleep(.0005)
            finally:
                for name, value in timing.items():
                    (folder / name).write_text(value)
                os.sched_setaffinity(0, cpus)
            if os.write(self.fd, data) == 0:
                time.sleep(.01)
                if os.write(self.fd, data) == 0:
                    return attempt
            time.sleep(.01)
        return 0

    def show(self, pixels):
        self.write(self.prepare(pixels))

    def close(self):
        try:
            self.show([OFF] * self.options["count"])
        except (OSError, RuntimeError):
            LOG.warning("Could not switch the strip off")
        finally:
            os.close(self.fd)


def request_preview(effect, colour):
    """Called by the web app: ask the LED service to show one look for a few seconds."""
    data = {**look(effect, colour), "at": time.time()}
    PREVIEW.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile("w", dir=PREVIEW.parent, delete=False) as temp:
        path = Path(temp.name)
        json.dump(data, temp)
    try:
        path.replace(PREVIEW)
    finally:
        path.unlink(missing_ok=True)


def read_preview():
    try:
        data = json.loads(PREVIEW.read_text(encoding="utf-8"))
        if 0 <= time.time() - data["at"] < PREVIEW_SECONDS:
            return {**look(data["effect"], data["colour"]), "at": data["at"]}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def panel(conf):
    """Everything the admin panel needs to draw its LED controls."""
    options = settings(conf)
    return {"settings": {key: options[key] for key in PANEL_KEYS},
            "defaults": {mode: look(*default) for mode, (_, *default) in MODES.items()},
            "states": {mode: value[0] for mode, value in MODES.items()},
            "effects": {name: {"label": value[0], "colour": name in SHADES} for name, value in EFFECTS.items()},
            "installed": bool(glob.glob(DEVICE_GLOB)), "smooth": logs_quiet()}


def logs_quiet():
    return all(path.is_file() for path in QUIET_FILES)


class Monitor(threading.Thread):
    """Read station state and settings away from the animation loop, so a slow reply never stutters."""

    def __init__(self, config, stop):
        super().__init__(daemon=True)
        self.config = Path(config)
        self.stop = stop
        self.mode, self.under = "offline", None
        self.preview = None
        self.collar = None
        self.changed = self.config.stat().st_mtime_ns
        conf = json.loads(self.config.read_text(encoding="utf-8"))
        self.options = settings(conf)
        self.url = f"http://127.0.0.1:{int(conf.get('port', 8767))}/api/status"

    def reload(self):
        """Follow changes saved by the admin panel. A broken file keeps the last good settings."""
        try:
            changed = self.config.stat().st_mtime_ns
            if changed == self.changed:
                return
            self.changed = changed
            self.options = settings(json.loads(self.config.read_text(encoding="utf-8")))
            LOG.info("LED settings updated")
        except (OSError, ValueError) as exc:
            LOG.warning("Keeping previous LED settings: %s", exc)

    def poll(self):
        self.reload()
        self.preview = read_preview()
        try:
            with urllib.request.urlopen(self.url, timeout=2) as response:
                status = json.load(response)
        except (OSError, ValueError):
            status = None
        self.collar = friend.current()
        self.mode, self.under = choose_scene(status, pet_activity(), self.collar)

    def dressed(self, mode):
        """The look chosen for a mode, with the mood of the collar filled in."""
        shown, collar = self.options["states"][mode], self.collar
        if collar and shown["effect"] == COLLAR:
            shown = {**shown, "effect": f"{COLLAR} {collar['mood']}"}
        elif collar and mode.startswith("friend") and shown["colour"] == "#ffffff":
            shown = {**shown, "colour": friend.COLOURS[collar["mood"]]}
        return shown

    def scene(self):
        """(name, look, options) to show right now."""
        options, preview, mode, under = self.options, self.preview, self.mode, self.under
        if preview:
            return "preview", preview, options
        if not options["enabled"]:
            return "off", look("off", "#000000"), options
        shown = self.dressed(mode)
        if under:
            shown = {**shown, "under": self.dressed(under)}
        return mode, shown, options

    def run(self):
        while not self.stop.is_set():
            try:
                self.poll()
            except Exception:
                LOG.exception("Could not read station state")
            self.stop.wait(1)


def animate(strip, get_scene, stop):
    current = sent = None
    started = sent_at = 0
    quiet = False
    while not stop.is_set():
        scene = get_scene()
        now = time.monotonic()
        if scene != current:
            if current is None or scene[0] != current[0]:
                LOG.info("LED mode: %s", scene[0])
            current, started, quiet = scene, now, logs_quiet()
        _, shown, options = scene
        strip.options = options
        effect, elapsed = shown["effect"], now - started
        if not quiet and elapsed > MOTION_SECONDS:
            elapsed = MOTION_SECONDS
            effect = "steady" if effect in SHADES else effect
        data = strip.prepare(compose({**shown, "effect": effect}, elapsed * options["speed"], options["count"]))
        if data != sent or now - sent_at >= REFRESH_SECONDS:
            strip.write(data)
            sent, sent_at = data, now
        stop.wait(1 / (FPS if quiet else LIMITED_FPS))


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
    stop = threading.Event()
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: stop.set())
    monitor = Monitor(args.config, stop)
    strip = Strip(monitor.options)
    try:
        if args.test:
            test_sequence(strip, monitor.options["count"], stop)
        else:
            monitor.start()
            animate(strip, monitor.scene, stop)
    finally:
        strip.close()


if __name__ == "__main__":
    main()
