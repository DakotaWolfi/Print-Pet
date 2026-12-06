# FMI Print Pet Creative Playground

## Initial feature audit

Baseline reviewed at `2e565e6` across the editors, renderer, print service, storage, e-paper display and existing tests.

| Area | Baseline finding | Implementation direction |
| --- | --- | --- |
| Selection and grouping | Single selected layer, transform handles, undo and layer ordering | Extend the same selection, document and undo model |
| Layer state | Layers could be reordered and recovered off paper. Lock, visibility and names were missing | Add metadata to existing layer records |
| Drawing and stickers | Shapes, stamps and image layers existed. Freehand and a sticker library were missing | Add bounded monochrome layers to the current raster composer |
| Typography | Three local DejaVu families, bold, underline, alignment, independent text size and stamp border | Extend glyph styling and spacing in the same text renderer |
| Templates and drafts | Per-editor templates and JSON import/export existed. Built-ins and draft recovery were missing | Layer an editable built-in gallery over existing formats and keep unfinished drafts in browser-local storage |
| Sharing and export | JSON file download and import existed. Exact raster export was missing | Share the same JSON files and export the existing compositor output |
| Paper and copies | Whole-millimetre length controls, one queued job at a time and atomic per-job pass debit | Explain feed estimates and reserve one queue slot and allowance per copy |
| Fullscreen | Responsive canvas and stable viewport; no dedicated workspace mode | Use the same editor in a fullscreen layout |
| Calibration | Admin QR 2–6 dot print already used the Studio renderer | Extend that action for other symbols, image comparisons, density patterns and dimensions |
| Personality and statistics | E-paper sprites, throttled activity signals, run counters and private audit existed | Extend those state signals and expose aggregate counters only |
| Event reliability | Ethernet discovery, NFC, rate limits, passes, private history, two Epson backends and recovery safeguards in place | Reuse and verify those paths |

The release extends the existing template records, editable JSON, Studio compositor, print queue, private history, printer diagnostics and mascot activity. Receipt Designer, Meme Studio, AWOO Fine and Custom Fine keep their own entry points.

## Editing and sharing

- In **Meme Studio**, Shift-click objects or the layer list to add to a selection. On touchscreens use **Multi-select** in Layers. The **Select area** tool selects by dragging a rectangle. Use **Select all** and **Deselect all** from Layers.
- Selected objects move together and share resize handles. Use the layer actions to rotate, duplicate, delete, align or distribute the selection. **Group** saves its membership for future sessions and **Ungroup** releases it. To change a member, use **Edit this member** or Alt-click. A group has one level. Show and unlock its layers before transforming the whole group. If a transform cannot preserve barcode geometry, use the barcode’s own module size or rotate the group in quarter turns.
- Layers retain their names, visibility and locks in editable files. The layer list can recover a hidden or off-paper object. A hidden layer is excluded from the composed raster and automatic paper length.
- Select the black brush, white brush, eraser or straight line in **Tool**. The white brush paints opaque white over lower layers. The eraser exposes lower layers by removing pixels only from the active drawing. Drawing layers support ordinary resizing, rotation, duplication and grouping.
- **Stickers** opens the local collection. Text and warning layers have independent font size and box dimensions. Advanced text settings include italic, colour, outline, tracking and line spacing. The clean thermal preview shows the print fonts and pixels.
- **Templates and export** contains 15 editable built-ins, grouped by category. Receipt Designer also offers structured starting layouts in **Templates**. Edits can be saved as a user template. **Share editable file** sends the usual JSON through device sharing when available or downloads it. Import it in the same editor.
- **Export thermal PNG** exports the full Studio thermal raster at printer resolution. If requested, it adds the configured left margin in dots. Feed and cutter travel are physical printer operations and are outside this image.
- Drafts are stored per editor and browser origin, up to 4 MiB each. **Restore draft**, **Discard draft** and **Start new design** are available in the editor. Autosave pauses when a saved draft needs a decision or another tab has updated it. Save a template or export JSON before clearing browser site data. The existing optional fine-field mascot reactions are separate from draft storage.
- **Fullscreen** expands the workspace on portrait and landscape screens. Essential canvas tools, Layers, Thermal preview, Print and **Exit fullscreen** remain available. Escape exits this layout with a keyboard.

[Desktop Meme Studio screenshot](media/creative-playground-desktop.png) · [Touchscreen fullscreen screenshot](media/creative-playground-touch.png)

## Printing and calibration

