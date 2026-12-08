"""Fresh testers must not borrow the developer's account or authorize hidden work."""

import asyncio
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from casefinder.case360 import onboarding, platforms, preferences, session, terminal
from casefinder.case360.runtime import Runtime


def test_native_readiness_probe_cannot_consume_setup_navigation(monkeypatch):
    from casefinder import main

    callbacks, destinations, searches = [], [], []
    monkeypatch.setattr(main.config, "CASE360_ENABLED", True)
    monkeypatch.setattr(main, "_setup_pending", True)
    monkeypatch.setattr(main, "_review_pending", False)
    monkeypatch.setattr(main, "gated", lambda *args: searches.append(args))
    monkeypatch.setattr(main, "ui", SimpleNamespace(
        context=SimpleNamespace(client=SimpleNamespace(on_connect=callbacks.append)),
        navigate=SimpleNamespace(to=destinations.append),
        label=lambda *_: None,
    ))
    # Native readiness polling performs an HTTP GET without connecting a window.
    main.index()
    assert main._setup_pending is True
    assert destinations == [] and searches == []
    main.index()
    assert len(callbacks) == 2
    # Only the real window's connection consumes the initial destination.
    callbacks[-1]()
    assert destinations == ["/case360/welcome"]
    assert main._setup_pending is False
    main.index()
    assert len(searches) == 1


@pytest.fixture
def install(tmp_path, monkeypatch):
    monkeypatch.setattr(os, "environ", dict(os.environ))
    root = tmp_path / "package"
    resources = root / "pilot-resources"
    version = "a" * 64
    (resources / version).mkdir(parents=True)
    (resources / version / "profile.json").write_text("{}")
    (resources / "vertex_serving_route_verification.json").write_text("{}")
    (resources / "bootstrap.json").write_text(
        json.dumps(
            {"schema": "case360_pilot_bootstrap/1", "snapshot": version, "route_sha256": "b" * 64}
        )
    )
    executable = Path(platforms.google_command(root)[-1])
    executable.parent.mkdir(parents=True)
    executable.touch()
    private = tmp_path / "tester"
    monkeypatch.setenv("CASE360_DATA_ROOT", str(private))
    monkeypatch.setenv("CASE360_BUNDLE_ROOT", str(root))
    context = private / "context.json"
    preferences.atomic_json(
        context,
        {
            "resource_root": str(private / "resources"),
            "engine_root": str(root / "engine"),
            "runs_root": str(private / "runs"),
            "node_executable": str(root / "node/bin/node"),
            "source_profile": None,
            "authorization_policy": {"live_enabled": False, "max_paid_usd": 0},
        },
    )
    return root, context


def test_fresh_setup_is_local_and_cannot_fall_back_to_host_credentials(install, monkeypatch):
    root, context = install
    monkeypatch.setenv("CLOUDSDK_CONFIG", "/outside/host-google")
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "/outside/host-adc.json")
    monkeypatch.setenv("GOOGLE_CLOUD_API_KEY", "synthetic-must-not-inherit")
    onboarding.provision(root, context)
    saved = json.loads(context.read_text())
    assert saved["source_profile"] == "a" * 64
    assert saved["authorization_policy"] == {"live_enabled": False, "max_paid_usd": 0}
    assert "google_account" not in saved
    runtime = Runtime(root / "engine", context.parent / "runs", "node", context)
    env = runtime.environment()
    assert env["CLOUDSDK_CONFIG"] == str(context.parent / "google/pending")
    assert not Path(env["GOOGLE_APPLICATION_CREDENTIALS"]).exists()
    assert "GOOGLE_CLOUD_API_KEY" not in env
    assert "/outside" not in str(env)
    assert env["PATH"].startswith(str(root / "google-cloud-sdk/bin"))
    assert env["CLOUDSDK_CORE_DISABLE_FILE_LOGGING"] == "true"


def test_reopen_keeps_account_configuration_and_selected_resources(install):
    root, context = install
    onboarding.provision(root, context)
    saved = json.loads(context.read_text())
    saved.update(
        google_account="tester@example.edu",
        google_credentials=str(context.parent / "google/own"),
        source_profile="c" * 64,
    )
    preferences.atomic_json(context, saved)
    onboarding.provision(root, context)
    assert json.loads(context.read_text()) == saved


class Process:
    def __init__(self, code=0):
        self.returncode = None
        self.code = code
        self.terminated = False

    async def wait(self):
        self.returncode = self.code
        return self.code

    def terminate(self):
        self.terminated = True
        self.code = -15


