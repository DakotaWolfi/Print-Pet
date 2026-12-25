#!/usr/bin/env python3
"""Orange Pi Zero 3W 2.13-inch V4 e-paper: landscape 250x122, upside-down mount."""
import argparse
import json
import logging
from pathlib import Path
import time
import urllib.request
from PIL import Image, ImageDraw, ImageFont
from epaper_test import Epaper
from epaper_panel import EpaperPanel
import challenge
from guest_access import authorize_url, code_required, guest_url as guest_print_url
import friend
from pet_activity import current as pet_activity
from draft_reaction import current as current_draft

ROOT = Path(__file__).resolve().parent
LOG = logging.getLogger("fmi.display")
W, H = 250, 122
POLL = 2.0              # seconds between two looks at the station
MIN_REFRESH = 3.0       # quick refreshes do not flash, so events may follow closely
SETTLE_AFTER = 20.0

def font(size, bold=False):
    suffix = "-Bold" if bold else ""
    p = f"/usr/share/fonts/truetype/dejavu/DejaVuSans{suffix}.ttf"
    return ImageFont.truetype(p,size) if Path(p).exists() else ImageFont.load_default()

def icon_printer(draw,x,y,online):
    draw.rectangle((x+2,y+7,x+28,y+21),outline=0,width=2)
    draw.rectangle((x+6,y,x+24,y+8),outline=0,fill=1)
    draw.rectangle((x+7,y+17,x+23,y+27),outline=0,fill=1)
    draw.line((x+9,y+22,x+21,y+22),fill=0)
    if not online: draw.line((x,y,x+30,y+29),fill=0,width=3)

def paste_paw(img, x=218, y=2):
    """Paste the reusable bitmap silhouette as a white mask on black."""
    with Image.open(ROOT / "assets" / "paw.pbm") as original:
        mask = original.convert("L")
    img.paste(1, (x, y), mask)


def render_access_qr(url, size=90, compact=False):
    import qrcode
    correction = qrcode.constants.ERROR_CORRECT_L if compact else qrcode.constants.ERROR_CORRECT_M
    qr = qrcode.QRCode(error_correction=correction, box_size=1, border=4)
    qr.add_data(url)
    qr.make(fit=True)
    raw = qr.make_image(fill_color="black", back_color="white").convert("1")
    scale = size // raw.width
    if scale < (2 if compact else 1):
        raise ValueError("Guest URL too long for e-paper QR")
    return raw.resize((raw.width * scale, raw.height * scale), Image.Resampling.NEAREST)

