"""Validate and render structured receipt blocks. ESC/POS bytes are server-owned."""
import base64
import io
import re
import struct
from pathlib import Path
import sys

from PIL import Image, ImageDraw
import qrcode
from qrcode import util as qr_util

import graphics

TEXT = {"text", "heading", "pair"}
SHAPES = {"line", "vertical", "frame", "separator"}
BARCODES = {"qr", "code128", "datamatrix", "ean13", "aztec"}
ITEM_TYPES = TEXT | SHAPES | BARCODES | {"rule", "blank", "image"}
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


def ascii_text(text, limit):
    return "".join(c if 32 <= ord(c) < 127 else "?" for c in text)[:limit]


def area(left, width):
    return b"\x1dL" + struct.pack("<H", left) + b"\x1dW" + struct.pack("<H", width)


def dimensions(conf):
    left = int(conf.get("print_margin_left", 0))
    width = int(conf.get("print_area_dots", graphics.HEAD_WIDTH)) - left
    return left, width


def clean_item(entry, typ):
    item = {"type": typ, "text": str(entry.get("text", "")), "label": str(entry.get("label", ""))}
    if len(item["text"]) > 160 or len(item["label"]) > 40 or any(
            c in "\r\n" for c in item["text"] + item["label"]):
        raise ValueError("Receipt item too long")
    if typ in TEXT and not item["text"].strip():
        raise ValueError("Receipt line cannot be empty")
    if typ in TEXT | SHAPES | BARCODES | {"image"}:
        item["align"] = choice(entry, "align", "center" if typ in BARCODES | {"image"} else "left",
                               graphics.ALIGNMENTS)
        item["padding"] = integer(entry, "padding", 0, 0, 80)
    if typ in TEXT:
        item.update(size=integer(entry, "size", 1, 1, 3),
                    spacing=integer(entry, "spacing", 30, 18, 80),
                    rotation=choice(entry, "rotation", "normal", ("normal", "90", "180")),
                    pair_layout=choice(entry, "pair_layout", "inline", ("inline", "columns")),
                    bold=boolean(entry, "bold"), underline=boolean(entry, "underline"),
                    inverse=boolean(entry, "inverse"))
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
        item["image"] = entry.get("image", "")
        item["full_width"] = boolean(entry, "full_width")
    return item


def encode_text(item, width):
    kind = item["type"]
    text = ascii_text(item["text"], 160)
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
    raw = text.encode("ascii") + b"\n"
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


def barcode(item, width, preview=False):
    typ, message, module = item["type"], item["text"], item["module"]
    if not re.fullmatch(r"[ -~]{1,120}", message) or not message.strip():
        raise ValueError("Enter 1–120 printable ASCII barcode characters")
    data = message.encode("ascii")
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
        qr = qrcode.QRCode(error_correction=QR_EC[item["ecc"]], border=0, box_size=module)
        qr.add_data(qr_util.QRData(data, mode=qr_util.MODE_8BIT_BYTE))
        qr.make(fit=True)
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
                       (36, 86), (40, 114), (44, 144)) if capacity >= len(data))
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
        try:
            import zxingcpp
        except ImportError:
            # Optional installation directory for the existing system-Python unit.
            preview_packages = Path(__file__).with_name(".venv") / "preview"
            if not preview_packages.is_dir():
                raise
            if str(preview_packages) not in sys.path:
                sys.path.append(str(preview_packages))
            import zxingcpp
        fmt = getattr(zxingcpp.BarcodeFormat, zxing_name)
        options = {"ecLevel": f"{item['aztec_ecc']}%"} if typ == "aztec" else {}
        encoded_barcode = zxingcpp.create_barcode(message, fmt, **options)
        bitmap = zxingcpp.write_barcode_to_image(encoded_barcode, scale=1, add_hrt=item["hri"],
                                                  add_quiet_zones=False)
        image = Image.fromarray(bitmap).convert("1").resize((modules * module, height), Image.Resampling.NEAREST)
    if image is not None:
        output = io.BytesIO()
        image.save(output, format="PNG")
        return {"image": base64.b64encode(output.getvalue()).decode(), "width": image.width,
                "height": image.height, "quiet": quiet}
    return raw, height, quiet


def render_item(item, conf, left, width):
    typ = item["type"]
    padding = item.get("padding", 0)
    extra_black, extra_area = 0, 0
    mode = conf.get("graphics_mode", "modern")
    if typ in TEXT:
        raw, height = encode_text(item, width)
        if item["inverse"]:
            extra_black = min(width, len(item["text"]) * 12 * item["size"]) * height
    elif typ in SHAPES | {"image"}:
        available = width if item.get("full_width") else min(width, int(conf["image_width_dots"]))
        bitmap = graphics.decode_png(item["image"], available) if typ == "image" else draw_shape(item, width)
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
