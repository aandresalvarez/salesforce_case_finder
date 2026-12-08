"""Install an explicitly selected private delivery without replacing Case Finder."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Literal

from . import channel, package, platforms, preferences


def _selection(*, verify_payload: bool = True) -> tuple[Path, dict] | None:
    file = preferences.data_root() / "active-release.json"
    if not file.exists():
        return None
    value = json.loads(file.read_text())
    root = Path(value["root"])
    read = package.verify if verify_payload else package.read_manifest
    manifest = read(root, value["manifest_sha256"])
    if manifest.get("platform") != platforms.target():
        raise ValueError("The installed beta is for a different operating system.")
    return root, manifest


def selected(*, verify_payload: bool = True) -> Path | None:
    selected_package = _selection(verify_payload=verify_payload)
    return selected_package[0] if selected_package else None


def _digest(file: Path) -> str:
    with file.open("rb") as stream:
        return _legacy_digest(stream)


def _legacy_digest(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def install_archive(archive: Path, *, pin: channel.Pin | None = None,
                    activate: bool = True) -> Path:
    """ZIP comes from the pilot owner, not from the public wheel update channel."""
    with tempfile.TemporaryDirectory(prefix="case360-delivery-") as temporary:
        workspace = Path(temporary).resolve()
        stage = workspace / "unpacked"
        stage.mkdir(mode=0o700)
        if pin:
            local = workspace / "checked.zip"
            channel.stage_archive(archive, local, pin)
            archive = local
        with zipfile.ZipFile(archive) as opened:
            members = opened.infolist()
            if sum(item.file_size for item in members) > 5 * 1024**3:
                raise ValueError("This download exceeds the beta package size limit.")
            for item in members:
                destination = stage / item.filename
                if ("\\" in item.filename or not destination.resolve().is_relative_to(stage)
                        or (item.external_attr >> 16) & 0o170000 == 0o120000):
                    raise ValueError("The download contains an invalid file path.")
            opened.extractall(stage)
        metadata_files = list(stage.glob("*/installer.json"))
        if len(metadata_files) != 1:
            raise ValueError("Choose the original Case Finder Beta pilot ZIP.")
        metadata_file = metadata_files[0]
        metadata = json.loads(metadata_file.read_text())
        if metadata.get("schema") != "case360_wheel_installer/1":
            raise ValueError("This download is not a compatible beta installer.")
        if metadata.get("platform") != platforms.target():
            raise ValueError("Choose the pilot ZIP for your operating system and processor.")
        delivery = metadata_file.parent
        wheel = delivery / metadata["wheel"]
        if wheel.parent != delivery or _digest(wheel) != metadata["wheel_sha256"]:
            raise ValueError("The included Case Finder wheel has changed.")
        resources = delivery / "runtime"
        if not resources.is_dir():
            payload = delivery / "runtime.tar.gz"
            if _digest(payload) != metadata["runtime_archive_sha256"]:
                raise ValueError("The beta download is incomplete or changed.")
            with tarfile.open(payload) as opened:
                opened.extractall(delivery, filter="data")
        manifest = json.loads((resources / "release.json").read_text())
        if pin and (metadata["manifest_sha256"] != pin.manifest
                    or manifest["release_id"] != pin.release
                    or manifest.get("platform") != platforms.target()):
            raise channel.DeliveryError("This package is not approved for this version.")
        platforms.restore_links(resources, manifest.get("links", {}))
        target = package.install(resources, metadata["manifest_sha256"])
        if activate:
            package.activate(target)
        return target


OpenResult = Literal["opened", "focused", "starting", "already_open"]


def _focus_mac_window(root: Path) -> OpenResult | None:
    from AppKit import (
        NSApplicationActivateAllWindows,
        NSApplicationActivationPolicyRegular,
        NSRunningApplication,
    )

    bundle = (root / "Case360Window.app").resolve()
    apps = NSRunningApplication.runningApplicationsWithBundleIdentifier_(
        "org.case360.private-beta.window")
    for app in apps:
        url = app.bundleURL()
        if not url or Path(url.path()).resolve() != bundle or app.isTerminated():
            continue
        if app.activationPolicy() != NSApplicationActivationPolicyRegular:
            continue
        if app.isHidden():
            app.unhide()
        if app.activateWithOptions_(NSApplicationActivateAllWindows):
            return "focused"
        # macOS can refuse focus. The running window still owns the session.
        return "already_open"
    return None


def open_beta(*, confirm: bool = False) -> OpenResult | None:
    if sys.platform != "darwin":
        if os.name == "nt":
            from .window import focus_windows
            target = selected(verify_payload=False)
            if target and (result := focus_windows(target)):
                return result
        return _launch_selected(confirm=confirm)

    import fcntl

    # Look up an existing native window before hashing the private runtime.
    # This also finds windows opened before Case Finder started.
    root = selected(verify_payload=False)
    if root is None:
        return None
    with (preferences.data_root() / "window-launch.lock").open("ab") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _focus_mac_window(root) or "starting"
        focused = _focus_mac_window(root)
        if focused:
            return focused
        # The server inherits the lock through exec. Concurrent clicks (even
        # from another Case Finder) cannot race a window still starting up.
        # Closing the last descriptor on exit releases it, including on crash.
        if confirm:
            return _launch_selected(lock.fileno(), confirm=True)
        return _launch_selected(lock.fileno())


def _launch_selected(lock_fd: int | None = None, *, confirm: bool = False) -> OpenResult | None:
    selected_package = _selection()
    if selected_package is None:
        return None
    root, manifest = selected_package
    data_root = preferences.data_root()
    context_path = data_root / "installations" / manifest["release_id"] / "context.json"
    context = json.loads(context_path.read_text()) if context_path.is_file() else {}
    # All shipped companions can open the local review. Only the pilot package
    # has onboarding, and a configured pilot should reopen its saved work.
    bundled_setup = "pilot-resources/bootstrap.json" in manifest["files"]
    needs_setup = bundled_setup and not context.get("authorization_policy", {}).get("live_enabled")
    if bundled_setup and (root / "pilot-resources/development-history.json").is_file():
        from . import onboarding
        needs_setup |= not onboarding.history_ready(context, onboarding.pilot(root))
    start = "--setup" if needs_setup else "--review"
    log = data_root / "startup.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ)
    for name in ("PYTHONHOME", "PYTHONPATH", "NODE_OPTIONS", "CASE360_RUNTIME_CONTEXT"):
        env.pop(name, None)
    with log.open("ab") as output:
        if os.name == "nt":
            options = {"creationflags": subprocess.DETACHED_PROCESS |
                       subprocess.CREATE_NEW_PROCESS_GROUP}
        else:
            options = {"start_new_session": True,
                       "pass_fds": (lock_fd,) if lock_fd is not None else ()}
        offset = output.tell()
        child = subprocess.Popen(platforms.launch_command(root, start, windowed=True), env=env,
                         stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                         **options)
    if confirm:
        _wait_for_start(child, log, offset)
    return "opened"


def _wait_for_start(child: subprocess.Popen, log: Path, offset: int) -> None:
    """A successful spawn alone cannot commit an upgrade (Gatekeeper, broken SDK)."""
    import time

    deadline = time.monotonic() + 180
    with log.open("rb") as stream:
        stream.seek(offset)
        tail = b""
        while time.monotonic() < deadline:
            if child.poll() is not None:
                break
            tail = (tail + stream.read(65536))[-65536:]
            if b"NiceGUI ready to go on http://127.0.0.1:" in tail:
                return
            time.sleep(0.25)
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=10)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=10)
    raise channel.DeliveryError(
        "Case 360 Beta could not start. Check your device security policy. "
        "Your previous installation and requests are preserved."
    )
