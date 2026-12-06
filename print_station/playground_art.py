"""Original bundled stickers and bounded monochrome freehand layers."""
import json
from pathlib import Path

from PIL import Image, ImageDraw

STICKERS = json.loads((Path(__file__).parent / "assets" / "stickers.json").read_text())
SHAPES = {name: commands for category in STICKERS.values() for name, commands in category.items()}
MAX_POINTS = 5000
MAX_STROKES = 256


def validate_drawing(entry):
    width, height = entry.get("source_w"), entry.get("source_h")
    if type(width) is not int or type(height) is not int or not (1 <= width <= 4096 and 1 <= height <= 6000 and width*height <= 1_000_000):
        raise ValueError("Drawing source is too large")
    strokes = entry.get("strokes")
    if not isinstance(strokes, list) or not 1 <= len(strokes) <= MAX_STROKES:
        raise ValueError("Drawing has too many strokes")
    result, count = [], 0
    for stroke in strokes:
        if not isinstance(stroke, dict):
            raise ValueError("Invalid stroke")
        mode, weight, points = stroke.get("mode"), stroke.get("weight"), stroke.get("points")
        if mode not in ("black", "white", "erase") or type(weight) is not int or not 1 <= weight <= 48 or not isinstance(points, list) or len(points) < 2 or len(points)%2:
            raise ValueError("Invalid stroke")
        count += len(points)//2
        if count > MAX_POINTS or any(type(v) is not int or not 0 <= v < (height if i%2 else width) for i,v in enumerate(points)):
            raise ValueError("Drawing has too many points or invalid coordinates")
        result.append({"mode":mode,"weight":weight,"points":points})
    return {"source_w":width,"source_h":height,"strokes":result}


def artwork_tile(item):
    size = item["w"], item["h"]
    if item["type"] == "drawing":
        layer = Image.new("RGBA", (item["source_w"], item["source_h"]))
        pen = ImageDraw.Draw(layer)
        colors = {"black": (0,0,0,255), "white": (255,255,255,255), "erase": (0,0,0,0)}
        for stroke in item["strokes"]:
            coords = list(zip(stroke["points"][::2], stroke["points"][1::2]))
            weight, color = stroke["weight"], colors[stroke["mode"]]
            pen.line(coords, fill=color, width=weight, joint="curve")
            for x,y in coords:
                pen.ellipse((x-weight//2,y-weight//2,x+(weight-1)//2,y+(weight-1)//2),fill=color)
        return layer.resize(size, Image.Resampling.NEAREST)
    layer = Image.new("RGBA", size)
    pen = ImageDraw.Draw(layer)
    w,h = size
    for kind,*coords in SHAPES[item["sticker"]]:
        points = [(round(x*(w-1)/100), round(y*(h-1)/100)) for x,y in zip(coords[::2],coords[1::2])]
        color = (0,0,0,0) if kind.startswith("white") else "black"
        if kind.endswith("ellipse"):
            pen.ellipse(points, fill=color)
        elif kind == "line":
            pen.line(points, fill=color, width=max(1,round(min(size)*.065)), joint="curve")
        else:
            pen.polygon(points, fill=color)
    return layer
