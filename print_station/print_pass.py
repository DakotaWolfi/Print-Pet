"""Individually issued temporary print passes backed by receipt-history SQLite."""
import hashlib
import re
import secrets
import time

TOKEN = re.compile(r"[A-Za-z0-9_-]{32}")
ERRORS = {
    "pass_invalid": "This print pass is invalid. Enter a current pass or clear the pass field.",
    "pass_expired": "This print pass has expired. Ask for a new pass or clear the pass field.",
    "pass_exhausted": "This print pass has no prints left. Ask for a new pass or clear the pass field.",
    "pass_revoked": "This print pass was revoked. Ask for a new pass or clear the pass field.",
}


class InvalidPass(ValueError):
    def __init__(self, state):
        self.code = "pass_" + state
        super().__init__(ERRORS[self.code])


def generate():
    return secrets.token_urlsafe(24)


def digest(token):
    if not isinstance(token, str) or TOKEN.fullmatch(token) is None:
        raise InvalidPass("invalid")
    return hashlib.sha256(token.encode("ascii")).digest()


def state(row, now):
    if row is None:
        return "invalid"
    if row["revoked"]:
        return "revoked"
    if row["expires"] != 0 and row["expires"] <= now:
        return "expired"
    if row["remaining"] == 0:
        return "exhausted"
    return "active"


def consume(db, token, now=None):
    now = time.time() if now is None else now
    token_hash = digest(token)
    cursor = db.execute("""UPDATE print_passes SET remaining=remaining-1
        WHERE token_hash=? AND revoked=0 AND (expires=0 OR expires>?) AND remaining>0""", (token_hash, now))
    if cursor.rowcount == 0:
        row = db.execute("SELECT * FROM print_passes WHERE token_hash=?", (token_hash,)).fetchone()
        raise InvalidPass(state(row, now))
