#!/usr/bin/env python3
"""FMI Print Station: lightweight LAN/public receipt kiosk, Python standard library."""
import copy
from contextlib import contextmanager
import base64
import hmac
import hashlib
import secrets
import io
import datetime as dt
import ipaddress
import json
import logging
import os
from pathlib import Path
import queue
import re
import socket
import subprocess
import threading
import tempfile
import signal
import time
import sys

# Optional isolated decoder and matching Pillow. Existing deployments keep
# their system Pillow until the administrator installs the HEIF wheels.
heif_packages = Path(__file__).resolve().parent / ".venv" / "heif"
if heif_packages.is_dir():
    sys.path.insert(0, str(heif_packages))

import receipt_store
import challenge
import graphics
import guest_access
import print_pass
import printer_status
import receipt_layout
import studio_layout
import calibration as calibration_chart
import led_strip
import station_services
from PIL import Image
from draft_reaction import submit as react_to_draft
from image_prepare import prepare_receipt_image, MAX_UPLOAD
from image_intake import MAX_SOURCE_BYTES
IMAGE_INTAKE_SLOT=threading.BoundedSemaphore(1)
IMAGE_PREPARE_SLOTS=threading.BoundedSemaphore(2)
IMAGE_PREPARE_LOCK=threading.Lock()
IMAGE_PREPARE_HISTORY={}
IMAGE_INTAKE_HISTORY={}
from pet_activity import current as pet_current, report as pet_report, presentation as pet_presentation
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = Path(os.environ.get("FMI_PRINT_CONFIG", ROOT / "config.json"))
DEFAULT = {
    "listen": "127.0.0.1", "port": 8767, "admin_port": 8768,
    "access_mode": "local",  # local | public | both
    "local_networks": ["127.0.0.0/8", "::1/128", "192.168.0.0/16", "10.0.0.0/8", "172.16.0.0/12"],
    "public_base_url": "", "nfc_url": "",
    "nfc_i2c_bus": None, "nfc_auto_update": False,
    "challenge_enabled": False,
    "event_guests": False,  # let the station's own Wi-Fi network in, always with the display code
    "event_networks": [],   # whole address ranges of events, for event_guests while the station is in them
    "pet_draft_reactions": True,
    "pet_personality": True,
    "cutter_allowance_mm": 0,
    "printer_host": "192.168.50.2", "printer_port": 9100,
    "printer_mdns_name": "", "printer_interface": "",
    "printer_mac": "",  # empty = automatic printer selection
    "dry_run": True, "cut": True, "feed_lines": 3, "feed_mm": 50,
    "cut_mode": "",  # empty preserves previous cut checkbox
    "graphics_mode": "modern", "print_area_dots": 512, "print_margin_left": 0,
    "confirm_print": True,
    "low_power_print": False,  # slower, with lower current peaks, for a weak printer supply
    "pass_max_prints": 3, "pass_duration_minutes": 10,
    "max_message_chars": 160, "max_jobs_per_hour_per_ip": 6,
    "global_min_interval_seconds": 10, "max_queue": 8,
    "max_images_per_receipt": 2, "image_width_dots": 512,
    "max_image_upload_mib": 12,
    "station_name": "FMI PRINT STATION", "footer": "AWOO responsibly!",
    "admin_token_env": "FMI_PRINT_ADMIN_TOKEN",
    "admin_token": "", "logo_enabled": True, "logo_width": 384,
    "subtitle": "Department of Unlicensed Howling",
    "default_amount": "350.00", "currency": "CHF",
    "display": {"enabled": True, "rotation": 180},
    "leds": {},  # optional strip, see LEDS.md; validated by led_strip.py
    "require_https_proxy": False,  # enable ONLY after trusted TLS proxy is online
}
LOG = logging.getLogger("fmi.print")
jobs = queue.Queue()
lock = threading.Lock()
history = {}
last_job_at = 0.0
statistics = {"queued": 0, "printed": 0, "failed": 0}
printing_now = False
dispatch = threading.Condition(lock)
dispatch_paused = False
active_job = None
rendering_jobs = {}
public_counts = {}
pet_cache = (0.0, "idle")


def pet_state(connection, paper_low):
    global pet_cache
    now = time.monotonic()
    if now-pet_cache[0] >= 2:
        pet_cache = (now, pet_current())
    return pet_presentation(connection, pet_cache[1], printing=printing_now, paper_near_end=paper_low)


def paper_allowance(conf, state):
    return graphics.paper_allowance_mm(conf, 15 if printer_status.is_t88vi(state.get("model")) else 0)
dns_jobs = queue.Queue(maxsize=64)
printer = printer_status.Monitor()
config_lock = threading.Lock()

SETTINGS_LIMITS = {
    "max_jobs_per_hour_per_ip": (1, 100),
    "global_min_interval_seconds": (0, 3600),
    "max_images_per_receipt": (1, 25),
    "image_width_dots": (128, 512),
    "max_image_upload_mib": (1, 12),
    "print_area_dots": (128, 512),
    "print_margin_left": (0, 128),
    "pass_max_prints": (1, 50),
    "pass_duration_minutes": (1, 1440),
    "printer_port": (1, 65535),
    "cutter_allowance_mm": (0, 50),
}
IMAGE_SETTINGS = ("max_images_per_receipt", "image_width_dots", "max_image_upload_mib",
                  "print_area_dots", "print_margin_left", "graphics_mode")


def validate_settings(conf):
    for key, (minimum, maximum) in SETTINGS_LIMITS.items():
        value = conf[key]
        if type(value) is not int and not (isinstance(value, str) and value.isascii() and value.isdecimal()):
            raise ValueError("Invalid " + key)
        conf[key] = int(value)
        if not minimum <= conf[key] <= maximum:
            raise ValueError(f"{key} must be {minimum}–{maximum}")
    if conf["image_width_dots"] % 8:
        raise ValueError("Image width must be in steps of 8 dots")
    if receipt_layout.dimensions(conf)[1] < 128:
        raise ValueError("Printable area after the left margin must be at least 128 dots")
    if conf["graphics_mode"] not in ("modern", "legacy"):
        raise ValueError("Unsupported graphics mode")
    if conf["cut_mode"] not in ("", "none", "partial", "feed_partial", "paper_saving"):
        raise ValueError("Unsupported cut mode")
    conf["feed_mm"] = float(conf["feed_mm"])
    if not 0 <= conf["feed_mm"] <= 200:
        raise ValueError("Feed must be 0–200 mm")
    conf["logo_width"] = int(conf["logo_width"])
    if conf["logo_width"] not in (256, 384, 512):
        raise ValueError("Logo width must be 256, 384 or 512 dots")
    for toggle in ("cut", "dry_run", "logo_enabled", "challenge_enabled", "pet_draft_reactions", "pet_personality", "confirm_print",
                   "low_power_print"):
        if type(conf[toggle]) is not bool:
            raise ValueError("Invalid " + toggle)
    mac = conf["printer_mac"]
    if not isinstance(mac, str) or (mac and not re.fullmatch(r"(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}", mac)):
        raise ValueError("Printer MAC must be a six-byte colon-separated address")
    iface = conf["printer_interface"]
    name = conf["printer_mdns_name"]
    if not isinstance(iface, str) or (iface and not re.fullmatch(r"[A-Za-z0-9_.-]{1,15}", iface)):
        raise ValueError("Invalid printer interface")
    if not isinstance(name, str) or (name and not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name)):
        raise ValueError("Invalid printer mDNS name")


def reverse_dns_worker():
    """Optional PTR lookups run outside the request and printing threads."""
    while True:
        job_id, address = dns_jobs.get()
        try:
            try:
                ipaddress.ip_address(address)
                hostname = socket.gethostbyaddr(address)[0].rstrip(".")
                # This is DNS-provided data, not a verified device identity.
                hostname = "".join(c for c in hostname if 32 <= ord(c) <= 126)[:253]
            except (OSError, ValueError):
                hostname = ""
            receipt_store.set_reverse_dns(job_id, hostname)
        except Exception:
            LOG.exception("Reverse DNS audit enrichment failed for job %s", job_id)
        finally:
            dns_jobs.task_done()


def load_config(path=CONFIG_FILE):
    conf = copy.deepcopy(DEFAULT)
    if path.exists():
        user = json.loads(path.read_text(encoding="utf-8"))
        unknown = set(user) - set(DEFAULT)
        if unknown:
            raise ValueError(f"Unknown configuration keys: {sorted(unknown)}")
        conf.update(user)
    if conf["access_mode"] not in ("local", "public", "both"):
        raise ValueError("access_mode must be local, public or both")
    if not 1 <= int(conf["admin_port"]) <= 65535 or int(conf["admin_port"]) == int(conf["port"]):
        raise ValueError("admin_port must be a distinct valid port")
    if not 1 <= int(conf["port"]) <= 65535:
        raise ValueError("Invalid port")
    if not 1 <= int(conf["max_message_chars"]) <= 500:
        raise ValueError("max_message_chars must be 1..500")
    if not 1 <= int(conf["max_queue"]) <= 50:
        raise ValueError("max_queue must be 1..50")
    for key in ("image_width_dots", "logo_width"):
        if conf[key] in (576, "576"):
            conf[key] = 512  # former generic maximum on an Epson with a 512-dot head
    validate_settings(conf)
    for net in conf["local_networks"]:
        ipaddress.ip_network(net, strict=False)
    if not isinstance(conf["event_networks"], list):
        raise ValueError("event_networks must be a list")
    for net in conf["event_networks"]:
        ipaddress.ip_network(net)
    if conf["access_mode"] in ("public", "both") and not conf["public_base_url"].startswith("https://"):
        raise ValueError("Public mode requires public_base_url with https://")
    if conf["public_base_url"]:
        u = urlsplit(conf["public_base_url"])
        if u.scheme != "https" or not u.netloc or u.username or u.password:
            raise ValueError("public_base_url must be a normal HTTPS URL")
    if conf["require_https_proxy"] and conf["listen"] not in ("127.0.0.1", "::1"):
        raise ValueError("HTTPS proxy mode requires a loopback-only listen address")
    return conf

