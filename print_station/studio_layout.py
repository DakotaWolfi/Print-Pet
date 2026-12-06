"""Versioned artwork for Meme Studio, independent of browser scene serialization."""
import base64
from functools import lru_cache
import io
import math
from pathlib import Path
import re

from PIL import Image, ImageChops, ImageDraw, ImageFont, ImageOps

import graphics
import playground_art
import receipt_layout as receipt

VERSION = 1
MAX_OBJECTS = 82  # conversion of 25 blocks can add headings and multiple cells
MAX_PIXELS = 3_000_000
MAX_HEIGHT = 12_000  # document limit, in printer dots
MAX_LAYER_WIDTH = 4096
MAX_LAYER_HEIGHT = 6000
WORKSPACE_OVERHANG = 4096
QR_DEFAULT_MODULE = 4
QR_SMALL_MODULE = 3
QR_QUIET_MODULES = receipt.symbol_quiet("qr", 1)
QR_CALIBRATION_TEXT = "FMI QR CALIBRATION 01"
QR_CALIBRATION_ECC = "M"
DATAMATRIX_ADVICE = "Dense DataMatrix symbols may be difficult to scan on thermal paper. Consider using a QR code for better general smartphone compatibility."
LINEAR = {"code128", "ean13"}
TEXT = {"text", "stamp"}
SHAPES = receipt.SHAPES | {"rectangle", "ellipse"}
TYPES = TEXT | SHAPES | receipt.BARCODES | {"image", "sticker", "drawing"}
FACES = {"sans": "DejaVuSans", "mono": "DejaVuSansMono", "serif": "DejaVuSerif",
         "technical": "DejaVuSansCondensed", "headline": "DejaVuSansCondensed", "decorative": "DejaVuSerifCondensed"}


def png(image):
    out = io.BytesIO()
    image.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def bounds(item):
    """Integer pixel bounds of an object about its centre, before clipping."""
    angle = math.radians(item["rotation"])
    w, h = item["w"], item["h"]
    half_w = (w * abs(math.cos(angle)) + h * abs(math.sin(angle))) / 2
    half_h = (w * abs(math.sin(angle)) + h * abs(math.cos(angle))) / 2
    left, top = item["x"] - half_w, item["y"] - half_h
    right, bottom = item["x"] + half_w, item["y"] + half_h
    # Round both edges the same way. A centre on a dot with an odd-sized
    # bitmap then keeps every row and column, including the quiet zone.
    return tuple(math.floor(edge + .500000001) for edge in (left, top, right, bottom))


def clip_box(box, width, height):
    left, top, right, bottom = box
    return max(left, 0), max(top, 0), min(right, width), min(bottom, height)


