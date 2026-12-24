"""The mood animations of the Collar Pet, so the strip can show what the collar shows.

The same formulas as renderMoodBase() in esp32/collarpet_esp32/90_LEDEngine.ino of the
collar-pet repository. The collar has 30 LEDs, so patterns are drawn for 30 and then
stretched over the strip. For music we get the colour theme, not the sound level: that
would need a lot of radio traffic and still arrive late. The movement is our own.
"""
import colorsys
import math

LEDS = 30
PHASE_PER_SECOND = .12 / .020       # ledPhase per LED_FRAME_MS
GAIN = 4                            # the collar is dimmed for wearing it; our limit is applied later
DIM_GAIN = {"sleep": 12, "sleepy": 8}    # would hardly be visible otherwise


def swing(phase):
    return .5 + .5 * math.sin(phase)


def add(frame, position, colour, level):
    frame[position] = tuple(old + channel * level for old, channel in zip(frame[position], colour))


def fill(colour, level):
    return [tuple(channel * level for channel in colour)] * LEDS


def comet(p, background, colour, speed, trail):
    frame, head = fill(background, .075), int(p * speed)
    for t in range(trail):
        add(frame, (head - t) % LEDS, colour, ((trail - t) / trail) ** 2)
    return frame


def scanner(p, speed):
    sweep = int(p * speed) % (LEDS * 2 - 2)
    return sweep if sweep < LEDS else LEDS * 2 - 2 - sweep


def curious(p):
    frame, head = fill((0, 60, 95), .055), int(p * .42)
    for t in range(4):
        add(frame, (head - t) % LEDS, (0, 220, 255), ((4 - t) / 4) ** 2)
    return frame


def listening(p):
    frame, pulse = fill((0, 55, 75), .045), .08 + .16 * swing(p * .72)
    for d in range(5):
        for position in (LEDS // 2 - 1 - d, LEDS // 2 + d):
            add(frame, position, (20, 210, 220), pulse * (5 - d) / 5)
    return frame


def searching(p):
    frame, head = fill((0, 30, 55), .045), scanner(p, .72)
    for t in range(5):
        if head - t >= 0:
            add(frame, head - t, (0, 160, 255), ((5 - t) / 5) ** 2)
    return frame


def suspicious(p):
    frame, head = fill((90, 20, 0), .045), scanner(p, .30)
    for t in (-1, 0, 1):
        if 0 <= head + t < LEDS:
            add(frame, head + t, (255, 95, 0), .35 * .55 if t else .55)
    return frame


def foxfound(p):
    frame, a = fill((70, 10, 0), .07), int(p * 1.55) % (LEDS // 2)
    b = a + LEDS // 2
    for position, colour, level in ((a, (255, 70, 0), .95), (b, (255, 210, 70), .95),
                                    (a - 1, (255, 30, 0), .40), (b - 1, (255, 100, 0), .40)):
        add(frame, position % LEDS, colour, level)
    return frame


def each(pattern):
    """Draw LED by LED. pattern(p, i) returns (colour, level)."""
    def draw(p):
        return [tuple(channel * level for channel in colour)
                for colour, level in (pattern(p, i) for i in range(LEDS))]
    return draw


def breath(colour, base, depth, speed):
    return each(lambda p, i: (colour, base + depth * swing(p * speed)))


# The collar's themes, from the middle of the meter to its ends (STOPS in vuColor()).
THEMES = {
    "music": ((0, 180, 255), (20, 255, 100), (255, 150, 0), (255, 30, 20)),
    "music_ocean": ((0, 40, 255), (0, 140, 255), (0, 235, 200), (190, 245, 255)),
    "music_sunset": ((150, 20, 160), (255, 35, 80), (255, 100, 0), (255, 220, 35)),
    "music_plasma": ((60, 30, 255), (160, 25, 255), (240, 30, 200), (255, 90, 120)),
    "music_mono": ((90, 90, 90), (145, 145, 145), (200, 200, 200), (255, 255, 255)),
    "music_fire": ((120, 8, 0), (255, 40, 0), (255, 130, 0), (255, 230, 90)),
    "music_ice": ((10, 30, 160), (40, 120, 255), (150, 220, 255), (255, 255, 255)),
}


def blend(stops, place):
    left = min(2, int(place * 3))
    mix = place * 3 - left
    return tuple(a * (1 - mix) + b * mix for a, b in zip(stops[left], stops[left + 1]))


def rainbow(place, seconds):
    hue = (place * 45000 / 65536 - seconds * 11000 / 65536) % 1
    return tuple(255 * channel for channel in colorsys.hsv_to_rgb(hue, 1, 1))


def music(theme):
    def pattern(p, i):
        half, seconds = LEDS // 2, p / PHASE_PER_SECOND
        distance = half - 1 - i if i < half else i - half
        place = distance / (half - 1)
        level = (.35 + .45 * abs(math.sin(math.pi * seconds)) + .2 * math.sin(seconds * 2.3)) * half
        colour = blend(THEMES[theme], place) if theme in THEMES else rainbow(place, seconds)
        return colour, .2 * max(.06, min(1, level - distance))
    return each(pattern)


MOODS = {
    "idle": breath((20, 60, 255), .055, .095, .28),
    "content": breath((40, 210, 100), .070, .065, .17),
    "curious": curious,
    "searching": searching,
    "tracking": lambda p: comet(p, (55, 12, 0), (255, 75, 0), 1.18, 7),
    "happy": each(lambda p, i: ((255, 210, 20) if i % 5 == int(p * .8) % 5 else (0, 255, 120),
                                .08 + .16 * swing(p * .42 + i * .62))),
    "social": each(lambda p, i: ((0, 230, 170) if (i + int(p * .35)) // 3 % 2 else (40, 130, 255), .15)),
    "smug": lambda p: comet(p, (45, 0, 75), (195, 60, 255), .52, 5),
    "listening": listening,
    "sleep": breath((6, 10, 65), .020, .050, .20),
    "sleepy": each(lambda p, i: ((28, 20, 110), .025 + .070 * swing(p * .18 + i * .18))),
    "annoyed": each(lambda p, i: ((245, 18, 65), .08 if (i + int(p * .8)) % 2 else .20)),
    "suspicious": suspicious,
    "startled": each(lambda p, i: ((220, 245, 255), .07 + .58 * max(0, math.sin(p * 2.2)) ** 2)),
    "overwhelmed": each(lambda p, i: ((190, 15, 255) if i % 2 else (0, 95, 255),
                                      .055 + .14 * swing(p * 1.28 + i * 1.73) * swing(p * .77 - i * .91))),
    "confused": each(lambda p, i: confused(p, (i + int(p * .26)) // 3 % 2)),
    "foxfound": foxfound,
    **{theme: music(theme) for theme in (*THEMES, "music_rainbow")},
}


def confused(p, block):
    return (255, 95, 0) if block else (0, 180, 255), .07 + .11 * swing(p * .43 + block * 1.8)


def render(mood, seconds, count):
    """RGB pixels for a strip of any length."""
    frame = MOODS.get(mood, MOODS["idle"])(seconds * PHASE_PER_SECOND)
    gain = DIM_GAIN.get(mood, GAIN)
    pixels = []
    for index in range(count):
        place = index * (LEDS - 1) / max(1, count - 1)
        left = min(int(place), LEDS - 2)
        mix = place - left
        pixels.append(tuple(min(255, int(gain * (a * (1 - mix) + b * mix)))
                            for a, b in zip(frame[left], frame[left + 1])))
    return pixels
