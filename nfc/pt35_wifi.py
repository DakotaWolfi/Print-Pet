"""What the PT35's own Wi-Fi sees and knows, so the Setup page needs little typing and no tag."""
import re

import station_setup


def networks():
    """[[name, signal, kind]], strongest first."""
    try:
        return station_setup.scan(wifi=None, limit=20)
    except (OSError, RuntimeError):
        # Searching again so soon may be refused; the last result is still good.
        return station_setup.scan(wifi=None, limit=20, rescan="no")


def saved(ssid, kind):
    """User, password and server this PT35 has stored for a network, as far as it may read them."""
    fields = {"password": {"password": "802-11-wireless-security.psk"},
              "enterprise": {"user": "802-1x.identity", "password": "802-1x.password",
                             "server": "802-1x.altsubject-matches"}}.get(kind, {})
    run, known = station_setup.run, {}
    for line in run("nmcli", "-t", "-f", "NAME,TYPE", "connection", "show").splitlines() if fields else []:
        name, category = station_setup.split(line)[:2]
        if category != "802-11-wireless":
            continue
        def read(field):
            return run("nmcli", "-s", "-e", "no", "-g", field, "connection", "show", "id", name).rstrip("\r\n")
        try:
            if read("802-11-wireless.ssid") != ssid:
                continue
            for wanted, field in fields.items():
                value = read(field)
                if wanted == "server":
                    match = re.search(r"DNS:([A-Za-z0-9.-]+)", value)
                    value = match[1] if match else ""
                if value:
                    known[wanted] = value
        except (OSError, RuntimeError):
            continue
        if known.get("password"):
            break
    return known
