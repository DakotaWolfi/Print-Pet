# FMI Print Pet — Creative Receipts

For the current two-editor workflow and per-pass controls, see [Creative Freedom](CREATIVE_FREEDOM.md).

## Release notes

- The Custom Receipt editor can crop, rotate, flip, adjust and dither photos. It supports text formatting, two-column pairs, frames, dividers, QR Code, Code 128, DataMatrix, EAN-13 and Aztec.
- Epson buffered raster graphics are the default. Legacy raster remains an administrator setting for compatibility.
- The HTTPS administrator page shows printer diagnostics, feed and cut modes, and individually revocable print passes. A new pass defaults to three jobs and ten minutes.
- Guests can scan the e-paper display to fill the one-use code. The NFC guest link stays stable. Paired PT35 owner printing continues to use its encrypted pairing and authenticated mailbox.
- The Ethernet setup tool supports adapter replacement with an explicit selection, dry run and backup.

## Target station

| Component | Target |
| --- | --- |
| Compute | Orange Pi Zero 3W, Allwinner A733, 6 GB RAM, Orange Pi OS Trixie, Linux 6.6.98-sun60iw2 |
| Printer | Epson TM-T88VI Gen 6, ESC/POS TCP port 9100, 80 mm roll, Standard column mode |
| Printer Ethernet | Realtek RTL8153B `0bda:8153`, current interface `enx00e04c1f0e50` |
| Printer LAN | Pi `10.88.77.1/24`, Epson `10.88.77.30`, Epson MAC `f8:25:51:79:eb:5f` |
| Guest access | HTTP port 8767 on the station, 250 × 122 e-paper QR, ST25DV16K guest URL |
| Admin access | Caddy HTTPS with upstream `127.0.0.1:8768` |

