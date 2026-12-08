"""User decisions through real NiceGUI callbacks; no private runtime or data."""
import asyncio
import hashlib
import json
from unittest.mock import AsyncMock

import pytest

from casefinder.case360 import session
from casefinder.ui import case360_close, case360_history


def test_checkpoint_explains_what_exists_before_first_sql():
    proof = {"mode": "resume_confirmed_planning", "reused_generation": False}
    assert "no SQL draft yet" in case360_history.checkpoint_message(proof)
    replay = case360_history.checkpoint_message({**proof, "reuses_confirmed_plan": True})
    assert "reuse the saved plan" in replay and "generated SQL" not in replay
    assert "generated SQL" in case360_history.checkpoint_message({"reused_generation": True})


def test_unfunded_findings_distinguish_a_refusal_from_an_unconfirmed_charge():
    from casefinder.ui.case360_details import local_checkpoint_message

    proof = {"can_resume": False, "code": "REVIEW_BUDGET_HOLD", "verified_checkpoint": True,
             "completed_requirements": 8, "total_requirements": 11, "pending_requirements": 3,
             "required_reservation_usd": 2.0,
             "budget": {"remaining_usd": 1.15, "uncertain_reservation_usd": 0}}
    message = local_checkpoint_message(proof)
    assert "8 of 11 requirements reviewed. 3 pending" in message
    assert "$2.00 reservation" in message and "$1.15 left" in message
    assert "never sent or charged" in message
    for invalid in ({"can_resume": True}, {"total_requirements": 10}, {"pending_requirements": 0},
                    {"required_reservation_usd": float("nan")}, {"required_reservation_usd": 1.15},
                    {"budget": {"remaining_usd": 0, "uncertain_reservation_usd": 1}}):
        assert not local_checkpoint_message({**proof, **invalid})


def test_shared_pilot_refusal_is_not_an_exhausted_request_or_a_retry():
    from casefinder.ui.case360_details import local_checkpoint_message

    proof = {
        "can_resume": False,
        "code": "REVIEW_BUDGET_HOLD",
        "verified_checkpoint": True,
        "completed_requirements": 0,
        "total_requirements": 12,
        "pending_requirements": 12,
        "required_reservation_usd": 2.0,
        "budget_scope": "tester",
        "budget": {"remaining_usd": 8.0, "uncertain_reservation_usd": 0},
    }
    message = local_checkpoint_message(proof)
    assert (
        "0 of 12 requirements reviewed. 12 pending" in message and "total pilot budget" in message
    )
    assert "$2.00 reservation" in message and "never sent or charged" in message
    assert "Beta settings" in message and "$8.00 left" not in message
    for invalid in (
        {"can_resume": True},
        {"budget_scope": "other"},
        {"budget_scope": "request"},
        {"required_reservation_usd": 0},
        {"budget": {"remaining_usd": 8, "uncertain_reservation_usd": 1}},
    ):
        assert not local_checkpoint_message({**proof, **invalid})


def test_offline_checkpoint_shows_exact_saved_boundary_without_resume(render, monkeypatch):
    from nicegui import core

    class ReadOnly(SyntheticClient):
        def __init__(self):
            super().__init__()
            self.proof = {"can_resume": False, "code": "CHECKPOINT_READ_ONLY",
                          "verified_checkpoint": True, "mode": "resume_confirmed_planning",
                          "reuses_confirmed_plan": True}

        async def request(self, method, params=None, **kwargs):
            if method == "get_run":
                return {**self.rows[0], "execution_status": "INTERRUPTED"}
            if method == "prepare_resume":
                self.calls.append((method, params, kwargs))
                await asyncio.sleep(0)
                return self.proof
            return await super().request(method, params, **kwargs)

    client = ReadOnly()
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
            await asyncio.sleep(0)
            tree.of_type("Select")[0].value = ["run-synthetic"]
            tree.press(next(b for b in tree.buttons() if b.text == "Open selected request"))
            await asyncio.sleep(0)
            button = next(b for b in tree.buttons() if b.text == "Check saved checkpoint")
            for expected in ("Output plan verified", "Saved SQL verified", "could not be verified"):
                tree.press(button)
                tree.press(button)
                for _ in range(3):
                    await asyncio.sleep(0)
                assert expected in tree.text and button.enabled
                assert "Resume verified checkpoint" not in tree.button_labels()
                if expected.startswith("Output"):
                    assert "No SQL draft yet" in tree.text and "Model access is off" in tree.text
                    client.proof.update(mode="resume_initial_review", reused_generation=True)
                else:
                    assert "Output plan verified" not in tree.text
                    client.proof.update(can_resume=True, verified_checkpoint=False)
        assert [m for m, _, _ in client.calls].count("prepare_resume") == 3
        assert all(m != "resume_run" for m, _, _ in client.calls)

    asyncio.run(check())


