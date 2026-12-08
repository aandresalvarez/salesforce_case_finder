"""Saved analyst notes should be readable, bound to a report, and safe to reopen."""
import asyncio
import hashlib
from types import SimpleNamespace

import pytest

from casefinder.case360.client import BridgeError
from casefinder.ui import case360_feedback as feedback

REPORT = "a" * 64
RUN = "example"
RESULT = {"contract": {"requirements": [
    {"id": "R1", "statement": "Check the visit date."},
    {"id": "R2", "statement": "Check the visit date."},
]}, "packages": [{"version": 1}, {"version": 2}]}


class Local:
    def __init__(self):
        self.rows = []
        self.sent = []
        self.reads = 0
        self.error = None
        self.fail_history = False

    async def request(self, method, payload=None, run_id=None):
        assert run_id == RUN
        if method == "get_run":
            await asyncio.sleep(0)
            return {"contract_sha256": "b" * 64}
        if method == "list_feedback":
            self.reads += 1
            if self.fail_history:
                raise TimeoutError
            return {"revision": len(self.rows), "artifact": {}}
        assert method == "save_feedback"
        assert payload["artifact_sha256"] == REPORT
        assert payload["contract_sha256"] == "b" * 64
        assert payload["expected_revision"] == len(self.rows)
        self.sent.append(payload)
        if self.error:
            raise self.error
        n = len(self.rows) + 1
        self.rows.append({**payload, "revision": n, "run_id": RUN,
                          "schema": "case360_analyst_feedback/1", "created_at": "2026-01-02"})
        return {"revision": n, "preserved_original_reviews": True}

    async def artifact(self, run_id, reference):
        return {"schema": "case360_feedback_history/1", "records": self.rows}


@pytest.fixture
def screen(monkeypatch, render):
    client = Local()
    monkeypatch.setattr(feedback.session, "client", lambda: client)
    monkeypatch.setattr(feedback.preferences, "read",
                        lambda: {"analyst": "Test", "environment": "Local"})
    buttons = {}
    button = feedback.ui.button

    def capture(text, *, on_click, **kwargs):
        control = button(text, on_click=on_click, **kwargs)
        buttons[control] = on_click
        return control

    monkeypatch.setattr(feedback.ui, "button", capture)
    tree = render(lambda: feedback.render_feedback(RESULT, RUN, REPORT))
    panel, = tree.of_type("Expansion")
    submit, refresh = tree.buttons()
    notes, = tree.of_type("Textarea")
    opened, = panel._change_handlers

    def toggle(value=True):
        with tree.client:
            asyncio.run(opened(SimpleNamespace(value=value)))

    def handler(button):
        assert tree.clickable(button)
        return buttons[button]

    def press(button):
        with tree.client:
            asyncio.run(handler(button)())

    return SimpleNamespace(tree=tree, client=client, submit=submit, refresh=refresh,
                           notes=notes, toggle=toggle, handler=handler, press=press)


def test_open_loads_once_and_targets_the_selected_id_even_when_the_wording_matches(screen):
    s = screen
    assert s.client.reads == 0 and not s.submit.enabled
    s.toggle(False)
    assert not s.client.reads
    s.toggle()
    assert s.submit.enabled and s.client.reads == 1
    assert "No feedback yet." in s.tree.text and "SQL versions 1, 2" in s.tree.text
    useful, category, requirements = s.tree.of_type("Select")
    assert requirements.options["R1"] != requirements.options["R2"]
    useful.value, category.value, requirements.value = "yes", "missing_source", ["R2"]
    s.notes.value = "Show the source for this visit."
    s.press(s.submit)
    assert len(s.client.sent) == 1
    assert s.client.sent[0]["requirement_ids"] == ["R2"]
    assert s.client.sent[0]["useful"] is True
    assert s.client.sent[0]["category"] == "missing_source"
    assert "Note 1 saved." in s.tree.text
    assert not s.notes.value
    s.toggle()
    assert "R2 · Check the visit date." in s.tree.text
    assert "Show the source for this visit." in s.tree.text and REPORT not in s.tree.text
    assert len(s.client.sent) == 1


