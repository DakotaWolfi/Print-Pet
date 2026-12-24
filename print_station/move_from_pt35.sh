#!/bin/bash
# Switch a station from the old checkout (~/pt35) to this repository (~/print-pet).
# Copies settings, history and keys, points the services here and checks that the
# station answers. Otherwise it goes back. The old folder is never changed.
# Usage: sudo bash move_from_pt35.sh
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run: sudo bash move_from_pt35.sh"; exit 1; }
# MOVE_ROOT and MOVE_WAIT are only set by the test.
ROOT=${MOVE_ROOT:-}
OLD=$ROOT/home/jenna/pt35/print_station
NEW=$ROOT/home/jenna/print-pet/print_station
UNITS=$ROOT/etc/systemd/system
SAVED=$ROOT/var/backups/print-pet-move
test -f "$OLD/config.json" || { echo "No station at $OLD"; exit 1; }
test -f "$NEW/app.py" || { echo "No checkout at $NEW"; exit 1; }
if ! grep -qs /home/jenna/pt35/ "$UNITS/fmi-print-station.service"; then
  echo "The station service does not use ~/pt35 (already moved?). Nothing was changed."
  exit 1
fi

waiting=$(python3 - "$OLD/print_history.sqlite3" <<'PY'
import os, sqlite3, sys
if not os.path.exists(sys.argv[1]):
    print(0)
else:
    db = sqlite3.connect(sys.argv[1], timeout=10)
    print(db.execute("SELECT count(*) FROM receipts WHERE state='queued'").fetchone()[0])
PY
)
test "$waiting" = 0 || { echo "$waiting receipt(s) still waiting or printing. Try again afterwards."; exit 1; }

running=()
for unit in fmi-print-update.timer fmi-print-restart.path fmi-print-friend.service fmi-print-nfc.service \
            fmi-print-leds.service fmi-print-display.service fmi-print-station.service; do
  if systemctl is-active --quiet "$unit"; then running=("$unit" "${running[@]}"); fi
done

go_back() {
  trap - ERR
  echo "Something went wrong. Going back to the old folder."
  for unit in "${running[@]}"; do systemctl stop "$unit" || true; done
  cp -a "$SAVED"/*.service "$UNITS/" || true
  systemctl daemon-reload || true
  for unit in "${running[@]}"; do systemctl start "$unit" || true; done
  echo "The station runs from ~/pt35 as before."
  exit 1
}

changed=$(grep -l /home/jenna/pt35 "$UNITS"/fmi-print-*.service)
mkdir -p "$SAVED"
for file in $changed; do cp -a "$file" "$SAVED/"; done
trap go_back ERR
for unit in "${running[@]}"; do systemctl stop "$unit"; done

for name in config.json config.before-image-fix.json config.before-https.json header_logo.png .private .venv; do
  if test -e "$OLD/$name"; then
    rm -rf "${NEW:?}/$name"
    cp -a "$OLD/$name" "$NEW/$name"
  fi
done
rm -f "$NEW"/print_history*
for file in "$OLD"/print_history*; do
  if test -e "$file"; then cp -a "$file" "$NEW/"; fi
done
if test -d "$OLD/assets/wolves"; then
  mkdir -p "$NEW/assets"
  cp -a "$OLD/assets/wolves" "$NEW/assets/"
  chown --reference="$OLD/assets" "$NEW/assets"
fi
if test -d "$NEW/.venv"; then
  { grep -rlI --exclude-dir=lib --exclude-dir=preview --exclude-dir=heif /home/jenna/pt35 "$NEW/.venv" || true; } |
    while read -r file; do sed -i 's#/home/jenna/pt35#/home/jenna/print-pet#g' "$file"; done
fi
for file in $changed; do sed -i 's#/home/jenna/pt35#/home/jenna/print-pet#g' "$file"; done
systemctl daemon-reload
for unit in "${running[@]}"; do systemctl start "$unit"; done

echo "Waiting for the station..."
answers=no
for _ in $(seq 20); do
  sleep "${MOVE_WAIT:-2}"
  if curl -fsS -o /dev/null --max-time 5 http://127.0.0.1:8767/; then answers=yes; break; fi
done
test "$answers" = yes
sleep "${MOVE_WAIT:-12}"      # a service that fails at once would be restarting by now
for unit in "${running[@]}"; do
  systemctl is-active --quiet "$unit" || { echo "$unit does not run"; false; }
done
trap - ERR
echo "OK: the Print Pet runs from ~/print-pet. Running: ${running[*]}"
echo "The old folder ~/pt35 is unchanged, the old service files are in $SAVED."
