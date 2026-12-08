"""Exercise intake through real NiceGUI handlers, without accounts or model calls."""

import asyncio
import copy

import pytest
from nicegui import core

from casefinder.case360.client import BridgeError
from casefinder.case360.intake import SCOPE_LABELS, researcher_export
from casefinder.ui import case360_intake as flow


def test_short_google_session_gives_the_same_safe_instruction_after_reopening(render):
    from casefinder.ui.case360_result import _render_original_result

    code = "CREDENTIAL_WINDOW_TOO_SHORT"
    message = flow.intake_failure_message(BridgeError(code, "sensitive server details"))
    assert "gcloud auth login --update-adc" in message
    assert "sensitive" not in message
    tree = render(_render_original_result, {
        "execution_status": "FAILED", "quality_status": "HOLD", "stop_reason": code,
        "archived_read_only": True,
        "packages": [{"package": {"cohort": {"sql": "SELECT 1"}}, "deliveries": []}],
    }, "run-local", {"sha256": "a" * 64})
    assert message in tree.text and code not in tree.text
    assert any(node.content == "SELECT 1" for node in tree.of_type("Code"))


def test_scope_failure_identifies_the_field_without_surfacing_private_content():
    def diagnostic(text):
        return flow.intake_failure_message(BridgeError("SCOPE_INCOMPLETE", text))

    for key, label in SCOPE_LABELS.items():
        assert label in diagnostic(
            f"Review the {key.replace('_', ' ')} field before confirming the study scope."
        )
    assert "when to measure age" in diagnostic(
        "Review the age reference against the study eligibility and requested output."
    )
    assert "sensitive" not in diagnostic("sensitive source text")


class IntakeClient:
    def __init__(self, *, analyzed=False, prepared=False, fail_save=False):
        self.calls = []
        self.analyzed = analyzed
        self.prepared = prepared
        self.fail_save = fail_save
        self.fail_probe = False
        self.authorized = False
        self.fail_start = False
        self.state = {
            "revision": 1,
            "original_text": "Synthetic study request.  \n",
            "reference_date": "2026-11-13",
            "sources": [],
            "decisions": [],
            "questions": [],
            "summary": None,
            "analysis": None,
        }
        if analyzed:
            self.state.update(
                questions=[
                    {
                        "id": "age",
                        "researcher_text": "When should age be measured?",
                        "analyst_text": "Confirm encounter_date for age at the index visit.",
                        "blocking": True,
                        "answer": "",
                        "status": "pending",
                    }
                ],
                summary={
                    "fields": dict.fromkeys(SCOPE_LABELS, "Explicit synthetic scope"),
                    "assumptions": [],
                    "source_refs": [],
                },
                analysis={"result_sha256": "a" * 64, "intake_revision": 1},
            )

    def view(self):
        return {
            "run_id": "synthetic",
            "phase": "PREPARED" if self.prepared else "INTAKE",
            "execution_status": "COMPLETED" if self.analyzed else "DRAFT",
            "contract_sha256": "a" * 64,
            "authorized": self.authorized,
            "artifact": {"artifact_id": "result"},
        }

    async def request(self, method, params=None, **kwargs):
        self.calls.append((method, copy.deepcopy(params)))
        if method == "intake_create":
            self.state["original_text"] = params["text"]
        if method == "intake_get":
            return {"artifact": {"artifact_id": "intake"}}
        if method == "intake_update":
            if self.fail_save:
                raise BridgeError("INTAKE_REVISION_CHANGED", "Saved revision changed")
            assert params["expected_revision"] == self.state["revision"]
            action, value = params["action"], params["value"]
            if action == "text":
                self.state["original_text"] = value["text"]
            if action == "answer":
                q = next(q for q in self.state["questions"] if q["id"] == value["question_id"])
                q.update(answer=value["text"], status=value["status"])
            if action == "scope":
                self.state["summary"].update(value)
            self.state["revision"] += 1
            return {"artifact": {"artifact_id": "intake"}}
        if method == "prepare_intake":
            if params["action"] == "build" and any(
                q["status"] == "pending" for q in self.state["questions"]
            ):
                raise BridgeError("CLARIFICATION_ANSWERS_REQUIRED", "Required decision missing")
            self.prepared = True
        if method == "probe_run":
            if self.fail_probe:
                raise BridgeError("PREFLIGHT_TIMEOUT", "Connection check timed out")
            return {"sha256": "b" * 64, "max_paid_usd": 50}
        if method == "authorize_run":
            self.authorized = True
        if method == "start_run":
            if self.fail_start:
                self.fail_start = False
                raise BridgeError("COMMAND_INTERRUPTED", "Start response interrupted")
            self.prepared = False
            self.analyzed = True
        return self.view()

    async def artifact(self, run_id, reference):
        if reference["artifact_id"] == "intake":
            return copy.deepcopy(self.state)
        return {
            "resources": {},
            "source_evidence": {},
            "scope_confirmation_required": self.analyzed,
            "budget": {"charged_or_reserved_usd": 1, "remaining_usd": 49},
        }


def setup(render, monkeypatch, client, *, saved=True):
    timers = []
    monkeypatch.setattr(flow.session, "client", lambda: client)
    monkeypatch.setattr(flow, "configured_cap", lambda: 50)
    monkeypatch.setattr(flow, "active_request", lambda *a, **kw: None)
    monkeypatch.setattr(flow.ui, "timer", lambda interval, callback, **kw: timers.append(callback))
    tree = render(lambda: flow.render(run_id="synthetic" if saved else None))
    return tree, timers[0]


def press(tree, label):
    tree.press(next(b for b in tree.buttons() if b.text == label))