def test_different_report_does_not_relabel_an_old_requirement(screen):
    s = screen
    s.client.rows.append({"revision": 1, "run_id": RUN, "analyst": "Earlier",
                          "artifact_sha256": "c" * 64, "created_at": "2026-01-01",
                          "requirement_ids": ["R1"], "useful": False, "proposal": "Earlier note",
                          "schema": "case360_analyst_feedback/1"})
    s.toggle()
    assert "Another saved report" in s.tree.text
    assert "Earlier note" in s.tree.text and "R1" in s.tree.texts()
    assert "R1 · Check the visit date." not in s.tree.text
    assert s.submit.enabled


@pytest.fixture
def drafts(monkeypatch):
    items = [
        {"version": 1, "package_sha256": "1" * 64,
         "package": {"cohort": {"sql": "SELECT 1\r\n"}},
         "deliveries": [{"id": "Visits", "sql": "SELECT 2"},
                        {"id": "Visits", "sql_template": "SELECT 3\n"}]},
        {"version": 2, "package_sha256": "2" * 64,
         "package": {"cohort": {"sql": "SELECT 4"}}},
    ]
    monkeypatch.setitem(RESULT, "packages", items)
    return items


def test_request_survives_refresh_and_targets_exact_output_in_earlier_version(screen, drafts):
    s = screen
    s.client.capabilities = {"sql_correction_requests"}
    s.toggle()
    target, = [el for el in s.tree.of_type("Select") if 0 in el.options]
    assert target.value == 0 and "v2" in target.options[1]
    with s.tree.client:
        target.value = 4
    assert "v1 · Output 2 · Visits" in target.options[4]
    assert s.submit.text == "Save correction request"
    s.notes.value = "   "
    s.press(s.submit)
    assert not s.client.sent and "Describe what needs to change" in s.tree.text
    s.notes.value = "Keep the date of the first visit."
    s.press(s.refresh)
    assert target.value == 4
    s.press(s.submit)
    sent, = s.client.sent
    assert sent["correction_target"] == {
        "version": 1, "package_sha256": "1" * 64, "revision": 0, "query_index": 2,
        "sql_sha256": hashlib.sha256(b"SELECT 3\n").hexdigest(),
    }
    assert target.value == 0 and s.submit.text == "Save feedback"
    s.toggle(False)
    s.toggle()
    assert "Correction request 1 · SQL v1 · Output 2 · Visits" in s.tree.text
    assert "Keep the date of the first visit." in s.tree.text
    assert REPORT not in s.tree.text
    s.notes.value = "General note."
    s.press(s.submit)
    assert "correction_target" not in s.client.sent[-1]


def test_target_survives_a_conflict_without_saving_a_general_note(screen, drafts):
    s = screen
    s.client.capabilities = {"sql_correction_requests"}
    s.toggle()
    target, = [el for el in s.tree.of_type("Select") if 0 in el.options]
    with s.tree.client:
        target.value = 2
    s.notes.value = "Check date."
    s.client.error = BridgeError("SNAPSHOT_MISMATCH", "Changed")
    s.press(s.submit)
    assert not s.submit.enabled and not s.client.rows and len(s.client.sent) == 1
    assert s.notes.value == "Check date." and target.value == 2
    assert "report changed" in s.tree.text
    assert (s.client.sent[0]["correction_target"]["sql_sha256"]
            == hashlib.sha256(b"SELECT 1\r\n").hexdigest())


def test_older_worker_only_offers_general_feedback(screen, drafts):
    s = screen
    s.toggle()
    assert "General feedback only" in s.tree.text
    assert all(0 not in el.options for el in s.tree.of_type("Select"))
    s.notes.value = "Comment on v1."
    s.press(s.submit)
    assert "correction_target" not in s.client.sent[0]


