# FMI Print Pet — Creative Freedom

## Two editors on the same station

**Receipt Designer** prints a sequential receipt. Drag each block by its **Reorder** handle or use the move buttons. Add headers, footers, totals, dividers, photos, and two- or three-column rows. Text and supported barcodes use the Epson's native commands. The live barcode message gives the current byte count and, where the encoder yields a dependable limit, the remaining capacity. Check the native Epson layout on the first physical print.

**Meme Studio** gives each layer its own position. Add photos, text, warning stamps, native-size matrix code artwork, or shapes. Drag a layer anywhere in the grey workspace, including across the edges of the paper. Resize it using the corners, drag the rotation handle, or use the exact position, size and rotation controls. Select **Off paper** layers from the list and use **Show layer on canvas** to bring them into view. The thermal preview and printer clip to the paper edges. **To front**, **Forward**, **Backward** and **To back** arrange the stack. Transparent photo regions reveal lower layers when **Keep transparent regions** is checked. Warning stamps have a switchable border, stroke thickness, background opacity and independent type size.

Overlap is enabled on a new session. **Prevent overlap** checks each transformed layer's rotated bounding box. **Snap to edges and centres** shows temporary guides for the paper and other layers. The 8-dot grid is independent. Hold Alt to bypass both while moving or resizing. The viewport holds its position during edits. Drag with the middle mouse button or touch an empty area and drag to pan. **Centre paper** takes you back to the top of the sheet. Hold a layer near an edge of the visible viewport to scroll, or disable **Auto-scroll while dragging** in **Paper and positioning**. With **Automatic paper length** enabled, the paper follows the lowest layer that extends into the paper's width or the minimum you enter in **Paper length (mm)**. Turn the checkbox off to pin the current length and clip artwork below it. Length controls use whole millimetres and the renderer stores paper length in dots. **Extend paper** adds about 100 mm per click, up to the app limit. **Fit to content** preserves gaps between layers.

Desktop shortcuts include Ctrl/Cmd+Z, Ctrl/Cmd+Shift+Z, Ctrl+Y, Ctrl/Cmd+D, Delete and arrow keys. Hold Shift with an arrow key for an eight-dot move. Touch equivalents sit beside the canvas or the selected object.

Use **Open in Meme Studio** to copy a structured receipt into editable layers. Headers, footers, picture blocks, barcodes, column cells, labels, artwork and vertical spacing carry over. The station logo is included as its own editable layer if the structured mode currently prints it. Native Epson text uses approximate layout and DejaVu typography after conversion. The browser reports a problem if a receipt exceeds the canvas limits. It leaves the sequential draft accessible.

AWOO Fine and Custom Fine remain independent quick-print modes.

[Receipt Designer screenshot](media/creative-freedom-receipt-designer.png) · [Meme Studio screenshot](media/creative-freedom-meme-studio.png) · [Visual crop screenshot](media/creative-freedom-crop.png)

## Crop and print preview

Choose a photo in either editor to open the crop view. Drag the corners or edges to select a region. Use **Drag to → Move image inside crop** to pan a zoomed selection. Use the zoom slider, wheel or pinch. The crop presets include square, landscape, portrait and wide. The shaded region shows excluded pixels. The crop view updates on the next available animation frame. Its tone and dither appearance is approximate while the authoritative thermal preview is being processed.

**Remove white background** starts unchecked on a new photo. Enable it to make white pixels transparent while retaining any existing alpha. Raise **White-removal tolerance** for off-white backgrounds and JPEG artefacts. The checkerboard shows transparent areas. Undo the change or uncheck the option to restore the background, including when re-editing a saved cutout. When opening a structured receipt in Meme Studio, picture masks carry over with their individual layers.

Print Pet retains the last usable right-hand preview while it processes the latest edit. **Apply image** uses the exact preview pixels and places a new photo at its processed dot size. In the image and paper previews, **Fit to view** shows the whole raster and **1:1 printer dots** shows one CSS pixel per dot. Scroll at larger zoom levels to inspect the full height. Dithering choices include Floyd–Steinberg, Atkinson, Jarvis–Judice–Ninke, Stucki, Burkes, Sierra Lite, ordered Bayer and threshold. The editor describes the differences when you choose a method. Saved artwork keeps the processed raster, algorithm, threshold and alpha data. Moving, resizing and rotating an already processed layer uses nearest-neighbour sampling. Open **Edit image** to reprocess an available original at the new size, or choose **Replace image** to keep the existing position, frame, rotation and layer order while fitting or cropping a new source. Originals used for editing are held in the current browser session within the photo budget.

Meme Studio's **Thermal preview** shows the full monochrome raster with the same guarded bytes the printer encoder will use. New QR layers fit the encoded symbol plus its four-module quiet zone at four printer dots per module. Resizing a compact QR changes its integer module size, with a minimum of two dots. The editor warns below three dots per module. QR symbols are rasterized at the selected module size and rotate in quarter turns. **Transparent background** reveals artwork through the light areas inside the symbol while keeping the four-module border white. The composed preview checks the quiet zone and uses ZXing to decode the digital raster. Verify the printed QR with a phone or scanner before distributing it.

### QR calibration on paper

