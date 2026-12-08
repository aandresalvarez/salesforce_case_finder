"""Case-local sources, shared questions and explicit scope confirmation."""

from __future__ import annotations

import asyncio
import base64
import re
from collections.abc import Callable
from pathlib import Path

from nicegui import ui

from ..case360 import session
from ..case360.intake import (
    SCOPE_LABELS,
    IntakeSession,
    question_suggestions,
    researcher_export,
    researcher_text,
)
from . import case360_style  # noqa: F401
from .case360_conversation import (
    ERRORS,
    active_request,
    configured_cap,
    progress_text,
    render_sources,
)
from .case360_details import (
    CREDENTIAL_RETRY_MESSAGE,
    draft_receipt_message,
    local_checkpoint_message,
    pending_draft_receipt,
    render_json,
    review_available,
    review_receipt_message,
    study_card,
    verified_progress,
)
from .case360_result import (
    partial_requirements,
    pending_filter_sources,
    render_first_draft,
    render_result,
    repair_notice,
    saved_stop_reason,
)
from .case360_sql_revisions import matching_validation, verified_revisions

ERROR_TEXT = {
    "RUN_BUSY": "Work is still active. You can reopen this request to see its progress.",
    "SOURCE_RECEIPT_PENDING": (
        "The last document-reading request has no verified final receipt. Its charge stays "
        "reserved. No new request was sent. Check again after the receipt is available."
    ),
    "INTAKE_FROZEN": "This revision is ready to start. Retry to continue its saved inputs.",
    "UPLOAD_CAPACITY_REACHED": "This request has reached its attachment limit.",
    "INTAKE_REVISION_CHANGED": "This request changed in another view. Reopen it before editing.",
    "QUESTION_NOT_FOUND": (
        "This question is no longer open. Your last edit was not saved. "
        "Review the scope or add a separate question if the detail still matters."
    ),
    "SOURCE_REVIEW_REQUIRED": "An attachment is unavailable. Open its source details.",
    "TRANSCRIPTION_REQUIRED": (
        "An attachment has no readable text. Open View source to add a transcription, "
        "or exclude it and attach a readable copy."
    ),
    "CLARIFICATION_ANSWERS_REQUIRED": "Answer the blocking questions before confirming the scope.",
    "READER_COVERAGE_REQUIRED": (
        "Open Source notes for the analyst and check that the study questions cover each topic."
    ),
    "INTAKE_RECEIPT_PENDING": (
        "The last scope request has no final receipt. Its charge is still reserved. "
        "Your document review and answers are saved. "
        "Reanalysis is paused to avoid a duplicate charge."
    ),
    "DRAFT_RECEIPT_PENDING": (
        "SQL drafting paused. Check the saved receipt. Your answers and sources are saved."
    ),
    "REVIEW_RECEIPT_PENDING": (
        "SQL review paused. The last request may have been processed. "
        "The beta has kept the reservation and will not send it again without a verified receipt."
    ),
    "DECISION_REVIEW_REQUIRED": "Accept or reject each proposed meeting decision first.",
    "SCOPE_UNAVAILABLE": "Analyze the updated sources before confirming the scope.",
    "SCOPE_ASSUMPTIONS_REQUIRE_EDIT": "Resolve the remaining assumptions in the scope summary.",
    "SCOPE_INCOMPLETE": (
        "Review the missing study details in Confirm scope. Your answers are saved."
    ),
    "CONVERSATION_ALREADY_CONTINUED": (
        "A newer revision already continues this request. Open it from history."
    ),
}


def intake_failure_message(error: Exception) -> str:
    code = getattr(error, "code", "")
    if code == "CREDENTIAL_WINDOW_TOO_SHORT":
        return saved_stop_reason(code)
    if code == "SCOPE_INCOMPLETE":
        # Map known scope diagnostics only. An arbitrary runtime message may
        # contain sensitive source text or internal details.
        message = str(error)
        if (
            message
            == "Review the age reference against the study eligibility and requested output."
        ):
            return (
                "Check Age reference. The study uses age for eligibility or reporting. "
                "Specify when to measure age, or resolve the conflicting study instructions."
            )
        for key, label in SCOPE_LABELS.items():
            if (
                message
                == f"Review the {key.replace('_', ' ')} field before confirming the study scope."
            ):
                return f"Check {label} in Confirm scope. Describe the study rule for this field."
    return ERROR_TEXT.get(code, str(error))


def review_restart_key(proof: dict, result: dict, view: dict, *, active_build: bool) -> str | None:
    """Resume once during the analyst's build. Opening history is read-only."""
    ledger = result.get("ledger") or []
    last = ledger[-1] if ledger else {}
    budget = proof.get("budget") or {}
    checkpoint = proof.get("checkpoint_sha256")
    if (
        active_build
        and "resume_request_id" not in proof
        and result.get("packages")
        and not view.get("sql_revisions_artifact")
        and result.get("execution_status") == "FAILED"
        and view.get("execution_status") == "FAILED"
        and not view.get("pending_review_receipt")
        and not proof.get("pending_review_receipt")
        and not result.get("review_membership_pending")
        and not result.get("scope_confirmation_required")
        and last.get("phase") == proof.get("first_unsent_review") == "review-lookup-1"
        and last.get("not_sent") is True
        and last.get("charge_basis") == "refused_before_send"
        and last.get("charge_pico") == 0
        and not last.get("response_sha256")
        and proof.get("can_resume") is True
        and proof.get("mode") == "resume_initial_review"
        and proof.get("reused_generation") is True
        and proof.get("preserves_prior_charges") is True
        and budget.get("uncertain_reservation_usd") == 0
        and isinstance(budget.get("remaining_usd"), (float, int))
        and budget["remaining_usd"] > 0
        and isinstance(checkpoint, str)
        and re.fullmatch("[a-f0-9]{64}", checkpoint)
    ):
        return checkpoint
    return None


def pending_review_receipt(result: dict) -> bool:
    ledger = result.get("ledger") or []
    if not ledger or result.get("execution_status") not in {"FAILED", "INTERRUPTED"}:
        return False
    last = ledger[-1]
    phase = str(last.get("phase", ""))
    return bool(
        phase.startswith(("review", "final-review", "verification-review", "repair"))
        and last.get("charge_basis") == "full_reservation_uncertain"
        and last.get("charge_pico", 0) > 0
        and not any(last.get(field) for field in ("not_sent", "finish", "response_sha256"))
    )


def pending_scope_receipt(result: dict) -> bool:
    return bool(
        result.get("execution_status") in {"FAILED", "INTERRUPTED"}
        and not result.get("packages")
        and (result.get("budget") or {}).get("uncertain_reservation_usd", 0) > 0
        and any(
            row.get("phase") in {"intake", "intake-compact"}
            and row.get("charge_basis") == "full_reservation_uncertain"
            for row in result.get("ledger", [])
        )
    )


def interrupted_source_review(result: dict) -> bool:
    interrupted = result.get("execution_status") in {"FAILED", "INTERRUPTED"}
    if not interrupted or result.get("intake_source_review"):
        return False
    ledger = result.get("ledger", [])
    if ledger:
        return all(row.get("phase", "").startswith("intake-source-") for row in ledger)
    return bool(result.get("source_charge_check"))


def interrupted_sql_status(result: dict) -> str:
    if repair_notice(result):
        return "Correction on hold. Your saved draft is available below for review."
    if "EXTERNAL_INPUT_NOT_IN_CONTRACT:" in str(result.get("stop_reason") or ""):
        return ("The draft refers to an input outside the confirmed scope or a different "
                "version of that input. Check the study list and saved requirements.")
    return "The SQL draft is saved. Its validation or review was interrupted."


def current_revision_status(record: dict, validation: dict | None) -> str:
    version = record["revision"] + 1
    if validation is None:
        check = "No matching BigQuery dry run is saved."
    elif validation["status"] == "PASS":
        check = "BigQuery dry run passed."
    else:
        check = "The BigQuery dry run needs attention."
    return f"V{version} is the current SQL draft. {check}"


