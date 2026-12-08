"""A resumed first draft must be readable before the review exits."""

import asyncio

import pytest
from nicegui import core, ui

from casefinder.case360 import session
from casefinder.ui import case360_history, case360_page

SQL = "WITH cards AS (SELECT 1031 AS card) SELECT card FROM cards"
FIRST = {"artifact_id": "first_draft", "sha256": "1" * 64}
REPORT = {"artifact_id": "result", "sha256": "2" * 64}
LAST = {"artifact_id": "result", "sha256": "3" * 64}
PHASE = "Independent review pending"


class Review:
    capabilities = ("first_draft",)

    def __init__(self, active=False):
        self.active = active
        self.entered = asyncio.Event()
        self.finish = asyncio.Event()
        self.completed = asyncio.Event()
        self.calls = []
        self.artifacts = []
        self.failure = False
        self.reads = 0
        self.park = False
        self.reading = asyncio.Event()
        self.release = asyncio.Event()
        self.detached = True
        self.retry = False

    def view(self, run_id):
        row = {"revision": 1, "run_id": run_id, "mode": "request",
               "execution_status": "INTERRUPTED", "phase": "SAVED", "artifact": REPORT}
        if run_id == "second" or not self.active:
            return row
        if self.finish.is_set():
            return {**row, "execution_status": "FAILED" if self.failure else "COMPLETED",
                    "artifact": LAST, "draft_available": True,
                    **({"first_draft_artifact": FIRST} if self.failure else {})}
        return {**row, "execution_status": "RUNNING", "phase": "REVIEW",
                "draft_available": True,
                **({"first_draft_artifact": FIRST} if self.detached else {"artifact": FIRST})}

    async def request(self, method, params=None, *, run_id=None, request_id=None):
        self.calls.append((method, run_id, request_id))
        if method == "list_runs":
            return {"total": 2, "runs": [self.view("one"), self.view("second")]}
        if method == "prepare_resume":
            retry = {"resume_request_id": "resume-retry-" + "a" * 64} if self.retry else {}
            return {**retry, "can_resume": True, "verified_checkpoint": True, "budget": {},
                    "checkpoint_sha256": "c" * 64, "mode": "resume_desktop_generation",
                    "reused_generation": False}
        if method == "resume_run":
            self.active = True
            return self.view(run_id)
        assert method == "get_run"
        if self.active and run_id == "one":
            self.reads += 1
            if self.reads >= 2 and not self.finish.is_set():
                self.entered.set()
                await self.finish.wait()
        return self.view(run_id)

    async def artifact(self, run_id, ref):
        self.artifacts.append((run_id, ref))
        pack = {"packages": [{"version": 1, "package": {"cohort": {"sql": SQL}}}]}
        if ref == FIRST:
            self.reading.set()
            if self.park:
                await self.release.wait()
            return {**pack, "execution_status": "RUNNING", "quality_status": "HOLD"}
        if ref == LAST:
            self.completed.set()
            if not self.failure:
                return {**pack, "execution_status": "COMPLETED", "quality_status": "HOLD"}
        return {"execution_status": "FAILED", "quality_status": "HOLD", "packages": [],
                "note": "Interrupted review" if ref == LAST else "Start of " + run_id}


def exercise(render, monkeypatch, client, task):
    monkeypatch.setattr(session, "client", lambda: client)

    def show(result, run_id, ref):
        ui.label(result.get("note", "Finished review for " + run_id))
        for pkg in result["packages"]:
            ui.code(pkg["package"]["cohort"]["sql"], language="sql")

    monkeypatch.setattr(case360_page, "render_result", show)
    tree = render(case360_history.render_history)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())

        def click(label):
            tree.press(next(b for b in tree.buttons() if b.text == label and not b.is_deleted))

        with tree.client:
            click("Refresh history")
            await asyncio.sleep(0)
            tree.of_type("Select")[0].value = ["one"]
            click("Open selected request")
            await asyncio.sleep(0)
            try:
                await task(tree, click)
            finally:
                client.finish.set()
                client.release.set()
                await asyncio.sleep(0)

    asyncio.run(check())


