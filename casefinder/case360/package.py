"""Local private packages with explicit integrity checks and side-by-side runtimes."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
import uuid
from pathlib import Path

from . import platforms
from .preferences import atomic_json, data_root


def read_manifest(root: Path, expected: str | None = None) -> dict:
    raw = (root / "release.json").read_bytes()
    if expected is not None and hashlib.sha256(raw).hexdigest() != expected:
        raise ValueError("Package manifest does not match the private channel digest.")
    manifest = json.loads(raw)
    if (manifest.get("schema") != "case360_private_release/1"
            or manifest.get("channel") != "private-beta"
            or manifest.get("protocol") != "case360.desktop/1"
            or not re.fullmatch(r"[a-zA-Z0-9._-]{1,100}", manifest.get("release_id", ""))):
        raise ValueError("Incompatible private beta package.")
    return manifest


def verify(root: Path, expected: str | None = None) -> dict:
    root = root.resolve(strict=True)
    manifest = read_manifest(root, expected)
    actual = set()
    links = {}
    for file in platforms.payload_files(root):
        if platforms.is_link(file):
            name = file.relative_to(root).as_posix()
            target = manifest.get("links", {}).get(name, "")
            if (not target or Path(target).is_absolute()
                    or not file.resolve(strict=True).is_relative_to(root)
                    or file.resolve() != (file.parent / target).resolve()):
                raise ValueError("A release link may not leave its package.")
            links[name] = target
            continue
        if file.is_file() and file != root / "release.json":
            actual.add(file.relative_to(root).as_posix())
    if actual != set(manifest["files"]) or links != manifest.get("links", {}):
        raise ValueError("Package file inventory changed.")
    for name, expected_hash in manifest["files"].items():
        file = root / name
        if file.resolve() != file or not file.is_relative_to(root):
            raise ValueError("Package path escapes its root.")
        if hashlib.sha256(file.read_bytes()).hexdigest() != expected_hash:
            raise ValueError("Package content changed: " + name)
    return manifest


def _retained_history(old: dict) -> Path:
    """Reuse the tester's managed store and its writer lock across compatible releases."""
    base = data_root().resolve()
    shared = base / "runs"
    value = old.get("runs_root")
    if not value:
        return shared
    candidate = Path(value)
    legacy = candidate.parent.parent == base / "installations" and candidate.name == "runs"
    if (candidate == shared or legacy) and candidate.resolve() == candidate:
        return candidate
    raise ValueError("The previous release's history location could not be verified.")


def catalog_chain(context: dict) -> list[str]:
    """The first digest is the explicit setup selection, the last is for new work."""
    base = context.get("source_profile")
    updates = context.get("catalog_updates", [])
    if not base and not updates:
        return []
    if not isinstance(updates, list):
        raise ValueError("Invalid catalog history.")
    chain = [base, *updates]
    if (any(not isinstance(v, str) or not re.fullmatch(r"[a-f0-9]{64}", v) for v in chain)
            or len(set(chain)) != len(chain)):
        raise ValueError("Invalid saved source snapshot.")
    return chain


def _carry_sources(old: dict, old_location: Path, target: Path) -> dict:
    snapshot = old.get("source_profile")
    if not snapshot:
        return {}
    chain = catalog_chain(old)
    source = Path(old["resource_root"])
    if source != old_location / "resources" or source != source.resolve():
        raise ValueError("Cannot verify the previous release's source directory.")
    history = old.get("precedent_snapshot")
    paths = [*chain, "vertex_serving_route_verification.json"]
    if history:
        if not re.fullmatch(r"history/[a-zA-Z0-9_-]+\.sqlite", history):
            raise ValueError("Invalid saved history location.")
        paths.append(history)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    if target != target.resolve():
        raise ValueError("Invalid new source directory.")
    for name in paths:
        src, dest = source / name, target / name
        if src != src.resolve() or dest != dest.resolve():
            raise ValueError("Cannot migrate a linked source.")
        if not src.exists():
            if name != "vertex_serving_route_verification.json":
                raise ValueError("Saved source is unavailable: " + name)
            continue
        if src.is_dir() and any(p.is_symlink() for p in src.rglob("*")):
            raise ValueError("Source snapshot contains links.")
        if not dest.exists():
            dest.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            with tempfile.TemporaryDirectory(dir=dest.parent) as staging:
                staged = Path(staging) / "source"
                if src.is_dir():
                    shutil.copytree(src, staged)
                else:
                    shutil.copy2(src, staged)
                staged.rename(dest)
    return {k: old[k] for k in ("source_profile", "catalog_updates", "cohort_ontology_mode",
            "historical_condition", "precedent_snapshot", "history_setup",
            "setup_access", "setup_reauth") if k in old}


