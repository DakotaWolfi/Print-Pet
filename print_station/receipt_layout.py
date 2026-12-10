"""Validate and render structured receipt blocks. ESC/POS bytes are server-owned."""
import base64
import io
import re
import struct
import unicodedata
from pathlib import Path
import sys

from PIL import Image, ImageDraw, ImageOps
import qrcode
from qrcode import util as qr_util
from qrcode.exceptions import DataOverflowError

import graphics
import dither

TEXT = {"text", "heading", "pair"}
SHAPES = {"line", "vertical", "frame", "separator"}
BARCODES = {"qr", "code128", "datamatrix", "ean13", "aztec"}
BARCODE_LIMITS = {"qr": 2953, "code128": 253, "datamatrix": 1558, "aztec": 1914, "ean13": 13}
ITEM_TYPES = TEXT | SHAPES | BARCODES | {"rule", "blank", "image", "columns"}
MAX_HEIGHT = 4800
MAX_IMAGE_DOTS = 1_300_000
MAX_BLACK_DOTS = 910_000
QR_EC = dict(zip("LMQH", (qrcode.constants.ERROR_CORRECT_L, qrcode.constants.ERROR_CORRECT_M,
                         qrcode.constants.ERROR_CORRECT_Q, qrcode.constants.ERROR_CORRECT_H)))


def choice(values, key, default, options):
    val = values.get(key, default)
    if not isinstance(val, str) or val not in options:
        raise ValueError(f"Invalid {key}")
    return val


def integer(values, key, default, low, high):
    val = values.get(key, default)
    if type(val) is not int or not low <= val <= high:
        raise ValueError(f"{key} must be {low}–{high}")
    return val


def boolean(values, key):
    val = values.get(key, False)
    if not isinstance(val, bool):
        raise ValueError(f"Invalid {key}")
    return val


# Epson ESC t 2: PC850 multilingual, including German and French accents.
NATIVE_CODEPAGE = b"\x1bt\x02"

def native_text(text, limit):
    text = unicodedata.normalize("NFC", str(text))
    return "".join(c if c.isprintable() else "?" for c in text)[:limit]

def ascii_text(text, limit):
    # Historical helper name retained for callers; one byte per printer glyph.
    return native_text(text, limit).encode("cp850", errors="replace").decode("cp850")


def area(left, width):
    return b"\x1dL" + struct.pack("<H", left) + b"\x1dW" + struct.pack("<H", width)


def dimensions(conf):
    left = int(conf.get("print_margin_left", 0))
    width = int(conf.get("print_area_dots", graphics.HEAD_WIDTH)) - left
    return left, width


def clean_photo(entry):
    photo = {}
    for key, cap in (("image", graphics.MAX_PNG), ("mask", graphics.MAX_MASK_PNG)):
        value = entry.get(key, "")
        if not isinstance(value, str) or len(value) > cap * 4 // 3:
            raise ValueError(f"Invalid photo {key}")
        if value or key == "image":
            photo[key] = value
    if "white_tolerance" in entry:
        if "mask" not in photo:
            raise ValueError("Missing editable photo mask")
        photo.update(white_tolerance=integer(entry, "white_tolerance", 0, 0, 64),
                     remove_white=boolean(entry, "remove_white"))
    if "dither" in entry:
        photo["dither"] = choice(entry, "dither", "diffusion", dither.METHODS)
    if "dither_threshold" in entry:
        photo["dither_threshold"] = integer(entry, "dither_threshold", 128, 1, 254)
    return photo