def test_list_warning_requires_matching_sql_and_list_and_does_not_decide_eligibility(render):
    from casefinder.ui.case360_result import render_study_list_check

    sql = "SELECT 1 AS fixture"
    cohort = {"sql": sql, "external_inputs": [
        {"name": "case360_study_rows", "local_study_list": {"sha256": "c" * 64}}]}
    package = {"package": {"cohort": cohort}}
    check = {"cohort_sha256": hashlib.sha256(sql.encode()).hexdigest(), "source_sha256": "c" * 64,
             "fields": [{"name": "accepted", "encoding": "YES_NO", "tests": ["PRESENCE"]},
                        {"name": "active", "encoding": "ZERO_ONE", "tests": ["VALUE_TEST"]}]}
    tree = render(lambda: render_study_list_check(check, package))
    assert "accepted (yes / no)" in tree.text and "accepts either value" in tree.text
    assert "active (0 / 1)" in tree.text and "Verify that the correct side qualifies" in tree.text
    for altered in ({"source_sha256": "a" * 64}, {"cohort_sha256": "b" * 64},
                    {"fields": [{"name": "private text", "encoding": "YES_NO", "tests": []}]}):
        tree = render(lambda row=altered: render_study_list_check({**check, **row}, package))
        assert "could not be verified" in tree.text
        assert "private text" not in tree.text and "accepts either value" not in tree.text


def test_installed_references_stay_separate_and_fail_closed_across_pages(render, monkeypatch):
    from nicegui import core

    method = "check_saved_references"
    client = SyntheticClient()
    client.capabilities = []
    pins = {"artifact_sha256": "a"*64, "contract_sha256": "b"*64, "snapshot_sha256": "c"*64}
    view = {"contract_sha256": pins["contract_sha256"],
            "artifact": {"sha256": pins["artifact_sha256"]},
            "reference_snapshot": pins["snapshot_sha256"]}
    assert not render(lambda: case360_history._offer_reference_check(client, "run", view)).buttons()
    client.capabilities = [method]

    def page(i):
        src = "demo.shc_clarity_filtered_latest.loans"
        ref = src.rpartition(".")[0] + ".zc_state"
        col = f"state{i}_c"
        book = {"field": src + "." + col, "status": "EXAMPLES_ONLY", "catalog": ref,
                "physical_table": ref, "key": "state_c", "observed_at": "2026-02-01",
                "examples": [["A", "Returned"]]}
        row = {"table": src, "requirement_ids": ["R3"], "lookup_requirement_ids": {col: ["R3"]},
               "lookup_examples_only": {col: book}}
        return {**pins, "schema": "case360_installed_references/1", "saved_snapshot": "d"*64,
                "total": 2, "status": "EXAMPLES_ONLY", "has_examples": True,
                "sources": [row], "offset": i, "next_offset": None if i else 1,
                "source_map_sha256": "e"*64, "imported_at": "2026-02-02", "remote_calls": 0,
                "review_changed": False}

    tree = render(lambda: case360_history._offer_reference_check(client, "run", view))
    button = next(b for b in tree.buttons() if b.text == "Check installed code references")

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        for corrupt in (None, {"saved_snapshot": "f"*64}, {"sources": [{}]}, {"offset": 0},
                        {"remote_calls": 1}, {"review_changed": True}, {"sources": []}):
            async def read(method, params, *, run_id, changes=corrupt):
                await asyncio.sleep(0)
                i = params["offset"]
                return {**page(i), **(changes if changes and i else {})}
            client.request = AsyncMock(side_effect=read)
            tree.press(button)
            tree.press(button)
            for _ in range(6):
                await asyncio.sleep(0)
            assert button.enabled
            calls = client.request.await_args_list
            assert len(calls) == 2
            for i, call in enumerate(calls):
                assert call.args == (method, {**pins, "offset": i})
                assert call.kwargs == {"run_id": "run"}
            labels = [el.text for el in tree.of_type("Label")]
            if corrupt:
                assert "A · Returned" not in labels
                assert any("Could not verify" in label for label in labels)
            else:
                assert labels.count("A · Returned") == 2
                assert any("different snapshot · dddddddddddd" in label for label in labels)
                assert any("Installed references · 2026-02-02 · cccccccccccc" in t for t in labels)
    asyncio.run(check())


