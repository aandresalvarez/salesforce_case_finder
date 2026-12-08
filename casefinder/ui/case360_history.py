"""History, explicit checkpoint recovery and confirmed local erasure."""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable

from nicegui import ui

from ..case360 import session
from .case360_details import (
    CREDENTIAL_RETRY_MESSAGE,
    draft_receipt_message,
    history_review,
    local_checkpoint_message,
    pending_draft_receipt,
    render_json,
    review_available,
    review_receipt_message,
    saved_review_lines,
    saved_sources_message,
)
from .case360_patient_checks import render_saved_repair, saved_repair_candidate

ERRORS = (RuntimeError, OSError, ValueError, TimeoutError)


def checkpoint_message(proof: dict) -> str:
    """Only promise a draft when the verified checkpoint actually contains one."""
    if proof.get("mode") == "resume_confirmed_planning":
        if proof.get("reuses_confirmed_plan"):
            return ("Output plan verified. The beta can continue with source checks and SQL "
                    "drafting. It will reuse the saved plan and keep both recorded charges.")
        return ("Scope verified. The beta can resume planning within the remaining budget. "
                "There is no SQL draft yet.")
    if sources := saved_sources_message(proof):
        return (f"{sources} Continue to draft SQL using the saved sources and remaining budget. "
                "Previous charges are included.")
    if proof.get("resumes_author_cursor"):
        return "Verified checkpoint. Continue from the saved author response."
    if proof.get("reused_generation") is False:
        return "Saved progress verified. Continue drafting within the remaining budget."
    return "Verified checkpoint. Previously generated SQL and recorded charges will be reused."


def _paused_review(view: dict, result: dict, run_id: str) -> dict | None:
    """Only check automatically when the saved review identifies the displayed SQL."""
    progress = view.get("study_progress") or {}
    if (view.get("mode") != "request" or view.get("sql_revisions_artifact")
            or view.get("execution_status") not in {"FAILED", "INTERRUPTED"}
            or result.get("execution_status") not in {"FAILED", "INTERRUPTED"}
            or view.get("pending_review_receipt") or result.get("archived_read_only")
            or not isinstance(progress, dict) or progress.get("pause") != "INTERRUPTION"
            or progress.get("next") != "review" or not progress.get("pending")
            or not saved_review_lines(progress, result, run_id)[0]):
        return None
    return progress


async def _installed_references(client, run_id: str, pins: dict) -> dict:
    """Read consistent pages for this exact saved request. Discard incomplete results."""
    sources: list[dict] = []
    header = None
    comparison = None
    study_list = None
    while True:
        page = await client.request("check_saved_references", {**pins, "offset": len(sources)},
                                    run_id=run_id)
        invalid = ValueError("The installed reference check could not be verified.")
        if (not isinstance(page, dict) or page.get("schema") != "case360_installed_references/1"
                or any(page.get(k) != value for k, value in pins.items())
                or page.get("remote_calls") != 0 or page.get("review_changed") is not False
                or page.get("status") != "EXAMPLES_ONLY" or page.get("offset") != len(sources)
                or type(page.get("total")) is not int or not 0 <= page["total"] <= 384
                or not isinstance(page.get("sources"), list)
                or type(page.get("has_examples")) is not bool
                or not isinstance(page.get("imported_at"), str)
                or not re.fullmatch("[0-9a-f]{64}", str(page.get("source_map_sha256")))
                or (page.get("saved_snapshot") is not None
                    and not re.fullmatch("[0-9a-f]{64}", str(page["saved_snapshot"])))):
            raise invalid
        details = {k: page.get(k) for k in ("total", "has_examples", "saved_snapshot",
                                            "source_map_sha256", "imported_at", "catalog_centers")}
        if header is not None and details != header:
            raise invalid
        if "synthetic_comparison" in page:
            if header is not None or not isinstance(page["synthetic_comparison"], dict):
                raise invalid
            comparison = page["synthetic_comparison"]
        if "study_list_check" in page:
            if header is not None or not isinstance(page["study_list_check"], dict):
                raise invalid
            study_list = page["study_list_check"]
        header = details
        if (not page["sources"] and page["total"]) or (page["total"] and not page["has_examples"]):
            raise invalid
        sources.extend(page["sources"])
        if len(sources) == page["total"] and page.get("next_offset") is None:
            return {**header, **pins, "sources": sources, "synthetic_comparison": comparison,
                    "study_list_check": study_list}
        if len(sources) >= page["total"] or page.get("next_offset") != len(sources):
            raise invalid


