# Print Pet LED strip

76 WS2812B LEDs (2 × 2 mm) in one strip, showing what the pet is doing. Three wires, no extra parts.

## Wiring

| Strip | Orange Pi Zero 3W physical pin |
| --- | --- |
| 5V | **2** (or 4) |
| GND | **6** |
| DIN | **26** |

Pins 2, 4 and 6 are in the outer row at the pin 1 end. Pin 26 is in the same row, eighth from the other end. Connect to the strip end marked **DIN**, with the arrows pointing away from the wires. Shut the Pi down before connecting.

**Not yet tested on the station.** The pin functions come from Orange Pi's own sources. Run the test below first.

## Install

```bash
cd ~/pt35/print_station
sudo bash install_leds.sh
sudo poweroff
```

Connect the strip and start the Pi. The LEDs start on their own. The installer checks the pin change against the Pi's real boot files first and changes nothing if it does not fit.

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

## Settings

Optional, in the `leds` section of `config.json`. Afterwards run `sudo systemctl restart fmi-print-leds`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `brightness` | `0.25` | 0 to 1 |
| `max_milliamps` | `500` | Dims the strip when the estimate goes above this |
| `reverse` | `false` | Run the animation the other way |
| `count` | `76` | At most the `led_count` in `print-pet-leds.dts` |

The strip shares the Pi's power supply. All 76 LEDs at full white could take up to about 2.8 A, so the software keeps the estimate at 0.5 A. Raise `max_milliamps` only if the supply has that much to spare. The Pi restarting when the LEDs get bright means the supply is too weak.

## Colours

| State | Light |
| --- | --- |
| Ready | Dim teal |
| Web visitor / web receipt | Blue |
| NFC / NFC receipt / pairing | Purple |
| Receiving artwork / checking artwork | Teal running light / rainbow |
| Printing | White running light |
| Printed | Green |
| Paper low / paper empty | Amber / orange |
| Cover open, printer fault or print error | Red |
| Station app not answering | Dim amber |

## Why pin 26

WS2812B data needs pulses of about 0.3 µs. A program on Linux gets interrupted far longer than that, so bit-banging from an ordinary pin flickers. The A733 has a WS2812 controller that creates the signal in hardware, and pin 26 is the only header pin it reaches. The overlay takes that pin from an unused second SPI3 chip select. The e-paper keeps its own pins.

The driver logs several lines per frame, so most states are steady colours and only short events move.

## Undo

```bash
sudo systemctl disable --now fmi-print-leds
sudo sed -i '/^user_overlays=/ s/ *print-pet-leds//' /boot/orangepiEnv.txt
sudo reboot
```

If the Pi does not boot, make the same edit to `orangepiEnv.txt` from another computer. The original is beside it as `orangepiEnv.txt.before-leds`.

Sources: [pin table](https://github.com/orangepi-xunlong/wiringOP/blob/next/wiringPi/wiringPi.c) (`physToGpio_ZERO_3_W`), [kernel](https://github.com/orangepi-xunlong/linux-orangepi/tree/orange-pi-6.6-sun60iw2) (`sun60i-a733-orangepi-zero3w.dts`, `pinctrl-sun60iw2.c`, `ledc-sunxi.c`).