- A multiple-copy confirmation shows artwork, feed, applicable cutter allowance and the total estimated paper. The estimate is in whole millimetres. Studio uses the composed raster length. Structured receipts and fines estimate native text and printer feed. An identified TM-T88VI uses a 15 mm cutter estimate when automatic cutting is configured. Set a measured allowance in Settings for a different installation.
- Guests can request up to three copies. Administrators and authenticated NFC owners can request up to ten. Queue space, visitor limits and available passes can reduce that number. An accepted batch reserves one allowance and one queue slot for each copy. Each job has its own history entry. If transmission becomes uncertain, the station holds the queue for its existing recovery procedure.
- **Settings → Printer diagnostics → Calibration centre** offers the standard QR strip at 2–6 dots/module, a custom barcode strip, the eight-dither comparison, thermal response patterns and the physical ruler. Custom barcode tests cover QR Code, DataMatrix, Aztec, Code 128 and EAN-13. Printed labels identify module sizes and applicable error correction. EAN-13 defaults to 2, 3 and 4 dots because larger variants often exceed the available width.
- Use short and dense payloads to check a barcode on the intended paper and with the intended scanner. Compare QR readability starting at four dots/module. Dense DataMatrix can be hard to scan even though the format remains available. The image chart uses a local optional file or a generated reference. The ruler marks 10, 50 and 100 mm within the artwork. Charts use the configured Epson backend and the printer’s current density.
- Public station statistics count successful live jobs from this revision forward, by output category, with estimated paper and current queue length. Existing printer lifetime counters are separate under diagnostics. Settings can disable Print Pet personality. Printer conditions remain visible as ordinary status messages.

## Verification

All 152 station tests passed, covering layer metadata and drawing, calibration, print allowance accounting, activity, statistics privacy and the modern and legacy Epson byte streams. Offline Chromium scenarios cover desktop and emulated touchscreen editing, exact PNG export, JSON and history reconstruction, plus guest and administrator workflows with external requests blocked.

| Measured operation | Median of nine runs | Slowest run |
| --- | --- | --- |
| 12,000-dot Studio raster with five QR codes | 128 ms | 209 ms |
| Eight-dither chart generation and composition | 115 ms | 139 ms |
| Thermal response and physical ruler together | 23 ms | 25 ms |

These measurements used the development host. On the Zero 3W, measure the full preview path with long photo compositions and dense barcodes. Watch image decoding, error-diffusion passes, symbol verification and PNG encoding separately from the browser’s image update. Use actual hardware for stylus checks. The brush uses fixed width, and the e-paper idle pose is static. The browser idle animation respects reduced-motion preferences. Public stats do not reconstruct historical activity. Novelty achievements were left out.

The owner’s earlier TM-T88VI print demonstrated mixed photos, dithering, rotated artwork, multiple QR symbols and linear codes. A dense QR took extra effort to scan and DataMatrix had poor module definition. This release has not been printed on the station. For the physical run, scan the standard QR and custom charts at the existing density, measure the ruler and feed on a cut print, start with a short job on each backend, then check a long composition and a small copy batch. Test paper-out, cover-open and queue recovery using the existing [hardware checklist](CREATIVE_FREEDOM.md).

## Installation on the existing station

Review the draft revision first. For a manual test, follow the existing [backup and service procedure](CREATIVE_RECEIPTS.md#deploy-to-the-existing-zero-3w). Drain the queue, pause the update timer, and back up the private configuration, SQLite files, pairing keys and local assets before advancing the checkout to the reviewed revision. Use the installed Print Pet station, display and NFC services. Begin in dry run and keep the working printer Ethernet, DHCP and proxy setup. This round adds a statistics table to SQLite. Keep the backup available for rollback and the updater pinned to the reviewed production branch.

Runtime dependencies are the existing Pillow, python-qrcode, local DejaVu fonts and [pinned ZXing-C++](requirements-preview.txt). On Debian, `fonts-dejavu-core` and `fonts-dejavu-extra` provide the font faces. The extra faces fall back to the core family if absent. The locally bundled [Konva and SortableJS notices](vendor/) cover the existing JavaScript dependencies. The [original sticker artwork is CC0](assets/STICKERS-LICENSE.md). Playwright and Chromium are development tools only.

Run the station verification from the repository root after installing the development browser and existing Python requirements.

```bash
python3 -m unittest discover -s print_station/tests
python3 print_station/tests/browser_creative.py
python3 print_station/tests/browser_studio.py
```
