"""Optional wheel entry and native package updates preserve existing work."""
import asyncio
import hashlib
import json
import os
import sys
import zipfile
from pathlib import Path

import pytest

from casefinder import config
from casefinder.case360 import delivery, package, platforms


@pytest.fixture(autouse=True)
def isolated_inbox(monkeypatch, tmp_path):
    from casefinder.case360 import channel

    # The machine running the tests can already have an open beta.
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path.resolve() / "test-profile"))
    folder = tmp_path.resolve() / "Test downloads"
    monkeypatch.setattr(channel, "downloads_folder", lambda: folder)
    return folder


def download(folder, release_id="test-v1", platform="darwin-arm64", pilot=False):
    files = {"build.json": b"{}", "python/placeholder": b"synthetic"}
    if pilot:
        files["pilot-resources/bootstrap.json"] = b"{}"
    manifest = {"schema": "case360_private_release/1", "channel": "private-beta",
                "protocol": "case360.desktop/1", "release_id": release_id,
                "platform": platform, "files": {k: hashlib.sha256(v).hexdigest()
                                                for k, v in files.items()}}
    raw = json.dumps(manifest).encode()
    metadata = {"schema": "case360_wheel_installer/1", "platform": platform,
                "wheel": "casefinder.whl", "wheel_sha256": hashlib.sha256(b"wheel").hexdigest(),
                "manifest_sha256": hashlib.sha256(raw).hexdigest()}
    path = folder / (release_id + ".zip")
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("pilot/installer.json", json.dumps(metadata))
        archive.writestr("pilot/casefinder.whl", b"wheel")
        archive.writestr("pilot/runtime/release.json", raw)
        for name, content in files.items():
            archive.writestr("pilot/runtime/" + name, content)
    return path


def test_wheel_offers_beta_without_enabling_runtime():
    assert config.CASE360_AVAILABLE
    assert not config.PRIVATE_BETA


def test_beta_launch_without_installation_offers_settings(render, monkeypatch):
    from casefinder import main

    monkeypatch.setattr(config, "CASE360_ENABLED", False)
    monkeypatch.setattr(config, "CASE360_AVAILABLE", True)
    monkeypatch.setattr(main, "gated", lambda *_: pytest.fail("Opening the beta must stay local"))
    monkeypatch.setattr(delivery, "open_beta", lambda: pytest.fail("No beta is installed"))
    assert delivery.selected() is None
    tree = render(main.case360_route)
    assert all(label in tree.text for label in ["Search", "Lists", "SQL", "Settings"])
    assert not tree.button_labels()
    [settings_link] = tree.of_type("Link")
    assert not settings_link.visible
    [launch] = tree.client.connect_handlers
    asyncio.run(launch())
    assert settings_link.visible
    assert settings_link._props["href"] == "/settings/case360"


@pytest.mark.parametrize("pilot,configured,flag", [
    (False, False, "--review"), (True, True, "--review"), (True, False, "--setup"),
])
def test_sidebar_route_launches_selected_beta_once_without_additional_click(
    tmp_path, render, monkeypatch, pilot, configured, flag,
):
    from casefinder import main

    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    monkeypatch.setattr(config, "CASE360_ENABLED", False)
    monkeypatch.setattr(config, "CASE360_AVAILABLE", True)
    monkeypatch.setattr(platforms, "target", lambda: "darwin-arm64")
    installed = delivery.install_archive(download(tmp_path, pilot=pilot))
    context = package.context_for(installed, package.verify(installed))
    value = json.loads(context.read_text())
    value["authorization_policy"]["live_enabled"] = configured
    context.write_text(json.dumps(value))
    pointer = tmp_path / "private/active-release.json"
    selection = pointer.read_bytes()
    launched = []
    monkeypatch.setattr(delivery.subprocess, "Popen", lambda command, **_: launched.append(command))
    tree = render(main.case360_route)
    assert not tree.button_labels()
    assert not launched

    async def connect_and_reconnect():
        [launch] = tree.client.connect_handlers
        await asyncio.gather(launch(), launch())

    asyncio.run(connect_and_reconnect())
    assert launched == [platforms.launch_command(installed, flag, windowed=True)]
    assert "is opening in a separate window" in tree.text
    assert pointer.read_bytes() == selection


