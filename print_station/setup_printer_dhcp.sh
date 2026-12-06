#!/usr/bin/env bash
# Request a dedicated wired interface explicitly before applying changes.
set -euo pipefail

iface=
apply=false
while (($#)); do
  case "$1" in
    --interface) iface="${2:?Supply an Ethernet interface after --interface}"; shift 2 ;;
    --apply) apply=true; shift ;;
    --dry-run) apply=false; shift ;;
    --help) echo "Usage: $0 [--interface NAME] [--dry-run | --apply]"; exit ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

# The optional sysfs override allows dry-run checks with synthetic adapters.
net_dir=/sys/class/net
if ! $apply; then
  net_dir="${FMI_PRINTER_SYSFS:-$net_dir}"
fi
adapters=()
for link in "$net_dir"/*; do
  [[ -f "$link/type" && $(<"$link/type") == 1 && -e "$link/device" ]] || continue
  [[ ! -e "$link/wireless" && ! -e "$link/phy80211" ]] || continue
  adapters+=("${link##*/}")
done
if (("${#adapters[@]}" == 0)); then
  echo "No physical Ethernet adapters found" >&2
  exit 1
fi
if [[ -z "$iface" ]]; then
  printf 'Wired Ethernet adapters:\n'
  for adapter in "${adapters[@]}"; do
    printf '  %s  %s\n' "$adapter" "$(<"$net_dir/$adapter/address")"
  done
  if $apply; then
    echo "--apply requires --interface NAME" >&2
    exit 2
  fi
  if (("${#adapters[@]}" != 1)); then
    echo "Choose the dedicated device with --interface NAME"
    exit 0
  fi
  iface="${adapters[0]}"
fi
found=false
for adapter in "${adapters[@]}"; do
  if [[ "$adapter" == "$iface" ]]; then found=true; fi
done
if ! $found; then echo "Unavailable wired Ethernet interface: $iface" >&2; exit 2; fi
mac=$(<"$net_dir/$iface/address")
printf 'Dedicated printer adapter: %s (%s)\n' "$iface" "$mac"
printf 'Static 10.88.77.1/24; Epson f8:25:51:79:eb:5f reserved at 10.88.77.30.\n'
printf 'DHCP on this interface only. No DNS, default gateway, forwarding or NAT changes.\n'
if ! $apply; then exit 0; fi
[[ "$EUID" -eq 0 ]] || { echo "Use sudo" >&2; exit 1; }
for utility in ip nmcli dnsmasq systemctl; do
  command -v "$utility" >/dev/null || { echo "Install $utility first" >&2; exit 1; }
done
if [[ "$(nmcli -g GENERAL.TYPE device show "$iface")" != ethernet ]]; then
  echo "NetworkManager does not recognize $iface as Ethernet" >&2
  exit 1
fi
if ip -j -4 route show default | python3 -c 'import json,sys; sys.exit(not any(x.get("dev")==sys.argv[1] for x in json.load(sys.stdin)))' "$iface"; then
  echo "Selected adapter currently carries a default route. Choose a dedicated adapter." >&2
  exit 1
fi

umask 077
backup=$(mktemp -d /var/backups/fmi-printer-lan.XXXXXXXX)
for path in /etc/NetworkManager/system-connections /etc/dnsmasq.d/fmi-printer-lan.conf \
            /etc/systemd/system/dnsmasq.service.d/fmi-printer-lan.conf; do
  if [[ -e "$path" ]]; then cp -a --parents "$path" "$backup"; fi
done
nmcli -g GENERAL.CONNECTION device show "$iface" > "$backup/previous-connection"
printf '%s\n' "$iface" > "$backup/interface"
printf 'Previous configuration saved in %s\n' "$backup"
trap 'echo "Network setup failed. Restore the previous configuration from $backup as described in the deployment guide." >&2' ERR
mkdir -p /etc/dnsmasq.d
target=/etc/dnsmasq.d/fmi-printer-lan.conf
temp=$(mktemp /etc/dnsmasq.d/.fmi-printer-lan.XXXXXXXX)
trap 'rm -f "$temp"' EXIT
cat >"$temp" <<EOF
port=0
interface=$iface
bind-dynamic
dhcp-range=10.88.77.20,10.88.77.40,255.255.255.0,12h
dhcp-host=f8:25:51:79:eb:5f,10.88.77.30,infinite
dhcp-authoritative
dhcp-option=option:router
dhcp-option=option:dns-server
log-dhcp
EOF
dnsmasq --test --conf-file="$temp"
profile="FMI Printer LAN $iface"
if ! nmcli -g connection.id connection show "$profile" >/dev/null 2>&1; then
  nmcli connection add type ethernet ifname "$iface" con-name "$profile" connection.autoconnect no
  printf '%s\n' "$profile" > "$backup/created-profile"
fi
nmcli connection modify "$profile" \
  connection.interface-name "$iface" 802-3-ethernet.mac-address "$mac" \
  connection.autoconnect yes connection.autoconnect-priority 100 \
  ipv4.method manual ipv4.addresses 10.88.77.1/24 ipv4.gateway "" ipv4.dns "" \
  ipv4.never-default yes ipv4.link-local disabled ipv6.method disabled
nmcli connection up "$profile" ifname "$iface"
ip -o -4 addr show dev "$iface" | grep -q '10\.88\.77\.1/24'
chmod 644 "$temp"
mv -f "$temp" "$target"
dnsmasq --test
systemctl disable --now fmi-printer-lan.service 2>/dev/null || true
rm -f /etc/systemd/system/dnsmasq.service.d/fmi-printer-lan.conf
systemctl daemon-reload
systemctl enable dnsmasq.service
systemctl restart dnsmasq.service
printf 'Check the Epson lease after reconnecting the printer. Use %s in Admin Settings if needed.\n' "$iface"
