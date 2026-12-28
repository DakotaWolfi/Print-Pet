#!/bin/bash
# Add the phone line. Run with sudo. Safe to run again. Changes and restarts nothing else.
#   sudo bash install_phone.sh             install or update
#   sudo bash install_phone.sh --no-speech keypad menu only, small download
#   sudo bash install_phone.sh --remove    take it out again
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run: sudo bash install_phone.sh"; exit 1; }
APP=/home/jenna/print-pet/print_station
SPEECH=/home/jenna/.local/share/print-pet-phone
UNIT=fmi-print-phone.service
as_jenna() { runuser -u jenna -- env HOME=/home/jenna "$@"; }

if test "${1:-}" = --remove; then
  systemctl disable --now "$UNIT" 2>/dev/null || true
  rm -f "/etc/systemd/system/$UNIT" "$APP/.private/phone.json"
  rm -rf "$SPEECH"
  systemctl daemon-reload
  echo "The phone line is gone. Everything else runs as before."
  exit 0
fi

test -f "$APP/phone.py" || { echo "App missing at $APP"; exit 1; }
packages=()
command -v espeak-ng >/dev/null || packages+=(espeak-ng)
/usr/bin/python3 -c 'import ensurepip' 2>/dev/null || packages+=(python3-venv)
if test "${#packages[@]}" -gt 0; then
  apt-get install -y --no-install-recommends "${packages[@]}" ||
    { apt-get update && apt-get install -y --no-install-recommends "${packages[@]}"; }
fi

speech() {
  # An own environment: the station's Python packages stay untouched.
  test "$(df --output=avail -m /home/jenna | tail -n 1)" -gt 1500 || { echo "Less than 1.5 GB free."; return 1; }
  as_jenna mkdir -p "$SPEECH" || return 1
  as_jenna /usr/bin/python3 -m venv "$SPEECH/venv" || return 1
  as_jenna "$SPEECH/venv/bin/pip" install --quiet --no-cache-dir --only-binary :all: 'faster-whisper==1.2.1' || return 1
  if ! test -f "$SPEECH/model/model.bin"; then
    as_jenna rm -rf "$SPEECH/model.part"
    as_jenna "$SPEECH/venv/bin/python" -c \
      'import sys; from faster_whisper import download_model; download_model("base", output_dir=sys.argv[1])' "$SPEECH/model.part" || return 1
    as_jenna mv "$SPEECH/model.part" "$SPEECH/model" || return 1
  fi
}
if test "${1:-}" != --no-speech; then
  echo "Installing speech recognition, about 400 MB. This takes a few minutes."
  speech || echo "Speech recognition was not installed. The phone line works with the keypad menu."
fi

test -f "$APP/.private/phone.json" || as_jenna /usr/bin/python3 "$APP/phone.py" --setup
systemctl stop "$UNIT" 2>/dev/null || true
as_jenna /usr/bin/python3 "$APP/phone.py" --check || echo "Not everything works yet, see above."
install -m 0644 "$APP/$UNIT" "/etc/systemd/system/$UNIT"
systemctl daemon-reload
systemctl enable "$UNIT"
systemctl restart "$UNIT"
echo "Done. Status: systemctl status $UNIT"