@pytest.mark.parametrize("installed", [False, True])
def test_beta_zip_actions_are_in_settings(render, monkeypatch, installed):
    from casefinder import main

    monkeypatch.setattr(config, "CASE360_ENABLED", False)
    monkeypatch.setattr(config, "CASE360_AVAILABLE", True)
    monkeypatch.setattr(main, "gated", lambda *_: pytest.fail("Package settings must stay local"))
    monkeypatch.setattr(delivery, "selected", lambda **_: Path("beta") if installed else None)
    tree = render(main.case360_package_settings_route)
    expected = "Update from private ZIP" if installed else "Install from private ZIP"
    assert tree.button_labels() == [expected]


def test_install_and_update_leave_existing_requests_and_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    monkeypatch.setattr(platforms, "target", lambda: "darwin-arm64")
    first = delivery.install_archive(download(tmp_path))
    context = package.context_for(first, package.verify(first))
    value = json.loads(context.read_text())
    value.update(google_account="synthetic@example.edu", google_credentials="synthetic",
                 tester_budget_file="synthetic-budget.sqlite")
    context.write_text(json.dumps(value))
    request = context.parent / "runs/saved.json"
    request.parent.mkdir()
    request.write_text('{"answer":"Distinct patients"}')
    old_context = context.read_bytes()
    second = delivery.install_archive(download(tmp_path, "test-v2"))
    assert delivery.selected() == second
    assert context.read_bytes() == old_context
    assert request.read_text() == '{"answer":"Distinct patients"}'
    new_context = json.loads(package.context_for(second, package.verify(second)).read_text())
    assert new_context["google_account"] == value["google_account"]
    assert new_context["tester_budget_file"] == value["tester_budget_file"]
    assert first.exists()


def test_wrong_platform_refused_before_activation(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    monkeypatch.setattr(platforms, "target", lambda: "windows-x64")
    with pytest.raises(ValueError, match="operating system"):
        delivery.install_archive(download(tmp_path))
    assert not (tmp_path / "private/active-release.json").exists()


def test_changed_payload_and_traversal_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    monkeypatch.setattr(platforms, "target", lambda: "darwin-arm64")
    archive = download(tmp_path)
    with zipfile.ZipFile(archive, "a") as opened:
        opened.writestr("pilot/runtime/unlisted.py", "unexpected")
    with pytest.raises(ValueError, match="inventory"):
        delivery.install_archive(archive)
    with zipfile.ZipFile(archive, "a") as opened:
        opened.writestr("../../escape", "outside")
    with pytest.raises(ValueError, match="invalid file path"):
        delivery.install_archive(archive)


def test_windows_uses_bundled_python_for_google_without_shell():
    root = Path("C:/Synthetic path & space/runtime")
    command = platforms.google_command(root, windows=True)
    assert command == [str(root / "python/python.exe"), "-B",
                       str(root / "google-cloud-sdk/lib/gcloud.py")]
    assert platforms.node_path(root, windows=True) == root / "node/node.exe"


def test_dependency_alias_survives_relocation(tmp_path):
    source = tmp_path / "source"
    (source / "engine/pi_harness/node_modules").mkdir(parents=True)
    (source / "engine/pi_harness/node_modules/module.js").write_text("synthetic")
    links = {"engine/node_modules": "pi_harness/node_modules"}
    platforms.restore_links(source, links)
    target = tmp_path / "target"
    platforms.copy_payload(source, target, links)
    assert (target / "engine/node_modules").resolve() == target / "engine/pi_harness/node_modules"
    assert len(list(platforms.payload_files(target))) == 2

@pytest.mark.skipif(sys.platform != "darwin", reason="Mac window activation")
@pytest.mark.parametrize("result", ["focused", "already_open"])
def test_existing_window_preserves_session_even_if_focus_denied(tmp_path, monkeypatch, result):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(delivery, "selected", lambda **_: tmp_path)
    monkeypatch.setattr(delivery, "_focus_mac_window", lambda root: result)
    monkeypatch.setattr(delivery, "_launch_selected", lambda *_: pytest.fail("Second launch"))
    assert delivery.open_beta() == result


@pytest.mark.skipif(sys.platform != "darwin", reason="Mac startup lock")
def test_window_startup_lock_survives_launcher_and_releases_after_exit(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path))
    monkeypatch.setattr(delivery, "selected", lambda **_: tmp_path)
    monkeypatch.setattr(delivery, "_focus_mac_window", lambda root: None)
    inherited = []

    def start(fd):
        inherited.append(os.dup(fd))
        return "opened"

    monkeypatch.setattr(delivery, "_launch_selected", start)
    try:
        assert delivery.open_beta() == "opened"
        assert delivery.open_beta() == "starting"
        with monkeypatch.context() as ready:
            ready.setattr(delivery, "_focus_mac_window", lambda root: "focused")
            assert delivery.open_beta() == "focused"
        os.close(inherited.pop())
        assert delivery.open_beta() == "opened"
    finally:
        for fd in inherited:
            os.close(fd)


