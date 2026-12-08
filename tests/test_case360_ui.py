"""Synthetic presentation only: completion and quality remain independent."""

import pytest

from casefinder import config, main
from casefinder.ui import case360_page
from casefinder.ui.shell import connection_screen, rail


def test_demo_has_explicit_prepare_confirm_start(render):
    tree = render(case360_page.render_demo)
    assert "Prepare synthetic request" in tree.button_labels()
    assert "Confirm contract" in tree.button_labels()
    assert "Run synthetic demonstration" in tree.button_labels()
    assert "No credentials or paid calls" in tree.text
    assert "Run query" not in tree.button_labels()


def test_completed_hold_does_not_appear_approved(render):
    tree = render(lambda: case360_page.render_result({"execution_status": "COMPLETED",
        "quality_status": "HOLD", "real_provider_calls": 0, "stop_reason": "PENDING_CRITERIA",
        "pending_decisions": [{"question": "Which follow-up window?"}]}))
    assert "Execution: COMPLETED" in tree.text
    assert "Quality: HOLD" in tree.text
    assert "Which follow-up window?" in tree.text
    assert "Stopped: PENDING_CRITERIA" in tree.text
    assert "Run query" not in tree.button_labels()


def test_partial_source_warning_survives_compilation_reopen_and_an_optimistic_review(render):
    import hashlib

    from casefinder.ui.case360_result import (
        current_dry_run_status,
        partial_requirements,
        render_first_draft,
        render_result,
    )

    sql = "WITH items AS (SELECT 1 AS id) SELECT id FROM items"
    draft = {"package": {"cohort": {"sql": sql}, "unresolved_requirements": []},
             "package_sha256": "a" * 64, "deliveries": []}
    partial = {
        "schema": "case360_partial_draft/1",
        "status": "NEEDS_EVIDENCE",
        "requirement_ids": ["R2"],
    }
    gap = {
        "kind": "required_filter",
        "requirement_ids": ["R2"],
        "reason": "Missing status code list.",
    }
    original = {
        "execution_status": "RUNNING",
        "quality_status": "HOLD",
        "packages": [draft],
        "partial_draft": partial,
        "unresolved_obligations": [gap, gap],
        "real_provider_calls": 0,
        "contract": {"requirements": [{"id": "R2", "statement": "Only include posted orders."}]},
    }
    initial = render(lambda: render_first_draft(original))
    assert "Partial SQL draft · Hold" in initial.text
    assert (
        "Only include posted orders." in initial.text
        and "Missing status code list." in initial.text
    )
    saved = {**original, "execution_status": "COMPLETED", "reviews": [{"verdict": "all_covered"}],
             "validations": [{"package_sha256": draft["package_sha256"], "cohort_check": {
                 "cohort_sha256": hashlib.sha256(sql.encode()).hexdigest(),
                 "objective": {"dry": {"valid": True, "sent": True}}}}]}
    assert current_dry_run_status(saved).startswith("Passed")
    reopened = render(lambda: render_result(saved))
    assert "Partial SQL draft · Hold" in reopened.text
    assert "A dry run checks compilation only." in reopened.text
    assert partial_requirements(saved) == ["R2"]
    assert partial_requirements(
        {"packages": [draft], "requirement_plan": {"partial_draft": partial}}
    ) == ["R2"]
    assert not partial_requirements({"packages": [draft]})