def clean_item(entry, typ):
    item = {"type": typ, "text": str(entry.get("text", "")), "label": str(entry.get("label", ""))}
    if len(item["text"]) > BARCODE_LIMITS.get(typ, 160) or len(item["label"]) > 40 or any(
            c in "\r\n" for c in item["text"] + item["label"]):
        raise ValueError("Receipt item too long")
    if typ in TEXT and not item["text"].strip():
        raise ValueError("Receipt line cannot be empty")
    if typ in TEXT | SHAPES | BARCODES | {"image", "columns"}:
        item["align"] = choice(entry, "align", "center" if typ in BARCODES | {"image"} else "left",
                               graphics.ALIGNMENTS)
        item["padding"] = integer(entry, "padding", 0, 0, 80)
    if typ in TEXT | {"columns"}:
        item.update(size=integer(entry, "size", 1, 1, 3),
                    spacing=integer(entry, "spacing", 30, 18, 80),
                    rotation=choice(entry, "rotation", "normal", ("normal", "90", "180")),
                    pair_layout=choice(entry, "pair_layout", "inline", ("inline", "columns")),
                    bold=boolean(entry, "bold"), underline=boolean(entry, "underline"),
                    inverse=boolean(entry, "inverse"))
    if typ == "columns":
        cells = entry.get("cells")
        if (not isinstance(cells, list) or len(cells) not in (2, 3) or not any(cells)
                or any(not isinstance(value, str) or len(value) > 40 or "\n" in value or "\r" in value for value in cells)):
            raise ValueError("Enter two or three column values")
        item["cells"] = cells
        if item["rotation"] != "normal":
            raise ValueError("Column rows use unrotated text")
    if typ in SHAPES:
        item.update(width=integer(entry, "width", 100, 5, 100),
                    height=integer(entry, "height", 48 if typ in {"frame", "vertical"} else 12, 3, 320),
                    weight=integer(entry, "weight", 2, 1, 8))
    if typ in BARCODES:
        item.update(module=integer(entry, "module", 3 if typ not in {"code128", "ean13"} else 2, 2, 8),
                    height=integer(entry, "height", 56, 20, 160),
                    ecc=choice(entry, "ecc", "M", QR_EC),
                    aztec_ecc=integer(entry, "aztec_ecc", 23, 5, 95),
                    hri=boolean(entry, "hri"))
    if typ == "image":
        item.update(clean_photo(entry))
        item["full_width"] = boolean(entry, "full_width")
    return item


