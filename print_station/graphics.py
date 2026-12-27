"""Bounded ESC/POS raster graphics for web, NFC and local artwork."""
import base64
import io
import re
import struct

from PIL import Image, ImageOps

HEAD_WIDTH = 512
DPI = 180
MAX_HEIGHT = 1024
MAX_PHOTO_HEIGHT = 6000
MAX_PHOTO_PIXELS = HEAD_WIDTH * MAX_HEIGHT
MAX_PNG = 96 * 1024
MAX_MASK_PNG = 3 * HEAD_WIDTH * MAX_HEIGHT + 16 * 1024
ALIGNMENTS = {"left": 0, "center": 1, "right": 2}
REALTIME_PREFIX = re.compile(rb"\x10(?=[\x04\x05\x14]|$)")
PRINT_BUFFER = b"\x1d(L\x02\x0002"
# GS ( K: slowest print speed, and each row heated in two parts. This lowers the
# current peaks for a weak 24 V supply. ESC @ and switching off undo both.
LOW_POWER = b"\x1d(K\x02\x002\x01" + b"\x1d(K\x02\x00a\x02"
LOW_POWER_EXTRA_SECONDS = 30


def guard_raster_pixels(data):
    """Remove dangerous real-time prefixes while leaving framing and size intact."""
    return REALTIME_PREFIX.sub(b"\x00", data)


def frame(width, rows, mode):
    stride = (width + 7) // 8
    if mode == "legacy":
        return b"\x1dv0\0" + struct.pack("<HH", stride, rows)
    length = 10 + stride * rows
    prefix = (b"\x1d(L" + struct.pack("<H", length) if length <= 65535
              else b"\x1d8L" + struct.pack("<I", length))
    return prefix + b"0p0\x01\x011" + struct.pack("<HH", width, rows)


def bands(image, mode):
    """Yield complete, length-delimited strips. A full 512×1024 strip uses GS 8 L."""
    width, height = image.size
    if not 1 <= width <= HEAD_WIDTH or not 1 <= height <= MAX_HEIGHT:
        raise ValueError("Graphics exceed printable dimensions")
    if mode not in ("modern", "legacy"):
        raise ValueError("Unknown graphics mode")
    stride = (width + 7) // 8
    # Pillow stores white as 1 and pads incomplete rows with 0. Invert the
    # pixels before packing so the unused bits remain zero (white on paper).
    dots = ImageOps.invert(image.convert("L")).convert("1", dither=Image.Dither.NONE).tobytes()
    start = 0
    while start < height:
        rows = height - start
        header = frame(width, rows, mode)
        while REALTIME_PREFIX.search(header):
            rows -= 1
            header = frame(width, rows, mode)
        yield header, guard_raster_pixels(dots[start * stride:(start + rows) * stride]), rows
        start += rows


def encode(image, mode="modern", alignment="center", *, legacy_feed=True):
    result = bytearray(b"\x1ba" + bytes([ALIGNMENTS[alignment]]))
    for header, payload, _ in bands(image, mode):
        result.extend(header)
        result.extend(payload)
        if mode == "modern":
            result.extend(PRINT_BUFFER)
    if mode == "legacy" and legacy_feed:
        result.extend(b"\n")
    result.extend(b"\x1ba\0")
    return bytes(result)


def thermal_preview(image, mode):
    """Show the same pixels sent to Epson, including real-time filtering."""
    dots = b"".join(payload for _, payload, _ in bands(image, mode))
    return ImageOps.invert(Image.frombytes("1", image.size, dots).convert("L")).convert("1")


def composite_white(image):
    rgba = image.convert("RGBA")
    white = Image.new("RGBA", rgba.size, "white")
    white.alpha_composite(rgba)
    return ImageOps.grayscale(white.convert("RGB"))


def load_png(encoded, max_width, byte_limit=MAX_PNG, *, max_height=MAX_HEIGHT):
    if not isinstance(encoded, str) or len(encoded) > byte_limit * 4 // 3:
        raise ValueError("Image exceeds its storage limit")
    try:
        binary = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(binary)) as image:
            if (image.format != "PNG" or not 1 <= image.width <= max_width
                    or not 1 <= image.height <= max_height
                    or image.width * image.height > max(MAX_PHOTO_PIXELS, max_width * MAX_HEIGHT)):
                raise ValueError("Image is outside the printable dimensions")
            return image.copy()
    except (OSError, ValueError, Image.DecompressionBombError) as exc:
        raise ValueError(f"Invalid receipt PNG (maximum {max_width} × {max_height} dots)") from exc


def decode_png(encoded, max_width, *, max_height=MAX_HEIGHT):
    image = load_png(encoded, max_width, max_height=max_height)
    return image if image.mode == "1" else composite_white(image).point(lambda value: 255 if value >= 150 else 0, "1")


def photo_mask(encoded, size):
    mask = load_png(encoded, size[0], MAX_MASK_PNG, max_height=max(MAX_HEIGHT, size[1]))
    if mask.size != size or mask.mode not in ("1", "L", "RGB"):
        raise ValueError("Image transparency must match the photo")
    # The red channel of an editable mask is the effective alpha. Green
    # keeps the original alpha and blue keeps the distance from white.
    return mask


def photo_alpha(mask):
    return mask.getchannel("R") if mask.mode == "RGB" else mask.convert("L")


def photo_on_paper(bitmap, mask):
    if mask is None:
        return bitmap
    gray = Image.composite(bitmap.convert("L"), Image.new("L", bitmap.size, 255), photo_alpha(mask))
    return gray.point(lambda value: 255 if value >= 128 else 0, "1")


def fit_saved_png(encoded, max_width):
    """Fit a bounded PNG from before a printable-width change."""
    image = decode_png(encoded, 576)  # previous releases accepted up to 576
    if image.width <= max_width:
        return encoded
    height = max(1, round(image.height * max_width / image.width))
    image = image.resize((max_width, height), Image.Resampling.NEAREST)
    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return base64.b64encode(output.getvalue()).decode("ascii")

def feed(dots):
    result = bytearray()
    while dots:
        step = min(255, dots)
        result.extend(b"\x1bJ" + bytes([step]))
        dots -= step
    return bytes(result)


def finish(conf):
    mode = conf.get("cut_mode") or ("partial" if conf["cut"] else "none")
    dots = round(float(conf["feed_mm"]) * DPI / 25.4)
    if mode == "feed_partial":
        extra = min(255, dots)
        return feed(dots - extra) + b"\x1dVB" + bytes([extra])
    if mode == "paper_saving":
        return b"\x1dVB\0"
    return feed(dots) + (b"\x1dV\x01" if mode == "partial" else b"")


def paper_allowance_mm(conf, default_cutter=0):
    mode = conf.get("cut_mode") or ("partial" if conf["cut"] else "none")
    return {"feed_mm": 0 if mode == "paper_saving" else round(float(conf["feed_mm"])),
            "cutter_mm": 0 if mode == "none" else int(conf.get("cutter_allowance_mm") or default_cutter)}
