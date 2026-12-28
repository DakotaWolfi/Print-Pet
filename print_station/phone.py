"""Print Pet phone line: call an extension, say who did what, get an AWOO fine printed.

A separate, optional service. It hands finished fines to the print station like any other
guest, so limits, queue, history and printer checks stay in one place, and printing does
not depend on it. Recordings are kept in memory until they are text and never saved.

  python3 phone.py             run (fmi-print-phone.service)
  python3 phone.py --setup     enter the extension and its password
  python3 phone.py --check     test voice, speech recognition and the login
"""
import argparse
from array import array
import getpass
import io
import json
import logging
import math
import os
from pathlib import Path
import queue
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
import wave

import phone_sip
from phone_sip import RATE

ROOT = Path(__file__).resolve().parent
SETTINGS = ROOT / ".private" / "phone.json"
SPEECH = Path.home() / ".local/share/print-pet-phone"
LOG = logging.getLogger("fmi.phone")
DEFAULTS = {
    "server": "", "port": 5060, "extension": "", "login": "", "password": "",
    "language": "en",            # of the voice: en or de. Callers may speak either.
    "calls_per_hour": 3,         # printed fines per caller
    "record_seconds": 15, "speech": True, "threads": 4,
    "api": "http://127.0.0.1:8767",
}
MAX_CALL = 240
PAUSE = 2.0  # this much silence ends a sentence

MENU = {
    "1": ("Unlicensed howling", "Heulen ohne Lizenz"),
    "2": ("Excessive cuteness", "Übermäßige Niedlichkeit"),
    "3": ("Stealing snacks", "Snackdiebstahl"),
    "4": ("Tail wagging in a no wag zone", "Schwanzwedeln im Wedelverbot"),
    "5": ("Failure to AWOO", "Unterlassenes AWOO"),
}
SAY = {
    "en": {
        "hello": "Ah wooo! F M I, Department of Unlicensed Howling. Your phone number will be printed on the fine. ",
        "speak": "After the tone, say who did what. For example: Max, for stealing snacks. Then press hash. "
                 "Or press zero for the keypad menu.",
        "menu": "Choose an offence. {items} ",
        "item": "{key}: {name}. ",
        "who": "After the tone, say the name of the offender. Or press hash to skip.",
        "wait": "One moment. The wolf is thinking.",
        "confirm": "I understood: {name}, for {offence}. Press 1 to print the fine. Press 2 to try again.",
        "confirm_plain": "The offence is: {offence}. Press 1 to print the fine. Press 2 to try again.",
        "unheard": "Sorry, I did not understand that. ",
        "printed": "Fine number {number} is printing. Ah woo responsibly. Goodbye!",
        "limit": "You have reported enough crimes for now. Please call again later. Goodbye!",
        "busy": "The printer is very busy right now. Please call again later. Goodbye!",
        "paper_empty": "The wolf has run out of paper. Please call again later. Goodbye!",
        "trouble": "The printer does not feel well. Please call again later. Goodbye!",
        "bye": "Nothing was printed. Goodbye!",
    },
    "de": {
        "hello": "Ah wuuh! F M I, Abteilung für unlizenziertes Heulen. Deine Telefonnummer wird auf den Strafzettel gedruckt. ",
        "speak": "Sag nach dem Ton, wer was getan hat. Zum Beispiel: Max, wegen Snackdiebstahl. Drücke dann Raute. "
                 "Oder drücke die Null für das Tastenmenü.",
        "menu": "Wähle ein Vergehen. {items} ",
        "item": "{key}: {name}. ",
        "who": "Sag nach dem Ton den Namen des Täters. Oder drücke Raute zum Überspringen.",
        "wait": "Einen Moment. Der Wolf denkt nach.",
        "confirm": "Ich habe verstanden: {name}, wegen {offence}. Drücke 1 zum Drucken. Drücke 2 für einen neuen Versuch.",
        "confirm_plain": "Das Vergehen ist: {offence}. Drücke 1 zum Drucken. Drücke 2 für einen neuen Versuch.",
        "unheard": "Das habe ich leider nicht verstanden. ",
        "printed": "Strafzettel Nummer {number} wird gedruckt. Heule verantwortungsvoll. Tschüss!",
        "limit": "Du hast erst mal genug Verbrechen gemeldet. Bitte ruf später wieder an. Tschüss!",
        "busy": "Der Drucker ist gerade sehr beschäftigt. Bitte ruf später wieder an. Tschüss!",
        "paper_empty": "Der Wolf hat kein Papier mehr. Bitte ruf später wieder an. Tschüss!",
        "trouble": "Dem Drucker geht es nicht gut. Bitte ruf später wieder an. Tschüss!",
        "bye": "Es wurde nichts gedruckt. Tschüss!",
    },
}
NOBODY = "Suspicious Wolf"


