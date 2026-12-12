import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import overlay
import uploader
from core import Stop, sha256


class PlacementTests(unittest.TestCase):
    def test_marks_stay_inside_and_above_the_button_column(self):
        for platform in overlay.MARKS:
            for width, height in ((1080, 1920), (720, 1280), (1080, 1080), (1080, 1350), (1920, 1080)):
                size, x, y = overlay.placement(width, height, platform)
                self.assertEqual(size % 2, 0)
                self.assertGreater(x, width / 2)
                self.assertLessEqual(x + size, width)
                self.assertLess(y + size * 1.15, height / 2)
            size, _, y = overlay.placement(1080, 1920, platform)
            self.assertGreaterEqual(y + size * 1.15 * 0.22, 210 if platform == 'instagram' else 145)

    def test_marks_wait_until_after_the_cover_frames(self):
        for duration in (8, 15, 36.9, 58):
            self.assertGreater(overlay.start_time(duration), duration * 0.16)
            self.assertLess(overlay.start_time(duration), duration * 0.3)
        self.assertEqual(overlay.start_time(600), 10)
        self.assertEqual(overlay.start_time(2), 0.5)

    def test_every_platform_has_four_marks_and_an_asset(self):
        self.assertEqual(set(overlay.MARKS), {'youtube', 'tiktok', 'instagram'})
        for platform, marks in overlay.MARKS.items():
            self.assertEqual(len(set(marks)), 4)
            self.assertTrue((overlay.ASSETS / f'marks_{platform}.webm').is_file())

    def test_other_platforms_are_refused(self):
        for platform in ('reddit', 'x'):
            with self.assertRaises(Stop):
                overlay.decorate('C:/none.mp4', platform)


class DecorateTests(unittest.TestCase):
    def setUp(self):
        try:
            self.ffmpeg = overlay.media_tool('ffmpeg')
            overlay.media_tool('ffprobe')
        except Stop:
            self.skipTest('ffmpeg is not installed')
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name).resolve()

    def video(self, name='in.mp4', audio=True, size='180x320'):
        path = self.dir / name
        command = [self.ffmpeg, '-v', 'error', '-f', 'lavfi', '-i', f'color=c=gray:s={size}:r=30:d=2']
        if audio:
            command += ['-f', 'lavfi', '-i', 'sine=d=2', '-c:a', 'aac']
        subprocess.run(command + ['-c:v', 'libx264', '-pix_fmt', 'yuv420p', str(path)], check=True)
        return path

    def pixels(self, path, at='1.7'):
        raw = subprocess.run([self.ffmpeg, '-v', 'error', '-ss', at, '-i', str(path), '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'gray', '-'],
                             check=True, capture_output=True).stdout
        self.assertEqual(len(raw), 180 * 320)
        return raw

    def test_copy_has_marks_only_in_the_top_right_and_original_is_untouched(self):
        for audio in (True, False):
            with self.subTest(audio=audio):
                source = self.video(f'in{audio}.mp4', audio)
                before = sha256(source)
                out = self.dir / f'out{audio}.mp4'
                result = uploader.main(['decorate', '--platform', 'youtube', '--asset', str(source), '--output', str(out)])
                self.assertEqual(result['asset_sha256'], sha256(out))
                self.assertEqual(sha256(source), before)
                self.assertNotEqual(result['asset_sha256'], before)
                a, b = self.pixels(source, '0.3'), self.pixels(out, '0.3')
                self.assertLess(max(abs(p - q) for p, q in zip(a, b)), 6)  # nothing on the cover frames
                a, b = self.pixels(source), self.pixels(out)
                size, x, y = overlay.placement(180, 320, 'youtube')
                changed = [(i % 180, i // 180) for i in range(len(a)) if abs(a[i] - b[i]) > 25]
                self.assertGreater(len(changed), 100)
                # A corner of the overlay box is transparent: an opaque box would mean the alpha was lost.
                self.assertTrue(all(x - 2 <= px <= x + size + 2 and y - 2 <= py <= y + size * 1.2 + 2 for px, py in changed))
                self.assertLess(len(changed), size * size * 1.15 * 0.95)
                self.assertFalse(list(self.dir.glob('*.part.mp4')))

    def test_existing_output_is_never_overwritten(self):
        source = self.video()
        out = self.dir / 'out.mp4'
        out.write_bytes(b'keep')
        with self.assertRaises(Stop):
            overlay.decorate(str(source), 'tiktok', str(out))
        self.assertEqual(out.read_bytes(), b'keep')

    def test_default_output_goes_to_app_data_not_next_to_the_original(self):
        source = self.video('my video.mp4')
        with patch.object(overlay, 'data_dir', return_value=self.dir / 'data'), patch.object(overlay, 'media_tool', return_value=self.ffmpeg):
            result = overlay.decorate(str(source), 'instagram')
        self.assertEqual(Path(result['asset']).parent, self.dir / 'data' / 'decorated')

    def test_failed_encoding_leaves_nothing_behind(self):
        source = self.video()
        failed = subprocess.CompletedProcess([], 1, b'', b'')
        real = subprocess.run
        with patch.object(overlay.subprocess, 'run', side_effect=lambda c, **k: failed if '-filter_complex' in c else real(c, **k)):
            with self.assertRaises(Stop):
                overlay.decorate(str(source), 'tiktok', str(self.dir / 'out.mp4'))
        self.assertEqual([p.name for p in self.dir.iterdir()], ['in.mp4'])


if __name__ == '__main__':
    unittest.main()
