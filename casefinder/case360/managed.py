"""Serialized private delivery. A release switch never moves a study or its ledger."""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import shutil
from collections.abc import Iterator
from pathlib import Path

from . import channel, delivery, onboarding, package, platforms, preferences, window
from .channel import DeliveryError, Pin, Progress


@contextlib.contextmanager
def _exclusive() -> Iterator[Path]:
    root = preferences.data_root()
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock = root / "delivery.lock"
    if lock.resolve() != lock:
        raise DeliveryError("The private installation folder could not be verified.")
    with lock.open("a+b") as handle:
        try:
            if os.name == "nt":
                import msvcrt
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise DeliveryError("An installation is in progress. Please wait.") from None
        yield root


def _read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def _restore(root: Path) -> None:
    journal = root / "pending-delivery.json"
    if not journal.is_file():
        return
    tx = _read(journal)
    active = root / "active-release.json"
    if active.is_file() and _read(active) == tx["next"]:
        if tx["previous"]:
            old = tx["previous"]
            package.read_manifest(Path(old["root"]), old["manifest_sha256"])
            preferences.atomic_json(active, old)
        else:
            active.unlink()
    journal.unlink()


def _payload_path(root: Path, pin: Pin) -> Path:
    if os.name == "nt":
        return root / "r" / hashlib.sha256(pin.release.encode()).hexdigest()[:16]
    return root / "releases" / pin.release


def _prune(root: Path, keep: set[Path]) -> None:
    """Only remove verified, installer-owned executable trees. Stores live outside these."""
    folder = root / ("r" if os.name == "nt" else "releases")
    if folder.resolve() != folder:
        return
    for candidate in folder.glob("*"):
        if candidate in keep or candidate.resolve() != candidate or not candidate.is_dir():
            continue
        try:
            m = package.read_manifest(candidate)
            if candidate != _payload_path(root, Pin(m["release_id"], "", "", 0)):
                continue
            package.verify(candidate)
            # Never follow Windows junctions or remove a nested installation/user store.
            if any((candidate / s).exists() for s in ("runs", "context.json", "resources")):
                continue
            if os.name == "nt":
                from ..windows_update import running
                if running(candidate):
                    continue
            shutil.rmtree(candidate)
        except (OSError, ValueError, KeyError, TypeError):
            continue  # Leave anything unrecognized, changed, or busy for the owner.


def _prepare(target: Path, context_file: Path) -> None:
    """Support upgrading a personal pre-pilot profile without inheriting its model receipt."""
    if not (target / "pilot-resources/bootstrap.json").is_file():
        return
    settings = onboarding.pilot(target)
    if not settings or "route_sha256" not in settings:
        raise DeliveryError("The private release is missing its setup record.")
    context = _read(context_file)
    resources = Path(context["resource_root"])
    if resources != context_file.parent / "resources" or resources.resolve() != resources:
        raise DeliveryError("Cannot verify the installed resources.")
    name = "vertex_serving_route_verification.json"
    installed = resources / name
    supplied = target / "pilot-resources" / name
    digest = settings["route_sha256"]
    if delivery._digest(supplied) != digest or installed.is_symlink():
        raise DeliveryError("The release's model record cannot be verified.")
    policy = context["authorization_policy"]
    if installed.exists() and delivery._digest(installed) != digest:
        old = _read(installed)
        new = _read(supplied)
        if (old.get("status") != "verified" or new.get("status") != "verified"
                or any(old.get(k) != new.get(k) or not new.get(k) for k in
                       ("location", "serving_project", "quota_project"))
                or (policy["live_enabled"] and
                    policy.get("route_verification_sha256") != delivery._digest(installed))):
            raise DeliveryError("Cannot migrate an unverified account or project.")
        # A copy was carried from an earlier release. Preserve it in the new installation too.
        archived = resources / (delivery._digest(installed) + ".previous-route")
        if archived.exists() and delivery._digest(archived) != delivery._digest(installed):
            raise DeliveryError("A previous model receipt needs review.")
        os.replace(installed, archived)
    onboarding.provision(target, context_file)
    context = _read(context_file)
    binding = context["authorization_policy"]
    if binding["live_enabled"] and binding.get("route_verification_sha256") != digest:
        # Only migrate a verified existing route with the same account and project.
        previous = binding.get("route_verification_sha256", "")
        if (len(previous) != 64 or not all(c in "0123456789abcdef" for c in previous)
                or delivery._digest(resources / (previous + ".previous-route")) != previous
                or context.get("google_account", binding.get("expected_principal"))
                != binding.get("expected_principal")):
            raise DeliveryError("The saved model account needs review.")
        proof = _read(installed)
        if (proof.get("pilot_model_profile") != "neon_xhigh"
                or not {"gemini-4-neon", "gemini-4-argon"} <= set(proof.get("models", []))
                or delivery._digest(installed) != digest):
            raise DeliveryError("The release's model profile could not be verified.")
        binding.update(route_verification_sha256=digest, model_profile="neon_xhigh")
        preferences.atomic_json(context_file, context)


