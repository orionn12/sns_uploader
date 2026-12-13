"""Draw the light-ring "marks" overlay (設計書 9.4-8) and encode one transparent loop per platform.

Only needed when the artwork changes: python overlay_art.py [preview_dir]
Requires Pillow. The normal upload flow uses the finished assets/marks_*.webm through overlay.py.
"""
from __future__ import annotations

import math
from pathlib import Path
import subprocess
import sys

from PIL import Image, ImageChops, ImageDraw, ImageFilter

from overlay import ASSETS, MARKS, media_tool

FPS = 30
TURN, HOLD, LEAVE = 40, 30, 5  # 75 frames = 2.5 seconds per mark
WIDTH, HEIGHT = 320, 368
S = 3  # supersampling
W, H = WIDTH * S, HEIGHT * S
RING = (120, 200, 255)
MARK_SIZE, MARK_Y, RING_Y = 0.46, 0.42, 0.80  # the room around the mark is for the selected effect
# body, rim, opacity: clear -> white -> blue -> green -> red
COLORS = [((235, 245, 255), (255, 255, 255), 80), ((250, 250, 255), (210, 225, 255), 235),
          ((60, 140, 255), (170, 215, 255), 240), ((40, 200, 120), (170, 255, 205), 240),
          ((255, 45, 70), (255, 190, 200), 255)]


def color_at(t):
    """t in 0..1; every colour rests for a while and then blends into the next."""
    position = min(max(t, 0), 1) * (len(COLORS) - 1)
    i = min(int(position), len(COLORS) - 2)
    k = min(max((position - i - 0.6) / 0.4, 0), 1)
    if i == len(COLORS) - 2:
        k = 0  # stays green (no muddy green-red mix); the selected flash switches to red
    a, b = COLORS[i], COLORS[i + 1]

    def mix(x, y):
        return round(x + (y - x) * k)
    return tuple(map(mix, a[0], b[0])), tuple(map(mix, a[1], b[1])), mix(a[2], b[2])


def mark_mask(kind, size):
    mask = Image.new('L', (size, size), 0)
    d = ImageDraw.Draw(mask)
    u = size / 100

    def box(*v):
        return [x * u for x in v]
    if kind == 'heart':
        points = []
        for k in range(200):
            a = k / 200 * 2 * math.pi
            x = 16 * math.sin(a) ** 3
            y = 13 * math.cos(a) - 5 * math.cos(2 * a) - 2 * math.cos(3 * a) - math.cos(4 * a)
            points.append(((50 + x * 2.5) * u, (47 - y * 2.6) * u))
        d.polygon(points, fill=255)
    elif kind == 'like':
        d.rounded_rectangle(box(10, 44, 28, 88), radius=4 * u, fill=255)
        d.rounded_rectangle(box(33, 42, 84, 88), radius=10 * u, fill=255)
        d.polygon(box(36, 46, 50, 14, 60, 12, 64, 20, 58, 44), fill=255)
        d.ellipse(box(50, 8, 64, 24), fill=255)
        for y in (54, 66, 78):
            d.line(box(62, y, 84, y), fill=0, width=int(2.2 * u))
    elif kind == 'bell':
        d.ellipse(box(44, 8, 56, 20), fill=255)
        d.pieslice(box(22, 16, 78, 72), 180, 360, fill=255)
        d.rectangle(box(22, 43, 78, 70), fill=255)
        d.polygon(box(22, 60, 78, 60, 90, 78, 10, 78), fill=255)
        d.ellipse(box(40, 76, 60, 94), fill=255)
    elif kind == 'follow':
        d.ellipse(box(20, 12, 54, 46), fill=255)
        d.pieslice(box(6, 52, 68, 120), 180, 360, fill=255)
        d.rectangle(box(71, 24, 80, 60), fill=255)
        d.rectangle(box(57, 38, 94, 47), fill=255)
    elif kind == 'comment':
        d.rounded_rectangle(box(8, 16, 92, 72), radius=20 * u, fill=255)
        d.polygon(box(24, 66, 50, 68, 22, 92), fill=255)
        for x in (30, 50, 70):
            d.ellipse(box(x - 5, 39, x + 5, 49), fill=0)
    elif kind == 'save':
        d.rounded_rectangle(box(24, 8, 76, 60), radius=8 * u, fill=255)
        d.polygon(box(24, 50, 76, 50, 76, 92, 50, 70, 24, 92), fill=255)
    else:
        raise ValueError(kind)
    return mask


