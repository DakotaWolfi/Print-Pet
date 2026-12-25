"""Exercise monochrome Print Pet layouts without touching the SPI panel."""
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

import PIL.Image  # before the patch below, which forgets modules loaded inside it

with patch.dict(sys.modules,{"epaper_test":types.SimpleNamespace(Epaper=object)}):
    from display_epaper import render, wolf

BASE={"printer_ok":True,"printing":False,"activity":"idle",
      "guest_url":"","challenge_code":"","queue":0,"printed":0,
      "nfc_paired":False,"pair_armed":False,"dry_run":False}

class DisplayLayoutTests(unittest.TestCase):
    def test_monochrome_size_and_rotation(self):
        img=render(BASE,rotation=0)
        self.assertEqual(img.size,(250,122))
        self.assertEqual(img.mode,"1")
        rotated=render(BASE,rotation=180)
        self.assertEqual(rotated.size,(250,122))
        self.assertEqual(rotated.tobytes(),img.rotate(180).tobytes())

    def test_pet_reacts_to_activity(self):
        idle=render(BASE,rotation=0).tobytes()
        for action in ("web","nfc","pair","web_print","nfc_print",
                       "printing","printed","error"):
            with self.subTest(action=action):
                state=dict(BASE,activity=action)
                self.assertNotEqual(idle,render(state,rotation=0).tobytes())

    def test_web_code_renders_without_nfc_pairing(self):
        plain=render(BASE,rotation=0).tobytes()
        with_code=render(dict(BASE,challenge_code="123456"),rotation=0).tobytes()
        self.assertNotEqual(plain,with_code)

    def test_scannable_qr_and_digits_share_rotated_code(self):
        import zxingcpp
        url = "http://192.168.200.7:8767/"
        for code in ("123456", "320415", ""):
            with self.subTest(code=code):
                screen = render(dict(BASE, guest_url=url, challenge_code=code), rotation=0)
                code_image = screen.crop((175, 20, 250, 95)).convert("L")
                decoded = zxingcpp.read_barcode(code_image)
                self.assertIsNotNone(decoded)
                self.assertEqual(decoded.text, url + ("#code=" + code if code else ""))

class WolfTests(unittest.TestCase):
    def test_every_state_has_its_own_drawn_face(self):
        import re
        import wolf_face
        source=(Path(__file__).resolve().parents[1]/"display_epaper.py").read_text(encoding="utf-8")
        faces=set(re.findall(r'": ?\("([a-z]+)", ?"[A-Z]+"',source))
        self.assertIn("worried",faces)
        self.assertLessEqual(faces,set(wolf_face.FACES))

    def test_wolf_fits_its_column(self):
        import wolf_face
        for face in wolf_face.FACES:
            for pose in (None,1,2,3):
                image=wolf(face,pose)
                self.assertEqual((image.size,image.mode),((69,73),"1"))
                black=image.histogram()[0]
                self.assertTrue(800<black<2600,(face,pose,black))

    def test_idle_wolf_moves_only_with_its_pose(self):
        frames={render(dict(BASE,pose=n),rotation=0).tobytes() for n in range(30)}
        self.assertGreater(len(frames),20)
        self.assertEqual(render(dict(BASE,pose=7)).tobytes(),render(dict(BASE,pose=7)).tobytes())

    def test_without_personality_nothing_moves(self):
        quiet=dict(BASE,personality=False)
        self.assertEqual(render(dict(quiet,pose=1)).tobytes(),render(dict(quiet,pose=2)).tobytes())

if __name__=="__main__":unittest.main()