def request_identity(handler):
    """Trust forwarded client IP only when a localhost reverse proxy connects."""
    peer = handler.client_address[0]
    via_local_proxy = (bool(getattr(handler, "admin_listener", False)) or bool(handler.conf.get("require_https_proxy"))) and peer in ("127.0.0.1", "::1")
    if via_local_proxy:
        forwarded = handler.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        try:
            ipaddress.ip_address(forwarded)
            return forwarded
        except ValueError:
            return peer
    return peer

def client_is_local(addr, conf):
    try:
        ip = ipaddress.ip_address(addr)
        return any(ip in ipaddress.ip_network(cidr, strict=False) for cidr in conf["local_networks"])
    except ValueError:
        return False

def allowed(addr, conf):
    mode = conf["access_mode"]
    return mode in ("public", "both") or client_is_local(addr, conf) or guest_access.is_event_guest(addr, conf)

WRONG_CODES = {}
WRONG_CODE_LIMIT, WRONG_CODE_SECONDS = 10, 600

def too_many_wrong_codes(addr, wrong=False):
    """Six digits must not be found by trying. The caller holds lock."""
    now = time.monotonic()
    recent = [at for at in WRONG_CODES.get(addr, []) if now - at < WRONG_CODE_SECONDS]
    if wrong:
        if len(WRONG_CODES) >= 1000:
            for key in [key for key, times in WRONG_CODES.items() if now - times[-1] >= WRONG_CODE_SECONDS]:
                del WRONG_CODES[key]
        WRONG_CODES[addr] = recent = (recent + [now])[-WRONG_CODE_LIMIT:]
    return len(recent) >= WRONG_CODE_LIMIT

def make_ticket(name, message, conf, details=None, ticket_id=None, issued_at=None):
    """Detailed, left-photo-style AWOO fine with real ticket number and local time."""
    def safe(value, limit=100):
        return receipt_layout.native_text(value, limit)
    details = details or {}
    stamp = issued_at or dt.datetime.now().astimezone()
    if isinstance(stamp, str):
        issued = safe(stamp, 48)
    else:
        issued = stamp.isoformat(timespec="seconds")
    ident = f"{int(ticket_id):05d}" if ticket_id is not None else "PENDING"
    divider = "-" * 32
    custom = bool(details.get("custom_fine"))
    heading = safe(details.get("fine_title", "AWOO FINE"), 40) if custom else "AWOO FINE"
    status = safe(details.get("fine_status", "UNPAID"), 30) if custom else "UNPAID"
    lines = [
        safe(conf["station_name"], 42),
        safe(conf.get("subtitle", ""), 42),
        divider,
        heading,
        f"Ticket {ident}",
        f"Issued: {issued}",
        f"Offender: {safe(name, 40)}",
    ]
    for title, key in (("Issued by", "issuer"), ("Location", "location"),
                       ("Offence", "offence")):
        value = safe(details.get(key, ""), 80)
        if value:
            lines.append(f"{title}: {value}")
    note = safe(message, 160)
    if note:
        lines.append(note)
    lines.append(divider)
    amount = safe(details.get("amount", ""), 40)
    if amount:
        lines.extend(["", f"FINE: {amount}", f"Status: {status}", ""])
    lines.extend([divider, safe(conf.get("footer", ""), 160),
                  "NO LEGAL FORCE - JUST FURRY NONSENSE", ""])
    return "\n".join(lines).encode("cp850", errors="replace")


guard_raster_pixels = graphics.guard_raster_pixels


def raster_image_block(png_b64, max_width=384, mode="legacy", align="center"):
    return graphics.encode(graphics.decode_png(png_b64, max_width), mode, align)


def make_custom_receipt(payload, conf, *, with_length=False):
    """Render once before queue acceptance and account for aggregate paper and heat."""
    title = clean_line(payload.get("title", "CUSTOM RECEIPT"), 48)
    subtitle = clean_line(payload.get("subtitle", ""), 64)
    footer = clean_line(payload.get("footer", conf["footer"]), 100)
    result = bytearray((title + "\n" + (subtitle+"\n" if subtitle else "") + "-"*32+"\n").encode("cp850", errors="replace"))
    left, width = receipt_layout.dimensions(conf)
    height, area, black = 360, 0, 0  # includes title, footer and default line wrapping
    for entry in payload.get("lines", []):
        typ = entry["type"]
        item = receipt_layout.clean_item(entry, typ)
        raw, rows, image_area, ink = receipt_layout.render_item(item, conf, left, width)
        result.extend(raw)
        height += rows
        area += image_area
        black += ink
        if height > receipt_layout.MAX_HEIGHT or area > receipt_layout.MAX_IMAGE_DOTS or black > receipt_layout.MAX_BLACK_DOTS:
            raise ValueError("Receipt exceeds the paper or graphics limit")
    result.extend(("-"*32+"\n"+footer+"\n").encode("cp850", errors="replace"))
    return (bytes(result), height) if with_length else bytes(result)

def custom_receipt_text(payload):
    """Human-readable audit preview; image binary is in payload lines, not text."""
    lines=[payload["title"],payload.get("subtitle",""),"-"*32]
    for item in payload["lines"]:
        k=item["type"]
        if k=="image": lines.append("[IMAGE: PNG, embedded in saved receipt]")
        elif k == "columns": lines.append(" | ".join(item["cells"]))
        elif k in receipt_layout.BARCODES: lines.append(f"[{k.upper()}: {item['text']}]")
        elif k in receipt_layout.SHAPES: lines.append(f"[{k.upper()}]")
        elif k=="rule": lines.append("-"*32)
        elif k=="blank": lines.append("")
        elif k=="pair": lines.append(item.get("label","")+": "+item.get("text",""))
        elif k=="heading": lines.append(item.get("text","").upper())
        else: lines.append(item.get("text",""))
    return "\n".join(lines+["-"*32,payload.get("footer","")])

def clean_line(value, limit):
    return receipt_layout.native_text(value, limit)

def validate_custom(payload, conf, *, decode_images=True):
    title = str(payload.get("title", "")).strip()
    items = payload.get("lines", [])
    if not (1 <= len(title) <= 48 and isinstance(items, list) and 1 <= len(items) <= 25):
        raise ValueError("Custom receipt needs a title and 1-25 lines")
    clean_items = []
    image_count = 0
    for entry in items:
        if not isinstance(entry, dict) or not isinstance(entry.get("type"), str) or entry["type"] not in receipt_layout.ITEM_TYPES:
            raise ValueError("Unsupported receipt item")
        typ = entry["type"]
        item = receipt_layout.clean_item(entry, typ)
        if typ == "image":
            image_count += 1
            if image_count > int(conf["max_images_per_receipt"]):
                raise ValueError("Too many images per receipt")
            _, width = receipt_layout.dimensions(conf)
            if not item["full_width"]:
                width = min(width, conf["image_width_dots"])
            if entry.get("resize_to_fit") is True:
                if item.get("mask"):
                    original = graphics.decode_png(item["image"], 576)
                    mask = graphics.photo_mask(item["mask"], original.size)
                item["image"] = graphics.fit_saved_png(item["image"], width)
                if item.get("mask"):
                    resized = graphics.decode_png(item["image"], width)
                    if resized.size != original.size:
                        item["mask"] = studio_layout.png(mask.resize(resized.size, Image.Resampling.NEAREST))
            elif decode_images:
                picture = graphics.decode_png(item["image"], width)
                if item.get("mask"):
                    graphics.photo_mask(item["mask"], picture.size)
        clean_items.append(item)
    return {"title": title, "subtitle": str(payload.get("subtitle", ""))[:64],
            "footer": str(payload.get("footer", conf["footer"]))[:100], "lines": clean_items}

def printer_mdns_candidates(output, hostname, interface):
    """Resolve only the named printer on the chosen physical interface."""
    expected = hostname.lower().rstrip(".")
    found = []
    for line in output.splitlines():
        parts = line.split(";")
        # Avahi parsable resolved fields: =;iface;proto;service;type;domain;host;IP;port;TXT...
        if len(parts) < 9 or parts[0] != "=" or parts[1] != interface:
            continue
        if parts[2] != "IPv4" or parts[4] != "_printer._tcp":
            continue
        if parts[6].lower().rstrip(".") != expected:
            continue
        try:
            address = ipaddress.ip_address(parts[7])
        except ValueError:
            continue
        if address.version == 4 and (address.is_link_local or address in ipaddress.ip_network("10.88.77.0/24")):
            found.append(str(address))
    return sorted(set(found))


EPSON_MAC = "f8:25:51:79:eb:5f"
PRINTER_NET = ipaddress.ip_network("10.88.77.0/24")
LEASE_FILES = (Path("/var/lib/misc/dnsmasq.leases"), Path("/var/lib/dnsmasq/dnsmasq.leases"))

def printer_dhcp_address(lease_files=LEASE_FILES, expected_mac=EPSON_MAC):
    """Read dnsmasq's own lease for the Epson MAC on our isolated LAN.

    Only a lease from the dedicated subnet can be used. A missing/unreadable
    lease never silently falls back to an old numerical printer_host.
    """
    for filename in lease_files:
        try:
            lines = filename.read_text(encoding="ascii").splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            fields=line.split()
            if len(fields) < 3 or fields[1].lower()!=expected_mac.lower():
                continue
            try:
                ip=ipaddress.ip_address(fields[2])
                if ip not in PRINTER_NET:
                    continue
                # Expiry timestamp 0 means infinite lease.
                if int(fields[0]) != 0 and int(fields[0]) <= time.time():
                    continue
            except (ValueError, TypeError):
                continue
            return str(ip)
    return None


def automatic_printer_leases(lease_files=LEASE_FILES):
    """Choose a reachable Epson-like receipt printer on our isolated DHCP LAN.

    DHCP does not prove a device is a printer. Limit this to printer-style
    hostnames, the printer subnet, and an open TCP print port. When multiple
    printers are online, choose the newest lease (then IP) deterministically.
    Never use old hardcoded printer IPs in automatic mode.
    """
    candidates={}
    for filename in lease_files:
        try:
            lines=filename.read_text(encoding="ascii").splitlines()
        except OSError:
            continue
        for line in lines:
            parts=line.split()
            if len(parts)<4:
                continue
            expiry,mac,ip_text,hostname=parts[:4]
            name=hostname.lower()
            if not (name.startswith(("printer-","tm-","epson"))):
                continue
            try:
                ip=ipaddress.ip_address(ip_text)
                deadline=int(expiry)
                if ip not in PRINTER_NET or (deadline and deadline <= time.time()):
                    continue
            except (ValueError,TypeError):
                continue
            candidates[str(ip)]=(deadline,mac.lower())
    return sorted(candidates, key=lambda address: (candidates[address][0], address), reverse=True)


