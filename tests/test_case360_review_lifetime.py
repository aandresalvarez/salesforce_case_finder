"""Local saved checks may finish after the analyst has left the request."""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest
from nicegui import core

from casefinder.ui import case360_result as screen


@pytest.fixture
def local_review(monkeypatch, render):
    sql = "WITH source AS (SELECT 1 AS id) SELECT id FROM source"
    result = {"packages": [{"package_sha256": "1" * 64, "version": 1,
                            "package": {"cohort": {"sql": sql}}}]}
    reference = {"sha256": "2" * 64}
    record = {
        "schema": "case360_saved_sql_review/1", "method": "local_saved_checks",
        "run_id": "run-local", "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
        "package_sha256": "1" * 64, "source_artifact_sha256": reference["sha256"],
        "status": "HOLD", "requirements": [], "cohort_register": {}, "study_list": None,
        "prior_reviews_for_package": 0, "outputs": [],
    }
    callbacks = []
    calls = []
    started, resume = asyncio.Event(), asyncio.Event()
    state = SimpleNamespace(delay=None, error=False)

    async def wait_for_stage(stage):
        calls.append(stage)
        if state.delay == stage:
            started.set()
            await resume.wait()
            if state.error:
                raise OSError("Local review is unavailable")

    class Local:
        capabilities = ("review_saved_sql",)

        async def request(self, method, params, *, run_id):
            assert method == "review_saved_sql" and run_id == record["run_id"]
            await wait_for_stage("request")
            return {"artifact": "local-review"}

        async def artifact(self, run_id, key):
            assert run_id == record["run_id"] and key == "local-review"
            await wait_for_stage("artifact")
            return record

    def schedule(delay, callback, *, once):
        assert delay == 0 and once
        callbacks.append(callback)

    monkeypatch.setattr(screen.session, "client", Local)
    monkeypatch.setattr(screen.ui, "timer", schedule)
    tree = render(screen.render_saved_sql_review, result, "run-local", reference)
    return SimpleNamespace(tree=tree, state=state, load=callbacks.pop(), calls=calls,
                           started=started, resume=resume, record=record,
                           package=result["packages"][0])


def test_left_before_first_check_skips_local_read(local_review):
    r = local_review
    r.tree.client.delete()
    asyncio.run(r.load())
    assert not r.calls
    assert not r.tree.elements


@pytest.mark.parametrize("stage", ["request", "artifact"])
@pytest.mark.parametrize("error", [False, True])
@pytest.mark.parametrize("leave_page", [False, True], ids=["replace_view", "close_page"])
def test_late_check_cannot_paint_over_another_view(local_review, stage, error, leave_page):
    r = local_review
    r.state.delay, r.state.error = stage, error

    async def change_view():
        pending = asyncio.create_task(r.load())
        await asyncio.wait_for(r.started.wait(), timeout=2)
        if leave_page:
            r.tree.client.delete()
        else:
            panel = r.tree.of_type("Column")[-1]
            panel.delete()
            with r.tree.client:
                screen.ui.label("Another request")
        previous = list(r.tree.elements)
        r.resume.set()
        await pending
        assert r.tree.elements == previous
        assert r.calls == (["request"] if stage == "request" else ["request", "artifact"])
        if not leave_page:
            assert "Another request" in r.tree.text
            assert "Saved SQL review" not in r.tree.text
            assert "Retry saved checks" not in r.tree.button_labels()

    asyncio.run(change_view())


def test_open_page_still_shows_failure_and_can_retry(local_review, monkeypatch):
    r = local_review
    r.state.delay, r.state.error = "artifact", True

    async def retry():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        r.resume.set()
        await r.load()
        assert "Could not verify the saved SQL review" in r.tree.text
        r.state.error = False
        r.tree.press(next(b for b in r.tree.buttons() if b.text == "Retry saved checks"))
        await asyncio.sleep(0)
        assert "Saved SQL review · Hold" in r.tree.text
        assert "Retry saved checks" not in r.tree.button_labels()
        assert r.calls == ["request", "artifact"] * 2

    asyncio.run(retry())


def test_replaced_message_ignores_old_result_in_same_panel(local_review):
    r = local_review
    r.state.delay = "artifact"

    async def refresh():
        old = asyncio.create_task(r.load())
        await asyncio.wait_for(r.started.wait(), timeout=2)
        r.state.delay = None
        await r.load()
        r.resume.set()
        await old
        assert r.tree.text.count("SQL version 1 ·") == 1
        assert r.tree.button_labels().count("Download saved review") == 1

    asyncio.run(refresh())


