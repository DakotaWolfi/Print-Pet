"""Compact, reconstructible receipt history using SQLite and compressed JSON.

No per-job images. Fields, templates, timestamp and print outcome are retained.
Database is local to the station, not committed to Git.
"""
from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3
import threading
import time
import zlib

import print_pass

ROOT = Path(__file__).resolve().parent
DB = ROOT / "print_history.sqlite3"
_guard = threading.RLock()

def connection():
    with _guard:
        return _connection()

def _connection():
    already_exists = DB.exists()
    db = sqlite3.connect(DB, timeout=10)
    try:
        _initialize(db, already_exists)
    except BaseException:
        db.close()
        raise
    return db


def _initialize(db, already_exists):
    # Receipts may contain private information. Keep the main DB owner-only.
    DB.chmod(0o600)
    db.execute("PRAGMA busy_timeout=10000")
    db.execute("PRAGMA journal_mode=WAL")
    db.execute("""CREATE TABLE IF NOT EXISTS receipts(
        id INTEGER PRIMARY KEY,
        created INTEGER NOT NULL,
        finished INTEGER,
        kind TEXT NOT NULL CHECK (kind IN ('fine','custom')),
        payload BLOB NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('queued','printed','failed')),
        error TEXT DEFAULT ''
    )""")
    tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    existing = {row[1] for row in db.execute("PRAGMA table_info(receipts)")}
    columns = {"source_ip": "TEXT NOT NULL DEFAULT ''", "user_agent": "TEXT NOT NULL DEFAULT ''",
               "reverse_dns": "TEXT NOT NULL DEFAULT ''", "printer_confirmed": "INTEGER"}
    if "print_passes" not in tables or columns.keys() - existing:
        # SQLite's backup API includes WAL contents. Keep the snapshot private
        # and intact across failed or retried migrations.
        if already_exists:
            backup = DB.with_suffix(".pre-creative-receipts.sqlite3")
            if not backup.exists():
                from os import open as os_open, close, O_CREAT, O_EXCL, O_WRONLY
                staging = backup.with_suffix(".tmp")
                staging.unlink(missing_ok=True)
                fd = os_open(staging, O_CREAT | O_EXCL | O_WRONLY, 0o600)
                close(fd)
                try:
                    with closing(sqlite3.connect(staging)) as copy:
                        db.backup(copy)
                    staging.replace(backup)
                finally:
                    staging.unlink(missing_ok=True)
        with db:
            db.execute("BEGIN IMMEDIATE")
            for column in sorted(columns.keys() - existing):
                db.execute(f"ALTER TABLE receipts ADD COLUMN {column} {columns[column]}")
            db.execute("""CREATE TABLE IF NOT EXISTS print_passes(
                id INTEGER PRIMARY KEY,
                token_hash BLOB NOT NULL UNIQUE,
                created REAL NOT NULL,
                expires REAL NOT NULL,
                maximum INTEGER NOT NULL CHECK (maximum > 0),
                remaining INTEGER NOT NULL CHECK (remaining >= 0 AND remaining <= maximum),
                revoked INTEGER NOT NULL DEFAULT 0 CHECK (revoked IN (0, 1))
            )""")


@contextmanager
def transaction():
    with _guard, closing(connection()) as db, db:
        db.row_factory = sqlite3.Row
        yield db


def encode(payload):
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
    return zlib.compress(raw, level=6)


def record(kind, payload, source_ip="", user_agent="", token=None, finalize=None):
    """Debit a pass and insert the receipt in one SQLite transaction."""
    return record_many(kind, payload, 1, source_ip, user_agent, token, finalize)[0]


