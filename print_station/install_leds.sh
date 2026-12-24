#!/bin/bash
# Enable the Print Pet LED strip on physical pin 26. Run once with sudo, then reboot.
set -euo pipefail
test "$(id -u)" = 0 || { echo "Run: sudo bash install_leds.sh"; exit 1; }
# LED_ROOT is only set by the installer test.
ROOT=${LED_ROOT:-}
APP=$ROOT/home/jenna/print-pet/print_station
BOOT=$ROOT/boot
ENV=$BOOT/orangepiEnv.txt
TREE=$ROOT/proc/device-tree
RELEASE=$ROOT/etc/orangepi-release
NAME=print-pet-leds
test -f "$APP/$NAME.dts" || { echo "App missing at $APP"; exit 1; }
test -f "$ENV" || { echo "$ENV not found. Is this Orange Pi OS?"; exit 1; }
# The Zero 3W device tree names itself after another board, so check the image and SoC.
{ grep -qa 'sun60iw2p1' "$TREE/compatible" && grep -qi 'zero *3 *w' "$RELEASE"; } ||
  { echo "This overlay is only for the Orange Pi Zero 3W (A733)."; exit 1; }
command -v fdtoverlay >/dev/null || apt-get install -y device-tree-compiler

setting() { sed -n "s/^$1=//p" "$ENV" | tail -n 1; }
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
dtc -@ -q -I dts -O dtb -o "$TMP/$NAME.dtbo" "$APP/$NAME.dts"

# U-Boot carries on after an overlay error with a damaged device tree. Apply the
# complete overlay list to the real one here, before changing any boot setting.
fdtfile=$(setting fdtfile)
prefix=$(setting overlay_prefix)
files=()
for overlay in $(setting overlays); do
  file="$BOOT/dtb/allwinner/overlay/${prefix:-sun60i-a733}-$overlay.dtbo"
  if test -f "$file"; then files+=("$file"); fi
done
for overlay in $(setting user_overlays); do
  file="$BOOT/overlay-user/$overlay.dtbo"
  if test "$overlay" != "$NAME" && test -f "$file"; then files+=("$file"); fi
done
fdtoverlay -i "$BOOT/dtb/${fdtfile:-allwinner/sun60i-a733-orangepi-zero3w.dtb}" -o "$TMP/check.dtb" \
  "${files[@]}" "$TMP/$NAME.dtbo" ||
  { echo "The overlay does not fit this image. Nothing was changed."; exit 1; }

mkdir -p "$BOOT/overlay-user"
install -m 0644 "$TMP/$NAME.dtbo" "$BOOT/overlay-user/$NAME.dtbo"
if ! setting user_overlays | grep -qw -- "$NAME"; then
  test -e "$ENV.before-leds" || cp "$ENV" "$ENV.before-leds"
  if grep -q '^user_overlays=' "$ENV"; then
    sed -i "/^user_overlays=/ s/\$/ $NAME/" "$ENV"
  else
    printf '\nuser_overlays=%s\n' "$NAME" >> "$ENV"
  fi
fi

runuser -u jenna -- /usr/bin/python3 - "$APP/config.json" <<'EOF'
import json, os, sys
path = sys.argv[1]
with open(path, encoding="utf-8") as source:
    conf = json.load(source)
conf.setdefault("leds", {})["enabled"] = True
temp = path + ".leds.tmp"
with open(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as target:
    json.dump(conf, target, indent=2)
    target.write("\n")
os.chmod(temp, os.stat(path).st_mode & 0o777)
os.replace(temp, path)
EOF

# The LED driver writes about seven kernel log lines per frame. Drop exactly those,
# or nonstop effects would fill the RAM disk behind /var/log. The journal cannot
# filter by text, so it leaves kernel messages to rsyslog (/var/log/kern.log).
if systemctl is-active --quiet rsyslog; then
  mkdir -p "$ROOT/etc/systemd/journald.conf.d"
  printf '%s\n' ':msg, contains, "sunxi:ledc_sunxi" stop' > "$ROOT/etc/rsyslog.d/00-print-pet-leds.conf"
  printf '%s\n' '[Journal]' 'ReadKMsg=no' > "$ROOT/etc/systemd/journald.conf.d/print-pet-leds.conf"
  chmod 0644 "$ROOT/etc/rsyslog.d/00-print-pet-leds.conf" "$ROOT/etc/systemd/journald.conf.d/print-pet-leds.conf"
  systemctl restart rsyslog systemd-journald
else
  echo "rsyslog is not running, so effects will stop moving after 20 seconds."
fi

install -m 0644 "$APP/fmi-print-leds.service" "$ROOT/etc/systemd/system/fmi-print-leds.service"
systemctl daemon-reload
systemctl enable fmi-print-leds.service
if compgen -G "$ROOT/sys/bus/platform/devices/*.ledc/light" >/dev/null; then
  systemctl restart fmi-print-leds.service
  echo "Done. The LED strip is running."
else
  echo "Done. Restart the Pi to switch the LED strip on (sudo reboot)."
fi