def test_missing_source_values_open_the_pending_checks_with_grouped_analyst_details(render):
    field = "project.shc_clarity_filtered_latest.loan.return_code"
    missing = {"kind": "required_filter", "status": "NEEDS_EVIDENCE", "lookup_field": field,
               "lookup": {"status": "MISSING_CATALOG", "options": [{"catalog": "shc.zc_return"}]}}
    choices = [{"catalog": "lpch.zc_first"}, {"catalog": "lpch.zc_second"}]
    unclear = dict(missing, lookup_field="project.lpch_clarity_filtered_latest.loan.state",
                   lookup={"status": "AMBIGUOUS_LOOKUP", "options": choices})
    result = {"conversation": {"waiting": False}, "execution_status": "FAILED",
              "quality_status": "HOLD", "stop_reason": "Frozen evidence incomplete",
              "unresolved_obligations": [missing, missing, unclear],
              "pending_decisions": [{"question": "How long is the loan period?"}]}
    tree = render(lambda: case360_page.render_result(result))
    assert tree.of_type("TabPanels")[0].value == "Pending"
    assert "No SQL was drafted in this attempt." in tree.text
    assert "researcher does not need to supply database codes" in tree.text
    assert "How long is the loan period?" in tree.text
    labels = [e.text for e in tree.of_type("Label")]
    assert labels.count(field) == 1
    assert "shc.zc_return" in labels and "lpch.zc_first" in labels and "lpch.zc_second" in labels
    assert "Frozen evidence incomplete" in labels
    assert "Experimental draft for human review" not in tree.text


def test_source_gaps_do_not_replace_an_available_saved_draft(render):
    result = {"conversation": {"waiting": False}, "execution_status": "FAILED",
              "quality_status": "HOLD", "packages": [
                  {"version": 1, "package": {"cohort": {"sql": "SELECT 1 AS library_id"}}}],
              "unresolved_obligations": [{"kind": "required_filter", "status": "NEEDS_EVIDENCE",
                  "lookup_field": "t.state", "lookup": {"status": "MISSING_CATALOG"}}]}
    tree = render(lambda: case360_page.render_result(result))
    assert tree.of_type("TabPanels")[0].value == "SQL"
    assert "SELECT 1 AS library_id" in tree.text
    assert "No SQL was drafted" not in tree.text
    assert "Source verification needed" in tree.text
    assert "The saved SQL is available for review." in tree.text


def test_analyst_sees_cited_field_note_and_unverified_key_separately_from_codes(render):
    field = "project.shc_clarity_filtered_latest.loans.status"
    note = {"epic_snapshot": "frozen-4",
            "references": ["project.shc_clarity_filtered_latest.receipt.final_state"],
            "description": "The loan field can describe a template. See RECEIPT.FINAL_STATE."}
    key = {"field": "project.shc_clarity_filtered_latest.template.id",
           "relationship_id": "r5", "epic_snapshot": "frozen-4"}
    check = {"kind": "required_filter", "status": "NEEDS_EVIDENCE", "lookup_field": field,
             "lookup": {"status": "NO_DOCUMENTED_LOOKUP", "field_note": note, "related_key": key}}
    result = {"execution_status": "FAILED", "quality_status": "HOLD",
              "unresolved_obligations": [check, check]}
    tree = render(lambda: case360_page.render_result(result))
    assert tree.of_type("TabPanels")[0].value == "Pending"
    assert "Epic field note" in tree.text and "frozen-4" in tree.text
    assert "Related key" in tree.text and key["field"] in tree.text
    assert "does not establish eligible values" in tree.text
    labels = [e.text for e in tree.of_type("Label")]
    assert labels.count(note["description"]) == 1
    assert labels.count(note["references"][0]) == 1
    assert "Confirm scope" not in tree.button_labels()


