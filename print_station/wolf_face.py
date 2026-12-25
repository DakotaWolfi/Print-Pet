"""The CollarPet wolf, drawn from movable parts instead of finished pictures.

Taken over from the Collar Pet (pi/wolf_face.py); "worried" and "sad" are new here.

The shapes were traced from assets/wolves/wolf_idle.png, so all coordinates are in
its 1254 x 1254 space. The head stays; ears, eyes, brows and mouth have parameters.

    image = render(FACES["curious"])                     # 102 x 96, black on white
    image = render(replace(FACES["idle"], ear_left=-20))

    python3 wolf_face.py faces.png                       # overview of all faces
"""
import math
import random
from dataclasses import dataclass, replace

from PIL import Image, ImageDraw

CENTER = 627
SIZE = (102, 96)
VIEW = (15, 36, 12.0)              # left, top, drawing units per display pixel
OVERSAMPLE = 5
THRESHOLD = 150


@dataclass(frozen=True)
class Face:
    # Degrees. Positive turns the ear outward and down, negative towards the middle.
    ear_left: float = 0.0
    ear_right: float = 0.0
    ear_length: float = 1.0             # below 1: flattened
    eyes: str = "open"                  # open closed joy spiral star heart
    lid: float = 0.0                    # 0 wide open .. 1 shut, from above
    lid_tilt: float = 0.0               # positive: angry, negative: worried
    wink: bool = False                  # the right eye is closed
    pupil: float = 1.0
    look_x: float = 0.0                 # -1 .. 1
    look_y: float = 0.0
    brow_left: float = 0.0              # raised in drawing units
    brow_right: float = 0.0
    brow_tilt: float = 0.0              # positive: angry, negative: worried
    smile: float = 1.0                  # -1 frown .. 1 smile
    smirk: float = 0.0                  # 0 .. 1, only the right corner goes up
    mouth: str = "line"                 # line open o wave
    mouth_open: float = 0.0             # 0 .. 1 for "open"
    turn: float = 0.0                   # -1 .. 1, head turned a little
    tilt: float = 0.0                   # degrees, whole head
    symbol: str = ""                    # zzz ? ! note heart bolt dots


EAR = [(290, 84), (231, 121), (205, 250), (193, 350), (194, 418), (175, 418), (183, 500), (190, 552),
       (173, 560), (183, 585), (210, 614), (260, 680), (420, 640), (520, 420), (500, 330), (481, 268),
       (430, 208), (370, 150)]
EAR_WHITE = [(289, 121), (256, 142), (235, 230), (222, 340), (225, 400), (231, 461), (206, 452), (214, 510),
             (240, 569), (217, 573), (245, 600), (330, 600), (494, 420), (494, 357), (440, 270), (375, 198)]
EAR_BLACK = [(284, 174), (340, 240), (390, 310), (415, 377), (384, 352), (330, 321), (356, 388), (321, 376),
             (351, 433), (321, 438), (333, 485), (400, 560), (275, 620), (256, 512), (289, 521), (265, 420),
             (257, 350), (263, 260)]
EAR_PIVOT = (345, 500)

# Left halves, from the top middle to the bottom middle.
HEAD = [(627, 292), (590, 294), (553, 299), (520, 270), (487, 246), (481, 268), (500, 330), (494, 357), (430, 392),
        (371, 434), (383, 452), (330, 487), (285, 520), (245, 572), (210, 614), (130, 679), (178, 722),
        (113, 793), (165, 825), (223, 847), (174, 910), (220, 932), (268, 946), (248, 984), (305, 1002),
        (363, 1014), (359, 1069), (426, 1063), (485, 1115), (552, 1151), (554, 1131), (627, 1160)]
FUR = [(627, 719), (597, 681), (567, 710), (563, 630), (545, 560), (510, 525), (440, 510), (455, 539),
       (400, 547), (365, 567), (374, 576), (335, 615), (306, 658), (347, 682), (323, 729), (343, 779),
       (371, 815), (407, 822), (403, 836), (364, 829), (329, 783), (258, 775), (226, 775), (279, 700),
       (240, 682), (255, 651), (190, 682), (235, 725), (159, 793), (215, 825), (273, 845), (224, 900),
       (285, 915), (336, 925), (298, 964), (350, 975), (404, 993), (390, 1036), (443, 1034), (490, 1078),
       (537, 1107), (520, 1077), (575, 1108), (627, 1130)]
SLIT = [(501, 289), (525, 318), (536, 355), (509, 333)]
NOSE = [(627, 843), (570, 848), (546, 875), (556, 915), (585, 947), (627, 965)]