def _commit(root: Path, old: dict | None, target: Path, pin: Pin,
            report: Progress, launch: bool) -> str:
    manifest = package.verify(target, pin.manifest)
    if manifest["release_id"] != pin.release or manifest.get("platform") != platforms.target():
        raise DeliveryError("Choose the package for this computer.")
    context = package.context_for(target, manifest)
    _prepare(target, context)
    marker = root / "pending-delivery.json"
    active = {"root": str(target), "manifest_sha256": pin.manifest}
    preferences.atomic_json(marker, {"previous": old, "next": active})
    result = "installed"
    try:
        preferences.atomic_json(root / "active-release.json", active)
        if launch:
            report("Opening Case 360 Beta…")
            result = delivery.open_beta(confirm=True)
            if result != "opened":
                raise DeliveryError("Close the previous beta and retry the update.")
        if old and old != active:
            preferences.atomic_json(root / "recovery-release.json", old)
        marker.unlink()
    except BaseException:
        _restore(root)
        raise
    keep = {target}
    recovery = root / "recovery-release.json"
    if recovery.is_file():
        keep.add(Path(_read(recovery)["root"]))
    with contextlib.suppress(OSError):
        _prune(root, keep)
    return result


def _ensure(root: Path, report: Progress, archive: Path | None) -> str:
    _restore(root)
    pin = channel.PINS.get(platforms.target())
    if not pin:
        raise DeliveryError("Case 360 Beta requires an Apple Silicon Mac or Windows x64.")
    pointer = root / "active-release.json"
    old = _read(pointer) if pointer.is_file() else None
    current = delivery.selected(verify_payload=False) if old else None
    if current:
        if focused := window.existing(current):
            if archive:
                raise DeliveryError("Close Case 360 Beta before installing a recovery package.")
            return focused
        if not archive and old["manifest_sha256"] == pin.manifest:
            # No authentication, remote lookup or download on a normal launch.
            if (root / "installations" / pin.release / "context.json").is_file():
                ctx = root / "installations" / pin.release / "context.json"
                route_file = current / "pilot-resources/bootstrap.json"
                if route_file.is_file() and _read(ctx)["authorization_policy"].get("live_enabled") \
                        and _read(ctx)["authorization_policy"].get(
                            "route_verification_sha256") != _read(route_file).get("route_sha256"):
                    package.verify(current, pin.manifest)
                    _prepare(current, ctx)
            return delivery.open_beta() or "starting"
        if not archive and not channel.STORE:
            return delivery.open_beta() or "starting"
    target = _payload_path(root, pin)
    cached = None
    if archive or not target.is_dir():
        if archive is None:
            cached = channel.obtain(pin, report)
            archive = cached
        report("Checking and installing Case 360 Beta…")
        target = delivery.install_archive(archive, pin=pin, activate=False)
    else:
        report("Verifying the installed components…")
    result = _commit(root, old, target, pin, report, launch=cached is not None or archive is None)
    if cached:
        with contextlib.suppress(OSError):
            cached.unlink()
    return result


def start(report: Progress) -> str:
    with _exclusive() as root:
        return _ensure(root, report, None)


def recover(archive: Path) -> None:
    with _exclusive() as root:
        _ensure(root, lambda _message: None, archive)
