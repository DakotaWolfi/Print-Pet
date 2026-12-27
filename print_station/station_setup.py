"""What the PT35 may set up on the station over NFC: Wi-Fi and the clock.

Runs inside mailbox_host.py as root. Slow work happens in a thread, so NFC keeps answering
and printing never waits. The printer's own network cable is not touched.
"""
import json
import logging
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

LOG = logging.getLogger("fmi.setup")
PROFILES = Path("/etc/NetworkManager/system-connections")
CADDYFILE = Path("/etc/caddy/Caddyfile")
WIFI = "wlan0"
PREFIX = "printpet-"            # profiles made here; all others are never changed
CONNECT_SECONDS = 45
ADDRESS_LOCK = threading.Lock()
KINDS = ("open", "password", "enterprise")


def run(*command, timeout=10):
    """Every failure is a RuntimeError or OSError, so nothing here can stop the NFC service."""
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=timeout,
                                env={**os.environ, "LC_ALL": "C.UTF-8"})
    except subprocess.TimeoutExpired:
        raise RuntimeError(command[0] + " timeout") from None
    if result.returncode:
        lines = (result.stderr or result.stdout).strip().splitlines()
        raise RuntimeError(lines[0][:110] if lines else command[0] + " failed")
    return result.stdout


def split(line):
    """One line of nmcli -t: fields separated by ":", which is escaped inside a field."""
    fields = [""]
    characters = iter(line)
    for character in characters:
        if character == ":":
            fields.append("")
        else:
            fields[-1] += next(characters, "") if character == "\\" else character
    return fields


def escape(value):
    """A string for a NetworkManager key file."""
    return value.replace("\\", "\\\\").replace(" ", "\\s")


def text(value, name, low, high):
    if not isinstance(value, str) or not low <= len(value.encode("utf-8")) <= high or any(ord(c) < 32 or ord(c) == 127 for c in value):
        raise ValueError(f"{name} must have {low} to {high} characters")
    return value


def profile(request, ident, owe=False):
    """Contents of a key file. The password goes only in there, never on a command line.

    owe: for an open network, ask for Enhanced Open (encrypted, still without a password)."""
    ssid = text(request.get("ssid"), "Wi-Fi name", 1, 32)
    kind = request.get("kind")
    if kind not in KINDS:
        raise ValueError("Unknown kind of Wi-Fi")
    lines = ["[connection]", f"id={ident}", f"uuid={uuid.uuid4()}", "type=wifi", f"interface-name={WIFI}",
             "autoconnect-priority=10", "", "[wifi]", "mode=infrastructure",
             "ssid=" + "".join(f"{byte};" for byte in ssid.encode("utf-8")), "hidden=true"]
    if kind == "open" and owe:
        lines += ["", "[wifi-security]", "key-mgmt=owe", "pmf=3"]
    if kind == "password":
        secret = text(request.get("password"), "Password", 8, 63)
        lines += ["", "[wifi-security]", "key-mgmt=wpa-psk", "psk=" + escape(secret)]
    if kind == "enterprise":
        # As on the congress: EAP-TTLS with PAP. The certificate check keeps the password
        # away from somebody else's access point with the same name.
        server = text(request.get("server"), "Server name", 4, 100)
        if not re.fullmatch(r"[A-Za-z0-9.-]+", server):
            raise ValueError("Server name looks like radius.example.org")
        lines += ["", "[wifi-security]", "key-mgmt=wpa-eap", "", "[802-1x]", "eap=ttls;", "phase2-auth=pap",
                  "identity=" + escape(text(request.get("user"), "User", 1, 100)),
                  "password=" + escape(text(request.get("password"), "Password", 1, 100)),
                  f"altsubject-matches=DNS:{server};", "ca-cert=/etc/ssl/certs/ca-certificates.crt"]
    return "\n".join([*lines, "", "[ipv4]", "method=auto", "", "[ipv6]", "method=auto", ""])


def address():
    for link in json.loads(run("ip", "-j", "-4", "addr", "show", "dev", WIFI)):
        for entry in link.get("addr_info", []):
            if entry.get("family") == "inet" and entry.get("local"):
                return entry["local"]
    return ""