def render_verification_tasks(summary: dict) -> None:
    notes = summary.get("implementation_notes", [])
    if not notes:
        return
    details = {item["text"]: item for item in summary.get("verification_tasks", [])}
    source_checks = {item["text"]: item for item in summary.get("reader_checks", [])}
    labels = {"source": "Source check", "input": "Study input", "access": "Release permission"}
    with ui.expansion(f"Checks for the SQL team · {len(notes)}").classes("w-full"):
        ui.label(
            "These checks travel with the scope. You can confirm the study while they "
            "are pending. Confirmation does not authorize a data release."
        ).classes("c360-detail-note")
        for note in notes:
            if task := details.get(note):
                ui.label(
                    f"{labels[task['kind']]} · {SCOPE_LABELS[task['scope_field']]}"
                ).classes("font-medium")
            elif check := source_checks.get(note):
                ui.label(labels[check["kind"]]).classes("font-medium")
            ui.label(note).classes("whitespace-pre-wrap")


def render(*, run_id: str | None = None) -> None:
    model: dict = {
        "busy": False,
        "intake": None,
        "result": None,
        "view": None,
        "audience": "Researcher",
        "remaining": None,
        "restoring": False,
    }
    with ui.column().classes("c360"):
        with ui.row().classes("c360-top"):
            with ui.row().classes("items-center gap-2"):
                ui.label("Case 360").classes("c360-brand")
                ui.label("BETA").classes("c360-beta")
            with ui.row().classes("c360-links"):
                ui.link("History and clean data", "/case360/history")
                ui.link("Beta settings", "/case360/settings")
        ui.label("What data do you need?").classes("c360-heading")
        ui.label(
            "Describe the study and add documents or meeting notes. The AI will read them, "
            "ask for clarification, and propose the scope before building SQL."
        ).classes("c360-subtitle")
        ui.label("Describe  →  Clarify  →  Confirm scope  →  Review SQL").classes(
            "c360-detail-note"
        )
        with ui.element("div").classes("c360-grid"):
            with ui.column().classes("c360-main"):
                with ui.column().classes("c360-card"):
                    request = (
                        ui.textarea(
                            "Your request",
                            placeholder="Describe the population, "
                            "data and conditions you already know.",
                        )
                        .props("outlined autogrow maxlength=20000")
                        .classes("w-full")
                    )
                    save_status = ui.label(
                        "Your original request and each revision stay in local history."
                    ).classes("c360-detail-note")
                    source_actions = ui.row().classes("items-start gap-3")
                    attachments = ui.column().classes("w-full gap-3")
                    actions = ui.row().classes("c360-actions")
                questions = ui.column().classes("w-full gap-3")
                decisions = ui.column().classes("w-full gap-3")
                scope = ui.column().classes("w-full gap-3")
                recovery = ui.column().classes("w-full gap-3")
                scope_notice = ui.column().classes("w-full gap-1")
                output = ui.column().classes("c360-output")
            with ui.column().classes("c360-side"):
                with ui.column().classes("c360-card"):
                    ui.label("REQUEST STATUS").classes("c360-eyebrow")
                    status = ui.label("Ready when you are.").props("role=status aria-live=polite")
                    budget = ui.label("").classes("c360-budget")
                    ui.label(
                        "SQL is drafted and checked with dry runs. It is not executed."
                    ).classes("c360-detail-note")
                activity = ui.column().classes("w-full")
                with ui.column().classes("c360-card"):
                    ui.label("SOURCES & EVIDENCE").classes("c360-eyebrow")
                    evidence = ui.column().classes("w-full")

    def controller() -> IntakeSession:
        if model["intake"] is None:
            model["intake"] = IntakeSession(
                session.client(), lambda value: active_request(value, save=True)
            )
        return model["intake"]

    def failure(error: Exception) -> None:
        status.text = intake_failure_message(error)
        save_status.text = "Check the message above. Your previously saved work is preserved."

    def saved_review_only() -> bool:
        view = model["view"] or {}
        result = model["result"] or {}
        return bool(pending_draft_receipt(result, view)
                    or view.get("pending_review_receipt") or pending_review_receipt(result)
                    or (view.get("execution_status") == "INTERRUPTED" and view.get("confirmed")
                        and result.get("packages") and not result.get("review_membership_pending")
                        and not controller().state.get("review_scope_handoff")))

    def busy(value: bool) -> None:
        model["busy"] = value
        frozen = bool(model["view"] and model["view"].get("phase") == "PREPARED")
        read_only = saved_review_only()
        source_actions.set_visibility(not read_only)
        analyze.set_visibility(not read_only)
        for control in [request, upload, notes_button]:
            control.set_enabled(not value and not frozen and not read_only)
        new.set_enabled(not value)
        analyze.set_enabled(
            not value and not read_only and not pending_scope_receipt(model["result"] or {})
        )
        for panel in [attachments, questions, decisions, scope, recovery]:
            readonly_summary = (
                frozen and model["view"].get("confirmed")
                and panel in (attachments, questions, scope)
            )
            if value or (frozen and not readonly_summary):
                panel.props("inert")
            else:
                panel.props(remove="inert")
        stop_button.set_visibility(value)

    async def mutate(
        action: str, value: dict | Callable[[dict], dict | None], refresh=True
    ) -> bool:
        if model["busy"]:
            return False
        try:
            await controller().update(action, value, request.value or "")
            save_status.text = "Saved locally."
            if refresh:
                redraw()
            return True
        except ERRORS as error:
            failure(error)
            return False

    async def save_request() -> bool:
        if model["restoring"] or model["busy"]:
            return False
        if not model["intake"] and not (request.value or "").strip():
            return False
        if controller().state.get("original_text") != (request.value or ""):
            return await mutate("text", {"text": request.value or ""}, refresh=False)
        return True

    async def attach(event) -> None:
        if model["busy"]:
            return
        busy(True)
        try:
            data = event.content.read(20 * 1024 * 1024 + 1)
            kind = (
                "image"
                if Path(event.name).suffix.lower() in {".png", ".jpg", ".jpeg"}
                else "document"
            )
            await controller().upload(event.name, data, text=request.value or "", kind=kind)
            latest = controller().state.get("sources", [])[-1:]
            status.text = (
                "Study list saved locally. The agent will see the column names and types. "
                "Select Analyze request to review the scope."
                if latest and latest[0].get("local_study_list")
                else "Attachment saved. Select Analyze request for the AI to review it."
            )
            redraw()
        except ERRORS as error:
            failure(error)
        finally:
            busy(False)

    def meeting_notes() -> None:
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-3xl"):
            ui.label("Add meeting notes").classes("text-lg font-semibold")
            title = ui.input("Meeting title", value="Researcher intake").classes("w-full")
            date = ui.input("Meeting date (optional)").props("type=date")
            reference = ui.input("Source link (optional; content is not fetched)").classes("w-full")
            notes = (
                ui.textarea(
                    "Meeting notes",
                    placeholder="Paste the decisions, questions and "
                    "discussion. The agent will propose changes for you to review.",
                )
                .props("outlined autogrow maxlength=60000")
                .classes("w-full")
            )

            async def save() -> None:
                if model["busy"]:
                    return
                if not (notes.value or "").strip():
                    ui.notify("Paste the meeting notes first.")
                    return
                busy(True)
                try:
                    name = (title.value or "Meeting notes").replace("/", "-").replace("\\", "-")[
                        :150
                    ] + ".md"
                    await controller().upload(
                        name,
                        notes.value.encode(),
                        text=request.value or "",
                        kind="meeting",
                        date=date.value or "",
                        reference=reference.value or "",
                    )
                    dialog.close()
                    redraw()
                    status.text = (
                        "Meeting notes saved. Select Analyze request for the AI to read them "
                        "and propose scope decisions."
                    )
                except ERRORS as error:
                    failure(error)
                finally:
                    busy(False)

            ui.button("Save meeting notes", on_click=save)
            ui.button("Cancel", on_click=dialog.close).props("flat")
        dialog.open()

    async def preview(source: dict, readonly: bool = False) -> None:
        try:
            c = controller()
            page = {"offset": 0, "next": 0}
            with ui.dialog() as dialog, ui.card().classes("w-full max-w-4xl"):
                ui.label(source["name"]).classes("text-lg font-semibold")
                for warning in source.get("warnings", []):
                    ui.label(warning).classes("text-amber-800")
                if source["extension"] in {"png", "jpg", "jpeg"}:
                    raw = await c.original(source)
                    mime = "image/png" if source["extension"] == "png" else "image/jpeg"
                    ui.image(f"data:{mime};base64," + base64.b64encode(raw).decode()).classes(
                        "max-h-80 object-contain"
                    )
                extracted = ui.label("").classes("whitespace-pre-wrap text-sm w-full")
                position = ui.label("").classes("text-xs")

                async def load_page(offset: int) -> None:
                    result = await c.client.request(
                        "intake_source_read",
                        {
                            "source_id": source["id"],
                            "offset": offset,
                            "original": False,
                        },
                        run_id=c.run_id,
                    )
                    page.update(offset=offset, next=result["next_offset"])
                    extracted.text = result["text"] or "No text was extracted."
                    position.text = (
                        f"Characters {offset}–{result['next_offset']} "
                        f"of {result['total_characters']}"
                    )

                with ui.row():
                    ui.button(
                        "Previous text page",
                        on_click=lambda: load_page(max(0, page["offset"] - 12000)),
                    ).props("flat")
                    ui.button("Next text page", on_click=lambda: load_page(page["next"])).props(
                        "flat"
                    )
                if not readonly:
                    transcript = ui.textarea(
                        "Corrected transcription (optional; replaces extracted text)",
                        value=source.get("transcription", ""),
                    ).props("outlined autogrow maxlength=60000").classes("w-full")
                    ui.label(
                        "The AI reviews this source during analysis. You can optionally correct "
                        "the extracted text or exclude the source. Originals remain saved."
                    ).classes("text-sm")
                elif source.get("transcription"):
                    ui.label("Confirmed transcription").classes("font-medium")
                    ui.label(source["transcription"]).classes("whitespace-pre-wrap")

                async def reviewed(disposition: str) -> None:
                    if await mutate(
                        "source_review",
                        {
                            "source_id": source["id"],
                            "disposition": disposition,
                            "transcription": transcript.value or "",
                        },
                    ):
                        dialog.close()

                async def download() -> None:
                    ui.download(await c.original(source), source["name"])

                with ui.row():
                    if not readonly:
                        ui.button("Save text and include", on_click=lambda: reviewed("reviewed"))
                        ui.button(
                            "Exclude from analysis", on_click=lambda: reviewed("excluded")
                        ).props("flat")
                    ui.button("Download original", on_click=download).props("flat")
                    ui.button("Close", on_click=dialog.close).props("flat")
                await load_page(0)
            dialog.open()
        except ERRORS as error:
            failure(error)

    def edit_question(question: dict | None = None) -> None:
        import uuid

        q = question or {"id": "analyst-" + uuid.uuid4().hex, "blocking": True}
        with ui.dialog() as dialog, ui.card().classes("w-full max-w-2xl"):
            ui.label("Edit question" if question else "Add a case-specific question").classes(
                "text-lg"
            )
            researcher = (
                ui.textarea("Researcher wording", value=q.get("researcher_text", ""))
                .props("outlined autogrow maxlength=2000")
                .classes("w-full")
            )
            analyst = (
                ui.textarea("Analyst details", value=q.get("analyst_text", ""))
                .props("outlined autogrow maxlength=2000")
                .classes("w-full")
            )
            blocking = ui.checkbox(
                "This decision is required before SQL", value=q.get("blocking", True)
            )

            async def save() -> None:
                if await mutate(
                    "question",
                    {
                        "id": q["id"],
                        "researcher_text": researcher.value or "",
                        "analyst_text": analyst.value or researcher.value or "",
                        "blocking": blocking.value,
                    },
                ):
                    dialog.close()

            ui.button("Save question", on_click=save)
            ui.button("Cancel", on_click=dialog.close).props("flat")
        dialog.open()

    def redraw() -> None:
        state = controller().state
        ready = bool(model["view"] and model["view"].get("phase") == "PREPARED"
                     and model["view"].get("confirmed") and state.get("confirmed"))
        read_only = saved_review_only()
        for panel in (attachments, questions, decisions, scope):
            panel.clear()
        with attachments:
            for source in state.get("sources", []):
                with ui.row().classes("w-full items-center justify-between border rounded-lg p-3"):
                    with ui.column().classes("gap-1"):
                        ui.label(source["name"]).classes("font-medium")
                        source_status = (
                            "Excluded from analysis"
                            if source["disposition"] == "excluded"
                            else (
                                "Study list · rows stay local · only column details "
                                "and row count go to the agent"
                            )
                            if source.get("local_study_list")
                            else "No readable text — add a transcription or readable copy"
                            if not source.get("transcription") and not source.get("segments")
                            else "Included in confirmed scope"
                            if ready or (read_only and state.get("confirmed"))
                            else "Included in analysis"
                            if state.get("analysis") and not state.get("analysis_stale")
                            else "Included · AI will review"
                        )
                        ui.label(f"{source['kind'].title()} · {source_status}").classes("text-xs")
                        if source.get("warnings") and source["disposition"] != "excluded":
                            ui.label(
                                "Extraction has limitations. View source for details."
                            ).classes("text-xs text-amber-800")
                    ui.button(
                        "View source",
                        on_click=lambda s=source: preview(s, readonly=ready or read_only),
                    ).props("flat no-caps")
        if ready or read_only:
            heading = (
                "Confirmed research scope" if state.get("confirmed") else "Saved research scope"
            )
            with scope, ui.expansion(heading).classes("c360-card w-full"):
                summary = state.get("summary") or {}
                for key, label in SCOPE_LABELS.items():
                    ui.label(label).classes("font-medium")
                    ui.label(summary.get("fields", {}).get(key, "")).classes("whitespace-pre-wrap")
                render_verification_tasks(summary)
            previous = {}
            for key in (
                "clarification_prior_answers", "clarification_source_answers",
                "membership_answer_history", "questions",
            ):
                for q in state.get(key, []):
                    previous[q["id"]] = q
            answers = [
                q for q in previous.values()
                if q.get("answer") and q.get("status") in ("answered", "not_applicable")
            ]
            if answers:
                with questions, ui.expansion(
                    f"Saved answers · {len(answers)}"
                ).classes("c360-card w-full"):
                    for number, q in enumerate(answers, 1):
                        title = researcher_text(q, fallback=f"Saved response {number}")
                        ui.label(title).classes("font-medium")
                        ui.label(q["answer"]).classes("whitespace-pre-wrap")
            if ready:
                analyze.text = "Start SQL author"
            busy(model["busy"])
            return
        form = controller()
        cards = {}
        fields = {}
        required_note = None
        assumptions = None
        coverage = state.get("reader_coverage")
        coverage_button = None
        shown = dict((state.get("summary") or {}).get("fields", {}))
        shown_notes = list((state.get("summary") or {}).get("assumptions", []))

        def reflect_answers() -> None:
            # Keep the cursor and any draft edits while showing the saved form.
            if form is not controller():
                return
            if coverage_button is not None:
                changed = coverage != form.state.get("reader_coverage")
                coverage_button.set_visibility(not changed)
                reload_notes.set_visibility(changed)
            active = form.answerable()
            for key, (card, control, badge) in cards.items():
                saved = active.get(key)
                control.set_enabled(saved is not None)
                if saved is None:
                    card.props("inert")
                    badge.text = "No longer requested after your other answers."
                else:
                    card.props(remove="inert")
                    badge.text = saved["status"].replace("_", " ").title()
            pending = [
                q for q in form.state.get("questions", []) if q["status"] == "pending"
            ]
            if cards:
                title.text = "Clarification questions" if pending else "Saved clarification answers"
                outstanding = sum(bool(q.get("blocking")) for q in pending)
                guidance.text = (
                    "Answer the remaining required decisions to confirm the scope."
                    if outstanding else ""
                )
                if required_note is not None:
                    required_note.text = (
                        f"Required questions still open · {outstanding}. "
                        "Answer them above before confirming the scope." if outstanding else ""
                    )
                updated.set_visibility(any(q["id"] not in cards for q in pending))
            saved_summary = form.state.get("summary") or {}
            latest = saved_summary.get("fields", {})
            for key, field in fields.items():
                if (field.value or "") == shown.get(key, ""):
                    field.value = latest.get(key, "")
                shown[key] = latest.get(key, "")
            if assumptions is not None:
                notes = saved_summary.get("assumptions", [])
                if (assumptions.value or "") == "\n".join(shown_notes):
                    assumptions.value = "\n".join(notes)
                shown_notes[:] = notes

        with questions:
            historical = {
                q["id"]: q for q in state.get("membership_answer_history", [])
                if q.get("answer") and q.get("status") in ("answered", "not_applicable")
                and all(current["id"] != q["id"] for current in state.get("questions", []))
            }
            if historical:
                with ui.expansion(f"Previously answered · {len(historical)}").classes(
                    "c360-card w-full"
                ):
                    for q in historical.values():
                        ui.label(researcher_text(q, fallback="Saved question"))
                        ui.label(q["answer"])
            if state.get("source_mapping_checks"):
                with ui.expansion("Identifier checks for the SQL team").classes("c360-card w-full"):
                    for check in state["source_mapping_checks"]:
                        ui.label(check)
            if state.get("questions"):
                with ui.column().classes("c360-card"):
                    needs_answer = any(q.get("status") == "pending" for q in state["questions"])
                    title = ui.label().classes("c360-card-title")
                    guidance = ui.label()
                    if state.get("scope_recovery") and not state.get("analysis_stale"):
                        next_action = (
                            "Answer the open questions and review the scope below." if needs_answer
                            else "Your answers are saved. Review the scope below."
                        )
                        ui.label(
                            "Your completed questions and scope were recovered "
                            "from the saved response. The document review was reused. "
                            + next_action
                        ).classes("text-sm text-blue-800")
                    elif state.get("suggestion_recovery") and not state.get("analysis_stale"):
                        ui.label(
                            "Suggestions recovered from the interrupted response. "
                            "Your previous scope and document review are preserved. "
                            "Choose or edit your answers below."
                        ).classes("c360-detail-note")

                    def audience(event) -> None:
                        model["audience"] = event.value
                        redraw()

                    ui.toggle(
                        ["Researcher", "Analyst"], value=model["audience"], on_change=audience
                    )
                    for q in state["questions"]:
                        with ui.column().classes("c360-question") as card:
                            ui.label(
                                researcher_text(q)
                                if model["audience"] == "Researcher"
                                else q["analyst_text"]
                            ).classes("font-medium")
                            ui.label(
                                "Required decision" if q.get("blocking") else "Optional detail"
                            ).classes("text-xs")
                            answer_status = ui.label(
                                q.get("status", "pending").replace("_", " ").title()
                            ).classes("text-xs")
                            advice_panel = ui.column().classes("w-full gap-2")

                            async def answer(event, question=q) -> None:
                                if form is not controller():
                                    return
                                value = event.value or ""
                                if await mutate(
                                    "answer",
                                    {
                                        "question_id": question["id"],
                                        "text": value,
                                        "status": "answered" if value.strip() else "pending",
                                    },
                                    refresh=False,
                                ):
                                    reflect_answers()

                            field = (
                                ui.textarea(
                                    "Your answer", value=q.get("answer", ""), on_change=answer
                                )
                                .props("outlined autogrow maxlength=900 debounce=500")
                                .classes("w-full")
                            )

                            cards[q["id"]] = card, field, answer_status
                            with advice_panel:
                                if state.get("analysis_stale"):
                                    ui.label(
                                        "Update scope analysis to get suggestions for your changes."
                                    ).classes("c360-detail-note")
                                elif "suggestions" not in q:
                                    ui.label(
                                        "Update scope analysis to get informed answer suggestions."
                                    ).classes("c360-detail-note")
                                elif not question_suggestions(q):
                                    ui.label(
                                        q.get("suggestion_unavailable_reason")
                                        or "Not enough source support to suggest an answer."
                                    ).classes("c360-detail-note")
                                else:
                                    for suggestion in question_suggestions(q):
                                        with ui.column().classes(
                                            "w-full rounded-lg border bg-blue-50 p-3 gap-2"
                                        ):
                                            label = (
                                                "Recommended answer"
                                                if suggestion.get("recommended")
                                                else "Alternative answer"
                                            )
                                            ui.label(label).classes("font-medium text-blue-900")
                                            ui.label(suggestion["answer"]).classes("text-sm")
                                            ui.label(
                                                "AI inference — requires your decision"
                                                if suggestion["basis"] == "inference"
                                                else "Source-based suggestion — confirm it applies"
                                            ).classes("text-xs text-blue-900")
                                            rationale = (
                                                suggestion.get("analyst_rationale")
                                                if model["audience"] == "Analyst"
                                                else suggestion["rationale"]
                                            )
                                            ui.label(rationale or suggestion["rationale"]).classes(
                                                "text-sm"
                                            )
                                            with ui.expansion("Supporting evidence").classes(
                                                "w-full"
                                            ):
                                                for ref in suggestion.get("source_refs", []):
                                                    name = next(
                                                        (
                                                            s["name"] for s in state["sources"]
                                                            if s["id"] == ref["source_id"]
                                                        ),
                                                        "Your request",
                                                    )
                                                    ui.label(
                                                        f"{name} · {ref['locator']}"
                                                    ).classes("text-xs font-medium")
                                                    ui.label(ref["quote"]).classes(
                                                        "text-sm whitespace-pre-wrap"
                                                    )

                                            def use_suggestion(
                                                text=suggestion["answer"], answer_field=field
                                            ) -> None:
                                                if model["busy"]:
                                                    return
                                                if controller().state.get("analysis_stale"):
                                                    status.text = (
                                                        "Your inputs changed. "
                                                        "Update scope analysis before "
                                                        "using a suggestion."
                                                    )
                                                    return
                                                answer_field.value = text

                                            ui.button(
                                                "Use this answer", on_click=use_suggestion
                                            ).props("outline no-caps")
                                    ui.label(
                                        "Choose a suggestion or write your own answer below. "
                                        "You can edit any suggested answer."
                                    ).classes("c360-detail-note")

                            async def not_applicable(question=q, answer_field=field) -> None:
                                await mutate(
                                    "answer",
                                    {
                                        "question_id": question["id"],
                                        "text": answer_field.value or "",
                                        "status": "not_applicable",
                                    },
                                )

                            async def keep_pending(question=q, answer_field=field) -> None:
                                await mutate(
                                    "answer",
                                    {
                                        "question_id": question["id"],
                                        "text": answer_field.value or "",
                                        "status": "pending",
                                    },
                                )

                            with ui.row():
                                ui.button(
                                    "Edit wording",
                                    on_click=lambda question=q: edit_question(question),
                                ).props("flat no-caps")
                                ui.button(
                                    "Not applicable (explain above)", on_click=not_applicable
                                ).props("flat no-caps")
                                ui.button("Keep pending", on_click=keep_pending).props(
                                    "flat no-caps"
                                )
                    async def show_updated() -> None:
                        if not fields or await save_scope():
                            redraw()

                    updated = ui.button("Review new questions", on_click=show_updated)
                    updated.set_visibility(False)
                    ui.button(
                        "Export researcher questions",
                        on_click=lambda: ui.download(
                            researcher_export(controller().state).encode(),
                            "researcher-questions.md",
                        ),
                    ).props("flat no-caps")
            ui.button("Add a question", on_click=lambda: edit_question()).props("flat no-caps")
            if coverage and not state.get("analysis_stale"):
                notes = state["reader_review"]["notes"]
                pending_review = coverage["pending"]
                with ui.column().classes("c360-card w-full"):
                    ui.label(
                        "Analyst check needed" if pending_review else "Analyst check saved"
                    ).classes("font-medium")
                    with ui.expansion(f"Source notes for the analyst · {len(notes)}").classes(
                        "w-full"
                    ):
                        ui.label(
                            "Compare these early notes with the questions and scope. "
                            "Use Add a question for any missing decision. Confirming coverage "
                            "leaves the answers and all open decisions unchanged."
                        ).classes("c360-detail-note")
                        for note in notes:
                            ui.label(note["text"]).classes("whitespace-pre-wrap")

                        async def review_coverage() -> None:
                            if form is not controller() or (fields and not await save_scope()):
                                return
                            if form is not controller():
                                return
                            if coverage != form.state.get("reader_coverage"):
                                redraw()
                                return
                            await mutate(
                                "scope",
                                {"reader_coverage": coverage["sha256"], "covered": pending_review},
                            )

                        coverage_button = ui.button(
                            "All topics are covered" if pending_review else "Reopen analyst check",
                            on_click=review_coverage,
                        ).props("outline no-caps")
                        reload_notes = ui.button(
                            "Review updated topics", on_click=review_coverage
                        ).props("outline no-caps")
        with decisions:
            if state.get("decisions"):
                ui.label("Proposed decisions from your sources").classes("text-lg font-semibold")
                ui.label(
                    "Review the source quote. Proposed decisions require your acceptance."
                ).classes("c360-detail-note")
            for decision in state.get("decisions", []):
                with ui.column().classes("c360-card"):
                    ui.label(decision["kind"].title() + " · " + decision["status"]).classes(
                        "c360-eyebrow"
                    )
                    ui.label(decision["quote"]).classes("text-sm whitespace-pre-wrap")
                    source_name = next(
                        (s["name"] for s in state["sources"] if s["id"] == decision["source_id"]),
                        decision["source_id"],
                    )
                    ui.label(f"{source_name} · {decision['locator']}").classes("text-xs")
                    proposed = (
                        ui.textarea(
                            "Proposed scope decision",
                            value=decision.get("accepted_text", decision["text"]),
                        )
                        .props("outlined autogrow maxlength=1800")
                        .classes("w-full")
                    )

                    async def choose(status_value: str, d=decision, field=proposed) -> None:
                        await mutate(
                            "decision",
                            {"id": d["id"], "status": status_value, "text": field.value or ""},
                        )

                    with ui.row():
                        ui.button(
                            "Accept decision", on_click=lambda callback=choose: callback("accepted")
                        )
                        ui.button(
                            "Reject proposal", on_click=lambda callback=choose: callback("rejected")
                        ).props("flat")
        with scope:
            summary = state.get("summary")
            if summary:
                with ui.column().classes("c360-card"):
                    ui.label("Confirm the research scope").classes("c360-card-title")
                    if state.get("unbound_roster_rule"):
                        ui.label("Study list needed for verification").classes(
                            "font-medium text-amber-900"
                        )
                        ui.label(state["unbound_roster_rule"]).classes("c360-detail-note")
                        ui.label(
                            "Use Attach files to add the study CSV with its matching "
                            "identifiers and dates. Without it the author can plan a "
                            "parameter, but cannot verify the roster or its links. "
                            "Keep the original responses when reviewing the updated scope."
                        ).classes("text-amber-800")
                    required_note = ui.label().classes("text-amber-800")
                    render_verification_tasks(summary)
                    ui.label(
                        f"Date reference: {state['reference_date']}. "
                        "Check the interval and boundaries below."
                    ).classes("c360-detail-note")
                    fields = {
                        key: ui.textarea(label, value=summary["fields"].get(key, ""))
                        .props("outlined autogrow")
                        .classes("w-full")
                        for key, label in SCOPE_LABELS.items()
                    }
                    if summary.get("assumptions"):
                        assumptions = ui.textarea(
                            "Open decisions · Update the scope above and remove each resolved item",
                            value="\n".join(summary["assumptions"]),
                        ).props("outlined autogrow").classes("w-full")
                    for ref in summary.get("source_refs", []):
                        ui.label(f"{ref['source_id']} · {ref['locator']}: {ref['quote']}").classes(
                            "text-xs"
                        )

                    def scope_changes(latest: dict) -> dict | None:
                        # The bridge takes a complete snapshot. Overlay only edits made
                        # here, under the same lock that checks the saved revision.
                        current = latest.get("summary") or {}
                        saved = current.get("fields", {})
                        values = {k: f.value or "" for k, f in fields.items()}
                        for key in values:
                            if values[key] == shown.get(key, ""):
                                values[key] = saved.get(key, "")
                        saved_notes = current.get("assumptions", [])
                        note_text = (assumptions.value or "") if assumptions is not None else ""
                        next_notes = (
                            saved_notes
                            if assumptions is None or note_text == "\n".join(shown_notes)
                            else [line.strip() for line in note_text.splitlines() if line.strip()]
                        )
                        if values == saved and next_notes == saved_notes:
                            return None
                        return {"fields": values, "assumptions": next_notes}

                    async def save_scope() -> bool:
                        if form is not controller() or model["busy"]:
                            return False
                        if not await mutate("scope", scope_changes, refresh=False):
                            return False
                        if form is not controller():
                            return False
                        current = form.state.get("summary") or {}
                        shown.update(current.get("fields", {}))
                        if assumptions is not None:
                            shown_notes[:] = current.get("assumptions", [])
                        return True

                    async def build() -> None:
                        if await save_scope():
                            await launch("build")

                    async def confirm_only() -> None:
                        if await save_scope():
                            await launch("build", confirm_only=True)

                    local_confirmation = "local_scope_confirmation" in getattr(
                        controller().client, "capabilities", ()
                    )
                    if local_confirmation and summary.get("assumptions"):
                        with ui.expansion("Keep checks for SQL verification").classes("w-full"):
                            ui.label(
                                "Select checks that can wait until SQL review because they "
                                "do not change who belongs in this cohort."
                            )
                            followups = [
                                (note, ui.checkbox(note)) for note in summary["assumptions"]
                            ]

                            async def defer_selected() -> None:
                                notes = [note for note, box in followups if box.value]
                                if notes and await save_scope():
                                    await mutate("scope", {"defer_notes": notes})

                            ui.button("Keep selected checks for SQL", on_click=defer_selected)

                    for field in [*fields.values(), assumptions]:
                        if field is None:
                            continue
                        field.props("debounce=500")
                        field.on_value_change(save_scope)

                    plan = (model["result"] or {}).get("requirement_plan")
                    if plan:
                        with ui.expansion("Analyst details: candidate tables and mappings").classes(
                            "w-full"
                        ):
                            ui.label("Candidates require verification during SQL analysis.")
                            render_json(plan, "scope-candidate-mappings.json")

                    with ui.row():
                        ui.button("Save scope edits", on_click=save_scope).props("flat no-caps")
                        if local_confirmation:
                            ui.button("Confirm scope only", on_click=confirm_only).props(
                                "outline no-caps"
                            )
                        ui.button("Confirm summary and build SQL", on_click=build).props(
                            "unelevated no-caps"
                        )
                    if state.get("analysis_stale"):
                        ui.label(
                            "Sources or request text changed. Analyze again to update the summary."
                        ).classes("text-amber-800")
        reflect_answers()
        analyze.text = (
            "Retry and continue"
            if model["view"] and model["view"].get("phase") == "PREPARED"
            else "Continue reading sources"
            if interrupted_source_review(model["result"] or {})
            else "Update scope analysis"
            if state.get("analysis")
            else "Analyze request"
        )
        result = model["result"] or {}
        analysis = state.get("analysis") or {}
        scope_notice.clear()
        if result.get("packages") and state["revision"] > analysis.get(
            "intake_revision", state["revision"]
        ):
            # A decision saved during review also advances the intake revision.
            # Keep its bridge-verified handoff and prior draft together. Arbitrary
            # edits must not inherit the previous scope's review actions.
            with scope_notice:
                ui.label(
                    "The scope has changed. This SQL belongs to the earlier scope. "
                    "Review the changes before building a new version."
                ).classes("text-amber-900 font-medium")
            if state.get("analysis_stale") or not state.get("review_scope_handoff"):
                from .case360_sql_revisions import render_saved_drafts

                output.clear()
                with output:
                    render_saved_drafts(result, [])
        busy(model["busy"])

    async def inspect(view: dict, *, active_build: bool = False) -> None:
        c = controller()
        model["view"] = view
        if view["execution_status"] in {"STARTING", "RUNNING", "CANCEL_REQUESTED"}:
            recovery.clear()
            scope_notice.clear()
            output.clear()
            with output:
                ui.label(
                    "Analysis in progress. Saved SQL and completed work remain in history."
                ).classes("c360-detail-note")
        visible_draft = None
        draft = None
        unreadable = None
        while view["execution_status"] in {"STARTING", "RUNNING", "CANCEL_REQUESTED"}:
            reference = view.get("first_draft_artifact") or view.get("artifact")
            if (view.get("draft_available") and reference
                    and reference["sha256"] not in (visible_draft, unreadable)):
                try:
                    candidate = await c.client.artifact(c.run_id, reference)
                except ERRORS:
                    unreadable = reference["sha256"]
                else:
                    if candidate.get("packages"):
                        output.clear()
                        with output:
                            render_first_draft(candidate)
                        draft = candidate
                        visible_draft = reference["sha256"]
            progress = view.get("progress", [])
            status.text = progress_text(progress[-1]) if progress else "Starting analysis…"
            activity.clear()
            with activity:
                ui.label("AGENT ACTIVITY").classes("c360-eyebrow")
                for item in progress[-4:]:
                    ui.label(progress_text(item)).classes("c360-activity-item")
            await asyncio.sleep(0.7)
            view = await c.client.request("get_run", run_id=c.run_id)
        model["view"] = view
        latest_review = next((item for item in reversed(view.get("progress", []))
                              if item.get("kind") == "review_progress"), None)
        if latest_review:
            activity.clear()
            with activity:
                ui.label("Last saved review step · " + progress_text(latest_review))
        if view.get("phase") == "PREPARED" and view.get("confirmed") and c.state.get("confirmed"):
            model["result"] = None
            output.clear()
            recovery.clear()
            redraw()
            status.text = "Scope confirmed and ready for the SQL author."
            return
        if view.get("draft_unverified") and not view.get("artifact"):
            status.text = "Could not verify the saved draft. Reopen this request to retry."
            return
        result = await c.client.artifact(c.run_id, view["artifact"])
        model["result"] = result
        # A preview is read-only. Only the report can enable decisions,
        # repairs, exports and further authoring.
        separate = view.get("first_draft_artifact") if not result.get("packages") else None
        preview = None
        preview_error = view.get("draft_unverified")
        if separate:
            try:
                preview = (draft if visible_draft == separate["sha256"]
                           else await c.client.artifact(c.run_id, separate))
            except ERRORS:
                preview_error = True
            if preview and preview.get("packages"):
                output.clear()
                with output:
                    render_first_draft(preview)
        # The bound result is already verified. Keep a read-only copy on screen
        # while the intake, checkpoint, budget and optional reviews are read.
        if result.get("packages"):
            from .case360_sql_revisions import render_saved_drafts

            output.clear()
            with output:
                ui.label("Saved draft · Review status pending").classes("cf-h2")
                render_saved_drafts(result, [])
        await c.load(c.run_id)
        model["restoring"] = True
        request.value = c.state["original_text"]
        model["restoring"] = False
        measured = result.get("budget")
        if measured:
            model["remaining"] = measured["remaining_usd"]
            spent = measured["charged_or_reserved_usd"] + result.get("conversation", {}).get(
                "spent_before_usd", 0
            )
            budget.text = (
                f"${spent:.2f} USD used or reserved · ${measured['remaining_usd']:.2f} remaining."
            )
        evidence.clear()
        with evidence:
            render_sources(result)
        recovery.clear()
        interrupted = result.get("execution_status") in {"FAILED", "INTERRUPTED"}
        progress = view.get("study_progress") or {}
        local_proof = {}
        recovery_note = ""
        from .case360_patient_checks import render_saved_repair, saved_repair_candidate

        saved_repair = saved_repair_candidate(result, view) and (
            "saved_patient_repair" in getattr(c.client, "capabilities", ())
        )
        ledger = result.get("ledger") or []
        last = ledger[-1] if ledger else {}
        if saved_repair or (
            interrupted
            and result.get("packages")
            and (
                view.get("pending_review_receipt")
                or (verified_progress(progress) and progress.get("next") == "review")
                or pending_review_receipt(result)
                or (
                    str(last.get("phase", "")).startswith("review") and last.get("not_sent") is True
                )
            )
        ):
            # This probe reads the checkpoint and transport evidence locally. A
            # missing proof must not prevent rendering the existing SQL.
            saved_id = c.run_id
            try:
                local_proof = await c.client.request("prepare_resume", run_id=saved_id)
                if c.run_id != saved_id or model["view"] is not view:
                    return
                recovery_note = local_checkpoint_message(local_proof)
                key = None if saved_repair else review_restart_key(
                    local_proof, result, view, active_build=active_build
                )
                if key:
                    status.text = "Resuming the first unsent review step with your saved SQL…"
                    resumed = await c.client.request(
                        "resume_run",
                        {"checkpoint_sha256": key},
                        run_id=saved_id,
                        request_id=session.resume_request_id(local_proof),
                    )
                    # A second interruption needs fresh evidence and an explicit
                    # Continue. Never loop on expired credentials.
                    await inspect(resumed)
                    return
                if local_proof.get("resume_request_id") and local_proof.get("can_resume"):
                    recovery_note = CREDENTIAL_RETRY_MESSAGE
                elif local_proof.get("first_unsent_review") and local_proof.get("can_resume"):
                    recovery_note = (
                        "The first review request was never sent or charged. "
                        "Continue to review the existing SQL without drafting it again."
                    )
            except ERRORS:
                recovery_note = (
                    "Review paused. Your existing SQL is available below. "
                    "Check saved progress to continue."
                )
        index = view.get("sql_revisions_artifact")
        latest = None
        revision_notice = None
        if index:
            try:
                records = verified_revisions(await c.client.artifact(c.run_id, index),
                                             result, view["artifact"])
                if records:
                    latest = records[-1]
                    checks = view.get("sql_validations_artifact")
                    history = await c.client.artifact(c.run_id, checks) if checks else None
                    revision_notice = current_revision_status(
                        latest, matching_validation(latest, history))
            except (RuntimeError, OSError, ValueError, KeyError, TypeError):
                revision_notice = (
                    f"V{latest['revision'] + 1} is the current SQL draft. "
                    "Its saved dry run could not be verified." if latest else
                    "The current SQL version could not be verified. Open the saved versions below."
                )
        pending_draft = draft_receipt_message(result, view)
        draft_cut = interrupted and not pending_draft and not result.get("packages") and any(
            row.get("phase") == "generate" and row.get("billing_model") == "gemini-4-neon"
            and row.get("finish") in {"MAX_TOKENS", "CONTINUATION"}
            for row in result.get("ledger", [])
        )
        planning_cut = (
            interrupted and not result.get("packages")
            and (result.get("conversation") or {}).get("intake_review_required") is False
            and [row.get("phase") for row in result.get("ledger") or []]
            == ["intake", "intake-compact"]
        )
        if pending_draft:
            with recovery, ui.column().classes("c360-card"):
                ui.label("Check the last author request").classes("c360-card-title")
                ui.label(pending_draft)
                details = ui.label("").props("role=status aria-live=polite")
                ui.button(
                    "Check saved receipt",
                    on_click=lambda label=details: continue_review(receipt_label=label),
                ).props("outline no-caps")
        elif planning_cut:
            with recovery, ui.column().classes("c360-card"):
                ui.label("SQL preparation paused").classes("c360-card-title")
                ui.label("Your scope and answers are saved. The beta will verify the saved plan "
                         "and charges before continuing within your remaining budget.")
                ui.button("Continue SQL preparation", on_click=continue_review).props(
                    "unelevated no-caps")
        if draft_cut:
            with recovery, ui.column().classes("c360-card"):
                ui.label("SQL drafting was interrupted").classes("c360-card-title")
                ui.label("Your confirmed scope, answers and sources are saved. "
                         "The beta will check where the author stopped and continue within "
                         "your request budget.")
                ui.button("Continue drafting SQL", on_click=continue_review).props(
                    "unelevated no-caps")
        if saved_repair and not pending_draft:
            with recovery, ui.column().classes("c360-card"):
                render_saved_repair(
                    result, local_proof,
                    lambda: continue_review(repair_key=local_proof.get("checkpoint_sha256")),
                )
        if interrupted_source_review(result):
            with recovery, ui.column().classes("c360-card"):
                ui.label("Source reading was interrupted").classes("c360-card-title")
                ui.label("Your attachments and answers are saved. Choose Continue reading sources "
                         "to check the last response and its charge. An unconfirmed charge stays "
                         "reserved. The beta can resume a verified reading checkpoint.")
        def original_recovery() -> None:
            with ui.column().classes("c360-card"):
                ui.label("Original SQL draft (V1)" if revision_notice else
                         "Your SQL and completed checks are saved").classes("c360-card-title")
                reason = str(result.get("stop_reason") or "")
                if saved_stop_reason(reason) != reason:
                    ui.label(saved_stop_reason(reason)).props("role=status")
                ui.label(recovery_note or (
                    "Continue from verified saved progress within the remaining request budget. "
                    "The beta will reuse completed work and will not execute SQL."
                )).classes("c360-detail-note")
                ui.link("Open saved SQL and study decisions", "/case360/review")
                if local_proof.get("code") == "REVIEW_BUDGET_HOLD" and local_checkpoint_message(
                    local_proof
                ):
                    return
                ui.button("Continue the V1 review" if revision_notice else "Continue saved review",
                          on_click=continue_review).props(
                    "unelevated no-caps"
                )
        # The visible artifact can predate the active review attempt. Never
        # modify that artifact or combine spending from different authorizations.
        receipt = view.get("pending_review_receipt") or local_proof.get("pending_review_receipt")
        pending_review = bool(receipt) or pending_review_receipt(result)
        receipt_hold = bool(pending_draft or pending_review)
        show_study = verified_progress(progress) and not revision_notice
        if show_study:
            with recovery:
                study_card(
                    progress, local_proof,
                    continue_review if interrupted and progress.get("next") == "review" else None,
                    receipt=receipt_hold, result=result, run_id=c.run_id,
                )
        if pending_review:
            last = receipt or result["ledger"][-1]
            if receipt and not pending_review_receipt(result):
                budget.text = (
                    "A later review has a pending charge. "
                    "The remaining budget shown on the original draft is out of date."
                )
            step = str(last["phase"]).split("-part-")
            part = step[-1].split("-")[0] if len(step) == 2 else ""
            detail = f" at group {part}" if part.isdigit() else ""
            with recovery, ui.column().classes("c360-card"):
                ui.label(f"SQL review paused{detail}").classes("c360-card-title")
                ui.label(f"${last['charge_pico'] / 1e12:.2f} USD is reserved for this step. "
                         "Your SQL, answers and completed checks are saved. "
                         "Checking local receipts does not send a model request.")
                ui.link("Open saved SQL and study decisions", "/case360/review")
                details = (
                    ui.label(review_receipt_message(local_proof) if local_proof else "")
                    .props("role=status aria-live=polite")
                    .classes("c360-detail-note")
                )
                ui.button(
                    "Check saved receipt", on_click=lambda: continue_review(receipt_label=details)
                ).props("outline no-caps")
        can_resume_original = bool(result.get("packages")) and interrupted and not receipt_hold
        if can_resume_original and not revision_notice and not show_study:
            with recovery:
                original_recovery()

        def update_revision_status(record: dict, validation: dict | None) -> None:
            # The version panel loads asynchronously. Its local dry-run label can
            # update, but it must not replace a pending charge or a newer view.
            if (model["result"] is result and model["view"] is view
                    and not receipt_hold
                    and not view.get("pending_review_receipt")):
                status.text = current_revision_status(record, validation)

        output.clear()
        with output:
            if preview and preview.get("packages"):
                render_first_draft(preview)
            elif preview_error:
                ui.label("The saved draft could not be verified. Review the saved report below.")
            if (not receipt_hold and c.state.get("review_scope_handoff")
                    and view.get("phase") != "PREPARED"):
                ui.button("Build from the saved SQL and study decision",
                          on_click=lambda: launch("build")).props("unelevated no-caps")
            elif (not receipt_hold and latest and c.state.get("confirmed")
                  and view.get("phase") != "PREPARED"
                  and "rebuild_saved_sql" in getattr(c.client, "capabilities", ())):
                revision = latest["revision"]
                selection = {"revision": revision, "sha256": index["sha256"]}
                ui.button(
                    f"Prepare a new draft from V{revision + 1}",
                    on_click=lambda: launch("build", confirm_only=True, saved_sql=selection),
                ).props("unelevated no-caps")
            elif (not receipt_hold and not index and c.state.get("confirmed")
                  and view.get("confirmed") and view.get("phase") != "PREPARED"
                  and result.get("packages")
                  and (len(result["packages"]) == 1 or (
                      "rebuild_current_package" in getattr(c.client, "capabilities", ())
                      and result["packages"][-1].get("package", {}).get("cohort", {}).get("sql")))
                  and not result.get("review_membership_pending")
                  and "rebuild_original_sql" in getattr(c.client, "capabilities", ())):
                original = {"revision": 0, "sha256": view["artifact"]["sha256"]}
                ui.button(
                    "Prepare a new draft from V1" if len(result["packages"]) == 1
                    else "Prepare a new draft from the current SQL",
                    on_click=lambda: launch("build", confirm_only=True, saved_sql=original),
                ).props("unelevated no-caps")
            recovered = (
                result.get("execution_status") == "FAILED"
                and not result.get("packages") and not draft_cut and not pending_draft
                and (c.state.get("suggestion_recovery") or c.state.get("scope_recovery"))
                and not c.state.get("analysis_stale")
            )
            if recovered:
                with ui.expansion(
                    "Previous attempt details"
                    if c.state.get("scope_recovery") else "Interrupted attempt details"
                ).classes("w-full"):
                    render_result(result, c.run_id, view["artifact"])
            elif result.get("packages") or result.get("execution_status") == "FAILED":
                v1_actions = original_recovery if can_resume_original and revision_notice else None
                render_result(result, c.run_id, view["artifact"], v1_actions,
                              update_revision_status)
        redraw()
        status.text = (
            ERROR_TEXT["DRAFT_RECEIPT_PENDING"] if pending_draft
            else ERROR_TEXT["REVIEW_RECEIPT_PENDING"] if pending_review
            else "First SQL draft saved. Review is incomplete." if preview else revision_notice
        ) or (
            (("Questions and scope recovered. " if c.state.get("scope_recovery")
              else "Suggestions recovered. ")
             + "Answer the questions and confirm the scope to continue.")
            if recovered
            else
            "Review the study decision below to continue from your saved SQL."
            if result.get("review_membership_pending")
            else ERROR_TEXT["INTAKE_RECEIPT_PENDING"]
            if pending_scope_receipt(result)
            else "Drafting paused. Check the source details below. Your study answers are saved."
            if not result.get("packages") and pending_filter_sources(result)
            else "Review the questions, proposed decisions and scope summary."
            if result.get("scope_confirmation_required")
            else interrupted_sql_status(result)
            if result.get("packages") and interrupted
            else "Partial SQL draft saved. Check the unresolved criteria before use."
            if partial_requirements(result)
            else "Continue drafting from the saved response." if draft_cut
            else "Planning stopped before a SQL draft was created." if planning_cut
            else ERROR_TEXT["SOURCE_RECEIPT_PENDING"]
            if interrupted_source_review(result) and measured
            and measured.get("uncertain_reservation_usd", 0) > 0
            else "Continue reading sources to check saved progress."
            if interrupted_source_review(result)
            else "Analysis stopped. Saved sources and results remain available."
            if result.get("execution_status") == "FAILED"
            else "Review the saved result and any unresolved decisions."
            if result.get("execution_status")
            else "Request saved. Ready to analyze."
        )

    async def continue_review(
        *, receipt_label: ui.label | None = None, repair_key: str | None = None
    ) -> None:
        if model["busy"]:
            return
        busy(True)
        try:
            c = controller()
            check_only = receipt_label is not None
            checked_view = model["view"]
            if receipt_label is not None:
                receipt_label.text = "Checking this computer for the saved response…"
            status.text = "Verifying saved progress and remaining budget…"
            proof = await c.client.request("prepare_resume", run_id=c.run_id)
            if checked_view is not model["view"]:
                return
            if (proof.get("saved_patient_repair") or repair_key) and (
                not repair_key or not proof.get("saved_patient_repair")
                or repair_key != proof.get("checkpoint_sha256")
            ):
                status.text = "The saved repair changed. Reopen the study to check it."
                return
            if proof.get("code") in {"CHECKPOINT_READ_ONLY", "REVIEW_BUDGET_HOLD"}:
                message = local_checkpoint_message(proof)
                status.text = message or "Saved progress could not be verified."
                if receipt_label is not None:
                    receipt_label.text = status.text
                return
            if proof.get("code") == "DRAFT_RECEIPT_PENDING" or (
                not proof.get("can_resume")
                and pending_draft_receipt(model["result"] or {}, checked_view)
            ):
                if receipt_label is not None:
                    receipt_label.text = review_receipt_message(
                        proof, draft=True,
                        simulated=(model["result"] or {}).get("ledger_is_synthetic") is True,
                    )
                else:
                    await inspect(await c.client.request("get_run", run_id=c.run_id))
                status.text = ERROR_TEXT["DRAFT_RECEIPT_PENDING"]
                return
            if proof.get("code") == "REVIEW_RECEIPT_PENDING":
                if receipt_label is not None:
                    receipt_label.text = review_receipt_message(proof)
                if not check_only and proof.get("pending_review_receipt"):
                    # Another review may have started after this page opened.
                    latest = await c.client.request("get_run", run_id=c.run_id)
                    await inspect(latest)
                status.text = ERROR_TEXT["REVIEW_RECEIPT_PENDING"]
                return
            if not proof.get("can_resume"):
                if receipt_label is not None:
                    receipt_label.text = "The saved review could not be verified."
                next_step = (
                    "Open saved SQL and study decisions to review the draft."
                    if model["result"] and model["result"].get("packages")
                    else "Your saved work and recorded charges are available in history."
                )
                status.text = (
                    f"Saved progress could not be verified for automatic continuation. {next_step}"
                )
                return
            if check_only:
                await inspect(await c.client.request("get_run", run_id=c.run_id))
                return
            progress = checked_view.get("study_progress") or {}
            if (not repair_key and verified_progress(progress) and progress.get("next") == "review"
                    and not review_available(progress, proof)):
                status.text = "The saved review or balance changed. Reopen the study to check it."
                return
            view = await c.client.request(
                "resume_run",
                {"checkpoint_sha256": proof["checkpoint_sha256"]},
                run_id=c.run_id,
                request_id=session.resume_request_id(proof),
            )
            await inspect(view)
        except ERRORS as error:
            if receipt_label is not None:
                receipt_label.text = "The local receipt check could not finish."
            failure(error)
        finally:
            busy(False)

    async def launch(action="analyze", *, confirm_only: bool = False,
                     saved_sql: dict | None = None) -> None:
        if model["busy"]:
            return
        if pending_draft_receipt(model["result"] or {}, model["view"]):
            return
        if saved_review_only() and (
            not saved_sql or not confirm_only or (model["view"] or {}).get("pending_review_receipt")
            or pending_review_receipt(model["result"] or {})
        ):
            return
        if not (request.value or "").strip():
            status.text = "Enter a request to begin."
            return
        pending = model["view"]
        if not (pending and pending.get("phase") == "PREPARED") and not await save_request():
            return
        busy(True)
        try:
            c = controller()
            if action == "build":
                status.text = (
                    "Checking your saved answers and preparing the scope. "
                    "This may take a moment."
                )
            if not confirm_only:
                cap = configured_cap() if model["remaining"] is None else model["remaining"]
            prepared = (
                await c.client.request("get_run", run_id=c.run_id)
                if pending and pending.get("phase") == "PREPARED"
                else await c.prepare(action, saved_sql=saved_sql)
            )
            model["view"] = prepared
            if confirm_only:
                confirmed = await c.client.request(
                    "confirm_contract", {"contract_sha256": prepared["contract_sha256"]},
                    run_id=c.run_id,
                )
                await inspect(confirmed)
            else:
                await start_prepared(prepared, cap)
        except ERRORS as error:
            failure(error)
            redraw()
        finally:
            busy(False)

    async def start_prepared(prepared: dict, cap: float) -> None:
        c = controller()
        if prepared.get("authorized"):
            view = await c.client.request(
                "start_run", run_id=c.run_id, request_id="start-" + c.run_id
            )
            await inspect(view, active_build=True)
            return
        if not prepared.get("confirmed"):
            await c.client.request(
                "confirm_contract", {"contract_sha256": prepared["contract_sha256"]},
                run_id=c.run_id,
            )
        status.text = "Checking your connection and remaining budget…"
        proof = await c.client.request("probe_run", run_id=c.run_id)
        authorization = await c.client.request(
            "authorize_run",
            {
                "contract_sha256": prepared["contract_sha256"],
                "preflight_sha256": proof["sha256"],
                "cap_usd": min(cap, proof["max_paid_usd"]),
            },
            run_id=c.run_id,
        )
        prepared.update(authorization)
        view = await c.client.request("start_run", run_id=c.run_id, request_id="start-" + c.run_id)
        await inspect(view, active_build=True)

    async def stop() -> None:
        try:
            await controller().client.request("cancel_run", run_id=controller().run_id)
        except ERRORS as error:
            failure(error)

    def reset() -> None:
        if model["busy"]:
            return
        active_request(None, save=True)
        ui.navigate.to("/case360")

    with source_actions:
        upload = (
            ui.upload(
                label="Attach files",
                on_upload=attach,
                auto_upload=True,
                max_file_size=20 * 1024 * 1024,
            )
            .props('accept=".pdf,.docx,.txt,.md,.png,.jpg,.jpeg,.csv" flat bordered')
            .classes("max-w-xs")
        )
        notes_button = ui.button("Add meeting notes", on_click=meeting_notes).props("flat no-caps")
    with actions:
        analyze = ui.button("Analyze request", on_click=lambda: launch()).props(
            "unelevated no-caps"
        )
        stop_button = ui.button("Stop", on_click=stop).props("flat no-caps")
        new = ui.button("New request", on_click=reset).props("flat no-caps")
    stop_button.set_visibility(False)
    request.on("blur", save_request)
    request.props("debounce=500")
    request.on_value_change(save_request)
    try:
        budget.text = (
            f"Analyze and Build authorize work within ${configured_cap():g} USD per request, "
            "including subsequent revisions."
        )
    except ERRORS as error:
        budget.text = str(error)

    async def restore() -> None:
        model["restoring"] = True
        try:
            saved = run_id or active_request()
            if not saved:
                return
            c = controller()
            c.run_id = saved
            view = await c.client.request("get_run", run_id=saved)
            if view.get("process_active"):
                busy(True)
            await c.load(saved)
            request.value = c.state["original_text"]
            await inspect(view)
        except ERRORS as error:
            failure(error)
        finally:
            model["restoring"] = False
            busy(False)

    ui.timer(0.1, restore, once=True)
