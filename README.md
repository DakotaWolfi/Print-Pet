# Print Pet

A receipt printer kiosk with a personality: guests print fines, texts, pictures and memes on an Epson receipt printer, from a web page or over NFC. A wolf on an e-paper display and an LED strip show what it is up to. Runs on an Orange Pi Zero 3W.

- [Print station: setup and operation](print_station/README.md)
- [Creative Freedom: Receipt Designer and Meme Studio](print_station/CREATIVE_FREEDOM.md)
- [Creative Receipts: printer, guest tools, authorization, deployment](print_station/CREATIVE_RECEIPTS.md)
- [LED strip](print_station/LEDS.md)
- [Hardware checks](print_station/PHYSICAL_TESTING.md)

`nfc/` and `scripts/` hold the client for the PT35 handheld. It needs the reader modules `nfcv_scan.py` and `nfcv_dump.py` from the [PT35 repository](https://github.com/DakotaWolfi/pt35), expected in `~/pt35/nfc` (or set `PT35_NFC`).

## On the station

The checkout is `/home/jenna/print-pet`. `main` is what the station should run: it checks for updates every 30 minutes, and only while `main` is checked out. Try new things on a branch.

Tests: `python -m unittest discover -s tests` in `print_station`.

## History

Until December 2026 this lived in the PT35 repository. The history was moved along. `print_station/move_from_pt35.sh` switches an existing station over.

## Related

[Collar Pet](https://github.com/DakotaWolfi/collar-pet) · [PT35](https://github.com/DakotaWolfi/pt35)
