"""move_from_pt35.sh on a fake station: only root, systemd and the web request are stand-ins."""
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "move_from_pt35.sh"
UNIT = "[Service]\nWorkingDirectory=/home/jenna/pt35/print_station\nExecStart=/usr/bin/python3 /home/jenna/pt35/print_station/app.py\n"


@unittest.skipUnless(sys.platform == "linux", "runs on the station")
class MoveTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.old = self.root / "home/jenna/pt35/print_station"
        self.new = self.root / "home/jenna/print-pet/print_station"
        self.units = self.root / "etc/systemd/system"
        for path in (self.old / ".private", self.old / "assets/wolves", self.old / ".venv/bin", self.old / ".venv/preview",
                     self.new, self.units, self.root / "bin"):
            path.mkdir(parents=True)
        (self.old / "config.json").write_text("{}")
        (self.old / "config.json").chmod(0o600)
        (self.old / ".private/key").write_text("k")
        (self.old / "assets/wolves/wolf_idle.png").write_text("w")
        (self.old / ".venv/bin/pip").write_text("#!/home/jenna/pt35/print_station/.venv/bin/python3\n")
        (self.new / "app.py").write_text("")
        self.receipt("printed")
        for name in ("station", "leds", "update"):
            (self.units / f"fmi-print-{name}.service").write_text(UNIT)
        (self.units / "other.service").write_text(UNIT)
        self.command("id", "echo 0")
        self.command("systemctl", f'echo "$@" >> {self.root}/calls\nif [ "$1" = is-active ]; then case "$3" in *station*|*leds*|*timer) ;; *) exit 3;; esac; fi')
        self.command("curl", "exit 0")

    def command(self, name, body):
        path = self.root / "bin" / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def receipt(self, state):
        db = sqlite3.connect(self.old / "print_history.sqlite3")
        db.execute("CREATE TABLE IF NOT EXISTS receipts(state TEXT)")
        db.execute("INSERT INTO receipts VALUES (?)", (state,))
        db.commit()
        db.close()

    def move(self):
        env = {**os.environ, "MOVE_ROOT": str(self.root), "MOVE_WAIT": "0", "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}"}
        return subprocess.run(["bash", str(SCRIPT)], env=env, capture_output=True, text=True, timeout=60)

    def calls(self):
        return (self.root / "calls").read_text() if (self.root / "calls").exists() else ""

    def test_moves_everything_and_keeps_the_old_folder(self):
        before = sorted((str(p.relative_to(self.old)), p.stat().st_size) for p in self.old.rglob("*"))
        result = self.move()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.new / "config.json").stat().st_mode & 0o777, 0o600)
        for name in (".private/key", "assets/wolves/wolf_idle.png"):
            self.assertTrue((self.new / name).exists())
        self.assertEqual((self.new / "print_history.sqlite3").read_bytes(), (self.old / "print_history.sqlite3").read_bytes())
        self.assertIn("/home/jenna/print-pet/", (self.new / ".venv/bin/pip").read_text())
        for name in ("station", "leds", "update"):
            self.assertNotIn("pt35", (self.units / f"fmi-print-{name}.service").read_text())
        self.assertEqual((self.units / "other.service").read_text(), UNIT)
        self.assertEqual(before, sorted((str(p.relative_to(self.old)), p.stat().st_size) for p in self.old.rglob("*")))
        self.assertIn("stop fmi-print-station.service", self.calls())
        self.assertNotIn("start fmi-print-nfc.service", self.calls())        # was not running before
        self.assertEqual(self.move().returncode, 1)                          # a second time changes nothing

    def test_goes_back_when_the_station_does_not_answer(self):
        self.command("curl", "exit 7")
        result = self.move()
        self.assertEqual(result.returncode, 1)
        self.assertIn("as before", result.stdout)
        self.assertEqual((self.units / "fmi-print-station.service").read_text(), UNIT)
        self.assertTrue(self.calls().rstrip().endswith("start fmi-print-update.timer"), self.calls())

    def test_waits_for_receipts(self):
        self.receipt("queued")
        result = self.move()
        self.assertEqual(result.returncode, 1)
        self.assertIn("still waiting", result.stdout)
        self.assertEqual(self.calls(), "")


if __name__ == "__main__":
    unittest.main()