def draw_mark(kind, size, color):
    body, rim, alpha = color
    mask = mark_mask(kind, size)
    image = Image.new('RGBA', (size, size), (0, 0, 0, 0))
    gradient = Image.new('RGBA', (size, size))
    g = ImageDraw.Draw(gradient)
    for y in range(size):
        t = y / size
        g.line([(0, y), (size, y)], fill=tuple(min(255, int(c * (1 - 0.35 * t) + 55 * (1 - t))) for c in body) + (alpha,))
    image.paste(gradient, (0, 0), mask)
    edge = ImageChops.subtract(mask, mask.filter(ImageFilter.MinFilter(2 * S + 1)))
    image.paste(Image.new('RGBA', image.size, rim + (255,)), (0, 0), edge)
    shine = Image.new('L', image.size, 0)
    ImageDraw.Draw(shine).ellipse([size * 0.18, size * 0.1, size * 0.55, size * 0.38], fill=110)
    shine = ImageChops.multiply(shine, mask).filter(ImageFilter.GaussianBlur(size / 40))
    shine = ImageChops.multiply(shine, mask)
    image.alpha_composite(Image.merge('RGBA', [Image.new('L', image.size, 255)] * 3 + [shine]))
    return image


def glow(image, color, radius, strength):
    alpha = image.getchannel('A').filter(ImageFilter.GaussianBlur(radius)).point(lambda v: min(255, int(v * strength)))
    layer = Image.new('RGBA', image.size, color + (0,))
    layer.putalpha(alpha)
    return layer


def ring():
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    cx, cy = W / 2, H * RING_Y
    d.ellipse([cx - W * 0.22, cy - H * 0.035, cx + W * 0.22, cy + H * 0.035], fill=RING + (70,))
    for scale, alpha, width in ((1, 150, 4), (0.84, 200, 3), (0.68, 245, 2)):
        rx, ry = W * 0.33 * scale, H * 0.056 * scale
        d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], outline=RING + (alpha,), width=width * S)
    # A soft dark backdrop keeps the marks readable on busy or bright game scenes.
    shade = Image.new('L', (W, H), 0)
    ImageDraw.Draw(shade).ellipse([W * 0.19, H * 0.15, W * 0.81, H * 0.87], fill=165)
    out = Image.new('RGBA', (W, H), (8, 10, 24, 0))
    out.putalpha(shade.filter(ImageFilter.GaussianBlur(15 * S)))
    out.alpha_composite(glow(layer, RING, 9 * S, 1.6))
    out.alpha_composite(layer)
    return out


def keyed(k, keys):
    """Smooth interpolation between (time, value) keys."""
    for (t0, v0), (t1, v1) in zip(keys, keys[1:]):
        if k <= t1:
            u = min(max((k - t0) / (t1 - t0), 0), 1)
            return v0 + (v1 - v0) * u * u * (3 - 2 * u)
    return keys[-1][1]


# The "selected" effect; each one uses a single kind of shape so that light and circles never mix.
STYLES = ('ring', 'rings', 'sparks', 'floor', 'flash')
STYLE = 'sparks'  # user decision 2026-12-13


def impact(k, cx, cy, style):
    out = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    d = ImageDraw.Draw(out)

    def ease(p):
        return 1 - (1 - p) ** 2.2
    if style in ('ring', 'rings'):  # thin circles with no glow; they stay above the pedestal
        for delay, color in ((0.14, (255, 95, 120)), (0.34, (255, 190, 200)))[:2 if style == 'rings' else 1]:
            p = (k - delay) / 0.56
            if 0 < p < 1:
                r = W * (0.25 + 0.11 * ease(p))
                d.ellipse([cx - r, cy - r, cx + r, cy + r], outline=color + (int(255 * (1 - p ** 2)),), width=max(1, round(7 * S * (1 - p * 0.75))))
    elif style == 'sparks':  # upper side only, so no spark crosses the pedestal
        p = (k - 0.12) / 0.68
        if 0 < p < 1:
            for n in range(9):
                a = math.radians(170 + n * 25)
                outer = W * (0.33 + 0.12 * ease(p))
                inner = outer - W * 0.07 * (1 - p * 0.6)
                x, y, r = cx + outer * math.cos(a), cy + outer * math.sin(a), 4.5 * S * (1 - p * 0.5)
                color = (255, 225, 90, int(255 * (1 - p ** 3)))
                d.line([(cx + inner * math.cos(a), cy + inner * math.sin(a)), (x, y)], fill=color, width=5 * S)
                d.ellipse([x - r, y - r, x + r, y + r], fill=color)
    elif style == 'floor':  # the pedestal itself turns red and sends out flat ripples
        y = H * RING_Y
        level = keyed(k, ((0, 0), (0.12, 1), (0.55, 1), (1, 0)))
        rx, ry = W * 0.33, H * 0.056
        d.ellipse([cx - rx, y - ry, cx + rx, y + ry], fill=(255, 70, 100, int(150 * level)), outline=(255, 130, 150, int(255 * level)), width=5 * S)
        for delay in (0.1, 0.32):
            p = (k - delay) / 0.5
            if 0 < p < 1:
                grow = 1 + 0.42 * ease(p)
                d.ellipse([cx - rx * grow, y - ry * grow, cx + rx * grow, y + ry * grow], outline=(255, 120, 140, int(255 * (1 - p))), width=4 * S)
    elif style == 'flash':  # soft light only
        level = keyed(k, ((0, 0.5), (0.12, 1), (0.75, 0)))
        light = Image.new('L', (W, H), 0)
        r = W * 0.26
        ImageDraw.Draw(light).ellipse([cx - r, cy - r, cx + r, cy + r], fill=int(235 * level))
        out = Image.new('RGBA', (W, H), (255, 205, 130, 0))
        out.putalpha(light.filter(ImageFilter.GaussianBlur(16 * S)))
    return out