def test_saved_review_shows_only_cited_source_leads_from_the_original_snapshot(render):
    from casefinder.ui.case360_result import _render_contrasts

    origin = {"field": "shc.zc_state.name", "revision": "abc123", "deployment_verified": False,
              "join": {"field": "shc.loans.state_c", "key": "shc.zc_state.code",
                       "path": "loans.sql", "line": 24},
              "lookup_status": "MISSING_CATALOG", "catalogs": [{"catalog": "shc.zc_state"}],
              "citations": [{"path": "loans.sql", "line": 15}]}
    routes = {"status": "ORIGINAL_SNAPSHOT",
              "fields": {"common.loans.state": {"projection": origin},
                         "common.other.state": {"possible_label": "other_table.name"}}}
    report = {"schema": "case360_condition_contrasts/1", "items": [], "source_routes": routes,
              "unbound_fields": [{"table": "common.loans", "column": "state",
                                  "reason": "NO_INPUT"}]}
    tree = render(lambda: _render_contrasts(report))
    assert "snapshot used for this draft" in tree.text
    assert "shc.zc_state.name" in tree.text and "shc.loans.state_c → shc.zc_state.code" in tree.text
    assert "line 24" in tree.text and "line 15" in tree.text and "abc123" in tree.text
    assert "lacks the code list" in tree.text and "other_table.name" not in tree.text
    assert "Check the deployed version" in tree.text
    assert not tree.button_labels()
    routes["status"] = "UNVERIFIED_ORIGINAL_SOURCES"
    missing = render(lambda: _render_contrasts(report))
    assert "could not be verified" in missing.text
    assert "shc.zc_state.name" not in missing.text
    assert "no recorded value" in missing.text


def test_projection_with_a_codebook_still_needs_verification_for_the_derived_field(render):
    projection = {"field": "shc.receipts.state_c", "revision": "rev-4", "lookup_status": "IMPORTED",
                  "deployment_verified": False, "catalogs": [{"catalog": "shc.zc_return"}]}
    gap = {"kind": "required_filter", "status": "NEEDS_EVIDENCE",
           "lookup_field": "common.receipts.state",
           "lookup": {"status": "OUTSIDE_CLARITY", "projection": projection}}
    other = dict(gap, lookup_field="shc.receipts.reason_c",
                 lookup={"status": "MISSING_EPIC_DEFINITION",
                         "possible_label": "shc.receipts.reason_name"})
    result = {"execution_status": "FAILED", "quality_status": "HOLD",
              "unresolved_obligations": [gap, other]}
    tree = render(lambda: case360_page.render_result(result))
    assert "shc.receipts.reason_name" in tree.text and "Possible label" in tree.text
    assert "still need verification" in tree.text and "shc.zc_return" in tree.text
    assert "No SQL was drafted" in tree.text and "Confirm scope" not in tree.button_labels()


def test_event_window_warning_stays_with_the_affected_delivery_and_requirement(render):
    import hashlib

    from casefinder.ui.case360_result import _render_contrasts, _window_gaps

    sql = "SELECT return_date FROM library.loans"
    digest = hashlib.sha256(sql.encode()).hexdigest()
    output = dict(id="returns", sql=sql, sql_sha256=digest, requirement_ids=["period"])
    package = dict(package_sha256="a" * 64, deliveries=[output])
    row = dict(delivery_id="returns", sql_sha256=digest, requirement_ids=["period"],
               table="library.loans", date_columns=["return_date"], observation_sha256="c" * 64,
               status="UNKNOWN", reason="EVENT_WINDOW_NOT_TRACED")
    report = dict(schema="case360_condition_contrasts/1", window_gaps=[row, row])
    assert _window_gaps(report, package) == [row]
    shown = render(lambda: _render_contrasts(report, package))
    assert "Check the study period" in shown.text and "one just outside" in shown.text
    assert "returns · library.loans" in shown.text and "return_date" in shown.text
    assert digest[:12] in shown.text and "c" * 12 in shown.text
    for change in (dict(sql=sql + " LIMIT 1"), dict(requirement_ids=["age"]), dict(id="loans")):
        assert not _window_gaps(report, dict(deliveries=[{**output, **change}]))
    assert not _window_gaps({**report, "package_sha256": "b" * 64}, package)
    for invalid in (dict(table="bad name"), dict(status="PASS"), dict(requirement_ids=[]),
                    dict(date_columns=[""]), dict(observation_sha256="wrong"),
                    dict(delivery_id=[])):
        assert not _window_gaps(dict(window_gaps=[{**row, **invalid}]), package)
    assert _window_gaps(dict(window_gaps=[None, row, {}]), package) == [row]


