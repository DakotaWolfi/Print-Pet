# Print Pet

A receipt printer kiosk with a personality: guests print fines, texts, pictures and memes on an Epson receipt printer, from a web page or over NFC. A wolf on an e-paper display and an LED strip show what it is up to. Runs on an Orange Pi Zero 3W.

![Print Pet with its LED strip lit, the Collar Pet sitting on top and the PT35 handheld beside it](docs/images/family.jpg)

*The Print Pet with the Collar Pet on top and the PT35 handheld beside it.*

**Held together by hopes, dreams and about 3 sticks of hot glue.** XD

- [Print station: setup and operation](print_station/README.md)
- [Creative Freedom: Receipt Designer and Meme Studio](print_station/CREATIVE_FREEDOM.md)
- [Creative Receipts: printer, guest tools, authorization, deployment](print_station/CREATIVE_RECEIPTS.md)
- [LED strip](print_station/LEDS.md)
- [Phone line](print_station/PHONE.md)
- [Hardware checks](print_station/PHYSICAL_TESTING.md)

`nfc/` and `scripts/` hold the client for the PT35 handheld. It needs the reader modules `nfcv_scan.py` and `nfcv_dump.py` from the [PT35 repository](https://github.com/DakotaWolfi/pt35), expected in `~/pt35/nfc` (or set `PT35_NFC`).

### New Wi-Fi from the PT35

The **Setup** tab of the PT35 app puts the station on another Wi-Fi over NFC, so it needs no network and no keyboard on the station. Fill it in anywhere: the PT35 searches with its own Wi-Fi (*Search* repeats it) and fills in the password of networks it knows. Then press *Connect* and hold the PT35 on the tag. A window shows each step: it looks for the tag, needs five good tests in a row, sends the settings, and waits for the result. After sending, the PT35 may leave the tag; *Read* shows later how it went.

- Only the paired PT35 can do this. The password is encrypted with the pairing key and is never on a command line.
- If the new Wi-Fi does not work, the station returns to the one it had. Known networks stay saved.
- For networks with user and password (EAP-TTLS/PAP, as on the Chaos Communication Congress) the server name is checked, so a fake access point does not get the password.
- *Let people on this Wi-Fi print* opens the guest page to the network the station's Wi-Fi is in, for events that hand out public addresses. It is sent with *Connect*, or alone with *Send*. While it is on, everybody needs the code from the display, and ten wrong codes block an address for ten minutes. The admin page is not affected. Off by default.
- Without network time, the station takes the time from the PT35.
- The HTTPS admin page (`https://<address> {` in `/etc/caddy/Caddyfile`) follows the station's address. The first version is kept as `Caddyfile.before-nfc-setup`.

On the PT35: clone this repository to `~/print-pet`, then run `bash ~/print-pet/scripts/install_print_pet_gui.sh`.

## On the station

The checkout is `/home/jenna/print-pet`. `main` is what the station should run: it checks for updates every 30 minutes, and only while `main` is checked out. Try new things on a branch.

Tests: `python -m unittest discover -s tests` in `print_station`.

## Pictures

| | |
|---|---|
| ![Front of the Print Pet, the wolf on its display greets the Collar Pet](docs/images/front.jpg) | ![LED strip along the side and front edge](docs/images/led-strip.jpg) |
| The wolf greets the Collar Pet, with a heart above its head. The NFC tag is under the symbol. | The LED strip runs along the side and the front. |
| ![Collar Pet on top of the Print Pet, both showing their wolf](docs/images/collar-pet-visit.jpg) | ![Orange Pi on the back with the wires to display, NFC tag and LED strip](docs/images/back-wiring.jpg) |
| Two wolves: the Collar Pet's display above, the Print Pet's below. | The Orange Pi sits on the back of the printer. |

![Underside of the printer with the cables between the Orange Pi and the printer](docs/images/underside.jpg)

*Short cables connect the Orange Pi to the printer.*

## History

Until December 2026 this lived in the PT35 repository. The history was moved along. `print_station/move_from_pt35.sh` switches an existing station over.

## Related

[Collar Pet](https://github.com/DakotaWolfi/collar-pet) · [PT35](https://github.com/DakotaWolfi/pt35)
