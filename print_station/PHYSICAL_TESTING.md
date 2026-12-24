# Creative Playground physical testing follow-up

## Baseline audit

Reviewed draft PR #6 at `37d1e3b` before changes.

| Area | Observed in the baseline |
| --- | --- |
| Android photo input | The same native picker was used on desktop and mobile. The crop editor decoded the full photograph on the phone before uploading, and only requested a server-side crop thumbnail after a thrown browser decode error. Pillow supported JPEG, PNG and WebP. HEIC lacked a registered decoder. |
| Drafts | IndexedDB stored embedded processed images and masks with object metadata. Restore committed before confirming the authoritative preview. An individual failed tile decode rejected the complete preview, and the draft size limit did not account for the preview request envelope. |
| Stickers | The single local catalog used basic polygon and ellipse commands, shared by the browser and printer. Existing sticker names are referenced by saved designs. |
| Multi-select and fullscreen | Group controls were inside a collapsed section. The fullscreen view scrolled like a regular page and allocated fixed height to the canvas independently of how tall the wrapped toolbar was. |
| Calibration and worker | Calibration used the shared renderer and printer queue. The worker set Busy before an activity callback that ran outside its cleanup block. A failure there could strand the active flag and queue task. The ESC/POS uncertainty marker had no separate live-transfer state in the UI. |
| Printer transport | The wire is serialized. TM-T88VI confirmation uses an ordered GS ( H process ID response, while DLE EOT queries report status independently. A timeout after transfer started requires physical recovery. |
| Queue and services | The application exposed queue length and private print history. Waiting jobs lacked cancellation accounting, and no web action could restart a service. |

The owner observed an Android import failure and a persistent Busy indicator after calibration. The original phone file, printer trace and service log were unavailable during this investigation. The observed code paths establish possible failures. The exact trigger on the station remains unconfirmed.

The recovery review found a second, repeatable fault. The recovery acknowledgement acquired the printer wire lock and returned without releasing it. The next transfer could block indefinitely on that lock. Diagnostics also used a Busy label for a queue that merely contained waiting jobs. Recovery now releases the lock in a `finally` block. Acquiring the wire for a print is time bounded, and diagnostics report a transfer separately from waiting jobs. The worker pairs every claimed entry with cleanup, even when telemetry or printing fails.

## Uploads and drafting

Use **Add photo** for files and gallery selection. On touch devices **Camera** requests the rear camera where supported by the browser. The server identifies the image from its bytes and applies EXIF orientation before producing the small crop preview. It processes the original for the thermal output. Both guest HTTP and administrator HTTPS use the same processor. JPEG, PNG and WebP require the normal Pillow installation. HEIC/HEIF requires the optional decoder below. Originals now pass through a one-shot, server-side intake (up to 256 MiB, 512 million pixels, 65,536 pixels per axis). Images exceeding a 4,096-pixel bounding box are reduced without upscaling; oversized encoded files are fitted to the configured editor upload budget. Small originals that already fit retain their exact bytes. The editor reuses the normalized copy for later adjustments and the original upload is removed after intake. Photos over one megapixel show a neutral preparation note, not a warning. Only one intake can run at a time, independently of the existing preview renderer. A truncated, unsupported or unreadable image produces an error in the editor.

Enable **Multi-select**, tap the individual artwork or layer buttons, then choose **Group** or **Ungroup** next to the selection count. **Done** exits selection and **Deselect all** clears it. In fullscreen, **Layers & properties** opens a drawer. **Exit fullscreen** restores the editor. The existing template area contains the browser-local draft tools. Drafts include processed photos, transparency masks and drawn artwork. Recovery checks the artwork before replacing the current design. Larger designs still use editable JSON export. Drafts are separated by browser and site origin, so HTTP and HTTPS each keep their own local drafts.

The [sticker provenance and licence](assets/STICKERS-LICENSE.md) covers the 18 new bitmap stickers and the retained names used by earlier designs.

## Large photo intake

On Debian, install libvips for large non-JPEG formats that cannot use the built-in JPEG shrink-on-decode path:

```bash
sudo apt install libvips-tools
```

The short-lived normalization worker uses bounded temporary files, a process memory limit on Linux, a timeout, an explicit source dimension limit and a separate concurrency slot. JPEG sources can use reduced-resolution Pillow decoding without libvips. Large non-JPEG formats depend on available codecs and may be rejected if the worker exceeds its budget. HEIC still needs the optional decoder described below. The normalized raster retains orientation, aspect ratio and alpha where supported. Imports use the same local HTTP/HTTPS and origin policy as the previous photo editor. No network service is needed for normalization.

The browser sends the original compressed file once and retains only the prepared image for repeated previews. The original file is never added to server-side print history. The existing 12 MiB maximum for normal preview requests remains unchanged; the intake worker reduces its output to that configured budget. Large files can take longer over a slow wireless link.

The new regression suite includes a synthetic 108 MP EXIF-rotated JPEG, transparent artwork and invalid input. Run the existing mobile-browser workflow as well, and test actual full-resolution phone photos on the station.

## Queue and active transfer recovery

Use **Settings → Printer diagnostics → Print queue** from the secured administrator interface. Pause stops dispatch of new jobs. A waiting copy can be cancelled individually. **Clear waiting jobs** cancels the waiting copies, and **Clear completed entries** only changes what the viewer shows. History retains cancelled jobs with the reason and retains all completed jobs. Each waiting pass-funded copy is refunded once if its pass is still valid. A claimed job stays charged because the station cannot establish a safe refund in every transmission failure. After a service restart the station cancels and refunds proven waiting copies. The audit records interrupted transfers and older jobs with unknown dispatch status for manual review.

| What you see | Action |
| --- | --- |
| Waiting jobs and Paused | Inspect the queue and choose **Resume dispatch** when ready. |
| Printing with elapsed time | Allow the current transfer to finish. Long graphics and cuts can delay the Epson's ordered process response. A queued copy remains a separate row. |
| Printer offline, unreachable, cover open or paper empty | Inspect the Epson, roll, power and dedicated Ethernet link. Use **Test printer connection** after correction. |
| Transfer outcome uncertain or recovery required | Inspect what printed. Power-cycle the Epson to clear its volatile command state, acknowledge recovery in Settings, review waiting copies, then resume dispatch. |
| Web process stalled with no progress | Inspect `journalctl -u fmi-print-station.service`. Use the secured service controls if the page responds, or use the existing service manager locally. |

A service restart interrupts station software. Bytes already buffered inside the Epson can still print. The station does not replay uncertain jobs or send a printer reset from the queue panel. Communication uses the existing Epson [ordered process ID acknowledgement](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/gs_lparen_ch_fn48.html) and [real-time status](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/dle_eot.html). No density changes are made.

## Manual deployment and permissions

Follow the existing [backup and deployment procedure](CREATIVE_RECEIPTS.md#deploy-to-the-existing-zero-3w). Drain the queue before stopping the services, pause the update timer during the review, and preserve the configuration, database including its WAL, network setup, NFC keys and local assets. The update adds one SQLite table. Start with dry-run testing and preserve the last reviewed revision for rollback.

For optional HEIC support, supply the matching platform wheels to the station and use its existing station Python environment. ARM64 wheels were checked for Python 3.13 on the development host. If the station is offline, add `--no-index --find-links /path/to/wheels`.

```bash
cd /home/jenna/print-pet/print_station
.venv/bin/pip install --only-binary=:all: --target .venv/heif -r requirements-heif.txt
```

An operator who wants the web restart controls can install the narrowly scoped policy on a host with systemd and polkit. Review the named service account and units first. The supplied rule applies to the existing `jenna` account. Keep the root-owned policy and systemd unit files outside the checkout. The rule grants exactly the restart action for the three named Print Pet units and leaves other systemd permissions with the existing policy. The web backend requires the administrator HTTPS listener and admin authentication before submitting any restart.

On the original installation the e-paper and NFC units run as root. Before delegating their restart, point these root units at an administrator-owned copy of the reviewed station code. For example, extract the reviewed commit’s `print_station` directory into a root-owned directory under `/usr/local/lib/fmi-print-pet`. Verify that the service account cannot write its scripts, their parent directories or the Python import path. Use systemd drop-ins with an empty `ExecStart=` followed by the existing command with its script path changed to the protected copy. Set `WorkingDirectory=` to that copy and use `/usr/bin/python3 -Es` with the existing arguments. Keep the display’s `--config` pointed at the original station config. Preserve the existing NFC bus and key arguments. Link the protected runtime’s `.private` directory to the original station state so NFC pairing, display messages and staged photos still use their original paths. Deploy future changes to the protected scripts as part of the manual update.

After checking the units and running `sudo systemctl daemon-reload`, enable the restart grant.

```bash
sudo install -o root -g root -m 0644 49-fmi-print-restart.rules /etc/polkit-1/rules.d/49-fmi-print-restart.rules
sudo systemctl restart fmi-print-station.service
```

The page asks again if restarting the station would interrupt an active job. It verifies a restart by reconnecting and checking that each requested unit is active with a changed systemd invocation ID. On rollback, remove the added polkit file if the restart grant is no longer wanted. The existing systemd units, Caddy proxy and printer discovery remain in place.

## Physical checks still required

- Upload an original gallery JPEG and a new camera photo in Android Chrome and Samsung Internet. Try both station origins and a locally saved HEIC, then repeat using the file that originally failed if available.
- Run the standard QR strip and a short thermal chart. If a job stalls, record the job ID, Epson indicators, approximate elapsed time and relevant journal output before recovery. Check uncertain output on the roll.
- Review active and waiting jobs, cancel a waiting test copy, and check its pass count. Confirm the on-device polkit configuration by restarting the display before exercising the station restart with an empty queue.


## Automated verification

- All 159 station tests passed, including the existing 152, Epson modern and legacy output, simulated calibration transfer failure and recovery, cancellation races, pass restoration, service allowlists and binary sticker output.
- Offline Chromium ran the existing editor and guest suites, plus a 390 px mobile and desktop HTTPS suite. The new suite exercised the browser file-chooser event with JPEG, PNG, WebP and HEIC files, EXIF rotation, an unreadable photo and a file over the upload limit. An Android handset and Samsung Internet were unavailable.
- The same authoritative thermal PNG and embedded photo/mask bytes survived mode changes, page reload, closing and reopening Chromium with a persistent profile, and restarting the local test server. A deliberately damaged record stayed recoverable without overwriting the current editor.
- The browser verified queue controls and the service health confirmation against a simulated systemd result. Actual systemd activation and Epson hardware behaviour remain for station testing.

[Sticker gallery](media/physical-sticker-gallery.png) · [Mobile fullscreen](media/physical-mobile-fullscreen.png) · [Administrator print queue](media/physical-queue.png)