def frame(kind, base, index):
    k, scale = None, 1
    if index < TURN:
        t = (index + 1) / TURN
        turn = math.sin((1 - (1 - t) ** 1.6) * 2.5 * math.pi)  # enters edge-on, slows down facing the viewer
        color = color_at(t)
    elif index < TURN + HOLD:
        k = (index - TURN) / HOLD
        turn, color = 1, COLORS[-1]
        scale = keyed(k, ((0, 0.82), (0.16, 1.26), (0.36, 0.95), (0.5, 1.05), (0.64, 1), (1, 1)))
    else:
        turn, color = math.cos((index - TURN - HOLD + 1) / LEAVE * math.pi / 2), COLORS[-1]
    canvas = base.copy()
    beam = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(beam).polygon([(W * 0.34, H * RING_Y), (W * 0.66, H * RING_Y), (W * 0.58, H * 0.32), (W * 0.42, H * 0.32)], fill=color[1] + (50,))
    canvas.alpha_composite(beam.filter(ImageFilter.GaussianBlur(9 * S)))
    cx, cy = W / 2, H * MARK_Y
    if k is not None:
        canvas.alpha_composite(impact(k, cx, cy, STYLE))
    size = round(W * MARK_SIZE * scale)
    image = draw_mark(kind, size, color).resize((max(2, round(size * abs(turn))), size), Image.LANCZOS)
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    layer.alpha_composite(image, ((W - image.width) // 2, round(cy - size / 2)))
    canvas.alpha_composite(glow(layer, (0, 0, 0), 2 * S, 1.6))  # thin dark outline
    canvas.alpha_composite(glow(layer, color[0], 8 * S, 1.2 if STYLE == 'flash' and index >= TURN else 0.8))
    canvas.alpha_composite(layer)
    white = keyed(k, ((0, 0.9), (0.08, 0.8), (0.3, 0))) if k is not None and STYLE == 'flash' else 0
    if white > 0.02:
        canvas.alpha_composite(glow(layer, (255, 255, 255), 0, white))
    return canvas.resize((WIDTH, HEIGHT), Image.LANCZOS)


def build(platform, cache):
    target = ASSETS / f'marks_{platform}.webm'
    target.parent.mkdir(exist_ok=True)
    encoder = subprocess.Popen(
        [media_tool('ffmpeg'), '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgba', '-s', f'{WIDTH}x{HEIGHT}', '-r', str(FPS), '-i', '-',
         '-c:v', 'libvpx-vp9', '-pix_fmt', 'yuva420p', '-crf', '20', '-b:v', '0', '-auto-alt-ref', '0', '-row-mt', '1', str(target)],
        stdin=subprocess.PIPE)
    for kind in MARKS[platform]:
        for data in cache(kind):
            encoder.stdin.write(data.tobytes())
    encoder.stdin.close()
    if encoder.wait():
        raise SystemExit('encoding failed')
    return target


if __name__ == '__main__':
    base, done = ring(), {}

    def cached(kind):
        if kind not in done:
            done[kind] = [frame(kind, base, i) for i in range(TURN + HOLD + LEAVE)]
        return done[kind]
    for name in MARKS:
        path = build(name, cached)
        print(path.name, path.stat().st_size)
    if len(sys.argv) > 1:
        sheet = Image.new('RGBA', (WIDTH * 6, HEIGHT * len(done)), (30, 34, 60, 255))
        for row, kind in enumerate(done):
            for column, index in enumerate((12, 32, 41, 45, 50, 56)):
                sheet.alpha_composite(done[kind][index], (column * WIDTH, row * HEIGHT))
        sheet.convert('RGB').save(Path(sys.argv[1]) / 'marks_sheet.png')
