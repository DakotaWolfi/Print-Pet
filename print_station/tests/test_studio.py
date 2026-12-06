import base64
import io
import json
import math
import struct
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image, ImageDraw

import app
import graphics
from image_prepare import prepare_receipt_image
import receipt_layout as layout
import studio_layout as studio


def obj(kind, ident, x, y, w, h, **attrs):
    return dict(type=kind, id=ident, x=x, y=y, w=w, h=h, rotation=0, **attrs)


def design(*objects, width=512, length=0):
    return {"version": 1, "width": width, "length": length, "title": "Lab artwork", "objects": list(objects)}


def image_from(encoded):
    with Image.open(io.BytesIO(base64.b64decode(encoded))) as image:
        return image.copy()


class StudioTests(unittest.TestCase):
    def test_compact_qr_bounds_and_quiet_zone_on_odd_pixels(self):
        for rotation in (0, 90, 180, 270):
            with self.subTest(rotation=rotation):
                code = obj("qr", "code", 200, 140, 120, 120, text="LAB", module=3, ecc="M", compact=True)
                code["rotation"] = rotation
                normalized, _ = studio.compose(design(code), app.DEFAULT)
                self.assertEqual((normalized["objects"][0]["w"], normalized["objects"][0]["h"]), (87, 87))
                preview = studio.compose(design(code), app.DEFAULT, preview=True)
                self.assertEqual(preview["qr_sizes"]["code"], 29)
                self.assertFalse(preview["warnings"], preview["warnings"])
                tile = image_from(preview["tiles"]["code"])
                self.assertEqual(tile.crop((0, 0, 87, 12)).convert("L").getextrema(), (255, 255))
                longer = dict(code, text="xyz"*40, ecc="H")
                expanded, _ = studio.compose(design(longer), app.DEFAULT)
                self.assertGreater(expanded["objects"][0]["w"], 87)
                self.assertEqual((expanded["objects"][0]["x"], expanded["objects"][0]["y"]), (200, 140))

    def test_transparent_qr_protects_quiet_zone_and_warns_about_overlays(self):
        code = obj("qr", "code", 125, 110, 87, 87, text="Quiet", module=3, transparent=True, compact=True)
        backing = obj("rectangle", "backing", 125, 68, 100, 8, filled=True)
        clean = studio.compose(design(code), app.DEFAULT, preview=True)
        self.assertFalse(clean["warnings"])
        tile = image_from(clean["tiles"]["code"])
        self.assertEqual(tile.getpixel((0, 0)), (255, 255, 255, 255))
        self.assertEqual(tile.getpixel((15, 15))[3], 0)  # light area inside the finder
        preview = studio.compose(design(backing, code), app.DEFAULT, preview=True)
        self.assertFalse(preview["warnings"])
        self.assertTrue(preview["qr_decoded"]["code"])
        self.assertEqual(image_from(preview["image"]).getpixel((125, 68)), 255)
        overlay = studio.compose(design(code, backing), app.DEFAULT, preview=True)
        self.assertIn("quiet zone", overlay["warnings"]["code"])
        self.assertEqual(image_from(overlay["image"]).getpixel((125, 68)), 0)
        studio.compose(design(backing, code), app.DEFAULT)

    def test_qr_defaults_to_four_and_keeps_saved_small_modules(self):
        code = obj("qr", "code", 125, 110, 87, 87, text="Print test", compact=True)
        normalized, _ = studio.compose(design(code), app.DEFAULT)
        self.assertEqual((normalized["objects"][0]["module"], normalized["objects"][0]["w"]), (4, 116))
        small = dict(code, module=2)
        normalized, bitmap = studio.compose(design(small), app.DEFAULT)
        self.assertEqual((normalized["objects"][0]["module"], normalized["objects"][0]["w"]), (2, 58))
        preview = studio.compose(design(small), app.DEFAULT, preview=True)
        self.assertEqual(preview["qr_decoded"], {"code": True})
        self.assertIn("Below 3 dots per module", preview["warnings"]["code"])
        self.assertTrue(layout.symbol_reads(bitmap.crop(studio.bounds(normalized["objects"][0])), small))

    def test_qr_calibration_keeps_exact_modules_on_both_backends(self):
        for mode in ("modern", "legacy"):
            with self.subTest(mode=mode):
                conf = dict(app.DEFAULT, graphics_mode=mode, print_area_dots=198)
                doc = studio.qr_calibration(conf)
                design, bitmap = studio.compose(doc, conf)
                self.assertTrue(studio.encode(bitmap, mode))
                preview = studio.compose(doc, conf, preview=True)
                printed = image_from(preview["image"])
                labels = {item["text"] for item in design["objects"] if item["type"] == "text"}
                codes = [item for item in design["objects"] if item["type"] == "qr"]
                self.assertEqual([item["module"] for item in codes], [2, 3, 4, 5, 6])
                self.assertEqual({(item["text"], item["ecc"]) for item in codes}, {(studio.QR_CALIBRATION_TEXT, "M")})
                self.assertEqual(set(preview["warnings"]), {"qr-2"})
                for code in codes:
                    n = code["module"]
                    self.assertIn(f"{n} dots/module | EC M", labels)
                    self.assertTrue(preview["qr_decoded"][code["id"]])
                    symbol = printed.crop(studio.bounds(code))
                    matrix = layout.qr_bitmap(code["text"].encode(), 1, code["ecc"]).get_matrix()
                    self.assertEqual(symbol.size, (33*n, 33*n))
                    for y in range(33):
                        for x in range(33):
                            dark = 4<=x<29 and 4<=y<29 and matrix[y-4][x-4]
                            level = 0 if dark else 255
                            self.assertEqual(symbol.crop((x*n, y*n, (x+1)*n, (y+1)*n)).getextrema(), (level, level))
        with self.assertRaisesRegex(ValueError, "at least 198 dots"):
            studio.qr_calibration(dict(app.DEFAULT, print_area_dots=128))

    def test_stamp_border_weight_opacity_and_letter_size(self):
        item = obj("stamp", "stamp", 100, 60, 140, 60, text="WARNING", align="center", size=20, weight=6)
        with_border = image_from(studio.compose(design(item), app.DEFAULT, preview=True)["tiles"]["stamp"])
        self.assertEqual(with_border.getpixel((5, 30)), (0, 0, 0, 255))
        self.assertEqual(with_border.getpixel((6, 30))[3], 0)
        bare = dict(item, border=False, opaque=True)
        tile = image_from(studio.compose(design(bare), app.DEFAULT, preview=True)["tiles"]["stamp"])
        self.assertEqual(tile.getpixel((0, 0)), (255, 255, 255, 255))
        larger = image_from(studio.compose(design(dict(bare, w=220, h=90)), app.DEFAULT, preview=True)["tiles"]["stamp"])
        self.assertEqual(tile.convert("L").histogram()[0], larger.convert("L").histogram()[0])

    def test_applied_photo_pixels_match_editor_and_composed_wire_modes(self):
        original = Image.linear_gradient("L").resize((95, 2301))
        source = io.BytesIO()
        original.save(source, "PNG")
        processed = prepare_receipt_image(source.getvalue(), options={"dither": "diffusion", "studio": True})
        rendered = image_from(processed["preview"])
        item = obj("image", "photo", 190, 1200, 95, 2301, image=processed["image"], dither="diffusion")
        document = json.loads(json.dumps(design(item)))
        for mode in ("modern", "legacy"):
            conf = dict(app.DEFAULT, graphics_mode=mode)
            normalized, bitmap = studio.compose(document, conf)
            coordinates = studio.bounds(normalized["objects"][0])
            self.assertEqual(bitmap.crop(coordinates).tobytes(), rendered.tobytes())
            self.assertEqual(normalized["objects"][0]["dither"], "diffusion")
            preview = studio.compose(document, conf, preview=True)
            self.assertEqual(image_from(preview["tiles"]["photo"]).convert("1").tobytes(), rendered.tobytes())
            guarded = Image.new("1", bitmap.size, 1)
            expected = b""
            for band, part in enumerate(studio.strips(bitmap)):
                guarded.paste(graphics.thermal_preview(part, mode), (0, band*graphics.MAX_HEIGHT))
                expected += graphics.encode(part, mode, "left", legacy_feed=False)
            self.assertEqual(image_from(preview["image"]).tobytes(), guarded.tobytes())
            self.assertEqual(studio.encode(bitmap, mode), expected)

    def test_layer_order_and_transparency(self):
        art = Image.new("1", (40, 40), 1)
        ImageDraw.Draw(art).rectangle((0, 0, 19, 39), fill=0)
        alpha = Image.new("1", (40, 40), 0)
        ImageDraw.Draw(alpha).rectangle((0, 0, 19, 39), fill=1)
        panel = obj("rectangle", "background", 60, 60, 80, 80, filled=True)
        white = obj("rectangle", "white", 60, 60, 60, 60, opaque=True)
        picture = obj("image", "picture", 60, 60, 40, 40, image=studio.png(art),
                      mask=studio.png(alpha), transparent=True)
        _, result = studio.compose(design(panel, white, picture), app.DEFAULT)
        self.assertEqual(result.getpixel((45, 60)), 0)
        self.assertEqual(result.getpixel((75, 60)), 255)
        self.assertEqual(result.getpixel((22, 60)), 0)
        _, reordered = studio.compose(design(white, picture, panel), app.DEFAULT)
        self.assertEqual(reordered.getpixel((75, 60)), 0)

    def test_text_over_photo_and_rotated_stamp(self):
        background = obj("image", "photo", 190, 100, 280, 160, image=studio.png(Image.new("1", (100, 80), 0)))
        text = obj("text", "text", 180, 70, 200, 52, text="Lab note", size=26, inverse=True, opaque=True)
        stamp = obj("stamp", "stamp", 260, 122, 174, 50, text="WARNING", bold=True, size=25)
        stamp["rotation"] = 340
        preview = studio.compose(design(background, text, stamp), app.DEFAULT, preview=True)
        authoritative = image_from(preview["image"])
        self.assertLess(authoritative.crop((125, 46, 240, 90)).histogram()[0], 5000)
        self.assertIn("stamp", preview["tiles"])
        self.assertFalse(preview["warnings"])

    def test_side_by_side_qr_quiet_zones_and_final_scan(self):
        left = obj("qr", "left", 95, 70, 120, 120, text="LEFT 40C3", module=3, ecc="H")
        right = obj("qr", "right", 248, 70, 120, 120, text="RIGHT 40C3", module=2, ecc="M")
        right["rotation"] = 90
        preview = studio.compose(design(left, right), app.DEFAULT, preview=True)
        self.assertEqual(set(preview["warnings"]), {"right"})
        self.assertIn("Below 3 dots per module", preview["warnings"]["right"])
        final = image_from(preview["image"]).convert("L")
        symbols = layout.zxing().read_barcodes(final)
        self.assertEqual({item.text for item in symbols}, {"LEFT 40C3", "RIGHT 40C3"})
        for code in (left, right):
            tile = image_from(preview["tiles"][code["id"]])
            self.assertEqual(tile.getpixel((0, 0)), (255, 255, 255, 255))
            self.assertGreater(preview["capacities"][code["id"]], len(code["text"]))

    def test_overlapped_qr_warns_but_remains_deliberately_printable(self):
        code = obj("qr", "code", 95, 70, 120, 120, text="Partial view", module=3)
        overlay = obj("rectangle", "overlay", 95, 70, 80, 80, filled=True)
        document = design(code, overlay)
        preview = studio.compose(document, app.DEFAULT, preview=True)
        self.assertIn("code", preview["warnings"])
        _, output = studio.compose(document, app.DEFAULT)
        self.assertEqual(output.size, (512, 130))

    def test_moving_objects_expands_paper_without_trailing_space(self):
        shape = obj("frame", "shape", 60, 1430, 80, 60)
        normalized, output = studio.compose(design(shape), app.DEFAULT)
        self.assertEqual(normalized["length"], 0)
        self.assertEqual(output.height, 1460)
        self.assertEqual(studio.compose(design(shape, length=1550), app.DEFAULT)[1].height, 1550)

    def test_preview_is_same_guarded_pixels_as_both_wire_formats(self):
        picture = obj("image", "photo", 256, 545, 512, 1090, image=studio.png(Image.new("1", (512, 1024), 1)))
        stamp = obj("stamp", "stamp", 110, 1070, 130, 36, text="HI", size=20)
        for mode in ("legacy", "modern"):
            with self.subTest(mode=mode):
                conf = dict(app.DEFAULT, graphics_mode=mode)
                doc = design(picture, stamp)
                _, image = studio.compose(doc, conf)
                raw = studio.encode(image, mode)
                expected = b"".join(graphics.encode(part, mode, "left", legacy_feed=False)
                                    for part in studio.strips(image))
                self.assertEqual(raw, expected)
                preview = image_from(studio.compose(doc, conf, preview=True)["image"])
                for i, part in enumerate(studio.strips(image)):
                    y = i * graphics.MAX_HEIGHT
                    self.assertEqual(preview.crop((0, y, 512, y + part.height)).tobytes(),
                                     graphics.thermal_preview(part, mode).tobytes())

    def test_long_roll_wire_bands_preserve_length_and_blank_gaps(self):
        first = obj("rectangle", "first", 90, 25, 50, 20, filled=True)
        last = obj("rectangle", "last", 90, 11975, 50, 50, filled=True)
        document = design(first, last)
        _, bitmap = studio.compose(document, app.DEFAULT)
        self.assertEqual(bitmap.size, (512, 12000))
        self.assertEqual(bitmap.crop((0, 45, 512, 11950)).getextrema(), (255, 255))

        for mode in ("legacy", "modern"):
            with self.subTest(mode=mode):
                wire = studio.encode(bitmap, mode)
                offset = rows_total = 0
                while offset < len(wire):
                    self.assertEqual(wire[offset:offset+3], b"\x1ba\0")
                    offset += 3
                    if mode == "legacy":
                        self.assertEqual(wire[offset:offset+4], b"\x1dv0\0")
                        stride, rows = struct.unpack_from("<HH", wire, offset+4)
                        self.assertEqual(stride, 64)
                        offset += 8 + stride * rows
                    else:
                        opcode = wire[offset:offset+3]
                        self.assertIn(opcode, (b"\x1d(L", b"\x1d8L"))
                        field = "<I" if opcode == b"\x1d8L" else "<H"
                        length, = struct.unpack_from(field, wire, offset+3)
                        start = offset+3+struct.calcsize(field)
                        width, rows = struct.unpack_from("<HH", wire, start+6)
                        self.assertEqual(width, 512)
                        self.assertEqual(length, 10 + 64 * rows)
                        offset = start+length
                        self.assertEqual(wire[offset:offset+len(graphics.PRINT_BUFFER)], graphics.PRINT_BUFFER)
                        offset += len(graphics.PRINT_BUFFER)
                    self.assertLessEqual(rows, 1024)
                    rows_total += rows
                    self.assertEqual(wire[offset:offset+3], b"\x1ba\0")
                    offset += 3
                self.assertEqual(rows_total, 12000)
                self.assertAlmostEqual(rows_total*25.4/graphics.DPI, 1693.33, places=2)
                preview = studio.compose(document, dict(app.DEFAULT, graphics_mode=mode), preview=True)
                self.assertEqual(preview["height"], rows_total)

    def test_fixed_paper_and_automatic_limits(self):
        shape = obj("frame", "shape", 60, 5600, 80, 60)
        fixed = {**design(shape, length=6000), "automaticLength": False}
        normalized, output = studio.compose(fixed, app.DEFAULT)
        self.assertIs(normalized["automaticLength"], False)
        self.assertEqual(output.height, 6000)
        clipped_design, clipped = studio.compose(dict(fixed, length=5500), app.DEFAULT)
        self.assertEqual(clipped.height, 5500)
        self.assertEqual(clipped.getextrema(), (255, 255))
        self.assertEqual(clipped_design["objects"][0]["y"], 5600)
        with self.assertRaisesRegex(ValueError, "fixed sheet"):
            studio.compose(dict(fixed, length=0), app.DEFAULT)
        with self.assertRaisesRegex(ValueError, "length must be"):
            studio.compose(design(shape, length=studio.MAX_HEIGHT+1), app.DEFAULT)
        self.assertEqual(layout.MAX_HEIGHT, 4800)

    def test_printer_allows_longer_transfer_and_confirmation(self):
        from unittest.mock import MagicMock
        connection = MagicMock()
        connection.__enter__.return_value = connection
        printer = app.printer_status.Monitor()
        printer.data.update(model="TM-T88VI", ip="10.88.77.30")
        conf = dict(app.DEFAULT, dry_run=False, logo_enabled=False, studio_print_dots=studio.MAX_HEIGHT)
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(app,"printer",printer), \
             patch.object(app,"PRINTER_RECOVERY_PATH",Path(directory)/"recovery"), \
             patch.object(app,"connect_printer",return_value=(connection,{"ip":"10.88.77.30"})), \
             patch.object(app.printer_status,"confirm_process") as confirm:
            self.assertTrue(app.send_printer(b"artwork",conf))
        self.assertGreater(connection.settimeout.call_args.args[0], 60)
        self.assertGreater(confirm.call_args.kwargs["timeout"], 70)

    def test_strict_types_and_bounds(self):
        shape = obj("frame", "shape", 70, 70, 80, 80)
        for invalid in (dict(shape, x=-studio.WORKSPACE_OVERHANG-1),
                        dict(shape, y=studio.MAX_HEIGHT+studio.WORKSPACE_OVERHANG+1),
                        dict(shape, rotation=math.nan), dict(shape, type="script"),
                        dict(shape, w=studio.MAX_LAYER_WIDTH+1), dict(shape, w=2000, h=2000),
                        dict(shape, type="image", image="https://example.invalid/a.png")):
            with self.subTest(case=invalid), self.assertRaises(ValueError):
                studio.compose(design(invalid), app.DEFAULT)
        with self.assertRaisesRegex(ValueError, "Duplicate object"):
            studio.compose(design(shape, shape), app.DEFAULT)

    def test_oversized_and_off_paper_layers_are_cropped_without_resizing(self):
        bitmap = Image.new("1", (70, 12), 1)
        bitmap.paste(0, (35, 0, 70, 12))
        photo = obj("image", "oversize", -50, 80, 700, 240, image=studio.png(bitmap))
        floating = obj("rectangle", "offpaper", 750, 400, 40, 30, filled=True)
        saved = json.loads(json.dumps(design(photo, floating, length=150)))
        fixed = dict(saved, automaticLength=False)
        normalized, printed = studio.compose(fixed, app.DEFAULT)
        self.assertEqual((normalized["objects"][0]["x"], normalized["objects"][0]["w"]), (-50, 700))
        self.assertEqual(printed.size, (512, 150))
        self.assertEqual(printed.getpixel((299, 149)), 0)
        self.assertEqual(printed.getpixel((300, 149)), 255)
        self.assertEqual(studio.compose(saved, app.DEFAULT)[1].height, 200)
        self.assertIn("offpaper", studio.compose(fixed, app.DEFAULT, preview=True)["tiles"])

    def test_rotated_layer_across_top_and_right_is_clipped_in_both_rasters(self):
        shape = obj("rectangle", "rotated", 510, -4, 100, 40, filled=True)
        shape["rotation"] = 35
        document = dict(design(shape, length=65), automaticLength=False)
        for mode in ("legacy", "modern"):
            conf = dict(app.DEFAULT, graphics_mode=mode)
            _, output = studio.compose(document, conf)
            self.assertEqual(output.getpixel((511, 0)), 0)
            self.assertEqual(output.getpixel((511, 30)), 255)
            self.assertEqual(output.getpixel((480, 0)), 255)
            self.assertEqual(output.getpixel((470, 2)), 255)
            self.assertEqual(output.size, (512, 65))
            preview = image_from(studio.compose(document, conf, preview=True)["image"])
            self.assertEqual(preview.tobytes(), graphics.thermal_preview(output, mode).tobytes())

    def test_receipt_conversion_preserves_blocks_and_columns(self):
        receipt = app.validate_custom({"title": "Order", "subtitle": "FMI", "footer": "THANKS", "lines": [
            {"type":"columns","cells":["Qty","Item","Price"]},
            {"type":"pair","label":"Total","text":"CHF 3","pair_layout":"columns","bold":True},
            {"type":"blank"}, {"type":"separator"}, {"type":"frame","width":50},
            {"type":"text","text":"Turn","rotation":"90"},
            {"type":"qr","text":"Example","module":2},
            {"type":"image","image":studio.png(Image.new("1",(75,40),1))}
        ]}, app.DEFAULT)
        converted = studio.convert(receipt, app.DEFAULT)
        self.assertEqual(converted["version"], 1)
        items = converted["objects"]
        self.assertEqual([item["text"] for item in items if item["type"] == "text"], [
            "Order","FMI","Qty","Item","Price","Total","CHF 3","Turn","THANKS"])
        self.assertTrue(next(item for item in items if item.get("text")=="Turn")["glyph_rotate"])
        self.assertEqual({item["type"] for item in items}, {"text","separator","frame","qr","image"})
        round_trip = json.loads(json.dumps(converted))
        self.assertEqual(studio.validate(round_trip, app.DEFAULT), converted)
        self.assertIn(b"Qty", app.make_custom_receipt(receipt, app.DEFAULT))
        studio.compose(round_trip, app.DEFAULT, preview=True)

    def test_structured_photo_mask_survives_print_and_studio_conversion(self):
        original = Image.new("RGB", (64, 16), "white")
        original.paste((0, 0, 0), (32, 0, 64, 16))
        source = io.BytesIO()
        original.save(source, "JPEG", quality=95)
        prepared = prepare_receipt_image(source.getvalue(), options={"remove_white": True, "white_tolerance": 8,
                                                                    "invert": True, "dither": "none"})
        payload = {"title": "Cutout", "lines": [{"type": "image", **prepared}]}
        structured = app.validate_custom(payload, app.DEFAULT)
        row = structured["lines"][0]
        self.assertEqual(row["mask"], prepared["mask"])
        # Inversion makes the original white background black before masking.
        self.assertEqual(graphics.decode_png(row["image"], 512).getpixel((4, 4)), 0)
        self.assertEqual(layout.render_item(row, app.DEFAULT, 0, 512)[3], 0)
        converted = studio.convert(structured, app.DEFAULT)
        photo = next(layer for layer in converted["objects"] if layer["type"] == "image")
        studio.compose(converted, app.DEFAULT)
        self.assertEqual(photo["mask"], row["mask"])
        self.assertEqual(photo["white_tolerance"], 8)
        self.assertTrue(photo["transparent"])

    def test_capacity_ecc_module_limits_and_fixed_formats(self):
        self.assertLess(layout.qr_capacity(120, 3, "H"), layout.qr_capacity(120, 3, "L"))
        self.assertLess(layout.qr_capacity(120, 4, "M"), layout.qr_capacity(120, 2, "M"))
        code = obj("qr", "qr", 160, 160, 280, 280, text="Z"*150, ecc="L", module=2)
        studio.compose(design(code), app.DEFAULT)
        with self.assertRaisesRegex(ValueError, "over capacity"):
            studio.compose(design(dict(code,w=50,h=50)), app.DEFAULT)
        with self.assertRaisesRegex(ValueError, "check digit"):
            layout.barcode_text("ean13","4006381333939")