def test_manual_copy_choices_and_stale_links_are_separate_from_author_versions(drafts):
    copy = {"parent": {"version": 1, "package_sha256": "1" * 64, "artifact_sha256": REPORT},
            "revision": 3, "sql": "SELECT 8",
            "additional_sql": [{"label": "Extra", "sql": "SELECT 9"}]}
    choices = feedback._targets(RESULT, REPORT, copy)
    assert len(choices) == 2
    title, value = choices[1]
    assert title == "Review copy 3 of SQL v1 · Output 1 · Extra"
    assert value["revision"] == 3 and value["sql_sha256"] == hashlib.sha256(b"SELECT 9").hexdigest()
    row = {"correction_target": value}
    assert feedback._target_name(row, choices, True) == title
    assert "Not verified" in feedback._target_name(
        row, feedback._targets(RESULT, REPORT, None), True)
    assert "Another saved report" in feedback._target_name(row, choices, False)
    assert not feedback._targets(RESULT, "b" * 64, copy)
    assert not feedback._targets({"packages": [drafts[0], drafts[0]]}, REPORT, None)


def test_no_implicit_send_on_a_failed_read_or_conflicting_writer(screen):
    s = screen
    s.client.fail_history = True
    s.toggle()
    assert not s.submit.enabled and "Refresh feedback" in s.tree.text
    s.notes.value = "Keep this proposal."
    s.press(s.submit)
    assert not s.client.sent
    s.client.fail_history = False
    s.press(s.refresh)
    s.client.error = BridgeError("FEEDBACK_REVISION_CONFLICT", "Another writer")
    s.press(s.submit)
    assert not s.submit.enabled and s.notes.value == "Keep this proposal."
    s.press(s.submit)
    s.press(s.refresh)
    assert len(s.client.sent) == 1 and s.submit.enabled


def test_reject_foreign_or_partial_history(screen):
    s = screen
    s.client.rows.append({"revision": 1, "run_id": "other", "proposal": "hidden"})
    s.toggle()
    assert not s.submit.enabled and "hidden" not in s.tree.text
    s.client.rows[0].update(revision=2, run_id=RUN)
    s.toggle()
    assert not s.submit.enabled and "hidden" not in s.tree.text


def test_double_click_can_only_append_once_and_preserves_text_edited_during_save(screen):
    s = screen
    s.toggle()
    s.notes.value = "First note"

    async def double_click():
        save = s.handler(s.submit)
        first = asyncio.create_task(save())
        await asyncio.sleep(0)
        s.notes.value = "New work"
        await save()
        await first

    with s.tree.client:
        asyncio.run(double_click())
    assert [x["proposal"] for x in s.client.sent] == ["First note"]
    assert s.notes.value == "New work"


def test_known_save_and_failed_reread_are_distinct(screen, monkeypatch):
    s = screen
    s.toggle()
    s.notes.value = "Confirm the visit source."
    original = s.client.request

    async def fail_after_ack(method, payload=None, run_id=None):
        reply = await original(method, payload, run_id)
        if method == "save_feedback":
            s.client.fail_history = True
        return reply

    monkeypatch.setattr(s.client, "request", fail_after_ack)
    s.press(s.submit)
    assert "Note 1 was saved." in s.tree.text and not s.submit.enabled
    assert not s.notes.value and len(s.client.rows) == 1
    s.client.fail_history = False
    s.press(s.refresh)
    assert "Confirm the visit source." in s.tree.text
    assert len(s.client.sent) == 1


def test_changed_snapshot_keeps_the_draft_and_requires_reopening(screen):
    s = screen
    s.toggle()
    s.client.error = BridgeError("SNAPSHOT_MISMATCH", "Report changed")
    s.notes.value = "Wrong interval"
    s.press(s.submit)
    assert "reopen the request" in s.tree.text
    assert not s.submit.enabled and s.notes.value == "Wrong interval"
    assert s.client.rows == []


def test_protocol_limit_keeps_the_last_note_readable(screen):
    s = screen
    s.client.rows = [
        {"revision": n, "run_id": RUN, "analyst": "Local", "category": "general",
         "artifact_sha256": REPORT, "created_at": "2026-01-01", "requirement_ids": [],
         "useful": True, "proposal": f"Comment {n}", "schema": "case360_analyst_feedback/1"}
        for n in range(1, 101)
    ]
    s.toggle()
    assert "Comment 100" in s.tree.text and "limit of 100" in s.tree.text
    s.press(s.submit)
    assert not s.submit.enabled and not s.client.sent