def test_confirmed_event_state_warnings_protect_sql_links_and_distinguish_counts(render):
    import hashlib

    from casefinder.ui.case360_result import _render_contrasts, _state_gaps

    sql = "SELECT payment_status FROM store.payments"
    total = "SELECT COUNT(*) FROM store.payments"
    outputs = [
        dict(id=name, sql=text, sql_sha256=hashlib.sha256(text.encode()).hexdigest(),
             requirement_ids=["paid"])
        for name, text in (("items", sql), ("total", total))
    ]
    pkg = dict(deliveries=outputs, package_sha256="a" * 64)
    a, b = [
        dict(delivery_id=d["id"], sql_sha256=d["sql_sha256"], requirement_ids=["paid"],
             table="store.payments", status_columns=["payment_status"],
             observation_sha256="c" * 64, status="UNKNOWN", reason="EVENT_STATUS_NOT_TRACED",
             family="payments", usage=usage)
        for d, usage in zip(outputs, ("DISPLAY_ONLY", "NOT_READ"), strict=True)
    ]
    report = dict(schema="case360_condition_contrasts/1", state_gaps=[a, a, b])
    text = render(lambda: _render_contrasts(report, pkg)).text
    assert text.count("a settled payment and a declined payment") == 1
    assert "items · Reads the status" in text and "total · Does not read" in text
    assert all(d["sql_sha256"][:12] in text for d in outputs)
    assert "payment_status" in text and "Check the study period" not in text
    assert _state_gaps(report, pkg) == [a, b]
    assert not _state_gaps(dict(report, package_sha256="e" * 64), pkg)
    for altered in (dict(sql=sql + " LIMIT 1"), dict(requirement_ids=["other"])):
        current = dict(pkg, deliveries=[dict(outputs[0], **altered), outputs[1]])
        assert _state_gaps(report, current) == [b]
    for invalid in (dict(family=[]), dict(usage="applied"), dict(status="PASS"),
                    dict(status_columns=[]), dict(table="../other"), dict(requirement_ids=[]),
                    dict(status_columns=["bad field"]), dict(observation_sha256="old")):
        assert not _state_gaps({"state_gaps": [dict(a, **invalid)]}, pkg)
    assert _state_gaps({"state_gaps": [None, b]}, pkg) == [b]
    extra = dict(a, usage="RESTRICTED", reason="EVENT_STATUS_RESTRICTED")
    reverse = dict(report, state_gaps=[extra])
    assert "study asks for every status" in render(lambda: _render_contrasts(reverse, pkg)).text
    assert not _state_gaps(dict(report, state_gaps=[dict(a, usage="RESTRICTED")]), pkg)
    assert not _state_gaps(dict(report, state_gaps=[dict(extra, usage=None)]), pkg)


def test_event_date_warning_follows_the_delivered_statement_and_test_inventory(render):
    import hashlib

    from casefinder.ui.case360_result import _event_dates, _render_contrasts

    sql = "SELECT loan_date FROM loans"
    digest = hashlib.sha256(sql.encode()).hexdigest()
    package = {"package_sha256": "a" * 64, "deliveries": [{"id": "loans", "sql": sql,
                                                           "sql_sha256": digest}]}
    counts = dict(fixtures=1, rows=2, missing_column=1, null_date=1, invalid_date=0,
                  same_day=0, different_days=0)
    row = dict(delivery_id="loans", sql_sha256=digest, requirement_ids=["period"],
               table="library.loans", epic_snapshot="edition", observation_sha256="b" * 64,
               planned=dict(column="loan_date", description="Book checkout.", type="DATE"),
               alternative=dict(column="return_date", description="Library return.", type="DATE"),
               status="CHECK_EVENT_DATE", coverage=counts)
    report = dict(schema="case360_condition_contrasts/1", event_dates=[row])
    shown = render(lambda: _render_contrasts(report, package))
    assert "The SQL reads loan_date" in shown.text and "return_date" in shown.text
    assert "No passing whole-query test" in shown.text and digest[:12] in shown.text
    assert "Book checkout." in shown.text and "Library return." in shown.text
    assert not _event_dates({**report, "package_sha256": "c" * 64}, package)
    changed = {**package, "deliveries": [{**package["deliveries"][0], "sql": sql + " LIMIT 1"}]}
    assert not _event_dates(report, changed)
    for invalid in (dict(rows=3), dict(fixtures=True), dict(null_date=-1), dict(fixtures=0)):
        assert not _event_dates(
            {"event_dates": [{**row, "coverage": {**counts, **invalid}}]}, package
        )
    counts.update(missing_column=0, different_days=1)
    verified = render(lambda: _render_contrasts(report, package))
    assert "Different days · 1" in verified.text
    assert "No passing whole-query test" not in verified.text


