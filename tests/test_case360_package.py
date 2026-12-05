"""Private installs preserve old evidence and refuse modified payloads."""
import hashlib
import json
import re
from pathlib import Path

import pytest

from casefinder.case360 import package


def release(root, version="synthetic-v1"):
    root.mkdir()
    (root / "build.json").write_text("{}")
    value = {"schema": "case360_private_release/1", "channel": "private-beta",
             "protocol": "case360.desktop/1", "release_id": version,
             "files": {"build.json": hashlib.sha256(b"{}").hexdigest()}}
    raw = json.dumps(value).encode()
    (root / "release.json").write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def test_side_by_side_update_and_rollback_keep_requests(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    first = tmp_path / "first"
    one = package.install(first, release(first))
    package.activate(one)
    context = package.context_for(one, package.verify(one))
    assert re.fullmatch(r"[A-Za-z0-9_-]{1,96}", json.loads(context.read_text())["installation_id"])
    # Simulate a pre-candidate release, with the history inside its installation.
    original = json.loads(context.read_text())
    original["runs_root"] = str(context.parent / "runs")
    run = context.parent / "runs" / "synthetic-request.json"
    run.parent.mkdir()
    run.write_text("Synthetic saved work")
    original.update(google_account="tester@example.edu", google_credentials="/synthetic/private",
                    google_login_source="terminal",
                    tester_budget_file="/synthetic/budget.sqlite")
    context.write_text(json.dumps(original))
    context_before = context.read_bytes()
    second = tmp_path / "second"
    two = package.install(second, release(second, "synthetic-v2"))
    package.activate(two)
    newer_context = package.context_for(two, package.verify(two))
    assert json.loads(newer_context.read_text())["resource_root"] != \
        json.loads(context.read_text())["resource_root"]
    assert run.read_text() == "Synthetic saved work"
    assert Path(json.loads(newer_context.read_text())["runs_root"]) / run.name == run
    assert context.read_bytes() == context_before
    assert json.loads(newer_context.read_text())["google_account"] == "tester@example.edu"
    assert json.loads(newer_context.read_text())["google_login_source"] == "terminal"
    assert json.loads(newer_context.read_text())["tester_budget_file"] == "/synthetic/budget.sqlite"
    package.activate(one)
    assert json.loads((tmp_path / "private/active-release.json").read_text())["root"] == str(one)
    assert len(package.installed()) == 2
    assert json.loads(context.read_text())["authorization_policy"]["live_enabled"] is False


@pytest.mark.parametrize("mutation", ["modified", "added", "symlink", "wrong_digest"])
def test_package_tampering_is_refused(tmp_path, mutation):
    root = tmp_path / "release"
    expected = release(root)
    if mutation == "modified":
        (root / "build.json").write_text("changed")
    elif mutation == "added":
        (root / "unreviewed.txt").write_text("extra")
    elif mutation == "symlink":
        (root / "escape").symlink_to(tmp_path)
    else:
        expected = "0" * 64
    with pytest.raises(ValueError):
        package.verify(root, expected)


def test_connection_settings_are_explicit_and_do_not_authorize_a_run(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path))
    from synthetic import REQUESTER_EMAIL

    context = tmp_path / "context.json"
    context.write_text(json.dumps({"schema": "case360_runtime_context/1"}))
    package.configure(context, "a" * 64, REQUESTER_EMAIL, 5, "b" * 64)
    saved = json.loads(context.read_text())
    assert saved["authorization_policy"]["expected_principal"] == REQUESTER_EMAIL
    assert "run_id" not in saved
    with pytest.raises(ValueError):
        package.configure(context, "", REQUESTER_EMAIL, 5, "b" * 64)
    package.configure(context, "a" * 64, "", 0, "")
    assert json.loads(context.read_text())["authorization_policy"]["live_enabled"] is False


