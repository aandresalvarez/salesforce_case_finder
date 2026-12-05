"""Synthetic offline review: parent binding, no inherited checks, local startup."""
import hashlib

import pytest

from casefinder.ui.case360_sql_revisions import matching_validation, verified_revisions


def fixture():
    ref = {"sha256": "a" * 64}
    result = {"packages": [{"package_sha256": "b" * 64}], "validations": ["old PASS"]}
    record = {"schema": "case360_sql_review_revision/1", "revision": 1, "sql": "SELECT 2",
              "sql_sha256": hashlib.sha256(b"SELECT 2").hexdigest(),
              "execution_status": "NOT_EXECUTED", "dry_run_status": "NOT_RUN",
              "inherited_validation": False,
              "parent": {"artifact_sha256": ref["sha256"], "package_sha256": "b" * 64}}
    return {"schema": "case360_sql_review_history/1", "records": [record]}, result, ref


def test_revisions_are_bound_to_the_original_result():
    history, result, ref = fixture()
    assert len(verified_revisions(history, result, ref)) == 1
    assert verified_revisions(history, result, {"sha256": "c" * 64}) == []
    assert result["validations"] == ["old PASS"]


def test_version_switch_keeps_one_study_choice_and_saves_it_for_the_active_list(
    render, monkeypatch, tmp_path,
):
    import asyncio
    from types import SimpleNamespace

    from nicegui import core

    from casefinder.ui import case360_conversation as conversation
    from casefinder.ui import case360_sql_revisions as panel

    history, result, ref = fixture()
    revision = history["records"][0]
    revision.update(label="V2 · Study list input", study_input={"columns": ["participant"]})
    question = "Should a remote workshop count toward attendance?"
    options = ["Count both kinds of workshops.", "Only count in-person workshops."]
    saved = []
    loads = []
    visits = []
    monkeypatch.setattr(conversation.preferences, "data_root", lambda: tmp_path)
    monkeypatch.setattr(conversation, "discover", lambda: SimpleNamespace(runs_root=tmp_path))
    monkeypatch.setattr(
        panel.ui.navigate, "to", lambda url: visits.append((url, conversation.active_request()))
    )
    conversation.active_request("run-other", save=True)

    class Bridge:
        capabilities = ("review_membership",)

        async def artifact(self, run, target):
            return history

        async def request(self, method, params=None, **kwargs):
            if method == "get_run":
                return {"sql_revisions_artifact": {"sha256": "d" * 64}}
            assert method == "review_membership" and params["revision"] == 1
            if params["answers"]:
                assert params["token"] == "active-input"
                saved.extend(params["answers"])
            if saved:
                return {"status": "author_ready",
                        "decisions": [{"rule": options[0], "basis": "app_answer"}]}
            return {"status": "pending", "token": "active-input", "questions": [{
                "id": "attendance", "question": question, "option": None,
                "example": "A person attended by phone.", "options": options, "conflict": False,
            }]}

    monkeypatch.setattr(panel.session, "client", Bridge)
    monkeypatch.setattr(panel.ui, "timer", lambda _, action, **kw: loads.append(action))
    monkeypatch.setattr(panel, "render_study_list", lambda *a: None)
    monkeypatch.setattr(panel, "render_revision", lambda *a, **kw: panel.ui.label("Latest draft"))

    async def check():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree = render(panel.render_versions, result, "run-test", ref,
                      lambda: panel.ui.label("Original draft"))
        with tree.client:
            await loads.pop()()
            version, = tree.of_type("Select")
            radio, = tree.of_type("Radio")
            radio.value = 0
            version.value = 0
            assert "Original draft" in tree.text
            assert tree.text.count(question) == 1
            assert "V2" in tree.text and "current study list" in tree.text
            version.value = 1
            assert "Latest draft" in tree.text
            assert tree.of_type("Radio") == [radio] and radio.value == 0
            tree.press(next(b for b in tree.buttons() if b.text == "Save decision and continue"))
            await asyncio.sleep(0)
            assert saved == [{"id": "attendance", "option": 0}]
            assert options[0] in tree.text and question not in tree.text
            assert "Continue with the SQL author" in tree.text
            assert not tree.of_type("Radio")
            assert conversation.active_request() == "run-other"
            tree.press(next(b for b in tree.buttons() if b.text == "Continue with the SQL author"))
            assert visits == [("/case360", "run-test")]

    asyncio.run(check())