SMILE = [(627, 996), (596, 1010), (548, 1018), (505, 1000), (471, 950)]
NEUTRAL = [(627, 1003), (604, 1005), (580, 1007), (556, 1007), (534, 1004)]
FROWN = [(627, 1003), (602, 1003), (580, 1010), (560, 1022), (546, 1038)]


def _mirror(points):
    return [(2 * CENTER - x, y) for x, y in points]


def _both(half):
    return half + _mirror(half)[::-1]


def _mix(a, b, t):
    return [(ax + (bx - ax) * t, ay + (by - ay) * t) for (ax, ay), (bx, by) in zip(a, b)]


def _curve(points, steps=6):
    """Smooth line through all points (Catmull-Rom)."""
    padded = [points[0]] + list(points) + [points[-1]]
    result = []
    for p0, p1, p2, p3 in zip(padded, padded[1:], padded[2:], padded[3:]):
        for step in range(steps):
            t = step / steps
            result.append(tuple(0.5 * (2 * b + (c - a) * t + (2 * a - 5 * b + 4 * c - d) * t * t
                                       + (3 * b - a - 3 * c + d) * t ** 3)
                                for a, b, c, d in zip(p0, p1, p2, p3)))
    return result + [points[-1]]


def _turned(points, pivot, degrees, stretch=1.0):
    s, c = math.sin(math.radians(degrees)), math.cos(math.radians(degrees))
    px, py = pivot
    result = []
    for x, y in points:
        x, y = x - px, y - py
        if y < 0:
            y *= stretch
        result.append((px + x * c - y * s, py + x * s + y * c))
    return result


class _Pen:
    def __init__(self, size):
        self.scale = OVERSAMPLE * size[1] / SIZE[1] / VIEW[2]
        self.image = Image.new("L", (size[0] * OVERSAMPLE, size[1] * OVERSAMPLE), 255)
        self.draw = ImageDraw.Draw(self.image)
        self.shift = (0.0, 0.0)

    def at(self, points):
        dx, dy = self.shift
        return [((x + dx - VIEW[0]) * self.scale, (y + dy - VIEW[1]) * self.scale) for x, y in points]

    def shape(self, points, fill=0):
        self.draw.polygon(self.at(points), fill=fill)

    def oval(self, x, y, rx, ry=None, fill=0):
        ry = rx if ry is None else ry
        self.draw.ellipse([v for p in self.at([(x - rx, y - ry), (x + rx, y + ry)]) for v in p], fill=fill)

    def line(self, points, width, fill=0):
        points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
        self.draw.line(self.at(points), fill=fill, width=max(1, round(width * self.scale)), joint="curve")
        for x, y in (points[0], points[-1]):
            self.oval(x, y, width / 2, fill=fill)


def _ear(pen, side, degrees, length):
    for shape, fill in ((EAR, 0), (EAR_WHITE, 255), (EAR_BLACK, 0)):
        points = _turned(shape, EAR_PIVOT, -degrees, length)
        pen.shape(points if side < 0 else _mirror(points), fill)


def _head(pen):
    pen.shape(_both(HEAD))
    pen.shape(_both(FUR), 255)
    for flip in (list, _mirror):
        pen.shape(flip(SLIT), 255)
        [(x, y)] = flip([(292, 787)])
        pen.oval(x, y, 37, fill=255)
        pen.line(flip([(300, 797), (344, 849)]), 15)
        pen.oval(x, y, 23)
        pen.oval(x, y, 9, fill=255)
        [(x, y)] = flip([(538, 449)])
        pen.oval(x, y, 19, fill=255)
        pen.line(flip([(538, 449), (547, 478), (591, 516), (593, 558)]), 14, 255)
    pen.line([(627, 330), (627, 520)], 15, 255)
    pen.oval(627, 417, 29, fill=255)
    pen.oval(627, 417, 13)


def _star(x, y, radius, inner=0.36, corners=4):
    return [(x + math.sin(i * math.pi / corners) * radius * (inner if i % 2 else 1),
             y - math.cos(i * math.pi / corners) * radius * (inner if i % 2 else 1)) for i in range(2 * corners)]


def _heart(x, y, r):
    points = []
    for i in range(40):
        t = i / 40 * 2 * math.pi
        points.append((x + r * math.sin(t) ** 3, y - r * (13 * math.cos(t) - 5 * math.cos(2 * t)
                                                       - 2 * math.cos(3 * t) - math.cos(4 * t)) / 16))
    return points