def string(entry, key, maximum, default=""):
    value = entry.get(key, default)
    if not isinstance(value, str) or len(value) > maximum or any(
            (ord(c) < 32 and c != "\n") or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError(f"Invalid {key}")
    return value


def validate_item(entry):
    if not isinstance(entry, dict):
        raise ValueError("Invalid design object")
    typ = receipt.choice(entry, "type", None, TYPES)
    ident = string(entry, "id", 40)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", ident):
        raise ValueError("Invalid object ID")
    item = {"id": ident, "type": typ}
    for key in ("locked", "hidden"):
        if key in entry:
            item[key] = receipt.boolean(entry, key)
    if "name" in entry:
        item["name"] = string(entry, "name", 48)
    if "group" in entry:
        group = string(entry, "group", 40)
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", group):
            raise ValueError("Invalid group ID")
        item["group"] = group
    for key, low, high in (("x", -WORKSPACE_OVERHANG, graphics.HEAD_WIDTH + WORKSPACE_OVERHANG),
                           ("y", -WORKSPACE_OVERHANG, MAX_HEIGHT + WORKSPACE_OVERHANG),
                           ("w", 1, MAX_LAYER_WIDTH), ("h", 1, MAX_LAYER_HEIGHT), ("rotation", -360, 360)):
        value = entry.get(key, 0)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"Invalid object {key}")
        item[key] = round(value, 2) if key in ("x", "y") else round(value)
    item["rotation"] = item["rotation"] % 360
    if typ in receipt.BARCODES:
        if item["rotation"] % 90:
            raise ValueError("Barcodes rotate in 90-degree steps")
        item.update(text=string(entry, "text", receipt.BARCODE_LIMITS[typ]),
                    module=receipt.integer(entry, "module", QR_DEFAULT_MODULE if typ == "qr" else 2, 1, 8),
                    ecc=receipt.choice(entry, "ecc", "M", receipt.QR_EC),
                    aztec_ecc=receipt.integer(entry, "aztec_ecc", 23, 5, 95),
                    hri=receipt.boolean(entry, "hri"))
        if "transparent" in entry:
            item["transparent"] = receipt.boolean(entry, "transparent")
        if typ == "qr" and receipt.boolean(entry, "compact"):
            if item["module"] < 2:
                raise ValueError("Compact QR Codes need at least two dots per module")
            item["compact"] = True
            try:
                item["w"] = item["h"] = qr_modules(item["text"], item["ecc"]) * item["module"]
            except ValueError:
                pass  # Preview reports encoder errors alongside the selected layer.
        if typ not in LINEAR and item["w"] != item["h"]:
            raise ValueError("Matrix code boxes must be square")
    elif typ in TEXT:
        item.update(text=string(entry, "text", 512), size=receipt.integer(entry, "size", 28, 9, 96),
                    font=receipt.choice(entry, "font", "sans", FACES),
                    align=receipt.choice(entry, "align", "left", graphics.ALIGNMENTS),
                    spacing=receipt.integer(entry, "spacing", 0, 0, 64))
        for key in ("bold", "underline", "inverse", "opaque", "glyph_rotate"):
            item[key] = receipt.boolean(entry, key)
        for key in ("italic", "white_text"):
            if key in entry:
                item[key] = receipt.boolean(entry, key)
        for key, maximum in (("letter_spacing", 16), ("outline", 8)):
            if key in entry:
                item[key] = receipt.integer(entry, key, 0, 0, maximum)
        if typ == "stamp":
            item.update(border=receipt.boolean({"border": entry.get("border", True)}, "border"),
                        weight=receipt.integer(entry, "weight", 3, 1, 18))
    elif typ in SHAPES:
        item.update(weight=receipt.integer(entry, "weight", 3, 1, 18),
                    filled=receipt.boolean(entry, "filled"), opaque=receipt.boolean(entry, "opaque"))
    elif typ == "drawing":
        item.update(playground_art.validate_drawing(entry))
    elif typ == "sticker":
        item["sticker"] = receipt.choice(entry, "sticker", None, playground_art.SHAPES)
    else:
        item.update(receipt.clean_photo(entry))
        item.update(transparent=receipt.boolean(entry, "transparent"),
                    logo=receipt.boolean(entry, "logo"))
        if "image_fit" in entry:
            item["image_fit"] = receipt.choice(entry, "image_fit", "contain", {"contain", "original"})
    return item


