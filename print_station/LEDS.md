# Print Pet LED strip

76 WS2812B LEDs (2 × 2 mm) in one strip, showing what the pet is doing. Three wires, no extra parts.

## Wiring

| Strip | Orange Pi Zero 3W physical pin |
| --- | --- |
| 5V | **2** (or 4) |
| GND | **6** |
| DIN | **26** |

Pins 2, 4 and 6 are in the outer row at the pin 1 end. Pin 26 is in the same row, eighth from the other end. Connect to the strip end marked **DIN**, with the arrows pointing away from the wires. Shut the Pi down before connecting.

Working on the station since 24 December 2026.

## Install

```bash
cd ~/print-pet/print_station
sudo bash install_leds.sh
sudo poweroff
```

Connect the strip and start the Pi. If the strip is already connected, `sudo reboot` is enough. The LEDs start on their own. Running the installer again is safe; it does that after an update without needing a reboot. The installer checks the pin change against the Pi's real boot files first and changes nothing if it does not fit.

## Test

```bash
sudo systemctl stop fmi-print-leds
sudo python3 led_strip.py --test
sudo systemctl start fmi-print-leds
```

The strip shows red, green, blue, then one white LED walks from LED 1 to LED 76.

| What you see | Fix |
| --- | --- |
| `LED controller not enabled` | Run `install_leds.sh` and reboot |
| Nothing lights up | Check DIN is on pin 26 and at the arrow start of the strip |
| Red and green swapped | Set `order` to `"RGB"` |
| Flicker or wrong colours | Shorten the data wire and check GND |
| `LED controller transfer failed` | Reboot. The vendor driver does not recover by itself |

## Change effects

Open **Settings** in the admin page and unlock it. The **LED strip** card has on/off, brightness, speed, power limit, direction, and an effect and colour for every state. **Try** shows one row on the strip for 8 seconds without saving. Saved changes appear about a second later, without a restart.

Two settings are only in the `leds` section of `config.json`: `count` (76, at most the `led_count` in `print-pet-leds.dts`) and `order` (`"GRB"`).

## Power

The strip shares the Pi's power supply. All 76 LEDs at full white could take up to about 2.8 A, so the software keeps the estimate at 0.5 A. Raise the power limit only if the supply has that much to spare. The Pi restarting when the LEDs get bright means the supply is too weak.

## Default effects

| State | Light |
| --- | --- |
| Ready | Breathing teal |
| Web visitor / web receipt | Blue wave / blue fill |
| NFC tap / NFC receipt / pairing | Purple tail wag / purple fill / purple theatre lights |
| Receiving / checking artwork | Teal running light / rainbow |
| Printing / printed | White running light / green twinkle |
| Paper low / paper empty | Amber / orange warning flashes over the normal light |
| Print error / printer fault | Red heartbeat / red warning flashes over the normal light |
| Station not answering | Dim amber |
| Collar Pet arrives / nearby | Confetti / the same animation as on the collar, see [FRIEND.md](FRIEND.md) |

## Warnings

The normal animation keeps running, and the warning is blended over it: two flashes from the middle to both ends every four seconds. Paper low also shows while somebody uses the website, but not while something prints, because the printer needs the power. Any effect with its own colour works as a warning: where it is bright you see the warning, where it is dark the normal light.

## Why pin 26

WS2812B data needs pulses of about 0.3 µs. A program on Linux gets interrupted far longer than that, so bit-banging from an ordinary pin flickers. The A733 has a WS2812 controller that creates the signal in hardware, and pin 26 is the only header pin it reaches. The overlay takes that pin from an unused second SPI3 chip select. The e-paper keeps its own pins.

The driver logs about seven kernel lines per frame and cannot be silenced, and `/var/log` is a 50 MB RAM disk. The installer therefore adds two small files that drop exactly those lines. Kernel messages are then only in `/var/log/kern.log`, no longer in `journalctl -k`. Without these files, effects stop moving after 20 seconds.

## Undo

```bash
sudo systemctl disable --now fmi-print-leds
sudo sed -i '/^user_overlays=/ s/ *print-pet-leds//' /boot/orangepiEnv.txt
sudo rm /etc/rsyslog.d/00-print-pet-leds.conf /etc/systemd/journald.conf.d/print-pet-leds.conf
sudo reboot
```

If the Pi does not boot, make the same edit to `orangepiEnv.txt` from another computer. The original is beside it as `orangepiEnv.txt.before-leds`.

Sources: [pin table](https://github.com/orangepi-xunlong/wiringOP/blob/next/wiringPi/wiringPi.c) (`physToGpio_ZERO_3_W`), [kernel](https://github.com/orangepi-xunlong/linux-orangepi/tree/orange-pi-6.6-sun60iw2) (`sun60i-a733-orangepi-zero3w.dts`, `pinctrl-sun60iw2.c`, `ledc-sunxi.c`).
