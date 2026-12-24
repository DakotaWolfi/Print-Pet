"""Encrypted setup commands over the NFC mailbox, used by both the station and the PT35.

The owner key from pairing never travels. Both sides add a random number for each session,
so a recorded session is worthless, and unlike the print commands this does not need two
clocks that agree: a station without network has no idea what time it is.

    set0  c=<client random>        -> n=<station random>
    set1  s=<session> i=<n> d=..   -> ok           one piece of the encrypted request
    set2  s=<session> n=<pieces>   -> n=<pieces>   run it
    set3  s=<session> i=<n>        -> d=..         one piece of the encrypted answer
"""
import base64
import json
import secrets
import time

PIECE = 30                  # bytes, 40 characters as base64
MAX_PIECES = 60
SESSION_SECONDS = 600


def cipher(key, client, station):
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.hkdf import HKDF
    return AESGCM(HKDF(algorithm=hashes.SHA256(), length=32, salt=client + station,
                       info=b"FMI Print Pet NFC setup v1").derive(key))


def seal(box, sender, number, message):
    data = json.dumps(message, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    data = box.encrypt(sender + number.to_bytes(11, "big"), data, None)
    pieces = [base64.b64encode(data[at:at + PIECE]).decode("ascii") for at in range(0, len(data), PIECE)]
    if len(pieces) > MAX_PIECES:
        raise ValueError("Setup message too long")
    return pieces


def unseal(box, sender, number, pieces):
    from cryptography.exceptions import InvalidTag
    data = b"".join(base64.b64decode(piece, validate=True) for piece in pieces)
    try:
        return json.loads(box.decrypt(sender + number.to_bytes(11, "big"), data, None))
    except InvalidTag:
        raise ValueError("Wrong owner key") from None


class Station:
    """Receives the pieces. run(request) gets only what the owner of the key has sent."""

    def __init__(self, run):
        self.run = run
        self.session = None

    def process(self, message, key):
        """Fields of the reply to one mailbox message."""
        if key is None:
            return {"ok": False, "error": "NFC not paired"}
        now = time.monotonic()
        if message["t"] == "set0":
            client, station = bytes.fromhex(message["c"]), secrets.token_bytes(16)
            self.session = {"id": message["id"], "box": cipher(key, client, station), "until": now + SESSION_SECONDS,
                            "number": 0, "parts": {}, "answer": []}
            return {"ok": True, "n": station.hex()}
        session = self.session
        if session is None or message["s"] != session["id"] or now > session["until"]:
            return {"ok": False, "error": "Setup session over"}
        if message["t"] == "set1":
            session["parts"][message["i"]] = message["d"]
            return {"ok": True}
        if message["t"] == "set3":
            if message["i"] >= len(session["answer"]):
                return {"ok": False, "error": "No such piece"}
            return {"ok": True, "d": session["answer"][message["i"]]}
        parts, session["parts"] = session["parts"], {}
        try:
            request = unseal(session["box"], b"C", session["number"], [parts[index] for index in range(message["n"])])
            if not isinstance(request, dict):
                raise ValueError("Setup request must be an object")
        except KeyError:
            return {"ok": False, "error": "Piece missing"}
        except ValueError as exc:
            self.session = None
            return {"ok": False, "error": str(exc)[:30]}
        try:
            answer = self.run(request)
        except (OSError, RuntimeError, ValueError, KeyError, TypeError) as exc:
            answer = {"error": str(exc)[:120] or "Setup failed"}
        session["answer"] = seal(session["box"], b"S", session["number"], answer)
        session["number"] += 1
        return {"ok": True, "n": len(session["answer"])}


class Client:
    """The PT35's end. ask(kind, **fields) exchanges one mailbox message and returns the reply."""

    def __init__(self, ask, key):
        self.ask = ask
        self.number = 0
        client = secrets.token_bytes(16)
        reply = self.check(ask("set0", c=client.hex()))
        self.session = reply["id"]
        self.box = cipher(key, client, bytes.fromhex(reply["n"]))

    @staticmethod
    def check(reply):
        if not reply.get("ok"):
            raise RuntimeError(str(reply.get("error", "Print Pet refused")))
        return reply

    def command(self, request, progress=lambda done, total: None):
        pieces = seal(self.box, b"C", self.number, request)
        for index, piece in enumerate(pieces):
            self.check(self.ask("set1", s=self.session, i=index, d=piece))
            progress(index + 1, len(pieces))
        count = self.check(self.ask("set2", s=self.session, n=len(pieces)))["n"]
        if not 1 <= count <= MAX_PIECES:
            raise ValueError("Unexpected answer length")
        answer = unseal(self.box, b"S", self.number, [
            self.check(self.ask("set3", s=self.session, i=index))["d"] for index in range(count)])
        self.number += 1
        if answer.get("error"):
            raise RuntimeError(answer["error"])
        return answer