class SyntheticClient:
    def __init__(self):
        self.calls = []
        self.rows = [{"run_id": "run-synthetic", "revision": 1, "execution_status": "DRAFT",
                      "process_active": False, "created_at": "synthetic", "mode": "request"}]
        self.quiescing = False
        self.closed = False

    async def request(self, method, params=None, **kwargs):
        self.calls.append((method, params, kwargs))
        if method == "list_runs":
            return {"runs": self.rows.copy(), "total": len(self.rows)}
        if method == "prepare_cleanup":
            return {"id": "cleanup-synthetic", "plan_sha256": "a" * 64,
                    "runs": [{"run_id": "run-synthetic", "inventory": {"files": 3, "bytes": 42},
                              "blocked": None}], "resources": []}
        if method == "cleanup_data":
            self.rows.clear()
            return {"status": "PARTIAL", "results": [
                {"id": "run-synthetic", "status": "DELETED"},
                {"id": "snapshot-synthetic", "status": "BLOCKED", "code": "FILESYSTEM_ERROR"}]}
        if method == "cancel_run":
            self.rows[0]["process_active"] = False
            self.rows[0]["execution_status"] = "INTERRUPTED"
        return {}

    async def close(self):
        self.closed = True


def test_history_previews_and_cancels_without_erasing(render, monkeypatch):
    client = SyntheticClient()
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    async def check():
        from nicegui import core

        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
        await asyncio.sleep(0)
        with tree.client:
            tree.of_type("Select")[0].value = ["run-synthetic"]
        tree.press(next(b for b in tree.buttons() if b.text == "Clean data"))
        await asyncio.sleep(0)
        assert "Confirm data cleanup" in tree.text
        assert "3 files · 42 bytes" in tree.text
        tree.press(next(b for b in tree.buttons() if b.text == "Cancel"))
        await asyncio.sleep(0)
        assert not any(c[0] == "cleanup_data" for c in client.calls)
        assert client.rows

    asyncio.run(check())


def test_confirmation_uses_preview_scope_and_reports_partial_cleanup(render, monkeypatch):
    client = SyntheticClient()
    monkeypatch.setattr(session, "client", lambda: client)
    cleared = []
    tree = render(lambda: case360_history.render_history(on_clear=lambda: cleared.append(True)))

    async def check():
        from nicegui import core

        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            tree.of_type("Checkbox")[0].value = True
        tree.press(next(b for b in tree.buttons() if b.text == "Clean data"))
        await asyncio.sleep(0)
        assert client.calls[-1][1] == {
            "run_ids": [], "all_runs": True, "unused_resources": False}
        tree.press(next(b for b in tree.buttons() if b.text == "Confirm cleanup"))
        await asyncio.sleep(0)
        call = next(c for c in client.calls if c[0] == "cleanup_data")
        assert call[1] == {"cleanup_id": "cleanup-synthetic", "plan_sha256": "a" * 64}
        assert "Cleanup: PARTIAL" in tree.text
        assert "FILESYSTEM_ERROR" in tree.text
        assert "uncertain reservations" in tree.text
        assert "Retry this cleanup" in tree.button_labels()
        assert cleared == [True]

    asyncio.run(check())


def test_stop_before_close_verifies_process_exit_and_blocks_new_actions(monkeypatch):
    client = SyntheticClient()
    client.rows[0].update(process_active=True, execution_status="RUNNING")
    monkeypatch.setattr(session, "_client", client)
    monkeypatch.setattr(session, "_closing", False)

    async def check():
        active = await session.begin_close()
        assert len(active) == 1 and client.quiescing
        import pytest

        with pytest.raises(RuntimeError):
            session.client()
        session.return_to_app()
        assert session.client() is client and not client.quiescing
        await session.begin_close()
        await session.stop_for_close()
        assert client.closed
        assert any(c[0] == "cancel_run" for c in client.calls)

    asyncio.run(check())


