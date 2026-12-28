"""A small SIP phone for the Print Pet phone line: registers one extension, answers one
call at a time, plays and records G.711 audio and reads keypad tones.

Standard library only. UDP and IPv4, no encryption. Used by phone.py.
"""
from array import array
import hashlib
import logging
import math
import queue
import random
import re
import secrets
import select
import socket
import struct
import sys
import threading
import time

LOG = logging.getLogger("fmi.phone.sip")
AGENT = "PrintPet"
ALLOW = "INVITE, ACK, BYE, CANCEL, OPTIONS, INFO"
RATE, FRAME = 8000, 160  # 20 ms
T1, T2 = 0.5, 4.0
KEYS = "0123456789*#ABCD"
COMPACT = {"i": "call-id", "m": "contact", "f": "from", "t": "to", "v": "via", "c": "content-type",
           "l": "content-length", "k": "supported", "e": "content-encoding", "s": "subject"}


# --- G.711 -------------------------------------------------------------------------------

def _alaw_decode(value):
    value ^= 0x55
    exponent, mantissa = (value >> 4) & 7, value & 15
    sample = (mantissa << 4) + 8 if exponent == 0 else ((mantissa << 4) + 0x108) << (exponent - 1)
    return sample if value & 0x80 else -sample


def _ulaw_decode(value):
    value = ~value & 0xFF
    sample = ((((value & 15) << 3) + 0x84) << ((value >> 4) & 7)) - 0x84
    return -sample if value & 0x80 else sample


def _encoder(decoded):
    """For every 16 bit sample (>> 3) the nearest code word."""
    order = sorted(range(256), key=lambda code: decoded[code])
    table, at = bytearray(8192), 0
    for index in range(8192):
        sample = (index - 4096) * 8 + 4
        while at < 255 and abs(decoded[order[at + 1]] - sample) <= abs(decoded[order[at]] - sample):
            at += 1
        table[index] = order[at]
    return bytes(table)


DECODE = {8: [_alaw_decode(code) for code in range(256)], 0: [_ulaw_decode(code) for code in range(256)]}
ENCODE = {kind: _encoder(table) for kind, table in DECODE.items()}
NAMES = {8: "PCMA", 0: "PCMU"}


def decode(kind, data):
    table = DECODE[kind]
    return array("h", [table[code] for code in data])


def encode(kind, samples):
    table = ENCODE[kind]
    return bytes([table[(sample >> 3) + 4096] for sample in samples])


# --- messages ----------------------------------------------------------------------------

class Message:
    def __init__(self, start, headers, body=b""):
        self.start, self.headers, self.body = start, headers, body
        words = start.split(" ", 2)
        self.response = words[0] == "SIP/2.0"
        self.status = int(words[1]) if self.response else 0
        self.method = "" if self.response else words[0]
        self.uri = "" if self.response else words[1]

    def get(self, name, default=""):
        return next((value for key, value in self.headers if key == name), default)

    def all(self, name):
        return [value for key, value in self.headers if key == name]


def parse(data):
    """One SIP message, or ValueError."""
    head, _, body = data.partition(b"\r\n\r\n")
    lines = re.sub(r"\r\n[ \t]+", " ", head.decode("utf-8", "replace")).split("\r\n")
    if len(lines[0].split(" ", 2)) < 3 or "SIP/2.0" not in lines[0]:
        raise ValueError("Not a SIP message")
    headers = []
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if colon:
            name = name.strip().lower()
            headers.append((COMPACT.get(name, name), value.strip()))
    message = Message(lines[0], headers, body)
    length = message.get("content-length")
    if length.isascii() and length.isdigit():
        message.body = body[:int(length)]
    return message


def build(start, headers, body=b""):
    lines = [start] + [f"{name}: {value}" for name, value in headers]
    return ("\r\n".join(lines) + f"\r\nContent-Length: {len(body)}\r\n\r\n").encode() + body


QUOTED = re.compile(r'"(?:[^"\\]|\\.)*"')


def address_uri(value):
    value = QUOTED.sub("", value)  # callers choose their display name, it must not pass as a number
    match = re.search(r"<([^>]+)>", value)
    return match.group(1) if match else value.split(";")[0].strip()


