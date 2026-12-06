import base64
import io
import itertools
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest

from PIL import Image, ImageDraw

import app
import graphics
import guest_access
from image_prepare import prepare_receipt_image
import receipt_layout


def png(image):
    stream = io.BytesIO()
    image.save(stream, format="PNG")
    return stream.getvalue()


def decode(data, key="image"):
    with Image.open(io.BytesIO(base64.b64decode(data[key]))) as image:
        return image.copy()


class GraphicsTests(unittest.TestCase):
    def test_function112_dimensions_and_function50(self):
        image = Image.new("1", (512, 60), 1)
        out = graphics.encode(image)
        offset = out.index(b"\x1d(L")
        length, = struct.unpack_from("<H", out, offset + 3)
        self.assertEqual(length, 10 + 64 * 60)
        self.assertEqual(out[offset + 5:offset + 11], b"0p0\x01\x011")
        self.assertEqual(struct.unpack_from("<HH", out, offset + 11), (512, 60))
        self.assertEqual(out[offset + 5 + length:offset + 5 + length + 7], graphics.PRINT_BUFFER)

    def test_function112_long_length(self):
        image = Image.new("1", (512, 1024), 1)
        out = graphics.encode(image, alignment="right")
        offset = out.index(b"\x1d8L")
        self.assertTrue(out.startswith(b"\x1ba\x02"))
        self.assertEqual(struct.unpack_from("<I", out, offset + 3), (65546,))
        self.assertEqual(struct.unpack_from("<HH", out, offset + 13), (512, 1024))
        self.assertEqual(out[offset + 7 + 65546:offset + 7 + 65546 + 7], graphics.PRINT_BUFFER)

    def test_non_byte_aligned_width_pads_with_white_paper(self):
        out = graphics.encode(Image.new("1", (11, 1), 0))
        self.assertEqual(out[18:20], b"\xff\xe0")

    def test_guard_applies_to_each_encoder_and_preserves_rows(self):
        from unittest.mock import patch
        image = Image.new("1", (512, 72), 1)
        with patch.object(graphics, "guard_raster_pixels", wraps=graphics.guard_raster_pixels) as guard:
            for mode in ("modern", "legacy"):
                bands = list(graphics.bands(image, mode))
                self.assertEqual(sum(len(dots) for _, dots, _ in bands), 512 // 8 * 72)
                self.assertEqual(sum(rows for _, _, rows in bands), 72)
            self.assertEqual(guard.call_count, 2)

    def test_encode_rejects_bad_protocol_and_dimensions(self):
        for size in ((513, 10), (10, 1025), (0, 10)):
            with self.subTest(size=size), self.assertRaises(ValueError):
                graphics.encode(Image.new("1", size, 1))
        with self.assertRaises(ValueError):
            graphics.encode(Image.new("1", (5, 5), 1), "bad-mode")

    def test_printable_width_and_explicit_crop(self):
        source = png(Image.new("L", (90, 135), 200))
        portrait = prepare_receipt_image(source, width=512, options={"fit": "maximum"})
        self.assertEqual((portrait["width"], portrait["height"]), (512, 768))
        landscape = prepare_receipt_image(source, width=512, options={"fit": "fit", "rotation": 90})
        self.assertEqual((landscape["width"], landscape["height"]), (512, 341))
        cropped = prepare_receipt_image(source, width=512, options={"fit": "fill", "fill_height": 123})
        self.assertEqual((cropped["width"], cropped["height"]), (512, 123))

    def test_rotation_crop_flip_and_reposition_before_dither(self):
        palette = (Image.new("L", (30, 20), 255))
        ImageDraw.Draw(palette).rectangle((0, 0, 14, 9), fill=0)
        for flip_x, flip_y in itertools.product((False, True), repeat=2):
            with self.subTest(flip_x=flip_x, flip_y=flip_y):
                result = prepare_receipt_image(png(palette), options={
                    "rotation": 90, "flip_x": flip_x, "flip_y": flip_y, "gamma": 1, "dither": "none"})
                processed = decode(result)
                self.assertEqual(processed.size, (20, 30))
                x, y = (0 if flip_x else 19), (29 if flip_y else 0)
                self.assertEqual(processed.getpixel((x, y)), 0)
        gray = png(palette)
        result = prepare_receipt_image(gray, options={"left": .5, "zoom": 2, "x": 1, "y": 1})
        self.assertEqual(decode(result).size, (8, 10))
        self.assertEqual(decode(result).getextrema(), (255, 255))

    def test_tone_dither_and_preview_update_same_source(self):
        source = png(Image.linear_gradient("L").resize((100, 60)))
        result = {}
        for options in ({"dither": "none"}, {"gamma": 2}, {"contrast": 1.8}, {"brightness": 1.4},
                        {"dither": "ordered"}, {"threshold": 180}, {"invert": True}, {}):
            output = prepare_receipt_image(source, options=options)
            self.assertEqual(decode(output, "preview").tobytes(),
                             graphics.thermal_preview(decode(output), "modern").tobytes())
            result[str(options)] = decode(output).tobytes()
        self.assertEqual(len(set(result.values())), len(result))

    def test_modern_images_kept_in_receipt_order_and_width(self):
        image = base64.b64encode(png(Image.new("1", (512, 8), 1))).decode()
        payload = {"title": "T", "lines": [{"type": "image", "image": image}, {"type": "text", "text": "CENTER"},
                                            {"type": "image", "image": image, "align": "right"}]}
        clean = app.validate_custom(payload, app.DEFAULT)
        out = app.make_custom_receipt(clean, app.DEFAULT)
        boundary = out.index(b"CENTER\n")
        self.assertEqual(out[:boundary].count(graphics.PRINT_BUFFER), 1)
        self.assertIn(b"\x1ba\x02", out[boundary:])
        self.assertEqual(out[boundary:].count(graphics.PRINT_BUFFER), 1)

    def test_historical_image_fits_a_changed_print_width(self):
        saved = base64.b64encode(png(Image.new("1", (576, 144), 1))).decode()
        image = {"type": "image", "image": saved, "resize_to_fit": True}
        clean = app.validate_custom({"title": "Saved", "lines": [image]}, app.DEFAULT)
        bitmap = graphics.decode_png(clean["lines"][0]["image"], 512)
        self.assertEqual(bitmap.size, (512, 128))
        self.assertNotIn("resize_to_fit", clean["lines"][0])

    def test_aggregate_thermal_budget(self):
        image = base64.b64encode(png(Image.new("1", (512, 1024), 0))).decode()
        with self.assertRaisesRegex(ValueError, "paper or graphics"):
            app.make_custom_receipt({"title": "Dark", "lines": [{"type": "image", "image": image}] * 2},
                                    app.DEFAULT)


class LayoutTests(unittest.TestCase):
    def test_styled_text_and_columns(self):
        receipt = {"title": "Style", "lines": [
            {"type": "text", "text": "Style me", "size": 2, "spacing": 48, "rotation": "90",
             "align": "center", "bold": True, "inverse": True, "underline": True},
            {"type": "pair", "label": "Item", "text": "CHF 10", "pair_layout": "columns"}]}
        clean = app.validate_custom(receipt, app.DEFAULT)
        out = app.make_custom_receipt(clean, app.DEFAULT)
        self.assertIn(b"\x1ba\x01\x1d!\x11\x1b30\x1bE\x01", out)
        self.assertIn(b"\x1b-\x01\x1dB\x01\x1bV\x01", out)
        self.assertRegex(out, rb"Item +CHF 10\n")

    def test_shapes_and_native_barcode_commands(self):
        for kind, expected in (("qr", b"1Q0"), ("datamatrix", b"6Q0"), ("aztec", b"5Q0"),
                               ("code128", b"\x1dkI"), ("ean13", b"\x1dkC")):
            with self.subTest(kind=kind):
                lines = [{"type": "frame", "width": 50}, {"type": "vertical", "padding": 10},
                         {"type": "separator"}, {"type": "line"},
                         {"type": kind, "text": "4006381333931" if kind == "ean13" else "FMI Print Pet"}]
                conf = dict(app.DEFAULT, print_margin_left=16)
                clean = app.validate_custom({"title": "Native", "lines": lines}, conf)
                out = app.make_custom_receipt(clean, conf)
                self.assertEqual(out.count(graphics.PRINT_BUFFER), 4)
                self.assertIn(expected, out)
                self.assertIn(receipt_layout.area(16, 496), out)
                preview = receipt_layout.barcode(clean["lines"][-1], 496, preview=True)
                self.assertLessEqual(preview["width"] + 2 * preview["quiet"], 496)

    def test_barcode_rejects_bad_dimensions_and_content(self):
        for item in ({"type": "code128", "text": "A"*64}, {"type": "ean13", "text": "4006381333939"},
                     {"type": "qr", "text": "À"}, {"type": "aztec", "text": "A"*120, "aztec_ecc": 95},
                     {"type": "datamatrix", "text": "A", "module": 1}):
            with self.subTest(kind=item["type"]), self.assertRaises(ValueError):
                app.make_custom_receipt({"title": "Test", "lines": [item]}, app.DEFAULT)

    def test_feed_and_cut_modes(self):
        for mode, suffix in (("none", b""), ("partial", b"\x1dV\x01"),
                             ("feed_partial", b"\x1dVB\x47"), ("paper_saving", b"\x1dVB\x00")):
            with self.subTest(mode=mode):
                result = graphics.finish(dict(app.DEFAULT, cut_mode=mode, feed_mm=10))
                self.assertEqual(result, (b"\x1bJ\x47" if mode in ("none", "partial") else b"") + suffix)


class DeploymentTests(unittest.TestCase):
    def test_migration_preserves_narrow_width_and_old_cut_preference(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "config.json"
            prior = {"image_width_dots": 384, "logo_width": 576, "cut": False, "printer_mac": app.EPSON_MAC}
            path.write_text(json.dumps(prior))
            config = app.load_config(path)
            self.assertEqual(config["graphics_mode"], "modern")
            self.assertEqual(config["image_width_dots"], 384)
            self.assertEqual(config["logo_width"], 512)
            self.assertEqual(config["pass_max_prints"], 3)
            self.assertEqual(config["pass_duration_minutes"], 10)
            self.assertNotIn(b"\x1dV", graphics.finish(config))
            self.assertEqual(json.loads(path.read_text()), prior)

    def test_dry_run_selects_new_adapter_and_rejects_wireless(self):
        import os
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for name, wireless in (("enx00e04c1f0e50", False), ("wlan0", True)):
                path = root / name
                path.mkdir()
                (path / "type").write_text("1\n")
                (path / "address").write_text("00:e0:4c:1f:0e:50\n")
                (path / "device").mkdir()
                if wireless:
                    (path / "wireless").mkdir()
            script = Path(app.ROOT) / "setup_printer_dhcp.sh"
            env = dict(os.environ, FMI_PRINTER_SYSFS=directory)
            result = subprocess.run(["bash", str(script), "--dry-run", "--interface", "enx00e04c1f0e50"],
                                    capture_output=True, text=True, env=env, check=True)
            self.assertIn("enx00e04c1f0e50 (00:e0:4c:1f:0e:50)", result.stdout)
            self.assertIn("10.88.77.30", result.stdout)
            result = subprocess.run(["bash", str(script), "--dry-run", "--interface", "wlan0"],
                                    capture_output=True, env=env)
            self.assertNotEqual(result.returncode, 0)

    def test_rotating_qr_keeps_nfc_destination_ordinary(self):
        url = guest_access.guest_url({"nfc_url": "http://192.168.200.7:8767/#obsolete"})
        self.assertEqual(url, "http://192.168.200.7:8767/")
        self.assertEqual(guest_access.authorize_url(url, "code", "025611"), url + "#code=025611")
        self.assertEqual(guest_access.authorize_url(url, "code", "025612"), url + "#code=025612")
        self.assertEqual(guest_access.authorize_url(url, "code", ""), url)
