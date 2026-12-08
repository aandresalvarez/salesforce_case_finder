"""A saved, verified draft stays readable when optional review data is unavailable."""
import asyncio
import hashlib

import pytest
from nicegui import core

from casefinder.ui import case360_sql_revisions as panel

FIRST = "WITH first AS (SELECT 100 AS n) SELECT n FROM first"
NEXT = "WITH revised AS (SELECT 101 AS n) SELECT n FROM revised"


def drafts():
    ref = {"sha256": "a" * 64}
    result = {"packages": [{"package_sha256": "b" * 64, "version": 1,
                            "package": {"cohort": {"sql": FIRST}},
                            "deliveries": [{"id": "summary", "sql": "SELECT 42"}]}]}
    revision = {"schema": "case360_sql_review_revision/1", "revision": 1,
                "run_id": "offline", "label": "V2", "sql": NEXT,
                "sql_sha256": hashlib.sha256(NEXT.encode()).hexdigest(),
                "execution_status": "NOT_EXECUTED", "dry_run_status": "NOT_RUN",
                "inherited_validation": False,
                "parent": {"artifact_sha256": ref["sha256"], "package_sha256": "b" * 64},
                "scope_changes": [], "static_review": "Pending", "provenance": {}}
    return ref, result, {"schema": "case360_sql_review_history/1", "records": [revision]}


@pytest.mark.parametrize("failure", ["version index", "revision", "validation", "decision",
                                     "stale revision", "render"])
def test_draft_survives_disconnection_and_retry(render, monkeypatch, failure):
    ref, result, history = drafts()
    loads = []
    calls = []
    down = True

    class Bridge:
        capabilities = ("review_membership",)

        async def request(self, method, params=None, **kw):
            calls.append(method)
            if method == "get_run":
                if down and failure == "version index":
                    raise TimeoutError("sensitive error detail")
                return {"sql_revisions_artifact": "v", "sql_validations_artifact": "c"}
            assert method == "review_membership" and params["answers"] == []
            if down and failure == "decision":
                return {}
            return {"status": "none", "revision": 7 if down and failure == "stale revision" else 1}

        async def artifact(self, run, key):
            if key == "v":
                if down and failure == "revision":
                    return {**history, "records": [{**history["records"][0], "sql": "ALTERED"}]}
                return history
            assert key == "c"
            if down and failure == "validation":
                raise OSError("sensitive error detail")
            return {"schema": "case360_sql_validation_history/1", "records": []}

    def render_list(*args):
        if down and failure == "render":
            raise KeyError("sensitive error detail")

    monkeypatch.setattr(panel, "render_study_list", render_list)
    monkeypatch.setattr(panel.session, "client", Bridge)
    monkeypatch.setattr(panel.ui, "timer", lambda _, callback, **kw: loads.append(callback))

    async def check():
        nonlocal down
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree = render(panel.render_versions, result, "offline", ref, lambda: panel.ui.code(FIRST))
        with tree.client:
            def queries():
                return [code.content for code in tree.of_type("Code")]
            assert FIRST in queries() and "SELECT 42" in queries()
            assert not calls
            await loads.pop(0)()
            assert FIRST in queries() and "SELECT 42" in queries()
            assert (NEXT in queries()) == (failure not in {"version index", "revision"})
            assert "ALTERED" not in queries()
            assert "sensitive error detail" not in tree.text
            assert "Review incomplete" in tree.text and "Dry run passed" not in tree.text
            assert "Pilot review hold closed" not in tree.text
            assert len(calls) <= 4
            down = False
            tree.press(next(b for b in tree.buttons() if b.text == "Reload saved versions"))
            await asyncio.sleep(0)
            assert queries().count(NEXT) == 1 and "Review incomplete" not in tree.text
            assert set(calls) == {"get_run", "review_membership"}

    asyncio.run(check())


