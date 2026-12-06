"""Bounded monochrome conversion. Floyd–Steinberg uses Pillow's native loop."""
from PIL import Image

BAYER = ((0, 8, 2, 10), (12, 4, 14, 6), (3, 11, 1, 9), (15, 7, 13, 5))
# Rows are scanned left to right on even rows and mirrored on odd rows.
# Each row stores its first horizontal offset and weights from there.
KERNELS = {
    "atkinson": (8, ((1, (1, 1)), (-1, (1, 1, 1)), (0, (1,)))),
    "jarvis": (48, ((1, (7, 5)), (-2, (3, 5, 7, 5, 3)), (-2, (1, 3, 5, 3, 1)))),
    "stucki": (42, ((1, (8, 4)), (-2, (2, 4, 8, 4, 2)), (-2, (1, 2, 4, 2, 1)))),
    "burkes": (32, ((1, (8, 4)), (-2, (2, 4, 8, 4, 2)))),
    "sierra_lite": (4, ((1, (2,)), (-1, (1, 1)))),
}
METHODS = {"none", "diffusion", "ordered"} | KERNELS.keys()


def diffuse(gray, threshold, method):
    w, h = gray.size
    denominator, kernel = KERNELS[method]
    spread = [
        [(dy, dx * direction, weight) for dy, (start, weights) in enumerate(kernel)
         for dx, weight in enumerate(weights, start)]
        for direction in (1, -1)
    ]
    # Two sentinel cells on either side absorb error leaving the image.
    rows = [[0] * (w + 4) for _ in kernel]
    source = gray.tobytes()
    result = bytearray(w * h)
    for y in range(h):
        error_row = rows[0]
        offsets = spread[y % 2]
        for x in (range(w - 1, -1, -1) if y % 2 else range(w)):
            i = y * w + x
            value = source[i] + error_row[x+2] // denominator
            pixel = 255 if value >= threshold else 0
            result[i] = pixel
            error = value - pixel
            for dy, dx, weight in offsets:
                rows[dy][x+2+dx] += error * weight
        rows.append(rows.pop(0))
        rows[-1][:] = [0] * (w + 4)
    return Image.frombytes("L", gray.size, bytes(result)).convert("1", dither=Image.Dither.NONE)


def render(gray, threshold, method):
    if method == "diffusion":
        corrected = gray.point([max(0, min(255, v + 128 - threshold)) for v in range(256)])
        return corrected.convert("1", dither=Image.Dither.FLOYDSTEINBERG)
    if method == "ordered":
        w, _ = gray.size
        pixels = bytes(255 if level >= threshold + BAYER[(i // w) % 4][i % 4] * 12 - 90 else 0
                       for i, level in enumerate(gray.tobytes()))
        return Image.frombytes("L", gray.size, pixels).convert("1", dither=Image.Dither.NONE)
    if method == "none":
        return gray.point(lambda value: 255 if value >= threshold else 0, "1")
    return diffuse(gray, threshold, method)