def active():
    """(profile, name of the network) in use right now, both "" without Wi-Fi."""
    for line in run("nmcli", "-t", "-f", "NAME,DEVICE", "connection", "show", "--active").splitlines():
        name, device = split(line)[:2]
        if device == WIFI:
            return name, run("nmcli", "-e", "no", "-g", "802-11-wireless.ssid", "connection", "show", "id", name).strip()
    return "", ""


def scan(wifi=WIFI, limit=8, rescan="yes"):
    best = {}
    for line in run("nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list",
                    *(["ifname", wifi] if wifi else []), "--rescan", rescan, timeout=30).splitlines():
        ssid, signal, security = (split(line) + ["", "", ""])[:3]
        if ssid and int(signal or 0) > best.get(ssid, (0, ""))[0]:
            kind = "enterprise" if "802.1X" in security else "password" if re.search("W[EP][PA]", security) else "open"
            best[ssid] = int(signal), kind
    found = sorted(best.items(), key=lambda item: -item[1][0])[:limit]
    return [[ssid, signal, kind] for ssid, (signal, kind) in found]


def attempt(request, profiles, owe):
    """Make a profile and connect with it. Returns its name, or removes it again and raises."""
    ident = PREFIX + uuid.uuid4().hex[:8]
    contents = profile(request, ident, owe)
    path = profiles / (ident + ".nmconnection")
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        out.write(contents)
    try:
        run("nmcli", "connection", "load", str(path))
        run("nmcli", "--wait", str(CONNECT_SECONDS), "connection", "up", "id", ident, timeout=CONNECT_SECONDS + 10)
        if not address():
            raise RuntimeError("Connected, but got no address")
    except (OSError, RuntimeError):
        try:
            run("nmcli", "connection", "delete", "id", ident)
        except (OSError, RuntimeError):
            path.unlink(missing_ok=True)
        raise
    return ident


def log_sight(ssid):
    """The PT35 searches with its own radio. Note what the station's radio sees of the network."""
    try:
        lines = run("nmcli", "-t", "-f", "SSID,CHAN,SIGNAL,SECURITY", "device", "wifi", "list",
                    "ifname", WIFI, "--rescan", "no", timeout=30).splitlines()
        seen = [" ".join(split(line)[1:]) for line in lines if split(line)[0] == ssid]
        LOG.warning("Seen by the station (channel, signal, security): %s", "; ".join(seen[:5]) or "nothing")
    except (OSError, RuntimeError) as exc:
        LOG.warning("Could not look for the network: %s", exc)


def failure(errors, kind):
    """What to tell the owner. A network that was found says more than one that was not."""
    found = [error for error in errors if "could not be found" not in error]
    if not found:
        return "the station does not find this network"
    if re.search("secret|timeout|activation failed", found[-1], re.I):
        return "no answer from the network" if kind == "open" else "wrong password or not in range"
    return found[-1]


def connect(request, profiles=None):
    """Try the new Wi-Fi. If it does not work, remove it and return to the previous one.

    A network without a password may be Enhanced Open (OWE), which a plain open profile
    never finds, or really open. The name does not tell, so the encrypted one goes first."""
    profiles = profiles or PROFILES
    previous, _ = active()
    ident, errors = "", []
    for owe in (True, False) if request.get("kind") == "open" else (False,):
        try:
            ident = attempt(request, profiles, owe)
            break
        except (OSError, RuntimeError) as exc:
            LOG.warning("New Wi-Fi failed%s: %s", " with OWE" if owe else "", exc)
            errors.append(str(exc))
    if not ident:
        log_sight(request["ssid"])
        back = ""
        if previous:
            try:
                run("nmcli", "--wait", "30", "connection", "up", "id", previous, timeout=40)
                back = " Back on the previous Wi-Fi."
            except (OSError, RuntimeError):
                back = " The previous Wi-Fi is not here either."
        raise RuntimeError(f"Could not connect: {failure(errors, request.get('kind'))}.{back}")
    # Older profiles made here for the same network would only compete with this one.
    ssid = request["ssid"]
    for line in run("nmcli", "-t", "-f", "NAME,TYPE", "connection", "show").splitlines():
        name = split(line)[0]
        if name.startswith(PREFIX) and name != ident:
            try:
                if run("nmcli", "-e", "no", "-g", "802-11-wireless.ssid", "connection", "show", "id", name).strip() == ssid:
                    run("nmcli", "connection", "delete", "id", name)
            except (OSError, RuntimeError):
                LOG.warning("Could not remove the older profile %s", name)
    LOG.info("Connected to a new Wi-Fi")