def test_unverified_exit_keeps_window_open_and_client_available(monkeypatch):
    client = SyntheticClient()
    client.rows[0].update(process_active=True, execution_status="INTERRUPTED")
    monkeypatch.setattr(session, "_client", client)
    monkeypatch.setattr(session, "_closing", False)

    async def check():
        import pytest

        await session.begin_close()
        with pytest.raises(RuntimeError, match="could not be verified"):
            await session.stop_for_close()
        assert not client.closed
        session.return_to_app()
        assert session.client() is client

    asyncio.run(check())


def test_reconnect_is_explicit_and_does_not_retry_a_command(monkeypatch):
    old = SyntheticClient()
    old.closed = True
    new = SyntheticClient()
    new.open = AsyncMock()
    monkeypatch.setattr(session, "_client", old)
    monkeypatch.setattr(session, "_closing", False)
    monkeypatch.setattr(session, "discover", lambda: "synthetic")
    monkeypatch.setattr(session, "Client", lambda runtime: new)
    assert asyncio.run(session.reconnect()) is new
    new.open.assert_awaited_once()
    assert new.calls == []


def test_close_dialog_return_does_not_cancel_work(render, monkeypatch):
    monkeypatch.setattr(session, "begin_close", AsyncMock(return_value=[{}]))
    stop = AsyncMock()
    monkeypatch.setattr(session, "stop_for_close", stop)
    returned = []
    monkeypatch.setattr(session, "return_to_app", lambda: returned.append(True))
    callbacks = {}
    monkeypatch.setattr(case360_close.ui, "on",
                        lambda name, handler: callbacks.update({name: handler}))
    tree = render(case360_close.install)

    async def check():
        with tree.client:
            await callbacks["case360-close-request"]()
        assert "Stop and close" in tree.button_labels()
        tree.press(next(b for b in tree.buttons() if b.text == "Return to app"))
        assert returned == [True]
        stop.assert_not_awaited()

    asyncio.run(check())


def test_reopened_draft_preserves_text_and_centers(render):
    from casefinder.ui.case360_page import render_preparation

    contract = {"sources": [{"id": "REQUEST", "excerpt": "Synthetic orders age 1 to 18."},
                            {"id": "CENTERS", "excerpt": "Requested centers: LPCH."}],
                "excluded_case_ids": ["SYNTHETIC"], "external_inputs": [{"name": "cohort_ids"}]}
    tree = render(lambda: render_preparation(previous_run="run-synthetic", draft=contract))
    assert tree.of_type("Textarea")[0].value == "Synthetic orders age 1 to 18."
    assert tree.of_type("Select")[0].value == ["LPCH"]
    assert not next(b for b in tree.buttons() if b.text == "Start authorized request").enabled


def test_partial_review_shows_the_saved_sql_in_history(render, monkeypatch):
    from nicegui import core

    client = SyntheticClient()
    client.rows[0].update(execution_status="RUNNING", draft_available=True,
                          artifact={"sha256": "a" * 64})
    query = "SELECT sample_key FROM synthetic_samples"
    result = {"execution_status": "RUNNING", "packages": [
        {"package": {"cohort": {"sql": query}},
         "deliveries": [{"id": "counts", "sql": "SELECT 1"}]}]}
    client.artifact = AsyncMock(return_value=result)
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
        await asyncio.sleep(0)
        with tree.client:
            tree.of_type("Select")[0].value = ["run-synthetic"]
        client.request = AsyncMock(return_value=client.rows[0])
        tree.press(next(b for b in tree.buttons() if b.text == "Open selected request"))
        await asyncio.sleep(0)
        assert "independent review pending" in tree.text
        assert any(getattr(el, "content", None) == query for el in tree.elements)
        assert not any("Resume verified" in label for label in tree.button_labels())

    asyncio.run(check())