def _resume_legacy_install(location: Path, current: dict) -> dict:
    """Case Finder 2.2.2 created an empty per-release context before opening the ZIP."""
    if (
        current.get("source_profile")
        or not current.get("authorization_policy", {}).get("live_enabled")
        or current.get("runs_root") != str(location / "runs")
        or location / "runs" != (location / "runs").resolve()
        or ((location / "runs").exists() and any((location / "runs").iterdir()))
    ):
        return current
    compatible = {}
    for file in location.parent.glob("*/context.json"):
        if file.parent == location or file != file.resolve():
            continue
        old = json.loads(file.read_bytes())
        if (
            not old.get("source_profile")
            or old.get("authorization_policy") != current["authorization_policy"]
            or any(
                old.get(k) != current.get(k)
                for k in ("google_account", "google_credentials", "tester_budget_file")
            )
        ):
            continue
        runs = _retained_history(old)
        if not runs.is_dir() or not any(runs.glob("run-*/preparation.json")):
            continue
        identity = (runs, tuple(catalog_chain(old)), old.get("historical_condition"),
                    old.get("cohort_ontology_mode"), old.get("precedent_snapshot"),
                    old.get("google_login_source"))
        compatible[identity] = (old, file.parent, runs)
    if len(compatible) > 1:
        raise ValueError(
            "Multiple previous histories match this account. Select the previous beta in Settings."
        )
    if not compatible:
        return current
    old, old_location, runs = next(iter(compatible.values()))
    retained = _carry_sources(old, old_location, location / "resources")
    if "google_login_source" in old:
        retained["google_login_source"] = old["google_login_source"]
    return {**current, **retained, "runs_root": str(runs)}


def context_for(root: Path, manifest: dict) -> Path:
    root = root.resolve(strict=True)
    location = data_root() / "installations" / manifest["release_id"]
    context = location / "context.json"
    previous = json.loads(context.read_text()) if context.exists() else {}
    if previous.get("engine_root") == str(root / "engine"):
        repaired = _resume_legacy_install(location, previous)
        if repaired != previous:
            atomic_json(context, repaired)
        return context
    runs = _retained_history(previous)
    # Source snapshots belong to each build. The writer-locked history belongs to the tester.
    if not previous and (data_root() / "active-release.json").is_file():
        active = json.loads((data_root() / "active-release.json").read_text())
        old_release = read_manifest(Path(active["root"]), active["manifest_sha256"])["release_id"]
        old_context = data_root() / "installations" / old_release / "context.json"
        if old_context.is_file():
            old = json.loads(old_context.read_text())
            runs = _retained_history(old)
            previous = {
                key: old[key]
                for key in (
                    "google_account",
                    "google_credentials",
                    "google_login_source",
                    "authorization_policy",
                    "tester_budget_file",
                )
                if key in old
            }
            previous.update(_carry_sources(old, old_context.parent, location / "resources"))
    build = root / "build.json"
    value = {
        **previous,
        "schema": "case360_runtime_context/1",
        "engine_root": str(root / "engine"),
        "node_executable": str(platforms.node_path(root)),
        "python_executable": str(platforms.python_path(root)),
        "resource_root": str(location / "resources"),
        "runs_root": str(runs),
        "installation_id": "release-"
        + hashlib.sha256(manifest["release_id"].encode()).hexdigest()[:32],
        "runtime_manifest": str(build),
        "runtime_manifest_sha256": hashlib.sha256(build.read_bytes()).hexdigest(),
        "source_profile": previous.get("source_profile"),
        "authorization_policy": previous.get(
            "authorization_policy", {"live_enabled": False, "max_paid_usd": 0}
        ),
    }
    atomic_json(context, value)
    return context