def approved(path):
    from casefinder.case360 import channel

    with zipfile.ZipFile(path) as z:
        manifest = z.read("pilot/runtime/release.json")
    return channel.Pin(json.loads(manifest)["release_id"], hashlib.sha256(manifest).hexdigest(),
                       delivery._digest(path), path.stat().st_size)


class Reply:
    def __init__(self, content=b"", code=200, headers=None):
        self.content = content
        self.status_code = code
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, chunk_size):
        for i in range(0, len(self.content), chunk_size):
            yield self.content[i:i + chunk_size]


@pytest.fixture
def private_channel(monkeypatch, tmp_path):
    from casefinder.case360 import channel, window

    root = tmp_path / "isolated"
    monkeypatch.setenv("CASE360_DATA_ROOT", str(root))
    monkeypatch.setattr(platforms, "target", lambda: "darwin-arm64")
    monkeypatch.setattr(channel, "STORE", "gs://test-bucket/pilot")
    monkeypatch.setattr(channel, "_token", lambda: "test-only")
    monkeypatch.setattr(window, "existing", lambda path: None)
    monkeypatch.setattr(delivery, "open_beta", lambda **kw: "opened")
    monkeypatch.setattr(channel.requests, "get", lambda *a, **k: pytest.fail("Unexpected network"))
    return root


@pytest.mark.parametrize("platform", ["darwin-arm64", "windows-x64"])
def test_sidebar_stages_only_once_and_focus_skips_network(
        private_channel, tmp_path, monkeypatch, platform, render):
    from casefinder import main
    from casefinder.case360 import channel, managed, window

    monkeypatch.setattr(platforms, "target", lambda: platform)
    archive = download(tmp_path, platform=platform)
    pin = approved(archive)
    monkeypatch.setitem(channel.PINS, platform, pin)
    seen = []

    def get(url, **args):
        seen.append(url)
        assert args["headers"]["Authorization"] == "Bearer test-only"
        assert args["allow_redirects"] is False and args["stream"]
        return Reply(archive.read_bytes())

    monkeypatch.setattr(channel.requests, "get", get)
    tree = render(main.case360_route)
    connect, = tree.client.connect_handlers
    asyncio.run(connect())
    assert "is opening in a separate window" in tree.text
    assert delivery.selected() == managed._payload_path(private_channel, pin)
    assert not list((private_channel / "downloads").glob("*.part"))
    monkeypatch.setattr(channel, "_token", lambda: pytest.fail("No auth for installed beta"))
    assert managed.start(str) == "opened"
    monkeypatch.setattr(window, "existing", lambda root: "focused")
    monkeypatch.setattr(delivery, "open_beta", lambda: pytest.fail("Second window"))
    assert managed.start(str) == "focused"
    assert seen == [f"https://storage.googleapis.com/storage/v1/b/test-bucket/o/"
                    f"pilot%2F{pin.archive}.zip?alt=media"]


