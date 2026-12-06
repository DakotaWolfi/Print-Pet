"""Low-write, local-only activity signals for the monochrome Print Pet.

Each source uses its own file, avoiding writer races between the HTTP server
and NFC host. Activities expire automatically; no identifying data is saved.
"""
import json
import os
from pathlib import Path
import time
import threading

ROOT=Path(__file__).resolve().parent/".private"
ALLOWED={"web","web_print","nfc","nfc_print","pair","printing","printed","error","receiving","processing"}
# Every visible event outlives the default minimum 25s e-paper refresh
# (plus a 5s poll), so brief taps can still be displayed.
DURATION={"web":40,"web_print":50,"nfc":40,"nfc_print":50,
          "pair":45,"printing":40,"printed":45,"error":60,"receiving":30,"processing":30}

def report(kind):
    if kind not in ALLOWED:raise ValueError("Unknown activity")
    try:
        ROOT.mkdir(mode=0o700,parents=True,exist_ok=True)
        path=ROOT/("activity_"+kind+".json")
        now=time.time()
        try:
            old=json.loads(path.read_text(encoding="ascii"))
            # Avoid writing during repeated NFC link quality tests.
            if now-float(old.get("at",0))<(6 if kind=="nfc" else 2):return
        except (OSError,ValueError,TypeError):
            pass
        temp=path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        temp.write_text(json.dumps({"at":now}),encoding="ascii")
        os.chmod(temp,0o600)
        temp.replace(path)
    except OSError:
        # UI telemetry must never make receipt printing fail.
        pass

def current(now=None):
    now=time.time() if now is None else now
    events=("web","nfc","pair","receiving","processing","web_print","nfc_print","printing","printed","error")
    latest=(-1.0,-1,"idle")
    for priority,kind in enumerate(events):
        try:
            data=json.loads((ROOT/("activity_"+kind+".json")).read_text(encoding="ascii"))
            at=float(data["at"])
            age=now-at
            if 0<=age<DURATION[kind] and (at,priority)>(latest[0],latest[1]):
                latest=(at,priority,kind)
        except (OSError,ValueError,TypeError,KeyError):
            pass
    return latest[2]


def presentation(connection, activity, *, printing=False, paper_near_end=False):
    conditions = {"paper_empty": "The wolf demands more paper.", "cover_open": "Please close the printer cover.",
                  "recovery_required": "Print Pet needs the printer recovery check.",
                  "printer_unreachable": "Waiting for the printer to come back.", "printer_error": "Printer needs attention.",
                  "adapter_unavailable": "Waiting for the dedicated Ethernet link."}
    if connection in conditions:
        return connection, conditions[connection]
    if paper_near_end:
        return "paper_low", "Almost out of snacks. Paper is near its end."
    if printing:
        return "printing", "Delicious thermal paper!"
    messages = {"idle": "Dreaming of AWOO licences.", "receiving": "Receiving your pixels…",
                "processing": "Examining your questionable artwork…", "printed": "Another masterpiece consumed.",
                "web_print": "Artwork queued. The wolf is on it.", "nfc_print": "Artwork queued by NFC.",
                "error": "Print Pet hit a snag. Check printer status."}
    return activity, messages.get(activity, "Feed me pixels!")
