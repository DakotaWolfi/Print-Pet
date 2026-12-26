#!/usr/bin/env python3
"""Print Pet and Collar Pet notice each other over Bluetooth.

An extra, and deliberately a separate program: it reads the station status like any
visitor, never talks to the printer, and nothing waits for it. Without it, or without
Bluetooth, the station works exactly as before.

Both pets only broadcast. They never pair or connect. A broadcast holds two bytes,
a version and a state (ours) or a mood (the collar's), and nothing about people.
"""
import json
import logging
import os
from pathlib import Path
import statistics
import time

LOG = logging.getLogger("fmi.friend")
# Memory only (RuntimeDirectory in the service), because it changes every few seconds.
STATE = Path("/run/fmi-print-friend/collar.json")

VERSION = 1
OUR_UUID = "8d13f2c0-27d7-4e31-9fd1-c0a1c011a002"
COLLAR_UUID = "8d13f2c0-27d7-4e31-9fd1-c0a1c011a003"
QUIET = 0xFF                    # the collar is in stealth or its software stopped

# The order is part of the broadcast. Collar Pet has the same lists in pi/print_friend.py.
STATES = ("ready", "busy", "printing", "printed", "paper_low", "paper_empty", "trouble")
MOODS = ("idle", "content", "curious", "searching", "tracking", "happy", "social", "smug", "listening",
         "sleep", "sleepy", "annoyed", "suspicious", "startled", "overwhelmed", "confused", "foxfound",
         # Not moods: the collar shows its level meter, in this colour theme.
         "music", "music_ocean", "music_sunset", "music_plasma", "music_mono", "music_fire", "music_ice",
         "music_rainbow")
COLOURS = {"idle": "#0078ff", "content": "#00c878", "curious": "#00d2ff", "searching": "#0050ff",
           "tracking": "#5a50ff", "happy": "#ffb400", "social": "#ff3ca0", "smug": "#c800ff",
           "listening": "#8c28ff", "sleep": "#140a50", "sleepy": "#32148c", "annoyed": "#ff2800",
           "suspicious": "#ff7800", "startled": "#ffff50", "overwhelmed": "#ff5078", "confused": "#78c8ff",
           "foxfound": "#ff5a00", "music": "#14ff64",
           "music_ocean": "#008cff", "music_sunset": "#ff2350", "music_plasma": "#a019ff", "music_mono": "#c8c8c8",
           "music_fire": "#ff2800", "music_ice": "#2878ff", "music_rainbow": "#ffb400"}

NEAR_RSSI, FAR_RSSI = -80, -88  # different limits, so that it does not flicker at the edge
FORGET_SECONDS = 45
HELLO_SECONDS = 15
# Bluetooth and Wi-Fi share one antenna and guests print over Wi-Fi: listen in
# short bursts, and not at all while a receipt is on its way.
LISTEN_SECONDS, REST_SECONDS = 3, 7
# Start again every second: measured on the station, that hears three times as much.
LISTEN_AGAIN_SECONDS = 1
REST_NEAR_SECONDS = 2           # follow its moods quickly while nobody prints
BUSY = ("busy", "printing")


def current(now=None):
    """The collar next to us as {"mood", "hello"}, or None. Never raises."""
    try:
        now = time.time() if now is None else now
        data = json.loads(STATE.read_text(encoding="ascii"))
        if 0 <= now - data["at"] < FORGET_SECONDS and data["mood"] in MOODS:
            return {"mood": data["mood"], "hello": now - data["since"] < HELLO_SECONDS}
    except (OSError, ValueError, TypeError, KeyError):
        pass
    return None


def our_state(mode):
    """Translate a mode of led_strip.py for the collar."""
    if mode in ("printing", "printed", "paper_low", "paper_empty"):
        return mode
    if mode in ("fault", "error", "offline"):
        return "trouble"
    return "ready" if mode == "idle" else "busy"


