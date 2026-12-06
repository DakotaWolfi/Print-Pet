"""Versioned artwork for Meme Studio, independent of browser scene serialization."""
import base64
from functools import lru_cache
import io
import math
from pathlib import Path
import re

from PIL import Image, ImageDraw, ImageFont, ImageOps

import graphics
import receipt_layout as receipt

VERSION = 1
MAX_OBJECTS = 82  # conversion of 25 blocks can add headings and multiple cells
MAX_PIXELS = 3_000_000
MAX_HEIGHT = 12_000  # document limit, in printer dots
LINEAR = {"code128", "ean13"}
TEXT = {"text", "stamp"}
SHAPES = receipt.SHAPES | {"rectangle", "ellipse"}
TYPES = TEXT | SHAPES | receipt.BARCODES | {"image"}


def png(image):
    out = io.BytesIO()
    image.save(out, format="PNG")
    return base64.b64encode(out.getvalue()).decode("ascii")


def fit_position(item, width, max_height=MAX_HEIGHT):
    """Paint objects about their centre; calculate bounds in printer dots."""
    angle = math.radians(item["rotation"])
    w, h = item["w"], item["h"]
    half_w = (w * abs(math.cos(angle)) + h * abs(math.sin(angle))) / 2
    half_h = (w * abs(math.sin(angle)) + h * abs(math.cos(angle))) / 2
    left, top = item["x"] - half_w, item["y"] - half_h
    right, bottom = item["x"] + half_w, item["y"] + half_h
    if left < -.501 or top < -.501 or right > width + .501 or bottom > max_height + .501:
        raise ValueError("An object extends outside the printable area")
    return (max(0, math.floor(left + .501)), max(0, math.floor(top + .501)),
            min(width, math.ceil(right - .501)), min(max_height, math.ceil(bottom - .501)))


def string(entry, key, maximum, default=""):
    value = entry.get(key, default)
    if not isinstance(value, str) or len(value) > maximum or any(
            (ord(c) < 32 and c != "\n") or ord(c) == 127 or 0xD800 <= ord(c) <= 0xDFFF for c in value):
        raise ValueError(f"Invalid {key}")
    return value