Epson documents up to 512 printable dots at 180 dpi, about 72 mm on the 80 mm roll. The printer has physical margins. Use a 480-dot print area in 48-column mode, or 360 dots with the supported 58 mm configuration. The settings control receipt layout, independent of the printer’s physical paper configuration. [Epson technical reference guide](https://download4.epson.biz/sec_pubs/bs/pdf/TM-T88VI_trg_en_revN.pdf#page=117)

## Custom receipts

Add an element, then open **Layout and style** to adjust alignment and spacing. Text supports 1×–3× scaling, emphasis, underline, inverse print, native character rotation and two-column label/value pairs. Keep both columns short enough for one line. Frames, horizontal and vertical lines, and decorative separators use bounded monochrome raster graphics in Standard mode.

Choose an image file to open **Edit image**. Use **Crop and position** to place the crop edges and zoom anchor. The controls rotate in quarter turns, flip each axis and adjust brightness, contrast, gamma, inversion, threshold and dithering. **Fit within configured width** preserves small artwork at native size. **Fit to configured width** scales proportionally. **Fill and crop** fills a rectangle with the chosen height. **Maximum printable width** uses the configured print area after the left margin. The 1024-dot image-height limit can still constrain a tall portrait. Use **Apply image** after the preview updates. Undo, redo, reset and cancel operate within the open editor.

The browser keeps the original file while editing that receipt. Templates, exports and history retain the processed PNG only. Reopening a template or a historical job uses the saved PNG as the editable source. Saved images wider than the current setting fit proportionally on reprint. The same server-side encoder handles images from the web designer, the logo and the PT35 NFC mailbox.

For QR Code, Code 128, DataMatrix, EAN-13 or Aztec, choose module size and alignment. QR and Aztec also expose error correction. Code 128 and EAN-13 support text beneath the bars. Barcode data is printable ASCII. EAN-13 accepts 12 digits or 13 with a valid check digit. Longer data needs smaller modules or a wider layout. The Epson encodes the native symbol, reserves the required blank borders and uses its own fonts. Its symbol layout and exact text wrapping can differ from the browser preview.

Modern mode stores raster strips with `GS ( L` or `GS 8 L` function 112, then prints each strip with function 50. The 32-bit framing covers the largest 512 × 1024 transfer. Legacy mode sends `GS v 0`. Both modes filter embedded real-time prefixes in pixel data and preserve the printer recovery lock if a transfer is interrupted. Choose the mode before submitting a new job. [Epson TM-T88VI command reference](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/tmt88vi.html)

### Paper feed and cutting

| Cut mode | Operation |
| --- | --- |
| No automatic cut | Feed the configured amount and leave the receipt attached |
| Normal partial cut | Feed the configured amount, then issue a partial cut |
| Feed and partial cut | Feed to the cutting position with the configured extra feed, then cut |
| Paper-saving partial cut | Feed to the cutting position with zero extra feed, then cut |

Post-receipt feed uses 180 dpi and is limited to 200 mm. The Epson’s cutter determines the physical attachment point. Save administrative width, feed and graphics settings before printing a test receipt.

## Guest authorization and diagnostics

When the challenge is enabled, the e-paper QR contains the same six-digit code printed beside it, in a fragment such as `#code=123456`. Scanning fills the code field across AWOO Fine, Custom Fine and Custom Receipt. The browser removes the credential from the visible URL after reading it. An accepted job using the guest code rotates it and the display prioritizes replacing the entire frame. During the refresh, the old digits may still be visible for a few seconds. Wait for the updated code if the old one has just been used. With the challenge disabled, the QR carries the ordinary guest address. Keep the URL short enough for two pixels per module on the display.

NFC opens the ordinary guest page. The service checks the tag on startup and when the configured guest destination changes. It writes only if the saved NDEF URL differs. Print-code rotation and pass issuance leave the NDEF message alone. A paired PT35's owner jobs use the existing authenticated local mailbox.

An administrator can issue or revoke passes in **Settings → Temporary print passes**. Each issuance selects its own allowance and optional time limit. A pass is valid until its configured expiry, final accepted job or revocation. Its case-sensitive token and shareable QR are shown at issuance. The overview displays recent pass records without tokens. Existing passes keep their own limits after changing the defaults. An explicitly supplied pass is validated and charged even when the guest challenge is disabled. With the challenge off, visitors may also submit as ordinary guests with an empty pass field. Acceptance consumes one use in the same transaction that creates the receipt record. Input, rate-limit, queue and preflight rejections preserve the allowance. Accepted jobs keep their debit after an ambiguous printer failure or service restart. Obsolete 10-character passes are invalid on this release.

**Printer diagnostics** shows the detected model, firmware, available MAC and IP, wired interface, status, paper and cover sensors, errors, counters, graphics mode and communication timestamps. The station polls while idle about every 25 seconds. Refresh reads detailed identification and counters on the same serialized wire used by the print worker. A reachable printer may report offline, a fault or an unknown value. Sensor values unsupported by the printer or unavailable while the lid is open may appear as **Unknown**.

**Last confirmed print** is the last matching Epson process-ID acknowledgement. **Last print sent** records a successful transmission, including compatibility-mode printers without a known process acknowledgement. A known TM-T88VI with `confirm_print: true` is expected to acknowledge the stream. A missing confirmation leaves the recovery lock set. Power-cycle the printer before using **I power-cycled the printer — resume printing**. On a printer with firmware that filters process acknowledgements, an operator can set `confirm_print: false` in private configuration after physical verification. [Epson process-ID response](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/gs_lparen_ch_fn48.html)

## Deploy to the existing Zero 3W

Deploy manually after review. The commands below assume the existing checkout at `/home/jenna/pt35` and the service user `jenna`.

1. Record the current commit and check for local edits. Pause the update timer while reviewing the feature branch.

   ```bash
   cd /home/jenna/pt35
   git status --short
   git rev-parse HEAD
   sudo systemctl stop fmi-print-update.timer
   ```

2. Let active jobs drain. Stop the station, display and NFC units briefly. Store an owner-only backup outside Git. Include the database and any SQLite WAL files, private station configuration and mailbox files, wolf sprites and any header logo, and the service state directory. Keep Caddy and wired network configuration in the backup if you are also changing the environment.

   ```bash
   sudo systemctl stop fmi-print-nfc fmi-print-display fmi-print-station
   umask 077
   backup=$(mktemp -d "$HOME/fmi-print-backup.XXXXXXXX")
   sudo cp -a print_station/config.json print_station/print_history.sqlite3* "$backup/"
   sudo cp -a "$HOME/.local/state/fmi-print-station" "$backup/state"
   for path in print_station/.private print_station/assets/wolves print_station/header_logo.png; do
     if test -e "$path"; then sudo cp -a "$path" "$backup/"; fi
   done
   sudo cp -a --parents /etc/caddy /etc/systemd/system /etc/dnsmasq.d /etc/NetworkManager/system-connections "$backup"
   ```

3. Fetch and check out the reviewed revision. Keep `config.json`, the history database, pairing state, local assets, Caddy and the installed units in place. Install the pinned preview package for the existing system-Python service. Trixie Python 3.13 and ARM64 wheels are supported. For a device without internet access, bring the wheel from a connected machine and use `pip install --no-index --find-links /path/to/wheels` with the same requirements.

   ```bash
   git fetch origin feature/print-pet-creative-receipts
   git switch -c feature/print-pet-creative-receipts --track origin/feature/print-pet-creative-receipts
   sudo apt-get install python3-venv python3-pil python3-qrcode
   /usr/bin/python3 -m venv print_station/.venv
   print_station/.venv/bin/pip install --only-binary=:all: --target print_station/.venv/preview -r print_station/requirements-preview.txt
   ```

4. Start the existing services. First review the web interfaces in dry run, then enable real printing during the hardware checklist. The application backs up the database to `print_history.pre-creative-receipts.sqlite3` before adding pass and confirmation fields. It retains prior history and settings. A stored 384-dot width remains 384, and stored 576-dot graphics limits map to 512 for this printer. The previous cut preference determines the default until you choose a new cut mode. Jobs left queued at the previous service stop are marked failed and are never replayed.

   ```bash
   sudo systemctl start fmi-print-station fmi-print-display fmi-print-nfc
   sudo journalctl -u fmi-print-station -u fmi-print-display -u fmi-print-nfc -n 80 --no-pager
   ```

### Replace the dedicated Ethernet adapter

Run `bash print_station/setup_printer_dhcp.sh --dry-run` to list wired adapters. Preview the chosen adapter with `--interface enx00e04c1f0e50 --dry-run`. Apply only on the dedicated Epson cable using `sudo bash print_station/setup_printer_dhcp.sh --interface enx00e04c1f0e50 --apply`. NetworkManager and dnsmasq must already be installed. The script records the prior profile and affected configuration under the printed `/var/backups/fmi-printer-lan.*` path. It binds DHCP to the chosen interface, preserves the reservation, and creates a wired profile with no default route. If the host already has another dnsmasq configuration, verify that it has no shared DHCP scopes before applying.

Set the replacement interface and the Epson MAC in HTTPS Settings. If an old interface is absent, the app can rediscover a unique physical Ethernet adapter assigned `10.88.77.1/24`. It opens the Epson socket only on that interface after confirming the dedicated route. Confirm the lease after restarting or reconnecting the printer. Keep host forwarding, routing, bridging and NAT between printer and visitor networks disabled. Verify guests can reach HTTP port 8767 while port 9100 and the private admin upstream are inaccessible to them.

To roll back the network change, stop dnsmasq, remove the new FMI profile if the backup records one, restore the saved NetworkManager files and dnsmasq configuration, and reactivate the previously recorded wired connection. Restore the dnsmasq service drop-in if backed up, run `nmcli connection reload` and `systemctl daemon-reload`, then start dnsmasq. If there was no previous FMI dnsmasq file, remove the one added by this script.

### Roll back the software

After draining the queue, stop the Print Pet units and switch to the previously recorded commit or deployment branch. Keep the current database if the restored version reads it. Use the pre-update snapshot only if necessary and keep a copy of the current database first. A snapshot restore discards history created after that snapshot. With the service stopped, restore a consistent SQLite set and replace stale WAL/SHM files only with matching snapshot files. Restore any settings or state files you intentionally changed. A return to the older release restores its previous guest pass mechanism. Existing new-style passes are unavailable there. Restart the existing units and resume the branch updater only on the branch it is configured to track.

## Verification

```bash
python3 -m unittest discover -s print_station/tests -q
node --check print_station/creative.js
bash -n print_station/setup_printer_dhcp.sh
python3 print_station/tests/browser_creative.py
```

The browser check requires Playwright, Chromium and OpenSSL. It runs local guest and admin listeners and restricts mobile requests to the local service, which exercises the event-network workflow without access to the internet.

Physical checklist for the Zero 3W:

- [ ] Verify the Realtek USB Ethernet adapter, the Epson reservation and TCP/9100 isolation from guests. Disconnect and reconnect each end, then check recovery in diagnostics.
- [ ] Check Epson model, firmware, Automatic Status Back, counters, paper status and cover-open feedback. Verify the process-ID acknowledgement after feed and cut.
- [ ] Print the previous image fixtures in each mode. Inspect left, center and right placement, the 512-dot edge, the long graphics frame, mixed receipts and dark image handling.
- [ ] Scan all five barcode formats from an actual receipt. Check two-column text, rotation, borders, padding and the four cutting choices with test paper.
- [ ] Start a simulated interrupted receive only under operator control. Confirm the station requires a physical power-cycle and administrator acknowledgement before the next print.
- [ ] Scan the e-paper QR on phones at event distances. Verify the old code fails after use, the refreshed digits match the QR, and the ordinary NFC URL and paired PT35 print still work.
- [ ] Issue, exhaust, expire and revoke passes. Confirm records survive restart and verify the mobile editor over the isolated event Wi-Fi.

## Security and limits

A receipt may have up to 25 structured blocks, a configured image count, 1024 dots of height per image, 4800 aggregate layout dots and bounded raster area and black-dot coverage. Uploads are bounded by their byte and decoded-pixel limits. Rendering and conversions share two slots. Printer access is serialized. The values passed to Epson come from server-side encoders for supported elements.

Print passes use random tokens and store SHA-256 digests. Pass credentials convey print authorization only. Keep HTTPS for administration and private receipts. The station's HTTP guest workflow is intended for the event LAN. The runtime treats printer and image failures as structured API errors and keeps the receipt draft available for retry.
