"""Discover the tester's own Cloud SDK before the packaged runtime selects its environment."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

from . import platforms


class TerminalError(ValueError):
    """Account setup guidance suitable for the researcher screen."""


LOGIN_COMMAND = "gcloud auth login --update-adc"
# Opening Case Finder from the desktop often supplies a shorter PATH than a login shell.
# beta.main later selects the worker's credentials. Discovery needs the original environment.
_HOST_KEYS = (
    "HOME", "USERPROFILE", "PATH", "SystemRoot", "WINDIR", "LOCALAPPDATA", "APPDATA",
    "ProgramFiles", "ProgramFiles(x86)", "COMSPEC", "PATHEXT", "LANG", "LC_ALL",
    "TMPDIR", "TEMP", "TMP", "CLOUDSDK_CONFIG", "CLOUDSDK_ACTIVE_CONFIG_NAME",
    "CLOUDSDK_CORE_ACCOUNT", "SSL_CERT_FILE", "HTTPS_PROXY", "HTTP_PROXY", "NO_PROXY",
)
_HOST = {k: os.environ[k] for k in _HOST_KEYS if k in os.environ}


def _command(root: Path, host: dict[str, str], *, windows: bool) -> list[str]:
    home = Path(host.get("USERPROFILE" if windows else "HOME") or Path.home())
    if windows:
        folders = [
            Path(value) / "Google/Cloud SDK/google-cloud-sdk/bin"
            for key in ("LOCALAPPDATA", "ProgramFiles(x86)", "ProgramFiles")
            if (value := host.get(key))
        ]
    else:
        folders = [Path("/opt/homebrew/bin"), Path("/usr/local/bin")]
    folders.insert(0, home / "google-cloud-sdk/bin")
    name = "gcloud.cmd" if windows else "gcloud"
    found = shutil.which(name, path=host.get("PATH", ""))
    candidates = ([Path(found)] if found else []) + [d / name for d in folders]
    for candidate in candidates:
        if not candidate.is_file() or candidate.resolve().is_relative_to(root):
            continue
        if windows:
            # Avoid cmd.exe. Use the script from the tester's SDK with our pinned Python.
            entry = candidate.resolve().parent.parent / "lib/gcloud.py"
            if entry.is_file():
                return [str(platforms.python_path(root, windows=True)), "-B", str(entry)]
        elif os.access(candidate, os.X_OK):
            return [str(candidate)]
    raise TerminalError("Install the Google Cloud CLI, then run " + LOGIN_COMMAND + " in Terminal.")


def profile(root: Path) -> tuple[Path, str]:
    env = {**_HOST, "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
           "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
           "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true",
           "PYTHONDONTWRITEBYTECODE": "1", "CLOUDSDK_CORE_DISABLE_PROMPTS": "1"}
    command = _command(root, env, windows=os.name == "nt")
    try:
        result = subprocess.run(
            [*command, "info", "--format=json(config.account,config.paths.global_config_dir)"],
            env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=30, check=True,
        )
        config = json.loads(result.stdout)["config"]
        value = config["paths"]["global_config_dir"]
        if not isinstance(value, str) or not Path(value).is_absolute():
            raise ValueError("missing profile")
        directory = Path(value).resolve(strict=True)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        raise TerminalError("Could not read your terminal account. Run " + LOGIN_COMMAND
                            + " and try again.") from None
    account = config.get("account")
    if not isinstance(account, str) or not account.strip():
        raise TerminalError("No active gcloud account. Run " + LOGIN_COMMAND + " and try again.")
    adc = directory / "application_default_credentials.json"
    if not adc.is_file():
        raise TerminalError("Application Default Credentials are missing. Run " + LOGIN_COMMAND
                            + " with the same account, then try again.")
    try:
        credential_type = json.loads(adc.read_text(encoding="utf-8"))["type"]
    except (OSError, ValueError, KeyError, TypeError):
        credential_type = None
    if credential_type != "authorized_user":
        raise TerminalError("Select your personal work account. Run " + LOGIN_COMMAND
                            + " to prepare user credentials.")
    return directory, account.strip().lower()
