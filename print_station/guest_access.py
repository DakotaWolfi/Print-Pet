"""Guest-only destinations. NFC always uses the unadorned destination."""
import ipaddress
import json
import subprocess
import time
from urllib.parse import urlencode, urlsplit


def guest_url(conf):
    configured = conf.get("nfc_url")
    if configured:
        url = urlsplit(configured)
        if url.scheme in ("http", "https") and url.hostname and not (url.username or url.password):
            return url._replace(fragment="", path=url.path or "/").geturl()
        return ""
    try:
        data = subprocess.check_output(["ip", "-j", "-4", "addr", "show", "dev", "wlan0"], text=True, timeout=2, stderr=subprocess.DEVNULL)
        for iface in json.loads(data):
            for addr in iface.get("addr_info", []):
                if addr.get("family") == "inet" and addr.get("local"):
                    return f"http://{addr['local']}:{int(conf.get('port', 8767))}/"
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return ""


_network = {"until": 0.0, "value": None}


def wifi_network():
    """The network of the station's Wi-Fi, asked again every 20 seconds. None without Wi-Fi."""
    if time.monotonic() >= _network["until"]:
        value = None
        try:
            data = subprocess.check_output(["ip", "-j", "-4", "addr", "show", "dev", "wlan0"], text=True, timeout=2, stderr=subprocess.DEVNULL)
            for iface in json.loads(data):
                for addr in iface.get("addr_info", []):
                    if addr.get("family") == "inet" and addr.get("local") and 8 <= int(addr["prefixlen"]) <= 32:
                        value = ipaddress.ip_network(f"{addr['local']}/{addr['prefixlen']}", strict=False)
        except (OSError, ValueError, KeyError, subprocess.SubprocessError):
            pass
        _network.update(until=time.monotonic() + 20, value=value)
    return _network["value"]


def is_event_guest(address, conf):
    """Somebody on the same Wi-Fi network, while the owner has the guest switch on.

    A big event spreads one Wi-Fi over many networks. event_networks names the whole range;
    it counts only while the station itself is in it, so it opens nothing anywhere else."""
    if not conf.get("event_guests"):
        return False
    try:
        address, network = ipaddress.ip_address(address), wifi_network()
        if network is None:
            return False
        ranges = [ipaddress.ip_network(entry) for entry in conf.get("event_networks", [])]
        return address in network or any(
            address in wide and network.version == wide.version and network.subnet_of(wide) for wide in ranges)
    except (ValueError, TypeError):
        return False


def code_required(conf):
    """With the guest switch on everybody needs the code from the display: many events
    hand out the same private addresses that count as home here."""
    return bool(conf.get("challenge_enabled") or conf.get("event_guests"))


def authorize_url(url, field, value):
    if not url:
        return ""
    return urlsplit(url)._replace(fragment=urlencode({field: value}) if value else "").geturl()