def _offer_reference_check(client, run_id: str, view: dict, package: dict | None = None) -> None:
    """Keep current evidence separate from what was known when the SQL was written."""
    pins = {"contract_sha256": view.get("contract_sha256"),
            "artifact_sha256": (view.get("artifact") or {}).get("sha256"),
            "snapshot_sha256": view.get("reference_snapshot")}
    if ("check_saved_references" not in getattr(client, "capabilities", ())
            or not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{64}", v)
                       for v in pins.values())):
        return
    busy = False

    async def refresh_references() -> None:
        nonlocal busy
        if busy or button.is_deleted:
            return
        busy = True
        button.disable()
        references.clear()
        message.text = "Checking the installed code references against your saved requirements…"
        try:
            result = await _installed_references(client, run_id, pins)
            if button.is_deleted:
                return
            saved, current = result["saved_snapshot"], pins["snapshot_sha256"]
            if not result["has_examples"]:
                message.text = "The installed resources contain no code examples."
            elif not result["sources"]:
                message.text = "No installed code examples matched the saved requirements."
            else:
                message.text = "These references are for comparison. The saved review is unchanged."
            from .case360_conversation import render_code_leads
            from .case360_result import (
                _dictionary_pairs,
                _event_dates,
                render_dictionary_pairs,
                render_event_dates,
                render_study_list_check,
            )

            with references:
                ui.label("Installed references · " + result["imported_at"][:10] + " · "
                         + current[:12]).classes("text-sm")
                if saved == current:
                    ui.label("The saved request used this same snapshot.")
                elif saved:
                    ui.label("The saved request used a different snapshot · " + saved[:12])
                else:
                    ui.label("The saved request had no imported snapshot.")
                if render_code_leads([result]) != result["total"]:
                    raise ValueError("Incomplete reference evidence.")
                render_study_list_check(result.get("study_list_check"), package)
                comparison = result["synthetic_comparison"]
                if comparison is not None:
                    pairs = _dictionary_pairs(comparison, package)
                    dates = _event_dates(comparison, package)
                    if (not (pairs or dates) or not comparison.get("package_sha256")
                            or pairs != comparison.get("dictionary_pairs", [])
                            or dates != comparison.get("event_dates", [])):
                        ui.label("The synthetic comparison could not be verified for this draft.")
                    else:
                        render_event_dates(dates)
                        render_dictionary_pairs(pairs)
                elif package:
                    ui.label("No verified pair of synthetic examples is available for this draft.")
        except ERRORS as exc:
            if not button.is_deleted:
                references.clear()
                message.text = (
                    "Wait for the active request to finish, then try again."
                    if getattr(exc, "code", None) == "RUN_BUSY" else
                    "Could not verify the saved request and installed references. "
                    "Reopen the request and check the installed resources. Saved work is unchanged."
                )
        finally:
            busy = False
            if not button.is_deleted:
                button.enable()

    cohort = ((package or {}).get("package") or {}).get("cohort") or {}
    has_list = any(isinstance(row, dict) and row.get("local_study_list")
                   for row in cohort.get("external_inputs") or [])
    button = ui.button("Check study list and code references" if has_list else
                       "Check installed code references", on_click=refresh_references)
    button.props("flat no-caps")
    message = ui.label("Compare local sources and test available synthetic examples. "
                       "This leaves the SQL unchanged and sends no model request.")
    message.classes("text-sm")
    references = ui.column().classes("w-full")


