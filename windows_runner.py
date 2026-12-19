from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import subprocess
import threading
import time
from contextlib import contextmanager

from core import Stop


def run_guarded(command, timeout, output_limit=4 * 1024 * 1024, env=None, cwd=None):
    if os.name != 'nt':
        raise Stop('The guarded browser runner requires Windows.')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    SIZE = ctypes.c_size_t

    class BasicLimits(ctypes.Structure):
        _fields_ = [('process_time', ctypes.c_int64), ('job_time', ctypes.c_int64),
                    ('flags', wintypes.DWORD), ('min_working', SIZE), ('max_working', SIZE),
                    ('active_processes', wintypes.DWORD), ('affinity', SIZE),
                    ('priority', wintypes.DWORD), ('scheduling', wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(k, ctypes.c_uint64) for k in ('read_ops', 'write_ops', 'other_ops', 'read_bytes', 'write_bytes', 'other_bytes')]

    class ExtendedLimits(ctypes.Structure):
        _fields_ = [('basic', BasicLimits), ('io', IO), ('process_memory', SIZE), ('job_memory', SIZE),
                    ('peak_process_memory', SIZE), ('peak_job_memory', SIZE)]

    class ThreadEntry(ctypes.Structure):
        _fields_ = [('size', wintypes.DWORD), ('usage', wintypes.DWORD), ('thread_id', wintypes.DWORD),
                    ('process_id', wintypes.DWORD), ('base_priority', wintypes.LONG),
                    ('delta_priority', wintypes.LONG), ('flags', wintypes.DWORD)]

    signatures = {
        'CreateJobObjectW': ([ctypes.c_void_p, wintypes.LPCWSTR], wintypes.HANDLE),
        'SetInformationJobObject': ([wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD], wintypes.BOOL),
        'AssignProcessToJobObject': ([wintypes.HANDLE, wintypes.HANDLE], wintypes.BOOL),
        'CloseHandle': ([wintypes.HANDLE], wintypes.BOOL),
        'CreateToolhelp32Snapshot': ([wintypes.DWORD, wintypes.DWORD], wintypes.HANDLE),
        'Thread32First': ([wintypes.HANDLE, ctypes.POINTER(ThreadEntry)], wintypes.BOOL),
        'Thread32Next': ([wintypes.HANDLE, ctypes.POINTER(ThreadEntry)], wintypes.BOOL),
        'OpenThread': ([wintypes.DWORD, wintypes.BOOL, wintypes.DWORD], wintypes.HANDLE),
        'ResumeThread': ([wintypes.HANDLE], wintypes.DWORD),
    }
    for name, (args, restype) in signatures.items():
        function = getattr(kernel, name)
        function.argtypes, function.restype = args, restype
    job = kernel.CreateJobObjectW(None, None)
    if not job:
        raise Stop('Cannot create the isolated runner process group.')
    process = None
    buffers = [bytearray(), bytearray()]
    overflow = threading.Event()
    threads = []
    try:
        limits = ExtendedLimits()
        limits.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            raise Stop('Cannot enforce runner process cleanup.')
        # The primary thread starts suspended. No CLI or child code can run before assignment.
        process = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=0x08000000 | 0x00000004, env=env, cwd=cwd)
        if not kernel.AssignProcessToJobObject(job, wintypes.HANDLE(int(process._handle))):
            raise Stop('Runner process isolation failed; nothing was started.')
        snapshot = kernel.CreateToolhelp32Snapshot(4, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if not snapshot or snapshot == invalid_handle:
            raise Stop('Cannot inspect the suspended runner thread.')
        try:
            entry = ThreadEntry()
            entry.size = ctypes.sizeof(entry)
            found = kernel.Thread32First(snapshot, ctypes.byref(entry))
            thread_id = None
            while found:
                if entry.process_id == process.pid:
                    thread_id = entry.thread_id
                    break
                found = kernel.Thread32Next(snapshot, ctypes.byref(entry))
            if thread_id is None:
                raise Stop('Cannot find the suspended runner thread.')
            thread = kernel.OpenThread(2, False, thread_id)
            if not thread:
                raise Stop('Cannot resume the isolated runner.')
            try:
                if kernel.ResumeThread(thread) == 0xFFFFFFFF:
                    raise Stop('Cannot resume the isolated runner.')
            finally:
                kernel.CloseHandle(thread)
        finally:
            kernel.CloseHandle(snapshot)

        def drain(pipe, destination, limit):
            try:
                while block := pipe.read(4096):
                    available = max(0, limit - len(destination))
                    destination.extend(block[:available])
                    if len(block) > available:
                        overflow.set()
            finally:
                pipe.close()

        for pipe, dest, limit in ((process.stdout, buffers[0], output_limit), (process.stderr, buffers[1], 65536)):
            worker = threading.Thread(target=drain, args=(pipe, dest, limit), daemon=True)
            threads.append(worker)
            worker.start()
        deadline = time.monotonic() + timeout
        while process.poll() is None:
            if overflow.wait(0.05):
                raise Stop('Runner output limit reached; outcome unknown, no automatic resend.')
            if time.monotonic() >= deadline:
                raise Stop('Runner timed out and its process group was stopped; check the account before any further attempt.')
        if overflow.is_set():
            raise Stop('Runner output limit reached; outcome unknown, no automatic resend.')
        returncode = process.returncode
    except OSError:
        raise Stop('The isolated browser runner could not be started.') from None
    finally:
        # This affects only this runner and its descendants. Existing Chrome is outside the job.
        kernel.CloseHandle(job)
        if process:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait(timeout=5)
            for worker in threads:
                worker.join(timeout=5)
            if not threads:
                process.stdout.close()
                process.stderr.close()
    if overflow.is_set():
        raise Stop('Runner output limit reached; outcome unknown, no automatic resend.')
    return returncode, buffers[0].decode('utf-8', errors='replace')


def raise_chrome_window(window_handle=None):
    """Raise only an explicitly identified Chrome window; never discover/select one."""
    if type(window_handle) is not int or window_handle <= 0:
        return False
    user32 = ctypes.WinDLL('user32', use_last_error=True)
    signatures = {
        'IsWindowVisible': ([wintypes.HWND], wintypes.BOOL),
        'IsIconic': ([wintypes.HWND], wintypes.BOOL),
        'GetClassNameW': ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        'GetWindowTextW': ([wintypes.HWND, wintypes.LPWSTR, ctypes.c_int], ctypes.c_int),
        'SetWindowPos': ([wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                          ctypes.c_int, ctypes.c_int, wintypes.UINT], wintypes.BOOL),
    }
    for name, (args, result) in signatures.items():
        function = getattr(user32, name)
        function.argtypes, function.restype = args, result
    hwnd = wintypes.HWND(window_handle)
    if not user32.IsWindowVisible(hwnd) or user32.IsIconic(hwnd):
        return False  # The user must keep the connected window open and unminimized.
    cls, title = ctypes.create_unicode_buffer(64), ctypes.create_unicode_buffer(512)
    if not user32.GetClassNameW(hwnd, cls, 64) or not user32.GetWindowTextW(hwnd, title, 512):
        return False
    if cls.value != 'Chrome_WidgetWin_1' or not title.value.endswith(' - Google Chrome'):
        return False
    # HWND_TOP changes z-order without persisting topmost status or activating the window.
    flags = 0x0001 | 0x0002 | 0x0010  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
    return bool(user32.SetWindowPos(hwnd, wintypes.HWND(0), 0, 0, 0, 0, flags))


@contextmanager
def keep_chrome_visible(enabled, interval=8, *, window_handle=None):
    if not enabled or os.name != 'nt' or type(window_handle) is not int or window_handle <= 0:
        yield
        return
    stop = threading.Event()

    def loop():
        while True:
            try:
                if not raise_chrome_window(window_handle):
                    return
            except Exception:
                pass
            if stop.wait(interval):
                return

    thread = threading.Thread(target=loop, daemon=True)
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=interval + 1)