def automatic_printer_dhcp_address(port=9100, lease_files=LEASE_FILES):
    # Keep the legacy discovery helper for diagnostics and callers outside the
    # live connection path. Live traffic also verifies the dedicated route.
    for address in automatic_printer_leases(lease_files):
        try:
            with socket.create_connection((address,int(port)),timeout=0.5):
                return address
        except OSError:
            continue
    return None


def printer_destination(conf):
    """Find exact DNS-SD hostname on isolated printer cable; no stale-IP fallback."""
    # The Pi serves Epson's DHCP: use the MAC-bound current lease, not a stale
    # IP stored in config.json or an Avahi cache entry.
    selected_mac=conf.get("printer_mac","")
    if not selected_mac:
        available=automatic_printer_dhcp_address(conf["printer_port"])
        if not available:
            raise RuntimeError("No reachable Epson printer found on the dedicated DHCP network")
        return available,int(conf["printer_port"])
    lease_ip = printer_dhcp_address(expected_mac=selected_mac)
    if lease_ip:
        return lease_ip, int(conf["printer_port"])
    name = conf.get("printer_mdns_name", "")
    if not name:
        return conf["printer_host"], int(conf["printer_port"])
    iface = conf.get("printer_interface", "")
    if not iface:
        raise RuntimeError("printer_interface required when printer_mdns_name is set")
    try:
        result = subprocess.run(
            ["avahi-browse", "-r", "-t", "-p", "-k", "_printer._tcp"],
            capture_output=True, text=True, timeout=6, check=True)
    except (FileNotFoundError, subprocess.TimeoutExpired, subprocess.CalledProcessError) as exc:
        raise RuntimeError("Printer discovery unavailable (check Avahi)") from exc
    matches = printer_mdns_candidates(result.stdout, name, iface)
    if not matches:
        raise RuntimeError("Expected Epson not discovered on wired printer interface")
    # During DHCP transition Epson may advertise both RFC3927 and managed IPs.
    managed = [x for x in matches if ipaddress.ip_address(x) in ipaddress.ip_network("10.88.77.0/24")]
    selected = managed or matches
    if len(selected) != 1:
        raise RuntimeError("Ambiguous Epson address on printer Ethernet interface")
    return selected[0], int(conf["printer_port"])


def printer_interface(conf):
    """Find the configured adapter or the unique wired interface owning 10.88.77.1."""
    try:
        data = subprocess.check_output(["ip", "-j", "address", "show"], text=True, timeout=1,
                                       stderr=subprocess.DEVNULL)
        links = json.loads(data)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        raise printer_status.AdapterUnavailable("Could not read dedicated printer interface") from exc
    adapters = {}
    for item in links:
        name = item.get("ifname", "")
        network = Path("/sys/class/net") / name
        if (item.get("link_type") == "ether" and name and (network / "device").exists()
                and not any((network / leaf).exists() for leaf in ("wireless", "phy80211"))
                and any(entry.get("local") == "10.88.77.1" and entry.get("prefixlen") == 24
                        for entry in item.get("addr_info", []))):
            adapters[name] = item
    configured = conf.get("printer_interface")
    if configured in adapters:
        return configured
    if len(adapters) == 1 and (not configured or not (Path("/sys/class/net") / configured).exists()):
        return next(iter(adapters))
    raise printer_status.AdapterUnavailable("Dedicated printer interface or subnet unavailable")


def connect_printer(conf):
    interface = printer_interface(conf)
    port = conf["printer_port"]
    known = printer_dhcp_address() if not conf.get("printer_mac") else None
    if conf.get("printer_mac"):
        address, port = printer_destination({**conf, "printer_interface": interface})
        candidates = [address]
    elif conf.get("printer_mdns_name"):
        address, port = printer_destination({**conf, "printer_interface": interface, "printer_mac": EPSON_MAC})
        candidates = [address]
    else:
        candidates = list(dict.fromkeys(([known] if known else []) + automatic_printer_leases()))[:4]
    for address in candidates:
        ip = ipaddress.IPv4Address(address)
        if ip not in PRINTER_NET and not ip.is_link_local:
            continue
        try:
            routes = json.loads(subprocess.check_output(["ip", "-j", "-4", "route", "get", address],
                                                        text=True, timeout=1))
            route = routes[0]
            if route.get("dev") != interface or route.get("gateway"):
                continue
            source = route.get("prefsrc", route.get("src"))
            if (not source or (ip in PRINTER_NET and source != "10.88.77.1")
                    or (ip.is_link_local and not ipaddress.IPv4Address(source).is_link_local)):
                continue
            with_socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            try:
                with_socket.settimeout(.65)
                # Bind before connect. A NIC disappearing between route check
                # and connect must never redirect the raw job onto Wi-Fi.
                with_socket.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b"\0")
                with_socket.bind((source, 0))
                with_socket.connect((address, int(port)))
            except BaseException:
                with_socket.close()
                raise
            mac = conf.get("printer_mac") or (EPSON_MAC if address == known else None)
            return with_socket, {"ip": address, "interface": interface, "mac": mac}
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            continue
    raise printer_status.PrinterError("printer_unreachable")


# Persistent fail-closed state: interrupted ESC/POS raster data can make a
# subsequent receipt print as garbage. A printer power-cycle is required.
PRINTER_RECOVERY_PATH=Path("/home/jenna/.local/state/fmi-print-station/printer-recovery-required")

def printer_recovery_required():
    return PRINTER_RECOVERY_PATH.exists()

def mark_printer_uncertain():
    PRINTER_RECOVERY_PATH.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    with PRINTER_RECOVERY_PATH.open("w") as marker:
        marker.write("Printer may have an incomplete ESC/POS command. Power-cycle it before clearing this warning.\n")
        marker.flush()
        os.fsync(marker.fileno())
    fd = os.open(PRINTER_RECOVERY_PATH.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)

def clear_printer_uncertain():
    PRINTER_RECOVERY_PATH.unlink(missing_ok=True)

@contextmanager
def print_wire():
    if not printer.wire.acquire(timeout=8):
        raise TimeoutError("Printer connection is held by another operation. No print bytes were sent.")
    try:
        yield
    finally:
        printer.wire.release()


def send_printer(data, conf):
    if conf["dry_run"]:
        LOG.info("DRY RUN: rendered %d print bytes", len(data))
        return None
    with print_wire():
        if printer_recovery_required():
            raise printer_status.PrinterError("recovery_required")
        raw = b"\x1b@\x1dP" + bytes([graphics.DPI, graphics.DPI]) + receipt_layout.NATIVE_CODEPAGE
        if conf.get("low_power_print"):
            raw += graphics.LOW_POWER
        left, width = receipt_layout.dimensions(conf)
        if (left, width) != (0, graphics.HEAD_WIDTH):
            raw += receipt_layout.area(left, width)
        if conf.get("logo_enabled") and (ROOT / "header_logo.png").exists():
            try:
                raw += raster_logo(ROOT / "header_logo.png", min(width, conf["logo_width"]),
                                   conf["graphics_mode"])
            except (OSError, ValueError):
                LOG.exception("Could not rasterize header logo")
        raw += data + graphics.finish(conf)
        conn, details = connect_printer(conf)
        confirm = bool(conf["confirm_print"] and details.get("ip")
                       and details["ip"] == printer.data.get("ip")
                       and printer_status.is_t88vi(printer.data.get("model")))
        if confirm:
            tag = secrets.token_hex(2).encode("ascii")
            raw += b"\x1d(H\x06\x0000" + tag
        # The printer can process bands while receiving the rest of a long job.
        # Allow for mechanical processing and TCP backpressure on studio rolls.
        studio_dots = conf.get("studio_print_dots", 0)
        print_budget = 18 + studio_dots * 25.4 / graphics.DPI / 30
        if conf.get("low_power_print"):
            print_budget += graphics.LOW_POWER_EXTRA_SECONDS
        with conn:
            conn.settimeout(print_budget - 8)
            # Persist before the first print byte. No fallback or retry after
            # a failed or interrupted send; require printer power-cycle.
            mark_printer_uncertain()
            sent_at = time.monotonic()
            conn.sendall(raw)
            if confirm:
                remaining = max(1, print_budget - (time.monotonic() - sent_at))
                printer_status.confirm_process(conn, tag, timeout=remaining)
            clear_printer_uncertain()
            printer.print_submitted(confirm)
            return confirm


def raster_logo(path, max_width, mode="legacy"):
    return graphics.encode(logo_bitmap(path, max_width), mode)


def logo_bitmap(path, max_width):
    from PIL import Image
    with Image.open(path) as source:
        if source.width * source.height > 12_000_000:
            raise ValueError("Logo exceeds pixel limit")
        gray = graphics.composite_white(source)
    gray.thumbnail((max_width, 240), Image.Resampling.LANCZOS)
    return gray.point(lambda value: 255 if value >= 150 else 0, "1")


def printer_snapshot(conf, refresh=False, full=False):
    if conf["dry_run"] and not full:
        return {"connection": "dry_run", "last_print": printer.data.get("last_print"),
                "last_sent": printer.data.get("last_sent"), "counters": {}}
    if printer_recovery_required():
        return {**printer.data, "connection": "recovery_required"}
    if refresh:
        target = tuple(conf.get(key) for key in
                       ("printer_interface", "printer_mac", "printer_host", "printer_mdns_name", "printer_port"))
        state = printer.refresh(lambda: connect_printer(conf), target, full=full)
    else:
        state = printer.data
    return state


def printer_poll(conf):
    while True:
        try:
            if not printing_now:
                printer_snapshot(conf.copy(), refresh=True)
        except Exception:
            LOG.exception("Printer status refresh failed")
        time.sleep(5)


ADMIN_COOKIE="fmi_admin_session"
ADMIN_SESSION_SECONDS=30*24*3600