def test_rejected_change_explains_evidence_loss_only_for_the_matching_draft(render):
    from casefinder.ui.case360_intake import interrupted_sql_status
    from casefinder.ui.case360_result import render_result, repair_notice, saved_stop_reason

    _, result, _ = drafts()
    result.update(execution_status="FAILED", quality_status="HOLD", contract={}, validations=[],
                  stop_reason="Error: Repair proposal was not accepted; saved response retained: "
                              "LOST_PASS:check:private-identifier",
                  repair_hold={"schema": "case360_repair_hold/1",
                               "base_package_sha256": "b" * 64,
                               "contract_sha256": hashlib.sha256(b"{}").hexdigest(),
                               "lost_pass": 3, "no_longer_testable": 1,
                               "selection_unverified": True, "unchanged": False})
    tree = render(render_result, result)
    assert "Correction on hold" in tree.text
    assert "who qualifies could not be verified" in tree.text
    assert "private-identifier" not in tree.text
    assert "private-identifier" not in saved_stop_reason(result["stop_reason"])
    assert "Correction on hold" in interrupted_sql_status(result)
    assert FIRST in [x.content for x in tree.of_type("Code")]
    assert repair_notice({**result, "contract": {"id": "different"}}) is None
    assert repair_notice({**result, "execution_status": "COMPLETED"}) is None
    result["packages"][-1]["package_sha256"] = "e" * 64
    assert repair_notice(result) is None


def test_comparison_is_local_and_preserves_the_saved_source_and_its_deliveries(render):
    from copy import deepcopy

    from casefinder.ui.case360_compare import render_comparison

    _, result, history = drafts()
    source, revised = result["packages"][0], history["records"][0]
    revised["additional_sql"] = [{"label": "events", "sql": "SELECT 314"}]
    snapshot = deepcopy((source, revised))
    tree = render(render_comparison, source, revised, source="the source draft")
    assert not tree.of_type("Code")
    with tree.client:
        tree.press(next(b for b in tree.buttons() if b.text.startswith("Compare SQL")))
        assert "summary · Removed" in tree.text and "events · Added" in tree.text
        diffs = [c.content for c in tree.of_type("Code")]
        assert len(diffs) == 3
        assert "-" + FIRST in diffs[0] and "+" + NEXT in diffs[0]
        assert "-SELECT 42" in diffs[1] and "+SELECT 314" in diffs[2]
        tree.press(next(b for b in tree.buttons() if b.text == "Close comparison"))
        assert not tree.of_type("Code")
    assert (source, revised) == snapshot


def test_comparison_separates_a_list_change_from_a_sql_change(render):
    from casefinder.ui.case360_compare import render_comparison

    _, result, _ = drafts()
    source = result["packages"][0]
    changed = {**source, "input": "new list"}
    tree = render(render_comparison, source, changed, source="the previous draft")
    with tree.client:
        tree.press(next(b for b in tree.buttons() if b.text.startswith("Compare SQL")))
        assert "The SQL is identical" in tree.text and not tree.of_type("Code")


def test_legacy_generic_stop_keeps_diagnostics_and_does_not_assert_a_valid_checkpoint(render):
    from casefinder.ui.case360_result import render_result

    _, result, _ = drafts()
    original = "Error: The request is incompatible or incomplete."
    result.update(execution_status="FAILED", quality_status="HOLD", contract={}, validations=[],
                  stop_reason=original)
    tree = render(render_result, result)
    assert "Check the saved progress before continuing" in tree.text
    assert original in tree.text and "Stopped: " + original not in tree.text
    assert "Resume verified checkpoint" not in tree.button_labels()
    assert FIRST in [x.content for x in tree.of_type("Code")]
    result.update(execution_status="INTERRUPTED",
                  stop_reason="The SQL draft is saved. Review paused before the next check.")
    tree = render(render_result, result)
    assert "Review paused before the next check" in tree.text
    assert "Stopped:" not in tree.text
    assert "Quality: HOLD" in tree.text and FIRST in [x.content for x in tree.of_type("Code")]
