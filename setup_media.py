from pathlib import Path
import hashlib
import re
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed

from core import data_dir, lock, Stop


def install():
    base = 'https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip'
    root = data_dir() / 'tools'
    root.mkdir(exist_ok=True)
    with lock(root / 'install.lock'):
        checksum = urllib.request.urlopen(base + '.sha256', timeout=60).read(4096).decode().strip()
        match = re.search(r'\b[0-9a-fA-F]{64}\b', checksum)
        if not match:
            raise Stop('Publisher checksum is unavailable.')
        archive = root / 'ffmpeg-download.zip'
        try:
            with urllib.request.urlopen(urllib.request.Request(base, method='HEAD'), timeout=30) as response:
                length = int(response.headers['Content-Length'])
            if not 1_000_000 <= length <= 300_000_000:
                raise Stop('Unexpected archive size.')
            size = 4 * 1024 * 1024
            def segment(start):
                end = min(start + size, length) - 1
                request = urllib.request.Request(base, headers={'Range': f'bytes={start}-{end}'})
                for attempt in range(3):
                    try:
                        with urllib.request.urlopen(request, timeout=30) as response:
                            if response.status != 206:
                                raise Stop('Server did not accept bounded range download.')
                            chunk = response.read(end - start + 2)
                            if len(chunk) != end - start + 1:
                                raise Stop('Archive segment size mismatch.')
                        return start, chunk
                    except (OSError, TimeoutError):
                        if attempt == 2:
                            raise
            with archive.open('wb') as f, ThreadPoolExecutor(max_workers=8) as pool:
                f.truncate(length)
                futures = [pool.submit(segment, start) for start in range(0, length, size)]
                completed = 0
                for future in as_completed(futures):
                    start, chunk = future.result()
                    f.seek(start)
                    f.write(chunk)
                    completed += len(chunk)
                    print(f'Downloaded {completed}/{length} verified-range bytes', flush=True)
            with archive.open('rb') as f:
                actual = hashlib.file_digest(f, 'sha256').hexdigest()
            if actual != match.group().lower():
                raise Stop('FFmpeg archive checksum mismatch.')
            with zipfile.ZipFile(archive) as z:
                for name in ('ffprobe.exe', 'ffmpeg.exe'):
                    matches = [x for x in z.namelist() if x.endswith('/bin/' + name)]
                    if len(matches) != 1:
                        raise Stop('Unexpected FFmpeg package structure.')
                    (root / name).write_bytes(z.read(matches[0]))
            print('Installed ffprobe/ffmpeg in local application data; publisher SHA256 matched: ' + actual)
        finally:
            archive.unlink(missing_ok=True)


if __name__ == '__main__':
    install()