@pytest.mark.parametrize("active", [True, False])
def test_detached_preview_survives_a_failed_review_without_replacing_its_result(
    render, monkeypatch, active
):
    class Resumed(IntakeClient):
        reads = 0
        drafts = 0

        def view(self):
            self.reads += 1
            return {**super().view(), "draft_available": True,
                    "execution_status": "RUNNING" if active and self.reads == 1 else "FAILED",
                    "artifact": {"artifact_id": "result", "sha256": "a" * 64},
                    "first_draft_artifact": {"artifact_id": "first_draft", "sha256": "b" * 64}}

        async def artifact(self, run_id, reference):
            if reference["artifact_id"] == "first_draft":
                self.drafts += 1
                return {"packages": [{"version": 1,
                                      "package": {"cohort": {"sql": "SELECT 55 AS card"}}}]}
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(execution_status="FAILED", quality_status="HOLD", packages=[],
                              contract={"requirements": []}, scope_confirmation_required=False)
            return result

    client = Resumed(analyzed=True)
    reports = []
    render_report = flow.render_result

    def track_report(result, run, reference, *args):
        reports.append((result["execution_status"], result["packages"], reference["artifact_id"]))
        render_report(result, run, reference, *args)

    monkeypatch.setattr(flow, "render_result", track_report)
    client.state["questions"][0].update(answer="At the first visit", status="answered")
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for n in range(2):
                await restore()
                assert "First SQL draft saved. Review is incomplete." in tree.text
                assert "SELECT 55 AS card" in tree.text
                assert reports == [("FAILED", [], "result")] * (n + 1)
                assert "Prepare a new draft from V1" not in tree.button_labels()
                assert client.drafts == n + 1
        assert not any(m in {"resume_run", "prepare_intake", "authorize_run", "start_run"}
                       for m, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("saved_sql", [False, True])
def test_reopened_technical_filter_gap_preserves_answers_and_does_not_launch(
    render, monkeypatch, saved_sql
):
    class MissingReference(IntakeClient):
        def view(self):
            return {**super().view(), "execution_status": "FAILED",
                    "artifact": {"artifact_id": "result", "sha256": "a" * 64}}

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(
                    execution_status="FAILED", quality_status="HOLD",
                    scope_confirmation_required=False,
                    contract={"requirements": [{"id": "R1", "statement": "List active items."}]},
                    packages=([{"version": 1, "package": {"cohort": {"sql": "SELECT 1 AS item"}}}]
                              if saved_sql else []),
                    unresolved_obligations=[{
                        "kind": "required_filter", "status": "NEEDS_EVIDENCE",
                        "lookup_field": "study.site.records.state",
                        "lookup": {"status": "MISSING_CATALOG", "options": []},
                    }],
                )
            return result

    client = MissingReference(analyzed=True)
    client.state["questions"][0].update(answer="At the first visit", status="answered")
    tree, restore = setup(render, monkeypatch, client)
    delayed = []
    monkeypatch.setattr(flow.ui, "timer", lambda _, callback, **kw: delayed.append(callback))

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for _ in range(2):
                await restore()
                if saved_sql:
                    assert "Drafting paused." not in tree.text
                    assert "The SQL draft is saved." in tree.text
                    # Load the actual saved-version panel after the main status renders.
                    await delayed.pop()()
                    assert "Could not load SQL versions" not in tree.text
                    assert "No SQL was drafted" not in tree.text
                    assert "SELECT 1 AS item" in tree.text
                    assert "The saved SQL is available for review." in tree.text
                else:
                    assert "Drafting paused. Check the source details below." in tree.text
                assert "Analysis stopped." not in tree.text
                assert "Continue drafting SQL" not in tree.button_labels()
        assert client.state["questions"][0]["answer"] == "At the first visit"
        assert not any(m in {"intake_update", "prepare_intake", "authorize_run", "start_run"}
                       for m, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("at_click", ["ready", "unsettled", "changed"])
def test_review_memory_reopens_and_rechecks_before_resume(render, monkeypatch, at_click):
    progress = dict(schema="case360_study_progress/1", version=3, completed=25, total=30,
                    pending=5, sql_saved=True, receipts=4, evidence=9, source_count=2,
                    blocked=5, next="review", pause="REQUEST_BUDGET")

    class MemoryClient(IntakeClient):
        funded = False
        resumed = False
        recheck = False

        def view(self):
            record = {**progress}
            if self.resumed:
                record.update(completed=30, pending=0, next="inspect", pause="NONE", blocked=0)
            return dict(super().view(), study_progress=record,
                        execution_status="COMPLETED" if self.resumed else "FAILED")

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_resume":
                budget = dict(remaining_usd=5, uncertain_reservation_usd=0)
                proof = dict(verified_checkpoint=True, can_resume=self.funded, budget=budget,
                             completed_requirements=25, pending_requirements=5,
                             total_requirements=30, next_reservation_usd=4)
                if not self.funded:
                    return dict(proof, code="REVIEW_BUDGET_HOLD", required_reservation_usd=6)
                if self.recheck and at_click == "unsettled":
                    budget["uncertain_reservation_usd"] = 1
                if self.recheck and at_click == "changed":
                    proof.update(completed_requirements=24, pending_requirements=6)
                return dict(proof, preserves_prior_charges=True, checkpoint_sha256="c" * 64)
            if method == "resume_run":
                assert kwargs["request_id"] == "resume-" + "c" * 64
                assert not self.resumed
                self.resumed = True
                self.calls.append((method, params))
                return self.view()
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(execution_status=self.view()["execution_status"],
                              packages=[{"sql": "saved synthetic SQL"}],
                              ledger=[], scope_confirmation_required=False)
            return result

    client = MemoryClient(analyzed=True)
    client.state["questions"][0].update(answer="At index date", status="answered")
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for funded in (False, True):
                client.funded = funded
                await restore()
                assert "25 / 30 completed" in tree.text and "83%" in tree.text
                assert "View SQL" in tree.text and "Evidence preserved" in tree.text
                buttons = [b for b in tree.buttons() if b.text == "Continue review"]
                assert len(buttons) == 1 and buttons[0].enabled is funded
            client.recheck = True
            press(tree, "Continue review")
            for _ in range(6):
                await asyncio.sleep(0)
            assert client.resumed == (at_click == "ready")
            await restore()
            if client.resumed:
                assert "30 / 30 completed" in tree.text
                assert "Continue review" not in tree.button_labels()
            assert client.state["questions"][0]["answer"] == "At index date"
            assert not any(m in {"prepare_intake", "start_run", "authorize_run"}
                           for m, _ in client.calls)

    asyncio.run(check())



def test_restores_request_and_shared_answer_across_audience_views(render, monkeypatch):
    client = IntakeClient(analyzed=True)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert tree.of_type("Textarea")[0].value == "Synthetic study request.  \n"
            answer = next(f for f in tree.of_type("Textarea") if f._props["label"] == "Your answer")
            answer.value = "At the first qualifying visit"
            await asyncio.sleep(0)
            tree.of_type("Toggle")[0].value = "Analyst"
            await asyncio.sleep(0)
            assert "encounter_date" in tree.text
            assert (
                next(
                    f for f in tree.of_type("Textarea") if f._props["label"] == "Your answer"
                ).value
                == answer.value
            )
            tree.of_type("Toggle")[0].value = "Researcher"
            await asyncio.sleep(0)
            assert "encounter_date" not in tree.text
            assert "When should age be measured?" in tree.text
        assert client.state["questions"][0]["answer"] == "At the first qualifying visit"
        assert not any(m in {"authorize_run", "start_run"} for m, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize(
    "outcome", ["ready", "refused_again", "unsettled", "history", "budget", "credential"]
)
def test_first_unsent_review_is_checked_locally_and_retried_once_during_build(
    render, monkeypatch, outcome
):
    class FirstReview(IntakeClient):
        started = outcome == "history"
        retries = 0

        def view(self):
            view = super().view()
            if self.started:
                view["execution_status"] = (
                    "COMPLETED" if self.retries and outcome == "ready" else "FAILED"
                )
            return view

        async def request(self, method, params=None, **kwargs):
            if method == "start_run":
                self.started = True
            if method == "prepare_resume":
                self.calls.append((method, params))
                return {
                    **({"resume_request_id": "resume-retry-" + "a" * 64}
                       if outcome == "credential" else {}),
                    "can_resume": True,
                    "checkpoint_sha256": "c" * 64,
                    "reused_generation": True,
                    "preserves_prior_charges": True,
                    "mode": "resume_initial_review",
                    "first_unsent_review": "review-lookup-1",
                    "budget": {
                        "uncertain_reservation_usd": 1 if outcome == "unsettled" else 0,
                        "remaining_usd": 0 if outcome == "budget" else 20,
                    },
                }
            if method == "resume_run":
                assert kwargs["request_id"] == "resume-" + "c" * 64
                assert params["checkpoint_sha256"] == "c" * 64
                self.retries += 1
                assert self.retries == 1
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if self.started and reference["artifact_id"] == "result":
                result.update(
                    execution_status=self.view()["execution_status"],
                    scope_confirmation_required=False,
                    packages=[{"sql": "SELECT 1"}],
                    ledger=[
                        {
                            "phase": "review-lookup-1",
                            "charge_basis": "refused_before_send",
                            "not_sent": True,
                            "charge_pico": 0,
                        }
                    ],
                )
            return result

    client = FirstReview(analyzed=True)
    client.state["questions"][0].update(answer="At admission", status="answered")
    monkeypatch.setattr(flow, "render_result", lambda *args: flow.ui.label("Verified draft"))
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            if outcome != "history":
                press(tree, "Confirm summary and build SQL")
                for _ in range(8):
                    await asyncio.sleep(0)
            assert "Verified draft" in tree.text
            assert client.retries == int(outcome in {"ready", "refused_again"})
            assert any(c == "prepare_resume" for c, _ in client.calls)
            await restore()
            assert client.retries == int(outcome in {"ready", "refused_again"})
            assert client.state["questions"][0]["answer"] == "At admission"
    asyncio.run(check())


def test_blocking_answer_prevents_sql_and_saved_scope_build_uses_remaining_budget(
    render, monkeypatch
):
    client = IntakeClient(analyzed=True)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            press(tree, "Confirm summary and build SQL")
            await asyncio.sleep(0)
            assert "Answer the blocking questions" in tree.text
            assert not any(m == "authorize_run" for m, _ in client.calls)
            answer = next(f for f in tree.of_type("Textarea") if f._props["label"] == "Your answer")
            answer.value = "At the first qualifying visit"
            await asyncio.sleep(0)
            press(tree, "Confirm summary and build SQL")
            await asyncio.sleep(0)
        assert [p["cap_usd"] for m, p in client.calls if m == "authorize_run"] == [49]
        assert [p["action"] for m, p in client.calls if m == "prepare_intake"] == ["build", "build"]

    asyncio.run(check())


def test_failed_save_cannot_start_analysis(render, monkeypatch):
    client = IntakeClient(fail_save=True)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            tree.of_type("Textarea")[0].value = "New synthetic request"
            press(tree, "Analyze request")
            await asyncio.sleep(0)
        assert "changed in another view" in tree.text
        assert not any(m == "prepare_intake" for m, _ in client.calls)

    asyncio.run(check())


def test_confirm_only_preserves_saved_answers_and_reopens_at_sql_author(render, monkeypatch):
    class LocalConfirmation(IntakeClient):
        capabilities = ("local_scope_confirmation",)
        confirmed = False
        preparing = asyncio.Event()
        resume = asyncio.Event()

        def view(self):
            return {**super().view(), "confirmed": self.confirmed}

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_intake":
                self.preparing.set()
                await self.resume.wait()
            if method == "confirm_contract":
                assert self.prepared and params["contract_sha256"] == self.view()["contract_sha256"]
                self.confirmed = True
                self.state["confirmed"] = {"snapshot_sha256": "f" * 64}
            return await super().request(method, params, **kwargs)

    client = LocalConfirmation(analyzed=True)
    client.state["questions"][0].update(answer="Use the admission date.", status="answered")
    checks = [
        {"text": "Check local codes.", "kind": "source", "scope_field": "variables"},
        {"text": "Verify the roster file.", "kind": "input", "scope_field": "cohort"},
        {"text": "Verify release permission.", "kind": "access", "scope_field": "deliverables"},
    ]
    client.state["summary"].update(
        verification_tasks=checks, implementation_notes=[c["text"] for c in checks]
    )
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert "Saved clarification answers" in tree.text
            for item in checks:
                assert item["text"] in tree.text
            assert "Keep selected checks for SQL" not in tree.button_labels()
            monkeypatch.setattr(
                flow, "configured_cap", lambda: pytest.fail("Paid policy used for confirmation")
            )
            press(tree, "Confirm scope only")
            await asyncio.wait_for(client.preparing.wait(), timeout=2)
            assert "Checking your saved answers and preparing the scope." in tree.text
            press(tree, "Confirm scope only")
            await asyncio.sleep(0)
            client.resume.set()
            await asyncio.sleep(0)
            await restore()
            assert "Start SQL author" in tree.button_labels()
            assert "Confirm scope only" not in tree.button_labels()
            assert not any(f._props.get("label") == "Your answer" for f in tree.of_type("Textarea"))
            assert "Scope confirmed and ready for the SQL author." in tree.text
            for item in checks:
                assert item["text"] in tree.text
            assert "Confirmation does not authorize a data release." in tree.text
        assert client.state["questions"][0]["answer"] == "Use the admission date."
        assert [p["action"] for m, p in client.calls if m == "prepare_intake"] == ["build"]
        assert sum(m == "confirm_contract" for m, _ in client.calls) == 1
        assert not any(m in {"probe_run", "authorize_run", "start_run"} or
                       (m == "intake_update" and p["action"] in {"answer", "scope"})
                       for m, p in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("check_state", ["passed", "missing", "different_sql", "invalid"])
def test_prepare_latest_saved_sql_reuses_confirmed_answers_without_a_provider(
        render, monkeypatch, check_state):
    from hashlib import sha256

    class RevisionClient(IntakeClient):
        capabilities = ("rebuild_saved_sql", "local_scope_confirmation")
        def __init__(self, **kwargs):
            super().__init__(**kwargs)
            self.parent = {"artifact_id": "result", "sha256": "a" * 64}
            self.index = {"artifact_id": "revisions", "sha256": "b" * 64}
            self.checks = {"artifact_id": "checks", "sha256": "d" * 64}
            self.sql = "SELECT 'source'"
            self.sql_hash = sha256(self.sql.encode()).hexdigest()

        def view(self):
            return {**super().view(), "confirmed": True, "artifact": self.parent,
                    "sql_revisions_artifact": self.index,
                    "sql_validations_artifact": self.checks if check_state != "missing" else None}

        async def artifact(self, run_id, reference):
            if reference == self.index:
                record = {"schema": "case360_sql_review_revision/1", "revision": 1,
                          "sql": self.sql, "sql_sha256": self.sql_hash, "run_id": run_id,
                          "execution_status": "NOT_EXECUTED", "dry_run_status": "NOT_RUN",
                          "inherited_validation": False, "parent": {
                              "artifact_sha256": self.parent["sha256"], "package_sha256": "c" * 64}}
                return {"schema": "case360_sql_review_history/1", "records": [record]}
            if reference == self.checks:
                configuration = {"dryRun": True, "query": {"query": self.sql}}
                item = {"sql_sha256": self.sql_hash, "status": "PASS", "http_status": 200,
                        "request": {"configuration": configuration},
                        "response": {"configuration": {"dryRun": True}, "statistics": {"n": 1}}}
                if check_state == "invalid":
                    item["response"] = {}
                return {"schema": "case360_sql_validation_history/1", "records": [{
                    "run_id": run_id, "revision": 1, "sequence": 1, "results": [item],
                    "sql_sha256": "e" * 64 if check_state == "different_sql" else self.sql_hash,
                    "status": "PASS", "executed_queries": 0, "clinical_approval": False}]}
            result = await super().artifact(run_id, reference)
            if reference == self.parent:
                result.update(packages=[{"package_sha256": "c" * 64}], execution_status="FAILED",
                              stop_reason="EXTERNAL_INPUT_NOT_IN_CONTRACT:codes")
            return result

    client = RevisionClient(analyzed=True)
    client.state["confirmed"] = {"snapshot_sha256": "f" * 64}
    client.state["questions"][0].update(answer="Use the admission date.", status="answered")
    detail_views = []
    monkeypatch.setattr(flow, "render_result", lambda *args: detail_views.append(args))
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert "V2 is the current SQL draft." in tree.text
            assert "outside the confirmed scope" not in tree.text
            assert "Continue saved review" not in tree.button_labels()
            assert "Continue the V1 review" not in tree.button_labels()
            expected = {"passed": "BigQuery dry run passed.", "missing": "No matching BigQuery",
                        "different_sql": "No matching BigQuery", "invalid": "could not be verified"}
            assert expected[check_state] in tree.text
            assert ("dry run passed" in tree.text) == (check_state == "passed")
            original_actions = detail_views[-1][3]
            original_actions()
            assert "Continue the V1 review" in tree.button_labels()
            press(tree, "Prepare a new draft from V2")
            await asyncio.sleep(0)
            await restore()
            assert "Start SQL author" in tree.button_labels()
        selections = [p["saved_sql"] for m, p in client.calls if m == "prepare_intake"]
        assert selections == [{"revision": 1, "sha256": client.index["sha256"]}]
        assert client.state["questions"][0]["answer"] == "Use the admission date."
        assert not any(m in {"intake_update", "probe_run", "authorize_run", "start_run"}
                       for m, _ in client.calls)
    asyncio.run(check())


@pytest.mark.parametrize("repaired", [False, True])
def test_prepare_original_sql_without_creating_a_fake_user_revision(render, monkeypatch, repaired):
    class OriginalClient(IntakeClient):
        capabilities = (
            "rebuild_original_sql",
            "rebuild_current_package",
            "local_scope_confirmation",
        )

        def view(self):
            return {**super().view(), "confirmed": True,
                    "artifact": {"artifact_id": "result", "sha256": "a" * 64}}

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(packages=[{"package_sha256": "f" * 64}], execution_status="FAILED")
                if repaired:
                    result["packages"].append({"package_sha256": "e" * 64,
                                               "package": {"cohort": {"sql": "SELECT 1"}}})
            return result

    client = OriginalClient(analyzed=True)
    client.state["confirmed"] = {"snapshot_sha256": "b" * 64}
    client.state["questions"][0].update(answer="At admission", status="answered")
    monkeypatch.setattr(flow, "render_result", lambda *args: None)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert "Continue saved review" in tree.button_labels()
            press(
                tree,
                "Prepare a new draft from the current SQL"
                if repaired
                else "Prepare a new draft from V1",
            )
            await asyncio.sleep(0)
            await restore()
            assert "Start SQL author" in tree.button_labels()
        assert [p["saved_sql"] for m, p in client.calls if m == "prepare_intake"] == [
            {"revision": 0, "sha256": "a" * 64}]
        assert not any(m in {"intake_update", "save_sql_revision", "probe_run", "authorize_run",
                             "start_run", "resume_run"} for m, _ in client.calls)
        assert client.state["questions"][0]["answer"] == "At admission"
    asyncio.run(check())


@pytest.mark.parametrize("verified", [True, False, None, "renewed"])
@pytest.mark.parametrize("interruption", ["planning", "draft", "review"])
def test_saved_sql_continues_only_from_verified_checkpoint(
        render, monkeypatch, verified, interruption):
    action = {"planning": "Continue SQL preparation", "draft": "Continue drafting SQL",
              "review": "Continue saved review"}[interruption]

    class SavedReviewClient(IntakeClient):
        resumed = False

        def view(self):
            view = super().view()
            view["execution_status"] = "COMPLETED" if self.resumed else "FAILED"
            return view

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_resume":
                self.calls.append((method, copy.deepcopy(params)))
                if verified is None:
                    mode = "resume_confirmed_planning" if interruption == "planning" else ""
                    return {"can_resume": False, "verified_checkpoint": True,
                            "code": "CHECKPOINT_READ_ONLY", "mode": mode,
                            "reused_generation": interruption == "review",
                            "reuses_confirmed_plan": interruption == "planning"}
                if verified == "renewed":
                    return {"can_resume": True, "checkpoint_sha256": "c" * 64,
                            "resume_request_id": "resume-retry-" + "a" * 64}
                return {"can_resume": verified, "checkpoint_sha256": "c" * 64}
            if method == "resume_run":
                self.calls.append((method, copy.deepcopy(params)))
                assert kwargs["run_id"] == "synthetic"
                key = "resume-retry-" + "a" * 64 if verified == "renewed" else "resume-" + "c" * 64
                assert kwargs["request_id"] == key
                self.resumed = True
                return {**self.view(), "execution_status": "RUNNING"}
            if method == "get_run" and self.resumed:
                assert "Analysis in progress" in tree.text
                assert "Saved SQL" not in tree.text
                assert action not in tree.button_labels()
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                cut = interruption != "review" and not self.resumed
                result.update(execution_status=self.view()["execution_status"],
                              packages=[] if cut else [{"sql": "saved synthetic SQL"}],
                              ledger=[{"phase": "generate", "billing_model": "gemini-4-neon",
                                       "finish": "MAX_TOKENS"}] if cut else [],
                              scope_confirmation_required=False)
                if cut and interruption == "planning":
                    result.update(conversation={"intake_review_required": False},
                                  ledger=[{"phase": "intake"}, {"phase": "intake-compact"}])
            return result

    client = SavedReviewClient(analyzed=True)
    client.state["questions"][0].update(answer="At index date", status="answered")
    monkeypatch.setattr(flow, "render_result", lambda *args: flow.ui.label("Saved SQL"))
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        real_sleep = asyncio.sleep
        monkeypatch.setattr(flow.asyncio, "sleep", lambda _: real_sleep(0))
        with tree.client:
            await restore()
            assert action in tree.button_labels()
            press(tree, action)
            for _ in range(5):
                await real_sleep(0)
            assert client.resumed is bool(verified)
            assert client.state["questions"][0]["answer"] == "At index date"
            assert not any(m in {"prepare_intake", "authorize_run", "start_run"}
                           for m, _ in client.calls)
            if verified:
                assert action not in tree.button_labels()
                assert [p for m, p in client.calls if m == "resume_run"] == [
                    {"checkpoint_sha256": "c" * 64}
                ]
            elif verified is None:
                assert "Model access is off" in tree.text
                assert "No model request was sent" in tree.text
                assert not any(m == "resume_run" for m, _ in client.calls)
            else:
                assert "could not be verified" in tree.text
                if interruption != "review":
                    assert "saved work and recorded charges are available in history" in tree.text
                else:
                    assert "Open saved SQL and study decisions to review the draft" in tree.text
                assert not any(m == "resume_run" for m, _ in client.calls)

    asyncio.run(check())


def test_continue_refreshes_a_receipt_that_arrived_while_the_page_was_open(render, monkeypatch):
    class NewCharge(IntakeClient):
        pending = None

        def view(self):
            return {**super().view(), "execution_status": "FAILED",
                    "pending_review_receipt": self.pending}

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_resume":
                self.calls.append((method, params))
                self.pending = {"phase": "review-part-3", "charge_pico": 2340000000000}
                return {"can_resume": False, "code": "REVIEW_RECEIPT_PENDING",
                        "pending_review_receipt": self.pending}
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            item = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                item.update(execution_status="FAILED", scope_confirmation_required=False,
                            packages=[{"sql": "SELECT 1"}])
            return item

    client = NewCharge(analyzed=True)
    monkeypatch.setattr(flow, "render_result", lambda *args: flow.ui.label("Saved SQL"))
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            press(tree, "Continue saved review")
            for _ in range(5):
                await asyncio.sleep(0)
            assert "SQL review paused at group 3" in tree.text
            assert "$2.34 USD is reserved" in tree.text
            assert "Continue saved review" not in tree.button_labels()
            assert "Check saved receipt" in tree.button_labels()
            assert not any(method == "resume_run" for method, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("state, message", [
    ("absent", "No response was saved"),
    ("partial", "saved response is incomplete"),
    ("unverified", "could not be verified"),
    ("usage_verified", "verified usage"),
])
def test_review_receipt_message_only_displays_safe_receipt_details(state, message):
    info = {"status": state, "sent_at": "2026-11-30T10:00:00.000Z",
            "request_ref": "f" * 16, "body": "private notes", "sql": "SELECT private_id"}
    text = flow.review_receipt_message({"receipt_check": info})
    assert message in text and "No new request was sent" in text
    assert "2026-11-30 10:00:00 UTC" in text and "Reference " + "f" * 16 in text
    assert "private" not in text
    info.update(request_ref="private field", sent_at="private notes")
    assert "private" not in flow.review_receipt_message({"receipt_check": info})
    assert "No verified receipt" in flow.review_receipt_message({})


@pytest.mark.parametrize("later_attempt", [False, True])
def test_pending_review_keeps_draft_and_checks_receipt_without_redispatch(
        render, monkeypatch, later_attempt):
    class PendingReview(IntakeClient):
        def view(self):
            view = {**super().view(), "execution_status": "FAILED"}
            if later_attempt:
                view["pending_review_receipt"] = {
                    "phase": "review-part-2", "charge_pico": 5955424200000}
            return view

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_resume":
                self.calls.append((method, params))
                return {"can_resume": False, "code": "REVIEW_RECEIPT_PENDING",
                        "receipt_check": {"status": "partial" if later_attempt else "absent",
                                          "request_ref": "abcdef0123456789"}}
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(
                    execution_status="FAILED", packages=[{"sql": "SELECT study_id FROM roster"}],
                    ledger=[] if later_attempt else [{
                        "phase": "review-part-2", "charge_pico": 5955424200000,
                        "charge_basis": "full_reservation_uncertain"}],
                    scope_confirmation_required=False,
                )
            return result

    client = PendingReview(analyzed=True)
    client.state["questions"][0].update(answer="At admission", status="answered")
    late_callbacks = []

    def render_late(result, _run_id, _reference, _actions, updated):
        flow.ui.label(result["packages"][0]["sql"])
        late_callbacks.append(updated)

    monkeypatch.setattr(flow, "render_result", render_late)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for _ in range(2):
                await restore()
                assert "SQL review paused at group 2" in tree.text
                assert "Reference abcdef0123456789" in tree.text
                assert "$5.96 USD is reserved" in tree.text
                if later_attempt:
                    assert "original draft is out of date" in tree.text
                assert "SELECT study_id FROM roster" in tree.text
                assert "Continue saved review" not in tree.button_labels()
                assert "Confirm summary and build SQL" not in tree.button_labels()
                assert "Confirm scope only" not in tree.button_labels()
                press(tree, "Check saved receipt")
                await asyncio.sleep(0)
                assert "Reference abcdef0123456789" in tree.text
                assert ("saved response is incomplete" if later_attempt
                        else "No response was saved") in tree.text
                # Loading the latest revision can finish after the receipt check or reopen.
                for callback in late_callbacks:
                    callback({"revision": 1}, None)
                    callback({"revision": 1}, {"status": "PASS"})
                assert "V2 is the current SQL draft" not in tree.text
                assert "will not send it again" in tree.text
        assert client.state["questions"][0]["answer"] == "At admission"
        # Two read-only probes on restore and two explicit refreshes.
        assert [m for m, _ in client.calls].count("prepare_resume") == 4
        assert not any(m in {"resume_run", "prepare_intake", "authorize_run", "start_run"}
                       for m, _ in client.calls)

    asyncio.run(check())


def test_analyze_starts_ai_review_of_pending_documents_and_meeting_notes(render, monkeypatch):
    client = IntakeClient()
    client.state["sources"] = [
        {"id": "source-" + kind, "name": kind + ".md", "kind": kind,
         "disposition": "pending", "extraction_status": "EXTRACTED", "segments": 1,
         "warnings": [], "transcription": ""}
        for kind in ["document", "meeting"]
    ]
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert tree.text.count("Included · AI will review") == 2
            assert tree.button_labels().count("View source") == 2
            assert "Review source" not in tree.button_labels()
            press(tree, "Analyze request")
            await asyncio.sleep(0)
        assert [p["action"] for m, p in client.calls if m == "prepare_intake"] == ["analyze"]
        assert len([m for m, _ in client.calls if m == "start_run"]) == 1
        assert not any(
            m == "intake_update" and p["action"] == "source_review" for m, p in client.calls
        )
        assert all(s["disposition"] == "pending" for s in client.state["sources"])
        assert flow.progress_text({"kind": "model", "phase": "intake-source-lookup-1"}) == (
            "AI is reading your attachments and meeting notes"
        )

    asyncio.run(check())


def test_retry_uses_frozen_inputs_and_does_not_prepare_or_authorize_twice(render, monkeypatch):
    client = IntakeClient(prepared=True)
    client.fail_probe = True
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert not tree.of_type("Textarea")[0].enabled
            press(tree, "Retry and continue")
            await asyncio.sleep(0)
            assert "Connection check timed out" in tree.text
            client.fail_probe = False
            press(tree, "Retry and continue")
            await asyncio.sleep(0)
        assert not any(m == "prepare_intake" for m, _ in client.calls)
        assert len([m for m, _ in client.calls if m == "authorize_run"]) == 1
        assert tree.of_type("Textarea")[0].value == "Synthetic study request.  \n"

    asyncio.run(check())


def test_researcher_export_projects_only_public_wording():
    state = {
        "questions": [
            {
                "id": "private_table",
                "researcher_text": "Which care locations?",
                "analyst_text": "project.dataset.private_table",
                "answer": "Private",
            },
            {"researcher_text": "Use private_table?"},
        ]
    }
    result = researcher_export(state)
    assert "Which care locations?" in result
    assert "private_table" not in result
    assert "Private" not in result


def suggested_client():
    client = IntakeClient(analyzed=True)
    client.state["questions"][0]["suggestions"] = [{
        "answer": "At the first qualifying visit.",
        "rationale": "This keeps one consistent index event per participant.",
        "analyst_rationale": "Verify pat_enc.contact_date against the live schema.",
        "basis": "inference", "recommended": True,
        "source_refs": [{"source_id": "REQUEST", "locator": "request",
                         "quote": "Synthetic study request."}],
    }]
    return client


def test_analyst_coverage_follows_the_displayed_notes_without_answering(render, monkeypatch):
    from casefinder.case360.intake import researcher_export

    class Survey(IntakeClient):
        async def request(self, method, params=None, **kwargs):
            if method == "intake_update" and params["action"] == "scope":
                value = params["value"]
                assert set(value) == {"reader_coverage", "covered"}
                assert value["reader_coverage"] == "d" * 64
                self.state["reader_coverage"]["pending"] = not value["covered"]
                self.calls.append((method, copy.deepcopy(params)))
                self.state["revision"] += 1
                return {"artifact": {"artifact_id": "intake"}}
            return await super().request(method, params, **kwargs)

    client = Survey(analyzed=True)
    original = copy.deepcopy(client.state["questions"])
    note = "Early wording about the format of the export."
    client.state.update(
        reader_review={"notes": [{"kind": "draft", "text": note}]},
        reader_coverage={"sha256": "d" * 64, "pending": True},
    )
    checks = [
        {"text": "Check export permission.", "kind": "access"},
        {"text": "Check time stamp availability.", "kind": "source"},
    ]
    client.state["summary"].update(
        implementation_notes=[c["text"] for c in checks], reader_checks=checks
    )
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert "Analyst check needed" in tree.text and note in tree.text
            assert "Release permission" in tree.text and "Source check" in tree.text
            exported = researcher_export(client.state)
            assert "When should age be measured?" in exported
            assert note not in exported and all(c["text"] not in exported for c in checks)
            press(tree, "All topics are covered")
            await asyncio.sleep(0)
            assert "Analyst check saved" in tree.text
            assert client.state["reader_coverage"]["pending"] is False
            press(tree, "Reopen analyst check")
            await asyncio.sleep(0)
            assert client.state["reader_coverage"]["pending"] is True
            assert client.state["questions"] == original
            assert not any(m in {"prepare_intake", "start_run"} for m, _ in client.calls)

    asyncio.run(check())
    error = BridgeError("READER_COVERAGE_REQUIRED", "Sensitive details")
    assert "Source notes for the analyst" in flow.intake_failure_message(error)


def test_changed_topics_require_a_new_review_even_with_no_investigator_questions(
    render, monkeypatch
):
    client = IntakeClient(analyzed=True)
    client.state.update(
        reader_review={"notes": [{"kind": "draft", "text": "Early notes"}]},
        reader_coverage={"sha256": "c" * 64, "pending": True},
        questions=[],
    )
    session = flow.IntakeSession(client)
    monkeypatch.setattr(flow, "IntakeSession", lambda *args, **kwargs: session)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            session.state["reader_coverage"] = {"sha256": "e" * 64, "pending": True}
            press(tree, "All topics are covered")
            await asyncio.sleep(0)
            assert not any(m == "intake_update" for m, _ in client.calls)

    asyncio.run(check())


def test_suggestion_is_optional_editable_shared_and_never_applied_on_render(render, monkeypatch):
    client = suggested_client()
    client.state["questions"][0]["answer"] = "My unfinished answer"
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert "Recommended answer" in tree.text
            assert "AI inference — requires your decision" in tree.text
            assert "pat_enc" not in tree.text
            assert client.state["questions"][0]["answer"] == "My unfinished answer"
            assert client.state["questions"][0]["status"] == "pending"
            assert not any(m == "intake_update" for m, _ in client.calls)
            press(tree, "Use this answer")
            await asyncio.sleep(0)
            assert client.state["questions"][0]["answer"] == "At the first qualifying visit."
            assert client.state["questions"][0]["status"] == "answered"
            field = next(f for f in tree.of_type("Textarea") if f._props["label"] == "Your answer")
            field.value = "At the first qualifying visit after enrollment."
            await asyncio.sleep(0)
            tree.of_type("Toggle")[0].value = "Analyst"
            await asyncio.sleep(0)
            assert "pat_enc.contact_date" in tree.text
            assert client.state["questions"][0]["answer"].endswith("after enrollment.")
        assert not any(
            m in {"prepare_intake", "authorize_run", "start_run"} for m, _ in client.calls
        )

    asyncio.run(check())


def test_answer_refreshes_decisions_and_preserves_an_edit_queued_during_save(render, monkeypatch):
    class Survey(IntakeClient):
        async def request(self, method, params=None, **kwargs):
            if method == "intake_update" and params["action"] == "answer":
                await self.release.wait()
                result = await super().request(method, params, **kwargs)
                self.state["summary"]["fields"]["age_reference"] = "On enrollment"
                self.state["membership_answer_history"] = [self.state["questions"].pop(0)]
                self.state["questions"].pop(0)  # A redundant paraphrase was retired.
                return result
            return await super().request(method, params, **kwargs)

    client = Survey(analyzed=True)
    client.release = asyncio.Event()
    client.state["questions"].append(dict(
        client.state["questions"][0], id="age-again", researcher_text="Age on which date?"
    ))
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            current, duplicate = [
                f for f in tree.of_type("Textarea") if f._props.get("label") == "Your answer"
            ]
            fields = {f._props.get("label"): f for f in tree.of_type("Textarea")}
            current.value = "On enrollment"
            await asyncio.sleep(0)
            fields["Data variables"].value = "Total score"
            await asyncio.sleep(0)
            client.release.set()
            for _ in range(5):
                await asyncio.sleep(0)
            assert fields["Age reference"].value == "On enrollment"
            assert current.enabled and not duplicate.enabled
            assert "No longer requested" in tree.text
            assert "Required questions still open" not in tree.text
            assert client.state["summary"]["fields"]["age_reference"] == "On enrollment"
            assert client.state["summary"]["fields"]["variables"] == "Total score"
            press(tree, "Save scope edits")
            await asyncio.sleep(0)
            assert [p["action"] for m, p in client.calls if m == "intake_update"] == [
                "answer", "scope"
            ]
            await restore()
            assert "Previously answered" in tree.text
            assert "Age on which date?" not in tree.text
            assert "On enrollment" in tree.text

    asyncio.run(check())


def test_follow_up_from_an_answer_is_reachable_and_old_notes_are_not_restored(
    render, monkeypatch
):
    class FollowUp(IntakeClient):
        async def request(self, method, params=None, **kwargs):
            result = await super().request(method, params, **kwargs)
            if method == "intake_update" and params["action"] == "answer":
                self.state["summary"]["assumptions"] = ["Confirm which programs to include."]
                self.state["questions"].append(dict(
                    self.state["questions"][0], id="program", answer="", status="pending",
                    researcher_text="Should weekend programs count?",
                ))
            return result

    client = FollowUp(analyzed=True)
    client.state["summary"]["assumptions"] = ["Age at which event?"]
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            fields = {f._props.get("label"): f for f in tree.of_type("Textarea")}
            fields["Your answer"].value = "First day of the program."
            for _ in range(3):
                await asyncio.sleep(0)
            assert next(f.value for k, f in fields.items() if k.startswith("Open decisions")) == (
                "Confirm which programs to include."
            )
            assert next(b for b in tree.buttons() if b.text == "Review new questions").visible
            press(tree, "Review new questions")
            await asyncio.sleep(0)
            assert "Should weekend programs count?" in tree.text
            assert "Required questions still open · 1" in tree.text
            assert [p["action"] for m, p in client.calls if m == "intake_update"] == ["answer"]

    asyncio.run(check())


def test_late_answer_to_a_retired_question_never_reaches_the_engine():
    client = IntakeClient(analyzed=True)
    session = flow.IntakeSession(client)

    async def check():
        await session.load("synthetic")
        async with session.lock:
            queued = asyncio.create_task(session.update("answer", {
                "question_id": "age", "text": "Tomorrow", "status": "answered",
            }))
            await asyncio.sleep(0)
            session.state["questions"].clear()
        with pytest.raises(BridgeError) as error:
            await queued
        assert "no longer" in flow.intake_failure_message(error.value)
        assert all(method != "intake_update" for method, _ in client.calls)

    asyncio.run(check())


def test_stale_suggestions_cannot_replace_an_answer(render, monkeypatch):
    client = suggested_client()
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            client.state["analysis_stale"] = True
            # Exercise the real stale-state path after a normal source-changing action.
            tree.of_type("Textarea")[0].value = "Changed study request"
            await asyncio.sleep(0)
            press(tree, "Use this answer")
            await asyncio.sleep(0)
        assert client.state["questions"][0]["answer"] == ""
        assert "Update scope analysis" in tree.text

    asyncio.run(check())


def test_export_includes_plain_suggestions_without_analyst_details_or_saved_answers():
    client = suggested_client()
    client.state["questions"][0]["answer"] = "Private answer"
    exported = researcher_export(client.state)
    assert "At the first qualifying visit." in exported
    assert "AI inference" in exported
    assert "pat_enc" not in exported and "Private answer" not in exported
    client.state["analysis_stale"] = True
    assert "At the first qualifying visit." not in researcher_export(client.state)


def test_retry_after_authorization_does_not_authorize_again(render, monkeypatch):
    client = IntakeClient(prepared=True)
    client.fail_start = True
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            press(tree, "Retry and continue")
            await asyncio.sleep(0)
            assert "Start response interrupted" in tree.text
            press(tree, "Retry and continue")
            await asyncio.sleep(0)
        assert len([m for m, _ in client.calls if m == "authorize_run"]) == 1
        assert len([m for m, _ in client.calls if m == "start_run"]) == 2
        assert tree.of_type("Textarea")[0].value == "Synthetic study request.  \n"

    asyncio.run(check())


@pytest.mark.parametrize('recovery', ['suggestion_recovery', 'scope_recovery'])
def test_recovered_advice_can_be_answered_and_continued_without_another_intake_analysis(
    render, monkeypatch, recovery
):
    class RecoveredClient(IntakeClient):
        async def artifact(self, run_id, reference):
            value = await super().artifact(run_id, reference)
            if reference['artifact_id'] != 'intake':
                value.update(
                    execution_status='FAILED', quality_status='HOLD',
                    stop_reason='Error: terminated',
                    contract={'requirements': []},
                )
            return value

    client = RecoveredClient(analyzed=True)
    client.state['questions'] = suggested_client().state['questions']
    client.state[recovery] = {
        'prior_scope_retained': True, 'recovered_suggestions': 1, 'additional_model_calls': 0,
    }
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, 'loop', asyncio.get_running_loop())
        with tree.client:
            await restore()
            if recovery == 'scope_recovery':
                assert 'Questions and scope recovered.' in tree.text
                assert 'The document review was reused.' in tree.text
                assert 'Previous attempt details' in tree.text
            else:
                assert 'Suggestions recovered.' in tree.text
                assert 'Your previous scope and document review are preserved.' in tree.text
                assert 'Interrupted attempt details' in tree.text
            assert not any(m in {'prepare_intake', 'start_run'} for m, _ in client.calls)
            press(tree, 'Use this answer')
            await asyncio.sleep(0)
            assert client.state['questions'][0]['status'] == 'answered'
            press(tree, 'Confirm summary and build SQL')
            await asyncio.sleep(0)
        assert [p['action'] for m, p in client.calls if m == 'prepare_intake'] == ['build']
        assert [p['cap_usd'] for m, p in client.calls if m == 'authorize_run'] == [49]

    asyncio.run(check())

def test_source_recovery_button_requires_an_interrupted_document_phase():
    from casefinder.ui.case360_intake import interrupted_source_review

    cut = {"execution_status": "FAILED", "ledger": [{"phase": "intake-source-decision"}]}
    assert interrupted_source_review(cut)
    pending = {"pending_phases": ["intake-source-decision"]}
    assert interrupted_source_review({"execution_status": "FAILED", "source_charge_check": pending})
    assert not interrupted_source_review({**cut, "execution_status": "COMPLETED"})
    reviewed = {**cut, "intake_source_review": {"working_notes": "saved"}}
    assert not interrupted_source_review(reviewed)
    assert not interrupted_source_review({**cut, "ledger": [{"phase": "generate"}]})
def test_blocked_draft_status_explains_undeclared_category_inputs():
    from casefinder.ui.case360_intake import interrupted_sql_status

    assert "outside the confirmed scope" in interrupted_sql_status(
        {"stop_reason": "Package violates shared contract: EXTERNAL_INPUT_NOT_IN_CONTRACT:codes"}
    )
    assert "interrupted" in interrupted_sql_status({"stop_reason": "Transport error"})



def test_completed_source_read_is_not_a_receipt_for_the_scope_call(render, monkeypatch):
    class PendingScope(IntakeClient):
        async def artifact(self, run_id, reference):
            value = await super().artifact(run_id, reference)
            if reference["artifact_id"] != "intake":
                value.update(
                    execution_status="FAILED", packages=[], contract={"requirements": []},
                    quality_status="HOLD", intake_source_review={"consulted_records": ["abc"]},
                    ledger=[{"phase": "intake", "charge_basis": "full_reservation_uncertain"}],
                )
                value["budget"]["uncertain_reservation_usd"] = 0.73
            return value

    client = PendingScope(analyzed=True)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        for _ in range(2):
            tree, restore = setup(render, monkeypatch, client)
            with tree.client:
                await restore()
                assert "avoid a duplicate charge" in tree.text
                assert not any(
                    m in {"prepare_intake", "authorize_run", "start_run"} for m, _ in client.calls
                )

    asyncio.run(check())


def test_pending_source_receipt_persists_on_reopen_and_two_continue_clicks(render, monkeypatch):
    class Pending(IntakeClient):
        async def artifact(self, run_id, reference):
            value = await super().artifact(run_id, reference)
            if reference['artifact_id'] != 'intake':
                value.update(execution_status='FAILED', packages=[], contract={'requirements': []},
                             quality_status='HOLD', ledger=[{'phase': 'intake-source-decision'}])
                value['budget']['uncertain_reservation_usd'] = 1.18
            return value

        async def request(self, method, params=None, **kwargs):
            if method == 'prepare_intake':
                self.calls.append((method, params))
                raise BridgeError('SOURCE_RECEIPT_PENDING', 'Pending')
            return await super().request(method, params, **kwargs)

    client = Pending(analyzed=True)

    async def check():
        monkeypatch.setattr(core, 'loop', asyncio.get_running_loop())
        for _ in range(2):
            tree, restore = setup(render, monkeypatch, client)
            with tree.client:
                await restore()
                assert 'charge stays reserved' in tree.text
                press(tree, 'Continue reading sources')
                await asyncio.sleep(0)
                assert 'No new request was sent' in tree.text
        assert [m for m, _ in client.calls].count('prepare_intake') == 2
        assert not any(m in {'authorize_run', 'probe_run', 'start_run'} for m, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("handoff,stale", [(False, True), (True, True), (True, False)])
def test_scope_changes_keep_prior_sql_visible_without_inheriting_its_review(
        render, monkeypatch, handoff, stale):
    saved = "WITH encounters AS (SELECT 1 AS id) SELECT id FROM encounters"

    class ScopeClient(IntakeClient):
        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(execution_status="COMPLETED", quality_status="HOLD",
                              packages=[{"package_sha256": "4" * 64,
                                         "package": {"cohort": {"sql": saved}}}],
                              scope_confirmation_required=False)
            return result

    client = ScopeClient(analyzed=True)
    client.state.update(revision=2, analysis_stale=stale)
    if handoff:
        client.state["review_scope_handoff"] = {"token": "saved"}
    client.state["questions"][0].update(answer="At admission", status="answered")
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for _ in range(2):
                await restore()
                assert "This SQL belongs to the earlier scope." in tree.text
                assert [node.content for node in tree.of_type("Code")].count(saved) == 1
                assert ("Build from the saved SQL and study decision" in tree.button_labels()
                        ) == (handoff and not stale)
                assert "Pilot review hold closed" not in tree.text
            assert not any(m in {"authorize_run", "start_run", "resume_run", "intake_update"}
                           for m, _ in client.calls)

    asyncio.run(check())


def test_verified_sql_survives_intake_loss_after_result_arrives(render, monkeypatch):
    saved = "WITH visits AS (SELECT 1 AS event) SELECT event FROM visits"

    class Disconnected(IntakeClient):
        loads = 0

        async def artifact(self, run_id, reference):
            if reference["artifact_id"] == "intake":
                self.loads += 1
                if self.loads > 1:
                    raise TimeoutError("intake unavailable")
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                result.update(execution_status="COMPLETED", quality_status="HOLD",
                              packages=[{"package": {"cohort": {"sql": saved}}}])
            return result

    client = Disconnected(analyzed=True)
    tree, restore = setup(render, monkeypatch, client)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            await restore()
            assert client.loads == 2
            assert "Review status pending" in tree.text
            assert [node.content for node in tree.of_type("Code")].count(saved) == 1
            actions = {"Continue saved review", "Validate SQL (dry run)"}
            assert not set(tree.button_labels()) & actions
            assert all(m in {"intake_get", "get_run"} for m, _ in client.calls)

    asyncio.run(check())


@pytest.mark.parametrize("notice", [False, True])
def test_draft_reservation_reopens_as_read_only_even_after_an_earlier_cutoff(
        render, monkeypatch, notice):
    from casefinder.ui.case360_details import draft_receipt_message

    held = {"phase": "generate-continue-1", "charge_pico": 2_420_000_000_000}

    class AuthorClient(IntakeClient):
        def view(self):
            item = {**super().view(), "execution_status": "FAILED"}
            if notice:
                item["pending_draft_receipt"] = held
            return item

        async def request(self, method, params=None, **kwargs):
            if method == "prepare_resume":
                self.calls.append((method, params))
                await asyncio.sleep(0)
                return {"can_resume": False, "code": "DRAFT_RECEIPT_PENDING",
                        "pending_draft_receipt": held,
                        "receipt_check": {"status": "absent", "request_ref": "d" * 16,
                                          "body": "do not display"}}
            return await super().request(method, params, **kwargs)

        async def artifact(self, run_id, reference):
            result = await super().artifact(run_id, reference)
            if reference["artifact_id"] == "result":
                ledger = [{"phase": "generate", "billing_model": "gemini-4-neon",
                           "finish": "MAX_TOKENS"}]
                # A later attempt may be more recent than the visible report.
                if not notice:
                    ledger.append({**held, "charge_basis": "full_reservation_uncertain"})
                result.update(execution_status="FAILED", quality_status="HOLD",
                              ledger=ledger, packages=[], stop_reason="network interrupted")
            return result

    client = AuthorClient(analyzed=True)
    client.state["questions"][0].update(answer="At library registration", status="answered")
    state = copy.deepcopy(client.state)
    tree, restore = setup(render, monkeypatch, client)
    monkeypatch.setattr(flow, "render_result", lambda *args: None)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            for _ in range(2):
                await restore()
                assert "At library registration" in tree.text
                assert "USD 2.42 reservation" in tree.text
                assert "final charge is unknown" in tree.text
                assert "Continue drafting SQL" not in tree.button_labels()
                assert "Confirm summary and build SQL" not in tree.button_labels()
                assert "Confirm scope only" not in tree.button_labels()
                analysis = next(b for b in tree.buttons() if b.text == "Analyze request")
                assert not analysis.visible and not analysis.enabled
                press(tree, "Check saved receipt")
                press(tree, "Check saved receipt")
                for _ in range(5):
                    await asyncio.sleep(0)
                assert "Reference " + "d" * 16 in tree.text
                assert "do not display" not in tree.text
                assert "No new request was sent" in tree.text
                assert "billing contact" in tree.text

    asyncio.run(check())
    assert client.state == state
    calls = [op for op, _ in client.calls]
    assert calls.count("prepare_resume") == 2
    assert set(calls) <= {"get_run", "intake_get", "prepare_resume"}
    assert "simulated" in draft_receipt_message({"ledger_is_synthetic": True},
                                                 {"pending_draft_receipt": held})


def test_only_the_current_unsettled_author_step_can_hold_a_draft():
    from casefinder.ui.case360_details import draft_receipt_message, pending_draft_receipt

    row = {"phase": "generate", "charge_pico": 1_000_000_000_000,
           "charge_basis": "full_reservation_uncertain", "error": "private notes"}
    report = {"execution_status": "FAILED", "ledger": [row]}
    assert "private" not in draft_receipt_message(report)
    for phase in ("generate-cohort", "generate-part-2", "author-lookup-7"):
        assert pending_draft_receipt({**report, "ledger": [{**row, "phase": phase}]})
    for state in ("COMPLETED", "RUNNING", "PREPARED"):
        assert not pending_draft_receipt({**report, "execution_status": state})
    for update in ({"finish": "STOP"}, {"finish": "MAX_TOKENS"}, {"finish": "CONTINUATION"},
                   {"response_sha256": "a" * 64}, {"not_sent": True}, {"phase": "intake"},
                   {"phase": "generateExtra"}, {"phase": "repair"}, {"phase": "review"},
                   {"charge_pico": 0}, {"charge_pico": True}, {"charge_pico": "raw"}):
        assert not pending_draft_receipt({**report, "ledger": [row, {**row, **update}]})
    for ledger in ([], None, {}, [None], [45]):
        assert not pending_draft_receipt({**report, "ledger": ledger})