def validate_item(entry, width):
    if not isinstance(entry, dict):
        raise ValueError("Invalid design object")
    typ = receipt.choice(entry, "type", None, TYPES)
    ident = string(entry, "id", 40)
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,40}", ident):
        raise ValueError("Invalid object ID")
    item = {"id": ident, "type": typ}
    for key, low, high in (("x", 0, width), ("y", 0, MAX_HEIGHT),
                           ("w", 1, width), ("h", 1, 1600), ("rotation", -360, 360)):
        value = entry.get(key, 0)
        if type(value) not in (int, float) or not low <= value <= high:
            raise ValueError(f"Invalid object {key}")
        item[key] = round(value, 2) if key in ("x", "y") else round(value)
    item["rotation"] = item["rotation"] % 360
    if typ in receipt.BARCODES:
        if item["rotation"] % 90:
            raise ValueError("Barcodes rotate in 90-degree steps")
        item.update(text=string(entry, "text", receipt.BARCODE_LIMITS[typ]),
                    module=receipt.integer(entry, "module", 2, 1, 8),
                    ecc=receipt.choice(entry, "ecc", "M", receipt.QR_EC),
                    aztec_ecc=receipt.integer(entry, "aztec_ecc", 23, 5, 95),
                    hri=receipt.boolean(entry, "hri"))
        if typ not in LINEAR and item["w"] != item["h"]:
            raise ValueError("Matrix code boxes must be square")
    elif typ in TEXT:
        item.update(text=string(entry, "text", 512), size=receipt.integer(entry, "size", 28, 9, 96),
                    font=receipt.choice(entry, "font", "sans", {"sans", "mono", "serif"}),
                    align=receipt.choice(entry, "align", "left", graphics.ALIGNMENTS),
                    spacing=receipt.integer(entry, "spacing", 0, 0, 64))
        for key in ("bold", "underline", "inverse", "opaque", "glyph_rotate"):
            item[key] = receipt.boolean(entry, key)
    elif typ in SHAPES:
        item.update(weight=receipt.integer(entry, "weight", 3, 1, 18),
                    filled=receipt.boolean(entry, "filled"), opaque=receipt.boolean(entry, "opaque"))
    else:
        item.update(image=string(entry, "image", graphics.MAX_PNG * 4 // 3),
                    mask=string(entry, "mask", graphics.MAX_PNG * 4 // 3),
                    transparent=receipt.boolean(entry, "transparent"),
                    logo=receipt.boolean(entry, "logo"))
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
              "objects": [validate_item(item, width) for item in objects]}
    items = result["objects"]
    if len({item["id"] for item in items}) != len(items):
        raise ValueError("Duplicate object ID")
    if sum(item["w"] * item["h"] for item in items) > MAX_PIXELS:
        raise ValueError("This design has too many large layers")
    photos = [item for item in items if item["type"] == "image"]
    if len(photos) > int(conf["max_images_per_receipt"]) + 1 or sum(i["logo"] for i in photos) > 1 or sum(not i["logo"] for i in photos) > int(conf["max_images_per_receipt"]):
        raise ValueError("This design contains too many images")
    return result


@lru_cache(maxsize=160)
def font(face, size, bold):
    name = {"sans": "DejaVuSans", "mono": "DejaVuSansMono", "serif": "DejaVuSerif"}[face]
    name += "-Bold.ttf" if bold else ".ttf"
    return ImageFont.truetype(str(Path("/usr/share/fonts/truetype/dejavu") / name), size)


def wrap(text, selected_font, width):
    for paragraph in text.split("\n"):
        line = ""
        for token in re.findall(r"\S+|\s+", paragraph):
            if line and selected_font.getlength(line + token.rstrip()) > width:
                yield line.rstrip()
                line = ""
            if selected_font.getlength(token) > width:
                for char in token:
                    if line and selected_font.getlength(line + char) > width:
                        yield line
                        line = ""
                    line += char
            else:
                line += token.lstrip() if not line else token
        yield line.rstrip()


def text_bitmap(item, image):
    w, h = image.size
    stamp = item["type"] == "stamp"
    inset = 7 if stamp else 1
    pen = ImageDraw.Draw(image)
    color = "white" if item["inverse"] else "black"
    if item["inverse"]:
        pen.rectangle((0, 0, w - 1, h - 1), fill="black")
    if stamp:
        pen.rectangle((0, 0, w - 1, h - 1), outline=color, width=3)
    face = font(item["font"], item["size"], item["bold"])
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
    for line in wrap(item["text"], face, max(1, w - inset * 2)):
        if y + ascent > h - inset:
            return "Text continues outside its box. Increase the height."
        extent = face.getlength(line)
        x = (w - extent) / 2 if item["align"] == "center" else (
            w - inset - extent if item["align"] == "right" else inset)
        pen.text((x, y), line, font=face, fill=color, anchor="lt")
        if item["underline"] and line:
            pen.line((x, y + ascent + 1, x + extent, y + ascent + 1), fill=color, width=1)
        y += step
    return None


def barcode_bitmap(item):
    typ, w, h = item["type"], item["w"], item["h"]
    ink = receipt.raster_symbol(item, w, h)
    canvas = Image.new("RGBA", (w, h), "white")
    canvas.paste(ink.convert("RGBA"), ((w - ink.width) // 2, (h - ink.height) // 2))
    return canvas


def tile(item):
    """Render one unrotated editable layer; black/white pixels and alpha only."""
    w, h = item["w"], item["h"]
    typ = item["type"]
    if typ in receipt.BARCODES:
        return barcode_bitmap(item), None
    if typ == "image":
        decoded = graphics.decode_png(item["image"], graphics.HEAD_WIDTH)
        mask = graphics.decode_png(item["mask"], graphics.HEAD_WIDTH) if item["mask"] else None
        if mask is not None and mask.size != decoded.size:
            raise ValueError("Image transparency must match the photo")
        target = (w, h)
        picture = decoded.resize(target, Image.Resampling.NEAREST).convert("RGBA")
        if mask is not None and item["transparent"]:
            picture.putalpha(mask.resize(target, Image.Resampling.NEAREST).convert("L"))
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


def strips(bitmap):
    for y in range(0, bitmap.height, graphics.MAX_HEIGHT):
        yield bitmap.crop((0, y, bitmap.width, min(y + graphics.MAX_HEIGHT, bitmap.height)))


def encode(bitmap, mode):
    # Legacy single-image printing has a trailing line feed for old receipts.
    # Composed paper needs contiguous bands at their exact relative positions.
    return b"".join(graphics.encode(part, mode, "left", legacy_feed=False) for part in strips(bitmap))


def compose(document, conf, *, preview=False):
    design = validate(document, conf)
    objects = design["objects"]
    width = design["width"]
    minimum = design["length"]
    if not design["automaticLength"] and not minimum:
        raise ValueError("Set a paper length for a fixed sheet")
    limit = MAX_HEIGHT if design["automaticLength"] else minimum
    boxes = [fit_position(item, width, limit) for item in objects]
    length = max(minimum, max(box[3] for box in boxes), 1)
    # Studio layers are monochrome with transparency. Blend directly onto
    # luminance so a long roll needs one byte per dot instead of four.
    sheet = Image.new("L", (width, length), 255)
    warnings, tiles, capacities = {}, {}, {}
    for item, box in zip(objects, boxes):
        ident = item["id"]
        if preview and item["type"] == "qr":
            capacities[ident] = receipt.qr_capacity(min(item["w"],item["h"]), item["module"], item["ecc"])
        try:
            layer, warning = tile(item)
        except ValueError as exc:
            if not preview:
                raise ValueError(f"{item['type'].upper()}: {exc}") from exc
            warnings[ident] = str(exc)
            continue
        if preview:
            tiles[ident] = png(layer)
        if warning:
            warnings[ident] = warning
        angle = item["rotation"]
        rotated = layer.rotate(-angle, expand=True, resample=Image.Resampling.NEAREST) if angle else layer
        sheet.paste(rotated.convert("L"),
                    (round(item["x"] - rotated.width / 2), round(item["y"] - rotated.height / 2)),
                    rotated.getchannel("A"))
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
    for index, (item, box) in enumerate(zip(objects, boxes)):
        if item["type"] not in receipt.BARCODES or item["id"] in warnings:
            continue
        ident = item["id"]
        if any(intersects(box, later) for later in boxes[index + 1:]):
            warnings[ident] = "A higher layer overlaps this code or its quiet area. It may not scan."
        if not receipt.symbol_reads(safe.crop(box), item):
            warnings[ident] = ("Could not verify this code in the final thermal image. "
                               "Try larger modules, more blank space or a higher layer.")
    return {"image": png(safe), "tiles": tiles, "warnings": warnings, "capacities": capacities, "width": width, "height": length}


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
            put("image", picture.width, picture.height, alignment, image=item["image"])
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
        fit_position(item, width)
    return design
