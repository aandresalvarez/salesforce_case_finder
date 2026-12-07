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
                           started=started, resume=resume, record=record)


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
