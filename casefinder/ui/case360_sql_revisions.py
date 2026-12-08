"""Review imported SQL separately from the evidence attached to the engine result."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable

from nicegui import ui

from ..case360 import session
from .case360_pilot_review import load_review, pilot_hold_closed, review_reference
from .case360_study_lists import render_study_list


def verified_revisions(history: dict, result: dict, reference: dict) -> list[dict]:
    if history.get("schema") != "case360_sql_review_history/1":
        raise ValueError("Unsupported SQL revision history.")
    parents = {p.get("package_sha256") for p in result.get("packages", [])}
    records = history.get("records", [])
    for index, record in enumerate(records, 1):
        if (record.get("revision") != index
                or record.get("schema") != "case360_sql_review_revision/1"
                or hashlib.sha256(record["sql"].encode()).hexdigest() != record["sql_sha256"]
                or not isinstance(record.get("additional_sql", []), list)
                or any(not isinstance(item, dict) or not isinstance(item.get("sql"), str)
                       or not isinstance(item.get("label"), str)
                       for item in record.get("additional_sql", []))
                or record.get("execution_status") != "NOT_EXECUTED"
                or record.get("dry_run_status") != "NOT_RUN"
                or record.get("inherited_validation") is not False):
            raise ValueError("The saved SQL revision failed its integrity check.")
    return [r for r in records if r["parent"]["artifact_sha256"] == reference["sha256"]
            and r["parent"]["package_sha256"] in parents]


def matching_validation(record: dict, history: dict | None) -> dict | None:
    if not history:
        return None
    if history.get("schema") != "case360_sql_validation_history/1":
        raise ValueError("Unsupported dry-run history.")
    sqls = [record["sql"], *(q["sql"] for q in record.get("additional_sql", []))]
    hashes = [hashlib.sha256(sql.encode()).hexdigest() for sql in sqls]
    matches = [v for v in history.get("records", [])
               if v.get("run_id") == record.get("run_id")
               and v.get("revision") == record["revision"]
               and v.get("sql_sha256") == record["sql_sha256"]]
    for value in sorted(matches, key=lambda v: v["sequence"], reverse=True):
        results = value.get("results", [])
        if [r.get("sql_sha256") for r in results] != hashes:
            continue
        if value.get("executed_queries") != 0 or value.get("clinical_approval") is not False:
            raise ValueError("Invalid saved dry-run evidence.")
        for item, sql in zip(results, sqls, strict=True):
            if (item.get("request", {}).get("configuration", {}).get("dryRun") is not True
                    or item["request"]["configuration"].get("query", {}).get("query") != sql):
                raise ValueError("The dry run does not match this SQL.")
            if item.get("status") == "PASS":
                response = item.get("response", {})
                if (item.get("http_status") != 200
                        or response.get("configuration", {}).get("dryRun") is not True
                        or not response.get("statistics")
                        or response.get("status", {}).get("errorResult")):
                    raise ValueError("Incomplete dry-run confirmation.")
        if (value.get("status") == "PASS") != all(r.get("status") == "PASS" for r in results):
            raise ValueError("Inconsistent dry-run result.")
        return value
    return None


def render_revision(record: dict, run_id: str | None = None,
                    validation_history: dict | None = None, *, review: dict | None = None,
                    active_list: str | None = None, review_error: str | None = None,
                    on_validation: Callable[[dict, dict | None], None] | None = None) -> None:
    ui.label(record["label"]).classes("cf-h2")
    history = {"value": validation_history}

    @ui.refreshable
    def checks() -> None:
        value = matching_validation(record, history["value"])
        if review:
            closed = pilot_hold_closed(review, value, active_list)
            passed = sum(r["status"] == "verified" and not r["blocks"]
                         for r in review["requirements"])
            ui.label("Pilot review hold closed" if closed else "Pilot review hold open").classes(
                "cf-h2")
            ui.label(f"{passed} of {len(review['requirements'])} requirements verified "
                     f"by {review['reviewer']}.")
            if review.get("study_list_sha256") != active_list:
                ui.label("This review applies to a different study list.")
        elif review_error:
            ui.label("Pilot review hold open").classes("cf-h2")
            ui.label(review_error)
        status = "Dry run passed" if value and value["status"] == "PASS" else (
            "Dry run needs attention" if value else "No dry run yet")
        ui.label("Saved draft · SQL not executed · " + status).classes(
            "text-blue-800 font-medium")
        if value:
            ui.label("Checked: " + value["checked_at"])
            for item in value["results"]:
                detail = (f"Estimated scan: {int(item['estimated_bytes']) / 1e9:.2f} GB"
                          if item.get("estimated_bytes") is not None else "")
                ui.label(f"{item['label']}: {item['status']} {detail}")
                origin = item.get("reused_from")
                if origin:
                    ui.label(f"Matching SQL checked on {origin['checked_at'][:10]} "
                             f"for V{origin['revision'] + 1}.").classes("c360-detail-note")
                if item.get("error"):
                    ui.label(item["error"]).classes("text-red-800")
        ui.label("A dry run checks compilation and estimates data scanned. "
                 "It does not execute SQL or establish clinical correctness.")
    checks()
    action_status = ui.label("").props("role=status aria-live=polite")

    async def validate() -> None:
        validate_button.disable()
        action_status.text = "Checking this version with BigQuery… SQL will not execute."
        try:
            client = session.client()
            saved = await client.request("validate_sql_revision", {
                "revision": record["revision"], "sql_sha256": record["sql_sha256"]},
                run_id=run_id)
            history["value"] = await client.artifact(run_id, saved["artifact"])
            if on_validation:
                on_validation(record, matching_validation(record, history["value"]))
            checks.refresh()
            action_status.text = "Dry-run result saved for this version."
        except (RuntimeError, ValueError, OSError, TimeoutError) as error:
            action_status.text = str(error)
        finally:
            validate_button.enable()
    if run_id:
        validate_button = ui.button("Validate SQL (dry run)", on_click=validate)

    ui.label("Your original answers and V1 remain unchanged. The scope changes below apply "
             "only to this version. V1 checks and model reviews do not validate this draft.")
    with ui.expansion("Scope changes for this version", value=True).classes("w-full"):
        for change in record["scope_changes"]:
            ui.label("• " + change)
    with ui.tabs().classes("w-full") as tabs:
        ui.tab("SQL")
        ui.tab("Offline review")
        if review:
            ui.tab("Independent review")
        ui.tab("Provenance")
    with ui.tab_panels(tabs, value="SQL").classes("w-full"):
        with ui.tab_panel("SQL"):
            ui.label("Cohort query")
            ui.button("Download this SQL", on_click=lambda: ui.download.content(
                record["sql"], "cohort-review-revision.sql"))
            ui.code(record["sql"], language="sql").classes("w-full")
            for item in record.get("additional_sql", []):
                with ui.expansion(item["label"]).classes("w-full"):
                    ui.code(item["sql"], language="sql")
        with ui.tab_panel("Offline review"):
            ui.label("Review recorded when this SQL version was saved.")
            ui.label(record["static_review"]).classes("whitespace-pre-wrap")
        if review:
            with ui.tab_panel("Independent review"):
                for row in review["requirements"]:
                    with ui.expansion(f"{row['id']} · {row['topic']}").classes("w-full"):
                        ui.label(row["status"].replace("_", " ").capitalize())
                        ui.label(row["finding"])
                        if row.get("remaining"):
                            ui.label(row["remaining"])
                async def download_review():
                    source = await session.client().artifact(run_id, review["source"])
                    ui.download.content(json.dumps(source, indent=2, ensure_ascii=False),
                                        "independent-requirement-review.json")
                ui.button("Download independent review", on_click=download_review).props("flat")
        with ui.tab_panel("Provenance"):
            ui.label("SQL SHA256: " + record["sql_sha256"])
            ui.code(json.dumps({"parent": record["parent"], "source": record["provenance"]},
                               indent=2), language="json")
    def download_version():
        check = matching_validation(record, history["value"])
        package = {"revision": record, "validation": check}
        if review:
            package["independent_review"] = review
            package["effective_pilot_status"] = (
                "HOLD_CLOSED" if pilot_hold_closed(review, check, active_list) else "HOLD")
        ui.download.content(json.dumps(package, indent=2), "sql-review-revision.json")
    ui.button("Download version and provenance", on_click=download_version).props("flat")


def render_membership_decisions(decisions: list[dict]) -> None:
    for decision in decisions:
        ui.label(decision["rule"]).classes("font-medium")
        if decision["basis"] == "app_answer":
            ui.label("Saved from the answer in this review.").classes("c360-detail-note")
        for ref in decision.get("citations", []):
            ui.label(f'{ref.get("name") or ref["source_id"]} · {ref["locator"]} — '
                     f'{ref["quote"]}').classes("c360-detail-note")


def verified_count_preview(check: dict, package: dict, reference: dict) -> dict | None:
    """Do not show a projection for a stale answer or a different delivery."""
    p = check.get("count_preview")
    if not isinstance(p, dict) or p.get("schema") != "case360_linked_count_preview/1":
        return None
    try:
        answer, = check["decisions"]
        original, = package["deliveries"]
        if (check["status"] not in {"recorded", "author_ready"}
                or p["status"] != "synthetic_only" or p["artifact_sha256"] != reference["sha256"]
                or p["package_sha256"] != package["package_sha256"]
                or p["parent_summary_sha256"] != original["sql_sha256"]
                or hashlib.sha256(original["sql"].encode()).hexdigest() != original["sql_sha256"]
                or type(p["option"]) is not int or p["option"] not in (0, 1)
                or (p["decision_id"], p["option"], p["rule"])
                != (answer["id"], answer["option"], answer["rule"])
                or not isinstance(p["map_sha256"], str) or len(p["map_sha256"]) != 64
                or not isinstance(p["assumptions"], list) or not p["assumptions"]
                or not all(isinstance(s, str) and s.strip() for s in p["assumptions"])
                or not isinstance(p["sources"], list) or not p["sources"]
                or not all(isinstance(s["requirement"], str) and isinstance(s["quote"], str)
                           for s in p["sources"])):
            return None
        for part in ("cohort", "summary"):
            if (not p[part].strip()
                    or hashlib.sha256(p[part].encode()).hexdigest() != p[part + "_sha256"]):
                return None
    except (KeyError, ValueError, TypeError, AttributeError):
        return None
    return p


def render_count_preview(check: dict, package: dict, reference: dict) -> None:
    if "count_preview" not in check:
        if check["status"] == "recorded":
            ui.label("Decision saved. The archived SQL is unchanged. Its review is still paused.")
        return
    preview = verified_count_preview(check, package, reference)
    if not preview:
        ui.label("Decision saved. A matching count preview could not be verified. "
                 "The original SQL is still available below.")
        return
    with ui.expansion("Count preview · Synthetic data only", value=True).classes("w-full"):
        ui.label("HOLD · This local draft uses the saved answer and an analyst mapping. "
                 "It has no dry run or independent review. The original SQL is unchanged.")
        ui.label("Assumptions to check").classes("font-medium")
        for item in preview["assumptions"]:
            ui.label("• " + item)
        with ui.expansion("Study evidence and mapping").classes("w-full"):
            for source in preview["sources"]:
                ui.label(f'{source["requirement"]} · {source["quote"]}')
            ui.label("Mapping SHA-256 " + preview["map_sha256"])
            ui.label("Original summary SHA-256 " + preview["parent_summary_sha256"])
        for key, label in (("summary", "Summary SQL"), ("cohort", "Cohort SQL")):
            with ui.expansion(label, value=key == "summary").classes("w-full"):
                ui.label("SHA-256 " + preview[key + "_sha256"]).classes("c360-detail-note")
                ui.code(preview[key], language="sql").classes("w-full")


def render_membership_questions(check: dict, submit) -> None:
    ui.label("Clarify the research output" if check.get("kind") == "output"
             else "Clarify who qualifies").classes("cf-h2")
    fields = {}
    for question in check["questions"]:
        if question["option"] is not None:
            continue
        ui.label(question["question"]).classes("font-medium")
        ui.label(question["example"])
        if question["conflict"]:
            ui.label("Your study sources give different answers.")
            for ref in question["citations"]:
                ui.label(f'{ref.get("name") or ref["source_id"]} · {ref["quote"]}')
        fields[question["id"]] = ui.radio(dict(enumerate(question["options"])), value=None)
    status = ui.label("").props("role=status aria-live=polite")

    async def save() -> None:
        if any(field.value is None for field in fields.values()):
            status.text = "Choose an answer to each open question."
            return
        button.disable()
        try:
            await submit([{"id": key, "option": int(field.value)} for key, field in fields.items()])
        except (RuntimeError, ValueError, OSError, TimeoutError) as error:
            status.text = str(error)
            button.enable()

    action = "Save decision" if check.get("archived_read_only") else "Save decision and continue"
    button = ui.button(action, on_click=save).props("unelevated no-caps")


_PANEL_ERRORS = (RuntimeError, ValueError, OSError, KeyError, TypeError, AttributeError, IndexError)


def render_saved_drafts(result: dict, records: list[dict]) -> None:
    """Read-only SQL from the verified result and any verified revision history.

    The result is already bound to its artifact by the bridge. Do not offer actions,
    infer a latest revision, or inherit validation before the other artifacts load.
    """
    for record in reversed(records):
        label = record.get("label") or "Saved revision"
        with ui.expansion(label, value=record is records[-1]).classes("w-full"):
            ui.code(record["sql"], language="sql").classes("w-full")
            for item in record.get("additional_sql") or []:
                ui.label(item.get("label") or "Additional query")
                ui.code(item["sql"], language="sql").classes("w-full")
    packages = result.get("packages") or []
    for index, package in reversed(list(enumerate(packages, 1))):
        cohort = (package.get("package") or {}).get("cohort") or {}
        if not cohort.get("sql"):
            continue
        title = "First SQL draft" if index == 1 else f"Author draft {index}"
        with ui.expansion(title, value=not records and index == len(packages)).classes("w-full"):
            ui.code(cohort["sql"], language="sql").classes("w-full")
            for item in package.get("deliveries") or []:
                if item.get("sql"):
                    ui.label(item.get("domain_id") or item.get("id") or "Delivery")
                    ui.code(item["sql"], language="sql").classes("w-full")


def render_versions(
    result: dict, run_id: str, reference: dict, original: Callable[[], None],
    on_latest_validation: Callable[[dict, dict | None], None] | None = None,
) -> None:
    host = ui.column().classes("w-full")

    def fallback(records: list[dict], reason: str) -> None:
        if host.is_deleted:
            return
        host.clear()
        with host:
            ui.label("Review incomplete · " + reason).classes("cf-h2")
            ui.label("You can inspect the saved SQL below. Newer versions or checks may "
                     "be unavailable. Verify the review before using this draft.")
            ui.button("Reload saved versions", on_click=load)
            if result.get("packages"):
                render_saved_drafts(result, records)
            else:
                original()

    loading = False

    async def load() -> None:
        nonlocal loading
        if loading or host.is_deleted:
            return
        loading = True
        try:
            await populate(retry=True)
        finally:
            loading = False

    async def populate(*, retry: bool) -> None:
        records = []
        reason = "Could not verify saved versions."
        try:
            client = session.client()
            view = await client.request("get_run", run_id=run_id)
            if host.is_deleted:
                return
            ref = view.get("sql_revisions_artifact")
            records = (verified_revisions(await client.artifact(run_id, ref), result, reference)
                       if ref else [])
            if host.is_deleted:
                return
            reason = "Could not verify saved checks."
            checks_ref = view.get("sql_validations_artifact")
            validations = (await client.artifact(run_id, checks_ref)) if checks_ref else None
            if host.is_deleted:
                return
            reviews = {}
            review_errors = {}
            for record in records:
                linked = review_reference(record, validations)
                if linked:
                    try:
                        reviews[record["revision"]] = await load_review(
                            client, record, linked, result["contract"]["requirements"])
                    except (RuntimeError, ValueError, OSError, KeyError, TypeError) as error:
                        review_errors[record["revision"]] = str(error)
                    if host.is_deleted:
                        return
            version = records[-1]["revision"] if records else 0
            if records and on_latest_validation:
                on_latest_validation(records[-1], matching_validation(records[-1], validations))
            params = {"revision": version, "artifact_sha256": reference["sha256"],
                      "token": None, "answers": []}
            reason = "Could not verify saved study decisions."
            check = {"status": "none"}
            if (result.get("packages")
                    and "review_membership" in getattr(client, "capabilities", ())):
                check = await client.request("review_membership", params, run_id=run_id)
                if host.is_deleted:
                    return
                if check["status"] == "documented":
                    check = await client.request("review_membership",
                                                 {**params, "token": check["token"]}, run_id=run_id)
                if check.get("revision", version) != version:
                    if retry and not host.is_deleted:
                        await populate(retry=False)
                    else:
                        fallback(records, "Saved versions changed during loading.")
                    return
            if host.is_deleted:
                return
            reason = "Could not display all review details."
            host.clear()
            display(client, records, validations, reviews, review_errors,
                    version, params, check)
        except _PANEL_ERRORS:
            fallback(records, reason)

    def display(client, records, validations, reviews, review_errors, version, params, check):
        def show_decision() -> None:
            if check["status"] == "pending":
                async def submit(answers: list[dict]) -> None:
                    await client.request("review_membership",
                                         {**params, "token": check["token"], "answers": answers},
                                         run_id=run_id)
                    await load()
                render_membership_questions(check, submit)
            elif check["status"] in {"applied", "author_ready", "recorded"}:
                ui.label("Saved study decisions").classes("cf-h2")
                render_membership_decisions(check["decisions"])
                if not records and last_package:
                    render_count_preview(check, last_package, reference)
                if check["status"] == "author_ready":
                    from .case360_conversation import open_saved_request

                    ui.button(
                        "Continue with the SQL author", on_click=lambda: open_saved_request(run_id)
                    ).props("unelevated no-caps")

        with host:
            last_package = next(reversed(result.get("packages", [])), None)
            if not records:
                show_decision()
                if not result.get("archived_read_only"):
                    render_study_list(client, run_id, reference, last_package, None, 0, load)
                original()
                return
            # Keep the active study decision outside the version preview. Switching
            # between historical SQL blocks must not discard an unsubmitted choice.
            list_decision = (
                records[-1].get("study_input")
                and check["status"] in {"pending", "author_ready"}
                and check.get("kind") != "output"
            )
            if list_decision:
                ui.label(
                    f"This decision applies to V{version + 1} and the current study list. "
                    "You can compare earlier drafts below."
                ).classes("c360-detail-note")
                show_decision()
            options = {0: "V1 · Original analysis and answers"}
            options.update({r["revision"]: r["label"] for r in records})
            selected = ui.select(options, value=records[-1]["revision"],
                                 label="Saved SQL version").classes("w-full")
            body = ui.column().classes("w-full")

            def show() -> None:
                body.clear()
                with body:
                    if selected.value == version and not list_decision:
                        show_decision()
                    if selected.value == 0:
                        render_study_list(client, run_id, reference, last_package,
                                          None, version, load)
                        original()
                    else:
                        record = next(r for r in records if r["revision"] == selected.value)
                        parent = next(p for p in result["packages"]
                                      if p["package_sha256"] == record["parent"]["package_sha256"])
                        render_study_list(client, run_id, reference, parent, record, version, load)
                        review, active_list = reviews.get(record["revision"], (None, None))
                        on_validation = on_latest_validation if selected.value == version else None
                        render_revision(record, run_id, validations, review=review,
                                        active_list=active_list,
                                        review_error=review_errors.get(record["revision"]),
                                        on_validation=on_validation)
                        from .case360_compare import render_comparison

                        render_comparison(parent, record, source="the source draft")
                        if (not result.get("archived_read_only") and result.get("contract")
                                and "sql_correction_requests" in getattr(
                                    client, "capabilities", ())):
                            from .case360_feedback import render_feedback

                            render_feedback(result, run_id, reference["sha256"], review_copy=record)
                            ui.label("To export correction requests, select the original analysis "
                                     "and include SQL and feedback.").classes("c360-detail-note")

            def select_version() -> None:
                try:
                    show()
                except _PANEL_ERRORS:
                    fallback(records, "Could not display all review details.")

            selected.on_value_change(select_version)
            show()
    with host:
        ui.label("Loading saved SQL versions…")
        if result.get("packages"):
            ui.label("Saved draft · Checking versions and review status")
            render_saved_drafts(result, [])
    ui.timer(0, load, once=True)


def render_saved_review() -> None:
    from .case360_conversation import active_request
    from .case360_details import history_review
    from .case360_result import render_result

    ui.label("Saved SQL review").classes("cf-h1")
    with ui.row():
        ui.link("Request and saved answers", "/case360")
        ui.link("Request history", "/case360/history")
    ui.label("This review uses your saved work. You can see study decisions and their sources "
             "here.")
    panel = ui.column().classes("w-full")

    def still_open(run_id: str) -> bool:
        if panel.is_deleted:
            return False
        if active_request() != run_id:
            raise ValueError("The selected request changed. Open it again from Request history.")
        return True

    async def load() -> None:
        if panel.is_deleted:
            return
        panel.clear()
        try:
            run_id = active_request()
            if not run_id:
                raise ValueError("Open a saved request first.")
            client = session.client()
            view = await client.request("get_run", run_id=run_id)
            if not still_open(run_id):
                return
            if not view.get("artifact"):
                raise ValueError("This request does not have a saved result yet.")
            result = await client.artifact(run_id, view["artifact"])
            if not still_open(run_id):
                return
            with panel:
                if not view.get("sql_revisions_artifact"):
                    history_review(view.get("study_progress") or {}, result, run_id,
                                   receipt=bool(view.get("pending_review_receipt")))
                render_result(result, run_id, view["artifact"])
        except (RuntimeError, ValueError, OSError, TimeoutError) as error:
            if panel.is_deleted:
                return
            with panel:
                ui.label(str(error))
    ui.timer(0, load, once=True)