@pytest.mark.parametrize("server", ["resumed", "full", "wrong-range"])
def test_resume_after_interruption(private_channel, tmp_path, monkeypatch, server):
    from casefinder.case360 import channel, managed

    old = delivery.install_archive(download(tmp_path))
    archive = download(tmp_path, "new")
    pin = approved(archive)
    body = archive.read_bytes()
    monkeypatch.setitem(channel.PINS, platforms.target(), pin)

    class Interrupted(Reply):
        def iter_content(self, chunk_size):
            yield self.content[:123]
            raise channel.requests.ConnectionError("do not display credentials")

    def resume(url, **kw):
        assert kw["headers"]["Range"] == "bytes=123-"
        if server == "full":
            return Reply(body)
        start = 122 if server == "wrong-range" else 123
        return Reply(body[123:], 206, {"Content-Range": f"bytes {start}-{pin.size-1}/{pin.size}"})

    monkeypatch.setattr(channel.requests, "get", lambda *a, **k: Interrupted(body))
    with pytest.raises(channel.DeliveryError, match="interrupted") as error:
        managed.start(str)
    assert "credentials" not in str(error.value) and delivery.selected() == old
    monkeypatch.setattr(channel.requests, "get", resume)
    if server == "wrong-range":
        with pytest.raises(channel.DeliveryError, match="changed"):
            managed.start(str)
        assert delivery.selected() == old
    else:
        messages = []
        assert managed.start(messages.append) == "opened"
        assert "100%" in " ".join(messages)
        assert delivery.selected() != old
    assert not list((private_channel / "downloads").glob("*.part"))


@pytest.mark.parametrize("reason", ["denied", "redirect", "changed", "oversize", "wrong-os",
                                    "manifest", "blocked", "offline", "unsafe", "missing"])
def test_failed_update_retains_last_verified_beta(private_channel, tmp_path, monkeypatch, reason):
    from dataclasses import replace

    from casefinder.case360 import channel, managed

    old = delivery.install_archive(download(tmp_path))
    original = (private_channel / "active-release.json").read_bytes()
    other = "windows-x64" if reason == "wrong-os" else platforms.target()
    file = download(tmp_path, "candidate", platform=other)
    pin = approved(file)
    if reason == "manifest":
        pin = replace(pin, manifest="a"*64)
    monkeypatch.setitem(channel.PINS, platforms.target(), pin)
    data = file.read_bytes()
    replies = {"denied": Reply(code=403), "redirect": Reply(code=302),
               "changed": Reply(b"X"+data[1:]), "oversize": Reply(data+b"x"),
               "missing": Reply(code=404)}
    if reason == "unsafe":
        monkeypatch.setattr(channel, "STORE", "gs://valid-bucket/../redirect")
    if reason == "offline":
        def stop():
            raise channel.DeliveryError("Session expired")
        monkeypatch.setattr(channel, "_token", stop)
    if reason == "blocked":
        def block(**kwargs):
            assert kwargs.get("confirm") and delivery.selected() != old
            raise OSError("synthetic launch failure")
        monkeypatch.setattr(delivery, "open_beta", block)
    monkeypatch.setattr(channel.requests, "get", lambda *a, **k: replies.get(reason, Reply(data)))
    with pytest.raises((ValueError, channel.DeliveryError, OSError)):
        managed.start(str)
    assert delivery.selected() == old
    assert (private_channel / "active-release.json").read_bytes() == original
    assert not (private_channel / "pending-delivery.json").exists()
    monkeypatch.setattr(delivery, "open_beta", lambda: "opened")
    assert managed.open_retained() == "opened"


def test_update_keeps_progress_and_only_one_recovery(private_channel, tmp_path, monkeypatch):
    from casefinder.case360 import channel, managed, preferences

    root = private_channel
    initial = delivery.install_archive(download(tmp_path))
    ctx = package.context_for(initial, package.verify(initial))
    value = json.loads(ctx.read_bytes())
    value.update(google_account="analyst@example.org", google_credentials=str(root / "google"),
                 google_login_source="terminal", tester_budget_file=str(root / "budget"),
                 authorization_policy={"live_enabled": True, "max_paid_usd": 28})
    preferences.atomic_json(ctx, value)
    progress = root / "runs" / "run-test"
    progress.mkdir(parents=True)
    protected = {root / "budget": b"paid=4,reserved=7", root / "google": b"placeholder",
                 root / "analyst-profile.json": b'{"analyst":"Test"}',
                 root / "active-conversation.json": b'{"run_id":"run-test"}',
                 progress / "evidence.json": b"[]", progress / "visit.docx": b"scope",
                 progress / "checks.json": b"[]", progress / "answers.json": b"[1,2]",
                 progress / "draft.sql": b"SELECT 1", progress / "v2.sql": b"SELECT 2",
                 progress / "session.memory": b"in review", progress / "notes.md": b"decision"}
    for path, content in protected.items():
        path.write_bytes(content)
    versions = []
    for name in ("new", "next", "last"):
        archive = download(tmp_path, name)
        pin = approved(archive)
        monkeypatch.setitem(channel.PINS, platforms.target(), pin)
        managed.recover(archive)
        versions.append(delivery.selected())
        saved = json.loads((root / "installations" / name / "context.json").read_bytes())
        for field in ("runs_root", "google_account", "google_credentials", "google_login_source",
                      "tester_budget_file", "authorization_policy"):
            assert saved[field] == value[field]
    assert all(path.read_bytes() == data for path, data in protected.items())
    assert set(package.installed()) == set(versions[-2:])
    assert set(p.name for p in (root / "installations").iterdir()) == {"next", "last"}
    assert json.loads((root / "recovery-release.json").read_bytes())["root"] == str(versions[-2])
    assert len(list((root / "saved-contexts").glob("*.json"))) == 2


