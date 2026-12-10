import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import Stop
from windows_runner import run_guarded


@unittest.skipUnless(os.name == 'nt', 'Windows isolated process runner')
class WindowsRunner(unittest.TestCase):
    def test_output_is_returned_without_browser(self):
        code, output = run_guarded([sys.executable, '-c', 'print("fixture")'], 10)
        self.assertEqual(code, 0)
        self.assertEqual(output.strip(), 'fixture')

    def test_output_memory_is_bounded(self):
        with self.assertRaises(Stop):
            run_guarded([sys.executable, '-c', 'import sys; sys.stdout.write("x"*1000000)'], 10, output_limit=4096)

    def test_timeout_kills_own_descendants(self):
        with tempfile.TemporaryDirectory() as temporary:
            pid_file = Path(temporary) / 'child.pid'
            script = 'import subprocess,sys,time; from pathlib import Path; p=subprocess.Popen([sys.executable,"-c","import time; time.sleep(60)"]); Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)'
            with self.assertRaises(Stop):
                run_guarded([sys.executable, '-c', script, str(pid_file)], 1)
            pid = int(pid_file.read_text())
            kernel = ctypes.WinDLL('kernel32', use_last_error=True)
            kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
            kernel.OpenProcess.restype = wintypes.HANDLE
            kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
            kernel.CloseHandle.argtypes = [wintypes.HANDLE]
            handle = kernel.OpenProcess(0x1000, False, pid)
            if handle:
                try:
                    exit_code = wintypes.DWORD()
                    self.assertTrue(kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)))
                    self.assertNotEqual(exit_code.value, 259)
                finally:
                    kernel.CloseHandle(handle)


if __name__ == '__main__':
    unittest.main()


class KeepChromeVisibleTests(unittest.TestCase):
    def test_disabled_does_nothing(self):
        import windows_runner
        with patch.object(windows_runner, 'raise_chrome_window') as raise_window:
            with windows_runner.keep_chrome_visible(False):
                pass
        raise_window.assert_not_called()

    def test_enabled_raises_and_stops(self):
        import windows_runner
        with patch.object(windows_runner, 'raise_chrome_window') as raise_window:
            with windows_runner.keep_chrome_visible(True, interval=0.01):
                time.sleep(0.05)
            count = raise_window.call_count
            time.sleep(0.05)
        self.assertGreaterEqual(count, 1)
        self.assertEqual(raise_window.call_count, count)
