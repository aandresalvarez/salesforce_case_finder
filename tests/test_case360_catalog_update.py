"""Verified catalog updates keep earlier preparations and their access checks."""
import hashlib
import json
from pathlib import Path

import pytest

from casefinder.case360 import onboarding, package, preferences


def digest(data):
    return hashlib.sha256(data).hexdigest()


def snapshot(root, version, profile=b"same"):
    data = {name: b"{}" for name in ("metadata.json", "catalog.json", "prior.json", "lineage.json")}
    data.update({"profile.json": profile, "source_map.json": version.encode()})
    manifest = json.dumps({
        "schema": "case360_resource_snapshot/1", "profile_sha256": digest(profile),
        "files": {name: digest(value) for name, value in data.items()},
    }).encode()
    key = digest(manifest)
    (root / key).mkdir(parents=True)
    for name, content in {**data, "manifest.json": manifest}.items():
        (root / key / name).write_bytes(content)
    return key


def release(root, label, base=None, profile=b"same"):
    inputs = root / "pilot-resources"
    key = snapshot(inputs, label, profile)
    route = b"synthetic"
    (inputs / "vertex_serving_route_verification.json").write_bytes(route)
    bootstrap = {"schema": "case360_pilot_bootstrap/1", "snapshot": key,
                 "route_sha256": digest(route)}
    if base:
        bootstrap["extends_catalog_snapshot"] = base
    (inputs / "bootstrap.json").write_text(json.dumps(bootstrap))
    (root / "build.json").write_text("{}")
    files = {f.relative_to(root).as_posix(): digest(f.read_bytes())
             for f in root.rglob("*") if f.is_file()}
    manifest = json.dumps({"schema": "case360_private_release/1", "channel": "private-beta",
                           "protocol": "case360.desktop/1", "release_id": label,
                           "files": files}).encode()
    (root / "release.json").write_bytes(manifest)
    target = package.install(root, digest(manifest))
    return target, package.context_for(target, package.verify(target)), key


def test_chained_catalog_upgrade_and_rollback_keep_account_and_original_sources(
        tmp_path, monkeypatch):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "tester"))
    old, first, a = release(tmp_path / "before", "before")
    onboarding.provision(old, first)
    package.activate(old)
    saved = json.loads(first.read_bytes())
    saved.update(google_account="tester@example.edu", google_login_source="terminal",
                 setup_access={"binding": ["tester@example.edu", saved["google_credentials"], a]},
                 tester_budget_file=str(tmp_path / "budget"))
    preferences.atomic_json(first, saved)
    original = first.read_bytes()
    chain = [a]
    for name in ("new", "next"):
        root, context, key = release(tmp_path / name, name, chain[-1])
        onboarding.provision(root, context)
        package.activate(root)
        chain.append(key)
        updated = json.loads(context.read_bytes())
        assert package.catalog_chain(updated) == chain
        for field in ("google_account", "google_credentials", "google_login_source",
                      "source_profile", "setup_access", "runs_root", "tester_budget_file",
                      "authorization_policy"):
            assert updated[field] == saved[field]
        for item in chain:
            f = Path(updated["resource_root"]) / item / "manifest.json"
            assert digest(f.read_bytes()) == item
        onboarding.provision(root, context)
        assert json.loads(context.read_bytes()) == updated
    package.activate(old)
    assert first.read_bytes() == original


@pytest.mark.parametrize("issue", ["other", "no-proof", "profile", "tamper", "link"])
def test_update_requires_an_exact_verified_base_and_unchanged_scope(tmp_path, monkeypatch, issue):
    monkeypatch.setenv("CASE360_DATA_ROOT", str(tmp_path / "tester"))
    root, first, a = release(tmp_path / "first", "first")
    onboarding.provision(root, first)
    package.activate(root)
    base = {"other": "f" * 64, "no-proof": None}.get(issue, a)
    new, context, _ = release(tmp_path / "next", "next", base,
                              b"changed" if issue == "profile" else b"same")
    prior = json.loads(context.read_bytes())
    source = Path(prior["resource_root"]) / a / "source_map.json"
    if issue == "tamper":
        source.write_bytes(b"changed")
    if issue == "link":
        source.rename(tmp_path / "outside")
        source.symlink_to(tmp_path / "outside")
    if issue in {"other", "no-proof"}:
        onboarding.provision(new, context)
    else:
        with pytest.raises(onboarding.SetupError):
            onboarding.provision(new, context)
    assert json.loads(context.read_bytes()) == prior
    assert package.catalog_chain(prior) == [a]


def test_unsafe_and_cyclic_catalog_chains_cannot_be_migrated():
    for invalid in (["../x"], ["a" * 64], [None], ["b" * 64] * 2, "x" * 64):
        with pytest.raises(ValueError):
            package.catalog_chain({"source_profile": "a" * 64, "catalog_updates": invalid})
