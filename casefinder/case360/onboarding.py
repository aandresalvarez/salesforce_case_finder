"""Private pilot setup with explicitly verified tester credentials and included resources."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shutil
import time
import uuid
from pathlib import Path

from . import package, platforms, preferences, terminal


class SetupError(ValueError):
    """A message safe to show without provider diagnostics or credentials."""


class SignInRequired(SetupError):
    """The account provider requires an interactive sign-in."""


def _expired(message: str) -> bool:
    return any(marker in message.lower() for marker in (
        "reauth", "invalid_grant", "invalid_rapt", "expired or revoked", "no active account"
    ))


_login_process: asyncio.subprocess.Process | None = None
_login_lock = asyncio.Lock()
_login_cancelled = False
_CLOUD_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
# A cloud-only refreshed token may omit the email needed for identity checks.
_SCOPES = [_CLOUD_SCOPE, "https://www.googleapis.com/auth/userinfo.email"]


def bundle_root() -> Path | None:
    raw = os.environ.get("CASE360_BUNDLE_ROOT")
    return Path(raw).resolve(strict=True) if raw else None


def pilot(root: Path | None = None) -> dict | None:
    root = root or bundle_root()
    file = root / "pilot-resources/bootstrap.json" if root else None
    if not file or not file.is_file():
        return None
    value = json.loads(file.read_text())
    if (
        value.get("schema") != "case360_pilot_bootstrap/1"
        or not re.fullmatch(r"[a-f0-9]{64}", value.get("snapshot", ""))
        or not re.fullmatch(r"[a-f0-9]{64}", value.get("route_sha256", ""))
    ):
        raise SetupError("The private pilot resources are incompatible. Reinstall this beta.")
    if "extends_catalog_snapshot" in value:
        parent = value["extends_catalog_snapshot"]
        if (not isinstance(parent, str) or not re.fullmatch(r"[a-f0-9]{64}", parent)
                or parent == value["snapshot"]):
            raise SetupError("Invalid catalog update. Check the private package.")
    if "development_history" in value:
        history = value["development_history"]
        if (
            not isinstance(history, dict)
            or set(history) != {"snapshot_id", "sha256"}
            or not all(
                isinstance(v, str) and re.fullmatch(r"[a-f0-9]{64}", v) for v in history.values()
            )
        ):
            raise SetupError(
                "The development history package is incompatible. Reinstall this beta."
            )
    return value


def _catalog_scope(resources: Path, version: str) -> dict:
    """Check local bytes against the two digests pinned by the verified release."""
    folder = resources / version
    manifest = folder / "manifest.json"
    if manifest.resolve() != manifest or not manifest.is_file():
        raise SetupError("The installed catalog manifest cannot be verified.")
    raw = manifest.read_bytes()
    if hashlib.sha256(raw).hexdigest() != version:
        raise SetupError("The installed catalog manifest changed.")
    data = json.loads(raw)
    files = data["files"]
    required = {"profile.json", "source_map.json", "metadata.json", "catalog.json",
                "prior.json", "lineage.json"}
    if (data.get("schema") != "case360_resource_snapshot/1"
            or not required <= files.keys() <= required | {"epic.json", "starr.json"}
            or files["profile.json"] != data.get("profile_sha256")):
        raise SetupError("Invalid catalog inventory.")
    for name, expected in files.items():
        item = folder / name
        if item.resolve() != item or not item.is_file():
            raise SetupError("A catalog resource is missing or linked.")
        digest = hashlib.sha256()
        with item.open("rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
        if digest.hexdigest() != expected:
            raise SetupError("A catalog resource changed. Check the private update.")
    return {k: v for k, v in files.items() if k != "source_map.json"}


def provision(root: Path, context_file: Path) -> None:
    """Use only a release-verified extension of the exact active source inventory."""
    settings = pilot(root)
    if not settings:
        return
    context = json.loads(context_file.read_text())
    source = root / "pilot-resources"
    resources = Path(context["resource_root"])
    resources.mkdir(parents=True, exist_ok=True, mode=0o700)
    if resources.resolve() != resources:
        raise SetupError("Resource storage must not contain links.")
    snapshot = settings["snapshot"]
    target = resources / snapshot
    if target.resolve() != target:
        raise SetupError("Resource storage must not contain links.")
    if not target.exists():
        temporary = resources / (".setup-" + uuid.uuid4().hex)
        shutil.copytree(source / snapshot, temporary)
        temporary.rename(target)
    route_name = "vertex_serving_route_verification.json"
    route = resources / route_name
    if not route.exists():
        route.write_bytes((source / route_name).read_bytes())
        route.chmod(0o600)
    chain = package.catalog_chain(context)
    if not chain:
        context["source_profile"] = snapshot
    elif chain[-1] == settings.get("extends_catalog_snapshot") and snapshot not in chain:
        # Keep the original access binding and every saved authorization. New
        # preparations use the extension, resumed ones select their pinned digest.
        if _catalog_scope(resources, chain[-1]) != _catalog_scope(resources, snapshot):
            raise SetupError("A catalog update cannot change the source profile or datasets.")
        context["catalog_updates"] = [*chain[1:], snapshot]
    # Missing explicit ADC must fail closed instead of falling back to a host account.
    if "google_credentials" not in context:
        context["google_credentials"] = str(preferences.data_root() / "google/pending")
    preferences.atomic_json(context_file, context)


def credential_environment(
    root: Path, directory: Path, *, terminal_account: str | None = None
) -> dict[str, str]:
    if not directory.is_absolute() or directory.resolve() != directory:
        raise SetupError("Google sign-in storage must not contain links.")
    if terminal_account is None and directory.is_relative_to(preferences.data_root() / "google"):
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        directory.chmod(0o700)
    names = ("HOME", "USER", "TMPDIR", "LANG", "LC_ALL", "SSL_CERT_FILE",
             "SystemRoot", "WINDIR", "COMSPEC", "PATHEXT", "USERPROFILE",
             "LOCALAPPDATA", "APPDATA", "TEMP", "TMP")
    return {
        **{k: os.environ[k] for k in names if k in os.environ},
        "PATH": os.pathsep.join([str(root / "google-cloud-sdk/bin"),
            str(Path(os.environ.get("SYSTEMROOT", "C:/Windows")) / "System32")]
            if os.name == "nt" else [str(root / "google-cloud-sdk/bin"),
                                    "/usr/bin", "/bin", "/usr/sbin", "/sbin"]),
        "CLOUDSDK_CONFIG": str(directory),
        **({"CLOUDSDK_CORE_ACCOUNT": terminal_account} if terminal_account else {}),
        "GOOGLE_APPLICATION_CREDENTIALS": str(directory / "application_default_credentials.json"),
        "CLOUDSDK_PYTHON": str(platforms.python_path(root)),
        "CLOUDSDK_PYTHON_SITEPACKAGES": "0",
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "CLOUDSDK_CORE_DISABLE_USAGE_REPORTING": "true",
        "CLOUDSDK_CORE_DISABLE_FILE_LOGGING": "true",
        "CLOUDSDK_COMPONENT_MANAGER_DISABLE_UPDATE_CHECK": "true",
    }


def runtime_environment(context: dict, root: Path) -> dict[str, str]:
    directory = context.get("google_credentials")
    return credential_environment(
        root, Path(directory), terminal_account=_terminal_account(context)
    ) if directory else {}


def _terminal_account(context: dict) -> str | None:
    if context.get("google_login_source") == "terminal":
        if not context.get("google_account"):
            raise SetupError("Connect your terminal account to continue.")
        return context["google_account"]
    # Older public wheels carry the selected account and credential directory
    # across an update, but predate the source marker. External profiles still
    # belong to the tester. Pin the saved identity without changing the directory.
    directory = context.get("google_credentials")
    if directory and not Path(directory).is_relative_to(preferences.data_root() / "google"):
        return context.get("google_account")
    return None


async def cancel_login() -> None:
    global _login_cancelled
    _login_cancelled = True
    if _login_process is not None and _login_process.returncode is None:
        _login_process.terminate()
        try:
            await asyncio.wait_for(_login_process.wait(), 5)
        except TimeoutError:
            _login_process.kill()
            await _login_process.wait()


async def _capture(
    root: Path, directory: Path, *arguments: str, terminal_account: str | None = None
) -> str:
    process = await asyncio.create_subprocess_exec(
        *platforms.google_command(root),
        *arguments,
        env=credential_environment(root, directory, terminal_account=terminal_account),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        raw, diagnostic = await asyncio.wait_for(process.communicate(), 40)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if process.returncode:
        if _expired(diagnostic.decode(errors="replace")):
            raise SignInRequired("Reconnect your Google account to continue.")
        raise SetupError("Could not check Google sign-in. Check your connection and try again.")
    return raw.decode().strip()


def _verify_tokens(directory: Path, cli_token: str, expected: str) -> None:
    import google.auth
    import requests
    from google.auth.exceptions import RefreshError
    from google.auth.transport.requests import Request

    credentials, _ = google.auth.load_credentials_from_file(
        str(directory / "application_default_credentials.json"), scopes=_SCOPES
    )
    try:
        credentials.refresh(Request())
    except RefreshError as error:
        if _expired(str(error)):
            raise SignInRequired("Reconnect your Google account to continue.") from None
        raise SetupError("Google could not refresh your sign-in. Check your connection.") from None
    for token in (cli_token, credentials.token):
        response = requests.post(
            "https://oauth2.googleapis.com/tokeninfo",
            headers={"Authorization": "Bearer " + token},
            timeout=15,
            allow_redirects=False,
        )
        if response.status_code in (400, 401):
            raise SignInRequired("Reconnect your Google account to continue.")
        if response.status_code != 200:
            raise SetupError("Google could not verify this sign-in. Sign in again.")
        identity = response.json()
        actual = identity.get("email")
        if not isinstance(actual, str) or not actual:
            raise SetupError("Google did not return your account email. Sign in again.")
        if actual.lower() != expected.lower():
            raise SetupError(
                "Google returned a different account. Sign in with the email you entered."
            )
        if _CLOUD_SCOPE not in str(identity.get("scope", "")).split():
            raise SetupError(
                "Google Cloud access was not authorized. Sign in again and allow "
                "the requested Google Cloud access."
            )


async def _saved_sign_in(root: Path, email: str) -> Path | None:
    """Recover a completed browser grant only after verifying both identities.

    Search only this app's private stores, never the host's gcloud/ADC location.
    A failed verification cannot select an account or change the saved policy.
    """
    parent = preferences.data_root() / "google"
    if not parent.is_dir():
        return None
    candidates = [p for p in parent.iterdir()
                  if re.fullmatch(r"[a-f0-9]{32}", p.name) and not p.is_symlink()
                  and p.is_dir() and all((p / name).is_file() and not (p / name).is_symlink()
                    for name in ("credentials.db", "application_default_credentials.json"))]
    for directory in sorted(candidates, key=lambda p: p.stat().st_mtime, reverse=True)[:3]:
        if _login_cancelled:
            raise SetupError("Sign-in was cancelled. Your previous account is unchanged.")
        try:
            token = await _capture(root, directory, "auth", "print-access-token")
            await asyncio.to_thread(_verify_tokens, directory, token, email)
            return directory
        except Exception:  # noqa: BLE001 - no provider diagnostics or secrets leave this probe
            continue
    return None


async def _select_account(
    root: Path, context_file: Path, email: str, directory: Path, *, from_terminal: bool
) -> None:
    from .. import bq, cache
    from . import session

    await session.prepare_reconfigure()
    if _login_cancelled:
        raise SetupError("Sign-in was cancelled. Your previous account is unchanged.")
    context = json.loads(context_file.read_text())
    old = context.get("authorization_policy", {})
    if context.get("google_account") != email and (pilot(root) or {}).get("development_history"):
        for key in ("precedent_snapshot", "historical_condition", "history_setup"):
            context.pop(key, None)
    if old.get("expected_principal", "").lower() != email:
        context["authorization_policy"] = {"live_enabled": False, "max_paid_usd": 0}
    context.update(google_credentials=str(directory), google_account=email)
    if from_terminal:
        context["google_login_source"] = "terminal"
    else:
        context.pop("google_login_source", None)
    context.pop("setup_access", None)
    context.pop("setup_reauth", None)
    env = runtime_environment(context, root)
    preferences.atomic_json(context_file, context)
    if not from_terminal:
        os.environ.pop("CLOUDSDK_CORE_ACCOUNT", None)
    os.environ.update(env)
    with bq._CLIENT_LOCK:
        if bq._CLIENT is not None:
            bq._CLIENT.close()
            bq._CLIENT = None
    cache.clear_all()


async def use_terminal_account(context_file: Path) -> None:
    """Select the active local user only after both CLI and ADC identities agree."""
    global _login_cancelled
    root = bundle_root()
    if root is None:
        raise SetupError("Install the private tester package first.")
    if _login_lock.locked():
        raise SetupError("An account check is already in progress.")
    async with _login_lock:
        _login_cancelled = False
        try:
            directory, account = await asyncio.to_thread(terminal.profile, root)
        except terminal.TerminalError as error:
            raise SetupError(str(error)) from None
        if not re.fullmatch(r"[^\s@-][^\s@]*@[^\s@]+\.[^\s@]+", account):
            raise SetupError("Select your own work account in gcloud and try again.")
        try:
            token = await _capture(root, directory, "auth", "print-access-token",
                                   terminal_account=account)
            await asyncio.to_thread(_verify_tokens, directory, token, account)
        except SignInRequired:
            raise SignInRequired("Your terminal sign-in expired. Run " + terminal.LOGIN_COMMAND
                                 + " and try again.") from None
        except SetupError as error:
            raise SetupError(str(error) + " In Terminal, run " + terminal.LOGIN_COMMAND
                             + " with the same account.") from None
        await _select_account(root, context_file, account, directory, from_terminal=True)


async def sign_in(email: str, context_file: Path) -> None:
    global _login_process, _login_cancelled
    email = email.strip().lower()
    if email.startswith("-") or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise SetupError("Enter your own work email address.")
    if _login_lock.locked():
        raise SetupError("A sign-in is already open. Finish or cancel it first.")
    root = bundle_root()
    if root is None or not Path(platforms.google_command(root)[-1]).is_file():
        raise SetupError("Install the tester package that includes Google sign-in.")
    async with _login_lock:
        _login_cancelled = False
        try:
            directory = await _saved_sign_in(root, email)
            if _login_cancelled:
                raise SetupError("Sign-in was cancelled. Your previous account is unchanged.")
            if directory is None:
                directory = preferences.data_root() / "google" / uuid.uuid4().hex
                _login_process = await asyncio.create_subprocess_exec(
                    *platforms.google_command(root),
                    "auth",
                    "login",
                    email,
                    "--update-adc",
                    "--force",
                    "--quiet",
                    "--brief",
                    env=credential_environment(root, directory),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL,
                )
                code = await asyncio.wait_for(_login_process.wait(), 600)
                if code:
                    raise SetupError(
                        "Sign-in was cancelled or could not complete. Your saved work is unchanged."
                    )
                token = await _capture(root, directory, "auth", "print-access-token")
                await asyncio.to_thread(_verify_tokens, directory, token, email)
            await _select_account(root, context_file, email, directory, from_terminal=False)
        except TimeoutError:
            await cancel_login()
            raise SetupError(
                "Sign-in timed out. Select Sign in with Google to try again."
            ) from None
        except asyncio.CancelledError:
            await cancel_login()
            raise
        finally:
            _login_process = None


def pilot_model(context: dict, settings: dict) -> str | None:
    """Only an explicit selection in the private package may set a fresh model profile."""
    root = bundle_root()
    name = "vertex_serving_route_verification.json"
    if not root:
        return None
    original = root / "pilot-resources" / name
    if not original.is_file():
        raise SetupError("The pilot is missing its model routing record.")
    data = original.read_bytes()
    proof = json.loads(data)
    if "pilot_model_profile" not in proof:
        return None
    stored = Path(context["resource_root"]) / name
    if (
        proof["pilot_model_profile"] != "neon_xhigh"
        or proof.get("status") != "verified"
        or not isinstance(proof.get("models"), list)
        or not {"gemini-4-neon", "gemini-4-argon"}.issubset(proof["models"])
        or hashlib.sha256(data).hexdigest() != settings["route_sha256"]
        or not stored.is_file() or stored.resolve() != stored or stored.read_bytes() != data
    ):
        raise SetupError(
            "The pilot model and installed routing record do not match. Check the private update."
        )
    return "neon_xhigh"


def save_budget(context_file: Path, cap: float) -> None:
    context = json.loads(context_file.read_text())
    settings = pilot()
    if not settings or not context.get("google_account"):
        raise SetupError("Sign in with your own Google account first.")
    package.configure(
        context_file,
        context["source_profile"],
        context["google_account"],
        cap,
        settings["route_sha256"],
        model_profile=pilot_model(context, settings) if cap else None,
    )


async def check_access(context_file: Path) -> list[dict]:
    context = json.loads(context_file.read_text())
    context.pop("setup_access", None)
    preferences.atomic_json(context_file, context)
    root = bundle_root()
    settings = pilot(root)
    if root is None or not settings or not context.get("google_account"):
        raise SetupError("Sign in with your own Google account first.")
    directory = Path(context["google_credentials"])
    try:
        token = await _capture(root, directory, "auth", "print-access-token",
                               terminal_account=_terminal_account(context))
        await asyncio.to_thread(_verify_tokens, directory, token, context["google_account"])
    except SignInRequired:
        _remember_expiry(context_file, context)
        raise
    try:
        checks = await asyncio.to_thread(_access_probes, root, settings, token)
    except SignInRequired:
        _remember_expiry(context_file, context)
        raise
    current = json.loads(context_file.read_text())
    if (
        _access_binding(current) == _access_binding(context)
        and checks
        and all(c["passed"] for c in checks)
    ):
        current.pop("setup_reauth", None)
        current["setup_access"] = {
            "binding": _access_binding(context),
            "checked_at": time.time(),
            "checks": checks,
        }
        preferences.atomic_json(context_file, current)
    return checks


def _access_binding(context: dict) -> list:
    return [context.get(k) for k in ("google_account", "google_credentials", "source_profile")]


def _remember_expiry(context_file: Path, attempted: dict) -> None:
    current = json.loads(context_file.read_text())
    binding = _access_binding(current)[:2]
    if binding == _access_binding(attempted)[:2]:
        current["setup_reauth"] = binding
        current.pop("setup_access", None)
        preferences.atomic_json(context_file, current)


def needs_sign_in(context: dict) -> bool:
    return bool(
        context.get("google_account")
        and context.get("setup_reauth") == _access_binding(context)[:2]
    )


def access_ready(context: dict) -> bool:
    proof = context.get("setup_access", {})
    checks = proof.get("checks", [])
    age = time.time() - proof.get("checked_at", 0)
    return bool(
        context.get("google_account")
        and not needs_sign_in(context)
        and checks
        and all(c["passed"] for c in checks)
        and proof.get("binding") == _access_binding(context)
        and 0 <= age < 3600
    )


def _history_name(email: str, snapshot: str) -> str:
    key = hashlib.sha256((email.lower() + "\0" + snapshot).encode()).hexdigest()
    return "history/" + key[:40] + ".sqlite"


def history_ready(context: dict, settings: dict | None) -> bool:
    history = (settings or {}).get("development_history")
    if not history:
        return True
    email = context.get("google_account")
    if not email or needs_sign_in(context):
        return False
    name = _history_name(email, history["snapshot_id"])
    path = Path(context["resource_root"]) / name
    return bool(
        context.get("history_setup") == {"account": email, "snapshot_id": history["snapshot_id"]}
        and context.get("historical_condition") == "history_enriched"
        and context.get("cohort_ontology_mode") == "guided_v2"
        and context.get("precedent_snapshot") == name
        and path.is_file()
        and path == path.resolve()
    )


async def _sync_history(
    root: Path, context: dict, recipe: Path, target: Path, project: str
) -> dict:
    directory = Path(context["google_credentials"])
    token = await _capture(root, directory, "auth", "print-access-token",
                           terminal_account=_terminal_account(context))
    await asyncio.to_thread(_verify_tokens, directory, token, context["google_account"])
    command = root / "engine/desktop_bridge/history_release.py"
    process = await asyncio.create_subprocess_exec(
        str(platforms.python_path(root)),
        "-E",
        "-s",
        "-B",
        str(command),
        str(recipe),
        str(target),
        env=runtime_environment(context, root),
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        message = json.dumps({"token": token, "project": project}).encode()
        raw, _ = await asyncio.wait_for(process.communicate(message), 240)
    except BaseException:
        if process.returncode is None:
            process.kill()
            await process.wait()
        raise
    if process.returncode == 3:
        raise SetupError("Your account needs read access to the Case 360 development history.")
    if process.returncode == 4:
        raise SetupError(
            "The documents differ from this pilot. Check your history access or update the beta."
        )
    if process.returncode:
        raise SetupError("Could not prepare development history. Check your connection.")
    return json.loads(raw)


async def prepare_history(context_file: Path) -> None:
    root = bundle_root()
    settings = pilot(root)
    history = (settings or {}).get("development_history")
    if not history:
        return
    context = json.loads(context_file.read_text())
    if not access_ready(context):
        raise SetupError("Select Check my access to prepare development history.")
    recipe = root / "pilot-resources/development-history.json"
    if hashlib.sha256(recipe.read_bytes()).hexdigest() != history["sha256"]:
        raise SetupError("The development history package has changed. Reinstall this beta.")
    email = context["google_account"]
    name = _history_name(email, history["snapshot_id"])
    target = Path(context["resource_root"]) / name
    if not target.is_absolute() or target != target.resolve():
        raise SetupError("History storage must be a private directory without links.")
    try:
        receipt = await _sync_history(
            root, context, recipe, target, settings["bigquery_job_project"]
        )
    except SignInRequired:
        _remember_expiry(context_file, context)
        raise
    except (TimeoutError, OSError) as error:
        raise SetupError(
            "History setup could not finish. Check your network and disk space."
        ) from error
    current = json.loads(context_file.read_text())
    if not access_ready(current) or _access_binding(current) != _access_binding(context):
        raise SetupError("Your sign-in or sources changed. Check access for the current account.")
    if (
        receipt.get("snapshot_id") != history["snapshot_id"]
        or not target.is_file()
        or target.resolve() != target
    ):
        raise SetupError("The development history version could not be verified.")
    current.update(
        history_setup={"account": email, "snapshot_id": history["snapshot_id"]},
        precedent_snapshot=name,
        historical_condition="history_enriched",
        cohort_ontology_mode="guided_v2",
    )
    preferences.atomic_json(context_file, current)


def complete_setup(context_file: Path) -> None:
    from . import budgets

    context = json.loads(context_file.read_text())
    if not access_ready(context):
        raise SetupError("Select Check my access to finish setup.")
    if not history_ready(context, pilot()):
        raise SetupError("Prepare development history with your work account to finish setup.")
    cap = context.get("authorization_policy", {}).get("max_paid_usd", 0)
    settings = budgets.ensure(context["google_account"], cap or budgets.DEFAULT_REQUEST)
    save_budget(context_file, settings["request_usd"])
    profile = preferences.read()
    preferences.save(
        profile["analyst"] or context["google_account"],
        profile["environment"] or "Private pilot",
        profile["runtime_context"],
    )


def _project_permissions(project: str, token: str) -> dict:
    """Repeat only the read-only IAM probe, never the BigQuery job or a model call."""
    import random

    import requests

    wanted = ["aiplatform.endpoints.predict", "serviceusage.services.use"]
    url = f"https://cloudresourcemanager.googleapis.com/v1/projects/{project}:testIamPermissions"
    check = {"name": "Model project permissions", "passed": False}
    for attempt in range(4):
        response = requests.post(
            url,
            headers={"Authorization": "Bearer " + token},
            json={"permissions": wanted},
            timeout=20,
            allow_redirects=False,
        )
        if response.status_code not in {429, 500, 502, 503, 504}:
            break
        if attempt == 3:
            break
        # Honor a short Retry-After. Leave a longer or date-based wait to the user.
        after = getattr(response, "headers", {}).get("Retry-After")
        delay = 2 ** (attempt + 1)
        if after is not None:
            if not re.fullmatch(r"[0-9]{1,3}", after) or int(after) > 10:
                break
            delay = max(delay, int(after))
        time.sleep(delay + random.random())
    if response.status_code == 200:
        granted = response.json().get("permissions", [])
        if isinstance(granted, list) and all(item in granted for item in wanted):
            return {
                **check,
                "passed": True,
                "detail": (
                    "Project permissions checked. Model availability is checked "
                    "on your first request."
                ),
            }
        return {
            **check,
            "detail": "Your account needs Vertex AI and quota access to the pilot project.",
        }
    if response.status_code == 401:
        raise SignInRequired("Reconnect your Google account to check access.")
    if response.status_code == 403:
        return {
            **check,
            "detail": (
                "Google denied the permission check. Ask the pilot owner to check your access."
            ),
        }
    problem = (
        "Google temporarily limited permission checks."
        if response.status_code == 429
        else "Google could not confirm project permissions."
    )
    return {
        **check,
        "temporary": True,
        "detail": problem + " Wait and select Check my access again.",
    }


def _access_probes(root: Path, settings: dict, token: str) -> list[dict]:
    import requests

    profile = json.loads(
        (root / "pilot-resources" / settings["snapshot"] / "profile.json").read_text()
    )
    headers = {"Authorization": "Bearer " + token}
    checks = []
    datasets = [r["dataset"] for r in profile["datasets"]] + [profile["epic"]["dataset"]]
    for dataset in datasets:
        project, name = dataset.split(".")
        response = requests.get(
            f"https://bigquery.googleapis.com/bigquery/v2/projects/{project}/datasets/{name}",
            headers=headers,
            timeout=20,
            allow_redirects=False,
        )
        checks.append(
            {
                "name": dataset,
                "passed": response.status_code == 200,
                "detail": "Dataset access"
                if response.status_code == 200
                else "Access unavailable. Check Stanford VPN and your dataset permissions.",
            }
        )
    response = requests.post(
        f"https://bigquery.googleapis.com/bigquery/v2/projects/{settings['bigquery_job_project']}/jobs",
        headers=headers,
        json={
            "configuration": {"dryRun": True, "query": {"query": "SELECT 1", "useLegacySql": False}}
        },
        timeout=20,
        allow_redirects=False,
    )
    checks.append(
        {
            "name": "BigQuery dry run",
            "passed": response.status_code == 200,
            "detail": "Dry run only; no query executed."
            if response.status_code == 200
            else "Your account needs permission to create BigQuery jobs in the pilot project.",
        }
    )
    checks.append(_project_permissions(settings["vertex_project"], token))
    return checks