def test_replayed_code_effects_are_bound_to_the_actual_delivered_sql(render):
    import hashlib

    from casefinder.ui.case360_result import _dictionary_pairs, _render_contrasts

    sql = "SELECT COUNT(loan_id) AS loan_count FROM loans"
    digest = hashlib.sha256(sql.encode()).hexdigest()
    package = {"package_sha256": "a"*64, "deliveries": [{"id": "loans", "sql": sql,
                                                        "sql_sha256": digest}]}
    row = {"delivery_id": "loans", "sql_sha256": digest, "site": "SHC",
           "reason": "NULL_TEST_ONLY", "status": "UNCHANGED_ON_SYNTHETIC_PAIR",
           "rows_each": 1, "field": "loans.state_c", "catalog": "zc_states",
           "observed_at": "2026-01-02", "requirement_ids": ["R1"], "check_id": "REVIEW_1",
           "first": {"label": "Returned", "code": "R"}, "second": {"label": "Lost", "code": "L"},
           "same_counts": {"loan_count": 1}, "pair_sha256": ["b"*64, "c"*64]}
    report = {"schema": "case360_condition_contrasts/1", "dictionary_pairs": [row]}
    shown = render(lambda: _render_contrasts(report, package))
    assert "Returned (R) → Lost (L)" in shown.text
    assert "loan_count · 1 in both tests" in shown.text
    assert digest[:12] in shown.text and "synthetic data only" in shown.text
    assert not _dictionary_pairs({**report, "package_sha256": "f"*64}, package)
    for changes in ({"pair_sha256": ["d"*64]*2}, {"rows_each": 2}, {"first": {}},
                    {"sql_sha256": "e"*64}, {"same_counts": {"a": "invalid"}}):
        assert not _dictionary_pairs({"dictionary_pairs": [{**row, **changes}]}, package)
    package["deliveries"][0]["sql"] += " "
    assert not _dictionary_pairs(report, package)


def test_analyst_sees_filters_for_the_latest_draft_only(render):
    old = {"schema": "case360_condition_contrasts/1", "items": [
        {"column": "old_value", "status": "UNKNOWN", "table": "old"}]}
    current = {"schema": old["schema"], "items": [
        {"column": "event_status", "table": "civic.classes", "output_column": "completed",
         "reason": "COUNT_OR_ROW_NOT_PRESERVED", "status": "UNKNOWN"},
        {"column": "proven", "table": "civic.members", "status": "PASS"}],
        "unbound_fields": [{"column": "member_type", "table": "civic.members",
                            "reason": "SINGLE_VALUE", "status": "UNKNOWN"}]}
    result = {"execution_status": "FAILED", "quality_status": "HOLD",
              "conversation": {"waiting": False},
              "packages": [{"package_sha256": "new", "package": {"cohort": {"sql": "SELECT 1"}}}],
              "validations": [{"package_sha256": key, "semantic": {
                  "checks": {"condition_contrasts": report}}} for key, report in
                  [("old", old), ("new", current)]]}
    tree = render(lambda: case360_page.render_result(result))
    assert tree.of_type("TabPanels")[0].value == "SQL"
    labels = [e.text for e in tree.of_type("Label")]
    assert labels.count("Filters to check before using this draft") == 1
    assert "civic.classes.event_status → completed" in labels
    assert "civic.members.member_type" in labels
    assert "old.old_value" not in labels and "civic.members.proven" not in labels
    assert "only one value" in tree.text and "same row" in tree.text
    assert "Confirm scope" not in tree.button_labels()
    result["validations"].append({"package_sha256": "new"})
    assert "Filters to check" not in render(lambda: case360_page.render_result(result)).text