def test_failed_history_selection_never_opens_another_request(monkeypatch):
    from casefinder.ui import case360_conversation as conversation

    def fail(*args, **kwargs):
        raise OSError("not writable")

    visits = []
    warnings = []
    monkeypatch.setattr(conversation, "active_request", fail)
    monkeypatch.setattr(conversation.ui.navigate, "to", visits.append)
    monkeypatch.setattr(conversation.ui, "notify", lambda text, **kw: warnings.append(text))
    conversation.open_saved_request("run-recent")
    assert not visits
    assert warnings and "saved request" in warnings[0]


@pytest.mark.parametrize("change", [{"sql": "changed"}, {"inherited_validation": True},
                                    {"execution_status": "COMPLETED"},
                                    {"dry_run_status": "PASS"}])
def test_unverified_or_falsely_validated_revision_is_rejected(change):
    history, result, ref = fixture()
    history["records"][0].update(change)
    with pytest.raises(ValueError):
        verified_revisions(history, result, ref)


def test_review_launch_skips_search_but_preserves_navigation(monkeypatch):
    from casefinder import main

    actions = []
    monkeypatch.setattr(main.config, "CASE360_ENABLED", True)
    monkeypatch.setattr(main, "_review_pending", True)
    monkeypatch.setattr(main.ui.navigate, "to", lambda url: actions.append(url))
    monkeypatch.setattr(main, "gated", lambda name, render: actions.append(name))
    main.index()
    assert actions == ["/case360/review"]
    main.index()
    assert actions == ["/case360/review", "search"]


def saved_check(record):
    request = {"configuration": {"dryRun": True, "query": {"query": record["sql"]}}}
    return {"schema": "case360_sql_validation_history/1", "records": [{
        "sequence": 1, "run_id": record.get("run_id"), "revision": record["revision"],
        "sql_sha256": record["sql_sha256"], "executed_queries": 0, "clinical_approval": False,
        "status": "PASS", "results": [{"sql_sha256": record["sql_sha256"], "request": request,
            "status": "PASS", "http_status": 200, "response": {"configuration": {"dryRun": True},
                "statistics": {"totalBytesProcessed": "100"}}}]}]}


def test_later_dry_run_overrides_display_without_rewriting_original():
    history, _, _ = fixture()
    record = history["records"][0]
    assert matching_validation(record, None) is None
    assert matching_validation(record, saved_check(record))["status"] == "PASS"
    assert record["dry_run_status"] == "NOT_RUN"


def test_dry_run_for_other_sql_never_applies_to_this_version():
    history, _, _ = fixture()
    record = history["records"][0]
    checked = saved_check(record)
    checked["records"][0]["results"][0]["sql_sha256"] = "e" * 64
    assert matching_validation(record, checked) is None


@pytest.mark.parametrize("change", ["not_dry", "mismatched_sql", "missing_response", "failed"])
def test_ui_rejects_forged_or_incomplete_passing_check(change):
    history, _, _ = fixture()
    record = history["records"][0]
    checked = saved_check(record)
    item = checked["records"][0]["results"][0]
    if change == "not_dry":
        item["request"]["configuration"]["dryRun"] = False
    elif change == "mismatched_sql":
        item["request"]["configuration"]["query"]["query"] = "SELECT 9"
    elif change == "missing_response":
        item["response"] = {}
    else:
        item["status"] = "FAILED"
    with pytest.raises(ValueError):
        matching_validation(record, checked)


@pytest.mark.parametrize("archived", [False, True])
@pytest.mark.parametrize(("kind", "heading"), [("cohort", "Clarify who qualifies"),
                                                ("output", "Clarify the research output")])
