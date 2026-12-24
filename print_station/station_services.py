"""Fixed systemd operations authorized by the optional, scoped polkit rule."""
import subprocess
from pathlib import Path

SYSTEMCTL = "/usr/bin/systemctl"
POLICY = Path("/etc/polkit-1/rules.d/49-fmi-print-restart.rules")
SERVICES = {
    "station": "fmi-print-station.service",
    "display": "fmi-print-display.service",
    "nfc": "fmi-print-nfc.service",
}


def policy_installed():
    """The rules directory is usually closed to the station user. When the rule
    cannot be seen, let systemd and polkit decide instead of failing here."""
    try:
        return POLICY.is_file()
    except PermissionError:
        return True


def health():
    info = {}
    for key, unit in SERVICES.items():
        try:
            result = subprocess.run(
                [SYSTEMCTL, "show", "--no-pager", "--property=LoadState,ActiveState,SubState,InvocationID", unit],
                capture_output=True, timeout=2, check=True, text=True,
            )
            fields = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
            info[key] = {key: fields.get(key, "") for key in ("LoadState", "ActiveState", "SubState", "InvocationID")}
        except (OSError, subprocess.SubprocessError):
            info[key] = {"ActiveState": "unavailable"}
    return {"services": info, "restart_configured": policy_installed()}


def units_for(target):
    if target == "all":
        return [SERVICES[key] for key in ("display", "nfc", "station")]
    if not isinstance(target, str) or target not in SERVICES:
        raise ValueError("Unknown Print Pet service.")
    return [SERVICES[target]]


def restart(target):
    units = units_for(target)
    if not policy_installed():
        raise RuntimeError("Service restart authorization is not installed. See the station deployment guide.")
    try:
        subprocess.run([SYSTEMCTL, "--no-ask-password", "--no-block", "restart", *units],
                       capture_output=True, timeout=5, check=True, text=True)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError("systemd did not return an outcome. Refresh service health before trying again.") from exc
    except (OSError, subprocess.CalledProcessError) as exc:
        raise RuntimeError("systemd rejected the restart. Check the service, local authorization and journal.") from exc
