"""External stdlib-only updater. Its interpreter and code survive replacing the uv tool."""
from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def image(pid: int) -> Path | None:
    from ctypes import wintypes as w

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = w.HANDLE
    kernel.OpenProcess.argtypes = [w.DWORD, w.BOOL, w.DWORD]
    kernel.CloseHandle.argtypes = [w.HANDLE]
    kernel.QueryFullProcessImageNameW.argtypes = [
        w.HANDLE, w.DWORD, w.LPWSTR, ctypes.POINTER(w.DWORD)
    ]
    handle = kernel.OpenProcess(0x1000, False, pid)
    if not handle:
        return None
    try:
        size = w.DWORD(32768)
        name = ctypes.create_unicode_buffer(size.value)
        if kernel.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size)):
            return Path(name.value)
        return None
    finally:
        kernel.CloseHandle(handle)


def running(directory: Path, entry: Path | None = None, parent: int = 0) -> bool:
    """Wait for the CLI, uv wrapper and desktop processes, never kill a process."""
    from ctypes import wintypes as w

    api = ctypes.WinDLL("psapi", use_last_error=True)
    count = w.DWORD()
    n = 1024
    while True:
        ids = (w.DWORD * n)()
        if not api.EnumProcesses(ids, ctypes.sizeof(ids), ctypes.byref(count)):
            raise ctypes.WinError(ctypes.get_last_error())
        if count.value < ctypes.sizeof(ids):
            break
        n *= 2
    for pid in ids[:count.value // ctypes.sizeof(w.DWORD)]:
        if not pid or pid == os.getpid():
            continue
        if pid == parent:
            return True
        path = image(pid)
        if path and (path == entry or path.is_relative_to(directory)):
            return True
    return False


def _replace(uv: str, target: Path, entry: Path, python: str, wanted: str) -> None:
    if not (target / "uv-receipt.toml").is_file() or not entry.is_file():
        raise OSError("This is not a uv tool installation.")
    # Keep a full local backup until the replacement starts successfully.
    with tempfile.TemporaryDirectory(dir=target.parent, prefix=".casefinder-") as tmp:
        saved = Path(tmp)
        shutil.copytree(target, saved / "env", symlinks=True)
        shutil.copy2(entry, saved / "launcher")
        try:
            subprocess.run([uv, "tool", "install", "--force", "--python", python, wanted],
                           check=True, timeout=600)
            subprocess.run([str(entry), "--version"], check=True, timeout=30)
        except (OSError, subprocess.SubprocessError):
            shutil.copytree(saved / "env", target, dirs_exist_ok=True, symlinks=True)
            shutil.copy2(saved / "launcher", entry)
            raise


def _run(parent: int, uv: str, target: Path, entry: Path, python: str, wanted: str,
         status: Path) -> None:
    import msvcrt

    def progress(message: str) -> None:
        temp = status.with_suffix(".tmp")
        temp.write_text(message, encoding="utf-8")
        os.replace(temp, status)
        if sys.stdout is not None:
            print(message, flush=True)

    with status.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        progress("Waiting for Case Finder to close. Please close its windows.")
        try:
            deadline = time.monotonic() + 900
            while running(target, entry, parent):
                if time.monotonic() >= deadline:
                    raise TimeoutError
                time.sleep(0.5)
            progress("Installing Case Finder...")
            _replace(uv, target, entry, python, wanted)
        except (OSError, subprocess.SubprocessError):
            progress("Update failed. Close Case Finder and run casefinder --update again.")
            time.sleep(10)
            raise
        progress("Updated. You can open Case Finder.")
        time.sleep(4)


def schedule(uv: str, python: str, wanted: str) -> Path | None:
    """Run outside the tool environment. No shell and no downloaded helper code."""
    if sys.platform != "win32":
        return None
    base = Path(sys._base_executable).resolve()
    folder = Path(sys.prefix).resolve()
    entry = Path(sys.argv[0]).resolve()
    if entry.name.lower() == "casefinder":
        entry = entry.with_suffix(".exe")
    if (not base.is_file() or base.is_relative_to(folder) or not entry.is_file()
            or entry.name.lower() != "casefinder.exe"
            or not (folder / "uv-receipt.toml").is_file() or folder.name != "casefinder"):
        return None
    # The detached process must only replace the environment it is running from.
    for flag, expected in (([], folder.parent), (["--bin"], entry.parent)):
        result = subprocess.run([uv, "tool", "dir", *flag], check=True, timeout=10,
                                capture_output=True, encoding="utf-8")
        if Path(result.stdout.strip()).resolve() != expected:
            return None
    state = Path(os.environ["LOCALAPPDATA"]) / "CaseFinder"
    state.mkdir(parents=True, exist_ok=True)
    status = state / "update-status.txt"
    args = [str(os.getpid()), uv, str(folder), str(entry), python, wanted, str(status)]
    src = Path(__file__).read_text(encoding="utf-8")
    # Only the CLI's captured arguments are data. Never concatenate them into Python.
    subprocess.Popen([str(base), "-I", "-S", "-c", src, *args], cwd=state,
                     creationflags=subprocess.CREATE_NEW_CONSOLE, close_fds=True)
    return status


if __name__ == "__main__":
    parent, uv, target, entry, python, wanted, state = sys.argv[1:]
    _run(int(parent), uv, Path(target), Path(entry), python, wanted, Path(state))