# --- settings ----------------------------------------------------------------------------

def load_settings(path=SETTINGS):
    conf = dict(DEFAULTS)
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        saved = {}
    conf.update({key: value for key, value in saved.items() if key in DEFAULTS})
    if conf["language"] not in SAY:
        conf["language"] = "en"
    conf["port"] = int(conf["port"])
    conf["threads"] = min(8, max(1, int(conf["threads"])))
    conf["calls_per_hour"] = max(1, int(conf["calls_per_hour"]))
    conf["record_seconds"] = min(30, max(3, int(conf["record_seconds"])))
    return conf


def save_settings(conf, path=SETTINGS):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as target:
        json.dump(conf, target, indent=2)
        target.write("\n")
    os.chmod(temp, 0o600)
    os.replace(temp, path)


def setup():
    conf = load_settings()
    print("The values are on the page of your extension in GURU3 (My Extensions, key icon).")
    for key, label in (("server", "SIP server"), ("extension", "Extension"), ("language", "Voice, en or de")):
        conf[key] = input(f"{label} [{conf[key]}]: ").strip() or conf[key]
    host, colon, port = conf["server"].partition(":")
    if colon and port.isdigit():
        conf["server"], conf["port"] = host, int(port)
    if not re.fullmatch(r"[A-Za-z0-9.-]+", conf["server"]) or not re.fullmatch(r"[A-Za-z0-9_.+-]+", conf["extension"]):
        raise SystemExit("Server or extension is missing or contains unexpected characters. Nothing was saved.")
    if conf["language"] not in SAY:
        raise SystemExit("The voice must be en or de. Nothing was saved.")
    secret = getpass.getpass("SIP password (not shown, empty keeps the saved one): ")
    conf["password"] = secret or conf["password"]
    if not conf["password"]:
        raise SystemExit("A password is needed. Nothing was saved.")
    save_settings(conf)
    print("Saved.")


# --- voice -------------------------------------------------------------------------------