def _eye(pen, side, face):
    """side -1: left in the picture, +1: right."""
    x, y = CENTER + side * 155, 716
    kind = "closed" if face.wink and side > 0 else face.eyes
    if kind == "closed" or (kind == "open" and face.lid >= 0.85):
        pen.line(_curve([(x - 74, y + 18), (x - 40, y + 42), (x, y + 50), (x + 40, y + 42), (x + 74, y + 18)]), 21)
        return
    if kind == "joy":
        pen.line(_curve([(x - 70, y + 42), (x - 44, y - 6), (x, y - 26), (x + 44, y - 6), (x + 70, y + 42)]), 25)
        return
    if kind == "heart":
        pen.shape(_heart(x, y + 4, 78))
        return
    if kind == "spiral":
        turns = [(x + side * (10 + t * 1.75) * math.cos(t / 40 * 2.6 * 2 * math.pi),
                  y + (10 + t * 1.75) * math.sin(t / 40 * 2.6 * 2 * math.pi)) for t in [i / 3 for i in range(121)]]
        pen.line(turns, 14)
        return

    # The eye is open: a dark upper rim that ends in a point, and the pupil inside it.
    pen.oval(x, y, 82, 80)
    pen.oval(x, y + 13, 68, 75, fill=255)
    size = 53 * face.pupil
    room_x, room_y = max(4.0, 68 - size), max(4.0, 62 - size)
    px = x + face.look_x * room_x
    py = y + 8 + face.look_y * room_y
    pen.oval(px, py, size, size * 1.04)
    if kind == "star":
        pen.shape(_star(px, py, size * 0.95, 0.42), 255)
    else:
        pen.oval(px - 0.38 * size, py - 0.45 * size, max(13.0, size * 0.32), fill=255)
    if face.lid > 0.02:
        # Everything above the lid is fur again; the lid itself is a thick line.
        edge = y - 80 + 160 * face.lid
        rise = math.tan(math.radians(face.lid_tilt)) * 92
        inner, outer = edge + rise, edge - rise
        left, right = (outer, inner) if side < 0 else (inner, outer)
        pen.shape([(x - 90, y - 88), (x + 90, y - 88), (x + 90, right), (x - 90, left)], 255)
        pen.line([(x - 80, left), (x + 80, right)], 21)


def _brow(pen, side, face):
    x, y = CENTER + side * 181, 632 - (face.brow_left if side < 0 else face.brow_right)
    top = _curve([(-82, 11), (-50, -28), (0, -42), (50, -28), (82, 11)])
    under = _curve([(82, 11), (45, -8), (0, -15), (-45, -8), (-82, 11)])
    points = _turned([(x + a, y + b) for a, b in top + under], (x, y), -side * face.brow_tilt)
    pen.shape(points)


def _mouth(pen, face):
    pen.shape(_curve(NOSE) + _mirror(_curve(NOSE))[::-1])
    pen.line([(576, 873), (614, 869)], 17, 255)
    pen.line([(627, 955), (627, 998)], 15)
    if face.mouth == "o":
        pen.line([(627, 955), (627, 985)], 15)
        pen.oval(627, 1035, 36, 48)
        pen.oval(627, 1062, 20, 13, fill=255)
        return
    if face.mouth == "wave":
        pen.line(_curve([(CENTER - 105, 1026), (CENTER - 72, 1004), (CENTER - 36, 1026), (CENTER, 1002),
                         (CENTER + 36, 1026), (CENTER + 72, 1004), (CENTER + 105, 1026)]), 15)
        return

    def side(amount):
        return _curve(_mix(NEUTRAL, SMILE if amount > 0 else FROWN, min(1.0, abs(amount))))
    left = side(face.smile * (1 - face.smirk))
    right = _mirror(side(face.smile + (1.0 - face.smile) * face.smirk))
    if face.mouth == "open" and face.mouth_open > 0.05:
        amount = min(1.0, face.mouth_open)
        left = [(x, y - 26) for x, y in left]
        right = [(x, y - 26) for x, y in right]
        wide, depth = 92 + 26 * amount, 1010 + 104 * amount
        # The upper lip as far as the jaw is wide, then the jaw itself.
        lip = [p for p in left[::-1] + right if abs(p[0] - CENTER) <= wide]
        (ax, ay), (bx, by) = lip[0], lip[-1]
        jaw = _curve([(bx, by), (CENTER + wide * 0.74, by + (depth - by) * 0.62), (CENTER + wide * 0.3, depth - 4),
                      (CENTER - wide * 0.3, depth - 4), (CENTER - wide * 0.74, ay + (depth - ay) * 0.62), (ax, ay)])
        pen.shape(lip + jaw)
        if amount >= 0.45:                                           # tongue
            pen.shape(_curve([(CENTER - 50, depth - 24), (CENTER - 28, depth - 48), (CENTER, depth - 38),
                              (CENTER + 28, depth - 48), (CENTER + 50, depth - 24), (CENTER, depth - 14)]), 255)
    pen.line(left, 15)
    pen.line(right, 15)


