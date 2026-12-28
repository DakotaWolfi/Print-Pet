# Print Pet phone line

**Not finished:** never tried with a real phone server or on the Orange Pi yet. See [PHONE_HANDOVER.md](PHONE_HANDOVER.md).

Call an extension, say who did what, and the Print Pet prints an AWOO fine with your number on it. Optional and separate: it uses the print station like any other guest, and nothing else depends on it.

## What a call sounds like

1. The wolf greets and says that the phone number will be printed.
2. After the tone: *"Max, for stealing snacks"*, then `#` or a short silence. English and German work.
3. The Print Pet repeats what it understood. `1` prints, `2` tries again.

`0` leads to the keypad menu with five fixed offences. It also takes over when speech recognition is not installed, crashes, or understood nothing twice.

| Receipt line | Content |
| --- | --- |
| Offender, Offence | What was understood, or `Suspicious Wolf` without a name |
| Issued by | `Phone 1234`, or `Phone, number withheld` |
| Text | What the caller said, word for word |
| Fine | The default amount from the settings |

## Install

1. Register a SIP extension for the event in [GURU3](https://guru3.eventphone.de/). Server and password are under *My Extensions*, key icon.
2. On the station:

```bash
cd ~/print-pet/print_station
sudo bash install_phone.sh
```

It asks for server, extension and password, tests voice, speech recognition and login, and starts the service. Without a fast network, `sudo bash install_phone.sh --no-speech` installs only the keypad menu; run it again later without the option to add speech.

| Command | Does |
| --- | --- |
| `sudo systemctl stop fmi-print-phone` | Off until the next start |
| `sudo systemctl disable --now fmi-print-phone` | Off for good |
| `sudo bash install_phone.sh --remove` | Removes the phone line, its password and the speech files |
| `python3 phone.py --setup` | Other extension or voice, then `sudo systemctl restart fmi-print-phone` |
| `journalctl -u fmi-print-phone -n 20` | What it is doing |

## Privacy

- Speech recognition runs on the Orange Pi. No audio leaves it, and recordings are never written to disk.
- The service's log contains no phone numbers and no spoken text.
- The printed fine and the station's print history contain the number and the text, like every other fine.

## Limits

- One call at a time, others hear the busy tone. Calls end after four minutes.
- Three fines per caller and hour (`calls_per_hour`). Callers who withhold their number share this allowance.
- All phone fines together count as one guest, so *Prints per hour and visitor* in the admin settings also limits them.
- While guests need the code from the display, each phone fine uses its own one-print pass. The code on the display does not change.

More settings are in `.private/phone.json`: `language` (`en` or `de`, the voice), `record_seconds`, `speech`, `threads`, and `login` if it differs from the extension.

## Technical

`phone_sip.py` is a small SIP client: UDP over IPv4, G.711 audio, keypad tones as telephone events, SIP INFO or audio tones. It accepts calls only from the phone server's own address. Encrypted calls (TLS, SRTP) are not supported. `phone_listen.py` runs Whisper in its own process and Python environment. The voice is eSpeak NG.
