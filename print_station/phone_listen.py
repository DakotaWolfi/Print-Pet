"""Speech recognition for the phone line, on this machine only.

Runs as a separate process in its own Python environment (see install_phone.sh), so the
phone line itself needs no extra packages and survives a crash in here.
In: 4 bytes length, then 16 bit samples at 16 kHz. Out: one JSON line per recording.
Nothing is written to disk.
"""
import json
import os
import struct
import sys


def main():
    model_path, threads = sys.argv[1], int(sys.argv[2])
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    os.dup2(2, 1)  # libraries may print, only answers belong on the real output
    os.environ["HF_HUB_OFFLINE"] = "1"
    import numpy
    from faster_whisper import WhisperModel
    model = WhisperModel(model_path, device="cpu", compute_type="int8", cpu_threads=threads, local_files_only=True)
    print(json.dumps({"ready": True}), file=out, flush=True)
    while True:
        head = sys.stdin.buffer.read(4)
        if len(head) < 4:
            return
        data = sys.stdin.buffer.read(struct.unpack("<I", head)[0])
        audio = numpy.frombuffer(data, dtype="<i2").astype("float32") / 32768
        try:
            language = None
            if len(audio) >= 1600:
                _, _, every = model.detect_language(audio)
                chance = dict(every)
                language = max(("en", "de"), key=lambda name: chance.get(name, 0))
            segments, _ = model.transcribe(
                audio, language=language, beam_size=2, temperature=0.0, condition_on_previous_text=False,
                without_timestamps=True, max_new_tokens=80, vad_filter=False,
                initial_prompt="AWOO fine. Offender and offence." if language == "en" else "AWOO-Bußgeld. Täter und Vergehen.")
            segments = list(segments)
            text = " ".join(part.text.strip() for part in segments if part.no_speech_prob < 0.8).strip()
            answer = {"text": text, "language": language}
        except Exception as exc:  # the next caller gets another chance
            answer = {"text": "", "error": type(exc).__name__}
        print(json.dumps(answer), file=out, flush=True)


if __name__ == "__main__":
    main()