def test_field_read_warnings_are_tied_to_the_delivery_bytes_and_do_not_require_a_verdict(render):
    import hashlib

    sql = "SELECT count(*) FROM classes WHERE state IS NOT NULL"
    stamp = hashlib.sha256(sql.encode()).hexdigest()
    delivery = {"id": "totals", "sql": sql, "sql_sha256": stamp}
    row = {"delivery_id": "totals", "table": "civic.local.classes", "sql_sha256": stamp,
           "null_test_only": ["state"], "not_referenced": ["kind", "program_id"]}
    report = {"schema": "case360_condition_contrasts/1", "items": [], "unbound_fields": [],
              "unresolved_field_usage": [row, dict(row, delivery_id="old-output"),
                                         dict(row, sql_sha256="older", table="old_table")]}
    result = {"conversation": {"waiting": False}, "execution_status": "FAILED",
              "quality_status": "HOLD",
              "packages": [{"package_sha256": "latest", "deliveries": [delivery],
                            "package": {"cohort": {"sql": "SELECT id FROM people"}}}],
              "validations": [{"package_sha256": "latest", "semantic": {
                  "checks": {"condition_contrasts": report}}}]}
    tree = render(lambda: case360_page.render_result(result))
    assert tree.of_type("TabPanels")[0].value == "SQL"
    assert "totals · civic.local.classes" in tree.text
    assert "only checks whether a value is present" in tree.text
    assert "does not read these fields" in tree.text and "kind, program_id" in tree.text
    # Raw diagnostics stay available separately in the Checks tab.
    notices = "\n".join(label.text for label in tree.of_type("Label"))
    assert "totals · civic.local.classes" in notices
    assert "old_table" not in notices and "old-output" not in notices
    delivery["sql"] += " LIMIT 1"
    assert "only checks whether" not in render(lambda: case360_page.render_result(result)).text


def test_saved_preparation_can_open_review_before_analysis(render):
    tree = render(lambda: case360_page.render_result({"contract": {"case_id": "DRAFT"}}))
    assert "does not have an analysis result yet" in tree.text
    assert "Execution:" not in tree.text
    assert any(link.text == "Continue your saved request" and link._props.get("href") == "/case360"
               for link in tree.of_type("Link"))


@pytest.mark.parametrize("available,enabled,visible", [
    (False, False, False), (True, False, True), (False, True, True), (True, True, True),
])
def test_beta_navigation_is_optional(render, monkeypatch, available, enabled, visible):
    monkeypatch.setattr(config, "CASE360_AVAILABLE", available)
    monkeypatch.setattr(config, "CASE360_ENABLED", enabled)
    assert ("Case 360 Beta" in render(lambda: rail("search")).text) is visible
    gate = render(connection_screen, "Synthetic offline account")
    assert any(link.text == "Open Case 360 Beta" and link._props.get("href") == "/case360"
               for link in gate.of_type("Link")) is visible


def test_demo_route_does_not_probe_bigquery(render, monkeypatch):
    monkeypatch.setattr(config, "CASE360_ENABLED", True)
    tree = render(main.case360_route)
    assert "What data do you need?" in tree.text
    assert "Prepare request" not in tree.button_labels()