def tag_of(value):
    match = re.search(r";\s*tag=([^;\s]+)", re.sub(r"<[^>]*>", "", QUOTED.sub("", value)), re.I)
    return match.group(1) if match else ""


def param(value, name):
    match = re.search(rf";\s*{name}=([^;,\s]+)", value, re.I)
    return match.group(1) if match else ""


def caller_number(message):
    """The number as the phone network reports it. Empty when it is withheld."""
    for name in ("p-asserted-identity", "from"):
        uri = address_uri(message.get(name))
        match = re.match(r"(?:sips?|tel):([^@;>]+)", uri, re.I)
        if match:
            user = re.sub(r"[^0-9A-Za-z+*#_.-]", "", match.group(1))[:24]
            if user and user.lower() not in ("anonymous", "unavailable", "unknown", "restricted"):
                return user
            return ""
    return ""


def authorization(challenge, method, uri, user, password, count=1):
    """The answer to a digest challenge (MD5, with or without qop=auth)."""
    if not challenge.lower().startswith("digest"):
        raise ValueError("Unsupported login method")
    fields = {key.lower(): quoted or plain for key, quoted, plain in
              re.findall(r'(\w+)\s*=\s*(?:"([^"]*)"|([^\s,]+))', challenge[6:])}
    if fields.get("algorithm", "MD5").upper() != "MD5":
        raise ValueError("Unsupported login algorithm")

    def md5(text):
        return hashlib.md5(text.encode()).hexdigest()
    realm, nonce = fields.get("realm", ""), fields.get("nonce", "")
    ha1, ha2 = md5(f"{user}:{realm}:{password}"), md5(f"{method}:{uri}")
    result = f'Digest username="{user}", realm="{realm}", nonce="{nonce}", uri="{uri}", algorithm=MD5'
    if "auth" in [part.strip() for part in fields.get("qop", "").split(",")]:
        cnonce, nc = secrets.token_hex(8), f"{count:08x}"
        answer = md5(f"{ha1}:{nonce}:{nc}:{cnonce}:auth:{ha2}")
        result += f', qop=auth, nc={nc}, cnonce="{cnonce}"'
    else:
        answer = md5(f"{ha1}:{nonce}:{ha2}")
    if fields.get("opaque"):
        result += f', opaque="{fields["opaque"]}"'
    return result + f', response="{answer}"'


# --- call description (SDP) --------------------------------------------------------------

class Media:
    """What both sides agreed on."""
    def __init__(self, host, port, codec, event, lines):
        self.host, self.port, self.codec, self.event, self.lines = host, port, codec, event, lines


def read_sdp(body):
    """The first usable audio line of an offer or answer, or None."""
    session_host, found, lines, current = "", None, [], None
    for line in body.decode("utf-8", "replace").splitlines():
        kind, _, value = line.partition("=")
        if kind == "c":
            host = value.split()[-1].split("/")[0] if value.startswith("IN IP4") else ""
            if current is None:
                session_host = host
            else:
                current["host"] = host
        elif kind == "m":
            words = value.split()
            if len(words) < 4 or not words[1].split("/")[0].isdigit():
                return None
            current = {"kind": words[0], "port": int(words[1].split("/")[0]), "proto": words[2],
                       "formats": words[3:], "host": None, "maps": {}}
            lines.append(current)
        elif kind == "a" and current is not None and value.startswith("rtpmap:"):
            number, _, name = value[7:].partition(" ")
            current["maps"][number] = name.strip().lower()
    for index, line in enumerate(lines):
        if line["kind"] != "audio" or line["port"] == 0 or line["proto"] not in ("RTP/AVP", "RTP/AVPF"):
            continue
        codec = next((int(number) for number in line["formats"] if number in ("8", "0")), None)
        host = line["host"] if line["host"] is not None else session_host
        if codec is None or not host:
            continue
        event = next((int(number) for number in line["formats"]
                      if number.isdigit() and line["maps"].get(number, "").startswith("telephone-event/8000")), None)
        found = Media(host, line["port"], codec, event, None)
        found.index = index
        break
    if found:
        found.lines = [(line["kind"], line["proto"], line["formats"][0]) for line in lines]
    return found