def validate(document, conf):
    _, width = receipt.dimensions(conf)
    if not isinstance(document, dict) or type(document.get("version")) is not int or document["version"] != VERSION:
        raise ValueError("Unsupported design file version")
    objects = document.get("objects")
    if not isinstance(objects, list) or not 1 <= len(objects) <= MAX_OBJECTS:
        raise ValueError(f"Add 1–{MAX_OBJECTS} objects to the paper")
    if type(document.get("width")) is not int or document["width"] != width:
        raise ValueError(f"This design needs fitting to the current {width}-dot paper width")
    automatic = document.get("automaticLength", True)
    if type(automatic) is not bool:
        raise ValueError("Invalid automatic paper length setting")
    result = {"version": VERSION, "width": width, "title": string(document, "title", 64, "Meme Studio"),
              "length": receipt.integer(document, "length", 0, 0, MAX_HEIGHT),
              "automaticLength": automatic,
              "objects": [validate_item(item) for item in objects]}
    items = result["objects"]
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("Duplicate object ID")
    if sum(item["w"] * item["h"] for item in items) > MAX_PIXELS:
        raise ValueError("This design has too many large layers")
    drawings = [item for item in items if item["type"] == "drawing"]
    if (sum(item["source_w"]*item["source_h"] for item in drawings) > MAX_PIXELS or
            sum(len(stroke["points"])//2 for item in drawings for stroke in item["strokes"]) > 20_000):
        raise ValueError("This design exceeds the drawing budget")
    photos = [item for item in items if item["type"] == "image"]
    if len(photos) > int(conf["max_images_per_receipt"]) + 1 or sum(i["logo"] for i in photos) > 1 or sum(not i["logo"] for i in photos) > int(conf["max_images_per_receipt"]):
        raise ValueError("This design contains too many images")
    return result


@lru_cache(maxsize=160)
def font(face, size, bold, italic=False):
    name = FACES[face]
    style = ("Bold" if bold or face == "headline" else "") + (("Italic" if "Serif" in name else "Oblique") if italic else "")
    name += ("-" + style if style else "") + ".ttf"
    directory = Path("/usr/share/fonts/truetype/dejavu")
    try:
        return ImageFont.truetype(str(directory / name), size)
    except OSError:
        base = FACES[face].replace("Condensed", "")
        return ImageFont.truetype(str(directory / (base + ("-Bold.ttf" if bold or face == "headline" else ".ttf"))), size)


def wrap(text, measure, width):
    for paragraph in text.split("\n"):
        line = ""
        for token in re.findall(r"\S+|\s+", paragraph):
            if line and measure(line + token.rstrip()) > width:
                yield line.rstrip()
                line = ""
            if measure(token) > width:
                for char in token:
                    if line and measure(line + char) > width:
                        yield line
                        line = ""
                    line += char
            else:
                line += token.lstrip() if not line else token
        yield line.rstrip()


def text_bitmap(item, image):
    w, h = image.size
    stamp = item["type"] == "stamp"
    border = stamp and item.get("border", True)
    weight = min(item.get("weight", 3), w, h)
    inset = max(7, weight + 3) if border else (5 if stamp else 1)
    pen = ImageDraw.Draw(image)
    outline, spacing = item.get("outline", 0), item.get("letter_spacing", 0)
    inset += outline
    color = "white" if item["inverse"] or item.get("white_text") else "black"
    edge = "black" if color == "white" else "white"
    if item["inverse"]:
        pen.rectangle((0, 0, w - 1, h - 1), fill="black")
    if border:
        pen.rectangle((0, 0, w - 1, h - 1), outline=color, width=weight)
    face = font(item["font"], item["size"], item["bold"], item.get("italic", False))
    def measure(line):
        return (sum(face.getlength(char) for char in line) + max(0, len(line)-1)*spacing) if spacing else face.getlength(line)
    ascent, descent = face.getmetrics()
    step = max(ascent + descent, item["spacing"])
    y = inset
    if item["glyph_rotate"]:
        cell = step
        count = max(1, (w-2*inset)//cell)
        for i in range(0, len(item["text"]), count):
            if y + cell > h:
                return "Rotated text continues outside its box. Increase the height."
            line = item["text"][i:i+count]
            x = (w-len(line)*cell)//2 if item["align"] == "center" else (
                w-inset-len(line)*cell if item["align"] == "right" else inset)
            for character in line:
                glyph = Image.new("RGBA", (cell, cell), "black" if item["inverse"] else (0,0,0,0))
                draw = ImageDraw.Draw(glyph)
                draw.text((1,1), character, font=face, fill=color, anchor="lt")
                if item["underline"]:
                    draw.line((1, ascent, cell-1, ascent), fill=color)
                image.alpha_composite(glyph.transpose(Image.Transpose.ROTATE_270), (x,y))
                x += cell
            y += cell
        return None
    for line in wrap(item["text"], measure, max(1, w - inset * 2)):
        if y + ascent > h - inset:
            return "Text continues outside its box. Increase the height."
        extent = measure(line)
        x = (w - extent) / 2 if item["align"] == "center" else (
            w - inset - extent if item["align"] == "right" else inset)
        if spacing:
            cursor = x
            for char in line:
                pen.text((cursor, y+ascent), char, font=face, fill=color, anchor="ls", stroke_width=outline, stroke_fill=edge)
                cursor += face.getlength(char) + spacing
        else:
            pen.text((x, y), line, font=face, fill=color, anchor="lt", stroke_width=outline, stroke_fill=edge)
        if item["underline"] and line:
            pen.line((x, y + ascent + 1, x + extent, y + ascent + 1), fill=color, width=1)
        y += step
    return None


@lru_cache(maxsize=64)
def qr_modules(text, ecc):
    if not text.strip():
        return 21 + 2 * QR_QUIET_MODULES
    return receipt.qr_bitmap(receipt.barcode_text("qr", text), 1, ecc).modules_count + 2 * QR_QUIET_MODULES


def qr_calibration(conf):
    """The same encoded symbol five times through the normal Studio raster path."""
    _, width = receipt.dimensions(conf)
    modules = qr_modules(QR_CALIBRATION_TEXT, QR_CALIBRATION_ECC)
    if modules * 6 > width:
        raise ValueError(f"QR calibration needs a printable width of at least {modules * 6} dots")
    objects = []
    y = 10

    def label(ident, text, height=28, size=15):
        nonlocal y
        objects.append({"type": "text", "id": ident, "text": text, "align": "center", "size": size,
                        "x": width / 2, "y": y + height / 2, "w": width, "h": height})
        y += height

    label("heading", "QR calibration", 36, 20)
    for module in range(2, 7):
        label(f"label-{module}", f"{module} dots/module | EC {QR_CALIBRATION_ECC}")
        side = modules * module
        objects.append({"type": "qr", "id": f"qr-{module}", "text": QR_CALIBRATION_TEXT,
                        "ecc": QR_CALIBRATION_ECC, "module": module, "compact": True,
                        "x": width / 2, "y": y + side / 2, "w": side, "h": side})
        y += side + 12
    label("note", "Scan at current density.\nCompare repeat scans.", 48, 14)
    return {"version": VERSION, "width": width, "title": "QR calibration", "length": y, "objects": objects}


def barcode_tile(item):
    w, h = item["w"], item["h"]
    ink = receipt.raster_symbol(item, w, h)
    x, y = (w - ink.width) // 2, (h - ink.height) // 2
    transparent = item.get("transparent", False)
    canvas = Image.new("RGBA", (w, h), (0, 0, 0, 0) if transparent else "white")
    if transparent:
        if item["type"] == "qr":
            quiet = QR_QUIET_MODULES * item["module"]
            right, bottom = x + ink.width, y + ink.height
            canvas.paste((255, 255, 255, 255), (x, y, right, bottom))
            canvas.paste((0, 0, 0, 0), (x+quiet, y+quiet, right-quiet, bottom-quiet))
        canvas.paste((0, 0, 0, 255), (x, y, x+ink.width, y+ink.height), ImageOps.invert(ink.convert("L")))
    else:
        canvas.paste(ink.convert("RGBA"), (x, y))
    return canvas, (x, y, x+ink.width, y+ink.height), ink


def barcode_warning(final, item, footprint, ink, decoded):
    oriented = final.rotate(item["rotation"], expand=True)
    x, y, right, bottom = footprint
    raster = oriented.crop(footprint)
    quiet = receipt.symbol_quiet(item["type"], item["module"])
    if any(region.histogram()[0] for region in (oriented.crop((x, y, right, y+quiet)),
            oriented.crop((x, bottom-quiet, right, bottom)), oriented.crop((x, y, x+quiet, bottom)),
            oriented.crop((right-quiet, y, right, bottom)))):
        return "Artwork enters this code’s required quiet zone. It may not scan."
    if not decoded:
        return "Digital raster decode failed. Try larger modules or more blank space."
    if item.get("transparent") and ImageChops.logical_and(ink, ImageOps.invert(raster.convert("L")).convert("1")).getbbox():
        return "Artwork shows through light areas of this code. Check readability before printing."
    return None


def tile(item):
    """Render one unrotated editable layer; black/white pixels and alpha only."""
    w, h = item["w"], item["h"]
    typ = item["type"]
    if typ in receipt.BARCODES:
        return barcode_tile(item)[0], None
    if typ in ("drawing", "sticker"):
        return playground_art.artwork_tile(item), None
    if typ == "image":
        decoded = graphics.decode_png(item["image"], graphics.HEAD_WIDTH, max_height=graphics.MAX_PHOTO_HEIGHT)
        mask = graphics.photo_mask(item["mask"], decoded.size) if item.get("mask") else None
        target = (w, h)
        if item.get("image_fit"):
            scale = min(w / decoded.width, h / decoded.height)
            if item["image_fit"] == "original":
                scale = min(scale, 1)
            target = (max(1, round(decoded.width * scale)), max(1, round(decoded.height * scale)))
        picture = decoded.resize(target, Image.Resampling.NEAREST).convert("RGBA")
        if mask is not None:
            picture.putalpha(graphics.photo_alpha(mask).resize(target, Image.Resampling.NEAREST))
            if not item["transparent"]:
                white = Image.new("RGBA", target, "white")
                white.alpha_composite(picture)
                picture = white
        if target != (w, h):
            layer = Image.new("RGBA", (w, h))
            layer.paste(picture, ((w-target[0])//2, (h-target[1])//2))
            picture = layer
        return picture, None
    image = Image.new("RGBA", (w, h), "white" if item["opaque"] else (0, 0, 0, 0))
    if typ in TEXT:
        return image, text_bitmap(item, image)
    pen = ImageDraw.Draw(image)
    weight = min(item["weight"], w, h)
    if typ in {"frame", "ellipse", "rectangle"}:
        draw = pen.ellipse if typ == "ellipse" else pen.rectangle
        draw((0, 0, w - 1, h - 1), fill="black" if item["filled"] else None, outline="black", width=weight)
    elif typ == "vertical":
        pen.rectangle(((w - weight) // 2, 0, (w + weight - 1) // 2, h - 1), fill="black")
    else:
        segments = range(0, w, weight * 6) if typ == "separator" else (0,)
        length = weight * 3 if typ == "separator" else w
        for x in segments:
            pen.rectangle((x, (h - weight) // 2, min(w - 1, x + length - 1), (h + weight - 1) // 2), fill="black")
    return image, None


def intersects(a, b):
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def paste_clipped(sheet, layer, item, box):
    left, top, right, bottom = box
    rotation = item["rotation"]
    if rotation % 90 == 0:
        rotated = layer.rotate(-rotation, expand=True) if rotation else layer
        x, y, _, _ = bounds(item)
        part = rotated.crop((left-x, top-y, right-x, bottom-y))
    else:
        angle = math.radians(rotation)
        c, s = math.cos(angle), math.sin(angle)
        x, y = left - item["x"], top - item["y"]
        # Sample only the printable rectangle. A long, narrow layer can have
        # a much larger rotated bounding box than the destination paper.
        part = layer.transform((right-left, bottom-top), Image.Transform.AFFINE,
                               (c, s, c*x + s*y + layer.width/2, -s, c, -s*x + c*y + layer.height/2),
                               resample=Image.Resampling.NEAREST)
    sheet.paste(part.convert("L"), (left, top), part.getchannel("A"))


def strips(bitmap):
    for y in range(0, bitmap.height, graphics.MAX_HEIGHT):
        yield bitmap.crop((0, y, bitmap.width, min(y + graphics.MAX_HEIGHT, bitmap.height)))


def encode(bitmap, mode):
    # Legacy single-image printing has a trailing line feed for old receipts.
    # Composed paper needs contiguous bands at their exact relative positions.
    return b"".join(graphics.encode(part, mode, "left", legacy_feed=False) for part in strips(bitmap))


def compose(document, conf, *, preview=False, verify_assets=False):
    design = validate(document, conf)
    objects = [item for item in design["objects"] if not item.get("hidden")]
    if verify_assets:
        # Hidden photos must be recoverable too. Do not validate barcode
        # readability here: incomplete symbols are legitimate draft work.
        for item in design["objects"]:
            if item["type"] == "image" and item.get("hidden"):
                tile(item)
    if not objects and not preview:
        raise ValueError("Show at least one layer before printing")
    width = design["width"]
    minimum = design["length"]
    if not design["automaticLength"] and not minimum:
        raise ValueError("Set a paper length for a fixed sheet")
    boxes = [bounds(item) for item in objects]
    content = max((min(box[3], MAX_HEIGHT) for box in boxes
                   if box[0] < width and box[2] > 0), default=0)
    length = max(minimum, content, 1) if design["automaticLength"] else minimum
    clipped = [clip_box(box, width, length) for box in boxes]
    # Studio layers are monochrome with transparency. Blend directly onto
    # luminance so a long roll needs one byte per dot instead of four.
    sheet = Image.new("L", (width, length), 255)
    warnings, tiles, capacities, qr_sizes, symbols = {}, {}, {}, {}, {}
    for item, box in zip(objects, clipped):
        ident = item["id"]
        visible = box[0] < box[2] and box[1] < box[3]
        if not preview and not visible:
            continue
        if preview and item["type"] == "qr":
            capacities[ident] = receipt.qr_capacity(min(item["w"],item["h"]), item["module"], item["ecc"])
            try:
                qr_sizes[ident] = qr_modules(item["text"], item["ecc"])
            except ValueError:
                pass
        try:
            if preview and item["type"] in receipt.BARCODES:
                layer, footprint, ink = barcode_tile(item)
                symbols[ident] = footprint, ink
                warning = None
            else:
                layer, warning = tile(item)
        except ValueError as exc:
            if not preview or (verify_assets and item["type"] == "image"):
                raise ValueError(f"{item['type'].upper()}: {exc}") from exc
            warnings[ident] = str(exc)
            continue
        if preview:
            tiles[ident] = png(layer)
        if warning:
            warnings[ident] = warning
        if visible:
            paste_clipped(sheet, layer, item, box)
    bitmap = sheet.point(lambda value: 255 if value >= 128 else 0, "1")
    if bitmap.histogram()[0] > receipt.MAX_BLACK_DOTS:
        raise ValueError("This design has too much solid black for a single receipt")
    if not preview:
        if any(item["id"] in warnings for item in objects):
            raise ValueError("Increase the height of text boxes before printing")
        return design, bitmap
    safe = Image.new("1", bitmap.size, 1)
    for y, part in enumerate(strips(bitmap)):
        safe.paste(graphics.thermal_preview(part, conf["graphics_mode"]), (0, y * graphics.MAX_HEIGHT))
    qr_decoded = {}
    for index, (item, box) in enumerate(zip(objects, clipped)):
        if item["type"] not in receipt.BARCODES or item["id"] in warnings:
            continue
        ident = item["id"]
        if box != boxes[index]:
            warnings[ident] = "This code or its quiet area crosses the paper edge. It may not scan."
            continue
        if any(later[0] < later[2] and later[1] < later[3] and intersects(box, later)
               for later in clipped[index + 1:]):
            warnings[ident] = "A higher layer overlaps this code or its quiet area. It may not scan."
        final = safe.crop(box)
        decoded = receipt.symbol_reads(final, item)
        if item["type"] == "qr":
            qr_decoded[ident] = decoded
        warning = barcode_warning(final, item, *symbols[ident], decoded)
        if warning:
            warnings[ident] = warning
    for item in objects:
        if item["type"] == "qr" and item["module"] < QR_SMALL_MODULE and item["text"].strip():
            ident = item["id"]
            caution = f"Below {QR_SMALL_MODULE} dots per module. Use {QR_DEFAULT_MODULE} for more reliable printing."
            warnings[ident] = (warnings[ident] + " " if ident in warnings else "") + caution
        if item["type"] in receipt.BARCODES and item["type"] != "qr" and item["id"] in symbols:
            ident, module = item["id"], item["module"]
            ink = symbols[ident][1]
            quiet = receipt.symbol_quiet(item["type"],module)*2
            columns = (ink.width-quiet)//module
            recommended = 3 if item["type"] in LINEAR else 4
            advice = []
            if module < recommended:
                advice.append(f"Try {recommended} dots per module for physical prints.")
            if (columns*recommended + 2*receipt.symbol_quiet(item["type"],recommended)) > width:
                advice.append("This payload exceeds the paper width at the recommended module size.")
            if item["type"] == "datamatrix" and max(ink.height//module, columns) >= 32:
                advice.append(DATAMATRIX_ADVICE)
            if advice:
                warnings[ident] = " ".join(filter(None,(warnings.get(ident),*advice)))
    return {"image": png(safe), "tiles": tiles, "warnings": warnings, "capacities": capacities,
            "qr_sizes": qr_sizes, "qr_decoded": qr_decoded, "width": width, "height": length}


def convert(payload, conf, logo=None):
    """Map each structured block to editable objects, including blank space."""
    _, width = receipt.dimensions(conf)
    y = 0
    objects = []

    def put(kind, w, h, position="left", **props):
        nonlocal y
        w, h = min(w, width), max(1, h)
        x = width / 2 if position == "center" else width - w / 2 if position == "right" else w / 2
        objects.append(dict(id=f"row-{len(objects) + 1}", type=kind, x=x, y=y+h/2, w=w,h=h,
                            rotation=0, **props))
        y += h

    def paragraph(text):
        if text:
            put("text", width, 30 * math.ceil(len(text) / max(1, width // 12)), text=text, size=19, font="mono")

    if logo is not None:
        put("image", logo.width, logo.height, "center", image=png(logo), logo=True)
    paragraph(payload["title"])
    paragraph(payload["subtitle"])
    put("separator", width, 22, weight=2)
    for item in payload["lines"]:
        kind, alignment = item["type"], item.get("align", "left")
        padding = item.get("padding", 0)
        y += padding
        if kind == "blank":
            y += 30
        elif kind == "rule":
            put("separator", width, 30, weight=2)
        elif kind == "image":
            picture = graphics.decode_png(item["image"], width)
            put("image", picture.width, picture.height, alignment, **receipt.clean_photo(item),
                transparent=bool(item.get("mask")))
        elif kind in receipt.BARCODES:
            ink = receipt.raster_symbol(item, width, min(640, width), max_height=item["height"] if kind in LINEAR else None)
            w, h = ink.size
            if kind in LINEAR:
                put(kind, w, h, alignment, **{k: item[k] for k in ("text","module","ecc","aztec_ecc","hri")})
            else:
                put(kind, max(w,h), max(w,h), alignment, **{k: item[k] for k in ("text","module","ecc","aztec_ecc","hri")})
        elif kind in SHAPES:
            art = receipt.draw_shape(item, width)
            put(kind, art.width, art.height, alignment, weight=item["weight"])
        elif kind == "columns":
            cells = item["cells"]
            cell_width = width // len(cells)
            height = 34 * item["size"]
            for i, cell in enumerate(cells):
                objects.append(dict(id=f"row-{len(objects)+1}",type="text", x=i*cell_width+cell_width/2,y=y+height/2,
                                    w=cell_width,h=height,rotation=0,text=cell,size=19*item["size"],
                                    font="mono",align="left" if i==0 else "right" if i==len(cells)-1 else "center",
                                    bold=item["bold"],inverse=item["inverse"],
                                    underline=item["underline"]))
            y += height
        else:
            rotation = item["rotation"]
            label, message = item["label"], item["text"]
            _, rows = receipt.encode_text(item, width)
            if kind == "heading":
                message = message.upper()[:42]
            if kind == "pair" and item["pair_layout"] == "columns":
                cell_width = round(width*len(label)/(len(label)+len(message)+1)) if label else width // 2
                cell_width = max(1, min(width-1, cell_width))
                for x, w, value, align in ((cell_width/2,cell_width,label,"left"),
                                           ((width+cell_width)/2,width-cell_width,message,"right")):
                    objects.append(dict(id=f"row-{len(objects)+1}", type="text",x=x,y=y+(rows+8)/2,
                                        w=w,h=rows+8, rotation=0,text=value,font="mono",size=19*item["size"],
                                        align=align,bold=item["bold"],underline=item["underline"],inverse=item["inverse"]))
                y += rows + 8
            elif rotation == "90":
                value = label + ": " + message if kind == "pair" else message
                put("text", width, rows + 12, alignment, text=value,size=19*item["size"],
                    font="mono",bold=item["bold"],underline=item["underline"],inverse=item["inverse"],
                    glyph_rotate=True,align=alignment)
            else:
                put("text", width, max(rows+8, math.ceil(rows/item["spacing"])*(24*item["size"]+6)),
                    alignment, text=label + ": " + message if kind == "pair" else message,
                    size=19*item["size"], font="mono",align=alignment,
                    spacing=item["spacing"], bold=item["bold"],underline=item["underline"],inverse=item["inverse"])
                objects[-1]["rotation"] = 180 if rotation == "180" else 0
        y += padding
    put("separator", width, 22, weight=2)
    paragraph(payload["footer"])
    design = validate({"version": VERSION, "width": width, "title": payload["title"][:64],
                       "length": y, "objects": objects}, conf)
    for item in design["objects"]:
        box = bounds(item)
        if box != clip_box(box, width, MAX_HEIGHT):
            raise ValueError("A converted object extends outside the printable area")
    return design
