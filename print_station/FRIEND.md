# Collar Pet as a friend

The Print Pet and the [Collar Pet](https://github.com/DakotaWolfi/collar-pet) notice each other over Bluetooth when they are a few metres apart. It is an extra: printing never waits for it, and without it the station works as before.

| | |
| --- | --- |
| LED strip | Confetti for 15 seconds, then the same animation as on the collar for as long as it is near. With music it dances in the colour theme of the collar's level meter, but not to the actual sound. Printing, visitors and problems take over and it returns afterwards. Any other effect can be chosen in the admin page; white stands for the colour of the collar's mood |
| E-paper | HELLO, FRIEND! COLLAR PET IS HERE! |
| Collar | Greets the Print Pet, and notices when it prints or runs out of paper |

The LEDs and the display only show it while the station is idle. Visitors, NFC, printing, low paper and errors always win. Effects can be changed in the admin page under **LED strip** (after the next restart of the station). White means "the colour of the mood".

## Install

```bash
cd ~/print-pet/print_station
sudo bash install_friend.sh
```

The print station is not restarted. If Bluetooth does not switch on, nothing is installed.

## Check and undo

```bash
journalctl -u fmi-print-friend -n 20
sudo systemctl disable --now fmi-print-friend
```

## How it works

`friend.py` runs on its own with low priority. Both pets broadcast two bytes each, a version and a state or mood. They never pair or connect, and nothing about guests or receipts is sent. In stealth the collar says "not here".

Bluetooth and Wi-Fi share one antenna, and guests print over Wi-Fi. So it listens only 3 seconds out of 10, and not at all while a receipt is received or printed. Arriving is noticed within about 10 seconds, leaving after 45. A new mood of a collar that is already here shows as soon as its broadcast is heard. Some broadcasts still get lost next to the Wi-Fi.

| Broadcast | Service data UUID | Bytes |
| --- | --- | --- |
| Print Pet | `8d13f2c0-27d7-4e31-9fd1-c0a1c011a002` | 1, index in `STATES` |
| Collar Pet | `8d13f2c0-27d7-4e31-9fd1-c0a1c011a003` | 1, index in `MOODS`, or 255 for "not here" |

The lists must stay the same in `friend.py` and in the collar's `pi/print_friend.py`. Add new entries only at the end.