def test_interrupted_switch_and_concurrent_launch(private_channel, tmp_path):
    from casefinder.case360 import channel, managed, preferences

    root = private_channel
    old = delivery.install_archive(download(tmp_path))
    pointer = root / "active-release.json"
    previous = json.loads(pointer.read_bytes())
    delivery.install_archive(download(tmp_path, "partial"))
    preferences.atomic_json(root / "pending-delivery.json",
                            {"previous": previous, "next": json.loads(pointer.read_bytes())})
    with managed._exclusive(), pytest.raises(channel.DeliveryError, match="in progress"):
        managed.start(str)
    assert managed.open_retained() == "opened"
    assert delivery.selected() == old


def test_damaged_or_wrong_manual_zip_is_never_activated(private_channel, tmp_path, monkeypatch):
    from casefinder.case360 import channel, managed

    original = delivery.install_archive(download(tmp_path))
    candidate = download(tmp_path, "expected")
    monkeypatch.setitem(channel.PINS, platforms.target(), approved(candidate))
    with pytest.raises(channel.DeliveryError):
        managed.recover(download(tmp_path, "untrusted"))
    assert delivery.selected() == original


def test_no_storage_keeps_finder_available(render, private_channel, monkeypatch):
    from casefinder import main
    from casefinder.case360 import channel

    monkeypatch.setattr(channel, "STORE", "")
    monkeypatch.setattr(channel, "_token", lambda: pytest.fail("No destination, no credentials"))
    tree = render(main.case360_route)
    connect, = tree.client.connect_handlers
    asyncio.run(connect())
    assert "private ZIP from the pilot owner in Downloads" in tree.text
    assert "Retry" in tree.button_labels()
    assert all(label in tree.text for label in ["Search", "Lists", "SQL", "Settings"])


def test_failed_windows_replacement_restores_previous_launcher(tmp_path, monkeypatch):
    from casefinder import windows_update as worker

    tool = tmp_path / "tools" / "casefinder"
    tool.mkdir(parents=True)
    entry = tmp_path / "casefinder.exe"
    old = tool / "uv-receipt.toml"
    old.write_bytes(b"previous")
    entry.write_bytes(b"launcher")

    def broken(*a, **k):
        old.unlink()
        entry.unlink()
        raise OSError("synthetic interruption")

    monkeypatch.setattr(worker.subprocess, "run", broken)
    with pytest.raises(OSError):
        worker._replace("uv", tool, entry, "3.13", "synthetic")
    assert old.read_bytes() == b"previous" and entry.read_bytes() == b"launcher"