def test_history_reads_saved_code_sources_once_and_never_borrows_another_runs_labels(
    render, monkeypatch,
):
    from nicegui import core

    client = SyntheticClient()
    client.rows[0]["artifact"] = {"sha256": "d" * 64}
    client.rows.append({**client.rows[0], "run_id": "run-other", "artifact": {"sha256": "e" * 64}})
    src = "demo.shc_clarity_filtered_latest.loans"
    ref = "demo.shc_clarity_filtered_latest.zc_state"
    book = {"field": src + ".state_c", "status": "EXAMPLES_ONLY", "catalog": ref,
            "physical_table": ref, "key": "state_c", "observed_at": "2026-01-01",
            "examples": [["A", "Returned"]]}
    record = {"sources": [{"table": src, "requirement_ids": ["R3"],
                           "lookup_requirement_ids": {"state_c": ["R3"]},
                           "lookup_examples_only": {"state_c": book}}]}
    part = {"type": "text", "text": json.dumps(record)}
    later = {"tool": "starr_prior_lookup", "result": {"content": [part]}}
    first = {"tool": "source_map_lookup", "result": {"content": [
        {"type": "text", "text": '{"sources":[]}'}, {"type": "text", "text": "invalid"},
    ]}}
    other = {"tool": "other_observation", "result": {"content": [part]}}
    partial = {**book, "examples": [["A"]]}
    broken = {"sources": [{**record["sources"][0], "lookup_examples_only": {"state_c": partial}}]}
    bad = {"tool": "source_map_lookup",
           "result": {"content": [{"type": "text", "text": json.dumps(broken)}]}}
    client.artifact = AsyncMock(side_effect=[{"source_evidence": [first, later, later]},
                                             {"source_evidence": [first, other, bad]}])
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
        await asyncio.sleep(0)
        client.request = AsyncMock(side_effect=client.rows)
        for row, expected in zip(client.rows, (1, 0), strict=True):
            with tree.client:
                tree.of_type("Select")[0].value = [row["run_id"]]
            tree.press(next(b for b in tree.buttons() if b.text == "Open selected request"))
            await asyncio.sleep(0)
            texts = [el.text for el in tree.of_type("Label")]
            assert texts.count("A · Returned") == expected
            assert texts.count("Study requirements · R3") == expected
        assert all(call.args[0] == "get_run" for call in client.request.await_args_list)
        assert [call.args[0] for call in client.artifact.await_args_list] == [
            "run-synthetic", "run-other",
        ]
    asyncio.run(check())


def test_source_handoff_keeps_pending_evidence_and_never_promises_existing_sql():
    from casefinder.ui.case360_details import local_checkpoint_message

    proof = {"verified_checkpoint": True, "mode": "resume_desktop_generation",
             "reuses_saved_sources": True, "reused_generation": False,
             "unverified_requirements": 3, "can_resume": False, "code": "CHECKPOINT_READ_ONLY"}
    text = local_checkpoint_message(proof)
    assert "3 requirements still need evidence" in text
    assert "no SQL draft yet" in text and "Model access is off" in text
    hold = local_checkpoint_message({**proof, "code": "RECOVERY_BUDGET_HOLD"})
    assert "pending charges" in hold and "No model request was sent" in hold
    assert "hold for review" in hold
    for key, bad in (("unverified_requirements", -1), ("unverified_requirements", True),
                     ("verified_checkpoint", False), ("reused_generation", True)):
        assert not local_checkpoint_message({**proof, key: bad, "code": "RECOVERY_BUDGET_HOLD"})


def test_rejected_plan_describes_fresh_work_and_keeps_the_budget_hold():
    from casefinder.ui.case360_details import local_checkpoint_message, saved_sources_message

    proof = {"verified_checkpoint": True, "mode": "resume_desktop_generation",
             "reuses_saved_sources": True, "reused_generation": False,
             "unverified_requirements": 0, "replaces_rejected_plan": True,
             "can_resume": False, "code": "RECOVERY_BUDGET_HOLD"}
    messages = ((0, "did not match"), (1, "missed 1 requirement."), (4, "missed 4 requirements."))
    for count, text in messages:
        status = local_checkpoint_message({**proof, "omitted_requirements": count})
        assert text in status and "no SQL draft yet" in status
        assert "pending charges" in status and "No model request was sent" in status
    for invalid in (-1, True, "2", None, 10001):
        assert not saved_sources_message({**proof, "omitted_requirements": invalid})