def write_sdp(host, port, media=None):
    """Answers an offer, or makes one when the caller sent none."""
    number = random.randrange(1, 2**31)
    out = ["v=0", f"o=printpet {number} {number} IN IP4 {host}", "s=Print Pet", f"c=IN IP4 {host}", "t=0 0"]

    def audio(formats, event):
        out.append(f"m=audio {port} RTP/AVP {' '.join(map(str, formats + ([event] if event is not None else [])))}")
        out.extend(f"a=rtpmap:{kind} {NAMES[kind]}/8000" for kind in formats)
        if event is not None:
            out.extend([f"a=rtpmap:{event} telephone-event/8000", f"a=fmtp:{event} 0-15"])
        out.extend(["a=ptime:20", "a=sendrecv"])
    if media is None:
        audio([8, 0], 101)
    else:
        for index, (kind, proto, first) in enumerate(media.lines):
            if index == media.index:
                audio([media.codec], media.event)
            else:
                out.append(f"m={kind} 0 {proto} {first}")
    return ("\r\n".join(out) + "\r\n").encode()


# --- keypad tones inside the audio, for networks without telephone events ----------------

class ToneReader:
    ROWS, COLUMNS = (697, 770, 852, 941), (1209, 1336, 1477, 1633)
    LAYOUT = ("123A", "456B", "789C", "*0#D")

    def __init__(self):
        self.last, self.same, self.sent = "", 0, False

    @staticmethod
    def power(samples, frequency):
        factor = 2 * math.cos(2 * math.pi * frequency / RATE)
        one = two = 0.0
        for sample in samples:
            one, two = sample + factor * one - two, one
        return one * one + two * two - factor * one * two

    def feed(self, samples):
        """Returns a key once per press. A key must be clear for 60 ms."""
        energy = sum(sample * sample for sample in samples)
        key = ""
        if energy > len(samples) * 300 ** 2:
            rows = [self.power(samples, value) for value in self.ROWS]
            columns = [self.power(samples, value) for value in self.COLUMNS]
            row, column = max(rows), max(columns)
            # Two pure tones hold nearly all energy, speech does not.
            if (row + column) * 2 / len(samples) > energy * 0.8 and 0.1 < row / max(column, 1) < 10:
                key = self.LAYOUT[rows.index(row)][columns.index(column)]
        if key != self.last:
            self.last, self.same, self.sent = key, 0, False
        self.same += 1
        if key and self.same >= 3 and not self.sent:
            self.sent = True
            return key
        return ""


# --- audio of one call -------------------------------------------------------------------