@pytest.mark.parametrize("scenario", ["resume", "reopen", "failed", "previous protocol", "renewed"])
def test_live_recovery(render, monkeypatch, scenario):
    client = Review(active=scenario == "reopen")
    client.failure = scenario == "failed"
    client.retry = scenario == "renewed"
    client.detached = scenario != "previous protocol"

    async def check(tree, click):
        if scenario != "reopen":
            click("Check saved checkpoint")
            await asyncio.sleep(0)
            assert ("Sign-in stopped the previous attempt" in tree.text) == client.retry
            click("Resume verified checkpoint")
            click("Resume verified checkpoint")
        await asyncio.wait_for(client.entered.wait(), 4)
        assert SQL in tree.text and PHASE.lower() in tree.text.lower()
        assert client.artifacts.count(("one", FIRST)) == 1
        dispatches = [c for c in client.calls if c[0] == "resume_run"]
        key = "resume-retry-" + "a" * 64 if client.retry else "resume-" + "c" * 64
        expected = [] if scenario == "reopen" else [("resume_run", "one", key)]
        assert dispatches == expected
        client.finish.set()
        await asyncio.wait_for(client.completed.wait(), 3)
        await asyncio.sleep(0)
        assert SQL in tree.text
        assert ("Interrupted review" if client.failure else "Finished review for one") in tree.text
        assert "Start of one" not in tree.text

    exercise(render, monkeypatch, client, check)


def test_late_draft_does_not_replace_another_request(render, monkeypatch):
    client = Review(active=True)
    client.park = True

    async def check(tree, click):
        await asyncio.wait_for(client.reading.wait(), 3)
        tree.of_type("Select")[0].value = ["second"]
        click("Open selected request")
        await asyncio.sleep(0)
        client.release.set()
        client.finish.set()
        await asyncio.sleep(0.1)
        assert "Start of second" in tree.text and SQL not in tree.text
        assert ("one", LAST) not in client.artifacts

    exercise(render, monkeypatch, client, check)


@pytest.mark.parametrize("failure", ["report", "preview"])
def test_a_failed_read_keeps_the_other_artifact_and_does_not_restart(
    render, monkeypatch, failure
):
    class Interrupted(Review):
        async def artifact(self, run_id, ref):
            if ref == (LAST if failure == "report" else FIRST):
                if ref == LAST:
                    self.completed.set()
                raise TimeoutError("private diagnostic")
            return await super().artifact(run_id, ref)

    client = Interrupted(active=True)
    client.failure = True

    async def check(tree, click):
        await asyncio.wait_for(client.entered.wait(), 4)
        client.finish.set()
        await asyncio.wait_for(client.completed.wait(), 3)
        await asyncio.sleep(0)
        assert "private diagnostic" not in tree.text
        if failure == "report":
            assert SQL in tree.text and "Could not refresh review status" in tree.text
        else:
            assert "Interrupted review" in tree.text and "Could not verify the draft" in tree.text
        assert not any(c[0] == "resume_run" for c in client.calls)

    exercise(render, monkeypatch, client, check)


@pytest.mark.parametrize("retry", [None, 7, "", "resume-" + "a" * 64,
                                   "resume-retry-" + "f" * 63, "resume-retry-" + "A" * 64])
def test_bad_retry_never_falls_back_to_the_old_receipt(retry):
    with pytest.raises(ValueError, match="could not be verified"):
        session.resume_request_id({"can_resume": True, "checkpoint_sha256": "c" * 64,
                                   "resume_request_id": retry})


def test_read_only_checkpoint_cannot_reuse_a_retry_key():
    with pytest.raises(ValueError, match="could not be verified"):
        session.resume_request_id({"can_resume": False, "checkpoint_sha256": "c" * 64,
                                   "resume_request_id": "resume-retry-" + "a" * 64})


