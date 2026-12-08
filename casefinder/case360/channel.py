"""Public compatibility pins. The authorized wheel, never the storage service, selects bytes."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import requests

from . import preferences, terminal

# Set by the release owner only after the location is approved. No URL overrides,
# service credentials or clinical content belong in this wheel.
STORE = ""
# Pilot recipients save the approved ZIP intact. Never scan other downloads or
# infer a version from filenames. The independent digests below decide trust.
HANDOFF = {
    "darwin-arm64": "Case360-Mac-rc24.zip",
    "windows-x64": "Case360-Windows-rc24.zip",
}
Progress = Callable[[str], None]


class DeliveryError(RuntimeError):
    """Messages are safe for display. Never render URLs, tokens or provider errors."""


@dataclass(frozen=True)
class Pin:
    release: str
    manifest: str
    archive: str
    size: int


PINS = {
    "darwin-arm64": Pin(
        "pilot-rc24-8ccbe21ce6-20eebc65d5",
        "72d1982d379fc5a33cfd903579b7ae9bdfea490a2852d7860f9ce1cac86d6caf",
        "bfcded9d6302b3a20778012ff780b4105775929f8bea5db16dcc90b0818ae4a8",
        223347307,
    ),
    "windows-x64": Pin(
        "0.1.0-rc.24-8ccbe21ce6-20eebc65d5",
        "8a1f9ed72f4e3c691bc3464d641bc74d1c758eaac4211ff301ca4d9c9e2c116d",
        "0d85e717ef2f9c8ebc57c1531daff444d90d43aca350a1b493a9d28897427292",
        241338145,
    ),
}


def url(pin: Pin) -> str:
    if not STORE:
        raise DeliveryError("This pilot uses the private ZIP supplied by the pilot owner.")
    match = re.fullmatch(r"gs://([a-z0-9][a-z0-9._-]{1,61}[a-z0-9])((?:/[a-zA-Z0-9_-]+)*)", STORE)
    if not match or ".." in STORE:
        raise DeliveryError("Invalid private delivery location. Contact the pilot owner.")
    bucket, prefix = match.groups()
    key = quote((prefix + "/" + pin.archive + ".zip").lstrip("/"), safe="")
    return f"https://storage.googleapis.com/storage/v1/b/{bucket}/o/{key}?alt=media"


def downloads_folder() -> Path:
    return Path.home() / "Downloads"


def received(system: str) -> Path | None:
    """Look up just the expected name. Only Settings accepts a different location."""
    name = HANDOFF.get(system)
    if not name or not re.fullmatch(r"Case360-[a-zA-Z0-9-]+\.zip", name):
        raise DeliveryError("This pilot package is not configured for your computer.")
    folder = downloads_folder()
    path = folder / name
    try:
        if not path.is_file():
            return None
        if path.is_symlink() or folder.resolve() != folder or path.resolve() != path:
            raise DeliveryError("Choose the original private ZIP in Settings.")
    except PermissionError:
        return None
    return path


def stage_archive(source: Path, local: Path, pin: Pin) -> None:
    """Copy at most the approved byte count into a private folder, then verify that copy."""
    if (source.is_symlink() or not source.is_file()
            or source.stat().st_size != pin.size):
        raise DeliveryError("Package size does not match this version of Case Finder.")
    with source.open("rb") as stream, local.open("xb") as out:
        left = pin.size
        while left:
            chunk = stream.read(min(1024 * 1024, left))
            if not chunk:
                raise DeliveryError("The file is incomplete. Wait for it to finish and retry.")
            out.write(chunk)
            left -= len(chunk)
        if stream.read(1):
            raise DeliveryError("The private archive changed during installation.")
    verify_archive(local, pin)


def verify_archive(path: Path, pin: Pin) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size != pin.size:
        raise DeliveryError("Package size does not match this version of Case Finder.")
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for block in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(block)
    if digest.hexdigest() != pin.archive:
        raise DeliveryError("Package verification failed. The previous installation is unchanged.")


def _token() -> str:
    # This is the tester's own CLI. It exists before the optional runtime is installed.
    home = Path.home()
    candidates = [home / "google-cloud-sdk/bin"]
    if os.name == "nt":
        candidates.extend(Path(value) / "Google/Cloud SDK/google-cloud-sdk/bin"
                          for name in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)")
                          if (value := os.environ.get(name)))
    else:
        candidates.extend([Path("/opt/homebrew/bin"), Path("/usr/local/bin")])
    # Do not let a file in a request folder impersonate the tester's CLI.
    dirs = [d for d in os.get_exec_path() if os.path.isabs(d)]
    path = os.pathsep.join([*dirs, *map(str, candidates)])
    cli = shutil.which("gcloud.cmd" if os.name == "nt" else "gcloud", path=path)
    if not cli or not os.path.isabs(cli):
        raise DeliveryError("Install Google Cloud CLI and sign in with your work account.")
    env = {**terminal._HOST, "CLOUDSDK_CORE_DISABLE_PROMPTS": "1",
           "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
           "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true",
           "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true"}
    try:
        reply = subprocess.run([cli, "auth", "print-access-token"], stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=45, check=True, env=env,
                               creationflags=0x08000000 if os.name == "nt" else 0)
        token = reply.stdout.decode("ascii").strip()
        if not re.fullmatch(r"[a-zA-Z0-9._~+/=-]{10,8192}", token):
            raise ValueError
    except (OSError, ValueError, subprocess.SubprocessError):
        raise DeliveryError(
            "Sign in with your work account using gcloud auth login --update-adc, then retry."
        ) from None
    return token


def _download(pin: Pin, part: Path, report: Progress) -> None:
    endpoint = url(pin)
    offset = part.stat().st_size if part.exists() else 0
    headers = {"Authorization": "Bearer " + _token(), "Accept-Encoding": "identity"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    try:
        with requests.get(endpoint, stream=True, timeout=(10, 60), allow_redirects=False,
                          headers=headers) as response:
            if response.status_code in (401, 403):
                raise DeliveryError("Your gcloud account needs read access to the private pilot.")
            if response.status_code == 200:
                offset = 0  # A server may ignore Range. Start over, never append a full file.
            elif response.status_code == 206 and offset:
                if (response.headers.get("Content-Range")
                        != f"bytes {offset}-{pin.size - 1}/{pin.size}"):
                    part.unlink(missing_ok=True)
                    raise DeliveryError("The download changed. Select Retry to start again.")
            else:
                raise DeliveryError("The private package is unavailable. Retry later.")
            if response.headers.get("Content-Encoding", "identity") != "identity":
                raise DeliveryError("Unexpected package encoding. Contact the pilot owner.")
            mode = "ab" if offset else "wb"
            previous = -1
            with part.open(mode) as output:
                for block in response.iter_content(chunk_size=1024 * 1024):
                    if offset + len(block) > pin.size:
                        raise DeliveryError("The package exceeded its verified size.")
                    output.write(block)
                    offset += len(block)
                    percent = 100 * offset // pin.size
                    if percent != previous:
                        report(f"Downloading Case 360 Beta… {percent}%")
                        previous = percent
                output.flush()
                os.fsync(output.fileno())
    except requests.RequestException:
        raise DeliveryError("Download interrupted. Select Retry to resume.") from None
    if offset != pin.size:
        raise DeliveryError("Download interrupted. Select Retry to resume.")


def obtain(pin: Pin, report: Progress) -> Path:
    folder = preferences.data_root() / "downloads"
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    part = folder / (pin.archive + ".part")
    if part.resolve() != part or part.is_symlink() or (
        part.exists() and (not part.is_file() or part.stat().st_nlink != 1)
    ):
        raise DeliveryError("The download location could not be verified.")
    if part.exists() and part.stat().st_size > pin.size:
        part.unlink()
    if not part.exists() or part.stat().st_size < pin.size:
        report("Checking access to the private download…")
        try:
            _download(pin, part, report)
        except DeliveryError:
            if part.is_file() and part.stat().st_size >= pin.size:
                part.unlink()
            raise
    report("Verifying the private package…")
    try:
        verify_archive(part, pin)
    except DeliveryError:
        part.unlink(missing_ok=True)
        raise
    return part