@pytest.mark.parametrize("rejected", [False, True])
def test_history_can_resume_verified_sources_once_from_a_reopened_request(
    render, monkeypatch, rejected,
):
    from nicegui import core

    class BeforeDraft(SyntheticClient):
        async def request(self, method, params=None, **kwargs):
            if method == "get_run":
                return {**self.rows[0], "execution_status": "FAILED"}
            if method in {"prepare_resume", "resume_run"}:
                self.calls.append((method, params, kwargs))
                await asyncio.sleep(0)
                if method == "resume_run":
                    return {"execution_status": "INTERRUPTED"}
                return {"can_resume": True, "verified_checkpoint": True,
                        "reuses_saved_sources": True, "reused_generation": False,
                        "replaces_rejected_plan": rejected, "omitted_requirements": 2,
                        "mode": "resume_desktop_generation", "unverified_requirements": 1,
                        "checkpoint_sha256": "c" * 64, "budget": {"remaining_usd": 15}}
            return await super().request(method, params, **kwargs)

    client = BeforeDraft()
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            def click(label):
                tree.press(next(b for b in tree.buttons() if b.text == label and not b.is_deleted))

            click("Refresh history")
            await asyncio.sleep(0)
            tree.of_type("Select")[0].value = ["run-synthetic"]
            for _ in range(2):
                click("Open selected request")
                await asyncio.sleep(0)
                click("Check saved checkpoint")
                for _ in range(4):
                    await asyncio.sleep(0)
                assert "1 requirement still needs evidence" in tree.text
                assert "saved sources and remaining budget" in tree.text
                assert ("missed 2 requirements" in tree.text) == rejected
                assert ("new paid draft" in tree.text) == rejected
                assert "Previously generated SQL" not in tree.text
                assert not any(m == "resume_run" for m, _, _ in client.calls)
            click("Resume verified checkpoint")
            click("Resume verified checkpoint")
            for _ in range(6):
                await asyncio.sleep(0)
        attempts = [row for row in client.calls if row[0] == "resume_run"]
        assert attempts == [("resume_run", {"checkpoint_sha256": "c" * 64},
                             {"run_id": "run-synthetic", "request_id": "resume-" + "c" * 64})]
    asyncio.run(check())


def _review_view():
    package = {"version": 2, "package_sha256": "e" * 64}
    result = {"packages": [package], "contract": {"requirements": [
        {"id": "R1", "statement": "One row per item"},
        {"id": "R2", "statement": "Require the return date"},
    ]}}
    full = {"phase": "review", "assessed": 2, "flagged": 1, "carried": 0,
            "remaining": [], "consolidated": True}
    part = {**full, "phase": "final-review", "remaining": ["R2"], "assessed": 1,
            "consolidated": False}
    saved = {**package, "run_id": "run-synthetic", "rounds": [full, part]}
    return result, {"schema": "case360_study_progress/1", "sql_saved": True, "stale": 0,
                    "total": 2, "pending": 0, "completed": 2, "next": "receipt",
                    "version": 3, "source_count": 1, "receipts": 4, "blocked": 0,
                    "pause": "UNKNOWN_CHARGE", "saved_review": saved}


def test_conversation_and_history_show_each_pass_and_preserve_the_charge_hold(render):
    from casefinder.ui.case360_details import history_review, study_card

    result, progress = _review_view()
    for tree in (render(history_review, progress, result, "run-synthetic"),
                 render(study_card, progress, {}, result=result, run_id="run-synthetic")):
        assert "Initial review · 2 of 2 assessed · 1 with open findings" in tree.text
        assert "Final review · 1 of 2 assessed · 1 with open findings · 1 remaining" in tree.text
        assert "2 / 2 completed" not in tree.text
        assert "0 requirements remaining" not in tree.text
        assert "R2 — Require the return date" in tree.text
        assert "charge is unconfirmed" in tree.text
        assert "Continue review" not in tree.button_labels()