def test_neon_profile_carries_over_only_for_the_same_account_and_route(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path))
    from synthetic import REQUESTER_EMAIL

    context = tmp_path / "context.json"
    previous = {"expected_principal": REQUESTER_EMAIL, "model_profile": "neon_xhigh",
                "route_verification_sha256": "b" * 64}
    for principal, route, retained in ((REQUESTER_EMAIL, "b", True), (REQUESTER_EMAIL, "c", False),
                                      ("new@example.invalid", "b", False)):
        context.write_text(json.dumps({"authorization_policy": previous}))
        package.configure(context, "a" * 64, principal, 5, route * 64)
        current = json.loads(context.read_text())["authorization_policy"]
        assert ("model_profile" in current) is retained


def test_only_manifest_bound_relative_links_inside_package_are_allowed(tmp_path):
    root = tmp_path / "release"
    release(root)
    (root / "alias").symlink_to("build.json")
    manifest = json.loads((root / "release.json").read_text())
    manifest["links"] = {"alias": "build.json"}
    (root / "release.json").write_text(json.dumps(manifest))
    assert package.verify(root)["links"] == manifest["links"]
    (root / "alias").unlink()
    (root / "alias").symlink_to("release.json")
    with pytest.raises(ValueError):
        package.verify(root)


def test_first_packaged_version_is_available_for_rollback(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    original = tmp_path / "original-app-resources"
    release(original)
    package.context_for(original, package.verify(original))
    assert package.installed() == [original]


def test_update_preserves_verified_review_sources(tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "private"))
    first = tmp_path / "first"
    old = package.install(first, release(first))
    package.activate(old)
    context = package.context_for(old, package.verify(old))
    saved = json.loads(context.read_bytes())
    source = Path(saved["resource_root"])
    snapshot = "a" * 64
    history = "history/development.sqlite"
    for name, content in [(snapshot + "/index", b"snapshot"), (history, b"examples"),
                          ("vertex_serving_route_verification.json", b"route")]:
        f = source / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(content)
    saved.update(source_profile=snapshot, historical_condition="history_enriched",
                 cohort_ontology_mode="guided_v2", precedent_snapshot=history)
    context.write_text(json.dumps(saved))
    second = tmp_path / "second"
    new = package.install(second, release(second, "synthetic-v2"))
    new_context = json.loads(package.context_for(new, package.verify(new)).read_bytes())
    for key in ("source_profile", "historical_condition", "cohort_ontology_mode",
                "precedent_snapshot", "runs_root", "authorization_policy"):
        assert new_context[key] == saved[key]
    new_source = Path(new_context["resource_root"])
    assert new_source != source
    for name in [snapshot + "/index", history, "vertex_serving_route_verification.json"]:
        assert (new_source / name).read_bytes() == (source / name).read_bytes()


def test_open_repairs_context_created_by_the_222_zip_installer(tmp_path, monkeypatch):
    from casefinder.case360 import preferences
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "profile"))
    first = tmp_path / "first"
    saved = package.install(first, release(first))
    package.activate(saved)
    old_context = package.context_for(saved, package.verify(saved))
    old = json.loads(old_context.read_bytes())
    old.update(source_profile="a" * 64, google_login_source="terminal",
               authorization_policy={"live_enabled": True, "max_paid_usd": 20})
    old_context.write_text(json.dumps(old))
    source = Path(old["resource_root"]) / old["source_profile"]
    source.mkdir(parents=True)
    (source / "index").write_text("synthetic")
    run = Path(old["runs_root"]) / "run-synthetic"
    run.mkdir(parents=True)
    (run / "preparation.json").write_text("{}")
    second = tmp_path / "second"
    release(second, "new")
    location = preferences.data_root() / "installations/new"
    location.mkdir()
    file = location / "context.json"
    legacy = dict(
        old,
        engine_root=str(second / "engine"),
        resource_root=str(location / "resources"),
        runs_root=str(location / "runs"),
        source_profile=None,
    )
    legacy.pop("google_login_source")
    file.write_text(json.dumps(legacy))
    new = package.context_for(second, package.verify(second))
    repaired = json.loads(new.read_bytes())
    assert repaired["runs_root"] == old["runs_root"]
    assert repaired["google_login_source"] == "terminal"
    assert (
        Path(repaired["resource_root"]) / repaired["source_profile"] / "index"
    ).read_text() == "synthetic"
    assert package.context_for(second, package.verify(second)).read_bytes() == new.read_bytes()
