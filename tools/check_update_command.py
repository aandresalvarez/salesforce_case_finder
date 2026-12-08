"""Exercise installed update commands against an unpublished, local wheel.

The only replacement for a network service is the GitHub release response.
uv, the wheel entry points, the old Windows instructions and the new worker run for real.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

VERSIONS = {
    "2.1.4": "47d3c835c8603c82dbfb4e504c8a3d305220c850d4a47a37a552b72efab9e259",
    "2.2.2": "79d18de25ba4dccb007e2c8b57a23894116498055f9e22cd93cd73b9bd240f96",
}
# This file only lives in the test's temporary directory. It never ships in a wheel.
FEED = """
import io, os, json, urllib.request, pathlib, sys, time
if os.environ.get('TEST_HOLD_LAUNCHER'):
    marker = pathlib.Path(os.environ['TEST_HOLD_LAUNCHER'])
    marker.touch()
    while marker.exists():
        time.sleep(0.1)
if '--update' in sys.argv:
    from casefinder import config
    if os.environ.get('TEST_REPEAT'):
        config.VERSION = '0.0.1'
    def offer(request, **kwargs):
        assert request.full_url == (
            'https://api.github.com/repos/aandresalvarez/salesforce_case_finder/releases/latest')
        return io.BytesIO(os.environ['TEST_OFFER'].encode())
    urllib.request.urlopen = offer
"""


def wait_for(condition, timeout=180):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() >= deadline:
            raise TimeoutError("The external update did not finish")
        time.sleep(0.3)


def transition(root, version, previous, wheel, ask, worker):
    root.mkdir()
    uv = shutil.which("uv")
    assert uv
    desired = wheel.name.split("-")[1]
    url = wheel.as_uri()
    entry = root / "bin" / ("casefinder.exe" if os.name == "nt" else "casefinder")
    python = root / "tools/casefinder" / (
        "Scripts/python.exe" if os.name == "nt" else "bin/python")
    (root / "sitecustomize.py").write_text(FEED, encoding="utf-8")
    env = {**os.environ, "UV_TOOL_DIR": str(root / "tools"),
           "UV_TOOL_BIN_DIR": str(entry.parent), "UV_NO_CONFIG": "1",
           "PYTHONPATH": str(root), "PYTHONNOUSERSITE": "1", "PYTHONUTF8": "1",
           "CASE360_DATA_ROOT": str(root / "beta"), "CLOUDSDK_CONFIG": str(root / "no-google"),
           "CASEFINDER_UPDATE_CHECK": "0", "LOCALAPPDATA": str(root / "local"),
           "TEST_OFFER": json.dumps({"tag_name": "v" + desired, "assets": [
               {"name": wheel.name, "browser_download_url": url}]})}
    for key in ("CASE360_CHANNEL", "CASEFINDER_CASE360", "PYTHONHOME", "CASE360_RUNTIME_CONTEXT"):
        env.pop(key, None)

    def run(*args, code=0, **extra):
        proc = subprocess.run(args, env={**env, **extra}, cwd=root, timeout=300,
                              capture_output=True, text=True)
        if proc.returncode != code:
            raise RuntimeError(str(proc.returncode) + " " + proc.stdout + proc.stderr)
        return proc.stdout

    spec = "casefinder[ask] @ " + previous.as_uri() if ask else str(previous)
    run(uv, "tool", "install", "--python", "3.13", spec)
    assert version in run(entry, "--version")
    output = run(entry, "--update", code=1 if os.name == "nt" else 0)
    if os.name == "nt":
        line, = [s.strip() for s in output.splitlines() if s.strip().startswith("uv tool install")]
        command = shlex.split(line)
        expected = ("casefinder[ask] @ " if ask else "") + url
        assert command == ["uv", "tool", "install", "--force", "--python", "3.13", expected], line
        run(uv, *command[1:])

    assert desired in run(entry, "--version"), output
    if worker:
        # Hold another real launcher open. Release it only after observing the waiting state.
        status = root / "local/CaseFinder/update-status.txt"
        marker = root / "launcher.ready"
        other = subprocess.Popen([entry, "--version"], cwd=root,
                                 env={**env, "TEST_HOLD_LAUNCHER": str(marker)})
        try:
            wait_for(marker.exists, 30)
            report = run(entry, "--update", TEST_REPEAT="1")
            assert "Update scheduled" in report, report
            wait_for(status.is_file, 30)
            time.sleep(1.5)
            assert status.read_text().startswith("Waiting") and other.poll() is None
        finally:
            marker.unlink(missing_ok=True)
            other.wait(timeout=20)
        wait_for(lambda: status.read_text().startswith(("Updated.", "Update failed")))
        assert status.read_text().startswith("Updated."), status.read_text()
        assert desired in run(entry, "--version")
        time.sleep(5)  # let the separate status window exit before deleting its cwd
    result = json.loads(run(python, "-c",
        "from casefinder import main,config,update; from nicegui import app; import json,sys; "
        "assert {'/search','/lists','/sql','/settings','/case360'}<={r.path for r in app.routes}; "
        "print(json.dumps([config.VERSION, list(sys.version_info[:2]), update._has_ask_extra()]))"
        ).splitlines()[-1])
    assert result == [desired, [3, 13], ask], result
    return dict(previous=version, current=desired, python="3.13", ask=ask,
                legacy_paste=os.name == "nt", verified_deferred_worker=worker,
                release_metadata="test feed", runtime="real uv tool")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wheel", type=Path, required=True)
    parser.add_argument("--previous-dir", type=Path)
    parser.add_argument("--rc24", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="cf-update-") as tmp:
        root = Path(tmp)
        wheels = {}
        for version, digest in VERSIONS.items():
            name = f"casefinder-{version}-py3-none-any.whl"
            if args.previous_dir:
                file = args.previous_dir.resolve() / name
            else:
                file = root / name
                url = ("https://github.com/aandresalvarez/salesforce_case_finder/releases/download/"
                       f"v{version}/{name}")
                subprocess.run(["curl", "-fsSL", "--retry", "3", "-o", file, url], check=True)
            assert hashlib.sha256(file.read_bytes()).hexdigest() == digest, name
            wheels[version] = file
        wheels["2.2.3rc18"] = args.rc24.resolve()
        results = []
        for version, previous in wheels.items():
            worker = os.name == "nt" and version == "2.2.3rc18"
            results.append(transition(root / version, version, previous, args.wheel.resolve(),
                                      version != "2.2.2", worker))
            print(results[-1], flush=True)
            args.report.write_text(json.dumps({"os": sys.platform, "versions": results}, indent=2))


if __name__ == "__main__":
    main()