def _symbol(pen, name):
    x, y = CENTER, 190
    if name == "zzz":
        for cx, cy, r in ((560, 232, 24), (622, 180, 32), (700, 122, 40)):
            pen.line([(cx - r, cy - r), (cx + r, cy - r), (cx - r, cy + r), (cx + r, cy + r)], 15)
    elif name == "?":
        pen.line(_curve([(x - 44, y - 48), (x - 26, y - 84), (x + 14, y - 90), (x + 44, y - 58),
                         (x + 26, y - 18), (x, y + 6), (x, y + 32)]), 23)
        pen.oval(x, y + 74, 16)
    elif name == "!":
        pen.shape([(x - 20, y - 96), (x + 20, y - 96), (x + 10, y + 34), (x - 10, y + 34)])
        pen.oval(x, y + 72, 17)
    elif name == "note":
        pen.line([(x - 34, y + 50), (x - 34, y - 62), (x + 52, y - 84), (x + 52, y + 28)], 17)
        pen.line([(x - 34, y - 40), (x + 52, y - 62)], 17)
        pen.oval(x - 56, y + 52, 31, 24)
        pen.oval(x + 30, y + 30, 31, 24)
    elif name == "heart":
        pen.shape(_heart(x, y - 4, 82))
    elif name == "bolt":
        pen.shape([(x + 18, y - 92), (x - 46, y + 6), (x - 4, y + 6), (x - 20, y + 88), (x + 46, y - 20),
                   (x + 6, y - 20)])
    elif name == "dots":
        for i in (-1, 0, 1):
            pen.oval(x + i * 58, y + 34, 18)


def render(face, size=SIZE):
    """Black on white picture ("1"), ready for the e-paper."""
    pen = _Pen(size)
    _ear(pen, -1, face.ear_left, face.ear_length)
    _ear(pen, 1, face.ear_right, face.ear_length)
    _head(pen)
    pen.shift = (face.turn * 12, 0)
    for side in (-1, 1):
        _eye(pen, side, face)
        _brow(pen, side, face)
    pen.shift = (face.turn * 24, 0)
    _mouth(pen, face)
    image = pen.image
    if face.tilt:
        image = image.rotate(-face.tilt, Image.Resampling.BICUBIC, fillcolor=255,
                             center=(image.width / 2, image.height * 0.75))
    if face.symbol:
        pen.image, pen.draw, pen.shift = image, ImageDraw.Draw(image), (0, 0)
        _symbol(pen, face.symbol)
    small = image.resize(size, Image.Resampling.BOX)
    return small.point(lambda p: 255 if p > THRESHOLD else 0, mode="1")


