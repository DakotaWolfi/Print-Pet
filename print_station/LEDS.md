# Print Pet LED strip

76 WS2812-2020 LEDs (2 × 2 mm) in one strip, showing what the pet is doing. `led_strip.py` runs as its own service. If it stops, printing, NFC and the e-paper carry on.

**Not yet tested on the station.** The pin functions come from Orange Pi's own sources and the data encoding is covered by tests, but run the [wiring test](#test) before closing the case.

## Where to connect it

| Signal | Orange Pi Zero 3W physical pin | Goes to |
| --- | --- | --- |
| LED data (SPI3 MOSI, PE2) | **19** (shared with the e-paper DIN) | 74AHCT125 pin 2 (1A) |
| LED gate (SPI3 CS1, PE4) | **26** | 74AHCT125 pin 1 (1OE) |
| Ground | **20** or **25** | 74AHCT125 pin 7, strip GND and 5 V supply ground |

Leave the e-paper wire on pin 19 and add a second one beside it.

> **Do not connect the strip straight to pin 19.** The e-paper uses that wire too, so every screen refresh would show as random colours. The buffer opens only while pin 26 is low, which happens only during LED data.

```text
Pi 19 (MOSI) ──┬── e-paper DIN (existing)
               └── 2  1A ┐
Pi 26 (CS1) ──┬─── 1  1OE│ 74AHCT125   3  1Y ──┬──[330 Ω]── strip DIN
           [10 kΩ]       │ 14 = 5 V            │
              │          │  7 = GND         [10 kΩ]
          Pi 3.3 V       ┘                     │
          (pin 17)                            GND

5 V supply ──┬── strip 5V      1000 µF (6.3 V or higher) across strip 5V and GND
             └── 74AHCT125 pin 14      100 nF across pins 14 and 7
```

- Tie the unused enables (74AHCT125 pins 4, 10, 13) to 5 V and the unused inputs (5, 9, 12) to GND.
- The buffer also fixes the voltage. At 5 V, the LED datasheet asks for a data high of at least 0.7 × VDD = 3.5 V, and the Pi gives 3.3 V. Use an **AHCT** or **HCT** part. AHC and HC parts have the same problem as the bare LED.
- Data enters at **DIN**. Follow the arrows on the strip.
- Keep the wire from the buffer to the first LED short, ideally under 15 cm.

### Pins already in use

| Physical pins | Used by |
| --- | --- |
| 3, 5 | NFC tag, I2C bus 0 |
| 7 | NFC tag GPO |
| 15, 22, 35 | E-paper DC, RST, BUSY |
| 19, 23, 24 | E-paper SPI3 MOSI, clock, CS0 |

## Power

Give the strip its own 5 V feed and join the grounds. Do not run it from the Pi's 5 V pins.

| | Current for 76 LEDs |
| --- | --- |
| Full white, 5 mA per colour (WS2812-2020 V1.0 datasheet) | about 1.2 A |
| Full white, 12 mA per colour (newer revisions) | about 2.8 A |
| Default software limit | 0.8 A |

Use a 5 V, 3 A supply. The software limit is an estimate that dims bright frames. It is not a fuse, so fit a 3 A fuse in the strip's 5 V wire. If the far end looks reddish, feed 5 V and GND into that end too.

## Where to mount it

Start the strip (LED 1, DIN) close to the Orange Pi and run it as one line around the front edge, ending at the paper slot. The printing animation travels from LED 1 to LED 76, so it then runs towards the paper. If DIN has to be at the paper slot, set `reverse` to `true`. A diffuser a few millimetres above the LEDs hides the individual dots. Keep the strip away from the printer's paper path and cutter.

## Install

`/dev/spidev3.1` must exist. The stock `spi3-cs0-cs1-spidev` overlay that enables the e-paper's `/dev/spidev3.0` normally creates both.

```bash
ls -l /dev/spidev3.0 /dev/spidev3.1
```

Add this section to the private `print_station/config.json`:

```json
"leds": {
  "enabled": true,
  "count": 76,
  "brightness": 0.25,
  "max_milliamps": 800,
  "reverse": false,
  "order": "GRB"
}
```

### Test

```bash
cd ~/pt35/print_station
sudo python3 led_strip.py --test
```

The whole strip shows red, green, then blue. One white LED then walks from LED 1 to LED 76.

| What you see | Fix |
| --- | --- |
| Nothing | Check 5 V at the strip, DIN direction, common ground, and that pin 26 goes to 74AHCT125 pin 1 |
| Red and green swapped | Set `order` to `"RGB"` |
| Flicker or random colours | Check the ground, the 330 Ω resistor, and that the buffer is AHCT or HCT |
| Flashes when the e-paper refreshes | The strip is getting pin 19 directly, or 1OE is tied to GND |
| Walk stops early | Set `count`, or check the solder joint after the last working LED |

### Start at boot

```bash
sudo install -m 0644 fmi-print-leds.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now fmi-print-leds
journalctl -u fmi-print-leds -n 20 --no-pager
```

The service restarts together with `fmi-print-station`. After changing the `leds` settings, run `sudo systemctl restart fmi-print-leds`.

## Colours

| State | Light |
| --- | --- |
| Ready | Slow blue-teal breathing |
| Web visitor / web receipt | Blue running light |
| NFC / NFC receipt / pairing | Purple |
| Receiving artwork / checking artwork | Teal running light / rainbow |
| Printing | White running light |
| Printed | Green |
| Paper low | Slow amber breathing |
| Paper empty | Orange breathing |
| Cover open, printer fault or print error | Red breathing |
| Station app not answering | Dim amber breathing |

## Why not pin 26 alone?

PE4 on pin 26 can also be driven by the A733's own LED controller. That needs a custom boot overlay that takes the pin away from SPI3. In Orange Pi's 6.6 driver (`bsp/drivers/ledc/ledc-sunxi.c`), each frame writes several kernel log lines, and a failed transfer leaves its error flag set. SPI avoids both and uses the kernel as shipped.

Sources: [wiringOP pin table](https://github.com/orangepi-xunlong/wiringOP/blob/next/wiringPi/wiringPi.c) (`physToGpio_ZERO_3_W`), [Orange Pi kernel](https://github.com/orangepi-xunlong/linux-orangepi/tree/orange-pi-6.6-sun60iw2) (`sun60i-a733-orangepi-zero3w.dts`, `pinctrl-sun60iw2.c`), [WS2812-2020 datasheet](https://cdn.shopify.com/s/files/1/2386/9605/files/WS2812-2020_V1.0_EN.pdf).