def admin_secret(conf):
    return str(conf.get("admin_token") or os.environ.get(conf.get("admin_token_env","FMI_PRINT_ADMIN_TOKEN"),""))

def make_admin_session(secret,now=None):
    expiry=int(time.time() if now is None else now)+ADMIN_SESSION_SECONDS
    nonce=secrets.token_hex(16)
    value=f"{expiry}.{nonce}"
    signature=hmac.new(secret.encode(),("fmi-admin-session:"+value).encode(),hashlib.sha256).hexdigest()
    return value+"."+signature

def valid_admin_session(secret,cookie,now=None):
    if not secret or not isinstance(cookie,str) or len(cookie)>256:
        return False
    try:
        expiry_text,nonce,signature=cookie.split(".")
        expiry=int(expiry_text)
        if len(nonce)!=32 or len(signature)!=64 or not all(ch in "0123456789abcdef" for ch in nonce+signature):
            return False
        current=int(time.time() if now is None else now)
        if not current<=expiry<=current+ADMIN_SESSION_SECONDS:
            return False
        value=expiry_text+"."+nonce
        expected=hmac.new(secret.encode(),("fmi-admin-session:"+value).encode(),hashlib.sha256).hexdigest()
        return hmac.compare_digest(signature,expected)
    except (ValueError,TypeError):
        return False

def admin_allowed(handler):
    secret=admin_secret(handler.conf)
    provided=handler.headers.get("X-FMI-Admin","")
    if secret and provided and hmac.compare_digest(secret,provided):
        return True
    from http.cookies import SimpleCookie
    try:
        jar=SimpleCookie()
        jar.load(handler.headers.get("Cookie","")[:2048])
        session=jar.get(ADMIN_COOKIE)
        return bool(session and valid_admin_session(secret,session.value))
    except Exception:
        return False

def public_config(conf):
    keys = ("station_name", "subtitle", "footer", "printer_host", "printer_port",
            "printer_mdns_name", "printer_interface", "printer_mac",
            "dry_run", "cut", "feed_mm", "logo_enabled", "logo_width",
            "default_amount", "currency", "challenge_enabled", "pet_draft_reactions", "pet_personality", "cutter_allowance_mm",
            "max_jobs_per_hour_per_ip", "global_min_interval_seconds",
            "max_images_per_receipt", "image_width_dots", "max_image_upload_mib",
            "cut_mode", "graphics_mode", "print_area_dots", "print_margin_left",
            "pass_max_prints", "pass_duration_minutes")
    return {key: conf.get(key) for key in keys}

def job_summary(entry):
    job_id, _, conf = entry
    return {"id": job_id, "category": conf.get("stats_category", "receipt"),
            "created": conf.get("submitted_at", 0), "copies": conf.get("batch_copies", 1),
            "paper_mm": conf.get("paper_mm", 0)}


def current_queue():
    with dispatch:
        with jobs.mutex:
            waiting = [dict(job_summary(entry), state="waiting", position=position)
                       for position, entry in enumerate(jobs.queue, 1)]
        active = dict(active_job) if active_job else None
        if active:
            active["duration"] = round(time.monotonic()-active.pop("started"))
            active["phase"] = ("Sending or awaiting printer response" if printer_recovery_required()
                               else "Checking printer connection or recording result")
        return {"paused": dispatch_paused, "recovery_required": not active and printer_recovery_required(),
                "printer": printer.data.get("connection", "unknown"),
                "active": active, "waiting": waiting, "rendering": list(rendering_jobs.values()),
                "results": receipt_store.queue_results()}


def manage_queue(payload):
    global dispatch_paused
    action = payload.get("action")
    if action not in ("pause", "resume", "cancel", "clear_waiting", "clear_results"):
        raise ValueError("Unknown queue action")
    with dispatch:
        if action in ("pause", "resume"):
            dispatch_paused = action == "pause"
            dispatch.notify_all()
            return {"paused": dispatch_paused}
        if action == "clear_results":
            receipt_store.dismiss_queue_results()
            return {"cleared": True}
        ident = payload.get("id")
        if action == "cancel" and (type(ident) is not int or not 0 < ident < 2**63):
            raise ValueError("Invalid job ID")
        with jobs.mutex:
            wanted = [entry[0] for entry in jobs.queue if action == "clear_waiting" or entry[0] == ident]
        cancelled = set(receipt_store.cancel_queue(wanted)) if wanted else set()
        # Worker, additions and cancellations all acquire dispatch before
        # touching Queue; a cancellation cannot race the claim of a job.
        if cancelled:
            with jobs.mutex:
                kept = [entry for entry in jobs.queue if entry[0] not in cancelled]
                jobs.queue.clear()
                jobs.queue.extend(kept)
            for _ in cancelled:
                jobs.task_done()
        return {"cancelled": sorted(cancelled)}


def safe_pet_report(kind):
    try:
        pet_report(kind)
    except Exception:
        LOG.exception("Optional print activity could not be recorded")


def work_one():
    global printing_now, active_job
    with dispatch:
        dispatch.wait_for(lambda: not dispatch_paused and not jobs.empty() and
                          not printer_recovery_required(), timeout=.5)
        if dispatch_paused or printer_recovery_required():
            return
        try:
            entry = jobs.get_nowait()
        except queue.Empty:
            return
        job_id, raw, print_conf = entry
        active_job = dict(job_summary(entry), state="printing", started=time.monotonic())
        printing_now = True
    try:
        receipt_store.mark_dispatched(job_id)
        safe_pet_report("printing")
        status = printer_snapshot(print_conf, refresh=True)
        if status["connection"] in printer_status.CONDITIONS:
            raise printer_status.PrinterError(status["connection"])
        confirmed = send_printer(raw, print_conf)
        category = None if print_conf["dry_run"] else print_conf.get("stats_category")
        paper_mm = print_conf.get("paper_mm", 0)
        receipt_store.complete(job_id, True, confirmed=confirmed, category=category, paper_mm=paper_mm)
        with lock:
            if category:
                copies, paper = public_counts.get(category, (0, 0))
                public_counts[category] = (copies+1, paper+paper_mm)
            statistics["printed"] += 1
        safe_pet_report("printed")
    except Exception as exc:
        LOG.exception("Print failed")
        reason = "Transfer outcome uncertain. Power-cycle the Epson and check the print." if printer_recovery_required() else str(exc)
        try:
            receipt_store.complete(job_id, False, reason)
        except Exception:
            LOG.exception("Could not record failed job")
        with lock:
            statistics["failed"] += 1
        safe_pet_report("error")
    finally:
        with dispatch:
            printing_now = False
            active_job = None
            jobs.task_done()
            dispatch.notify_all()


def worker():
    while True:
        work_one()


def restart_services(payload):
    global dispatch_paused
    target = payload.get("target")
    station_services.units_for(target)
    if set(payload) - {"target", "interrupt"} or type(payload.get("interrupt", False)) is not bool:
        raise ValueError("Invalid restart request")
    with dispatch:
        if target in ("all", "station") and printing_now and payload.get("interrupt") is not True:
            raise PrintInterruption("An active transfer may still print from the Epson buffer. Confirm to restart.")
        previous = dispatch_paused
        if target in ("all", "station"):
            dispatch_paused = True
        try:
            station_services.restart(target)
        except Exception:
            dispatch_paused = previous
            dispatch.notify_all()
            raise


class PrintInterruption(RuntimeError):
    pass

HTML = """<!doctype html><html lang="en"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta charset="utf-8"><title>FMI Print Station</title>
<style>body{font:16px system-ui,sans-serif;background:#111827;color:#f8fafc;max-width:520px;margin:5vh auto;padding:18px}
main{background:#1f2937;border-radius:18px;padding:22px}input,textarea,button{font:inherit;box-sizing:border-box;width:100%;padding:12px;margin:8px 0;border-radius:9px}
input,textarea{background:#f9fafb;color:#111}button{border:0;background:#f59e0b;color:#111;font-weight:700}
small{color:#cbd5e1}h1{margin-top:0}</style><main><h1>🐺 FMI Print Station</h1>
<p>Issue a very unofficial AWOO ticket.</p><form id="f"><label>Recipient<input name="name" maxlength="40" required placeholder="Suspicious Wolf"></label>
<label>Message<textarea name="message" maxlength="160" rows="3" required placeholder="Unauthorized AWOO detected"></textarea></label>
<button>Print ticket</button></form><p id="status" role="status"></p><small>Parody tickets only · Please don't spam the printer.</small></main>
<script>document.querySelector('#f').onsubmit=async e=>{e.preventDefault();let f=e.target,b=f.querySelector('button');b.disabled=true;
try{let r=await fetch('api/print',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(new FormData(f)))});let j=await r.json();
document.querySelector('#status').textContent=j.message||j.error||'Unknown response';}catch(err){document.querySelector('#status').textContent='Connection failed';}
finally{b.disabled=false;}}</script></html>"""