def render(state,rotation=180):
    """Monochrome 250x122 display: wolf | state | QR and web code."""
    if rotation not in (0,180):raise ValueError("Rotation must be 0 or 180")
    img=Image.new("1",(W,H),1)
    d=ImageDraw.Draw(img)
    printing=bool(state.get("printing"))
    online=bool(state.get("printer_ok"))
    activity=state.get("activity","idle")
    personality=state.get("personality",True)
    persistent = state.get("printer_state", "")
    conditions = {
        "paper_empty": ("overwhelmed", "HUNGRY", "PAPER EMPTY", "PAPER"),
        "paper_low": ("listening", "WORRIED", "PAPER LOW", "LOW"),
        "cover_open": ("curious", "CURIOUS", "COVER OPEN", "OPEN"),
        "printer_error": ("annoyed", "GRUMPY", "PRINT ERROR", "ERR"),
        "recovery_required": ("annoyed", "GRUMPY", "RESET NEEDED", "RESET"),
        "adapter_unavailable": ("annoyed", "SAD", "ETHERNET OFF", "OFF"),
        "printer_unreachable": ("annoyed", "SAD", "PRINTER OFF", "OFF"),
        "printer_offline": ("annoyed", "SAD", "PRINTER OFF", "OFF"),
        "unknown": ("listening", "CURIOUS", "CHECK PRINTER", "?"),
    }
    condition = conditions.get(persistent)
    draft=state.get("draft") if online and not printing and not condition else None
    # One operational status only; Q/P appear once in the header.
    modes={
        "error":("annoyed","GRUMPY","PRINT ERROR"),
        "printing":("startled","EXCITED","PRINTING!"),
        "printed":("smug","PROUD","GOOD JOB!"),
        "recovered":("happy","HAPPY","BACK ONLINE"),
        "nfc":("curious","CURIOUS","NFC HELLO!"),
        "pair":("listening","CURIOUS","PAIRING"),
        "nfc_print":("startled","EXCITED","NFC RECEIPT"),
        "web":("social","SOCIAL","WEB VISITOR"),
        "web_print":("startled","EXCITED","WEB RECEIPT"),
        "idle":("happy","HAPPY","HELLO!"),
        "friend":("social","SOCIAL","HELLO, FRIEND!"),
        "receiving":("curious","CURIOUS","RECEIVING ART"),
        "processing":("listening","CURIOUS","CHECKING ART"),
    }
    face,mood,event=modes.get(activity,modes["idle"])
    if not personality:
        mood,event="", "READY"
        draft=None
    if draft and activity not in ("error","printing","printed","nfc_print","web_print"):
        face,mood,event="curious","CURIOUS",str(draft.get("comment","THOUGHTS..."))[:15]
    if condition:
        face,mood,event,_=condition
    elif not online:face,mood,event="annoyed","SAD","PRINTER OFF"
    elif printing:face,mood,event="startled","EXCITED" if personality else "","PRINTING!"
    if not personality:
        mood=""
    d.rectangle((0,0,249,19),fill=0)
    d.text((4,3),"FMI PRINT PET",font=font(11,True),fill=1)
    short_status=condition[3] if condition else ("PRINT" if printing else ("OFF" if not online else "READY"))
    d.text((139,4),short_status,font=font(9,True),fill=1)
    d.text((188,4),"Q:{} P:{}".format(state.get("queue",0),state.get("printed",0)),
           font=font(8,True),fill=1)
    d.line((70,21,70,121),fill=0,width=1)
    sprites=ROOT/"assets"/"wolves"
    sprite=sprites/("wolf_"+face+".png")
    if not sprite.exists():sprite=sprites/"wolf_idle.png"
    if not personality:
        d.text((12,48),"PRINT",font=font(12,True),fill=0)
    elif sprite.exists():
        from PIL import ImageOps
        with Image.open(sprite) as original:
            art=original.convert("RGBA")
            white=Image.new("RGBA",art.size,"white")
            white.alpha_composite(art)
            artwork=ImageOps.grayscale(white.convert("RGB"))
            artwork.thumbnail((65,77),Image.Resampling.LANCZOS)
            bw=artwork.point(lambda level:255 if level>=155 else 0).convert("1")
            img.paste(bw,((70-bw.width)//2,23+(77-bw.height)//2))
    else:
        d.rectangle((4,24,66,95),outline=0,width=1)
        d.text((12,54),"PET?",font=font(12,True),fill=0)
        LOG.warning("Wolf sprite missing: fetch_collarpet_assets.sh")
    d.text((5,105),mood,font=font(9,True),fill=0)
    d.line((174,21,174,121),fill=0,width=1)
    # Middle: dynamic pet message, never another copy of READY / Q / P.
    d.text((75,30),event[:14],font=font(11,True),fill=0)
    d.line((76,48,168,48),fill=0,width=1)
    if draft and activity not in ("error","printing","printed","nfc_print","web_print"):
        field=str(draft.get("field",""))[:15]
        value=str(draft.get("value","")).replace("\n"," ")[:32]
        d.text((75,55),field+":",font=font(8,True),fill=0)
        d.text((75,74),value[:16],font=font(8),fill=0)
        d.text((75,91),value[16:32],font=font(8),fill=0)
    else:
        if state.get("pair_armed"):
            lines=("PAIR ARMED","TAP PT35")
        elif activity in ("nfc","pair"):
            lines=("NFC MAILBOX","LINK ACTIVE")
        elif activity in ("web","web_print"):
            lines=("GUEST PAGE","WEB ACTIVITY")
        elif activity=="friend" and personality:
            lines=("COLLAR PET","IS HERE! AWOO")
        else:
            lines=("HI THERE!" if personality else "GUEST PAGE","SCAN QR ->")
        d.text((75,59),lines[0],font=font(9,True),fill=0)
        d.text((75,78),lines[1],font=font(9),fill=0)
    if state.get("dry_run"):
        d.text((75,103),"DRY RUN",font=font(8,True),fill=0)
    url = state.get("guest_url", "")
    code = str(state.get("challenge_code") or "")
    code = code if len(code) == 6 and code.isascii() and code.isdecimal() else ""
    if url:
        try:
            bitmap = render_access_qr(authorize_url(url, "code", code), size=74, compact=True)
            img.paste(bitmap, (175 + (75 - bitmap.width) // 2, 21))
        except (ImportError, ValueError) as exc:
            LOG.warning("QR unavailable: %s", exc)
    d.text((181,96),"WEB CODE",font=font(8,True),fill=0)
    if code:
        d.text((182,105),code,font=font(13,True),fill=0)
    else:
        d.text((184,107),"OFF",font=font(11,True),fill=0)
    return img.rotate(rotation) if rotation else img

def snapshot(conf):
    try:
        with urllib.request.urlopen("http://127.0.0.1:{}/api/status".format(int(conf.get("port",8767))),timeout=2) as r:
            status=json.load(r)
    except Exception: status={}
    stats=status.get("stats",{})
    printer_state = status.get("printer_state", "unknown")
    online = printer_state in ("ready", "busy", "dry_run")
    activity = pet_activity()
    if printer_state == "ready" and time.time() - (status.get("recovered_at") or 0) < 90:
        activity = "recovered"
    if printer_state == "ready" and status.get("paper_near_end") is True:
        printer_state = "paper_low"
    # The visit of the Collar Pet is only shown while nothing else happens.
    if activity == "idle" and friend.current():
        activity = "friend"
    try:
        code=challenge.display_code(challenge.get_key()) if code_required(conf) else ""
    except (OSError, ValueError):
        code="------"
    try:
        from nfc_pairing import paired, state as pairing_state
        nfc_paired=paired()
        pair_armed=pairing_state() is not None
    except (OSError,ValueError):
        nfc_paired=False
        pair_armed=False
    return {"guest_url":guest_print_url(conf),"challenge_code":code,
            "nfc_paired":nfc_paired,"pair_armed":pair_armed,
            "activity":activity, "printer_state":printer_state,
            "personality":status.get("pet_personality",conf.get("pet_personality",True)),
            "draft":current_draft() if conf.get("pet_draft_reactions",True) else None,
            "printing":bool(status.get("printing",False)),
            "printer_ok":online,"queue":status.get("queue","?"),
            "printed":stats.get("printed","?"),"dry_run":status.get("dry_run",conf.get("dry_run",True))}

def timing(conf):
    """(rotation, shortest time between two refreshes)"""
    setting = conf.get("display", {})
    return (int(setting.get("rotation", 180)),
            max(2, float(setting.get("activity_min_refresh_seconds", MIN_REFRESH))))


class Screen:
    """Decides when the panel is refreshed; epaper_panel.py decides how."""

    def __init__(self, panel):
        self.panel = panel
        self.seen = None            # state and rotation on the panel
        self.code = None
        self.last_refresh = 0.0

    def update(self, state, rotation, min_refresh, now):
        """Returns "full", "quick", "settled" or "" when nothing was sent."""
        wanted = (state, rotation)
        waited = now - self.last_refresh
        if wanted == self.seen:
            # The picture stays: drive the last changes a second time, for full contrast.
            if waited >= SETTLE_AFTER and self.panel.settle():
                return "settled"
            return ""
        # A spent web code is replaced at once, together with its QR.
        code_changed = state.get("challenge_code") != self.code
        if self.seen is not None and not code_changed and waited < min_refresh:
            return ""
        self.seen = None            # after an error: try again
        kind = self.panel.show(render(state, rotation))
        self.seen, self.code = wanted, state.get("challenge_code")
        if kind:
            self.last_refresh = now
        return kind


def main():
    p=argparse.ArgumentParser()
    p.add_argument("--config",default=str(ROOT/"config.json"))
    p.add_argument("--preview",action="store_true")
    p.add_argument("--once",action="store_true")
    args=p.parse_args()
    conf=json.loads(Path(args.config).read_text())
    rotation,min_refresh=timing(conf)
    logging.basicConfig(level=logging.INFO)
    if args.preview:
        render(snapshot(conf),rotation).save("/tmp/fmi-print-display.png")
        print("Saved /tmp/fmi-print-display.png")
        return
    with Epaper() as epd:
        screen=Screen(EpaperPanel(lambda: epd))
        last_ndef=None
        next_ndef_attempt=0
        while True:
            try:
                # Admin settings use atomic writes. Reload the web-code and
                # pet-commentary toggles without restarting this service.
                conf=json.loads(Path(args.config).read_text())
                rotation,min_refresh=timing(conf)
                state=snapshot(conf)
                now=time.monotonic()
                if conf.get("nfc_auto_update") and state.get("guest_url") and conf.get("nfc_i2c_bus") is not None:
                    ndef = (int(conf["nfc_i2c_bus"]), state["guest_url"])
                    if ndef != last_ndef and now >= next_ndef_attempt:
                        try:
                            from nfc_tag import sync
                            sync(*ndef, allow_write=True)
                            last_ndef = ndef
                        except Exception:
                            next_ndef_attempt = now + 60
                            LOG.exception("Could not synchronize ST25DV16K guest URL")
                kind=screen.update(state,rotation,min_refresh,now)
                if kind in ("full","quick"):
                    LOG.info("Displayed printer state %s (%s refresh)", state["printer_state"], kind)
            except Exception:
                LOG.exception("Display update failed")
                time.sleep(5)
            if args.once:break
            time.sleep(POLL)

if __name__=="__main__": main()
