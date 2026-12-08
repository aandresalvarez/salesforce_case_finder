"""Focus only a native window belonging to the selected, installed runtime."""
from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path

from .preferences import data_root


def focus_windows(root: Path) -> str | None:
    from ctypes import wintypes as w

    from ..windows_update import image, running

    user = ctypes.WinDLL("user32", use_last_error=True)
    callback = ctypes.WINFUNCTYPE(w.BOOL, w.HWND, w.LPARAM)
    user.EnumWindows.argtypes = (callback, w.LPARAM)
    user.GetWindowThreadProcessId.argtypes = (w.HWND, ctypes.POINTER(w.DWORD))
    for fn in (user.IsWindowVisible, user.IsIconic, user.SetForegroundWindow):
        fn.argtypes = [w.HWND]
    user.ShowWindow.argtypes = [w.HWND, ctypes.c_int]
    result = None

    @callback
    def visit(hwnd, _):
        nonlocal result
        if user.IsWindowVisible(hwnd):
            pid = w.DWORD()
            user.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
            executable = image(pid.value)
            if executable and executable.parent == root / "python" and (
                executable.name.lower() in {"pythonw.exe", "python.exe"}
            ):
                if user.IsIconic(hwnd):
                    user.ShowWindow(hwnd, 9)  # SW_RESTORE
                result = "focused" if user.SetForegroundWindow(hwnd) else "already_open"
                return False
        return True

    user.EnumWindows(visit, 0)
    if result is None and running(root / "python"):
        return "starting"
    return result


def existing(root: Path) -> str | None:
    if os.name == "nt":
        return focus_windows(root)
    if sys.platform == "darwin":
        import fcntl

        from .delivery import _focus_mac_window
        focused = _focus_mac_window(root)
        if focused:
            return focused
        with (data_root() / "window-launch.lock").open("ab") as handle:
            try:
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return "starting"
    return None