def test_own_browser_login_publishes_only_after_both_identities_match(install, monkeypatch):
    root, context = install
    onboarding.provision(root, context)
    calls = []

    async def spawn(*args, **kwargs):
        calls.append((args, kwargs))
        return Process()

    monkeypatch.setattr(onboarding.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(onboarding, "_capture", AsyncMock(return_value="synthetic-token"))
    verified = []
    monkeypatch.setattr(
        onboarding,
        "_verify_tokens",
        lambda directory, token, email: verified.append((directory, token, email)),
    )
    monkeypatch.setattr(session, "prepare_reconfigure", AsyncMock())
    asyncio.run(onboarding.sign_in("second-tester@example.edu", context))
    saved = json.loads(context.read_text())
    assert saved["google_account"] == "second-tester@example.edu"
    assert verified[0][2] == saved["google_account"]
    assert saved["authorization_policy"]["live_enabled"] is False
    assert "--update-adc" in calls[0][0] and "--force" in calls[0][0]
    assert calls[0][1]["stdout"] == asyncio.subprocess.DEVNULL
    assert calls[0][1]["stderr"] == asyncio.subprocess.DEVNULL
    assert calls[0][1]["env"]["CLOUDSDK_CONFIG"] == saved["google_credentials"]
    assert "synthetic-token" not in context.read_text()
    assert onboarding._login_process is None


@pytest.mark.parametrize("failure", [None, "different_account", "cancelled", "active_work"])
def test_retry_verifies_saved_grant_before_reusing_it(install, monkeypatch, failure):
    _, context = install
    directory = context.parent / "google" / ("d" * 32)
    directory.mkdir(parents=True)
    for name in ["credentials.db", "application_default_credentials.json"]:
        (directory / name).write_text("synthetic")
    before = context.read_bytes()
    request = context.parent / "request.json"
    request.write_text('{"answer":"keep"}')
    spawn = AsyncMock(return_value=Process(1))
    monkeypatch.setattr(onboarding.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(onboarding, "_capture", AsyncMock(return_value="synthetic-token"))

    def verify(saved, token, email):
        assert saved == directory and email == "tester@example.edu"
        if failure == "different_account":
            raise onboarding.SetupError("Different account")
        if failure == "cancelled":
            onboarding._login_cancelled = True

    monkeypatch.setattr(onboarding, "_verify_tokens", verify)
    monkeypatch.setattr(session, "prepare_reconfigure", AsyncMock(
        side_effect=RuntimeError("Stop active work") if failure == "active_work" else None))
    if failure:
        with pytest.raises((onboarding.SetupError, RuntimeError)):
            asyncio.run(onboarding.sign_in("tester@example.edu", context))
        assert context.read_bytes() == before
    else:
        asyncio.run(onboarding.sign_in("tester@example.edu", context))
        saved = json.loads(context.read_text())
        assert saved["google_credentials"] == str(directory)
        assert saved["google_account"] == "tester@example.edu"
    assert spawn.await_count == (1 if failure == "different_account" else 0)
    assert request.read_text() == '{"answer":"keep"}'


@pytest.mark.parametrize("failure", ["cancel", "mismatch", "active_run", "cancel_verifying"])
def test_failed_sign_in_never_replaces_saved_account_or_request(install, monkeypatch, failure):
    root, context = install
    onboarding.provision(root, context)
    before = context.read_bytes()
    request = context.parent / "request.json"
    request.write_text('{"answer":"keep this"}')
    spawn = AsyncMock(return_value=Process(1 if failure == "cancel" else 0))
    monkeypatch.setattr(onboarding.asyncio, "create_subprocess_exec", spawn)
    monkeypatch.setattr(onboarding, "_capture", AsyncMock(return_value="synthetic-token"))

    def verify(*_):
        if failure == "cancel_verifying":
            onboarding._login_cancelled = True
        if failure == "mismatch":
            raise onboarding.SetupError("Account mismatch")

    monkeypatch.setattr(onboarding, "_verify_tokens", verify)
    monkeypatch.setattr(
        session,
        "prepare_reconfigure",
        AsyncMock(
            side_effect=RuntimeError("Stop active work") if failure == "active_run" else None
        ),
    )
    with pytest.raises((onboarding.SetupError, RuntimeError)):
        asyncio.run(onboarding.sign_in("tester@example.edu", context))
    assert context.read_bytes() == before
    assert request.read_text() == '{"answer":"keep this"}'


def test_budget_requires_own_sign_in_and_does_not_create_run_authorization(install):
    root, context = install
    onboarding.provision(root, context)
    with pytest.raises(onboarding.SetupError, match="Sign in"):
        onboarding.save_budget(context, 10)
    saved = json.loads(context.read_text())
    saved["google_account"] = "tester@example.edu"
    preferences.atomic_json(context, saved)
    onboarding.save_budget(context, 10)
    value = json.loads(context.read_text())
    assert value["authorization_policy"]["expected_principal"] == "tester@example.edu"
    assert value["authorization_policy"]["max_paid_usd"] == 10
    assert not (context.parent / "runs").exists()


@pytest.mark.parametrize("selected", [False, True])
def test_new_setup_honors_only_the_explicit_verified_pilot_model(install, selected):
    root, context = install
    proof = {"models": ["gemini-4-argon", "gemini-4-neon"], "status": "verified"}
    if selected:
        proof["pilot_model_profile"] = "neon_xhigh"
    name = "vertex_serving_route_verification.json"
    route = root / "pilot-resources" / name
    route.write_text(json.dumps(proof))
    bootstrap = route.with_name("bootstrap.json")
    settings = json.loads(bootstrap.read_text())
    settings["route_sha256"] = hashlib.sha256(route.read_bytes()).hexdigest()
    bootstrap.write_text(json.dumps(settings))
    onboarding.provision(root, context)
    saved = json.loads(context.read_text())
    saved["google_account"] = "analyst@example.invalid"
    preferences.atomic_json(context, saved)
    onboarding.save_budget(context, 9)
    policy = json.loads(context.read_text())["authorization_policy"]
    assert policy.get("model_profile") == ("neon_xhigh" if selected else None)
    assert not (context.parent / "runs").exists()
    if selected:
        onboarding.save_budget(context, 0)
        before = context.read_bytes()
        (Path(saved["resource_root"]) / name).write_text("{}")
        with pytest.raises(onboarding.SetupError, match="routing record"):
            onboarding.save_budget(context, 9)
        assert context.read_bytes() == before


def test_setup_ui_connects_the_testers_terminal_account(render, install, monkeypatch):
    root, context = install
    from casefinder.ui import case360_welcome

    onboarding.provision(root, context)
    monkeypatch.setattr(
        case360_welcome, "discover", lambda: Runtime(root / "engine", root, "node", context)
    )
    tree = render(case360_welcome.render_welcome)
    assert {"Use my gcloud account", "Check my access", "Continue to Case 360"} <= set(
        tree.button_labels()
    )
    assert "gcloud auth login --update-adc" in tree.text
    assert "SHA256" not in tree.text and not tree.of_type("Input")
    assert not tree.of_type("Number")
    assert "Save my settings" not in tree.button_labels()
    assert not next(b for b in tree.buttons() if b.text == "Continue to Case 360").enabled


def test_access_checks_never_execute_sql_or_call_a_model(install, monkeypatch):
    root, _ = install
    settings = onboarding.pilot(root)
    settings.update(bigquery_job_project="synthetic-jobs", vertex_project="synthetic-model")
    (root / "pilot-resources" / settings["snapshot"] / "profile.json").write_text(
        json.dumps(
            {
                "datasets": [{"dataset": "synthetic-project.dataset"}],
                "epic": {"dataset": "synthetic-project.epic"},
            }
        )
    )
    calls = []

    def request(url, **kwargs):
        calls.append((url, kwargs))
        return type(
            "Reply",
            (),
            {
                "status_code": 200,
                "json": lambda _: {
                    "permissions": ["aiplatform.endpoints.predict", "serviceusage.services.use"]
                },
            },
        )()

    monkeypatch.setattr("requests.get", request)
    monkeypatch.setattr("requests.post", request)
    assert all(c["passed"] for c in onboarding._access_probes(root, settings, "synthetic"))
    job = next(kwargs["json"] for url, kwargs in calls if url.endswith("/jobs"))
    assert job == {
        "configuration": {"dryRun": True, "query": {"query": "SELECT 1", "useLegacySql": False}}
    }
    assert not any("generateContent" in url or "aiplatform.googleapis" in url for url, _ in calls)


@pytest.mark.parametrize(
    "codes, expected, retryable, attempts",
    [
        ([429, 200], True, False, 2),
        ([503, 429, 200], True, False, 3),
        ([429] * 4, False, True, 4),
        ([503] * 4, False, True, 4),
        ([403], False, False, 1),
        ([200], False, False, 1),
    ],
)
def test_iam_setup_retry_is_bounded_and_preserves_denials(
    monkeypatch, codes, expected, retryable, attempts
):
    seen, waits = [], []
    permissions = ["aiplatform.endpoints.predict", "serviceusage.services.use"]

    def request(url, **kwargs):
        assert url == "https://cloudresourcemanager.googleapis.com/v1/projects/pilot:testIamPermissions"
        assert kwargs["json"] == {"permissions": permissions} and not kwargs["allow_redirects"]
        seen.append(url)
        return SimpleNamespace(
            status_code=codes[len(seen) - 1], headers={"Retry-After": "4"},
            json=lambda: {"permissions": permissions if len(codes) > 1 else permissions[:1]},
        )

    monkeypatch.setattr("requests.post", request)
    monkeypatch.setattr(onboarding.time, "sleep", waits.append)
    answer = onboarding._project_permissions("pilot", "fake-secret")
    assert answer["passed"] is expected
    assert bool(answer.get("temporary")) is retryable
    assert len(seen) == attempts and len(waits) == attempts - 1
    assert all(4 <= seconds < 11 for seconds in waits)
    assert "fake-secret" not in str(answer)
    if retryable:
        assert "Check my access again" in answer["detail"]


@pytest.mark.parametrize("after", ["300", "Wed, 01 Jan 2031 00:00:00 GMT"])
def test_long_iam_wait_does_not_block_the_window_or_repeat(monkeypatch, after):
    def limited(*args, **kwargs):
        return SimpleNamespace(status_code=429, headers={"Retry-After": after})

    monkeypatch.setattr("requests.post", limited)
    monkeypatch.setattr(onboarding.time, "sleep", lambda t: pytest.fail("unexpected retry"))
    result = onboarding._project_permissions("pilot", "token")
    assert not result["passed"] and result["temporary"] and "limited" in result["detail"]


def test_iam_expiry_requires_reconnection(monkeypatch):
    monkeypatch.setattr("requests.post", lambda *a, **kw: SimpleNamespace(status_code=401))
    with pytest.raises(onboarding.SignInRequired):
        onboarding._project_permissions("pilot", "token")


def test_token_identity_mismatch_is_rejected_without_exposing_tokens(install, monkeypatch):
    _, context = install
    credential = type(
        "Credential", (), {"token": "synthetic-adc-secret", "refresh": lambda *args: None}
    )()
    monkeypatch.setattr(
        "google.auth.load_credentials_from_file", lambda *a, **k: (credential, None)
    )
    seen = []

    def introspect(url, **kwargs):
        seen.append(kwargs["headers"]["Authorization"])
        return type(
            "Response",
            (),
            {
                "status_code": 200,
                "json": lambda _: {
                    "email": "wrong@example.edu",
                    "scope": "https://www.googleapis.com/auth/cloud-platform",
                },
            },
        )()

    monkeypatch.setattr("requests.post", introspect)
    with pytest.raises(onboarding.SetupError, match="different account") as caught:
        onboarding._verify_tokens(context.parent, "synthetic-cli-secret", "tester@example.edu")
    assert "secret" not in str(caught.value)
    assert seen == ["Bearer synthetic-cli-secret"]


def test_adc_refresh_keeps_email_scope_for_identity_verification(install, monkeypatch):
    _, context = install
    requested = []

    def load(*_, scopes):
        requested.extend(scopes)
        return SimpleNamespace(token="synthetic-adc", refresh=lambda *_: None), None

    def introspect(_, **kwargs):
        info = {"scope": " ".join(requested)}
        if kwargs["headers"]["Authorization"] == "Bearer synthetic-cli" or (
            "https://www.googleapis.com/auth/userinfo.email" in requested
        ):
            info["email"] = "tester@example.edu"
        return SimpleNamespace(status_code=200, json=lambda: info)

    monkeypatch.setattr("google.auth.load_credentials_from_file", load)
    monkeypatch.setattr("requests.post", introspect)
    onboarding._verify_tokens(context.parent, "synthetic-cli", "tester@example.edu")
    assert "https://www.googleapis.com/auth/cloud-platform" in requested


@pytest.mark.parametrize("email,scope,message", [
    (None, "https://www.googleapis.com/auth/cloud-platform", "account email"),
    ("tester@example.edu", "https://www.googleapis.com/auth/userinfo.email", "Cloud access"),
])
def test_missing_identity_and_cloud_permission_are_distinct(
    install, monkeypatch, email, scope, message
):
    _, context = install
    monkeypatch.setattr("google.auth.load_credentials_from_file", lambda *_, **__: (
        SimpleNamespace(token="synthetic-adc", refresh=lambda *_: None), None))
    monkeypatch.setattr("requests.post", lambda *_, **__: SimpleNamespace(
        status_code=200, json=lambda: {"email": email, "scope": scope}))
    with pytest.raises(onboarding.SetupError, match=message):
        onboarding._verify_tokens(context.parent, "synthetic-cli", "tester@example.edu")


def test_cancel_sign_in_terminates_process_without_selecting_account(install):
    _, context = install
    before = context.read_bytes()
    process = Process()
    onboarding._login_process = process
    try:
        asyncio.run(onboarding.cancel_login())
        assert process.terminated
        assert context.read_bytes() == before
    finally:
        onboarding._login_process = None


def test_google_storage_refuses_symlink_to_host_credentials(install, tmp_path):
    root, _ = install
    host = tmp_path / "host-credentials"
    host.mkdir()
    link = tmp_path / "borrowed"
    link.symlink_to(host)
    with pytest.raises(onboarding.SetupError, match="links"):
        onboarding.credential_environment(root, link)


def test_account_text_cannot_become_a_google_cli_flag(install, monkeypatch):
    _, context = install
    spawn = AsyncMock()
    monkeypatch.setattr(onboarding.asyncio, "create_subprocess_exec", spawn)
    with pytest.raises(onboarding.SetupError, match="email"):
        asyncio.run(onboarding.sign_in("--flags-file=path@example.edu", context))
    spawn.assert_not_awaited()


def test_complete_setup_requires_recent_account_bound_checks_and_applies_defaults(
    install, monkeypatch
):
    import time

    from casefinder.case360 import budgets

    root, context_file = install
    onboarding.provision(root, context_file)
    context = json.loads(context_file.read_text())
    context.update(google_account="tester@example.edu", google_credentials="/synthetic/credentials")
    preferences.atomic_json(context_file, context)
    with pytest.raises(onboarding.SetupError, match="Check my access"):
        onboarding.complete_setup(context_file)
    context["setup_access"] = {
        "binding": onboarding._access_binding(context),
        "checked_at": time.time(),
        "checks": [{"name": "test", "passed": True, "detail": "OK"}],
    }
    preferences.atomic_json(context_file, context)
    onboarding.complete_setup(context_file)
    result = json.loads(context_file.read_text())
    assert result["authorization_policy"]["max_paid_usd"] == 50
    assert budgets.ensure("tester@example.edu")["total_usd"] == 500
    assert result["tester_budget_file"] == str(budgets.database())
    # Completing setup again cannot reset customized limits or usage.
    budgets.save("tester@example.edu", 600, 25)
    onboarding.complete_setup(context_file)
    assert json.loads(context_file.read_text())["authorization_policy"]["max_paid_usd"] == 25
    context["google_account"] = "someone-else@example.edu"
    assert not onboarding.access_ready(context)
    context["google_account"] = "tester@example.edu"
    context["setup_access"]["checked_at"] -= 3601
    assert not onboarding.access_ready(context)


def test_welcome_continue_navigates_only_after_checks(render, install, monkeypatch):
    import time

    from casefinder.ui import case360_welcome

    root, file = install
    onboarding.provision(root, file)
    context = json.loads(file.read_text())
    context.update(google_account="tester@example.edu", google_credentials="/synthetic")
    preferences.atomic_json(file, context)
    monkeypatch.setattr(
        case360_welcome, "discover", lambda: Runtime(root / "engine", root, "node", file)
    )
    monkeypatch.setattr(session, "prepare_reconfigure", AsyncMock())
    destinations = []
    monkeypatch.setattr(case360_welcome.ui.navigate, "to", destinations.append)

    async def checked(_):
        context["setup_access"] = {
            "binding": onboarding._access_binding(context),
            "checked_at": time.time(),
            "checks": [{"name": "resource", "passed": True, "detail": "OK"}],
        }
        preferences.atomic_json(file, context)
        return context["setup_access"]["checks"]

    monkeypatch.setattr(onboarding, "check_access", checked)
    tree = render(case360_welcome.render_welcome)
    start = next(b for b in tree.buttons() if b.text == "Continue to Case 360")
    assert not start.enabled

    async def run():
        from nicegui import core

        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Check my access"))
        await asyncio.sleep(0)
        assert start.enabled
        assert "Access checks passed" in tree.text
        tree.press(start)
        await asyncio.sleep(0)
        assert destinations == ["/case360"]

    asyncio.run(run())


@pytest.fixture
def history_setup(install):
    import hashlib
    import time

    root, file = install
    onboarding.provision(root, file)
    settings_file = root / "pilot-resources/bootstrap.json"
    settings = json.loads(settings_file.read_text())
    recipe = root / "pilot-resources/development-history.json"
    recipe.write_text(
        "{}"
    )  # The engine validates the digest and materializes rows in its own tests.
    settings.update(
        bigquery_job_project="som-rit-phi-starr-trek",
        development_history={
            "sha256": hashlib.sha256(recipe.read_bytes()).hexdigest(),
            "snapshot_id": "f" * 64,
        },
    )
    settings_file.write_text(json.dumps(settings))
    context = json.loads(file.read_text())
    context.update(
        google_account="synthetic@example.edu", google_credentials=str(file.parent / "own")
    )
    context["setup_access"] = {
        "binding": onboarding._access_binding(context),
        "checked_at": time.time(),
        "checks": [{"name": "test", "passed": True, "detail": "Ready"}],
    }
    preferences.atomic_json(file, context)
    return root, file, settings


def test_private_setup_binds_current_account_index_visible_to_new_requests(
    render, history_setup, monkeypatch
):
    from nicegui import core

    from casefinder.ui import case360_welcome

    root, file, settings = history_setup
    destinations = []
    monkeypatch.setattr(
        case360_welcome, "discover", lambda: Runtime(root / "engine", root, "node", file)
    )
    monkeypatch.setattr(session, "prepare_reconfigure", AsyncMock())
    monkeypatch.setattr(case360_welcome.ui.navigate, "to", destinations.append)
    calls = []

    async def fetch(_, current, recipe, target, project):
        calls.append((current["google_account"], target))
        assert (
            recipe.parent == root / "pilot-resources"
            and project == settings["bigquery_job_project"]
        )
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"synthetic test result")
        return {"snapshot_id": settings["development_history"]["snapshot_id"]}

    monkeypatch.setattr(onboarding, "_sync_history", fetch)
    assert not onboarding.history_ready(json.loads(file.read_text()), settings)
    with pytest.raises(onboarding.SetupError, match="history"):
        onboarding.complete_setup(file)
    tree = render(case360_welcome.render_welcome)
    assert "permitted development documents" in tree.text

    async def use():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Continue to Case 360"))
        await asyncio.sleep(0)
        assert destinations == ["/case360"]

    asyncio.run(use())
    saved = json.loads(file.read_text())
    assert calls[0][0] == saved["google_account"]
    assert (
        saved["cohort_ontology_mode"] == "guided_v2"
        and saved["historical_condition"] == "history_enriched"
    )
    assert onboarding.history_ready(saved, settings)
    onboarding.provision(root, file)
    assert json.loads(file.read_text()) == saved
    assert not onboarding.history_ready(dict(saved, google_account="another@example.edu"), settings)


@pytest.mark.parametrize(
    "failure", ["denied", "wrong_release", "account_changed", "tampered_recipe"]
)
def test_failed_history_sync_cannot_enable_fallback_or_change_saved_work(
    history_setup, monkeypatch, failure
):
    root, file, settings = history_setup
    before = json.loads(file.read_text())
    sentinel = file.parent / "saved-request.json"
    sentinel.write_text('{"answers":[1,2]}')
    if failure == "tampered_recipe":
        (root / "pilot-resources/development-history.json").write_text("changed")

    async def fetch(_, current, recipe, target, project):
        assert failure != "tampered_recipe"
        if failure == "denied":
            raise onboarding.SetupError("Account needs read access")
        if failure == "account_changed":
            preferences.atomic_json(file, dict(current, google_account="other@example.edu"))
        return {"snapshot_id": "0" * 64}

    monkeypatch.setattr(onboarding, "_sync_history", fetch)
    with pytest.raises(onboarding.SetupError):
        asyncio.run(onboarding.prepare_history(file))
    after = json.loads(file.read_text())
    assert not onboarding.history_ready(after, settings)
    assert after == (
        dict(before, google_account="other@example.edu") if failure == "account_changed" else before
    )
    assert sentinel.read_text() == '{"answers":[1,2]}'


def test_history_bootstrap_gates_new_intake_and_keeps_saved_conversations(
    render, history_setup, monkeypatch
):
    from casefinder import main
    from casefinder.case360 import runtime
    from casefinder.ui import case360_conversation, case360_page

    root, file, _ = history_setup
    monkeypatch.setattr(main.config, "CASE360_ENABLED", True)
    monkeypatch.setattr(runtime, "discover", lambda: Runtime(root / "engine", root, "node", file))
    destinations, rendered = [], []
    monkeypatch.setattr(main.ui.navigate, "to", destinations.append)
    monkeypatch.setattr(case360_page, "render", lambda: rendered.append(True))
    monkeypatch.setattr(case360_conversation, "active_request", lambda: None)
    render(main.case360_route)
    assert destinations == ["/case360/welcome"] and not rendered
    monkeypatch.setattr(case360_conversation, "active_request", lambda: "run-saved")
    render(main.case360_route)
    assert rendered == [True] and destinations == ["/case360/welcome"]


@pytest.mark.parametrize("expired", [True, False])
def test_expired_google_grant_has_a_reconnect_action_and_survives_reopen(
    render, history_setup, monkeypatch, expired
):
    from nicegui import core

    from casefinder.ui import case360_welcome

    root, file, _ = history_setup
    before = json.loads(file.read_text())
    monkeypatch.setattr(
        case360_welcome, "discover", lambda: Runtime(root / "engine", root, "node", file)
    )
    failure = (
        onboarding.SignInRequired("Reconnect your Google account to continue.")
        if expired
        else onboarding.SetupError("Check your connection.")
    )
    monkeypatch.setattr(onboarding, "_capture", AsyncMock(side_effect=failure))
    probes = AsyncMock()
    monkeypatch.setattr(onboarding, "_access_probes", probes)
    tree = render(case360_welcome.render_welcome)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Check my access"))
        await asyncio.sleep(0)

    asyncio.run(check())
    saved = json.loads(file.read_text())
    assert onboarding.needs_sign_in(saved) == expired
    assert saved["google_account"] == before["google_account"]
    assert saved["authorization_policy"] == before["authorization_policy"]
    assert "setup_access" not in saved
    probes.assert_not_called()
    for screen in (tree, render(case360_welcome.render_welcome)):
        assert ("Sign-in expired" in screen.text) == expired
        assert ("Reconnect my gcloud account" in screen.button_labels()) == expired
        assert next(b for b in screen.buttons() if b.text == "Check my access").enabled == (
            not expired
        )
        assert not next(b for b in screen.buttons() if b.text == "Continue to Case 360").enabled


def test_late_failure_cannot_expire_another_login(history_setup):
    _, file, _ = history_setup
    attempted = json.loads(file.read_text())
    current = dict(attempted, google_credentials="/different/sign-in")
    preferences.atomic_json(file, current)
    onboarding._remember_expiry(file, attempted)
    assert json.loads(file.read_text()) == current
    assert onboarding._expired("Reauthentication failed. Cannot prompt.")
    assert not onboarding._expired("Could not connect to server")


@pytest.mark.parametrize("failure", ["no-sdk", "no-account", "no-adc", "service-adc", "mismatch"])
def test_terminal_connection_failures_preserve_saved_work(install, monkeypatch, failure):
    root, file = install
    onboarding.provision(root, file)
    saved = json.loads(file.read_text())
    saved.update(google_account="original@example.edu", history_setup={"snapshot": "keep"})
    preferences.atomic_json(file, saved)
    before = file.read_bytes()
    directory = file.parent / "test-terminal"
    directory.mkdir()
    adc = directory / "application_default_credentials.json"
    if failure != "no-adc":
        adc.write_text(json.dumps({"type": "service_account" if failure == "service-adc"
                                  else "authorized_user"}))
    monkeypatch.setattr(terminal, "_command", lambda *_a, **_kw: ["fixture-gcloud"])
    config = {"paths": {"global_config_dir": str(directory)},
              "account": None if failure == "no-account" else "new@example.edu"}
    def discover(command, **kwargs):
        assert command[1:] == [
            "info", "--format=json(config.account,config.paths.global_config_dir)"]
        if failure == "no-sdk":
            raise FileNotFoundError
        return SimpleNamespace(stdout=json.dumps({"config": config}))
    monkeypatch.setattr(terminal.subprocess, "run", discover)
    token = AsyncMock(return_value="fixture-cli-secret")
    monkeypatch.setattr(onboarding, "_capture", token)
    def mismatch(*_):
        raise onboarding.SetupError("Google returned a different account.")
    monkeypatch.setattr(onboarding, "_verify_tokens", mismatch)
    with pytest.raises(onboarding.SetupError, match="gcloud auth login --update-adc"):
        asyncio.run(onboarding.use_terminal_account(file))
    assert file.read_bytes() == before
    assert token.await_count == int(failure == "mismatch")


def test_terminal_account_from_setup_button_reopens_and_reaches_worker(
    render, history_setup, monkeypatch
):
    from nicegui import core

    from casefinder.ui import case360_welcome

    root, file, _ = history_setup
    before = json.loads(file.read_text())
    account = before["google_account"]
    directory = file.parent / "terminal profile"
    directory.mkdir(mode=0o755)
    adc = directory / "application_default_credentials.json"
    adc.write_text('{"type":"authorized_user","refresh_token":"fixture-only"}')
    mode = directory.stat().st_mode
    original = adc.read_bytes()
    expected = json.dumps({"config": {"account": account.upper(), "paths": {
        "global_config_dir": str(directory)}}})
    monkeypatch.setattr(terminal, "_command", lambda *_a, **_kw: ["fixture-gcloud"])
    monkeypatch.setattr(terminal.subprocess, "run",
                        lambda *_, **_kw: SimpleNamespace(stdout=expected))
    token = AsyncMock(return_value="fixture-token")
    monkeypatch.setattr(onboarding, "_capture", token)
    ids = []
    monkeypatch.setattr(onboarding, "_verify_tokens", lambda *args: ids.append(args))
    monkeypatch.setattr(session, "prepare_reconfigure", AsyncMock())
    runtime = Runtime(root / "engine", root, "node", file)
    monkeypatch.setattr(case360_welcome, "discover", lambda: runtime)
    monkeypatch.setattr(onboarding, "_access_probes", lambda *_: [
        {"name": "Synthetic permission", "detail": "Checked", "passed": True}])
    tree = render(case360_welcome.render_welcome)
    def button(label):
        return next(b for b in tree.buttons() if b.text == label)
    async def wait_for_button(predicate):
        while not predicate():
            await asyncio.sleep(0.005)
    async def connect():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(button("Use my gcloud account"))
        await asyncio.wait_for(
            wait_for_button(lambda: button("Use my gcloud account").enabled and ids), 5)
        tree.press(button("Check my access"))
        await asyncio.wait_for(wait_for_button(lambda: button("Continue to Case 360").enabled), 5)
    asyncio.run(connect())
    saved = json.loads(file.read_text())
    assert saved["google_login_source"] == "terminal"
    assert saved["google_account"] == account
    assert saved["authorization_policy"] == before["authorization_policy"]
    assert "fixture-token" not in file.read_text() and "refresh_token" not in file.read_text()
    assert ids == [(directory, "fixture-token", account)] * 2
    assert all(call.kwargs == {"terminal_account": account} for call in token.await_args_list)
    assert onboarding.access_ready(saved)
    assert "Signed in: " + account in render(case360_welcome.render_welcome).text
    worker = runtime.environment()
    assert worker["CLOUDSDK_CONFIG"] == str(directory)
    assert worker["CLOUDSDK_CORE_ACCOUNT"] == account
    assert worker["GOOGLE_APPLICATION_CREDENTIALS"] == str(adc)
    assert adc.read_bytes() == original and directory.stat().st_mode == mode


@pytest.mark.parametrize("windows", [False, True])
def test_empty_desktop_path_finds_personal_sdk_outside_bundle(tmp_path, windows):
    root = tmp_path / "package"
    home = tmp_path / "personal"
    folder = (home / "Google/Cloud SDK/google-cloud-sdk/bin" if windows
              else home / "google-cloud-sdk/bin")
    folder.mkdir(parents=True)
    wrapper = folder / ("gcloud.cmd" if windows else "gcloud")
    wrapper.touch(mode=0o755)
    script = folder.parent / "lib/gcloud.py"
    script.parent.mkdir()
    script.touch()
    env = {"HOME": str(home), "USERPROFILE": str(home), "LOCALAPPDATA": str(home), "PATH": ""}
    command = terminal._command(root, env, windows=windows)
    assert command[-1] == str(script if windows else wrapper)


def test_public_wheel_upgrade_keeps_external_profile_read_only_and_pins_identity(install):
    root, context_file = install
    directory = context_file.parent / "personal-sdk"
    directory.mkdir(mode=0o755)
    mode = directory.stat().st_mode
    adc = directory / "application_default_credentials.json"
    adc.write_bytes(b"synthetic")
    # The official 2.2.2 updater copies just these credential fields into a new context.
    context = {"google_account": "tester@example.edu", "google_credentials": str(directory)}
    env = onboarding.runtime_environment(context, root)
    assert env["CLOUDSDK_CORE_ACCOUNT"] == "tester@example.edu"
    assert env["CLOUDSDK_CONFIG"] == str(directory)
    assert env["GOOGLE_APPLICATION_CREDENTIALS"] == str(adc)
    assert directory.stat().st_mode == mode and adc.read_bytes() == b"synthetic"
    missing = directory / "removed"
    onboarding.runtime_environment({**context, "google_credentials": str(missing)}, root)
    assert not missing.exists()


def test_legacy_application_google_profile_keeps_its_original_behavior(install):
    root, file = install
    directory = file.parent / "google" / ("1" * 32)
    ctx = {"google_account": "tester@example.edu", "google_credentials": str(directory)}
    env = onboarding.runtime_environment(ctx, root)
    assert directory.is_dir() and env["CLOUDSDK_CONFIG"] == str(directory)
    assert "CLOUDSDK_CORE_ACCOUNT" not in env