def test_bootstrap_failure_keeps_the_old_account_and_receipt(tmp_path, monkeypatch):
    from casefinder.case360 import managed, onboarding, preferences

    resources = tmp_path / "resources"
    resources.mkdir()
    pilot = tmp_path / "pilot-resources"
    pilot.mkdir()
    route = "vertex_serving_route_verification.json"
    old = dict(status="verified", serving_project="synthetic", quota_project="synthetic",
               location="global", models=["legacy"])
    preferences.atomic_json(resources / route, old)
    preferences.atomic_json(pilot / route, {**old, "models": ["gemini-4-neon", "gemini-4-argon"],
                                            "pilot_model_profile": "neon_xhigh"})
    preferences.atomic_json(pilot / "bootstrap.json", dict(schema="case360_pilot_bootstrap/1",
        snapshot="1"*64, route_sha256=delivery._digest(pilot / route)))
    (pilot / ("1"*64)).mkdir()
    previous = (resources / route).read_bytes()
    context = tmp_path / "context.json"
    preferences.atomic_json(context, {
        "resource_root": str(resources), "google_account": "owner@example.org",
        "authorization_policy": {"live_enabled": True, "expected_principal": "owner@example.org",
                                 "route_verification_sha256": delivery._digest(resources / route),
                                 "max_paid_usd": 14}})
    saved = context.read_bytes()
    with monkeypatch.context() as broken:
        def stop(*_):
            raise onboarding.SetupError("stop after migration")
        broken.setattr(onboarding, "provision", stop)
        with pytest.raises(onboarding.SetupError):
            managed._prepare(tmp_path, context)
    assert (resources / route).read_bytes() == previous and context.read_bytes() == saved
    managed._prepare(tmp_path, context)
    value = json.loads(context.read_bytes())
    assert value["authorization_policy"]["max_paid_usd"] == 14
    assert value["authorization_policy"]["model_profile"] == "neon_xhigh"
    assert (resources / route).read_bytes() == (pilot / route).read_bytes()
    assert next(resources.glob("*.previous-route")).read_bytes() == previous


def test_download_credentials_are_not_exposed(private_channel, tmp_path, monkeypatch):
    from casefinder.case360 import channel, managed

    def denied(*args, **kwargs):
        raise channel.requests.RequestException("Bearer TEST_DO_NOT_SHOW")

    monkeypatch.setattr(channel.requests, "get", denied)
    with pytest.raises(channel.DeliveryError) as caught:
        managed.start(str)
    assert "TEST_DO_NOT_SHOW" not in str(caught.value)
    assert not (private_channel / "active-release.json").exists()


def test_launch_readiness_rejects_a_stale_log_and_stops_only_the_new_process(tmp_path, monkeypatch):
    import time
    from unittest.mock import Mock

    from casefinder.case360 import channel

    log = tmp_path / "startup.log"
    log.write_bytes(b"NiceGUI ready to go on http://127.0.0.1:1009\n")
    child = Mock()
    child.poll.return_value = None
    tick = iter((1, 182))
    monkeypatch.setattr(time, "monotonic", lambda: next(tick))
    with pytest.raises(channel.DeliveryError, match="could not start"):
        delivery._wait_for_start(child, log, log.stat().st_size)
    child.terminate.assert_called_once()


