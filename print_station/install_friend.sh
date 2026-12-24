#!/bin/bash
# Let the Print Pet notice the Collar Pet over Bluetooth. Run with sudo. Safe to run again.
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run: sudo bash install_friend.sh"; exit 1; }
APP=/home/jenna/print-pet/print_station
test -f "$APP/friend.py" || { echo "App missing at $APP"; exit 1; }
/usr/bin/python3 -c 'import bleak, dbus_fast' 2>/dev/null || apt-get install -y python3-bleak python3-dbus-fast
/usr/bin/python3 -c 'import bleak, dbus_fast'
systemctl enable --now bluetooth.service
command -v rfkill >/dev/null && rfkill unblock bluetooth || true
timeout 10 bluetoothctl power on || true
if ! timeout 10 bluetoothctl show | grep -q 'Powered: yes'; then
  echo "Bluetooth does not switch on. Nothing was installed, the station works as before."
  exit 1
fi
install -m 0644 "$APP/fmi-print-friend.service" /etc/systemd/system/fmi-print-friend.service
systemctl daemon-reload
systemctl enable fmi-print-friend.service
systemctl restart fmi-print-friend.service
# The strip and the display learn the new state. The print station itself is not restarted.
for unit in fmi-print-leds.service fmi-print-display.service; do
  if systemctl is-active --quiet "$unit"; then systemctl restart "$unit"; fi
done
sleep 8
systemctl --no-pager --lines=5 status fmi-print-friend.service || true