def set_clock(at):
    """This Pi has no battery clock. Without network it starts in the past."""
    if not isinstance(at, int) or at < time.time() + 30 or at > 4102444800:
        return False
    if run("timedatectl", "show", "-p", "NTPSynchronized", "--value").strip() == "yes":
        return False
    time.clock_settime(time.CLOCK_REALTIME, at)
    LOG.info("Clock set from the PT35")
    return True


def follow_address(caddyfile=None):
    """The HTTPS admin page is bound to the station's address. Keep it on the current one.

    Only touches a site called "https://<IPv4>", as made for this station."""
    with ADDRESS_LOCK:
        return _follow_address(caddyfile or CADDYFILE)


def _follow_address(caddyfile):
    ip = address()
    old = caddyfile.read_text(encoding="utf-8")
    new = re.sub(r"(?m)^https://\d+\.\d+\.\d+\.\d+(?=\s*\{)", "https://" + ip, old, count=1)
    if not ip or new == old:
        return False
    backup = caddyfile.with_name(caddyfile.name + ".before-nfc-setup")
    if not backup.exists():
        backup.write_text(old, encoding="utf-8")
    caddyfile.write_text(new, encoding="utf-8")         # in place: keeps owner and mode
    try:
        run("systemctl", "reload", "caddy", timeout=20)
    except (OSError, RuntimeError):
        caddyfile.write_text(old, encoding="utf-8")
        raise
    LOG.info("Admin page moved to https://%s", ip)
    return True


class Setup:
    """Runs the owner's requests. One slow job at a time."""

    def __init__(self, guests=None):
        """guests(on) sets the web app's guest switch, guests(None) reads it."""
        self.guests = guests or (lambda on: False)
        self.job = {"name": "", "state": "idle"}
        self.networks = []
        self.lock = threading.Lock()

    def start(self, name, work):
        with self.lock:
            if self.job["state"] == "running":
                raise RuntimeError("Still busy with: " + self.job["name"])
            self.job = {"name": name, "state": "running"}

        def body():
            try:
                work()
                result = {"name": name, "state": "done"}
            except Exception as exc:        # the thread must always leave a result
                LOG.warning("%s: %s", name, exc)
                result = {"name": name, "state": "failed", "why": str(exc)[:140]}
            self.job = result
        threading.Thread(target=body, name=name, daemon=True).start()
        return {"job": self.job}

    def join(self, request):
        connect(request)
        try:
            follow_address()
        except (OSError, RuntimeError) as exc:
            LOG.warning("Admin page keeps its old address: %s", exc)

    def scan(self):
        self.networks = scan()

    def __call__(self, request):
        command = request.get("do")
        if "at" in request:
            try:
                set_clock(request["at"])
            except (OSError, RuntimeError) as exc:
                LOG.warning("Could not set the clock: %s", exc)
        if command == "job":
            return {"job": self.job}
        if command == "info":
            _, ssid = active()
            return {"ssid": ssid, "ip": address(), "guests": self.guests(None), "job": self.job}
        if command == "guests":
            if type(request.get("on")) is not bool:
                raise ValueError("Guest switch must be on or off")
            return {"guests": self.guests(request["on"])}
        if command == "scan":
            return self.start("scan", self.scan)
        if command == "networks":
            return {"networks": self.networks}
        if command == "wifi":
            profile(request, "check")       # complain about typing errors at once
            return self.start("wifi", lambda: self.join(request))
        raise ValueError("Unknown setup request")


def keep_address(stop=None):
    """Also after a new DHCP address or a restart somewhere else."""
    while not (stop and stop.is_set()):
        try:
            if CADDYFILE.exists():
                follow_address()
        except (OSError, RuntimeError, ValueError) as exc:
            LOG.warning("Admin page address: %s", exc)
        time.sleep(60)
