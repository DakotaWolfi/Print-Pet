"""Photo intake runs separately from the printer and returns bounded sources."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image, ImageDraw

WORKER=Path(__file__).resolve().parents[1]/"image_intake.py"

class ImageIntakeTests(unittest.TestCase):
    def setUp(self):
        self.directory=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.source=self.directory/"source"
        self.output=self.directory/"normalized"

    def run_worker(self,budget=12*1024*1024):
        result=subprocess.run([sys.executable,str(WORKER),str(self.source),str(self.output),str(budget)],
                              capture_output=True,check=True,text=True,timeout=100)
        return json.loads(result.stdout)

    def test_small_transparent_artwork_remains_exact(self):
        with Image.new("RGBA",(128,128),(255,255,255,0)) as img:
            ImageDraw.Draw(img).rectangle((0,0,63,63),fill=(0,0,0,255))
            img.save(self.source,format="PNG")
        data=self.run_worker()
        self.assertEqual(data,{"source_pixels":16384,"scaled":False})
        self.assertEqual(self.source.read_bytes(),self.output.read_bytes())

    def test_108_mp_jpeg_is_reduced_and_oriented(self):
        # Grayscale fixture keeps test generation memory modest; JPEG draft
        # decoding must still handle the same pixel count as a real phone.
        exif=Image.Exif()
        exif[274]=6
        with Image.new("L",(12000,9000),128) as img:
            img.save(self.source,format="JPEG",exif=exif)
        data=self.run_worker()
        self.assertEqual(data,{"source_pixels":108000000,"scaled":True})
        self.assertLessEqual(self.output.stat().st_size,12*1024*1024)
        with Image.open(self.output) as img:
            self.assertEqual(img.size,(3072,4096))
            img.load()

    def test_invalid_large_file_rejected_without_output(self):
        with self.source.open("wb") as stream:
            stream.truncate(13*1024*1024)
        self.assertIn("error",self.run_worker())
        self.assertFalse(self.output.exists())

    def test_alpha_survives_downscale(self):
        with Image.new("RGBA",(4200,100),(255,255,255,0)) as img:
            ImageDraw.Draw(img).rectangle((0,0,1000,99),fill=(0,0,0,255))
            img.save(self.source,format="PNG")
        self.assertTrue(self.run_worker()["scaled"])
        with Image.open(self.output) as img:
            self.assertEqual(img.width,4096)
            self.assertEqual(img.convert("RGBA").getpixel((0,0))[3],255)
            self.assertEqual(img.convert("RGBA").getpixel((4095,0))[3],0)

if __name__=="__main__":
    unittest.main()