def test_request_form_preserves_explicit_centers_and_cannot_run_live(render):
    tree = render(case360_page.render_preparation)
    assert "Prepare request" in tree.button_labels()
    assert "Confirm request contract" in tree.button_labels()
    assert "New request" in tree.button_labels()
    assert "Run query" not in tree.button_labels()
    assert "Run" not in tree.button_labels()
    assert tree.of_type("Select")[0].value == ["SHC", "LPCH"]
    assert "unbound string lists" in tree.text
    confirm = next(b for b in tree.buttons() if b.text == "Confirm request contract")
    assert not confirm.enabled


def test_request_edit_invalidates_confirmation(render):
    tree = render(case360_page.render_preparation)
    confirm = next(b for b in tree.buttons() if b.text == "Confirm request contract")
    confirm.enable()
    with tree.client:
        tree.of_type("Textarea")[0].value = "Return synthetic surgery information."
    assert not confirm.enabled
    assert "Prepare a new revision" in tree.text


def test_prepare_confirm_and_revision_use_the_private_protocol(render, monkeypatch):
    import asyncio

    class Client:
        def __init__(self):
            self.calls = []
            self.revision = 0

        async def request(self, method, params, **kwargs):
            self.calls.append((method, params, kwargs))
            if method == "prepare_request":
                self.revision += 1
                return {"run_id": f"run-{self.revision}", "revision": self.revision,
                        "contract_sha256": "a" * 64, "artifact": {"artifact_id": "result"}}
            return {"confirmed": True}

        async def artifact(self, run_id, reference):
            return {"contract": {"pending_decisions": ["Synthetic pending criteria"]},
                    "resources": {"status": "NOT_CONFIGURED"}, "source_evidence": None,
                    "evidence_alignment": {}, "execution_plan": {"max_paid_usd": 0}}

    client = Client()
    monkeypatch.setattr(case360_page.session, "client", lambda: client)
    tree = render(case360_page.render_preparation)
    buttons = {b.text: b for b in tree.buttons()}
    text = tree.of_type("Textarea")[0]

    async def click(label):
        tree.press(buttons[label])
        await asyncio.sleep(0)

    async def check():
        from nicegui import core

        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        with tree.client:
            text.value = "Return synthetic orders ages 1 through 18 inclusive."
        await click("Prepare request")
        assert buttons["Confirm request contract"].enabled
        assert "Synthetic pending criteria" in tree.text
        await click("Confirm request contract")
        assert "Check the configured connection" in tree.text
        with tree.client:
            text.value = "Return synthetic surgery information."
        assert not buttons["Confirm request contract"].enabled
        await click("Prepare request")
        assert client.calls[-1][1]["previous_run_id"] == "run-1"
        assert client.calls[0][1]["centers"] == ["SHC", "LPCH"]
        assert client.calls[1][1]["contract_sha256"] == "a" * 64
        assert all(call[0] != "start_run" for call in client.calls)

    asyncio.run(check())