class Audio:
    """Sends a steady 20 ms stream (silence when nothing plays) and collects the other side."""

    def __init__(self, bind="0.0.0.0"):
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((bind, 0))
        self.port = self.sock.getsockname()[1]
        self.media, self.target = None, None
        self.lock = threading.Lock()
        self.playing, self.position = array("h"), 0
        self.idle = threading.Event()
        self.idle.set()
        self.keys = queue.Queue()
        self.recording, self.recorded = False, array("h")
        self.closed = threading.Event()
        self.last_packet = time.monotonic()
        self.tones, self.event_stamp = ToneReader(), None

    def start(self, media):
        fresh = self.media is None
        self.media, self.target = media, (media.host, media.port)
        if fresh:
            self.last_packet = time.monotonic()
            threading.Thread(target=self._send, daemon=True).start()
            threading.Thread(target=self._receive, daemon=True).start()

    def play(self, samples):
        with self.lock:
            self.playing, self.position = samples, 0
            self.idle.clear()

    def stop(self):
        with self.lock:
            self.playing, self.position = array("h"), 0
            self.idle.set()

    def record(self, on):
        with self.lock:
            self.recording = on
            if on:
                self.recorded = array("h")
            return self.recorded

    def _next_frame(self):
        with self.lock:
            frame = self.playing[self.position:self.position + FRAME]
            self.position += FRAME
            if self.position >= len(self.playing):
                self.idle.set()
        if len(frame) < FRAME:
            frame = frame + array("h", bytes(2 * (FRAME - len(frame))))
        return frame

    def _send(self):
        sequence, stamp, source = random.randrange(65536), random.randrange(2**32), random.randrange(2**32)
        due, first = time.monotonic(), True
        while not self.closed.is_set():
            media = self.media
            packet = struct.pack("!BBHII", 0x80, media.codec | (0x80 if first else 0), sequence, stamp, source)
            try:
                self.sock.sendto(packet + encode(media.codec, self._next_frame()), self.target)
            except OSError:
                pass
            first = False
            sequence, stamp = (sequence + 1) & 0xFFFF, (stamp + FRAME) & 0xFFFFFFFF
            due += 0.02
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            elif wait < -0.2:  # fell behind, do not send a burst
                due = time.monotonic()

    def _receive(self):
        while not self.closed.is_set():
            try:
                if not select.select([self.sock], [], [], 0.5)[0]:
                    continue
                data, sender = self.sock.recvfrom(2048)
            except (OSError, ValueError):
                if self.closed.is_set():
                    return
                continue
            self._packet(data, sender)

    def _packet(self, data, sender):
        if len(data) < 12 or data[0] >> 6 != 2:
            return
        media = self.media
        kind, stamp = data[1] & 0x7F, struct.unpack("!I", data[4:8])[0]
        start = 12 + 4 * (data[0] & 15)
        if data[0] & 0x10:
            if len(data) < start + 4:
                return
            start += 4 + 4 * struct.unpack("!H", data[start + 2:start + 4])[0]
        payload = data[start:-data[-1] or None] if data[0] & 0x20 else data[start:]
        if kind not in (media.event, 8, 0) or not payload:
            return
        self.last_packet = time.monotonic()
        if sender != self.target and sender[0] == media.host:
            self.target = sender  # another port than announced, behind an address translator
        if kind == media.event:
            # Every press repeats its packets with the same time stamp.
            if len(payload) >= 4 and payload[0] < len(KEYS) and stamp != self.event_stamp:
                self.event_stamp = stamp
                self.keys.put(KEYS[payload[0]])
            return
        samples = decode(kind, payload)
        if media.event is None:
            for at in range(0, len(samples) - FRAME + 1, FRAME):
                key = self.tones.feed(samples[at:at + FRAME])
                if key:
                    self.keys.put(key)
        with self.lock:
            if self.recording and len(self.recorded) < RATE * 60:
                self.recorded.extend(samples)

    def close(self):
        self.closed.set()
        self.idle.set()
        self.sock.close()


# --- calls and registration --------------------------------------------------------------

class Call:
    def __init__(self, phone, invite, source):
        self.phone, self.invite, self.source = phone, invite, source
        self.id, self.number = invite.get("call-id"), caller_number(invite)
        self.tag = secrets.token_hex(6)
        self.audio = Audio(phone.bind)
        self.cseq, self.invite_seq = 0, invite.get("cseq").split(" ")[0]
        self.reply, self.reply_at, self.reply_wait, self.reply_end = b"", 0.0, T1, 0.0
        self.acknowledged = threading.Event()
        self.ended = threading.Event()
        self.keys = self.audio.keys

    def finish(self):
        self.ended.set()
        self.audio.close()

    def hangup(self):
        self.phone.hangup(self)


