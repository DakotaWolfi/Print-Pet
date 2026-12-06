"""Guest-only destinations. NFC always uses the unadorned destination."""
import json
import subprocess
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


def authorize_url(url, field, value):
    if not url:
        return ""
    return urlsplit(url)._replace(fragment=urlencode({field: value}) if value else "").geturl()