class PausedReview(Review):
    def __init__(self):
        super().__init__()
        self.progress = {
            "schema": "case360_study_progress/1", "total": 2, "pending": 2, "completed": 0,
            "next": "review", "pause": "INTERRUPTION", "sql_saved": True,
            "saved_review": {"run_id": "one", "version": 1,
                             "package_sha256": "b" * 64, "rounds": []},
        }
        self.proof = {
            "mode": "resume_initial_review", "checkpoint_sha256": "d" * 64,
            "preserves_prior_charges": True, "reused_generation": True, "can_resume": True,
            "budget": {"remaining_usd": 4, "uncertain_reservation_usd": 0},
        }
        self.fail_probe = False

    def view(self, run_id):
        row = super().view(run_id)
        if run_id == "one" and not self.active:
            row["study_progress"] = self.progress
        return row

    async def request(self, method, params=None, *, run_id=None, request_id=None):
        if method == "prepare_resume":
            self.calls.append((method, run_id, request_id))
            if self.fail_probe:
                raise TimeoutError("private diagnostic")
            return self.proof
        return await super().request(method, params, run_id=run_id, request_id=request_id)

    async def artifact(self, run_id, ref):
        if ref != REPORT or run_id != "one":
            return await super().artifact(run_id, ref)
        return {"execution_status": "INTERRUPTED", "quality_status": "HOLD",
                "contract": {"requirements": [
                    {"id": "P1", "statement": "Only returned passes"},
                    {"id": "P2", "statement": "Require a route"},
                ]},
                "packages": [{"version": 1, "package_sha256": "b" * 64,
                              "package": {"cohort": {"sql": SQL}}}]}


def test_review_checkpoint_is_checked_locally_and_double_click_only_resumes_once(
    render, monkeypatch,
):
    client = PausedReview()

    async def check(tree, click):
        assert SQL in tree.text and "Review paused · 2 requirements remaining" in tree.text
        assert "without starting a paid call" in tree.text
        assert [m for m, _, _ in client.calls].count("prepare_resume") == 1
        assert not any(m == "resume_run" for m, _, _ in client.calls)
        click("Resume verified checkpoint")
        click("Resume verified checkpoint")
        await asyncio.wait_for(client.entered.wait(), 4)
        assert [c for c in client.calls if c[0] == "resume_run"] == [
            ("resume_run", "one", "resume-" + "d" * 64)
        ]
        assert SQL in tree.text

    exercise(render, monkeypatch, client, check)


@pytest.mark.parametrize("scenario", [
    "expired", "stale", "other SQL", "receipt", "budget", "drafting", "different count",
    "no proof", "decision",
])
def test_history_keeps_the_draft_but_never_resumes_on_open(render, monkeypatch, scenario):
    client = PausedReview()
    if scenario == "expired":
        client.fail_probe = True
    elif scenario == "stale":
        client.progress["stale"] = 1
    elif scenario == "other SQL":
        client.progress["saved_review"]["package_sha256"] = "f" * 64
    elif scenario == "receipt":
        client.proof.update(code="REVIEW_RECEIPT_PENDING", can_resume=False)
    elif scenario == "budget":
        client.proof["budget"]["remaining_usd"] = 0
    elif scenario == "drafting":
        client.proof["reused_generation"] = False
    elif scenario == "different count":
        client.proof["pending_requirements"] = 1
    elif scenario == "no proof":
        client.proof.pop("checkpoint_sha256")
    else:
        client.progress.update(pause="RESEARCHER_DECISION", next="clarify")

    async def check(tree, click):
        assert SQL in tree.text and "Resume verified checkpoint" not in tree.button_labels()
        assert not any(m == "resume_run" for m, _, _ in client.calls)
        if scenario in {"stale", "other SQL", "decision"}:
            assert not any(m == "prepare_resume" for m, _, _ in client.calls)
        if scenario == "receipt":
            assert "reservation is retained" in tree.text
        if scenario == "expired":
            assert "private diagnostic" not in tree.text
            assert "Could not check the saved review" in tree.text
            client.fail_probe = False
            click("Check saved checkpoint")
            await asyncio.sleep(0)
            assert "Resume verified checkpoint" in tree.button_labels()
            assert not any(m == "resume_run" for m, _, _ in client.calls)

    exercise(render, monkeypatch, client, check)
