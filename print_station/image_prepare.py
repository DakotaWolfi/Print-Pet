"""Bounded Pillow image editing and thermal preview."""
import base64
import io
import math
from PIL import Image, ImageChops, ImageEnhance, ImageOps
from graphics import HEAD_WIDTH, MAX_HEIGHT, MAX_MASK_PNG, MAX_PHOTO_HEIGHT, MAX_PHOTO_PIXELS, MAX_PNG, composite_white
import dither

MAX_UPLOAD = 12 * 1024 * 1024
MAX_PIXELS = 32_000_000
MAX_PRINT_HEIGHT = MAX_HEIGHT
FORMATS = {"PNG", "JPEG", "WEBP", "BMP", "GIF", "TIFF"}
MAX_WHITE_TOLERANCE = 64
try:
    import pillow_heif
except ImportError:
    pillow_heif = None
else:
    pillow_heif.register_heif_opener(thumbnails=False)
    FORMATS.add("HEIF")


def looks_like_heif(raw):
    # ISO Base Media File Format brand. MIME and filename are advisory.
    brands = (b"heic", b"heix", b"hevc", b"hevx", b"mif1", b"msf1")
    if raw[4:8] != b"ftyp":
        return False
    size = min(int.from_bytes(raw[:4], "big"), len(raw), 128)
    return raw[8:12] in brands or any(raw[i:i+4] in brands for i in range(16, size, 4))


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


def target_size(w, h, width, height, *, upscale=True):
    scale = min(width / w, height / h, math.sqrt(MAX_PHOTO_PIXELS / (w * h)))
    if not upscale:
        scale = min(1, scale)
    target_w, target_h = max(1, round(w * scale)), max(1, round(h * scale))
    if target_w * target_h > MAX_PHOTO_PIXELS:
        target_h = MAX_PHOTO_PIXELS // target_w
    return target_w, target_h


def transform(source, options, width, max_height=MAX_HEIGHT):
    width = min(width, round(number(options, "frame_width", width, 1, 4096)))
    max_height = min(max_height, round(number(options, "frame_height", max_height, 1, MAX_PHOTO_HEIGHT)))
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
    resample = Image.Resampling.NEAREST if options.get("processed_source") is True else Image.Resampling.LANCZOS
    aspect = options.get("frame_ratio")
    if aspect is not None:
        aspect = number(options, "frame_ratio", 1, 1 / MAX_PHOTO_HEIGHT, 4096)
        target = target_size(aspect, 1, width, max_height)
        return ImageOps.fit(source, target, resample, centering=(x, y))
    if mode == "fill":
        height = round(number(options, "fill_height", 320, 8, max_height))
        return ImageOps.fit(source, target_size(width, height, width, max_height), resample, centering=(x, y))
    target = target_size(cw, ch, width, max_height, upscale=mode != "original")
    return source.resize(target, resample)