class Handler(BaseHTTPRequestHandler):
    conf = DEFAULT
    admin_listener = False
    config_path = CONFIG_FILE
    def setup(self):
        self.request.settimeout(10)
        super().setup()

    def log_request(self, code="-", size="-"):
        # The display and LED services poll this every few seconds.
        if (code == 200 and self.client_address[0] in ("127.0.0.1", "::1") and
                not self.headers.get("X-Forwarded-For") and urlsplit(self.path).path == "/api/status"):
            return
        super().log_request(code, size)

    def admin_transport(self):
        return (self.admin_listener and self.client_address[0] in ("127.0.0.1", "::1")
                and self.headers.get("X-Forwarded-Proto","").lower() == "https")
    def require_secure_admin(self):
        if self.admin_transport(): return True
        self.reply(403, {"error": "Administrator functions require HTTPS; use the secured admin URL"})
        return False
    def reply(self, code, body, mime="application/json", cookie=None, cache="no-store"):
        if mime == "application/json" and code >= 400:
            labels = {400: "invalid_request", 401: "authentication_failed", 403: "authentication_failed",
                      404: "not_found", 409: "conflict", 413: "payload_too_large", 415: "unsupported_type",
                      429: "rate_limited", 500: "server_error", 503: "service_unavailable"}
            body = {"code": labels.get(code, "request_failed"), **body}
        payload = json.dumps(body).encode() if mime == "application/json" else body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", mime + ("; charset=utf-8" if mime.startswith("text/") else ""))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", cache)
        if cookie is not None:
            self.send_header("Set-Cookie",cookie)
        self.send_header("Content-Security-Policy", "default-src 'self'; img-src 'self' blob: data:; script-src 'unsafe-inline' 'self'; style-src 'unsafe-inline' 'self'; object-src 'none'; base-uri 'none'")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)
    def permitted(self):
        if self.conf.get("require_https_proxy"):
            internal_status = (urlsplit(self.path).path == "/api/status" and
                               self.client_address[0] in ("127.0.0.1", "::1") and
                               not self.headers.get("X-Forwarded-For"))
            if not internal_status and (self.client_address[0] not in ("127.0.0.1", "::1") or self.headers.get("X-Forwarded-Proto","").lower() != "https"):
                self.reply(403, {"error": "HTTPS required"})
                return False
        if not allowed(self.client_address[0], self.conf):
            self.reply(403, {"error": "Local-network access only"})
            return False
        return True
    def do_GET(self):
        try:
            self.get()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            LOG.exception("GET failed")
            self.reply(500, {"error": "Print Pet encountered a problem. Try again."})

    def save_config(self, changes):
        """Merge changes into the private config file. The caller holds config_lock."""
        target = self.config_path
        saved = json.loads(target.read_text()) if target.exists() else {}
        saved.update(changes)
        from tempfile import NamedTemporaryFile
        with NamedTemporaryFile(mode="w", dir=target.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            try:
                json.dump(saved, temp, indent=2)
                temp.write("\n")
                temp.flush()
                os.fsync(temp.fileno())
            except BaseException:
                temp.close()
                temp_path.unlink(missing_ok=True)
                raise
        try:
            temp_path.replace(target)
        finally:
            temp_path.unlink(missing_ok=True)

    def get(self):
        if not self.permitted(): return
        path = urlsplit(self.path).path
        if path in ("/", "/fines", "/custom", "/studio", "/history", "/settings"):
            pet_report("web")
            self.reply(200, (ROOT / "index.html").read_text(encoding="utf-8"), "text/html")
        elif path in ("/creative.js", "/studio.js", "/playground.js", "/station_admin.js", "/crop.js", "/vendor/konva-10.13.0.min.js",
                      "/vendor/sortable-1.15.7.min.js"):
            self.reply(200, (ROOT / path[1:]).read_text(encoding="utf-8"), "application/javascript",
                       cache="public, max-age=31536000, immutable" if path.startswith("/vendor/") else "no-cache")
        elif path == "/assets/stickers.json":
            self.reply(200, studio_layout.playground_art.STICKERS, cache="no-cache")
        elif path == "/editors.css":
            self.reply(200, (ROOT / "editors.css").read_text(encoding="utf-8"), "text/css", cache="no-cache")
        elif path == "/api/logo":
            logo = ROOT / "header_logo.png"
            if not logo.exists():
                return self.reply(404, {"error": "No logo"})
            content = logo.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)
        elif path in ("/api/queue", "/api/services"):
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                return self.reply(403, {"error": "Admin token required"})
            self.reply(200, current_queue() if path == "/api/queue" else station_services.health())
        elif path == "/api/history":
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                LOG.warning("Unauthorized history access from %s", request_identity(self))
                return self.reply(403, {"error": "Admin token required"})
            self.reply(200, {"jobs": receipt_store.list_jobs(60)})
        elif path.startswith("/api/history/"):
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                LOG.warning("Unauthorized receipt access from %s", request_identity(self))
                return self.reply(403, {"error": "Admin token required"})
            try: job_id = int(path.rsplit("/",1)[1])
            except ValueError: return self.reply(400, {"error": "Invalid job ID"})
            item = receipt_store.get_job(job_id)
            if item is None: return self.reply(404, {"error": "Job not found"})
            self.reply(200, item)
        elif path == "/api/settings":
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                return self.reply(403, {"error": "Admin token required"})
            self.reply(200, public_config(self.conf))
        elif path == "/api/leds":
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                return self.reply(403, {"error": "Admin token required"})
            self.reply(200, led_strip.panel(self.conf))
        elif path in ("/api/passes", "/api/diagnostics"):
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                return self.reply(403, {"error": "Admin token required"})
            if path == "/api/passes":
                return self.reply(200, {"passes": receipt_store.passes()})
            self.reply(200, self.diagnostics())
        elif path == "/api/bypass":
            if not self.require_secure_admin(): return
            if not admin_allowed(self):
                return self.reply(403, {"error":"Admin token required"})
            self.reply(405, {"error": "Use the Admin Settings button to issue a pass"})
        elif path == "/api/status":
            with lock:
                stats = dict(statistics)
                totals = dict(public_counts)
            state = printer_snapshot(self.conf)
            connection = state["connection"]
            if printing_now and (connection == "recovery_required" or connection not in printer_status.CONDITIONS):
                connection = "busy"
            pet_mode, pet_message = pet_state(connection, state.get("paper_near_end")) if self.conf["pet_personality"] else ("", "")
            self.reply(200, {"station": self.conf["station_name"], "queue": jobs.qsize(),
                             "printer_dhcp_ip": state.get("ip"),
                             "printer_state": connection,
                             "paper_near_end": state.get("paper_near_end"),
                             "recovered_at": state.get("recovered_at"),
                             "dry_run": self.conf["dry_run"], "stats": stats,
                             "counts": {"successful": sum(row[0] for row in totals.values()),
                                        "memes": totals.get("meme", (0,0))[0], "receipts": totals.get("receipt", (0,0))[0],
                                        "awoo": totals.get("awoo", (0,0))[0], "estimated_paper_mm": sum(row[1] for row in totals.values())},
                             "paper_allowance": paper_allowance(self.conf, state), "pet_personality": self.conf["pet_personality"],
                             "pet_state": pet_mode, "pet_message": pet_message,
                             "admin_print": self.admin_transport() and admin_allowed(self),
                             "printing": printing_now,
                             "printer_recovery_required": not printing_now and printer_recovery_required(),
                             "nfc_url": guest_access.guest_url(self.conf) if self.conf.get("nfc_url") else self.conf["public_base_url"],
                             "challenge_enabled": guest_access.code_required(self.conf),
                             "event_guests": bool(self.conf["event_guests"]),
                             "image_settings": {k: self.conf[k] for k in IMAGE_SETTINGS},
                             "studio_settings": {"max_height_dots": studio_layout.MAX_HEIGHT,
                                                 "max_layer_width": studio_layout.MAX_LAYER_WIDTH,
                                                 "max_layer_height": studio_layout.MAX_LAYER_HEIGHT,
                                                 "max_layer_pixels": studio_layout.MAX_PIXELS,
                                                 "workspace_overhang": studio_layout.WORKSPACE_OVERHANG,
                                                 "qr_default_module": studio_layout.QR_DEFAULT_MODULE,
                                                 "qr_small_module": studio_layout.QR_SMALL_MODULE,
                                                 "qr_quiet_modules": studio_layout.QR_QUIET_MODULES,
                                                 "dpi": graphics.DPI}})
        else: self.reply(404, {"error": "Not found"})
    def diagnostics(self, refresh=False):
        if printing_now:
            return {**printer.data, "connection": "busy", "recovery_required": False,
                    "graphics_mode": self.conf["graphics_mode"]}
        state = (printer.data if self.conf["dry_run"] and printer.checked and not refresh else
                 printer_snapshot(self.conf, refresh=refresh, full=refresh))
        return {**state, "graphics_mode": self.conf["graphics_mode"],
                "interface": state.get("interface") or self.conf["printer_interface"] or None,
                "mac": state.get("mac") or self.conf["printer_mac"] or None,
                "recovery_required": printer_recovery_required()}

    def issue_pass(self, payload=None):
        payload = {} if payload is None else payload
        values = {}
        for key in ("pass_max_prints", "pass_duration_minutes"):
            value = payload.get(key, self.conf[key])
            if key == "pass_duration_minutes" and value is None:
                values[key] = None
                continue
            minimum, maximum = SETTINGS_LIMITS[key]
            if type(value) is not int or not minimum <= value <= maximum:
                return self.reply(400, {"error": f"{key} must be an integer from {minimum} to {maximum}"})
            values[key] = value
        import qrcode
        url = guest_access.guest_url(self.conf)
        if not url:
            return self.reply(503, {"error": "Configure the guest URL or connect Wi-Fi before issuing a pass"})
        token = print_pass.generate()
        qr_url = guest_access.authorize_url(url, "pass", token)
        buf = io.BytesIO()
        qrcode.make(qr_url).save(buf, format="PNG")
        record = receipt_store.issue_pass(token, values["pass_max_prints"], None if values["pass_duration_minutes"] is None else values["pass_duration_minutes"] * 60)
        return self.reply(201, {**record, "token": token, "url": qr_url,
                                "qr_png_base64": base64.b64encode(buf.getvalue()).decode("ascii")})

    def change_leds(self, payload):
        """Show one look briefly, or save strip settings. The LED service picks both up itself."""
        try:
            if set(payload) == {"preview"} and isinstance(payload["preview"], dict):
                led_strip.request_preview(payload["preview"].get("effect"), payload["preview"].get("colour"))
                return self.reply(200, {"message": f"Showing for {led_strip.PREVIEW_SECONDS} seconds"})
            changes = payload.get("settings")
            if set(payload) != {"settings"} or not isinstance(changes, dict) or set(changes) - led_strip.PANEL_KEYS:
                raise ValueError("Unknown LED setting")
            with config_lock:
                leds = {**self.conf.get("leds", {}), **changes}
                led_strip.settings({"leds": leds})
                self.save_config({"leds": leds})
                self.conf["leds"] = leds
        except ValueError as exc:
            return self.reply(400, {"error": str(exc)})
        self.reply(200, led_strip.panel(self.conf))

    def do_POST(self):
        try:
            self.post()
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception:
            LOG.exception("POST failed")
            self.reply(500, {"error": "Print Pet encountered a problem. Try again."})

    def post(self):
        global dispatch_paused
        if not self.permitted(): return
        if urlsplit(self.path).path not in ("/api/print", "/api/custom", "/api/image/prepare", "/api/image/normalize", "/api/pet/draft", "/api/settings", "/api/logo", "/api/logo/remove", "/api/probe", "/api/admin/login", "/api/admin/logout", "/api/printer/recovered",
                                           "/api/bypass", "/api/passes/revoke", "/api/diagnostics", "/api/barcode/preview",
                                           "/api/studio", "/api/studio/preview", "/api/studio/convert", "/api/qr/calibration",
                                           "/api/queue", "/api/services/restart", "/api/leds", "/api/event-guests"):
            return self.reply(404, {"error": "Not found"})
        # Same-origin check prevents common cross-site drive-by printing.
        origin = self.headers.get("Origin")
        if origin:
            host = self.headers.get("Host", "")
            expected = {"http://" + host, "https://" + host}
            if self.conf["public_base_url"]:
                expected.add(self.conf["public_base_url"].rstrip("/"))
            if origin.rstrip("/") not in expected:
                return self.reply(403, {"error": "Origin not allowed"})
        if urlsplit(self.path).path=="/api/pet/draft":
            if not self.conf.get("pet_draft_reactions",True):
                return self.reply(200,{"displayed":False})
            try:
                size=int(self.headers.get("Content-Length","0"))
                if not 0<size<=512 or self.headers.get("Content-Type","").split(";")[0].strip()!="application/json":
                    return self.reply(400,{"error":"Small JSON field required"})
                item=json.loads(self.rfile.read(size))
                if not isinstance(item,dict) or set(item)!={"field","value"}:
                    return self.reply(400,{"error":"Field and value required"})
                if not isinstance(item["value"],str) or len(item["value"])>160:
                    return self.reply(400,{"error":"Invalid field"})
                accepted=react_to_draft(item["field"],item["value"])
                return self.reply(200,{"displayed":accepted})
            except (ValueError,TypeError):
                return self.reply(400,{"error":"Invalid draft"})
        if urlsplit(self.path).path=="/api/image/normalize":
            # Use a private, short-lived spool; never decode or retain the
            # original in the web process. The slot covers upload and decode.
            try:
                size=int(self.headers.get("Content-Length","0"))
            except ValueError:
                return self.reply(400,{"error":"Invalid photo size"})
            if not 0<size<=MAX_SOURCE_BYTES:
                return self.reply(413,{"error":"Photo exceeds the 256 MiB intake safety limit"})
            if self.headers.get("Content-Type","").split(";")[0].strip()!="application/octet-stream":
                return self.reply(415,{"error":"Binary photo upload required"})
            if not IMAGE_INTAKE_SLOT.acquire(blocking=False):
                return self.reply(429,{"error":"The wolf is preparing another photo. Retry shortly."})
            try:
                ip=request_identity(self)
                now=time.monotonic()
                with IMAGE_PREPARE_LOCK:
                    stale=[key for key,values in IMAGE_INTAKE_HISTORY.items() if not values or now-values[-1]>=60]
                    for key in stale:IMAGE_INTAKE_HISTORY.pop(key,None)
                    recent=[t for t in IMAGE_INTAKE_HISTORY.get(ip,[]) if now-t<60]
                    if len(recent)>=12:
                        return self.reply(429,{"error":"Photo imports limited to 12 per minute"})
                    if ip not in IMAGE_INTAKE_HISTORY and len(IMAGE_INTAKE_HISTORY)>=1000:
                        return self.reply(429,{"error":"Photo intake busy; retry shortly"})
                    IMAGE_INTAKE_HISTORY[ip]=recent+[now]
                with tempfile.TemporaryDirectory(prefix="fmi-photo-") as temp:
                    source=Path(temp)/"source"
                    output=Path(temp)/"normalized"
                    previous_timeout=self.connection.gettimeout()
                    try:
                        self.connection.settimeout(20)
                        deadline=time.monotonic()+120
                        remaining=size
                        with source.open("wb") as stream:
                            while remaining:
                                if time.monotonic()>deadline:
                                    raise TimeoutError()
                                data=self.rfile.read1(min(remaining,1024*1024))
                                if not data:
                                    return self.reply(400,{"error":"Photo upload was incomplete"})
                                stream.write(data)
                                remaining-=len(data)
                    finally:
                        self.connection.settimeout(previous_timeout)
                    budget=min(MAX_UPLOAD,int(self.conf["max_image_upload_mib"])*1024*1024)
                    proc=subprocess.Popen([sys.executable,str(ROOT/"image_intake.py"),str(source),str(output),str(budget)],
                                          stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,start_new_session=True)
                    try:
                        result,_=proc.communicate(timeout=100)
                    except subprocess.TimeoutExpired:
                        if os.name=="posix":
                            try:os.killpg(proc.pid,signal.SIGKILL)
                            except ProcessLookupError:pass
                        else:proc.kill()
                        proc.communicate()
                        return self.reply(408,{"error":"Photo preparation timed out. Retry with a smaller photo."})
                    if proc.returncode!=0:
                        return self.reply(400,{"error":"Photo decoder exceeded its safety budget or failed"})
                    meta=json.loads(result)
                    if meta.get("error"):
                        return self.reply(400,{"error":meta["error"]})
                    if not output.is_file() or not 0<output.stat().st_size<=budget:
                        return self.reply(400,{"error":"Invalid normalized photo"})
                    self.send_response(200)
                    self.send_header("Content-Type","application/octet-stream")
                    self.send_header("Content-Length",str(output.stat().st_size))
                    self.send_header("Cache-Control","no-store")
                    self.send_header("X-Content-Type-Options","nosniff")
                    self.send_header("X-FMI-Source-Pixels",str(meta["source_pixels"]))
                    self.send_header("X-FMI-Photo-Scaled","1" if meta["scaled"] else "0")
                    self.end_headers()
                    with output.open("rb") as stream:
                        while chunk:=stream.read(1024*1024):
                            self.wfile.write(chunk)
                    return
            except TimeoutError:
                return self.reply(408,{"error":"Photo upload timed out"})
            except (BrokenPipeError,ConnectionResetError):
                return
            finally:
                IMAGE_INTAKE_SLOT.release()
        if urlsplit(self.path).path=="/api/image/prepare":
            # Images are processed in RAM, never persisted until a validated
            # custom receipt is explicitly submitted. The same origin and
            # local/public access policy still applies.
            try:
                size=int(self.headers.get("Content-Length","0"))
                max_upload=min(MAX_UPLOAD,int(self.conf["max_image_upload_mib"])*1024*1024)
                if not 0<size<=max_upload:
                    return self.reply(413,{"error":"Image upload exceeds configured size limit"})
                if self.headers.get("Content-Type","").split(";")[0].strip()!="application/octet-stream":
                    return self.reply(415,{"error":"Binary image upload required"})
                ip=request_identity(self)
                now=time.monotonic()
                with IMAGE_PREPARE_LOCK:
                    recent=[t for t in IMAGE_PREPARE_HISTORY.get(ip,[]) if now-t<60]
                    if len(recent)>=30:
                        return self.reply(429,{"error":"Image conversions limited to 30 per minute"})
                    IMAGE_PREPARE_HISTORY[ip]=recent+[now]
                    if len(IMAGE_PREPARE_HISTORY)>1000:
                        stale=[k for k,v in IMAGE_PREPARE_HISTORY.items()
                               if not v or now-v[-1]>60]
                        for k in stale:IMAGE_PREPARE_HISTORY.pop(k,None)
                if not IMAGE_PREPARE_SLOTS.acquire(blocking=False):
                    return self.reply(429,{"error":"Image converter busy; retry shortly"})
                try:
                    try:
                        brightness=int(self.headers.get("X-FMI-Image-Brightness","25"))
                    except ValueError:
                        return self.reply(400,{"error":"Invalid brightness setting"})
                    header = self.headers.get("X-FMI-Image-Options", "{}")
                    if len(header) > 2048:
                        return self.reply(400, {"code": "invalid_image", "error": "Too many image adjustments"})
                    options = json.loads(header)
                    if not isinstance(options, dict):
                        return self.reply(400, {"code": "invalid_image", "error": "Invalid image adjustments"})
                    _, width = receipt_layout.dimensions(self.conf)
                    if options.get("fit") != "maximum" and options.get("full_width") is not True:
                        width = min(width, self.conf["image_width_dots"])
                    if self.conf["pet_personality"]:
                        pet_report("receiving")
                    previous_timeout = self.connection.gettimeout()
                    try:
                        self.connection.settimeout(20)
                        source = self.rfile.read(size)
                    finally:
                        self.connection.settimeout(previous_timeout)
                    if len(source) != size:
                        return self.reply(400, {"error": "The photo upload was incomplete. Select the photo again."})
                    image = prepare_receipt_image(source, brightness=brightness, width=width,
                                                  options=options, mode=self.conf["graphics_mode"])
                finally:
                    IMAGE_PREPARE_SLOTS.release()
                return self.reply(200,image)
            except ValueError as exc:
                return self.reply(400,{"code":"invalid_image","error":str(exc)})
            except TimeoutError:
                return self.reply(408, {"error": "Photo upload timed out. Try again on the station network."})
            except (BrokenPipeError, ConnectionResetError):
                return
            except Exception:
                LOG.exception("Image conversion failed")
                return self.reply(500,{"error":"Image converter unavailable"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            path = urlsplit(self.path).path
            limit = 4 * 1024 * 1024 if path in ("/api/custom", "/api/studio", "/api/studio/preview",
                                               "/api/studio/convert", "/api/qr/calibration") else 2_500_000 if path == "/api/logo" else 8192
            if not 0 < size <= limit:
                return self.reply(413, {"error": "Invalid request size"})
            if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/json":
                return self.reply(415, {"error": "JSON required"})
            try:
                payload = json.loads(self.rfile.read(size))
            except (ValueError, UnicodeError):
                return self.reply(400, {"code": "invalid_json", "error": "Request body is not valid JSON"})
            if not isinstance(payload, dict):
                return self.reply(400, {"error": "JSON object required"})
            path = urlsplit(self.path).path
            if path == "/api/admin/login":
                if not self.require_secure_admin(): return
                secret=admin_secret(self.conf)
                supplied=self.headers.get("X-FMI-Admin","")
                if not (secret and supplied and hmac.compare_digest(secret,supplied)):
                    return self.reply(403,{"error":"Invalid administrator token"})
                cookie=f"{ADMIN_COOKIE}={make_admin_session(secret)}; Max-Age={ADMIN_SESSION_SECONDS}; Path=/; HttpOnly; Secure; SameSite=Strict"
                return self.reply(200,{"message":"This browser is remembered for 30 days"},cookie=cookie)
            if path == "/api/admin/logout":
                if not self.require_secure_admin(): return
                return self.reply(200,{"message":"Signed out"},cookie=f"{ADMIN_COOKIE}=; Max-Age=0; Path=/; HttpOnly; Secure; SameSite=Strict")
            if path in ("/api/studio/preview", "/api/studio/convert"):
                if not IMAGE_PREPARE_SLOTS.acquire(blocking=False):
                    return self.reply(429, {"error": "Preview renderer is busy. Try again."})
                try:
                    if path == "/api/studio/preview":
                        data = studio_layout.compose(payload.get("design"), self.conf.copy(), preview=True,
                                                     verify_assets=payload.get("verify_assets") is True)
                    else:
                        conf = self.conf.copy()
                        receipt = validate_custom(payload, conf)
                        logo = None
                        if conf["logo_enabled"] and (ROOT / "header_logo.png").is_file():
                            _, width = receipt_layout.dimensions(conf)
                            logo = logo_bitmap(ROOT / "header_logo.png", min(width, conf["logo_width"]))
                        data = {"design": studio_layout.convert(receipt, conf, logo)}
                    return self.reply(200, data)
                except (ValueError, OSError, OverflowError) as exc:
                    return self.reply(400, {"code": "invalid_design", "error": str(exc)})
                except ImportError:
                    return self.reply(503, {"error": "Barcode preview dependency unavailable"})
                finally:
                    IMAGE_PREPARE_SLOTS.release()
            if path == "/api/barcode/preview":
                if not IMAGE_PREPARE_SLOTS.acquire(blocking=False):
                    return self.reply(429, {"error": "Preview converter is busy. Try again."})
                try:
                    typ = payload.get("type")
                    if not isinstance(typ, str) or typ not in receipt_layout.BARCODES:
                        raise ValueError("Unsupported barcode")
                    receipt_layout.barcode_text(typ, payload.get("text"))
                    item = receipt_layout.clean_item(payload, typ)
                    _, width = receipt_layout.dimensions(self.conf)
                    return self.reply(200, receipt_layout.barcode(item, width, preview=True))
                except ImportError:
                    return self.reply(503, {"error": "Barcode preview dependency unavailable"})
                except ValueError as exc:
                    return self.reply(400, {"code": "invalid_barcode", "error": str(exc)})
                finally:
                    IMAGE_PREPARE_SLOTS.release()
            if path in ("/api/settings", "/api/logo", "/api/logo/remove", "/api/probe",
                        "/api/printer/recovered", "/api/diagnostics", "/api/bypass", "/api/passes/revoke",
                        "/api/queue", "/api/services/restart", "/api/leds"):
                if not self.require_secure_admin(): return
                if not admin_allowed(self):
                    return self.reply(403, {"error": "Admin token required"})
                if path == "/api/queue":
                    result = manage_queue(payload)
                    if payload.get("action") == "cancel" and not result["cancelled"]:
                        return self.reply(409, {"error": "Only a job still waiting can be cancelled."})
                    return self.reply(200, result)
                if path == "/api/leds":
                    return self.change_leds(payload)
                if path == "/api/services/restart":
                    try:
                        restart_services(payload)
                    except PrintInterruption as exc:
                        return self.reply(409, {"code": "active_transfer", "error": str(exc)})
                    except RuntimeError as exc:
                        return self.reply(503, {"error": str(exc)})
                    return self.reply(202, {"message": "systemd accepted the restart request."})
                if path == "/api/bypass":
                    return self.issue_pass(payload)
                if path == "/api/passes/revoke":
                    ident = payload.get("id")
                    if type(ident) is not int or not 0 < ident < 2**63:
                        return self.reply(400, {"error": "Invalid pass ID"})
                    if not receipt_store.revoke_pass(ident):
                        return self.reply(404, {"error": "Pass not found"})
                    return self.reply(200, {"message": "Pass revoked"})
                if path == "/api/printer/recovered":
                    with dispatch:
                        if printing_now or not printer.wire.acquire(blocking=False):
                            return self.reply(409, {"code": "printer_busy", "error": "Wait for the active printer connection to close."})
                        try:
                            clear_printer_uncertain()
                            printer.checked = 0
                            printer.data = {**printer.data, "connection": "unknown"}
                            if not jobs.empty():
                                dispatch_paused = True
                        finally:
                            printer.wire.release()
                        dispatch.notify_all()
                    message = ("Printer recovery acknowledged. Review waiting jobs and resume dispatch."
                               if dispatch_paused else "Printer recovery acknowledged. New prints are enabled.")
                    return self.reply(200, {"message": message})
                if path in ("/api/probe", "/api/diagnostics"):
                    data = self.diagnostics(refresh=True)
                    if path == "/api/probe" and data["connection"] in printer_status.CONDITIONS:
                        raise printer_status.PrinterError(data["connection"])
                    return self.reply(200, {"message": "Printer status: " + data["connection"].replace("_", " "), **data})
                if path == "/api/settings":
                    with config_lock:
                        changed = {k: v for k, v in payload.items() if k in public_config(self.conf)}
                        for key in ("station_name", "subtitle", "footer"):
                            if key in changed:
                                changed[key] = str(changed[key])[:160]
                        merged = {**self.conf, **changed}
                        try:
                            validate_settings(merged)
                        except (ValueError, TypeError, OverflowError) as exc:
                            return self.reply(400, {"error": str(exc)})
                        if changed.get("challenge_enabled") is True:
                            challenge.get_key(create=True)
                            challenge.init_print_code()
                        self.save_config({key: merged[key] for key in changed})
                        self.conf.update(merged)
                    return self.reply(200, public_config(self.conf))
                logo = ROOT / "header_logo.png"
                if path == "/api/logo/remove":
                    logo.unlink(missing_ok=True)
                    return self.reply(200, {"message": "Logo removed"})
                data = base64.b64decode(payload.get("data", ""), validate=True)
                if len(data) > 1500000:
                    return self.reply(413, {"error": "Image too large (1.5 MB max)"})
                from PIL import Image
                if not IMAGE_PREPARE_SLOTS.acquire(blocking=False):
                    return self.reply(429, {"error": "Image converter busy. Try again shortly."})
                try:
                    with Image.open(io.BytesIO(data)) as original:
                        if original.width * original.height > 12_000_000:
                            return self.reply(413, {"code": "invalid_image", "error": "Header image exceeds 12 megapixels"})
                        img = original.convert("RGBA")
                    img.thumbnail((1200, 700))
                    temp = logo.with_suffix(".tmp")
                    with config_lock:
                        try:
                            img.save(temp, "PNG", optimize=True)
                            temp.replace(logo)
                        finally:
                            temp.unlink(missing_ok=True)
                except (OSError, ValueError, Image.DecompressionBombError):
                    return self.reply(400, {"code": "invalid_image", "error": "Could not decode the header image"})
                finally:
                    IMAGE_PREPARE_SLOTS.release()
                return self.reply(200, {"message": "Header image saved"})
            calibration = path == "/api/qr/calibration"
            if calibration:
                if not self.require_secure_admin(): return
                if not admin_allowed(self):
                    return self.reply(403, {"error": "Admin token required"})
                if payload and ("chart" not in payload or set(payload)-{"chart", "format", "payload", "modules", "ecc", "aztec_ecc", "image"}):
                    return self.reply(400, {"error": "QR calibration takes no print options"})
            # Internal NFC mailbox bridge: only localhost callers presenting
            # the exact provisioned secret bypass the visitor challenge.
            # This header is NEVER accepted over the public HTTP interface.
            nfc_owner=False
            if self.client_address[0] in ("127.0.0.1","::1") and not self.headers.get("X-Forwarded-For"):
                try:
                    from mailbox_auth import HOST_KEY, read_key
                    provided=self.headers.get("X-FMI-NFC-Internal","")
                    nfc_owner=(len(provided)==64 and
                               hmac.compare_digest(provided,read_key(HOST_KEY).hex()))
                except (OSError,ValueError):
                    pass
            if path == "/api/event-guests":
                if not nfc_owner:
                    return self.reply(403, {"error": "Only the paired PT35 can change this"})
                if type(payload.get("on")) is not bool:
                    return self.reply(400, {"error": "on must be true or false"})
                with config_lock:
                    if payload["on"]:
                        challenge.get_key(create=True)
                        challenge.init_print_code()
                    self.save_config({"event_guests": payload["on"]})
                    self.conf["event_guests"] = payload["on"]
                LOG.info("Guest switch: %s", "on" if payload["on"] else "off")
                return self.reply(200, {"event_guests": payload["on"]})
            # Through the HTTPS proxy every visitor arrives from localhost. Printing there
            # follows the same rule as on the guest page.
            if not nfc_owner and not allowed(request_identity(self), self.conf) and not admin_allowed(self):
                return self.reply(403, {"error": "Local-network access only"})
            pass_value = payload.get("print_pass", "")
            entered = payload.get("challenge_code", "")
            if not guest_access.code_required(self.conf):
                pass_value = ""  # nobody needs a pass now, so do not check it or use it up
            if not nfc_owner and pass_value != "":
                print_pass.digest(pass_value)  # reject malformed or obsolete legacy passes
            if not calibration and not nfc_owner and not pass_value and guest_access.code_required(self.conf):
                with lock:
                    if too_many_wrong_codes(request_identity(self)):
                        return self.reply(429, {"error": "Too many wrong codes. Try again in ten minutes."})
                try:
                    valid = challenge.check_display_code(challenge.get_key(), entered)
                except (OSError, ValueError):
                    return self.reply(503, {"code": "challenge_unavailable", "error": "Guest code service unavailable"})
                if not valid:
                    if entered:
                        with lock:
                            too_many_wrong_codes(request_identity(self), wrong=True)
                    return self.reply(403, {"code": "guest_code_invalid", "error": "Enter the current six-digit code shown on Print Pet"})
            state = printer_snapshot(self.conf, refresh=True)
            if state["connection"] in printer_status.CONDITIONS:
                raise printer_status.PrinterError(state["connection"])
            conf = self.conf.copy()
            privileged = nfc_owner or (self.admin_transport() and admin_allowed(self))
            copies = receipt_layout.integer(payload, "copies", 1, 1, 10 if privileged else 3)
            if calibration:
                copies = 1
            studio = path == "/api/studio" or calibration
            paper_dots = 0
            conf["batch_copies"] = copies
            conf["submitted_at"] = int(time.time())
            kind = "custom" if path == "/api/custom" or studio else "fine"
            if kind == "custom":
                if not IMAGE_PREPARE_SLOTS.acquire(blocking=False):
                    return self.reply(429, {"error": "Receipt renderer busy. Try again shortly."})
                render_id = secrets.token_hex(4)
                with lock:
                    rendering_jobs[render_id] = {"id": render_id, "state": "rendering", "created": conf["submitted_at"],
                                                 "category": "calibration" if calibration else "meme" if studio else "receipt",
                                                 "copies": copies}
                try:
                    if self.conf["pet_personality"]:
                        safe_pet_report("processing")
                    if studio:
                        document = calibration_chart.make_chart(payload, conf) if calibration else payload.get("design")
                        design, bitmap = studio_layout.compose(document, conf)
                        raw = studio_layout.encode(bitmap, conf["graphics_mode"])
                        conf["studio_print_dots"] = bitmap.height
                        paper_dots = bitmap.height
                        receipt = {"design_mode": "studio", "design": design}
                        if calibration:
                            receipt["calibration"] = "qr" if not payload else payload["chart"]
                        conf["logo_enabled"] = False  # Artwork explicitly positions its own logo.
                    else:
                        receipt = validate_custom(payload, conf, decode_images=False)
                        raw, paper_dots = make_custom_receipt(receipt, conf, with_length=True)
                except ImportError:
                    return self.reply(503, {"error": "Barcode rendering dependency unavailable"})
                except (OSError, ValueError) as exc:
                    code = "invalid_image" if "PNG" in str(exc) or "Image" in str(exc) else "invalid_receipt"
                    return self.reply(400, {"code": code, "error": str(exc)})
                finally:
                    with lock:
                        rendering_jobs.pop(render_id, None)
                    IMAGE_PREPARE_SLOTS.release()
            else:
                name = str(payload.get("name", "")).strip()
                message = str(payload.get("message", "")).strip()
                if not (1 <= len(name) <= 40 and 1 <= len(message) <= self.conf["max_message_chars"]):
                    return self.reply(400, {"error": "Enter a name and a shorter message"})
                if any(ord(ch) < 32 and ch not in "\n\t" for ch in name + message):
                    return self.reply(400, {"error": "Invalid control characters"})
                details = {}
                for key in ("issuer", "location", "offence"):
                    details[key] = str(payload.get(key, ""))[:80]
                amount = str(payload.get("amount", ""))[:24]
                currency = str(payload.get("currency", "CHF"))[:8]
                details["amount"] = (currency + " " + amount) if amount else ""
                # A custom fine is still a fine: same rate limits, ticket IDs,
                # audit trail, and parody disclaimer as the quick AWOO template.
                custom_fine = payload.get("custom_fine") is True
                if custom_fine:
                    title = str(payload.get("fine_title", "")).strip()
                    status = str(payload.get("fine_status", "")).strip()
                    if not (1 <= len(title) <= 40 and 1 <= len(status) <= 30):
                        return self.reply(400, {"error": "Custom title or status is missing or too long"})
                    if any(ord(c) < 32 or ord(c) == 127 for c in title + status):
                        return self.reply(400, {"error": "Invalid title or status characters"})
                    details.update({"custom_fine": True, "fine_title": title, "fine_status": status})
                receipt = {"name": name, "message": message, **details,
                           "amount": amount, "currency": currency}
                # Final ticket number is assigned after inserting the audit row.
                raw = b""
            if studio:
                receipt["rendered_text"] = design["title"] + "\n" + "\n".join(
                    obj.get("text") or "[" + obj["type"].upper() + "]" for obj in design["objects"])
            else:
                receipt["rendered_text"] = custom_receipt_text(receipt) if kind == "custom" else ""
            receipt["print_options"] = {k: conf[k] for k in
                ("feed_mm", "cut", "dry_run", "logo_enabled", "graphics_mode", "cut_mode", "print_area_dots", "print_margin_left")}
            global last_job_at
            ip = "nfc-owner" if nfc_owner else request_identity(self)
            conf["stats_category"] = ("calibration" if calibration else "meme" if studio else "receipt" if kind == "custom"
                                      else "custom_fine" if receipt.get("custom_fine") else "awoo")
            allowance = sum(paper_allowance(conf, state).values())
            logo = ROOT / "header_logo.png"
            if conf["logo_enabled"] and logo.is_file():
                try:
                    paper_dots += logo_bitmap(logo, min(receipt_layout.dimensions(conf)[1],conf["logo_width"])).height
                except (OSError, ValueError):
                    pass
            conf["paper_mm"] = round(paper_dots*25.4/graphics.DPI)+allowance
            batch = []
            batch_paper = {}

            def finalize(job_id, receipt):
                job_conf = conf
                if kind == "fine":
                    issued_at = dt.datetime.now().astimezone().isoformat(timespec="seconds")
                    wire = make_ticket(name, message, conf, details, ticket_id=job_id, issued_at=issued_at)
                    receipt.update(ticket_number=f"{job_id:05d}", issued_at=issued_at,
                                   rendered_text=wire.decode("cp850"))
                    job_conf = dict(conf, paper_mm=conf["paper_mm"] + round((wire.count(b"\n")+1)*30*25.4/graphics.DPI))
                else:
                    wire = raw
                if guest_code and len(batch) == copies-1:
                    challenge.rotate_display_code(secret)
                batch.append((job_id, wire, job_conf))
                batch_paper[job_id] = job_conf["paper_mm"]
                return kind == "fine"

            with lock:
                now = time.monotonic()
                guest_code = guest_access.code_required(self.conf) and not calibration and not nfc_owner and not pass_value
                if guest_code:
                    secret = challenge.get_key()
                    if not challenge.check_display_code(secret, entered):
                        return self.reply(403, {"code": "guest_code_invalid",
                                                "error": "Read the updated code on Print Pet"})
                if not nfc_owner:
                    recent = [t for t in history.get(ip, []) if now - t < 3600]
                    if len(recent)+copies > conf["max_jobs_per_hour_per_ip"]:
                        return self.reply(429, {"error": "Hourly limit reached"})
                    if now - last_job_at < conf["global_min_interval_seconds"]:
                        return self.reply(429, {"error": "Printer cooldown. Try again shortly."})
                if printer_recovery_required():
                    raise printer_status.PrinterError("recovery_required")
                capacity = min(conf["max_queue"], jobs.maxsize or conf["max_queue"])
                if jobs.qsize()+copies > capacity:
                    return self.reply(503, {"code": "queue_full", "error": "Printer queue full. Try again shortly."})
                ids = receipt_store.record_many(kind, receipt, copies, source_ip=ip, user_agent=self.headers.get("User-Agent", ""),
                                                token=pass_value if pass_value and not nfc_owner else None, finalize=finalize,
                                                queue_metadata=lambda ident: (conf["stats_category"], batch_paper[ident]))
                for entry in batch:
                    jobs.put_nowait(entry)
                if not nfc_owner:
                    history[ip] = recent + [now]*copies
                    last_job_at = now
                statistics["queued"] += copies
                dispatch.notify_all()
            if not nfc_owner:
                try:
                    for job_id in ids:
                        dns_jobs.put_nowait((job_id, ip))
                except queue.Full:
                    pass  # Printing must not be delayed by DNS.
            pet_report("nfc_print" if nfc_owner else "web_print")
            return self.reply(202, {"message": "Receipt queued!", "id": ids[0], "ids": ids, "queue": jobs.qsize(),
                                    "guest_code_used": guest_code})
        except print_pass.InvalidPass as exc:
            return self.reply(403, {"code": exc.code, "error": str(exc)})
        except printer_status.PrinterError as exc:
            return self.reply(503, {"code": exc.code, "error": str(exc)})
        except (ValueError, TypeError, OverflowError) as exc:
            LOG.info("Invalid request (%s)", type(exc).__name__)
            return self.reply(400, {"error": "Check the request fields and try again."})

def main():
    import argparse
    p = argparse.ArgumentParser()
    p.add_argument("--config", default=str(CONFIG_FILE))
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    conf = load_config(Path(args.config))
    if guest_access.code_required(conf):
        challenge.get_key(create=True)
        challenge.init_print_code()
    receipt_store.abandon_interrupted_jobs()
    public_counts.update(receipt_store.public_totals())
    printer.data["last_print"] = receipt_store.last_print(confirmed=True)
    printer.data["last_sent"] = receipt_store.last_print()
    Handler.config_path = Path(args.config)
    jobs.maxsize = conf["max_queue"]
    Handler.conf = conf
    threading.Thread(target=worker, daemon=True).start()
    threading.Thread(target=printer_poll, args=(conf,), daemon=True).start()
    for _ in range(2):
        threading.Thread(target=reverse_dns_worker, daemon=True).start()
    # Two independent listening sockets: the publicly reachable HTTP port NEVER
    # serves administrator APIs. An HTTPS reverse proxy talks only to localhost.
    class AdminHandler(Handler):
        admin_listener = True
    AdminHandler.conf = conf
    admin_server = ThreadingHTTPServer(("127.0.0.1", int(conf["admin_port"])), AdminHandler)
    threading.Thread(target=admin_server.serve_forever, daemon=True).start()
    server = ThreadingHTTPServer((conf["listen"], int(conf["port"])), Handler)
    LOG.info("Guest HTTP on %s:%s; HTTPS admin proxy upstream 127.0.0.1:%s", conf["listen"],conf["port"],conf["admin_port"])
    server.serve_forever()

if __name__ == "__main__":
    main()