class Phone:
    """on_call(call) runs in its own thread for every answered call."""

    def __init__(self, server, user, password, on_call, *, port=5060, login="", local_port=0,
                 bind="0.0.0.0", expires=300):
        self.server, self.user, self.password, self.on_call = server, user, password, on_call
        self.port, self.login, self.expires, self.bind = port, login or user, expires, bind
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((bind, local_port))
        self.registered = threading.Event()
        self.problem = ""
        self.closed = threading.Event()
        self.lock = threading.RLock()
        self.call = None
        self.addresses, self.public = [], None
        self.reg_id, self.reg_tag, self.reg_seq = secrets.token_hex(12), secrets.token_hex(6), 0
        self.waiting = {}  # branch -> queue of responses
        self.refused = {}  # finished or refused invites: (call-id, cseq) -> (response, time)

    # addresses

    def resolve(self):
        found = socket.getaddrinfo(self.server, self.port, socket.AF_INET, socket.SOCK_DGRAM)
        addresses = list(dict.fromkeys(entry[4] for entry in found))
        if self.addresses and self.addresses[0] in addresses:
            addresses.sort(key=lambda entry: entry != self.addresses[0])
        self.addresses = addresses

    def local(self):
        """The own address towards the server, no packet is sent."""
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(self.addresses[0])
            return probe.getsockname()[0], self.sock.getsockname()[1]

    def contact(self):
        host, port = self.public or self.local()
        return f"<sip:{self.user}@{host}:{port}>"

    def send(self, data, address):
        try:
            self.sock.sendto(data, address)
        except OSError as exc:
            LOG.debug("Send failed: %s", exc)

    # requests from here

    def request(self, method, uri, headers, address, timeout=8.0):
        """Sends one request, repeats it until an answer comes. Returns the final answer or None."""
        branch = "z9hG4bK" + secrets.token_hex(8)
        host, port = self.local()
        data = build(f"{method} {uri} SIP/2.0",
                     [("Via", f"SIP/2.0/UDP {host}:{port};branch={branch};rport"), ("Max-Forwards", "70"),
                      ("User-Agent", AGENT)] + headers)
        answers = self.waiting[branch] = queue.Queue()
        try:
            wait, end = T1, time.monotonic() + timeout
            while time.monotonic() < end and not self.closed.is_set():
                self.send(data, address)
                try:
                    answer = answers.get(timeout=min(wait, max(0.01, end - time.monotonic())))
                    while answer.status < 200:
                        answer = answers.get(timeout=max(0.01, end - time.monotonic()))
                    return answer
                except queue.Empty:
                    wait = min(wait * 2, T2)
            return None
        finally:
            self.waiting.pop(branch, None)

    def _with_login(self, method, uri, headers, address):
        answer = self.request(method, uri, headers(), address)
        if answer is not None and answer.status in (401, 407):
            proxy = answer.status == 407
            challenge = answer.get("proxy-authenticate" if proxy else "www-authenticate")
            for value in answer.all("proxy-authenticate" if proxy else "www-authenticate"):
                if "sha" not in value.lower():
                    challenge = value
                    break
            proof = authorization(challenge, method, uri, self.login, self.password)
            answer = self.request(method, uri, headers() + [
                ("Proxy-Authorization" if proxy else "Authorization", proof)], address)
        return answer

    def register(self, expires=None):
        """One registration. Returns the seconds until the next one."""
        expires = self.expires if expires is None else expires
        self.resolve()
        uri, own = f"sip:{self.server}", f"<sip:{self.user}@{self.server}>"

        def headers():
            self.reg_seq += 1
            return [("From", f"{own};tag={self.reg_tag}"), ("To", own), ("Call-ID", self.reg_id),
                    ("CSeq", f"{self.reg_seq} REGISTER"), ("Contact", self.contact()),
                    ("Expires", str(expires)), ("Allow", ALLOW)]
        for _ in range(3):
            answer = self._with_login("REGISTER", uri, headers, self.addresses[0])
            if answer is None:
                self.addresses.append(self.addresses.pop(0))
                raise ConnectionError("no answer from the phone server")
            if answer.status == 423 and answer.get("min-expires").isdigit():
                expires = self.expires = min(3600, int(answer.get("min-expires")))
                continue
            if answer.status != 200:
                reason = " ".join(answer.start.split(" ")[1:])
                raise PermissionError(f"the phone server refused the login ({reason})"
                                      if answer.status in (401, 403, 404, 407) else f"the phone server says {reason}")
            # Behind an address translator the server sees another address. Tell it that one.
            via = answer.get("via")
            seen, port = param(via, "received"), param(via, "rport")
            local = self.local()
            public = (seen or local[0], int(port) if port.isdigit() else local[1])
            changed = public != (self.public or local)
            self.public = public if public != local else None
            if changed and expires:
                continue
            break
        granted = param(answer.get("contact"), "expires") or answer.get("expires")
        granted = int(granted) if granted.isdigit() else expires
        return max(20, min(granted, expires or 20) * 0.6)

    def _keep_registered(self):
        pause = 5
        while not self.closed.is_set():
            try:
                wait = self.register()
                if not self.registered.is_set():
                    LOG.info("Phone line ready, extension %s", self.user)
                self.registered.set()
                self.problem, pause = "", 5
            except (OSError, ValueError) as exc:
                problem = str(exc) or type(exc).__name__
                if problem != self.problem:
                    LOG.warning("Phone line not connected: %s", problem)
                self.registered.clear()
                self.problem, wait = problem, pause
                # A wrong password must not hammer the server.
                pause = min(300, pause * 2) if not isinstance(exc, PermissionError) else 300
            end = time.monotonic() + wait
            while not self.closed.is_set() and time.monotonic() < end:
                self.closed.wait(min(20, max(0.05, end - time.monotonic())))
                if self.registered.is_set() and self.addresses:
                    self.send(b"\r\n\r\n", self.addresses[0])  # keeps address translators open

    def start(self):
        threading.Thread(target=self._listen, daemon=True).start()
        threading.Thread(target=self._keep_registered, daemon=True).start()

    def close(self):
        call = self.call
        if call:
            self.hangup(call)
        if self.registered.is_set():
            try:
                self.register(expires=0)
            except (OSError, ValueError):
                pass
        self.closed.set()
        self.sock.close()

    # messages from outside

    def _listen(self):
        while not self.closed.is_set():
            self._repeat_reply()
            try:
                if not select.select([self.sock], [], [], 0.1)[0]:
                    continue
                data, sender = self.sock.recvfrom(65535)
            except (OSError, ValueError):
                continue
            # Only the phone server may talk to us, so nobody can fake a caller number.
            if sender[0] not in {address[0] for address in self.addresses} or not data.strip():
                continue
            try:
                message = parse(data)
                if message.response:
                    waiting = self.waiting.get(param(message.get("via"), "branch"))
                    if waiting is not None:
                        waiting.put(message)
                else:
                    self._request(message, sender)
            except Exception:
                LOG.exception("Could not handle a message from the phone server")

    def _repeat_reply(self):
        """The answer to a call is repeated until the caller's side confirms it."""
        call, now = self.call, time.monotonic()
        if call and call.reply and not call.acknowledged.is_set() and now >= call.reply_at:
            if now > call.reply_end:
                LOG.info("Call was never confirmed")
                call.reply = b""
                threading.Thread(target=self.hangup, args=(call,), daemon=True).start()
                return
            self.send(call.reply, call.source)
            call.reply_wait = min(call.reply_wait * 2, T2)
            call.reply_at = now + call.reply_wait

    def answer(self, request, status, sender, *, tag="", headers=(), body=b""):
        vias = request.all("via")
        if vias:
            first = re.sub(r";\s*rport(?=;|$)", f";rport={sender[1]}", vias[0].split(",")[0], count=1)
            vias = [first + f";received={sender[0]}" + vias[0][len(vias[0].split(",")[0]):]] + vias[1:]
        to = request.get("to")
        if tag and not tag_of(to):
            to += f";tag={tag}"
        out = [("Via", via) for via in vias] + [("Record-Route", route) for route in request.all("record-route")]
        out += [("From", request.get("from")), ("To", to), ("Call-ID", request.get("call-id")),
                ("CSeq", request.get("cseq")), ("User-Agent", AGENT), ("Allow", ALLOW), *headers]
        data = build(f"SIP/2.0 {status}", out, body)
        self.send(data, sender)
        return data

    def _request(self, message, sender):
        method, call = message.method, self.call
        ours = call is not None and message.get("call-id") == call.id
        if method == "INVITE":
            return self._invite(message, sender)
        if method == "ACK":
            if ours and not call.acknowledged.is_set() and tag_of(message.get("to")) == call.tag:
                media = read_sdp(message.body) if message.body else None
                if media and call.audio.media is None:
                    call.audio.start(media)
                call.acknowledged.set()
            return None
        if method == "OPTIONS":
            return self.answer(message, "200 OK", sender, tag=secrets.token_hex(6), headers=[("Accept", "application/sdp")])
        if method == "BYE" and ours:
            self.answer(message, "200 OK", sender)
            self._over(call)
            return None
        if method == "CANCEL":
            return self.answer(message, "200 OK" if ours else "481 Call Does Not Exist", sender, tag=call.tag if ours else secrets.token_hex(6))
        if method == "INFO" and ours:
            if "dtmf" in message.get("content-type").lower():
                match = re.search(rb"(?:Signal\s*=\s*)?([0-9*#A-D])", message.body.strip())
                if match:
                    call.keys.put(match.group(1).decode())
            return self.answer(message, "200 OK", sender)
        if method in ("BYE", "INFO"):
            return self.answer(message, "481 Call Does Not Exist", sender, tag=secrets.token_hex(6))
        return self.answer(message, "405 Method Not Allowed", sender, tag=secrets.token_hex(6))

    def _invite(self, message, sender):
        call, number = self.call, message.get("cseq").split(" ")[0]
        key, now = (message.get("call-id"), number), time.monotonic()
        self.refused = {entry: value for entry, value in self.refused.items() if now - value[1] < 40}
        if key in self.refused:
            return self.send(self.refused[key][0], sender)

        def refuse(status, headers=()):
            self.refused[key] = (self.answer(message, status, sender, tag=secrets.token_hex(6), headers=headers), now)
        if call and call.id == key[0]:
            if number == call.invite_seq:  # repeated because our answer got lost
                return self.send(call.reply, sender) if call.reply else None
            # A change during the call, for example another audio address or hold.
            media = read_sdp(message.body) if message.body else call.audio.media
            if media is None:
                return self.answer(message, "488 Not Acceptable Here", sender)
            if message.body:
                call.audio.start(media)
            call.invite_seq = number
            call.reply = self.answer(message, "200 OK", sender, headers=[
                ("Contact", self.contact()), ("Content-Type", "application/sdp")],
                body=write_sdp((self.public or self.local())[0], call.audio.port, media))
            return None
        if tag_of(message.get("to")):
            return refuse("481 Call Does Not Exist")
        if message.get("require"):
            return refuse("420 Bad Extension", [("Unsupported", message.get("require"))])
        if call:
            return refuse("486 Busy Here")
        media = read_sdp(message.body) if message.body else None
        if message.body and media is None:
            LOG.warning("Call refused: no common audio format (encrypted calls are not supported)")
            return refuse("488 Not Acceptable Here")
        call = Call(self, message, sender)
        self.answer(message, "100 Trying", sender)
        self.answer(message, "180 Ringing", sender, tag=call.tag, headers=[("Contact", self.contact())])
        call.reply = self.answer(message, "200 OK", sender, tag=call.tag, headers=[
            ("Contact", self.contact()), ("Content-Type", "application/sdp")],
            body=write_sdp((self.public or self.local())[0], call.audio.port, media))
        call.reply_at, call.reply_end = now + T1, now + 32
        if media:
            call.audio.start(media)
        self.call = call
        threading.Thread(target=self._run, args=(call,), daemon=True).start()
        return None

    def _run(self, call):
        try:
            if call.acknowledged.wait(33) and not call.ended.is_set():
                self.on_call(call)
        except Exception:
            LOG.exception("Call failed")
        finally:
            self.hangup(call)

    def _over(self, call):
        with self.lock:
            if self.call is call:
                self.refused[(call.id, call.invite_seq)] = (call.reply, time.monotonic())
                self.call = None
        call.acknowledged.set()
        call.finish()

    def hangup(self, call):
        with self.lock:
            if call.ended.is_set():
                return
            call.ended.set()
        invite = call.invite
        target = address_uri(invite.get("contact")) or address_uri(invite.get("from"))
        own = invite.get("to")
        own += "" if tag_of(own) else f";tag={call.tag}"

        def headers():
            call.cseq += 1
            return [("Route", route) for route in invite.all("record-route")] + [
                ("From", own), ("To", invite.get("from")), ("Call-ID", call.id), ("CSeq", f"{call.cseq} BYE")]
        try:
            self._with_login("BYE", target, headers, call.source)
        except (OSError, ValueError) as exc:
            LOG.info("Hanging up: %s", exc)
        self._over(call)


if sys.byteorder != "little":  # recordings are handed on as little-endian samples
    raise ImportError("Only little-endian machines are supported")
