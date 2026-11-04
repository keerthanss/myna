"""The windows a user can pick to record one app's audio from.

Audio belongs to processes, not windows, so a window here is just a friendly way
to find a process id. Recording follows the whole process tree: a browser's
window belongs to its main process while its sound comes from a child "audio
service" process, and the tree includes both.

Windows Store apps are hosted by ApplicationFrameHost.exe, which plays no sound
itself; for those, the process that owns the app's inner window is used instead.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppWindow:
    hwnd: int
    title: str
    pid: int
    exe: str            # file name, e.g. "chrome.exe"

    @property
    def app_name(self) -> str:
        """A short name for file names: 'chrome', 'Teams', 'Spotify'."""
        stem = Path(self.exe).stem if self.exe else ""
        return stem or "App"

    @property
    def label(self) -> str:
        title = self.title if len(self.title) <= 70 else self.title[:67] + "…"
        return f"{title}  —  {self.exe}" if self.exe else title


if sys.platform == "win32":
    import ctypes
    from ctypes import WINFUNCTYPE, byref, create_unicode_buffer
    from ctypes.wintypes import BOOL, DWORD, HANDLE, HWND, LPARAM, LPWSTR

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    try:
        _dwmapi = ctypes.WinDLL("dwmapi")
    except OSError:
        _dwmapi = None

    _ENUM_PROC = WINFUNCTYPE(BOOL, HWND, LPARAM)

    _user32.EnumWindows.argtypes = [_ENUM_PROC, LPARAM]
    _user32.EnumChildWindows.argtypes = [HWND, _ENUM_PROC, LPARAM]
    _user32.IsWindowVisible.argtypes = [HWND]
    _user32.GetWindow.argtypes = [HWND, ctypes.c_uint]
    _user32.GetWindow.restype = HWND
    _user32.GetWindowLongW.argtypes = [HWND, ctypes.c_int]
    _user32.GetWindowLongW.restype = ctypes.c_long
    _user32.GetWindowTextLengthW.argtypes = [HWND]
    _user32.GetWindowTextW.argtypes = [HWND, LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.argtypes = [HWND, LPWSTR, ctypes.c_int]
    _user32.GetWindowThreadProcessId.argtypes = [HWND, ctypes.POINTER(DWORD)]
    _user32.GetWindowThreadProcessId.restype = DWORD

    _kernel32.OpenProcess.argtypes = [DWORD, BOOL, DWORD]
    _kernel32.OpenProcess.restype = HANDLE
    _kernel32.CloseHandle.argtypes = [HANDLE]
    _kernel32.QueryFullProcessImageNameW.argtypes = [
        HANDLE, DWORD, LPWSTR, ctypes.POINTER(DWORD)
    ]
    _kernel32.WaitForSingleObject.argtypes = [HANDLE, DWORD]
    _kernel32.WaitForSingleObject.restype = DWORD

    _GW_OWNER = 4
    _GWL_EXSTYLE = -20
    _WS_EX_TOOLWINDOW = 0x00000080
    _DWMWA_CLOAKED = 14
    _PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
    _SYNCHRONIZE = 0x00100000
    _WAIT_TIMEOUT = 0x102

    def _window_pid(hwnd) -> int:
        pid = DWORD()
        _user32.GetWindowThreadProcessId(hwnd, byref(pid))
        return pid.value

    def _window_text(hwnd) -> str:
        length = _user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buffer = create_unicode_buffer(length + 1)
        _user32.GetWindowTextW(hwnd, buffer, length + 1)
        return buffer.value

    def _class_name(hwnd) -> str:
        buffer = create_unicode_buffer(256)
        _user32.GetClassNameW(hwnd, buffer, 256)
        return buffer.value

    def _is_cloaked(hwnd) -> bool:
        """Hidden by the shell: other virtual desktops, suspended Store apps."""
        if _dwmapi is None:
            return False
        cloaked = DWORD()
        result = _dwmapi.DwmGetWindowAttribute(
            HWND(hwnd), DWORD(_DWMWA_CLOAKED), byref(cloaked), ctypes.sizeof(cloaked)
        )
        return result == 0 and cloaked.value != 0

    def process_exe(pid: int) -> str:
        handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return ""
        try:
            size = DWORD(1024)
            buffer = create_unicode_buffer(size.value)
            if _kernel32.QueryFullProcessImageNameW(handle, 0, buffer, byref(size)):
                return Path(buffer.value).name
            return ""
        finally:
            _kernel32.CloseHandle(handle)

    def _store_app_pid(frame_hwnd, host_pid: int) -> int:
        """The real process behind an ApplicationFrameHost window."""
        found: list[int] = []

        def visit(child, _):
            pid = _window_pid(child)
            if pid and pid != host_pid:
                found.append(pid)
                return False
            return True

        _user32.EnumChildWindows(frame_hwnd, _ENUM_PROC(visit), 0)
        return found[0] if found else host_pid

    def list_app_windows() -> list[AppWindow]:
        """Visible top-level windows, most recently used first."""
        own_pid = os.getpid()
        windows: list[AppWindow] = []

        def visit(hwnd, _):
            try:
                if not _user32.IsWindowVisible(hwnd):
                    return True
                if _user32.GetWindow(hwnd, _GW_OWNER):
                    return True
                if _user32.GetWindowLongW(hwnd, _GWL_EXSTYLE) & _WS_EX_TOOLWINDOW:
                    return True
                if _is_cloaked(hwnd) or _class_name(hwnd) == "Progman":
                    return True
                title = _window_text(hwnd).strip()
                if not title:
                    return True
                pid = _window_pid(hwnd)
                if not pid or pid == own_pid:
                    return True
                exe = process_exe(pid)
                if exe.lower() == "applicationframehost.exe":
                    pid = _store_app_pid(hwnd, pid)
                    exe = process_exe(pid) or exe
                windows.append(AppWindow(int(hwnd), title, pid, exe))
            except OSError:
                pass  # a window that closed while we looked at it
            return True

        _user32.EnumWindows(_ENUM_PROC(visit), 0)
        return windows

    class ProcessWatch:
        """Cheap check for whether a process has exited."""

        def __init__(self, pid: int) -> None:
            self._handle = _kernel32.OpenProcess(
                _SYNCHRONIZE | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
            )

        def alive(self) -> bool:
            if not self._handle:
                return True  # cannot tell; assume it is
            return _kernel32.WaitForSingleObject(self._handle, 0) == _WAIT_TIMEOUT

        def close(self) -> None:
            if self._handle:
                _kernel32.CloseHandle(self._handle)
                self._handle = None

else:  # pragma: no cover - the app only runs on Windows

    def process_exe(pid: int) -> str:
        return ""

    def list_app_windows() -> list[AppWindow]:
        return []

    class ProcessWatch:
        def __init__(self, pid: int) -> None:
            pass

        def alive(self) -> bool:
            return True

        def close(self) -> None:
            pass