@pytest.mark.parametrize("statuses, summary", [
    (["unverified"], "1 requirement · 0 passed · 0 failed · 1 awaiting evidence"),
    (["saved study checks passed", "failed check", "unverified"],
     "3 requirements · 1 passed · 1 failed · 1 awaiting evidence"),
])
def test_review_keeps_missing_evidence_separate_from_failures(local_review, statuses, summary):
    r = local_review
    r.record["requirements"] = [
        {"id": str(n), "statement": "Check the reporting date", "status": status,
         "linked_outputs": [], "failed_checks": []}
        for n, status in enumerate(statuses)
    ]
    asyncio.run(r.load())
    assert summary in r.tree.text
    assert "Saved SQL review · Hold" in r.tree.text


@pytest.mark.parametrize("wait_at", ["before", "get_run", "artifact"])
@pytest.mark.parametrize("operation_failed", [False, True])
def test_leave_saved_review_while_opening(render, monkeypatch, wait_at, operation_failed):
    from casefinder.ui import case360_conversation as conversation
    from casefinder.ui import case360_sql_revisions as revisions

    calls, jobs = [], []
    started, resume = asyncio.Event(), asyncio.Event()

    async def delay(stage):
        calls.append(stage)
        if wait_at == stage:
            started.set()
            await resume.wait()
            if operation_failed:
                raise OSError("Old review is unavailable")

    class Client:
        async def request(self, method, *, run_id):
            assert run_id == "currently-open" and method == "get_run"
            await delay(method)
            return {"artifact": {"sha256": "0" * 64}}

        async def artifact(self, run_id, reference):
            await delay("artifact")
            return {"execution_status": "FAILED"}

    monkeypatch.setattr(revisions.session, "client", Client)
    monkeypatch.setattr(conversation, "active_request", lambda: "currently-open")
    monkeypatch.setattr(revisions.ui, "timer", lambda _, fn, **kw: jobs.append(fn))
    monkeypatch.setattr(screen, "render_result", lambda *_: calls.append("paint"))
    tree = render(revisions.render_saved_review)

    async def leave():
        if wait_at == "before":
            tree.client.delete()
            await jobs[0]()
            assert calls == []
            return
        pending = asyncio.create_task(jobs[0]())
        await asyncio.wait_for(started.wait(), timeout=2)
        tree.client.delete()
        resume.set()
        await pending
        assert calls == (["get_run"] if wait_at == "get_run" else ["get_run", "artifact"])
        assert not tree.elements

    asyncio.run(leave())


@pytest.mark.parametrize("switched", [False, True])
def test_open_review_is_bound_to_the_selected_request(render, monkeypatch, switched):
    from casefinder.ui import case360_conversation as conversation
    from casefinder.ui import case360_sql_revisions as revisions

    calls, jobs = [], []
    active = ["A"]

    class Client:
        async def request(self, method, *, run_id):
            assert method == "get_run" and run_id == "A"
            calls.append("request")
            return {"artifact": {"sha256": "c" * 64}}

        async def artifact(self, run_id, reference):
            assert run_id == "A"
            calls.append("read")
            if switched:
                active[0] = "B"
            return {"execution_status": "FAILED"}

    monkeypatch.setattr(revisions.session, "client", Client)
    monkeypatch.setattr(conversation, "active_request", lambda: active[0])
    monkeypatch.setattr(revisions.ui, "timer", lambda _, fn, **kw: jobs.append(fn))
    monkeypatch.setattr(screen, "render_result", lambda *_: calls.append("paint"))
    tree = render(revisions.render_saved_review)
    asyncio.run(jobs[0]())
    assert calls == ["request", "read"] + ([] if switched else ["paint"])
    assert ("selected request changed" in tree.text) == switched