FACES = {
    "idle": Face(look_x=0.4),
    "content": Face(eyes="joy", smile=0.9, ear_left=6, ear_right=6),
    "curious": Face(ear_left=-4, ear_right=12, brow_left=18, brow_right=-4, look_x=0.7, look_y=-0.4, smile=-0.2, tilt=5),
    "searching": Face(ear_left=-5, ear_right=-5, look_x=-1, brow_left=10, brow_right=10, smile=0.1, turn=-0.7, symbol="dots"),
    "tracking": Face(ear_left=-6, ear_right=-6, lid=0.24, lid_tilt=6, brow_tilt=10, brow_left=-12, brow_right=-12, pupil=0.85, smile=0.2),
    "listening": Face(ear_left=-6, ear_right=14, look_x=0.8, look_y=-0.5, smile=0.3, turn=0.4),
    "happy": Face(mouth="open", mouth_open=0.8, brow_left=12, brow_right=12, look_x=0.2),
    "social": Face(mouth="open", mouth_open=0.5, eyes="joy", ear_left=-3, ear_right=-3, brow_left=14, brow_right=14),
    "smug": Face(lid=0.36, lid_tilt=4, look_x=0.6, brow_left=-6, brow_right=16, smile=0.3, smirk=1.0),
    "sleep": Face(eyes="closed", ear_left=16, ear_right=16, ear_length=0.92, brow_left=-14, brow_right=-14, smile=0.7, symbol="zzz"),
    "sleepy": Face(lid=0.52, lid_tilt=-5, ear_left=14, ear_right=10, ear_length=0.95, brow_left=-4, brow_right=-4, brow_tilt=-6, look_y=0.5, smile=0.2),
    "annoyed": Face(lid=0.34, lid_tilt=14, ear_left=24, ear_right=24, ear_length=0.9, brow_left=-30, brow_right=-30, brow_tilt=20, smile=-1),
    "suspicious": Face(lid=0.42, lid_tilt=3, look_x=-1, ear_left=4, ear_right=16, brow_left=-22, brow_right=14, brow_tilt=8, smile=-0.4, turn=-0.4),
    "startled": Face(pupil=0.5, brow_left=26, brow_right=26, mouth="o", ear_left=-7, ear_right=-7, symbol="!"),
    "overwhelmed": Face(eyes="spiral", ear_left=22, ear_right=22, brow_tilt=-18, brow_left=8, brow_right=8, mouth="wave", symbol="bolt"),
    "confused": Face(ear_left=-4, ear_right=22, brow_left=20, brow_right=-14, brow_tilt=-6, look_x=-0.5, look_y=-0.5, mouth="wave", tilt=-5, symbol="?"),
    "foxfound": Face(eyes="star", pupil=1.2, mouth="open", mouth_open=1.0, brow_left=22, brow_right=22, ear_left=-6, ear_right=-6),
    "worried": Face(brow_tilt=-18, brow_left=14, brow_right=14, ear_left=14, ear_right=14, look_y=0.3, smile=-0.7),
    "sad": Face(lid=0.3, lid_tilt=-12, brow_tilt=-20, brow_left=4, brow_right=4, ear_left=24, ear_right=24, ear_length=0.92,
                look_y=0.6, smile=-1),
    # For special moments, chosen by the reason of the mood.
    "petted": Face(eyes="joy", mouth="open", mouth_open=0.6, ear_left=14, ear_right=12, ear_length=0.95, tilt=4, symbol="heart"),
    "in love": Face(eyes="heart", mouth="open", mouth_open=0.8, brow_left=20, brow_right=20),
    "singing": Face(eyes="closed", mouth="o", ear_left=8, ear_right=8, tilt=-5, symbol="note"),
    "hearing music": Face(ear_left=-5, ear_right=10, eyes="joy", smile=0.8, tilt=4, symbol="note"),
    "wink": Face(wink=True, smile=0.6, smirk=0.8, brow_left=12, brow_right=-6),
}
REASONS = {"being petted": "petted", "old friend": "in love", "knows this song": "singing",
           "hearing music": "hearing music"}


def face_for(mood, reason="", seed=None):
    """The face of a mood. With a seed it looks a little different each time."""
    name = REASONS.get(reason, mood)
    face = FACES.get(name, FACES["idle"])
    if seed is None:
        return face
    rng = random.Random(seed)
    if name == "idle":
        # An awake pet looks around, blinks and winks now and then.
        roll = rng.random()
        if roll < 0.06:
            face = FACES["wink"]
        elif roll < 0.14:
            face = replace(face, eyes="closed")
        else:
            look = rng.choice((-1.0, -0.4, 0.4, 0.4, 1.0))
            face = replace(face, look_x=look, look_y=rng.choice((-0.5, 0.0, 0.0, 0.4)), turn=look * 0.5)
    return replace(face, ear_left=face.ear_left + rng.uniform(-4, 6), ear_right=face.ear_right + rng.uniform(-4, 6),
                   tilt=max(-5.0, min(5.0, face.tilt + rng.choice((-3, 0, 0, 3)))))


def overview(columns=6, zoom=2):
    cell = (SIZE[0] * zoom + 14, SIZE[1] * zoom + 24)
    rows = -(-len(FACES) // columns)
    sheet = Image.new("L", (cell[0] * columns, cell[1] * rows), 255)
    draw = ImageDraw.Draw(sheet)
    for i, (name, face) in enumerate(FACES.items()):
        x, y = i % columns * cell[0] + 7, i // columns * cell[1] + 4
        sheet.paste(render(face).convert("L").resize((SIZE[0] * zoom, SIZE[1] * zoom), Image.Resampling.NEAREST), (x, y))
        draw.text((x + 4, y + SIZE[1] * zoom + 4), name, fill=0)
    return sheet


if __name__ == "__main__":
    import sys
    overview().save(sys.argv[1] if len(sys.argv) > 1 else "faces.png")
