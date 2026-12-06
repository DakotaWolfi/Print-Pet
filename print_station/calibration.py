"""Controlled test charts rendered through the normal Print Pet compositor."""
import base64
import binascii
import io

from PIL import Image, ImageDraw

import graphics
import receipt_layout as receipt
import studio_layout as studio
from image_prepare import prepare_receipt_image

BARCODE_NAMES = {"qr": "QR Code", "datamatrix": "DataMatrix", "aztec": "Aztec", "code128": "Code 128", "ean13": "EAN-13"}
METHODS = (("diffusion","Floyd–Steinberg"),("atkinson","Atkinson"),("jarvis","Jarvis–Judice–Ninke"),
           ("stucki","Stucki"),("burkes","Burkes"),("sierra_lite","Sierra Lite"),("ordered","Ordered Bayer"),("none","Threshold"))


def make_chart(options, conf):
    if not options:
        return studio.qr_calibration(conf)
    kind = receipt.choice(options, "chart", "barcode", ("barcode", "image", "thermal", "ruler"))
    _, width = receipt.dimensions(conf)
    objects, top = [], 10

    def layer(typ, w, h, **properties):
        nonlocal top
        objects.append({"id": f"sample-{len(objects)}", "type": typ, "x": width/2, "y": top+h/2, "w": w, "h": h, **properties})
        top += h + 6

    def label(text, size=14, height=28):
        layer("text", width, height, text=text, size=size, align="center")

    def picture(bitmap):
        layer("image", *bitmap.size, image=studio.png(bitmap), full_width=True)

    if kind == "barcode":
        fmt = receipt.choice(options, "format", "qr", BARCODE_NAMES)
        density = receipt.choice(options, "payload", "short", ("short", "dense"))
        values = options.get("modules", list(range(2, 7)))
        if (not isinstance(values, list) or not 1 <= len(values) <= 5 or
                any(type(value) is not int or not 2 <= value <= 8 for value in values) or len(set(values)) != len(values)):
            raise ValueError("Choose one to five distinct module sizes from 2–8 dots")
        ecc = receipt.choice(options, "ecc", "M", receipt.QR_EC)
        aztec_ecc = receipt.integer(options, "aztec_ecc", 23, 5, 95)
        text = "4006381333931" if fmt == "ean13" else ("F1" if fmt == "code128" and density == "short" else "FMI CAL" if density == "short" else
                "FMI CALIBRATION 2026" if fmt == "code128" else "FMI Print Pet calibration payload 0123456789 ABCDEFGHIJKLMNOPQRSTUVWXYZ")
        label(BARCODE_NAMES[fmt] + " calibration", height=40)
        for module in values:
            item = {"type":fmt,"text":text,"module":module,"ecc":ecc,"aztec_ecc":aztec_ecc,"hri":False}
            try:
                symbol = receipt.raster_symbol(item, width, 118 if fmt in studio.LINEAR else width)
            except ValueError as exc:
                raise ValueError(f"{BARCODE_NAMES[fmt]} at {module} dots/module does not fit the {width}-dot area. Use shorter content or fewer dots.") from exc
            ec_label = " | EC " + ecc if fmt == "qr" else f" | EC {aztec_ecc}%" if fmt == "aztec" else ""
            label(f"{module} dots/module" + ec_label, size=12)
            w, h = symbol.size
            if fmt not in studio.LINEAR:
                w = h = max(w,h)
            layer(fmt, w, h, **{key:value for key,value in item.items() if key != "type"})
    elif kind == "image":
        label("Image dithering", height=36)
        raw = options.get("image")
        if raw:
            if not isinstance(raw, str) or len(raw) > 2_800_000:
                raise ValueError("Calibration image limit is 2 MiB")
            try:
                source = base64.b64decode(raw,validate=True)
            except binascii.Error as exc:
                raise ValueError("Invalid calibration image") from exc
        else:
            generated = Image.linear_gradient("L").rotate(90).resize((200,100))
            ImageDraw.Draw(generated).ellipse((65,12,135,83),fill=123)
            buffer = io.BytesIO()
            generated.save(buffer,"PNG")
            source = buffer.getvalue()
        with Image.open(io.BytesIO(source)) as original:
            w, h = original.size
        longest = min(width, 200)
        scale = min(longest/w, 150/h)
        target = max(1,round(w*scale))
        samples = []
        for method, title in METHODS:
            result = prepare_receipt_image(source,width=target,options={"brightness":1,"contrast":1,"gamma":1,"fit":"fit","dither":method})
            samples.append((title, graphics.decode_png(result["image"], target)))
        sheet = Image.new("1", (longest, sum(sample.height + 37 for _, sample in samples)), 1)
        pen = ImageDraw.Draw(sheet)
        y = 0
        for title, sample in samples:
            pen.text((3,y+6), title, font=studio.font("technical", 12, False), fill=0)
            sheet.paste(sample, ((longest-sample.width)//2,y+24))
            y += sample.height+37
        picture(sheet)
    elif kind == "thermal":
        label("Thermal response", height=38)
        bitmap = Image.new("1",(width,248),1)
        pen = ImageDraw.Draw(bitmap)
        for y in range(40):
            for x in range(width):
                if ((x*7+y*13)%32)*width < x*32:
                    pen.point((x,y),fill=0)
        for step in range(5):
            for y in range(51,79):
                for x in range(step*width//5,(step+1)*width//5-2):
                    if (x+3*y)%5 <= step:
                        pen.point((x,y),fill=0)
        for i in range(1,4):
            pen.line((4,86+i*10,width-5,86+i*10),fill=0,width=i)
        for x in range(4,width-4,4):
            pen.line((x,133,x,166),fill=0)
        for y in range(133,167,4):
            pen.line((4,y,width-5,y),fill=0)
        for y in range(176,207):
            for x in range(width):
                if (x//2+y//2)%2:
                    pen.point((x,y),fill=0)
        pen.text((2,216),"Small text 1234567890",font=studio.font("mono",9,False),fill=0)
        pen.rectangle((0,231,width-1,247),fill=0)
        pen.text((2,234),"Reverse text 1234567890",font=studio.font("mono",9,False),fill=1)
        picture(bitmap)
    else:
        label(f"Ruler | {graphics.DPI} dpi", height=38)
        distance = lambda mm: round(mm*graphics.DPI/25.4)
        bitmap = Image.new("1",(width,distance(100)+23),1)
        pen = ImageDraw.Draw(bitmap)
        pen.line((15,8,15,8+distance(100)),fill=0)
        for mm in range(101):
            y = 8+distance(mm)
            pen.line((15,y,42 if mm%10==0 else 27 if mm%5==0 else 21,y),fill=0)
            if mm in (0,10,50,100):
                pen.text((46,y-6),f"{mm} mm",font=studio.font("mono",12,False),fill=0)
        picture(bitmap)
        label("Read from zero mark.", size=13)
    return {"version":studio.VERSION,"width":width,"title":kind.title()+" calibration","length":top,"objects":objects}