class LiveNetworkRegressionTests(unittest.TestCase):
    def test_ip_address_query_preserves_ether_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            links = Path(directory)
            name = "enx00e04c1f0e50"
            (links / name / "device").mkdir(parents=True)
            addresses = [{"ifindex":7,"ifname":name,"flags":["UP"],"link_type":"ether",
                          "address":"00:e0:4c:1f:0e:50",
                          "addr_info":[{"family":"inet","local":"10.88.77.1","prefixlen":24}]}]
            def address_list(args, **kwargs):
                if "-4" in args:
                    return json.dumps([{k:v for k,v in addresses[0].items() if k != "link_type"}])
                return json.dumps(addresses)
            with patch.object(app, "Path", return_value=links), patch.object(app.subprocess,"check_output",side_effect=address_list):
                self.assertEqual(app.printer_interface(dict(app.DEFAULT)), name)
                addresses[0].pop("link_type")
                with self.assertRaises(app.printer_status.AdapterUnavailable):
                    app.printer_interface(dict(app.DEFAULT))

    def test_automatic_printer_does_not_use_stale_host(self):
        conf = dict(app.DEFAULT, printer_interface="", printer_mac="", printer_host="192.168.50.2")
        iface = "enx00e04c1f0e50"
        route = json.dumps([{"dev":iface,"prefsrc":"10.88.77.1"}])
        with patch.object(app,"printer_interface",return_value=iface), patch.object(app,"printer_dhcp_address",return_value="10.88.77.30"), \
             patch.object(app,"automatic_printer_leases",return_value=[]), patch.object(app.subprocess,"check_output",return_value=route), \
             patch.object(app.socket,"socket") as sock:
            _, details = app.connect_printer(conf)
            self.assertEqual(details["ip"], "10.88.77.30")
            sock.return_value.connect.assert_called_once_with(("10.88.77.30", 9100))

    def test_density_read_only_response(self):
        from unittest.mock import Mock
        reader=Mock()
        reader.query.return_value=b"'5\x1f100"
        self.assertEqual(app.printer_status.read_density(reader),100)
        reader.query.assert_called_once_with(b"\x1d(E\x02\x00\x06\x05",0x37)
        reader.query.return_value=b"'5\x1f141"
        self.assertIsNone(app.printer_status.read_density(reader))
