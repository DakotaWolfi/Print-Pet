"""Large-source receipt photo conversion, no actual printer hardware."""
import base64
import io
import unittest
from PIL import Image
from image_prepare import prepare_receipt_image,MAX_UPLOAD
import dither
import graphics


def encoded(image, format="PNG", **options):
    output = io.BytesIO()
    image.save(output, format, **options)
    return output.getvalue()


def decoded(result, key):
    with Image.open(io.BytesIO(base64.b64decode(result[key]))) as image:
        return image.copy()


class PrepareReceiptImageTests(unittest.TestCase):
    def test_methods_are_distinct_and_saved_monochrome_is_preserved(self):
        source = Image.linear_gradient("L").resize((128, 192))
        outputs = set()
        for method in dither.METHODS:
            with self.subTest(method=method):
                prepared = prepare_receipt_image(encoded(source), options={"dither": method, "gamma": 1})
                bitmap = decoded(prepared, "image")
                self.assertEqual(prepared["dither"], method)
                self.assertEqual(decoded(prepared, "preview").tobytes(), bitmap.tobytes())
                self.assertEqual(set(bitmap.getdata()), {0, 255})
                reopened = prepare_receipt_image(encoded(bitmap), options={"dither": method, "gamma": 1,
                                                                            "processed_source": True})
                self.assertEqual(decoded(reopened, "image").tobytes(), bitmap.tobytes())
                outputs.add(bitmap.tobytes())
        self.assertEqual(len(outputs), len(dither.METHODS))

    def test_studio_portrait_keeps_full_height_and_last_rows(self):
        tall = Image.new("RGB", (115, 3001), "white")
        tall.paste((0, 0, 0), (0, 2986, 115, 3001))
        result = prepare_receipt_image(encoded(tall), options={"studio": True, "dither": "diffusion"})
        self.assertEqual(decoded(result, "preview").size, tall.size)
        bitmap = graphics.decode_png(result["image"], 512, max_height=graphics.MAX_PHOTO_HEIGHT)
        self.assertEqual(bitmap.size, tall.size)
        self.assertEqual(bitmap.getpixel((5, 2999)), 0)
        sequential = prepare_receipt_image(encoded(tall))
        self.assertEqual(sequential["height"], 1024)
        self.assertAlmostEqual(sequential["width"]/sequential["height"], tall.width/tall.height, places=3)

    def test_remove_white_preserves_alpha_and_reopens_saved_background(self):
        source = Image.new("RGBA", (4, 1))
        source.putdata([(255, 255, 255, 255), (252, 252, 252, 255), (90, 60, 10, 91), (5, 0, 5, 0)])
        options = {"alpha": True, "dither": "none", "gamma": 1, "invert": True}
        original = prepare_receipt_image(encoded(source), options=options)
        self.assertEqual(list(decoded(original, "mask").getdata()), [255, 255, 91, 0])
        result = prepare_receipt_image(encoded(source), options=dict(options, remove_white=True))
        mask = decoded(result, "mask")
        self.assertEqual(list(mask.getchannel("R").getdata()), [0, 255, 91, 0])
        self.assertEqual(list(decoded(result, "preview").getchannel("A").getdata()), [0, 255, 91, 0])

        save = Image.merge("RGB", (decoded(result, "image").convert("L"), mask.getchannel("G"), mask.getchannel("B")))
        reopened = {"packed_source": True, "dither": "none", "gamma": 1}
        restored = prepare_receipt_image(encoded(save), options=reopened)
        self.assertEqual(list(decoded(restored, "mask").getchannel("R").getdata()), [255, 255, 91, 0])
        tolerant = prepare_receipt_image(encoded(save), options=dict(reopened, remove_white=True, white_tolerance=5))
        self.assertEqual(list(decoded(tolerant, "mask").getchannel("R").getdata()), [0, 0, 91, 0])
        self.assertEqual(decoded(tolerant, "image").tobytes(), decoded(result, "image").tobytes())

    def test_tolerance_removes_jpeg_off_white_and_preserves_colored_ink(self):
        source = Image.new("RGB", (48, 8), (247, 248, 249))
        source.paste((255, 255, 255), (0, 0, 16, 8))
        source.paste((252, 250, 180), (32, 0, 48, 8))
        raw = encoded(source, "JPEG", quality=94, subsampling=0)
        self.assertNotIn("mask", prepare_receipt_image(raw))
        exact = prepare_receipt_image(raw, options={"remove_white": True})
        tolerant = prepare_receipt_image(raw, options={"remove_white": True, "white_tolerance": 15})
        self.assertEqual([decoded(exact, "mask").getpixel((x, 3))[0] for x in (4, 20, 40)], [0, 255, 255])
        self.assertEqual([decoded(tolerant, "mask").getpixel((x, 3))[0] for x in (4, 20, 40)], [0, 0, 255])

    def test_large_color_source_is_dithered_small_png(self):
        gray=Image.linear_gradient("L").resize((2048,1536))
        im=Image.merge("RGB",(gray,gray,gray))
        data=io.BytesIO()
        im.save(data,format="JPEG",quality=92)
        result=prepare_receipt_image(data.getvalue())
        self.assertLessEqual(result["width"],384)
        self.assertLessEqual(result["height"],1024)
        self.assertLessEqual(result["bytes"],96*1024)
        import base64
        with Image.open(io.BytesIO(base64.b64decode(result["image"]))) as printed:
            self.assertEqual(printed.format,"PNG")
            self.assertEqual(printed.mode,"1")
            self.assertLessEqual(printed.width,384)

    def test_brightness_reduces_black_dot_coverage(self):
        import base64
        gradient=Image.linear_gradient("L").resize((256,128))
        original=io.BytesIO()
        gradient.save(original,format="PNG")
        dark=prepare_receipt_image(original.getvalue(),brightness=0)
        light=prepare_receipt_image(original.getvalue(),brightness=60)
        def black_dots(item):
            with Image.open(io.BytesIO(base64.b64decode(item["image"]))) as im:
                return sum(1 for v in im.getdata() if v==0)
        self.assertLess(black_dots(light),black_dots(dark))

    def test_custom_print_width(self):
        picture=Image.new("RGB",(800,160),(110,120,130))
        output=io.BytesIO()
        picture.save(output,"PNG")
        result=prepare_receipt_image(output.getvalue(),width=480)
        self.assertEqual(result["width"],480)
        self.assertLessEqual(result["height"],240)

    def test_3_to_2_photo_reaches_configured_width(self):
        picture=Image.new("RGB",(1500,1000),(110,120,130))
        output=io.BytesIO()
        picture.save(output,"PNG")
        result=prepare_receipt_image(output.getvalue(),width=512)
        self.assertEqual(result["width"],512)
        self.assertEqual(result["height"],341)

    def test_portrait_photo_can_be_taller_than_240_dots(self):
        picture=Image.new("RGB",(800,1200),(110,120,130))
        output=io.BytesIO()
        picture.save(output,"PNG")
        result=prepare_receipt_image(output.getvalue(),width=512)
        self.assertEqual(result["width"],512)
        self.assertEqual(result["height"],768)

    def test_invalid_width_rejected(self):
        with self.assertRaises(ValueError):
            prepare_receipt_image(b"image",width=513)

    def test_invalid_brightness_rejected(self):
        with self.assertRaises(ValueError):
            prepare_receipt_image(b"image",brightness=99)

    def test_nonimage_rejected(self):
        with self.assertRaises(ValueError):
            prepare_receipt_image(b"not an image")

    def test_huge_source_bytes_rejected(self):
        with self.assertRaises(ValueError):
            prepare_receipt_image(b"x"*(MAX_UPLOAD+1))

    def test_source_pixel_budget_rejected(self):
        im=Image.new("1",(6000,6000))
        out=io.BytesIO()
        im.save(out,format="PNG")
        with self.assertRaises(ValueError):
            prepare_receipt_image(out.getvalue())

if __name__=="__main__":unittest.main()
