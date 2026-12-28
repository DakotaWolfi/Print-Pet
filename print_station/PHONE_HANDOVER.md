# Handover: phone line

State of 28 December 2026. Written for whoever continues, person or Claude. Delete this file when the phone line works.

## The task

Give the Print Pet a SIP extension at the 40C3. Callers say who did what, the Print Pet prints an AWOO fine with the caller's number. The owner's conditions:

- **Only add. Do not remove or change functions that already work.**
- Everything runs on the Orange Pi, including speech recognition.

[PHONE.md](PHONE.md) describes how it should work.

## Where it stands

Branch `feature/phone-line`, based on `feature/friend-reacts-directly` at `0d2d4e8`. `app.py` and all other existing code are unchanged. Only two lines in the READMEs were added; everything else is new files:

| File | Purpose |
| --- | --- |
| `phone_sip.py` | SIP client: login, calls, audio, keypad |
| `phone.py` | Conversation, voice, hand-off to the print station, `--setup`, `--check` |
| `phone_listen.py` | Speech recognition (faster-whisper, model `base`) in its own process |
| `install_phone.sh`, `fmi-print-phone.service` | Installation, `--no-speech`, `--remove` |
| `tests/test_phone.py` | Tests with a simulated phone server and the real print station code |

## Not tested yet

- A real phone server. Only a simulated one on localhost.
- Real speech recognition: neither the installation nor accuracy and speed. Tests use a stand-in.
- The eSpeak NG voice.
- `install_phone.sh`. Only its syntax was checked.
- Anything on the Orange Pi, and an actual printed fine.

## Next steps

1. **Newer firmware first.** If the laptop or the station has changes that are not on GitHub, commit and push them, then merge them into this branch. Do not install this branch over newer code, that would take functions away.
2. Run the tests: `python3 -m unittest discover -s tests` in `print_station`.
3. The owner registers a SIP extension in GURU3. Its page shows server and password. The owner types them into `--setup` themselves, on the station. They belong in no chat and no commit.
4. On the station, note the current branch and commit (`git status -sb; git log -1`) for the way back. Check that the queue is empty, then check out the merged branch in `~/print-pet`. The automatic update only works on `main` and pauses on any other branch.
5. `sudo bash install_phone.sh --no-speech` first. Call, use the keypad, print one fine. Then run it again without the option to add speech.
6. Check that web page, NFC, display and LEDs still work.

Way back: `sudo bash install_phone.sh --remove`, then check out the noted branch.

## Good to know

- Eventphone's public pages name neither codecs, keypad method nor encryption for the event network. If the login works but calls fail, start with `journalctl -u fmi-print-phone -n 50`. `no common audio format` means encryption or a codec other than G.711 is expected.
- The client is UDP only and IPv4 only.
- The `base` model is a guess for the Zero 3W. `python3 phone.py --check` prints the time for one sentence. If it is too slow, try `tiny`, or `"speech": false` in `.private/phone.json`.
- While guests need the code from the display, `phone.py` issues itself a one-print pass through `receipt_store.issue_pass`.
- All phone fines count as one visitor for the hourly limit in the admin settings.
- Useful next test: Asterisk in Docker or on GitHub's `ubuntu-24.04-arm` runner, calling the phone line with keypad and speech.