def encode_text(item, width):
    kind = item["type"]
    text = ascii_text(item["text"], 160)
    if kind == "columns":
        cells = [ascii_text(value, 40) for value in item["cells"]]
        columns = width // (12 * item["size"])
        slots = [columns * (i + 1) // len(cells) - columns * i // len(cells) for i in range(len(cells))]
        if any(len(value) > slot for value, slot in zip(cells, slots)):
            raise ValueError("A column is too narrow for its text. Shorten the text or reduce its size.")
        parts = [value.ljust(slot) if i == 0 else value.rjust(slot) if i == len(cells)-1 else value.center(slot)
                 for i, (value, slot) in enumerate(zip(cells, slots))]
        text = "".join(parts)
    if kind == "heading":
        text = text.upper()[:42]
    if kind == "pair":
        label = ascii_text(item["label"], 40)
        if item["pair_layout"] == "columns":
            columns = width // (12 * item["size"])
            if len(label) + len(text) + 1 > columns or item["rotation"] != "normal":
                raise ValueError("Label and value must fit on one unrotated line")
            text = label + " " * (columns - len(label) - len(text)) + text
        else:
            text = label + ": " + text
    size = item["size"]
    rows = max(1, (len(text) + max(1, width // (12 * size)) - 1) // max(1, width // (12 * size)))
    height = rows * max(item["spacing"], size * 24)
    default = (size == 1 and item["spacing"] == 30 and item["rotation"] == "normal"
               and item["align"] == "left" and not any(item[key] for key in ("bold", "underline", "inverse")))
    raw = text.encode("cp850", errors="replace") + b"\n"
    if item["rotation"] == "90":
        cols = max(1, width // (24 * size))
        height = max(1, (len(text) + cols - 1) // cols) * max(item["spacing"], size * 24)
    if default:
        return raw, height
    rotation = item["rotation"]
    align = graphics.ALIGNMENTS[item["align"]]
    raw = (b"\x1ba" + bytes([align]) + b"\x1d!" + bytes([(size - 1) * 17])
           + b"\x1b3" + bytes([item["spacing"]]) + b"\x1bE" + bytes([item["bold"]])
           + b"\x1b-" + bytes([item["underline"]]) + b"\x1dB" + bytes([item["inverse"]])
           + b"\x1bV" + bytes([rotation == "90"]) + b"\x1b{" + bytes([rotation == "180"])
           + raw + b"\x1bV\0\x1b{\0\x1dB\0\x1b-\0\x1bE\0\x1b2\x1d!\0\x1ba\0")
    return raw, height


def draw_shape(item, available):
    typ = item["type"]
    width = max(1, available * item["width"] // 100) if typ != "vertical" else item["weight"]
    height = item["height"]
    weight = min(item["weight"], width, height)
    image = Image.new("1", (width, height), 1)
    draw = ImageDraw.Draw(image)
    if typ == "frame":
        draw.rectangle((0, 0, width - 1, height - 1), outline=0, width=weight)
    elif typ == "vertical":
        draw.rectangle((0, 0, width - 1, height - 1), fill=0)
    elif typ == "separator":
        for x in range(0, width, weight * 6):
            draw.rectangle((x, height // 2, min(width - 1, x + weight * 3 - 1),
                            min(height - 1, height // 2 + weight - 1)), fill=0)
    else:
        draw.rectangle((0, (height - weight) // 2, width - 1, (height + weight) // 2 - 1), fill=0)
    return image


def symbol(command, fn, data):
    body = bytes([command, fn]) + data
    return b"\x1d(k" + struct.pack("<H", len(body)) + body


def zxing():
    try:
        import zxingcpp
    except ImportError:
        # Installation directory for the existing system-Python unit.
        preview_packages = Path(__file__).with_name(".venv") / "preview"
        if not preview_packages.is_dir():
            raise
        if str(preview_packages) not in sys.path:
            sys.path.append(str(preview_packages))
        import zxingcpp
    return zxingcpp


def barcode_text(kind, message):
    if not isinstance(message, str) or not message.strip():
        raise ValueError("Enter barcode content")
    if kind == "ean13":
        if not re.fullmatch(r"[0-9]{12,13}", message):
            raise ValueError("EAN-13 needs 12 digits plus an optional check digit")
        check = (10 - sum(int(c) * (1 if i % 2 == 0 else 3)
                          for i, c in enumerate(message[:12])) % 10) % 10
        if len(message) == 13 and int(message[-1]) != check:
            raise ValueError("Invalid EAN-13 check digit")
    if not re.fullmatch(r"[ -~]+", message):
        raise ValueError("Use printable ASCII barcode characters (letters, digits and punctuation)")
    if len(message) > BARCODE_LIMITS[kind]:
        raise ValueError(f"{kind.upper()} exceeds its encoder's data limit")
    return message.encode("ascii")


def qr_capacity(width, module, ecc):
    version = min(40, (width // module - 25) // 4)  # 17 + 4*version, plus 8 quiet modules
    if version < 1:
        return 0
    bits = qr_util.BIT_LIMIT_TABLE[QR_EC[ecc]][version]
    return (bits - (12 if version < 10 else 20)) // 8


def barcode_capacity(item, width, *, native=True):
    module = item["module"]
    if item["type"] == "qr":
        return qr_capacity(width, module, item["ecc"])
    if item["type"] == "ean13":
        return 13
    if item["type"] == "code128" and native:
        return max(0, min(253 - item["text"].count("{"), (width // module - 33) // 11 - 2))
    return None


def qr_bitmap(data, module, ecc):
    qr = qrcode.QRCode(error_correction=QR_EC[ecc], border=0, box_size=module)
    qr.add_data(qr_util.QRData(data, mode=qr_util.MODE_8BIT_BYTE))
    try:
        qr.make(fit=True)
    except DataOverflowError as exc:
        raise ValueError("QR Code exceeds its encoder's capacity") from exc
    return qr


ZXING_NAMES = {"code128": "Code128", "ean13": "EAN13", "qr": "QRCode",
               "datamatrix": "DataMatrix", "aztec": "Aztec"}


def zxing_bitmap(item, module, *, quiet=False):
    library = zxing()
    kind = item["type"]
    options = {"ecLevel": f"{item['aztec_ecc']}%"} if kind == "aztec" else {}
    encoded = library.create_barcode(item["text"], getattr(library.BarcodeFormat, ZXING_NAMES[kind]), **options)
    image = library.write_barcode_to_image(encoded, scale=module, add_hrt=item["hri"], add_quiet_zones=quiet)
    return Image.fromarray(image).convert("1")


def raster_symbol(item, width, height, max_height=None):
    """Rasterize at whole modules and reserve a white quiet area per code."""
    kind, module = item["type"], item["module"]
    data = barcode_text(kind, item["text"])
    room = min(width, height)
    if kind == "qr":
        allowed = qr_capacity(room, module, item["ecc"])
        if len(data) > allowed:
            raise ValueError(f"QR Code is {len(data)-allowed} bytes over capacity. Enlarge the box, use smaller modules or shorten the text.")
        ink = qr_bitmap(data, module, item["ecc"]).make_image().convert("1")
    else:
        ink = zxing_bitmap(item, module)
    quiet = symbol_quiet(kind, module)
    if kind in {"code128", "ean13"} and width > 2 * quiet:
        # Preserve the exact horizontal module widths while fitting bar height.
        ink = ink.resize((ink.width, max(20, min(max_height or height, height - 2 * quiet))), Image.Resampling.NEAREST)
    if ink.width + 2 * quiet > width or ink.height + 2 * quiet > height:
        raise ValueError("Code and quiet area are too large. Enlarge the box, use smaller modules or shorten the text.")
    return ImageOps.expand(ink, border=quiet, fill=1)


def symbol_quiet(kind, module):
    return {"qr": 4, "datamatrix": 2, "aztec": 2, "ean13": 11, "code128": 10}[kind] * module


def symbol_reads(image, item):
    try:
        library = zxing()
        refs = getattr(library.BarcodeFormat, ZXING_NAMES[item["type"]])
        result = library.read_barcode(image.convert("L"), formats=refs)
    except (ImportError, ValueError, RuntimeError):
        return False
    expected = item["text"]
    if item["type"] == "ean13" and len(expected) == 12:
        return result is not None and result.text.startswith(expected)
    return result is not None and result.text == expected


def barcode(item, width, preview=False):
    typ, message, module = item["type"], item["text"], item["module"]
    data = barcode_text(typ, message)
    capacity = barcode_capacity(item, width)
    if typ in ("qr", "code128") and len(data) > capacity:
        raise ValueError(f"{typ.upper()} is {len(data)-capacity} bytes over capacity. Use smaller modules or shorten the text.")
    image = None
    zxing_name = None
    linear = typ in {"code128", "ean13"}
    quiet = {"qr": 4, "datamatrix": 1, "aztec": 2}.get(typ, 11 if typ == "ean13" else 10) * module
    if linear:
        if module > 6:
            raise ValueError("Linear barcode modules must be 2–6 dots")
        if typ == "code128":
            encoded = b"{B" + data.replace(b"{", b"{{")
            modules = 11 * (len(data) + 2) + 13
            command = 73
            zxing_name = "Code128"
        else:
            if not re.fullmatch(r"[0-9]{12,13}", message):
                raise ValueError("EAN-13 needs 12 digits plus an optional check digit")
            check = (10 - sum(int(c) * (1 if i % 2 == 0 else 3) for i, c in enumerate(message[:12])) % 10) % 10
            if len(message) == 13 and int(message[-1]) != check:
                raise ValueError("Invalid EAN-13 check digit")
            encoded, modules, command = data[:12], 95, 67
            zxing_name = "EAN13"
        height = item["height"] + (30 if item["hri"] else 0)
        raw = (b"\x1dw" + bytes([module]) + b"\x1dh" + bytes([item["height"]])
               + b"\x1dH" + bytes([2 if item["hri"] else 0]) + b"\x1dk"
               + bytes([command, len(encoded)]) + encoded + b"\x1dH\0")
    elif typ == "qr":
        qr = qr_bitmap(data, module, item["ecc"])
        modules = qr.modules_count
        height = modules * module
        if preview:
            image = qr.make_image().convert("1")
        raw = (symbol(49, 65, b"2\0") + symbol(49, 67, bytes([module]))
               + symbol(49, 69, bytes([48 + "LMQH".index(item["ecc"])]))
               + symbol(49, 80, b"0" + data) + symbol(49, 81, b"0"))
    elif typ == "datamatrix":
        # One codeword per ASCII character is a conservative capacity bound.
        modules = next(side for side, capacity in ((10, 3), (12, 5), (14, 8), (16, 12),
                       (18, 18), (20, 22), (22, 30), (24, 36), (26, 44), (32, 62),
                       (36, 86), (40, 114), (44, 144), (48, 174), (52, 204), (64, 280),
                       (72, 368), (80, 456), (88, 576), (96, 696), (104, 816), (120, 1050),
                       (132, 1304), (144, 1558)) if capacity >= len(data))
        height = modules * module
        zxing_name = "DataMatrix"
        raw = (symbol(54, 66, bytes([0, modules, modules])) + symbol(54, 67, bytes([module]))
               + symbol(54, 80, b"0" + data) + symbol(54, 81, b"0"))
    else:
        # A byte-mode upper bound including Reed-Solomon overhead governs fit.
        ecc = item["aztec_ecc"]
        bits = (len(data) * 8 + 50) / (1 - ecc / 100) + 48
        layers = next((layer for layer in range(4, 33) if (112 + 16 * layer) * layer >= bits), None)
        if layers is None:
            raise ValueError("Use less content or lower Aztec error correction")
        base = 14 + 4 * layers
        modules = base + 1 + 2 * ((base // 2 - 1) // 15)
        height = modules * module
        zxing_name = "Aztec"
        raw = (symbol(53, 66, bytes([0, layers])) + symbol(53, 67, bytes([module]))
               + symbol(53, 69, bytes([ecc])) + symbol(53, 80, b"0" + data) + symbol(53, 81, b"0"))
    if modules * module + 2 * quiet > width:
        raise ValueError("Barcode is too wide. Use smaller modules or shorter content")
    if preview and zxing_name:
        image = zxing_bitmap(item, 1).resize((modules * module, height), Image.Resampling.NEAREST)
    if image is not None:
        output = io.BytesIO()
        image.save(output, format="PNG")
        return {"image": base64.b64encode(output.getvalue()).decode(), "width": image.width,
                "height": image.height, "quiet": quiet, "capacity": capacity, "bytes": len(data)}
    return raw, height, quiet


def render_item(item, conf, left, width):
    typ = item["type"]
    padding = item.get("padding", 0)
    extra_black, extra_area = 0, 0
    mode = conf.get("graphics_mode", "modern")
    if typ in TEXT | {"columns"}:
        raw, height = encode_text(item, width)
        if item["inverse"]:
            extra_black = min(width, len(item["text"]) * 12 * item["size"]) * height
    elif typ in SHAPES | {"image"}:
        available = width if item.get("full_width") else min(width, int(conf["image_width_dots"]))
        if typ == "image":
            picture = graphics.decode_png(item["image"], available)
            mask = graphics.photo_mask(item["mask"], picture.size) if item.get("mask") else None
            bitmap = graphics.photo_on_paper(picture, mask)
        else:
            bitmap = draw_shape(item, width)
        raw = graphics.encode(bitmap, mode, item["align"])
        height = bitmap.height + (30 if mode == "legacy" else 0)
        extra_area = bitmap.width * bitmap.height
        extra_black = bitmap.histogram()[0]
    elif typ in BARCODES:
        raw, height, quiet = barcode(item, width)
        raw = (graphics.feed(quiet) + area(left + quiet, width - 2 * quiet)
               + b"\x1ba" + bytes([graphics.ALIGNMENTS[item["align"]]]) + raw + b"\x1ba\0"
               + area(left, width) + graphics.feed(quiet))
        height += 2 * quiet
    else:
        raw = b"-" * 32 + b"\n" if typ == "rule" else b"\n"
        height = 30
    return graphics.feed(padding) + raw + graphics.feed(padding), height + 2 * padding, extra_area, extra_black