class Nearby:
    """Decides from single broadcasts whether the collar is here."""

    def __init__(self, path=STATE):
        self.path = path
        self.since = self.seen = 0.0
        self.near = False
        self.mood = "idle"

    def heard(self, broadcasts, now):
        """All (rssi, data) of one listening burst."""
        valid = [(rssi, data) for rssi, data in broadcasts
                 if len(data) >= 2 and data[0] == VERSION and data[1] < len(MOODS)]
        if any(len(data) >= 2 and data[1] == QUIET for _, data in broadcasts):
            self.leave()
        elif valid:
            rssi = statistics.median(rssi for rssi, _ in valid)
            if rssi >= (FAR_RSSI if self.near else NEAR_RSSI):
                if not self.near:
                    LOG.info("Collar Pet is here (%d dBm)", rssi)
                    self.near, self.since = True, now
                self.seen, self.mood = now, MOODS[valid[-1][1][1]]
        if self.near and now - self.seen >= FORGET_SECONDS:
            self.leave()
        if self.near:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps({"at": self.seen, "since": self.since, "mood": self.mood}), encoding="ascii")
            os.chmod(temp, 0o644)
            temp.replace(self.path)

    def at_once(self, rssi, data, now):
        """A single broadcast. A new mood of the collar next to us does not wait for the end
        of the burst. Arriving does: one broadcast says little about the distance."""
        if self.near and data != bytes([VERSION, MOODS.index(self.mood)]):
            self.heard([(rssi, data)], now)

    def wait(self, now):
        """We do not listen while a receipt is on its way. That is no sign that the collar left."""
        if self.near:
            self.heard([(FAR_RSSI, bytes([VERSION, MOODS.index(self.mood)]))], now)

    def leave(self):
        if self.near:
            LOG.info("Collar Pet left")
        self.near = False
        self.path.unlink(missing_ok=True)


def advertisement(data):
    from dbus_fast import Variant
    from dbus_fast.constants import PropertyAccess
    from dbus_fast.service import ServiceInterface, dbus_property, method

    class Advertisement(ServiceInterface):
        data = b""
        released = False

        @dbus_property(access=PropertyAccess.READ)
        def Type(self) -> "s":
            return "broadcast"          # nobody can connect

        @dbus_property(access=PropertyAccess.READ)
        def ServiceData(self) -> "a{sv}":
            return {OUR_UUID: Variant("ay", self.data)}

        @method()
        def Release(self):
            self.released = True

        def change(self, data):
            if data != self.data:
                self.data = data
                self.emit_properties_changed({"ServiceData": self.ServiceData})

    result = Advertisement("org.bluez.LEAdvertisement1")
    result.data = data
    return result


async def run(config):
    import asyncio
    import urllib.request
    from bleak import BleakScanner
    from dbus_fast import BusType, Message, MessageType
    from dbus_fast.aio import MessageBus
    from led_strip import choose_mode
    from pet_activity import current as pet_activity

    port = int(json.loads(Path(config).read_text(encoding="utf-8")).get("port", 8767))

    def station():
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/status", timeout=2) as response:
                status = json.load(response)
        except (OSError, ValueError):
            status = None
        return our_state(choose_mode(status, pet_activity()))

    def message(state):
        return bytes([VERSION, STATES.index(state)])

    nearby = Nearby()
    nearby.leave()                      # nothing left over from the last run
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    path = "/com/fmi/print_pet_friend"
    state = await asyncio.to_thread(station)
    advert = advertisement(message(state))
    bus.export(path, advert)
    reply = await bus.call(Message(destination="org.bluez", path="/org/bluez/hci0",
                                   interface="org.bluez.LEAdvertisingManager1", member="RegisterAdvertisement",
                                   signature="oa{sv}", body=[path, {}]))
    if reply.message_type == MessageType.ERROR:
        raise RuntimeError(f"Bluetooth cannot broadcast: {reply.error_name} {reply.body}")
    LOG.info("Broadcasting as Print Pet: %s", state)

    heard = []

    def callback(_, advertised):
        data = advertised.service_data.get(COLLAR_UUID)
        if data is not None:
            heard.append((advertised.rssi, bytes(data)))
            nearby.at_once(advertised.rssi, bytes(data), time.time())

    try:
        while bus.connected and not advert.released:
            new = await asyncio.to_thread(station)
            if new != state:
                state = new
                advert.change(message(state))
            heard.clear()
            if state in BUSY:
                nearby.wait(time.time())
            else:
                for _ in range(LISTEN_SECONDS // LISTEN_AGAIN_SECONDS):
                    async with BleakScanner(callback):
                        await asyncio.sleep(LISTEN_AGAIN_SECONDS)
                nearby.heard(list(heard), time.time())
            await asyncio.sleep(2 if state in BUSY else REST_NEAR_SECONDS if nearby.near else REST_SECONDS)
        raise RuntimeError("Bluetooth service went away")
    finally:
        nearby.leave()
        bus.disconnect()


def main():
    import argparse
    import asyncio
    import signal
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--config", default=str(Path(__file__).resolve().parent / "config.json"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO)

    async def until_stopped():
        task = asyncio.ensure_future(run(args.config))
        asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
        try:
            await task
        except asyncio.CancelledError:
            pass
    asyncio.run(until_stopped())


if __name__ == "__main__":
    main()