def record_many(kind, payload, copies, source_ip="", user_agent="", token=None, finalize=None, *, queue_metadata=None):
    """Reserve all physical copies and their audit rows together."""
    with transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        if token is not None:
            print_pass.consume(db, token, copies=copies)
        result = []
        encoded = encode(payload)
        if queue_metadata is not None:
            create_queue_metadata(db)
        for _ in range(copies):
            cursor = db.execute("INSERT INTO receipts(created,kind,payload,state,source_ip,user_agent) VALUES(?,?,?,?,?,?)",
                                (int(time.time()), kind, encoded, "queued", str(source_ip)[:64], str(user_agent)[:180]))
            ident = cursor.lastrowid
            if finalize is not None:
                if finalize(ident, payload) is not False:
                    db.execute("UPDATE receipts SET payload=? WHERE id=?", (encode(payload), ident))
            if queue_metadata is not None:
                category, paper_mm = queue_metadata(ident)
                db.execute("INSERT INTO dispatch_jobs(id, category, copies, paper_mm, pass_hash) VALUES(?,?,?,?,?)",
                           (ident, category, copies, paper_mm, print_pass.digest(token) if token is not None else None))
            result.append(ident)
        return result


def issue_pass(token, maximum, seconds, now=None):
    now = time.time() if now is None else now
    deadline = 0 if seconds is None else now + seconds  # 0 means no expiry
    with transaction() as db:
        cursor = db.execute("INSERT INTO print_passes(token_hash,created,expires,maximum,remaining) VALUES(?,?,?,?,?)",
                            (print_pass.digest(token), now, deadline, maximum, maximum))
        return {"id": cursor.lastrowid, "expires": deadline, "maximum": maximum, "remaining": maximum}


def passes(now=None):
    now = time.time() if now is None else now
    with transaction() as db:
        rows = db.execute("""SELECT id, created, expires, maximum, remaining, revoked FROM print_passes
            ORDER BY (revoked=0 AND (expires=0 OR expires>?) AND remaining>0) DESC, id DESC LIMIT 200""", (now,)).fetchall()
    return [{**dict(row), "state": print_pass.state(row, now)} for row in rows]


def revoke_pass(ident):
    with transaction() as db:
        return db.execute("UPDATE print_passes SET revoked=1 WHERE id=?", (ident,)).rowcount == 1


def create_queue_metadata(db):
    db.execute("""CREATE TABLE IF NOT EXISTS dispatch_jobs (
        id INTEGER PRIMARY KEY REFERENCES receipts(id), category TEXT, copies INTEGER, paper_mm INTEGER,
        pass_hash BLOB, dispatched INTEGER NOT NULL DEFAULT 0, cancelled INTEGER NOT NULL DEFAULT 0,
        dismissed INTEGER NOT NULL DEFAULT 0)""")


def mark_dispatched(job_id):
    with transaction() as db:
        create_queue_metadata(db)
        db.execute("UPDATE dispatch_jobs SET dispatched=1, pass_hash=NULL WHERE id=?", (job_id,))


def cancel_waiting(db, ids, reason):
    now = time.time()
    cancelled = []
    for ident in ids:
        row = db.execute("""SELECT pass_hash FROM dispatch_jobs JOIN receipts USING(id)
                            WHERE id=? AND state='queued' AND dispatched=0""", (ident,)).fetchone()
        if row is None:
            continue
        db.execute("UPDATE receipts SET finished=?,state='failed',error=? WHERE id=?", (int(now), reason, ident))
        db.execute("UPDATE dispatch_jobs SET cancelled=1,pass_hash=NULL WHERE id=?", (ident,))
        if row["pass_hash"] is not None:
            db.execute("""UPDATE print_passes SET remaining=MIN(maximum,remaining+1)
                          WHERE token_hash=? AND revoked=0 AND (expires=0 OR expires>?)""", (row["pass_hash"], now))
        cancelled.append(ident)
    return cancelled


def cancel_queue(ids):
    with transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        create_queue_metadata(db)
        return cancel_waiting(db, ids, "Cancelled before dispatch by administrator")


def queue_results():
    with transaction() as db:
        create_queue_metadata(db)
        items = db.execute("""SELECT id,created,category,copies,paper_mm,state,error,cancelled
                              FROM dispatch_jobs JOIN receipts USING(id)
                              WHERE dismissed=0 AND state!='queued' ORDER BY id DESC LIMIT 60""")
        return [{**dict(row), "state": "cancelled" if row["cancelled"] else
                 "completed" if row["state"] == "printed" else "failed"} for row in items]


def dismiss_queue_results():
    with transaction() as db:
        create_queue_metadata(db)
        db.execute("""UPDATE dispatch_jobs SET dismissed=1 WHERE dismissed=0
                      AND id IN (SELECT id FROM receipts WHERE state!='queued')""")