def photo_channels(source, packed, remove_white, tolerance, preserve_alpha):
    if packed:
        gray, original_alpha, distance = source.split()
    elif remove_white or preserve_alpha:
        rgba = source.convert("RGBA")
        red, green, blue, original_alpha = rgba.split()
        gray = ImageOps.grayscale(rgba)
        if remove_white:
            distance = ImageOps.invert(ImageChops.darker(ImageChops.darker(red, green), blue))
            distance = distance.point(lambda value: min(value, MAX_WHITE_TOLERANCE + 1))
    else:
        return composite_white(source), None, None

    alpha = original_alpha
    if remove_white:
        alpha = ImageChops.multiply(alpha, distance.point(lambda value: 255 if value > tolerance else 0))
    if packed or remove_white:
        # Retain the original alpha and white levels so a saved image can
        # change tolerance or restore its background without the upload.
        mask = Image.merge("RGB", (alpha, original_alpha, distance))
    else:
        mask = alpha if alpha.getextrema()[0] < 255 else None
    return gray, alpha, mask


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
    packed = options.get("packed_source") is True
    max_height = MAX_PHOTO_HEIGHT if options.get("studio") is True else MAX_HEIGHT
    remove_white = choice(options, "remove_white", False, (False, True))
    tolerance = round(number(options, "white_tolerance", 0, 0, MAX_WHITE_TOLERANCE))
    if pillow_heif is None and looks_like_heif(raw):
        raise ValueError("HEIC decoding is unavailable on this station. Export the photo as JPEG or turn off high-efficiency pictures in Camera settings.")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            if image.format not in FORMATS:
                raise ValueError("Unsupported image type")
            source_width, source_height = image.size
            # JPEG supports reduced-resolution decoding before allocating its
            # full raster. Keep Pillow's decompression-bomb protection enabled.
            if not packed and image.format == "JPEG" and source_width * source_height > MAX_PIXELS:
                scale = min(1, 4096 / max(source_width, source_height))
                image.draft("RGB", (max(1, int(source_width * scale)), max(1, int(source_height * scale))))
            if image.width * image.height > MAX_PIXELS:
                raise ValueError("Photo exceeds the safe decoded pixel limit. Select a smaller copy.")
            original = ImageOps.exif_transpose(image)
            if not packed and source_width * source_height > MAX_PIXELS:
                original.thumbnail((4096, 4096), Image.Resampling.LANCZOS)
            if packed and (image.format != "PNG" or original.mode not in ("RGB", "RGBA") or
                           image.width > HEAD_WIDTH or image.height > max_height or image.width * image.height > MAX_PHOTO_PIXELS):
                raise ValueError("Invalid saved photo source")
            proxy = None
            if options.get("source_proxy") is True:
                small = ImageOps.contain(original, (700, 450), Image.Resampling.LANCZOS)
                proxy = io.BytesIO()
                small.convert("RGB").save(proxy, format="JPEG", quality=85)
            # Preserve PNG color-key and palette transparency through resampling.
            if packed:
                original = original.convert("RGB")
            elif (original.mode == "P" or "transparency" in original.info) and (remove_white or options.get("alpha") is True):
                original = original.convert("RGBA")
            source = transform(original, options, width, max_height)
            gray, alpha, mask = photo_channels(source, packed, remove_white, tolerance, options.get("alpha") is True)
        if not options or options.get("auto_contrast") is True:
            gray = ImageOps.autocontrast(gray, cutoff=1)
        gray = ImageEnhance.Brightness(gray).enhance(number(options, "brightness", 1, .1, 2))
        gray = ImageEnhance.Contrast(gray).enhance(number(options, "contrast", 1, .1, 3))
        gamma = number(options, "gamma", 1 - brightness / 100, .2, 4)
        gray = gray.point([round(255 * (value / 255) ** gamma) for value in range(256)])
        if choice(options, "invert", False, (False, True)):
            gray = ImageOps.invert(gray)
        threshold = round(number(options, "threshold", 128, 1, 254))
        method = choice(options, "dither", "diffusion", tuple(dither.METHODS))
        # Keep a saved binary raster binary. The Epson byte guard is applied
        # only after composition, when the final row alignment is known.
        colors = gray.getcolors(2)
        bitmap = gray.convert("1", dither=Image.Dither.NONE) if colors and all(
            value in (0, 255) for _, value in colors) else dither.render(gray, threshold, method)
        output = io.BytesIO()
        bitmap.save(output, format="PNG", optimize=True)
        png = output.getvalue()
        if len(png) > MAX_PNG:
            raise ValueError("Image cannot be compressed for receipt")
        preview = io.BytesIO()
        if mask is None:
            mask_data = {}
        else:
            encoded = io.BytesIO()
            mask.save(encoded, format="PNG", optimize=True)
            if encoded.tell() > MAX_MASK_PNG:
                raise ValueError("Image transparency exceeds its storage limit")
            Image.merge("LA", (bitmap.convert("L"), alpha)).save(preview, format="PNG", optimize=True)
            mask_data = {"mask": base64.b64encode(encoded.getvalue()).decode("ascii")}
            if mask.mode == "RGB":
                mask_data.update(remove_white=bool(remove_white), white_tolerance=tolerance)
        return {**mask_data,
                **({"source_preview": base64.b64encode(proxy.getvalue()).decode("ascii")} if proxy else {}),
                "image": base64.b64encode(png).decode("ascii"),
                "preview": base64.b64encode(preview.getvalue()).decode("ascii") if mask is not None else base64.b64encode(png).decode("ascii"),
                "dither": method, "dither_threshold": threshold,
                "width": bitmap.width, "height": bitmap.height,
                "source_width": source_width, "source_height": source_height, "bytes": len(png)}
    except Image.DecompressionBombError as exc:
        raise ValueError("Photo exceeds the decoder’s safe pixel limit. Select a smaller photo.") from exc
    except (OSError, EOFError, SyntaxError) as exc:
        raise ValueError("Cannot decode this image. Select a complete JPEG, PNG, WebP or supported HEIC file.") from exc
