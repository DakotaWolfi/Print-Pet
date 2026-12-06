"""Bounded Pillow image editing and thermal preview."""
import base64
import io
from PIL import Image, ImageEnhance, ImageOps
from graphics import HEAD_WIDTH, MAX_HEIGHT, MAX_PNG, composite_white, thermal_preview

MAX_UPLOAD = 12 * 1024 * 1024
MAX_PIXELS = 32_000_000
MAX_PRINT_HEIGHT = MAX_HEIGHT
FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "GIF", "TIFF"}
BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))


def number(data, name, default, minimum, maximum):
    value = data.get(name, default)
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ValueError(f"Invalid {name}")
    return value


def choice(data, name, default, choices):
    value = data.get(name, default)
    if value not in choices:
        raise ValueError(f"Invalid {name}")
    return value


def transform(source, options, width):
    rotation = choice(options, "rotation", 0, (0, 90, 180, 270))
    if rotation:
        source = source.rotate(-rotation, expand=True)
    for key, op in (("flip_x", Image.Transpose.FLIP_LEFT_RIGHT),
                    ("flip_y", Image.Transpose.FLIP_TOP_BOTTOM)):
        if choice(options, key, False, (False, True)):
            source = source.transpose(op)
    left = number(options, "left", 0, 0, .99)
    top = number(options, "top", 0, 0, .99)
    right = number(options, "right", 1, .01, 1)
    bottom = number(options, "bottom", 1, .01, 1)
    zoom = number(options, "zoom", 1, 1, 5)
    x = number(options, "x", .5, 0, 1)
    y = number(options, "y", .5, 0, 1)
    if right - left < .009 or bottom - top < .009:
        raise ValueError("Crop needs positive width and height")
    w, h = source.size
    avail_w, avail_h = max(1, round((right - left) * w)), max(1, round((bottom - top) * h))
    cw, ch = max(1, round(avail_w / zoom)), max(1, round(avail_h / zoom))
    sx = min(w - cw, round(left * w + (avail_w - cw) * x))
    sy = min(h - ch, round(top * h + (avail_h - ch) * y))
    source = source.crop((sx, sy, sx + cw, sy + ch))
    mode = choice(options, "fit", "original", ("original", "fit", "fill", "maximum"))
    if mode == "fill":
        height = round(number(options, "fill_height", 320, 8, MAX_HEIGHT))
        return ImageOps.fit(source, (width, height), Image.Resampling.LANCZOS, centering=(x, y))
    scale = min(width / cw, MAX_HEIGHT / ch)
    if mode == "original":
        scale = min(1, scale)
    return source.resize((max(1, round(cw * scale)), max(1, round(ch * scale))), Image.Resampling.LANCZOS)


def prepare_receipt_image(raw, brightness=25, width=384, options=None, mode="modern"):
    if type(width) is not int or not 1 <= width <= HEAD_WIDTH:
        raise ValueError("Invalid printable width")
    if type(brightness) is not int or not 0 <= brightness <= 70:
        raise ValueError("Brightness must be between 0 and 70")
    if not isinstance(raw, (bytes, bytearray)) or not 0 < len(raw) <= MAX_UPLOAD:
        raise ValueError("Source image exceeds 12 MiB upload limit")
    options = {} if options is None else options
    if not isinstance(options, dict):
        raise ValueError("Invalid image adjustments")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("Image dimensions exceed 32 megapixels")
            if image.format not in FORMATS:
                raise ValueError("Unsupported image type")
            source_width, source_height = image.size
            original = ImageOps.exif_transpose(image)
            proxy = None
            if options.get("source_proxy") is True:
                small = original.copy()
                small.thumbnail((700, 450), Image.Resampling.LANCZOS)
                proxy = io.BytesIO()
                small.convert("RGB").save(proxy, format="JPEG", quality=85)
            source = transform(original, options, width)
            gray = composite_white(source)
            mask = None
            if options.get("alpha") is True and ("A" in source.getbands() or "transparency" in source.info):
                alpha = source.convert("RGBA").getchannel("A")
                if alpha.getextrema()[0] < 128:
                    mask = io.BytesIO()
                    alpha.point(lambda value: 255 if value >= 128 else 0, "1").save(mask, format="PNG", optimize=True)
        if not options or options.get("auto_contrast") is True:
            gray = ImageOps.autocontrast(gray, cutoff=1)
        gray = ImageEnhance.Brightness(gray).enhance(number(options, "brightness", 1, .1, 2))
        gray = ImageEnhance.Contrast(gray).enhance(number(options, "contrast", 1, .1, 3))
        gamma = number(options, "gamma", 1 - brightness / 100, .2, 4)
        gray = gray.point([round(255 * (value / 255) ** gamma) for value in range(256)])
        if choice(options, "invert", False, (False, True)):
            gray = ImageOps.invert(gray)
        threshold = round(number(options, "threshold", 128, 1, 254))
        dither = choice(options, "dither", "diffusion", ("none", "diffusion", "ordered"))
        if dither == "diffusion":
            gray = gray.point([max(0, min(255, v + 128 - threshold)) for v in range(256)])
            bitmap = gray.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
        elif dither == "ordered":
            w, h = gray.size
            pixels = bytes(255 if level >= threshold + BAYER[(i // w) % 4][i % 4] * 12 - 90 else 0
                           for i, level in enumerate(gray.tobytes()))
            bitmap = Image.frombytes("L", (w, h), pixels).convert("1", dither=Image.Dither.NONE)
        else:
            bitmap = gray.point(lambda value: 255 if value >= threshold else 0, "1")
        output = io.BytesIO()
        bitmap.save(output, format="PNG", optimize=True)
        png = output.getvalue()
        if len(png) > MAX_PNG:
            raise ValueError("Image cannot be compressed for receipt")
        preview = io.BytesIO()
        thermal_preview(bitmap, mode).save(preview, format="PNG", optimize=True)
        return {**({"mask": base64.b64encode(mask.getvalue()).decode("ascii")} if mask else {}),
                **({"source_preview": base64.b64encode(proxy.getvalue()).decode("ascii")} if proxy else {}),
                "image": base64.b64encode(png).decode("ascii"),
                "preview": base64.b64encode(preview.getvalue()).decode("ascii"),
                "width": bitmap.width, "height": bitmap.height,
                "source_width": source_width, "source_height": source_height, "bytes": len(png)}
    except (OSError, Image.DecompressionBombError) as exc:
        raise ValueError("Cannot decode this image") from exc
