import contextlib
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import app
import graphics


class LowPowerTests(unittest.TestCase):
    def sent(self, **changes):
        conf = {**app.DEFAULT, "dry_run": False, "logo_enabled": False, "confirm_print": True, **changes}
        conn = MagicMock()
        printer = MagicMock(data={"ip": "10.88.77.30", "model": "TM-T88VI"})
        with patch.object(app, "print_wire", contextlib.nullcontext), patch.object(app, "printer", printer), \
                patch.object(app, "printer_recovery_required", return_value=False), \
                patch.object(app, "mark_printer_uncertain"), patch.object(app, "clear_printer_uncertain"), \
                patch.object(app, "connect_printer", return_value=(conn, {"ip": "10.88.77.30"})), \
                patch.object(app.printer_status, "confirm_process") as confirm:
            app.send_printer(b"artwork", conf)
        return conn.sendall.call_args[0][0], confirm.call_args.kwargs["timeout"]

    def test_commands_come_after_the_reset_and_before_the_artwork(self):
        raw, _ = self.sent(low_power_print=True)
        self.assertLess(raw.index(b"\x1b@"), raw.index(graphics.LOW_POWER))
        self.assertLess(raw.index(graphics.LOW_POWER), raw.index(b"artwork"))

    def test_normal_prints_are_unchanged_and_slow_ones_get_more_time(self):
        raw, normal = self.sent()
        self.assertNotIn(b"\x1d(K", raw)
        self.assertGreater(self.sent(low_power_print=True)[1], normal + 25)


if __name__ == "__main__":
    unittest.main()