def test_membership_question_requires_a_deliberate_choice_and_saves_its_index(
    render, monkeypatch, kind, heading, archived
):
    import asyncio

    from nicegui import core

    from casefinder.ui.case360_sql_revisions import render_membership_questions

    submitted = []

    async def submit(answers):
        submitted.append(answers)

    check = {"kind": kind, "archived_read_only": archived, "questions": [{"id": "boundary",
                            "question": "Count a visit on the end date?",
                            "example": "A participant visits on the last day.",
                            "options": ["Include the last day.", "Exclude the last day."],
                            "option": None, "conflict": False}]}

    async def exercise():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        tree = render(render_membership_questions, check, submit)
        assert heading in tree.text
        radio, = tree.of_type("Radio")
        assert radio.value is None
        button, = tree.buttons()
        assert button.text == ("Save decision" if archived else "Save decision and continue")
        tree.press(button)
        await asyncio.sleep(0)
        assert not submitted and "Choose an answer" in tree.text
        with tree.client:
            radio.value = 0
        tree.press(button)
        await asyncio.sleep(0)
        assert submitted == [[{"id": "boundary", "option": 0}]]

    asyncio.run(exercise())


def test_archived_draft_retains_pending_reservation_without_suggesting_a_retry(render):
    from casefinder.ui.case360_result import _render_original_result

    result = {"archived_read_only": True, "execution_status": "FAILED", "quality_status": "HOLD",
              "budget": {"uncertain_reservation_usd": 0.1234},
              "packages": [{"package": {"cohort": {"sql": "SELECT 1"}}, "deliveries": []}]}
    tree = render(_render_original_result, result, "run-local", {"sha256": "a" * 64})
    assert "Archived SQL" in tree.text and "USD 0.123400" in tree.text
    assert "No new call" in tree.text and "Analyst feedback" not in tree.text
    assert any(node.content == "SELECT 1" for node in tree.of_type("Code"))


def count_fixture():
    def sha(text):
        return hashlib.sha256(text.encode()).hexdigest()

    package = {"package_sha256": "a" * 64,
               "deliveries": [{"sql": "SELECT 1", "sql_sha256": sha("SELECT 1")}]}
    ref = {"sha256": "b" * 64}
    decision = {"id": "summary-count-session-assessment", "option": 1, "rule": "Count both."}
    preview = {"schema": "case360_linked_count_preview/1", "status": "synthetic_only",
               "artifact_sha256": ref["sha256"], "package_sha256": package["package_sha256"],
               "decision_id": decision["id"], "option": 1, "rule": decision["rule"],
               "parent_summary_sha256": sha("SELECT 1"), "map_sha256": "c" * 64,
               "cohort": "SELECT 2", "cohort_sha256": sha("SELECT 2"),
               "summary": "SELECT 3", "summary_sha256": sha("SELECT 3"),
               "sources": [{"requirement": "scope", "quote": "Students only."}],
               "assumptions": ["Check session labels."]}
    return {"status": "recorded", "decisions": [decision], "count_preview": preview}, package, ref


def test_offline_summary_is_distinct_from_the_archive_and_confers_no_pass(render):
    from casefinder.ui.case360_sql_revisions import render_count_preview

    tree = render(render_count_preview, *count_fixture())
    assert "HOLD" in tree.text and "Check session labels." in tree.text
    assert "Students only." in tree.text
    assert set(tree.buttons()) == {item.copy_button for item in tree.of_type("Code")}
    assert {item.content for item in tree.of_type("Code")} == {"SELECT 2", "SELECT 3"}


@pytest.mark.parametrize("change", [
    {"summary": "SELECT 8"}, {"cohort": "SELECT 9"}, {"rule": "Only one."}, {"option": 0},
    {"parent_summary_sha256": "x"}, {"artifact_sha256": "x"}, {"package_sha256": "x"},
    {"assumptions": []}, {"status": "unavailable"}, {"sources": [None]},
])
def test_invalid_preview_preserves_answer_and_displays_no_replacement_sql(render, change):
    from casefinder.ui.case360_sql_revisions import render_count_preview

    check, package, ref = count_fixture()
    check["count_preview"].update(change)
    tree = render(render_count_preview, check, package, ref)
    assert "Decision saved" in tree.text and "could not be verified" in tree.text
    assert not tree.of_type("Code")