def resample(samples, source, target):
    """Linear, with an average over the skipped samples when going down."""
    if source == target or not samples:
        return array("h", samples)
    ratio, count = source / target, int(len(samples) * target / source)
    if ratio > 1:
        sums, total = [0], 0
        for sample in samples:
            total += sample
            sums.append(total)
        half = ratio / 2
        out = array("h")
        for index in range(count):
            middle = index * ratio
            low, high = max(0, round(middle - half)), min(len(samples), round(middle + half) + 1)
            out.append((sums[high] - sums[low]) // max(1, high - low))
        return out
    last = len(samples) - 1
    out = array("h")
    for index in range(count):
        at = index * ratio
        low = int(at)
        part = at - low
        out.append(int(samples[low] * (1 - part) + samples[min(last, low + 1)] * part))
    return out


def read_wav(data):
    """espeak-ng writes to a pipe and leaves the length in the header wrong."""
    with wave.open(io.BytesIO(data)) as source:
        if source.getsampwidth() != 2 or source.getnchannels() != 1:
            raise ValueError("Unexpected voice format")
        raw = source.readframes(len(data))
        return array("h", raw[:len(raw) // 2 * 2]), source.getframerate()


def tone(frequency, seconds, level=6000):
    return array("h", [int(level * math.sin(2 * math.pi * frequency * index / RATE)) for index in range(int(RATE * seconds))])


class Voice:
    def __init__(self, language):
        self.language, self.cache = language, {}
        self.program = shutil.which("espeak-ng")

    def say(self, text):
        if text in self.cache:
            return self.cache[text]
        if not self.program:
            raise RuntimeError("espeak-ng is not installed")
        # The text comes from callers: it goes in through standard input, never as an option.
        result = subprocess.run([self.program, "-v", "de" if self.language == "de" else "en-us", "-s", "155",
                                 "-b", "1", "--stdin", "--stdout"], input=text.encode(), capture_output=True, timeout=15, check=True)
        samples = resample(*read_wav(result.stdout), RATE)
        if len(self.cache) < 60:
            self.cache[text] = samples
        return samples


# --- speech recognition ------------------------------------------------------------------

class Listener:
    """Talks to phone_listen.py. Without it the keypad menu still works."""

    def __init__(self, threads, python=SPEECH / "venv/bin/python", model=SPEECH / "model"):
        self.command = [str(python), str(ROOT / "phone_listen.py"), str(model), str(threads)]
        self.available = Path(python).exists() and Path(model).exists()
        self.process, self.answers, self.ready = None, None, False
        self.retry_at = 0.0
        self.lock = threading.Lock()

    def start(self):
        if not self.available or time.monotonic() < self.retry_at or (self.process and self.process.poll() is None):
            return
        self.retry_at = time.monotonic() + 60
        self.ready = False
        try:
            self.process = subprocess.Popen(self.command, stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        except OSError as exc:
            LOG.warning("Speech recognition does not start: %s", exc)
            return
        answers = self.answers = queue.Queue()
        threading.Thread(target=self._read, args=(self.process, answers), daemon=True).start()

    def _read(self, process, answers):
        for line in process.stdout:
            try:
                answer = json.loads(line)
            except ValueError:
                continue
            if answer.get("ready"):
                if process is self.process:
                    self.ready = True
                LOG.info("Speech recognition ready")
            else:
                answers.put(answer)
        answers.put(None)
        if process is self.process:
            self.ready = False
            LOG.warning("Speech recognition stopped, the keypad menu stays")

    def text(self, samples, timeout=25):
        """Returns "" when nothing was understood."""
        with self.lock:
            if not self.ready:
                self.start()
                return ""
            data = resample(samples, RATE, 16000).tobytes()
            try:
                self.process.stdin.write(struct.pack("<I", len(data)) + data)
                self.process.stdin.flush()
                answer = self.answers.get(timeout=timeout)
            except (OSError, queue.Empty):
                answer = None
                self.process.kill()  # start() brings a fresh one
                self.ready = False
                self.start()
            return str((answer or {}).get("text", ""))

    def stop(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()


START = re.compile(
    r"^(?:(?:ah?\W*woo+|hello|hi|hey|hallo|moin|okay|ok|so|um|uh|ähm?|please|bitte)\b[\s,.!-]*)*"
    r"(?:(?:i\s+(?:want|would like|'d like|need)\s+to|i'd like to|ich (?:möchte|will|würde gerne?))\s+)?"
    r"(?:(?:report|fine|issue a fine (?:for|to)|give a fine to|a fine for|this is about|es geht um|"
    r"(?:ein(?:en)? )?(?:strafzettel|bußgeld) (?:für|an))\s+)?", re.I)
SPLIT = re.compile(r"\s*[,.;:]?\s+(?:for|because(?: of)?|wegen|weil|für)\s+|\s*[,;:]\s+", re.I)


def understand(text):
    """Turns "I want to report Max for stealing snacks" into (name, offence)."""
    text = re.sub(r"\s+", " ", "".join(c if c.isprintable() else " " for c in text)).strip(" .,!?\"'")
    rest = text[START.match(text).end():].strip(" .,") or text
    parts = SPLIT.split(rest, maxsplit=1)
    if len(parts) == 2 and parts[0].strip() and parts[1].strip() and len(parts[0]) <= 40:
        name, offence = parts
        name = re.sub(r"\s+(?:melden|anzeigen)$", "", name.strip(), flags=re.I)
        offence = re.sub(r"\s+(?:melden|anzeigen)$", "", offence.strip(), flags=re.I)
        offence = re.sub(r"^(?:for|because of|wegen)\s+", "", offence, flags=re.I)
        if re.sub(r"\W", "", offence) and re.sub(r"\W", "", name):
            return name[:1].upper() + name[1:], offence[:1].upper() + offence[1:80]
    return NOBODY, rest[:1].upper() + rest[1:80]


# --- printing ----------------------------------------------------------------------------

class PrintError(Exception):
    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


class Station:
    """The print station as a guest sees it."""

    def __init__(self, api, config=ROOT / "config.json"):
        self.api, self.config = api, config

    def _post(self, payload):
        request = urllib.request.Request(self.api + "/api/print", json.dumps(payload).encode(),
                                         {"Content-Type": "application/json", "User-Agent": "Print Pet phone line"})
        try:
            with urllib.request.urlopen(request, timeout=20) as answer:
                return answer.status, json.load(answer)
        except urllib.error.HTTPError as exc:
            try:
                return exc.code, json.load(exc)
            except ValueError:
                return exc.code, {}
        except (OSError, ValueError):
            raise PrintError("trouble") from None

    @staticmethod
    def one_print():
        """While guests need the code from the display, a call gets a pass for one print,
        like the ones from the admin page. The code on the display stays valid."""
        import print_pass
        import receipt_store
        token = print_pass.generate()
        receipt_store.issue_pass(token, 1, 120)
        return token

    def amount(self):
        try:
            conf = json.loads(self.config.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            conf = {}
        return str(conf.get("default_amount", "350.00")), str(conf.get("currency", "CHF"))

    def fine(self, name, offence, number, message, patience=25):
        amount, currency = self.amount()
        payload = {"name": name[:40], "offence": offence[:80], "message": message[:160], "amount": amount,
                   "currency": currency, "issuer": "Phone " + number if number else "Phone, number withheld"}
        end = time.monotonic() + patience
        while True:
            status, answer = self._post(payload)
            code, error = str(answer.get("code", "")), str(answer.get("error", ""))
            if status == 202:
                return int(answer["id"])
            if status == 403 and code == "guest_code_invalid" and "print_pass" not in payload:
                try:
                    payload["print_pass"] = self.one_print()
                except Exception as exc:
                    LOG.warning("No print pass: %s", type(exc).__name__)
                    raise PrintError("trouble") from None
                continue
            if status == 429 and "cooldown" in error.lower() and time.monotonic() < end:
                time.sleep(2)
                continue
            LOG.warning("The station did not take the fine (%s %s)", status, code or error)
            raise PrintError("busy" if status == 429 or code == "queue_full"
                             else "paper_empty" if code == "paper_empty" else "trouble")


# --- the conversation --------------------------------------------------------------------

class Gone(Exception):
    """The caller hung up, or the call took too long."""


class Conversation:
    def __init__(self, call, voice, listener, station, conf):
        self.call, self.voice, self.listener, self.station, self.conf = call, voice, listener, station, conf
        self.words = SAY[conf["language"]]
        self.end = time.monotonic() + MAX_CALL

    def check(self):
        if self.call.ended.is_set() or time.monotonic() > self.end:
            raise Gone
        # Hung up without telling us. Phones that stay silent still send packets now and then.
        if time.monotonic() - self.call.audio.last_packet > 60:
            raise Gone

    def key(self, timeout=0.0):
        end = time.monotonic() + timeout
        while True:
            self.check()
            try:
                return self.call.keys.get(timeout=min(0.1, max(0.001, end - time.monotonic())))
            except queue.Empty:
                if time.monotonic() >= end:
                    return ""

    def say(self, text, keys=""):
        """Speaks. A key from keys interrupts and is returned."""
        self.call.audio.play(self.voice.say(text))
        while not self.call.audio.idle.is_set():
            key = self.key(0.1)
            if key and key in keys:
                self.call.audio.stop()
                return key
        return ""

    def ask(self, text, keys, wait=8):
        return self.say(text, keys) or self._wait(keys, wait)

    def _wait(self, keys, wait):
        end = time.monotonic() + wait
        while time.monotonic() < end:
            key = self.key(end - time.monotonic())
            if key and key in keys:
                return key
        return ""

    def listen(self, stop="#", seconds=None):
        """Records after a tone. Returns (samples, key that ended it)."""
        audio, key = self.call.audio, ""
        audio.play(tone(880, 0.3))
        while not audio.idle.is_set():
            self.check()
            time.sleep(0.02)
        audio.record(True)
        start, heard, loud_at, floor = time.monotonic(), False, 0.0, 250
        seen, limit = 0, seconds or self.conf["record_seconds"]
        while time.monotonic() - start < limit:
            pressed = self.key(0.1)
            if pressed and pressed in stop:
                key = pressed
                break
            part = audio.recorded[seen:]
            seen += len(part)
            if part:
                level = math.sqrt(sum(sample * sample for sample in part) / len(part))
                if level > max(500, floor * 3):
                    heard, loud_at = True, time.monotonic()
                else:
                    floor = 0.9 * floor + 0.1 * level  # follows the noise in the hall
            if heard and time.monotonic() - loud_at > PAUSE:  # some phones send nothing at all while it is quiet
                break
            if not heard and time.monotonic() - start > 7:
                break
        recorded = audio.record(False)
        return (recorded if heard or key == "#" and len(recorded) > RATE else array("h")), key

    def transcribe(self, samples):
        if len(samples) < RATE // 4:
            return ""
        result = []
        worker = threading.Thread(target=lambda: result.append(self.listener.text(samples)), daemon=True)
        worker.start()
        self.say(self.words["wait"])
        while worker.is_alive():
            self.call.audio.play(tone(440, 0.08, 2500))
            worker.join(1.0)
            self.check()
        return result[0] if result else ""

    def by_voice(self):
        """Returns (name, offence, message), or None for the keypad menu."""
        for _ in range(2):
            if self.say(self.words["speak"], "0") == "0":
                return None
            samples, key = self.listen("#0")
            if key == "0":
                return None
            text = self.transcribe(samples)
            if len(re.sub(r"\W", "", text)) >= 2:
                name, offence = understand(text)
                return name, offence, f'Caller said: "{text[:140]}"'
            self.say(self.words["unheard"])
        return None

    def by_keys(self):
        german = self.conf["language"] == "de"
        items = "".join(self.words["item"].format(key=key, name=names[german]) for key, names in MENU.items())
        for _ in range(3):
            key = self.ask(self.words["menu"].format(items=items), "".join(MENU))
            if key:
                break
        else:
            return None
        name = ""
        if self.listener.ready and self.say(self.words["who"], "#") != "#":
            samples, _ = self.listen("#", 6)
            name = re.sub(r"[^\w .'-]", "", self.transcribe(samples)).strip(" .")[:40]
        return name or NOBODY, MENU[key][german], "Reported by phone."

    def run(self, allowed=lambda: True):
        """Returns the number of the printed fine or None."""
        time.sleep(0.4)
        if not allowed():
            self.say(self.words["limit"])
            return None
        voice = self.listener.ready
        if self.say(self.words["hello"], "0" if voice else "") == "0":
            voice = False
        for _ in range(4):
            report = self.by_voice() if voice else self.by_keys()
            if report is None and voice:
                voice = False
                continue
            if report is None:
                break
            name, offence, message = report
            text = (self.words["confirm_plain"] if name == NOBODY else self.words["confirm"]).format(name=name, offence=offence)
            answer = self.ask(text, "12") or self.ask(text, "12")
            if answer == "1":
                try:
                    number = self.station.fine(name, offence, self.call.number, message)
                except PrintError as exc:
                    self.say(self.words[exc.reason])
                    return None
                self._farewell(self.words["printed"].format(number=number))
                return number
            if not answer:
                break
        self.say(self.words["bye"])
        return None

    def _farewell(self, text):
        try:
            self.say(text)
        except Gone:
            pass  # the fine is printed either way


class Line:
    def __init__(self, conf, voice=None, listener=None, station=None):
        self.conf = conf
        self.voice = voice or Voice(conf["language"])
        self.listener = listener or Listener(conf["threads"])
        self.station = station or Station(conf["api"])
        self.recent = {}

    def allowed(self, number):
        """Callers who hide their number share one allowance."""
        now = time.monotonic()
        self.recent = {key: kept for key, times in self.recent.items()
                       if (kept := [at for at in times if now - at < 3600])}
        return len(self.recent.get(number, [])) < self.conf["calls_per_hour"]

    def on_call(self, call):
        LOG.info("Call answered")  # no numbers in the log
        talk = Conversation(call, self.voice, self.listener, self.station, self.conf)
        try:
            number = talk.run(lambda: self.allowed(call.number))
        except Gone:
            number = None
        if number is not None:
            self.recent.setdefault(call.number, []).append(time.monotonic())
        LOG.info("Call over, %s", f"fine {number}" if number is not None else "nothing printed")

    def warm_up(self):
        """Speaks the fixed sentences once, so callers do not wait for them."""
        words = SAY[self.conf["language"]]
        for text in words.values():
            if "{" not in text:
                self.voice.say(text)


def phone_for(conf, on_call):
    return phone_sip.Phone(conf["server"], str(conf["extension"]), conf["password"], on_call,
                           port=conf["port"], login=conf["login"])


def check(conf):
    """Everything short of a real call. Prints nothing on paper."""
    good = True
    try:
        sentence = Voice("en").say("Max, for stealing snacks.")
        print(f"Voice: works ({len(sentence) / RATE:.1f} s spoken)")
    except Exception as exc:
        print(f"Voice: {exc}")
        return False
    listener = Listener(conf["threads"])
    if not conf["speech"] or not listener.available:
        print("Speech recognition: not installed, callers get the keypad menu")
    else:
        listener.start()
        end = time.monotonic() + 90
        while not listener.ready and listener.process.poll() is None and time.monotonic() < end:
            time.sleep(0.2)
        start = time.monotonic()
        text = listener.text(sentence, 60) if listener.ready else ""
        took = time.monotonic() - start
        good = bool(text)
        print(f'Speech recognition: understood "{text}" in {took:.1f} s' if text else "Speech recognition: does not work, callers get the keypad menu")
        if took > 15:
            print("  That is slow. Set \"speech\" to false in .private/phone.json for the keypad menu only.")
        listener.stop()
    if not conf["server"] or not conf["password"]:
        print("Login: not set up yet, run: python3 phone.py --setup")
        return False
    if subprocess.run(["systemctl", "is-active", "--quiet", "fmi-print-phone.service"], check=False).returncode == 0:
        print("Login: the service is running, see: journalctl -u fmi-print-phone -n 5")
        return good
    phone = phone_for(conf, lambda call: None)
    phone.start()
    connected = phone.registered.wait(12)
    print(f"Login: extension {conf['extension']} is connected" if connected else f"Login: {phone.problem or 'no answer from the phone server'}")
    phone.close()
    return good and connected


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s:%(name)s:%(message)s")
    if args.setup:
        return setup()
    conf = load_settings()
    if args.check:
        return sys.exit(0 if check(conf) else 1)
    if not (conf["server"] and conf["extension"] and conf["password"]):
        raise SystemExit("No extension yet. Run: python3 phone.py --setup")
    line = Line(conf)
    line.warm_up()
    if conf["speech"]:
        line.listener.start()
    else:
        line.listener.available = False
    phone = phone_for(conf, line.on_call)
    phone.start()
    import signal
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    try:
        while not stop.wait(5):
            if conf["speech"]:
                line.listener.start()
    except KeyboardInterrupt:
        pass
    phone.close()
    line.listener.stop()


if __name__ == "__main__":
    main()
