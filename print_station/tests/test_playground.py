import json
import tempfile
import unittest
from pathlib import Path

import app
import calibration
import graphics
import pet_activity
import print_pass
import receipt_store
import studio_layout as studio
from test_studio import obj, design, image_from
from unittest.mock import patch


class PlaygroundTests(unittest.TestCase):
    def test_group_and_hidden_metadata_and_drawing_pixels(self):
        backdrop = obj("rectangle", "black", 100, 70, 100, 100, filled=True)
        layer = obj("drawing", "drawing", 100, 70, 40, 40, source_w=20, source_h=20,
                    name="Workshop doodle", group="test-group", strokes=[
                        {"mode":"white","weight":5,"points":[2,10,17,10]},
                        {"mode":"erase","weight":5,"points":[10,10]}])
        hidden = obj("rectangle", "hidden", 100, 400, 100, 100, group="test-group", filled=True, hidden=True, locked=True)
        doc = json.loads(json.dumps(design(backdrop,layer,hidden)))
        normalized, bitmap = studio.compose(doc, app.DEFAULT)
        self.assertEqual(bitmap.height, 120)
        self.assertEqual(bitmap.getpixel((87,70)), 255)
        self.assertEqual(bitmap.getpixel((100,70)), 0)
        self.assertEqual(normalized["objects"][1]["name"], "Workshop doodle")
        self.assertTrue(normalized["objects"][2]["locked"])
        self.assertEqual(normalized["objects"][2]["group"], "test-group")
        self.assertNotIn("hidden", studio.compose(doc,app.DEFAULT,preview=True)["tiles"])
        clean, _ = studio.compose(design(dict(layer, rotation=90)), app.DEFAULT)
        self.assertEqual(clean["objects"][0]["strokes"],layer["strokes"])
        with self.assertRaises(ValueError):
            studio.compose(design(dict(layer, strokes=[{"mode":"black","weight":90,"points":[0,0]}])), app.DEFAULT)

    def test_original_stickers_local_typography_and_authoritative_preview(self):
        sticker = obj("sticker", "asset", 70, 55, 70, 70, sticker="Wolf paw")
        text = obj("text", "title", 160, 120, 240, 54, text="Studio 40C3", font="headline",
                   italic=True, white_text=True, outline=2, letter_spacing=3)
        for mode in ("modern","legacy"):
            conf = dict(app.DEFAULT, graphics_mode=mode)
            doc, raster = studio.compose(design(sticker,text),conf)
            preview = studio.compose(doc,conf,preview=True)
            self.assertEqual(image_from(preview["image"]).tobytes(),graphics.thermal_preview(raster,mode).tobytes())
            self.assertGreater(image_from(preview["tiles"]["asset"]).getchannel("A").histogram()[255],100)
            self.assertTrue(doc["objects"][1]["italic"])
            self.assertGreater(len(studio.encode(raster,mode)),raster.height)
        self.assertNotIn("http", json.dumps(studio.playground_art.STICKERS))

    def test_curated_stickers_have_binary_ink_and_real_transparency(self):
        art = studio.playground_art
        self.assertGreaterEqual(len(art.BITMAPS), 18)
        for name in art.BITMAPS:
            with self.subTest(name=name):
                image = art.artwork_tile({"type":"sticker", "sticker":name, "w":136, "h":112})
                colors = {color for _,color in image.getcolors()}
                self.assertIn((0,0,0,255), colors)
                self.assertIn((255,255,255,0), colors)
                self.assertTrue(all(color[3] in (0,255) and color[0] in (0,255) for color in colors))
        sticker = dict(obj("sticker", "hacker", 100, 125, 130, 100, sticker="Hacker wolf"), rotation=90)
        clean, bitmap = studio.compose(design(sticker), app.DEFAULT)
        for mode in ("modern", "legacy"):
            self.assertTrue(studio.encode(bitmap, mode))
            self.assertEqual(clean["objects"][0]["sticker"],"Hacker wolf")

    def test_all_calibration_modes_and_data_matrix_advice(self):
        charts = [{"chart":name} for name in ("image","thermal","ruler")]
        charts += [{"chart":"barcode","format":kind,"modules":[2,3]} for kind in calibration.BARCODE_NAMES]
        for chart in charts:
            with self.subTest(chart=chart):
                design = calibration.make_chart(chart,app.DEFAULT)
                for mode in ("modern","legacy"):
                    conf = dict(app.DEFAULT,graphics_mode=mode)
                    clean, bitmap = studio.compose(design,conf)
                    self.assertEqual(bitmap.width,512)
                    self.assertGreater(bitmap.height,100)
                    self.assertTrue(studio.encode(bitmap,mode))
        code = obj("datamatrix","dense",270,125,240,240,text="Dense payload "+("Abc123 "*20),module=2)
        design_for = {"version":1,"width":512,"title":"Test","length":0,"objects":[code]}
        preview=studio.compose(design_for,app.DEFAULT,preview=True)
        self.assertIn("Try 4 dots",preview["warnings"]["dense"])
        self.assertIn("Consider using a QR code",preview["warnings"]["dense"])
        self.assertEqual(studio.validate(design_for,app.DEFAULT)["objects"][0]["type"],"datamatrix")

    def test_copies_and_aggregate_privacy(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(receipt_store,"DB",Path(temp)/"history.sqlite3"):
            token = print_pass.generate()
            receipt_store.issue_pass(token,3,None)
            ids = receipt_store.record_many("custom",{"title":"private content"},2,source_ip="192.0.2.40",token=token)
            self.assertEqual(len(ids),2)
            with self.assertRaises(print_pass.InvalidPass) as error:
                receipt_store.record_many("custom",{},2,token=token)
            self.assertEqual(error.exception.code,"pass_insufficient")
            self.assertEqual(receipt_store.passes()[0]["remaining"],1)
            self.assertEqual(len(receipt_store.list_jobs()),2)
            for ident in ids:
                receipt_store.complete(ident,True,category="meme",paper_mm=121)
            receipt_store.complete(ids[0],True,category="meme",paper_mm=121)
            self.assertEqual(receipt_store.public_totals(),{"meme":(2,242)})
            self.assertNotIn("private content", json.dumps(receipt_store.public_totals()))

    def test_operational_state_beats_personality(self):
        self.assertEqual(pet_activity.presentation("paper_empty","processing",printing=True)[0],"paper_empty")
        self.assertEqual(pet_activity.presentation("ready","idle",paper_near_end=True)[0],"paper_low")
        self.assertEqual(pet_activity.presentation("busy","processing",printing=True)[0],"printing")
        self.assertEqual(pet_activity.presentation("ready","receiving")[0],"receiving")
        self.assertEqual(pet_activity.presentation("ready","printed")[0],"printed")
        self.assertEqual(graphics.paper_allowance_mm(dict(app.DEFAULT,cut_mode="paper_saving"),15),{"feed_mm":0,"cutter_mm":15})