@pytest.mark.skipif(os.name != "nt", reason="Launch the Windows binary and find its own HWND")
def test_windows_auto_install_upgrade_and_native_window(tmp_path, monkeypatch):
    """Real pythonw, user32 and updater. Synthetic local archive and test-only window."""
    import time

    from casefinder.case360 import channel, managed

    root = tmp_path.resolve() / "profile"
    monkeypatch.setenv("CASE360_DATA_ROOT", str(root))
    monkeypatch.setattr(channel, "STORE", "")
    monkeypatch.setattr(channel, "_token", lambda: pytest.fail("Unexpected cloud access"))
    channel.downloads_folder().mkdir()
    marker = root / "launches"
    close = root / "close"
    monkeypatch.setenv("TEST_DESKTOP_PROFILE", str(root))
    launcher = b"""
import os, ctypes, time
state = os.environ["TEST_DESKTOP_PROFILE"]
api = ctypes.WinDLL("user32")
api.CreateWindowExW.restype = ctypes.c_void_p
window = api.CreateWindowExW(0, "STATIC", "Synthetic beta", 0x10CF0000,
                             10, 10, 180, 100, 0, 0, 0, 0)
if not window:
    raise OSError("No test window")
with open(os.path.join(state, "launches"), "a") as f:
    f.write("launched\\n")
with open(os.path.join(state, "startup.log"), "a") as f:
    f.write("NiceGUI ready to go on http://127.0.0.1:9999\\n")
deadline = time.monotonic() + 40
while time.monotonic() < deadline and not os.path.exists(os.path.join(state, "close")):
    time.sleep(.1)
"""
    base = Path(sys.base_prefix)
    assert (base / "pythonw.exe").is_file()
    files = {"build.json": b"{}", "launch.py": launcher,
             "python/pythonw.exe": (base / "pythonw.exe").read_bytes()}
    # Preserve the interpreter's actual standard library. Modules such as sysconfig
    # can be a package on one Python version and a single file on another.
    for pattern in ("*.dll", "DLLs/*.dll", "DLLs/*.pyd", "Lib/**/*.py"):
        for path in base.glob(pattern):
            relative = path.relative_to(base)
            if {"site-packages", "test", "tests", "__pycache__"}.intersection(relative.parts):
                continue
            files["python/" + relative.as_posix()] = path.read_bytes()
    installed = []
    for generation in ("a", "b"):
        close.unlink(missing_ok=True)
        zip_path = channel.downloads_folder() / channel.HANDOFF["windows-x64"]
        manifest = json.dumps(dict(schema="case360_private_release/1", platform="windows-x64",
            channel="private-beta", protocol="case360.desktop/1", release_id=generation,
            files={k: hashlib.sha256(v).hexdigest() for k, v in files.items()})).encode()
        with zipfile.ZipFile(zip_path, "w") as z:
            z.writestr("pilot/installer.json", json.dumps(dict(
                schema="case360_wheel_installer/1", platform="windows-x64", wheel="test.whl",
                wheel_sha256=hashlib.sha256(b"test").hexdigest(),
                manifest_sha256=hashlib.sha256(manifest).hexdigest())))
            z.writestr("pilot/test.whl", b"test")
            z.writestr("pilot/runtime/release.json", manifest)
            for name, data in files.items():
                z.writestr("pilot/runtime/" + name, data)
        monkeypatch.setitem(channel.PINS, "windows-x64", approved(zip_path))
        try:
            assert managed.start(str) == "opened"
            installed.append(delivery.selected())
            assert managed.start(str) in ("focused", "already_open")
            assert marker.read_text().splitlines() == ["launched"] * len(installed)
        except Exception:
            if (root / "startup.log").exists():
                print((root / "startup.log").read_text(errors="ignore")[-900:])
            raise
        finally:
            close.touch()
            if installed:
                from casefinder.windows_update import running
                deadline = time.monotonic() + 10
                while running(installed[-1]) and time.monotonic() < deadline:
                    time.sleep(0.1)
    assert len(set(installed)) == 2
    assert json.loads((root / "recovery-release.json").read_text())["root"] == str(installed[0])


@pytest.mark.parametrize("system", ["darwin-arm64", "windows-x64"])
def test_private_handoff_uses_approved_platform_name_only(
        monkeypatch, tmp_path, private_channel, isolated_inbox, system):
    from casefinder.case360 import channel, managed

    monkeypatch.setattr(platforms, "target", lambda: system)
    monkeypatch.setattr(channel, "STORE", "")
    monkeypatch.setattr(channel, "_token", lambda: pytest.fail("No token for manual handoff"))
    isolated_inbox.mkdir()
    other = isolated_inbox / "Case360-older.zip"
    other.write_bytes(b"never open another ZIP")
    with pytest.raises(channel.DeliveryError, match="Downloads"):
        managed.start(str)
    assert delivery.selected() is None
    name = isolated_inbox / channel.HANDOFF[system]
    original = download(tmp_path, "approved", platform=system)
    monkeypatch.setitem(channel.PINS, system, approved(original))
    name.write_bytes(b"x" + original.read_bytes()[1:])
    with pytest.raises(channel.DeliveryError, match="verification"):
        managed.start(str)
    assert delivery.selected() is None
    name.write_bytes(original.read_bytes())
    events = []
    assert managed.start(events.append) == "opened"
    assert any("Downloads" in message for message in events)
    assert name.read_bytes() == original.read_bytes()
    assert other.read_bytes() == b"never open another ZIP"
    monkeypatch.setattr(channel, "received", lambda _: pytest.fail("No lookup on reopen"))
    assert managed.start(str) == "opened"


def test_recovery_can_choose_a_renamed_private_archive(
        monkeypatch, tmp_path, private_channel, isolated_inbox):
    from casefinder.case360 import channel, managed

    monkeypatch.setattr(channel, "STORE", "")
    file = download(tmp_path, "renamed")
    monkeypatch.setitem(channel.PINS, "darwin-arm64", approved(file))
    managed.recover(file)
    assert delivery.selected() and file.exists() and not isolated_inbox.exists()