def abandon_interrupted_jobs():
    with transaction() as db:
        db.execute("BEGIN IMMEDIATE")
        create_queue_metadata(db)
        waiting = [row[0] for row in db.execute("""SELECT id FROM receipts JOIN dispatch_jobs USING(id)
                                                  WHERE state='queued' AND dispatched=0""")]
        cancel_waiting(db, waiting, "Station stopped before dispatch")
        db.execute("""UPDATE receipts SET state='failed',error=?,finished=? WHERE state='queued'""",
                   ("Station restarted during a queued or active print; check paper before issuing a replacement",
                    int(time.time())))


def last_print(confirmed=False):
    with transaction() as db:
        if confirmed:
            return db.execute("SELECT MAX(finished) FROM receipts WHERE printer_confirmed=1").fetchone()[0]
        rows = db.execute("SELECT finished, payload FROM receipts WHERE state='printed' ORDER BY id DESC LIMIT 100")
        for row in rows:
            if unpack(row["payload"]).get("print_options", {}).get("dry_run") is not True:
                return row["finished"]
    return None


def update_payload(job_id, payload):
    """Persist the finalized receipt with its assigned database ticket number."""
    raw = json.dumps(payload, ensure_ascii=True, separators=(",", ":")).encode()
    with transaction() as db:
        db.execute("UPDATE receipts SET payload=? WHERE id=?",
                   (zlib.compress(raw, level=9), int(job_id)))
        db.commit()

def complete(job_id, success, error="", confirmed=None, *, category=None, paper_mm=0):
    with transaction() as db:
        changes = db.execute("UPDATE receipts SET finished=?,state=?,error=?,printer_confirmed=? WHERE id=? AND state='queued'",
                             (int(time.time()), "printed" if success else "failed", str(error)[:160], confirmed, job_id))
        if changes.rowcount and success and category:
            db.execute("CREATE TABLE IF NOT EXISTS public_totals (category TEXT PRIMARY KEY, copies INTEGER, paper_mm INTEGER)")
            db.execute("""INSERT INTO public_totals VALUES (?,1,?) ON CONFLICT(category) DO UPDATE
                SET copies=copies+1, paper_mm=public_totals.paper_mm+excluded.paper_mm""", (category, paper_mm))
        db.commit()


def public_totals():
    with transaction() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='public_totals'").fetchone():
            return {}
        return {row[0]: (row[1], row[2]) for row in db.execute("SELECT category,copies,paper_mm FROM public_totals")}

def set_reverse_dns(job_id, hostname):
    """Attach best-effort PTR result to an already recorded print job."""
    with transaction() as db:
        db.execute("UPDATE receipts SET reverse_dns=? WHERE id=?",
                   (str(hostname)[:253], int(job_id)))
        db.commit()

def unpack(value):
    return json.loads(zlib.decompress(value).decode())

def list_jobs(limit=50):
    with transaction() as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT id,created,finished,kind,state,error,payload,source_ip,user_agent,reverse_dns,printer_confirmed FROM receipts ORDER BY id DESC LIMIT ?",
                          (max(1,min(int(limit),100)),)).fetchall()
    return [{"id":row["id"],"created":row["created"],"finished":row["finished"],
             "kind":row["kind"],"state":row["state"],"error":row["error"],
             "source_ip":row["source_ip"],"user_agent":row["user_agent"],
             "reverse_dns":row["reverse_dns"],
             "printer_confirmed":row["printer_confirmed"],"receipt":unpack(row["payload"])} for row in rows]

def get_job(job_id):
    with transaction() as db:
        db.row_factory=sqlite3.Row
        row=db.execute("SELECT * FROM receipts WHERE id=?",(job_id,)).fetchone()
    if row is None: return None
    return {"id":row["id"],"created":row["created"],"finished":row["finished"],
            "kind":row["kind"],"state":row["state"],"error":row["error"],
            "source_ip":row["source_ip"],"user_agent":row["user_agent"],
            "reverse_dns":row["reverse_dns"],
            "printer_confirmed":row["printer_confirmed"],"receipt":unpack(row["payload"])}
