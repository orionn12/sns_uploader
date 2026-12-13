"""Put the rotating like/comment/... marks on a copy of a video before it is drafted (設計書 9.4-8).

The original file is never changed. The copy is what gets drafted, so the normal SHA-256
approval covers exactly the video that is posted. Standard library + ffmpeg only.
"""
from __future__ import annotations

import os
from pathlib import Path
import re
import shutil
import subprocess
import uuid

from core import Stop, data_dir, inspect_asset, sha256

ASSETS = Path(__file__).resolve().parent / 'assets'
# Order of appearance, 2.5 seconds each (user decision 2026-12-12).
MARKS = {
    'youtube': ('heart', 'comment', 'save', 'follow'),  # Shorts show a heart and a save button (user, 2026-12-13)
    'tiktok': ('heart', 'comment', 'save', 'follow'),
    'instagram': ('heart', 'comment', 'save', 'follow'),
}


def media_tool(name):
    found = shutil.which(name)
    if not found and os.name == 'nt':
        portable = data_dir() / 'tools' / (name + '.exe')
        found = str(portable) if portable.is_file() else None
    if not found:
        raise Stop(f'{name} is required; run setup_media.py first.')
    return found


def placement(width, height, platform):
    """Overlay width, x and y: small, top right, just below the apps' search/tab bar.

    The top 22% of the overlay is room for the "selected" effect, so on 1080x1920 the mark itself
    starts at about 150 px (TikTok, YouTube) or 215 px (Instagram, whose top bar is taller).
    """
    size = round(min(width, height) * 0.22 / 2) * 2
    top = (0.08 if platform == 'instagram' else 0.047) if height > width * 1.2 else 0.02
    return size, width - size - round(width * 0.01), round(height * top)


def write_cover(src, cover, duration):
    """A still from the original, so the cover picture has no marks although the video shows them from the start."""
    done = subprocess.run([media_tool('ffmpeg'), '-v', 'error', '-nostdin', '-n', '-ss', f'{min(2.0, duration * 0.25):.2f}', '-i', str(src),
                           '-frames:v', '1', '-q:v', '2', str(cover)], capture_output=True, timeout=120, creationflags=0x08000000 if os.name == 'nt' else 0)
    if done.returncode or not cover.is_file():
        raise Stop('The cover picture could not be made; the original is unchanged.')


def decorate(asset, platform, output=None, *, timeout=1800):
    if platform not in MARKS:
        raise Stop('Marks are only used for YouTube, TikTok and Instagram.')
    source = inspect_asset(asset, platform)
    marks = ASSETS / f'marks_{platform}.webm'
    if not marks.is_file():
        raise Stop('The marks overlay is missing; run overlay_art.py.')
    src = Path(source['asset'])
    if output is None:
        # Never next to the original: that may be a folder that is published as a web site.
        stem = re.sub(r'[^\w-]+', '_', src.stem)[:60]
        target = data_dir() / 'decorated' / f"{stem}_{source['asset_sha256'][:8]}_{platform}.mp4"
        target.parent.mkdir(parents=True, exist_ok=True)
    else:
        target = Path(output)
        if not target.is_absolute() or target.suffix.lower() != '.mp4' or not target.parent.is_dir():
            raise Stop('The output must be an absolute .mp4 path in an existing folder.')
    cover = target.with_name(target.stem + '_cover.jpg')
    if target.exists() or cover.exists():
        raise Stop('The output file already exists; nothing was overwritten.')
    size, x, y = placement(source['media']['width'], source['media']['height'], platform)
    part = target.with_name(f'.{uuid.uuid4().hex}.part.mp4')
    command = [media_tool('ffmpeg'), '-v', 'error', '-nostdin', '-n', '-i', str(src),
               # The native VP9 decoder drops the alpha channel, libvpx keeps it.
               '-stream_loop', '-1', '-c:v', 'libvpx-vp9', '-i', str(marks),
               '-filter_complex', f'[1:v]scale={size}:-2[m];[0:v][m]overlay={x}:{y}:shortest=1,format=yuv420p[v]',
               '-map', '[v]', '-map', '0:a?', '-c:v', 'libx264', '-preset', 'medium', '-crf', '18',
               '-c:a', 'copy', '-movflags', '+faststart', str(part)]
    try:
        try:
            done = subprocess.run(command, capture_output=True, timeout=timeout, creationflags=0x08000000 if os.name == 'nt' else 0)
        except subprocess.TimeoutExpired:
            raise Stop('Adding the marks took too long; the original is unchanged.') from None
        if done.returncode:
            raise Stop('Adding the marks failed; the original is unchanged.')
        result = inspect_asset(str(part), platform)
        before, after = source['media'], result['media']
        if abs(before['duration'] - after['duration']) > 0.25 or any(before[k] != after[k] for k in ('width', 'height', 'audio')):
            raise Stop('The decorated video does not match the original length, size or audio.')
        if sha256(src) != source['asset_sha256']:
            raise Stop('The original changed while the marks were being added.')
        write_cover(src, cover, before['duration'])
        part.rename(target)  # fails on Windows if another run created it meanwhile
    finally:
        part.unlink(missing_ok=True)
    return {'status': 'decorated', 'platform': platform, 'asset': str(target), 'asset_sha256': result['asset_sha256'],
            'asset_bytes': result['asset_bytes'], 'source_sha256': source['asset_sha256'], 'marks': list(MARKS[platform]), 'cover': str(cover)}