@pytest.mark.parametrize("wait_at", ["get_run", "revision", "checks", "review_membership"])
def test_leave_versions_stops_the_next_read_or_decision(render, monkeypatch, wait_at):
    from casefinder.ui import case360_sql_revisions as revisions

    calls, jobs = [], []
    started, resume = asyncio.Event(), asyncio.Event()

    async def delay(stage):
        calls.append(stage)
        if wait_at == stage:
            started.set()
            await resume.wait()

    class Client:
        capabilities = ("review_membership",)

        async def request(self, method, params=None, *, run_id):
            assert run_id == "open"
            await delay(method)
            if method == "get_run":
                return {"sql_revisions_artifact": "revision", "sql_validations_artifact": "checks"}
            assert params["token"] is None, "a closed page must not submit a documented decision"
            return {"status": "documented", "token": "private"}

        async def artifact(self, run_id, ref):
            await delay(ref)
            return {"schema": "case360_sql_review_history/1", "records": []}

    monkeypatch.setattr(revisions.session, "client", Client)
    monkeypatch.setattr(revisions.ui, "timer", lambda _, fn, **kw: jobs.append(fn))
    tree = render(revisions.render_versions, {"packages": [{"package_sha256": "a" * 64}]},
                  "open", {"sha256": "b" * 64}, lambda: calls.append("paint"))

    async def leave():
        task = asyncio.create_task(jobs[0]())
        await asyncio.wait_for(started.wait(), timeout=2)
        tree.client.delete()
        resume.set()
        await task
        assert calls[-1] == wait_at
        assert calls.count(wait_at) == 1
        assert not tree.elements

    asyncio.run(leave())


def test_reopened_scope_error_shows_saved_requirements_once_without_echoing_model_ids(render):
    result = {
        "execution_status": "FAILED", "quality_status": "HOLD", "real_provider_calls": 0,
        "stop_reason": "Error: Plan contract invalid: "
                       "UNKNOWN_OR_DUPLICATE_REQUIREMENT:private-name;"
                       "REQUIREMENT_OMITTED:REQ2;REQUIREMENT_OMITTED:REQ2;"
                       "DOMAIN_UNKNOWN_REQUIREMENT:private-name;REQUIREMENT_OMITTED:untrusted",
        "contract": {"requirements": [
            {"id": "REQ1", "statement": "Return one row per loan."},
            {"id": "REQ2", "statement": "Exclude closed branches."},
        ]},
    }
    tree = render(screen.render_result, result)
    assert "does not match the confirmed scope" in tree.text
    assert "Missing from the proposed plan (1)" in tree.text
    assert "REQ2 · Exclude closed branches." in tree.text
    assert "REQ1 · Return one row per loan." not in tree.text
    assert "private-name" not in tree.text and "untrusted" not in tree.text
    assert "REQUIREMENT_OMITTED" not in tree.text
    assert "Quality: HOLD" in tree.text


@pytest.mark.parametrize("affected", ["cohort", "delivery", "older report"])
def test_a_conflicting_declaration_cannot_look_like_a_verified_list(local_review, affected):
    r = local_review
    ok = {"valid": True, "errors": [], "parameters": [{"name": "case360_study_rows"}]}
    bad = {"valid": False, "parameters": [], "errors": [
        "INPUT_DECLARATION_MISMATCH:case360_study_rows",
        "INPUT_DECLARATION_MISMATCH:case360_study_rows",
    ]}
    r.record.update(study_list={"source_id": "file"},
                    cohort_register=bad if affected == "cohort" else ok,
                    outputs=[{"id": "summary", "register": bad if affected == "delivery" else ok,
                              "all_null_fields": [], "referenced_columns_checked": 0,
                              "saved_dry_run": "not recorded as sent"}])
    if affected == "older report":
        r.package["errors"] = ["EXTERNAL_INPUT_NOT_IN_CONTRACT:case360_study_rows"]
        r.record["status"] = "SAVED_CHECKS_PASSED"
    asyncio.run(r.load())
    assert "registered for this SQL" not in r.tree.text
    assert "Saved study checks passed" not in r.tree.text
    assert "Saved SQL review · Hold" in r.tree.text
    assert r.tree.text.count("Check the attached file and confirmed requirements") == 1
    if affected == "delivery":
        assert "Output · summary" in r.tree.text
    elif affected == "cohort":
        assert "Cohort selection" in r.tree.text


@pytest.mark.parametrize("name", ["case360_study_rows", "other_parameter"])
def test_registered_list_message_requires_a_checked_list_parameter(local_review, name):
    r = local_review
    r.record.update(study_list={"source_id": "file"}, cohort_register={
        "valid": True, "errors": [], "parameters": [{"name": name}],
    })
    asyncio.run(r.load())
    assert ("registered for this SQL" in r.tree.text) == (name == "case360_study_rows")


def test_missing_input_name_is_visible_but_untrusted_error_details_are_hidden(local_review):
    r = local_review
    r.record["cohort_register"] = {"valid": False, "parameters": [], "errors": [
        "EXTERNAL_INPUT_NOT_IN_CONTRACT:branch_ids",
        "EXTERNAL_INPUT_NOT_IN_CONTRACT:private details from a model",
    ]}
    asyncio.run(r.load())
    assert "Cohort selection · Missing input branch_ids" in r.tree.text
    assert "private details" not in r.tree.text