At four dots per module, the smallest QR symbol on the 180 dpi TM-T88VI is about 11.9 mm square, or 16.4 mm with the quiet zone. A Version 2 symbol takes about 14.1 mm, or 18.6 mm with the quiet zone. The editor shows the recommended size for the selected content and error correction level. [Epson print resolution](https://download4.epson.biz/sec_pubs/bs/pdf/TM-T88VI_trg_en_revN.pdf#page=117) · [DENSO WAVE QR sizing](https://www.qrcode.com/en/howto/code.html)

Open the secured **Settings → Printer diagnostics → Print QR calibration**. The print contains the same Version 2 QR payload at 2, 3, 4, 5 and 6 dots per module, each marked **EC M**. Scan each sample several times using the paper and phone intended for the event. Start with four dots and choose five or six if four is inconsistent. Verify that size again in the actual artwork. The print uses the station's selected raster backend and current density. **Print History → View print** lists the exact module size and error correction recorded for each QR on the job.

## Templates, history and limits

Both editors save templates to the current browser and origin. Use JSON export to move a template between devices. Studio exports are marked `fmi-meme-studio-v1` and include a versioned list of objects, their layer order, geometry, text and processed images. The browser keeps the original photo while you edit it in the current session. Templates and history preserve the compact monochrome image and its transparency mask. Private **Print History → Edit / Reprint** opens the correct editor and maintains the existing administrator authentication. AWOO and sequential history entries retain their previous format.

The service sends Studio artwork through the existing guest authorization, rate limits, bounded queue and interrupted-transfer recovery. Barcodes, artwork and templates are validated as data. It accepts up to 82 layers to accommodate conversion of multi-column receipts, 12,000 print dots in length (1,693 mm of artwork at 180 dpi) and a bounded aggregate raster and photo budget. Narrow Studio photos can be processed up to 6,000 dots in height within the same 524,288-dot source-raster budget. The shared render pool limits concurrent expensive requests to two. A print from either editor uses the station's selected modern or legacy graphics backend.

Temporary passes are configured at issuance. The default is three prints with an optional ten-minute time limit. With the time limit unchecked, the pass shows **No time limit** and persists until exhausted or revoked. Guest limits still apply. The printer settings retain automatic DHCP discovery on the isolated Epson cable, with manual overrides in a collapsed section.

The serialised administrator **Refresh diagnostics** action can read software density from the TM-T88VI. The readback shows the percentage stored in customized settings. Check physical DIP switches 2-3 and 2-4 to determine which control applies. Epson documents the software range of 70–130% and 100% as its default. This release exposes a read-only value and leaves the operator's hardware and persistent density unchanged. [Epson TM-T88VI technical guide](https://download4.epson.biz/sec_pubs/bs/pdf/TM-T88VI_trg_en_revN.pdf#page=58) · [Customized setting read](https://download4.epson.biz/sec_pubs/pos/reference_en/escpos/gs_lparen_ce_fn06.html)

## Install on the existing development checkout

Use the existing checkout and take the usual backup of `config.json`, SQLite, NFC keys and station files. See [Creative Receipts deployment and rollback](CREATIVE_RECEIPTS.md#deploy-to-the-existing-zero-3w) for the backup and service commands. Before restarting, install or verify `python3-pil`, `python3-qrcode` and `fonts-dejavu-core` through the distribution. Use the previously installed pinned ZXing-C++ preview package for barcode creation and verification. The bundled Konva 10.13.0 and SortableJS 1.15.7 run from local copies with their MIT notices in [vendor](vendor/). Node.js is only needed for development checks. The editors and image processor work on an isolated event network.

With the queue drained, fetch the reviewed revision, fast-forward `feature/print-pet-creative-receipts`, and restart the existing Print Pet units as appropriate. The SQLite history and pass schema remain compatible. Keep the branch updater pointed at the production feature branch. It now stops for manual review when installer or runtime requirements files change. Roll back to the previous reviewed commit and restart the services if required.

The long-roll check decodes the emitted raster bands and adds their rows to confirm the artwork length before cutter and feed allowances. For a physical measurement, use two horizontal marks near the first and last artwork rows and measure between them. At 180 dpi, 1,000 dots should span about 141.11 mm. The cutter position and configured post-print feed affect the total piece of paper. [Epson TM-T88VI printing specifications](https://download4.epson.biz/sec_pubs/bs/pdf/TM-T88VI_trg_en_revN.pdf#page=117)

The owner confirmed that the TM-T88VI printed a Studio composition and reported that its compact QR failed to scan. Physical follow-up includes the QR calibration strip, repeat scans within the warning composition, maximum-width Studio output and a composed print longer than 1024 dots in both protocols. The prior Zero 3W check established working automatic link discovery and status readback.

## Development verification

```bash
python3 -W error::ResourceWarning -m unittest discover -s print_station/tests -q
python3 print_station/tests/browser_creative.py
python3 print_station/tests/browser_studio.py
```

The browser scripts need local Chromium, Playwright and OpenSSL. Set `FMI_CHROMIUM` to select a local browser binary. The Studio check can capture screenshots into `FMI_SCREENSHOTS`. It blocks external network requests during desktop and touchscreen testing.

The measured local warm render for a 512-dot canvas with a dithered photo, a rotated stamp and two QR codes took about 41 ms median and 48 ms at the 95th percentile across 24 renders. These are executor CPU measurements. Large source uploads and Pillow decoding can dominate the photo-preview latency on the Zero 3W. Live crop feedback stays in the browser while the authoritative preview catches up.

On the development executor, dithering a 512 × 1,024 gradient took median times of 0.3 ms for threshold, 3.3 ms for Floyd–Steinberg, 76.6 ms for ordered Bayer, 241.9 ms for Sierra Lite, 421.0 ms for Atkinson, 462.1 ms for Burkes, 713.6 ms for Jarvis–Judice–Ninke and 718.9 ms for Stucki across five runs each. These timings exclude upload, PNG encoding and composition. Zero 3W timings remain pending.