def test_paid_request_requires_connection_budget_approval_and_separate_start(render, monkeypatch):
    import asyncio

    from synthetic import REQUESTER_EMAIL

    class Client:
        def __init__(self):
            self.calls = []

        async def request(self, method, params=None, **kwargs):
            self.calls.append((method, params, kwargs))
            if method == "prepare_request":
                return {"run_id": "run-synthetic", "revision": 1,
                        "contract_sha256": "a" * 64, "artifact": {"artifact_id": "result"}}
            if method == "probe_run":
                return {"principal": REQUESTER_EMAIL, "max_paid_usd": 5, "sha256": "b" * 64}
            if method == "start_run":
                return {"execution_status": "COMPLETED", "artifact": {"artifact_id": "result"}}
            return {"authorized": method == "authorize_run", "confirmed": True}

        async def artifact(self, run_id, reference):
            if any(call[0] == "start_run" for call in self.calls):
                return {"mode": "request", "execution_status": "COMPLETED",
                        "quality_status": "HOLD", "real_provider_calls": 0}
            return {"contract": {}, "resources": {}, "source_evidence": {},
                    "evidence_alignment": {}, "execution_plan": {}}

    client = Client()
    monkeypatch.setattr(case360_page.session, "client", lambda: client)
    tree = render(case360_page.render_preparation)
    buttons = {b.text: b for b in tree.buttons()}

    async def click(label):
        tree.press(buttons[label])
        await asyncio.sleep(0)

    async def check():
        from nicegui import core

        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        assert not buttons["Check connection"].enabled
        assert not buttons["Authorize this budget"].enabled
        assert not buttons["Start authorized request"].enabled
        with tree.client:
            tree.of_type("Textarea")[0].value = "Return synthetic payer information."
        await click("Prepare request")
        await click("Confirm request contract")
        assert buttons["Check connection"].enabled
        assert not buttons["Start authorized request"].enabled
        await click("Check connection")
        assert REQUESTER_EMAIL in tree.text
        assert buttons["Authorize this budget"].enabled
        assert not buttons["Start authorized request"].enabled
        with tree.client:
            tree.of_type("Number")[0].value = 1.25
        await click("Authorize this budget")
        assert client.calls[-1][1] == {"contract_sha256": "a" * 64,
                                      "preflight_sha256": "b" * 64, "cap_usd": 1.25}
        assert not tree.of_type("Number")[0].enabled
        assert buttons["Start authorized request"].enabled
        assert not any(call[0] == "start_run" for call in client.calls)
        await click("Start authorized request")
        assert "Execution: COMPLETED" in tree.text
        assert "Quality: HOLD" in tree.text
        assert "Synthetic evidence and responses" not in tree.text
        with tree.client:
            tree.of_type("Textarea")[0].value = "Changed synthetic request."
        assert not buttons["Start authorized request"].enabled
        assert not buttons["Authorize this budget"].enabled

    asyncio.run(check())


def test_dated_example_rows_are_marked_as_technical_leads(render):
    from casefinder.ui.case360_result import _render_lookup_origin

    record = {"status": "EXAMPLES_ONLY", "physical_table": "local.loan_categories",
              "catalog": "site.labels", "observed_at": "2026-03-20", "key": "code",
              "field": "loans.state", "examples": [["A", "Open"], ["Z", "Closed"]],
              "evidence": {"possible_label_only": "loans.state_name"}}
    screen = render(_render_lookup_origin, {"lookup_examples_only": record})
    for expected in ("values to exclude", "relationship is unconfirmed", "A · Open",
                     "Z · Closed", "2026-03-20", "loans.state → site.labels.code"):
        assert expected in screen.text


@pytest.mark.parametrize("has_sql", [False, True])
def test_exports_describe_only_available_artifacts(render, monkeypatch, has_sql):
    from casefinder.case360 import session
    from casefinder.ui.case360_result import _render_original_result

    monkeypatch.setattr(session, "client", lambda: object())
    sql = "SELECT registration FROM library"
    report = {"execution_status": "FAILED", "quality_status": "HOLD",
              "contract": {"requirements": [{"id": "R1", "statement": "One row per card"}]},
              "packages": [{"package": {"cohort": {"sql": sql}}, "deliveries": []}]
              if has_sql else []}
    tree = render(_render_original_result, report, "test-report", {"sha256": "a" * 64})
    export = next(s for s in tree.of_type("Select") if "accounting" in s.options)
    assert ("sql" in export.value) is has_sql
    assert ("sql" in export.options) is has_sql
    assert ("Experimental draft" in tree.text) is has_sql
    assert ("Draft SQL. Export" in tree.text) is has_sql
    assert (sql in tree.text) is has_sql
    assert ("No SQL draft is available in this report." in tree.text) is not has_sql
