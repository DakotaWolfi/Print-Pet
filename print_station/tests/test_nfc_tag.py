import contextlib
import io
import types
import unittest
from unittest import mock
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import nfc_tag

class NdefUrlTests(unittest.TestCase):
    def test_uri_record(self):
        data=nfc_tag.format_ndef("http://192.168.200.7:8767/")
        self.assertEqual(data[0],3)
        self.assertEqual(data[2:4],bytes([0xD1,0x01]))
        self.assertEqual(data[5:7],bytes([0x55,0]))
        self.assertTrue(data.endswith(b"\xfe"))
    def test_reject_admin_https_and_password(self):
        for u in ("https://192.168.200.7/","http://bob:pw@192.168.1.4:8767/"):
            with self.assertRaises(ValueError):
                nfc_tag.format_ndef(u)

class Chip:
    """ST25DV16K as far as nfc_tag.py uses it: refuses EEPROM writes while the mailbox is on."""
    def __init__(self, mailbox=1, busy=0):
        self.memory = bytearray(256)
        self.memory[:4] = bytes([0xE1, 0x40, 0x40, 0x00])
        old = nfc_tag.format_ndef("http://10.0.0.1:8767/")
        self.memory[4:4+len(old)] = old
        self.mailbox = mailbox | busy
        self.fail_at = set()
        self.calls = 0
        self.dead = False
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def i2c_rdwr(self, *msgs):
        self.calls += 1
        if self.calls in self.fail_at: raise OSError(22, "Invalid argument")
        out = msgs[0].data
        address = out[0] << 8 | out[1]
        if len(msgs) == 2:
            n = msgs[1].length
            msgs[1].data = [self.mailbox] if address == 0x2006 else list(self.memory[address:address+n])
        elif address == 0x2006:
            self.mailbox = out[2]
        elif self.mailbox & 1 or self.dead:
            raise OSError(22, "Invalid argument")
        else:
            self.memory[address] = out[2]

class Message:
    def __init__(self, data=(), length=0): self.data, self.length = list(data), length
    def __iter__(self): return iter(self.data)
    @classmethod
    def write(cls, slave, data): return cls(data)
    @classmethod
    def read(cls, slave, n): return cls(length=n)

class SyncTests(unittest.TestCase):
    URL = "http://151.218.232.227:8767/"
    def sync(self, chip, write=True):
        fake = types.SimpleNamespace(SMBus=lambda n: chip, i2c_msg=Message)
        with mock.patch.dict(sys.modules, smbus2=fake), mock.patch.object(nfc_tag.time, "sleep"), \
                mock.patch.object(nfc_tag.Path, "write_bytes"), mock.patch.object(nfc_tag.Path, "chmod"), \
                contextlib.redirect_stdout(io.StringIO()):
            return nfc_tag.sync(0, self.URL, write)
    def written(self, chip):
        new = nfc_tag.format_ndef(self.URL)
        return bytes(chip.memory[4:4+len(new)]) == new
    def test_writes_although_the_mailbox_is_on(self):
        chip = Chip()
        self.assertTrue(self.sync(chip))
        self.assertTrue(self.written(chip))
        self.assertEqual(chip.mailbox, 1)
        self.assertFalse(self.sync(chip))          # already current: no second write
    def test_mailbox_that_was_off_stays_off(self):
        chip = Chip(mailbox=0)
        self.assertTrue(self.sync(chip))
        self.assertEqual(chip.mailbox, 0)
    def test_waiting_message_is_not_lost(self):
        chip = Chip(busy=4)
        before = bytes(chip.memory)
        with self.assertRaises(RuntimeError): self.sync(chip)
        self.assertEqual((bytes(chip.memory), chip.mailbox), (before, 5))
    def test_short_refusals_are_retried(self):
        chip = Chip()
        chip.fail_at = set(range(6, 60, 7))
        self.assertTrue(self.sync(chip))
        self.assertTrue(self.written(chip))
        self.assertEqual(chip.mailbox, 1)
    def test_mailbox_comes_back_after_an_error(self):
        chip = Chip()
        chip.dead = True
        with self.assertRaises(OSError): self.sync(chip)
        self.assertEqual(chip.mailbox, 1)
    def test_dry_run_changes_nothing(self):
        chip = Chip()
        before = bytes(chip.memory)
        self.assertFalse(self.sync(chip, write=False))
        self.assertEqual((bytes(chip.memory), chip.mailbox), (before, 1))

if __name__=="__main__":unittest.main()
