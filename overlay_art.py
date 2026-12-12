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
TURN, HOLD, LEAVE = 45, 24, 6  # 75 frames = 2.5 seconds per mark
WIDTH, HEIGHT = 320, 368
S = 3  # supersampling
W, H = WIDTH * S, HEIGHT * S
RING = (120, 200, 255)
# body, rim, opacity: clear -> white -> blue -> green -> red
COLORS = [((235, 245, 255), (255, 255, 255), 80), ((250, 250, 255), (210, 225, 255), 235),
          ((60, 140, 255), (170, 215, 255), 240), ((40, 200, 120), (170, 255, 205), 240),
          ((255, 45, 70), (255, 190, 200), 255)]


def color_at(t):
    """t in 0..1; every colour rests for a while and then blends into the next."""
    position = min(max(t, 0), 1) * (len(COLORS) - 1)
    i = min(int(position), len(COLORS) - 2)
    k = min(max((position - i - 0.6) / 0.4, 0), 1)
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
    cx, cy = W / 2, H * 0.86
    d.ellipse([cx - W * 0.27, cy - H * 0.042, cx + W * 0.27, cy + H * 0.042], fill=RING + (70,))
    for scale, alpha, width in ((1, 150, 4), (0.84, 200, 3), (0.68, 245, 2)):
        rx, ry = W * 0.40 * scale, H * 0.068 * scale
        d.ellipse([cx - rx, cy - ry, cx + rx, cy + ry], outline=RING + (alpha,), width=width * S)
    # A soft dark backdrop keeps the marks readable on busy or bright game scenes.
    shade = Image.new('L', (W, H), 0)
    ImageDraw.Draw(shade).ellipse([W * 0.13, H * 0.09, W * 0.87, H * 0.93], fill=165)
    out = Image.new('RGBA', (W, H), (8, 10, 24, 0))
    out.putalpha(shade.filter(ImageFilter.GaussianBlur(15 * S)))
    out.alpha_composite(glow(layer, RING, 9 * S, 1.6))
    out.alpha_composite(layer)
    return out


def frame(kind, base, index):
    if index < TURN:
        t = (index + 1) / TURN
        turn = math.sin((1 - (1 - t) ** 1.6) * 2.5 * math.pi)  # enters edge-on, slows down facing the viewer
        color, burst = color_at(t), 0
    elif index < TURN + HOLD:
        k = (index - TURN) / HOLD
        turn, color, burst = 1, COLORS[-1], math.sin(math.pi * min(k * 1.15, 1))
    else:
        k = (index - TURN - HOLD + 1) / LEAVE
        turn, color, burst = math.cos(k * math.pi / 2), COLORS[-1], 0
    canvas = base.copy()
    beam = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(beam).polygon([(W * 0.30, H * 0.86), (W * 0.70, H * 0.86), (W * 0.60, H * 0.3), (W * 0.40, H * 0.3)], fill=color[1] + (50,))
    canvas.alpha_composite(beam.filter(ImageFilter.GaussianBlur(9 * S)))
    size = int(W * 0.56)
    cy = H * 0.40
    image = draw_mark(kind, size, color).resize((max(2, round(size * abs(turn))), size), Image.LANCZOS)
    layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    layer.alpha_composite(image, ((W - image.width) // 2, round(cy - size / 2)))
    canvas.alpha_composite(glow(layer, (0, 0, 0), 2 * S, 1.6))  # thin dark outline
    canvas.alpha_composite(glow(layer, color[0], 8 * S, 1.2 if index >= TURN else 0.8))
    canvas.alpha_composite(layer)
    if burst > 0.02:
        rays = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        d = ImageDraw.Draw(rays)
        for k in range(9):  # upper side only, so no ray crosses the ring
            a = math.radians(170 + k * 25)
            inner, outer = W * 0.37, W * (0.37 + 0.065 * burst)
            d.line([(W / 2 + inner * math.cos(a), cy + inner * math.sin(a)),
                    (W / 2 + outer * math.cos(a), cy + outer * math.sin(a))], fill=(255, 225, 110, int(240 * burst)), width=4 * S)
        canvas.alpha_composite(rays)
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
            for column, index in enumerate((4, 14, 24, 34, 56, 72)):
                sheet.alpha_composite(done[kind][index], (column * WIDTH, row * HEIGHT))
        sheet.convert('RGB').save(Path(sys.argv[1]) / 'marks_sheet.png')