def render_history(on_clear: Callable[[], None] | None = None) -> None:
    ui.label("Local history").classes("cf-h2")
    status = ui.label("Loading saved requests…")
    selection = ui.select({}, multiple=True, value=[], label="Saved requests").classes("w-full")
    all_runs = ui.checkbox("All local history", value=False)
    resources = ui.checkbox("Also remove unused imported resources", value=False)
    ui.label('Removed resources must be prepared again. Resources used by retained '
             'work are protected.')
    panel = ui.column().classes("w-full")
    rows: list[dict] = []
    last_cleanup: dict = {}

    async def refresh() -> None:
        try:
            rows[:] = await session.history(session.client())
            selection.options = {
                r["run_id"]: ((r.get("request_title") or "Saved request") + " · "
                              + f"{r.get('created_at', '')} · revision {r['revision']} · "
                              f"{r['execution_status']} · {r['run_id']}") for r in rows}
            selection.value = [value for value in selection.value if value in selection.options]
            selection.update()
            status.text = (f"{len(rows)} saved requests. "
                           "Charged amounts and uncertain reservations survive cleanup.")
        except ERRORS as error:
            status.text = str(error)

    async def reconnect() -> None:
        try:
            await session.reconnect()
            await refresh()
        except ERRORS as error:
            status.text = str(error)

    def still_open(selected, run_id: str) -> bool:
        return not selected.is_deleted and selection.value == [run_id]

    async def inspect() -> None:
        panel.clear()
        try:
            if len(selection.value) != 1:
                raise ValueError("Select one saved request to open it.")
            run_id = selection.value[0]
            c = session.client()
            # Another selection or navigation deletes this entire slot.
            with panel:
                selected = ui.column().classes("w-full")
            view = await c.request("get_run", run_id=run_id)
            if still_open(selected, run_id):
                await display(c, run_id, view, selected)
        except ERRORS as error:
            status.text = str(error)

    async def display(c, run_id, view, selected) -> None:
        if not still_open(selected, run_id):
            return
        selected.clear()
        with selected:
            notice = ui.label("")
            recovery = ui.column().classes("w-full gap-2")
            preview = ui.column().classes("w-full")
            details = ui.column().classes("w-full")
        shown = None
        unavailable = None
        active = {"STARTING", "RUNNING", "CANCEL_REQUESTED"}
        followed = view["execution_status"] in active
        try:
            while still_open(selected, run_id):
                running = view["execution_status"] in active
                if running:
                    items = view.get("progress") or []
                    if items:
                        from .case360_conversation import progress_text
                        notice.text = progress_text(items[-1])
                    else:
                        notice.text = "Analysis in progress · " + view.get("phase", "")
                ref = view.get("first_draft_artifact")
                if running and view.get("draft_available"):
                    ref = ref or view.get("artifact")
                if ref and ref["sha256"] not in (shown, unavailable):
                    try:
                        draft = await c.artifact(run_id, ref)
                    except ERRORS:
                        # A missing preview must not hide a charge or the final report.
                        unavailable = ref["sha256"]
                        draft = {}
                    if not still_open(selected, run_id):
                        return
                    if draft.get("packages"):
                        from .case360_result import render_first_draft
                        preview.clear()
                        with preview:
                            render_first_draft(draft)
                        shown = ref["sha256"]
                if not running:
                    break
                await asyncio.sleep(0.5)
                if not still_open(selected, run_id) or getattr(c, "quiescing", False):
                    return
                view = await c.request("get_run", run_id=run_id)
            if not still_open(selected, run_id):
                return
            result = await c.artifact(run_id, view["artifact"]) if view.get("artifact") else None
            if not still_open(selected, run_id):
                return
            notice.text = ""
            if not (result or {}).get("packages"):
                if view.get("draft_unverified") or unavailable:
                    notice.text = "Could not verify the draft. Reopen this request to retry."
                elif shown:
                    notice.text = "Review is incomplete. This draft is for inspection only."
            with details:
                automatic = saved_repair_candidate(result or {}, view) and (
                    "saved_patient_repair" in getattr(c, "capabilities", ())
                )
                paused = _paused_review(view, result or {}, run_id)
                if not view.get("sql_revisions_artifact"):
                    ui.label(f"Execution: {view['execution_status']}")
                    history_review(view.get("study_progress") or {}, result or {}, run_id,
                                   receipt=bool(view.get("pending_review_receipt")))
                latest_review = next((item for item in reversed(view.get("progress", []))
                                      if item.get("kind") == "review_progress"), None)
                if latest_review:
                    from .case360_conversation import progress_text
                    ui.label("Last saved review step · " + progress_text(latest_review))
                if view.get("budget"):
                    ui.code(json.dumps(view["budget"], indent=2), language="json")
                notice_msg = draft_receipt_message(result or {}, view)
                if notice_msg:
                    ui.label(notice_msg).props("role=status").classes("text-amber-900")
                if result and view.get("conversation"):
                    from .case360_conversation import open_saved_request

                    ui.button("Open conversation", on_click=lambda: open_saved_request(run_id))
                if result:
                    from .case360_conversation import render_saved_code_leads
                    from .case360_page import render_preparation, render_result

                    render_saved_code_leads(result)
                    versions = result.get("packages") or []
                    _offer_reference_check(c, run_id, view, versions[-1] if versions else None)
                    if view.get("draft_available") and result.get("packages") and (
                        result.get("execution_status") == "RUNNING"
                        or view["execution_status"] in {"STARTING", "RUNNING", "CANCEL_REQUESTED"}
                    ):
                        from .case360_result import render_first_draft
                        render_first_draft(result)
                    elif shown and not versions and "execution_status" in result:
                        with ui.expansion("Review attempt details").classes("w-full"):
                            render_result(result, run_id, view["artifact"])
                    elif "execution_status" in result:
                        render_result(result, run_id, view["artifact"])
                    else:
                        render_json(result, "case360-saved-request.json")
                        if view["mode"] == "request" and not view.get("conversation"):
                            with ui.expansion("Edit as a new revision"):
                                render_preparation(previous_run=run_id, draft=result["contract"])
                if (view["mode"] == "request" and not (result or {}).get("archived_read_only")
                        and view["execution_status"] in {"FAILED", "INTERRUPTED", "COMPLETED"}):
                    # Render the SQL first. A slow or failed local check cannot
                    # hide the draft or push its controls below a long query.
                    with recovery if automatic or paused or view["execution_status"] in {
                        "FAILED", "INTERRUPTED"
                    } else details:
                        feedback = ui.column().classes("w-full gap-2")
                        button = ui.button(
                            "Check saved checkpoint",
                            on_click=lambda: inspect_checkpoint(
                                run_id, feedback, button, result, selected, paused
                            ),
                        )
                    if automatic or paused:
                        await inspect_checkpoint(run_id, feedback, button, result, selected, paused)
            if (result or {}).get("packages") and not preview.is_deleted:
                preview.clear()
            if followed and still_open(selected, run_id):
                await refresh()
        except ERRORS:
            if still_open(selected, run_id):
                notice.text = ("Could not refresh review status. Reopen this request "
                               "to check progress without restarting it.")

    async def inspect_checkpoint(
        run_id: str, feedback, button, result: dict | None, selected, paused: dict | None
    ) -> None:
        if not button.enabled or button.is_deleted or not still_open(selected, run_id):
            return
        button.disable()
        feedback.clear()
        with feedback:
            ui.label("Checking the saved review on this computer…")
        try:
            proof = await session.client().request("prepare_resume", run_id=run_id)
            if feedback.is_deleted or not still_open(selected, run_id):
                return
            feedback.clear()
            with feedback:
                if (proof.get("code") == "DRAFT_RECEIPT_PENDING"
                        or (not proof.get("can_resume") and pending_draft_receipt(result or {}))):
                    ui.label(review_receipt_message(
                        proof, draft=True,
                        simulated=(result or {}).get("ledger_is_synthetic") is True,
                    )).props("role=status")
                    return
                if proof.get("saved_patient_repair"):
                    render_saved_repair(
                        result or {}, proof, lambda: resume(run_id, proof, selected)
                    )
                    return
                if proof.get("code") in {
                    "CHECKPOINT_READ_ONLY", "REVIEW_BUDGET_HOLD", "RECOVERY_BUDGET_HOLD"
                }:
                    message = local_checkpoint_message(proof)
                    ui.label(message or "Saved progress could not be verified.")
                    return
                if not proof.get("can_resume"):
                    if proof.get("code") == "REVIEW_RECEIPT_PENDING":
                        ui.label("SQL review paused. The reservation is retained.")
                        ui.label(review_receipt_message(proof))
                        return
                    ui.label('Recovery blocked: saved evidence does not establish a '
                             'safe checkpoint. Prior charges remain recorded.')
                    return
                if proof.get("resume_request_id"):
                    ui.label(CREDENTIAL_RETRY_MESSAGE)
                if paused:
                    if (proof.get("reused_generation") is not True
                            or not review_available(paused, proof)):
                        ui.label("Could not verify the next review step. The saved SQL is "
                                 "available below. No model request was sent.").props("role=status")
                        return
                    count = paused["pending"]
                    unit = "requirement" if count == 1 else "requirements"
                    ui.label(f"Review paused · {count} {unit} remaining").classes("cf-h2")
                    ui.label("Your SQL is saved. Resume to continue the review within your "
                             "remaining budget. You can inspect the draft below without "
                             "starting a paid call.").props("role=status")
                    with ui.expansion("Request budget"):
                        ui.code(json.dumps(proof["budget"], indent=2), language="json")
                else:
                    ui.label(checkpoint_message(proof))
                    ui.code(json.dumps(proof["budget"], indent=2), language="json")
                async def start_once() -> None:
                    if not proceed.enabled or proceed.is_deleted:
                        return
                    proceed.disable()
                    await resume(run_id, proof, selected)

                proceed = ui.button("Resume verified checkpoint", on_click=start_once)
        except ERRORS as error:
            if not feedback.is_deleted and still_open(selected, run_id):
                feedback.clear()
                with feedback:
                    if paused:
                        ui.label("Could not check the saved review. Your SQL is available "
                                 "below. Try Check saved checkpoint again.").props("role=status")
                    else:
                        ui.label(str(error))
        finally:
            if not button.is_deleted:
                button.enable()

    async def resume(run_id: str, proof: dict, selected) -> None:
        if not still_open(selected, run_id):
            return
        try:
            c = session.client()
            view = await c.request("resume_run", {"checkpoint_sha256": proof["checkpoint_sha256"]},
                                   run_id=run_id, request_id=session.resume_request_id(proof))
            if still_open(selected, run_id):
                await display(c, run_id, view, selected)
        except ERRORS as error:
            if still_open(selected, run_id):
                status.text = str(error)

    async def stop_selected() -> None:
        try:
            c = session.client()
            for row in await session.history(c):
                if (all_runs.value or row["run_id"] in selection.value) and row["process_active"]:
                    await c.request("cancel_run", run_id=row["run_id"])
            await refresh()
            status.text += " Open a fresh cleanup preview after stopping."
        except ERRORS as error:
            status.text = str(error)

    async def apply_cleanup(plan: dict) -> None:
        try:
            result = await session.client().request("cleanup_data", {
                "cleanup_id": plan["id"], "plan_sha256": plan["plan_sha256"]})
            last_cleanup.clear()
            last_cleanup.update(plan)
            # Discard loaded content even when deletion is partial; the history
            # remains authoritative about which requests still exist.
            panel.clear()
            if on_clear is not None:
                on_clear()
            await refresh()
            with panel:
                ui.label("Cleanup: " + result["status"])
                for row in result["results"]:
                    ui.label(f"{row['id']}: {row['status']}"
                             + (" · " + row["code"] if row.get("code") else ""))
                ui.label('Technical accounting is retained, including uncertain '
                         'reservations. Deleted work cannot be resumed.')
                if any(row.get("requires_preparation") for row in result["results"]):
                    ui.label('Imported resources were removed. Prepare them again '
                             'before a new execution.')
                if result["status"] == "PARTIAL":
                    ui.button("Retry this cleanup",
                              on_click=lambda: apply_cleanup(last_cleanup.copy()))
                ui.label('Other open views may still display loaded content. Reload '
                         'them to clear it.')
        except ERRORS as error:
            status.text = str(error)

    async def preview_cleanup() -> None:
        try:
            plan = await session.client().request("prepare_cleanup", {
                "run_ids": [] if all_runs.value else selection.value.copy(),
                "all_runs": all_runs.value, "unused_resources": resources.value})
            with ui.dialog().props("persistent") as dialog, ui.card():
                ui.label("Confirm data cleanup")
                ui.label(f"Requests: {len(plan['runs'])} · "
                         f"Resource snapshots: {len(plan['resources'])}")
                ui.label('Removes request text, sessions, evidence, SQL and '
                         'feedback. Deleted work cannot be resumed.')
                ui.label('Keeps technical accounting, charged amounts and uncertain '
                         'reservations. Exports outside the app, credentials and '
                         'source systems are unchanged.')
                for item in [*plan["runs"], *plan["resources"]]:
                    name = item.get("run_id", item.get("snapshot"))
                    detail = item.get("blocked")
                    if not detail:
                        detail = (f"{item['inventory']['files']} files · "
                                  f"{item['inventory']['bytes']} bytes")
                    ui.label(f"{name}: {detail}")
                ui.label('Blocked items will be retained. Stop active work and open '
                         'a new preview to include it.')
                ui.label('This removes local app content; it does not guarantee '
                         'physical erasure or delete backups.')

                async def confirm() -> None:
                    confirm_button.disable()
                    dialog.close()
                    await apply_cleanup(plan)

                ui.button("Cancel", on_click=dialog.close)
                confirm_button = ui.button("Confirm cleanup", on_click=confirm)
            dialog.open()
        except ERRORS as error:
            status.text = str(error)

    with ui.row():
        ui.button("Refresh history", on_click=refresh)
        ui.button("Reconnect local runtime", on_click=reconnect)
        ui.button("Open selected request", on_click=inspect)
        ui.button("Stop selected work", on_click=stop_selected)
        ui.button("Clean data", on_click=preview_cleanup)
    ui.timer(0, refresh, once=True)