def test_rounds_require_a_matching_contract_draft_and_request():
    from casefinder.ui.case360_details import saved_review_lines

    result, progress = _review_view()
    saved = progress["saved_review"]
    for change in ({"version": 1}, {"package_sha256": "d" * 64}, {"run_id": "run-other"},
                   {"rounds": [{"phase": "no-such-phase"}]}, {"rounds": None}):
        changed = {**progress, "saved_review": {**saved, **change}}
        assert saved_review_lines(changed, result, "run-synthetic") == ([], [])
    first, part = saved["rounds"]
    for change in ({"remaining": ["R3"]}, {"remaining": ["R1", "R1"]},
                   {"assessed": True}, {"carried": 1}, {"flagged": 2}, {"consolidated": True}):
        saved["rounds"] = [first, {**part, **change}]
        assert saved_review_lines(progress, result, "run-synthetic") == ([], [])
    saved["rounds"] = []
    assert saved_review_lines(progress, result, "run-synthetic")[0][-1] == (
        "No assessments saved for this version · 2 remaining"
    )
    for change in ({"stale": 1}, {"total": 3}, {"unverified": True}):
        assert saved_review_lines({**progress, **change}, result, "run-synthetic") == ([], [])


def test_a_slow_history_response_cannot_append_an_older_drafts_counts(render, monkeypatch):
    from nicegui import core, ui

    from casefinder.ui import case360_page

    client = SyntheticClient()
    client.rows.append({**client.rows[0], "run_id": "run-other"})
    result, progress = _review_view()
    monkeypatch.setattr(session, "client", lambda: client)
    monkeypatch.setattr(case360_page, "render_result", lambda res, uid, ref: ui.label("SQL " + uid))
    tree = render(case360_history.render_history)
    release = asyncio.Event()

    async def get(method, *, run_id):
        assert method == "get_run"
        if run_id == "run-other":
            await release.wait()
        return {**client.rows[0], "run_id": run_id, "execution_status": "FAILED",
                "study_progress": progress, "artifact": {"sha256": "d" * 64}}

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
        await asyncio.sleep(0)
        client.request = get
        client.artifact = AsyncMock(return_value={**result, "execution_status": "FAILED"})
        for item in ("run-other", "run-synthetic"):
            with tree.client:
                tree.of_type("Select")[0].value = [item]
            tree.press(next(b for b in tree.buttons() if b.text == "Open selected request"))
            await asyncio.sleep(0)
        release.set()
        await asyncio.sleep(0)
        assert "SQL run-synthetic" in tree.text
        assert "SQL run-other" not in tree.text
        assert tree.text.count("Final review · 1 of 2 assessed") == 1
        assert client.artifact.await_count == 1

    asyncio.run(check())


def test_history_checks_draft_receipt_without_reopening_analysis(render, monkeypatch):
    from nicegui import core

    class UnsettledDraft(SyntheticClient):
        async def request(self, method, params=None, **kwargs):
            if method == "get_run":
                return {**self.rows[0], "execution_status": "FAILED",
                        "pending_draft_receipt": {"phase": "generate", "charge_pico": 2 * 10**9}}
            if method == "prepare_resume":
                self.calls.append((method, params, kwargs))
                await asyncio.sleep(0)
                return {"code": "DRAFT_RECEIPT_PENDING", "can_resume": False,
                        "receipt_check": {"status": "partial", "request_ref": "d" * 16,
                                          "sent_at": "internal", "exception": "private"}}
            return await super().request(method, params, **kwargs)

    client = UnsettledDraft()
    monkeypatch.setattr(session, "client", lambda: client)
    tree = render(case360_history.render_history)

    def click(label):
        tree.press(next(b for b in tree.buttons() if b.text == label))

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            click("Refresh history")
            await asyncio.sleep(0)
            tree.of_type("Select")[0].value = ["run-synthetic"]
            for _ in range(2):
                click("Open selected request")
                await asyncio.sleep(0)
                assert "SQL drafting paused" in tree.text
                assert "less than USD 0.01" in tree.text
                click("Check saved checkpoint")
                click("Check saved checkpoint")
                for _ in range(4):
                    await asyncio.sleep(0)
                assert "saved response is incomplete" in tree.text
                assert "Reference " + "d" * 16 in tree.text
                assert "internal" not in tree.text and "private" not in tree.text
                assert "Resume verified checkpoint" not in tree.button_labels()
        assert [m for m, _, _ in client.calls].count("prepare_resume") == 2
        assert all(m != "resume_run" for m, _, _ in client.calls)

    asyncio.run(check())