def install(source: Path, expected: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{64}", expected):
        raise ValueError("Supply the manifest SHA256 from the private delivery channel.")
    manifest = verify(source, expected)
    if manifest.get("platform") and manifest["platform"] != platforms.target():
        raise ValueError("This package is for a different operating system or processor.")
    # Short Windows paths leave room for the bundled SDK's nested modules even
    # on machines which have not enabled the system-wide long-path policy.
    folder = data_root() / ("r" if os.name == "nt" else "releases")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    if folder.resolve() != folder:
        raise ValueError("Release storage must not contain links.")
    name = hashlib.sha256(manifest["release_id"].encode()).hexdigest()[:16] \
        if os.name == "nt" else manifest["release_id"]
    target = folder / name
    if target.exists():
        verify(target, expected)
        return target
    temporary = folder / (".install-" + uuid.uuid4().hex)
    try:
        platforms.copy_payload(source, temporary, manifest.get("links", {}))
        verify(temporary, expected)
        # Windows junctions are absolute. Recreate them after moving the stage.
        if os.name == "nt":
            for name in manifest.get("links", {}):
                os.rmdir(temporary / name)
        os.rename(temporary, target)
        platforms.restore_links(target, manifest.get("links", {}))
    finally:
        if temporary.exists():
            shutil.rmtree(temporary)
    context_for(target, manifest)
    return target


def installed() -> list[Path]:
    roots = {p for name in ("releases", "r") for p in (data_root() / name).glob("*")
             if (p / "release.json").is_file()}
    # Include the original app bundle so the first update can roll back to it.
    for context in (data_root() / "installations").glob("*/context.json"):
        try:
            root = Path(json.loads(context.read_text())["engine_root"]).parent
            release = json.loads((root / "release.json").read_text())
            if root.is_absolute() and release["release_id"] == context.parent.name:
                roots.add(root)
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return sorted(roots)


def activate(root: Path) -> None:
    manifest = verify(root)
    context_for(root, manifest)
    atomic_json(data_root() / "active-release.json", {"root": str(root.resolve()),
                "manifest_sha256": hashlib.sha256(
                    (root / "release.json").read_bytes()).hexdigest()})


def configure(context: Path, snapshot: str, principal: str, cap: float, route: str,
              *, model_profile: str | None = None) -> None:
    value = json.loads(context.read_text())
    if snapshot and not re.fullmatch(r"[a-f0-9]{64}", snapshot):
        raise ValueError("Choose a verified resource snapshot SHA256.")
    policy = {"live_enabled": False, "max_paid_usd": 0}
    if model_profile not in (None, "neon_xhigh"):
        raise ValueError("Unknown pilot model profile.")
    if cap:
        if not (
            snapshot
            and re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", principal)
            and 0 < cap <= 1000
            and re.fullmatch(r"[a-f0-9]{64}", route)
        ):
            raise ValueError("Live preparation needs a snapshot, account, route proof and budget.")
        policy = {
            "live_enabled": True,
            "max_paid_usd": cap,
            "expected_principal": principal,
            "bigquery_job_project": "som-rit-phi-starr-trek",
            "route_verification_sha256": route,
        }
        previous = value.get("authorization_policy", {})
        if model_profile == "neon_xhigh" or (previous.get("model_profile") == "neon_xhigh"
                and previous.get("expected_principal") == principal
                and previous.get("route_verification_sha256") == route):
            policy["model_profile"] = "neon_xhigh"
    if (snapshot or None) != value.get("source_profile"):
        value.pop("catalog_updates", None)
    value.update(source_profile=snapshot or None, authorization_policy=policy)
    if principal:
        from . import budgets

        limits = budgets.ensure(principal, cap)
        budgets.save(principal, limits["total_usd"], cap)
        value["tester_budget_file"] = str(budgets.database())
    atomic_json(context, value)
