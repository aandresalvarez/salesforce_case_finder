"""Page large evidence records without discarding their complete contents."""
from __future__ import annotations

import json
import math
import re

from nicegui import ui

PAGE_CHARS = 12_000

PAUSE_REASONS = {
    "CONTEXT_LIMIT": "The session filled up. The next step needs a smaller context.",
    "OUTPUT_LIMIT": "The reply reached its length limit. Completed checks are saved.",
    "PROVIDER_TEMPORARY": "The model service is temporarily unavailable.",
    "PARTIAL_RESPONSE": "Only part of the reply arrived. Its receipt must be checked.",
    "UNKNOWN_CHARGE": "The last charge is unconfirmed. Its reservation is still held.",
    "RESEARCHER_DECISION": "A study decision is needed. Check the open question.",
    "REQUEST_BUDGET": "This request did not have enough funds for the previous step.",
    "TESTER_BUDGET": "The total pilot budget could not cover the previous step.",
    "CREDENTIALS": "Sign in again to resume this study.",
    "INTERRUPTION": "The session ended before the review finished.",
}


def verified_progress(progress: dict) -> bool:
    if not isinstance(progress, dict) or progress.get("schema") != "case360_study_progress/1":
        return False
    counts = [progress.get(key) for key in ("completed", "pending", "total")]
    return (
        not progress.get("unverified")
        and all(type(n) is int and 0 <= n <= 10000 for n in counts)
        and counts[0] + counts[1] == counts[2]
    )


REVIEW_PHASES = {
    "review": "Initial review",
    "final-review": "Final review",
    "verification-review": "Verification review",
}


def saved_review_lines(progress: dict, result: dict, run_id: str) -> tuple[list[str], list[str]]:
    """Return display text only for the exact draft opened by the analyst."""
    if not verified_progress(progress) or progress.get("stale") or not progress.get("sql_saved"):
        return [], []
    saved = progress.get("saved_review")
    if not isinstance(saved, dict) or not run_id or saved.get("run_id") != run_id:
        return [], []
    try:
        pkg = result["packages"][-1]
        total = progress["total"]
        version = saved["version"]
        rows = saved["rounds"]
        requirements = result["contract"]["requirements"]
        labels = {r["id"]: r["statement"] for r in requirements}
        if (type(version) is not int or version < 1 or version != pkg["version"]
                or not re.fullmatch(r"[a-f0-9]{64}", saved["package_sha256"])
                or saved["package_sha256"] != pkg["package_sha256"]
                or not total or len(labels) != total or len(requirements) != total
                or not isinstance(rows, list) or len(rows) > len(REVIEW_PHASES)):
            return [], []
        lines = []
        pending = []
        seen = set()
        for row in rows:
            key = row["phase"]
            done, carried, flagged = row["assessed"], row["carried"], row["flagged"]
            left = row["remaining"]
            if (key not in REVIEW_PHASES or key in seen or type(row["consolidated"]) is not bool
                    or not isinstance(left, list) or len(left) != len(set(left))
                    or not set(left).issubset(labels)
                    or any(type(n) is not int or n < 0 for n in (done, carried, flagged))
                    or not done or done + len(left) != total or max(carried, flagged) > done
                    or (row["consolidated"] and left) or (carried and not row["consolidated"])):
                return [], []
            seen.add(key)
            line = f"{REVIEW_PHASES[key]} · {done} of {total} assessed"
            if carried:
                line += f" · {carried} carried forward"
            if flagged:
                line += f" · {flagged} with open findings"
            if left:
                line += f" · {len(left)} remaining"
            elif not row["consolidated"]:
                line += " · combined report pending"
            lines.append(line)
            pending.extend(f"{REVIEW_PHASES[key]} · {i} — {labels[i]}" for i in left)
        if not lines:
            lines.append(f"No assessments saved for this version · {total} remaining")
        return [f"Independent review · SQL version {version}", *lines], pending
    except (KeyError, IndexError, TypeError, AttributeError):
        # Older or incomplete review metadata must never block the SQL tab.
        return [], []


def render_review_lines(lines: list[str], pending: list[str]) -> None:
    ui.label(lines[0]).classes("text-weight-medium")
    for line in lines[1:]:
        ui.label(line)
    if pending:
        with ui.expansion("Requirements still to review").classes("w-full"):
            for line in pending:
                ui.label(line).classes("whitespace-pre-wrap break-words")
    ui.label("An assessment can identify a gap. These counts do not approve the SQL.").classes(
        "c360-detail-note"
    )


def history_review(progress: dict, result: dict, run_id: str, *, receipt=False) -> None:
    lines, pending = saved_review_lines(progress, result, run_id)
    if not lines:
        return
    with ui.column().classes("c360-card w-full gap-2"):
        render_review_lines(lines, pending)
        pause = "UNKNOWN_CHARGE" if receipt else progress.get("pause")
        if pause in PAUSE_REASONS:
            ui.label("Paused — " + PAUSE_REASONS[pause]).props("role=status")


def review_available(progress: dict, proof: dict) -> bool:
    """Display permission only. The bridge verifies the checkpoint again on click."""
    if not verified_progress(progress) or progress.get("next") != "review":
        return False
    budget = proof.get("budget") or {}
    price = proof.get("next_reservation_usd", 0)
    balance = budget.get("remaining_usd")
    return bool(
        progress["pending"] and not progress.get("stale")
        and progress.get("pause") not in {"UNKNOWN_CHARGE", "RESEARCHER_DECISION"}
        and proof.get("can_resume") is True
        and proof.get("preserves_prior_charges") is True
        and not proof.get("pending_review_receipt")
        and not proof.get("code")
        and re.fullmatch(r"[a-f0-9]{64}", str(proof.get("checkpoint_sha256")))
        and budget.get("uncertain_reservation_usd") == 0
        and all(type(v) in (int, float) and math.isfinite(v) for v in (price, balance))
        and 0 <= price <= balance and balance > 0
        and all(proof.get(f"{k}_requirements", progress[k]) == progress[k]
                for k in ("completed", "pending", "total"))
    )


def study_card(progress: dict, proof: dict, resume=None, *, receipt=False,
               result=None, run_id="") -> None:
    if not verified_progress(progress):
        return
    done, total = progress["completed"], progress["total"]
    lines, pending = saved_review_lines(progress, result or {}, run_id)
    fraction = done / total if total else 0
    available = resume is not None and not receipt and review_available(progress, proof)
    pause = "UNKNOWN_CHARGE" if receipt else progress.get("pause")
    if not receipt and proof.get("code") == "REVIEW_BUDGET_HOLD":
        pause = "TESTER_BUDGET" if proof.get("budget_scope") == "tester" else "REQUEST_BUDGET"
    with ui.column().classes("c360-card w-full gap-2"):
        ui.label("SQL review" if progress.get("sql_saved") else "Study progress").classes(
            "c360-card-title"
        )
        if lines:
            render_review_lines(lines, pending)
        elif total:
            with ui.row().classes("w-full items-center justify-between"):
                ui.label(f"{done} / {total} completed").classes("text-weight-medium")
                ui.label(f"{fraction:.0%}").classes("text-primary")
            ui.linear_progress(value=fraction, show_value=False).classes("w-full").props(
                'rounded size="8px" aria-label="Requirements reviewed"'
            )
        if progress.get("sql_saved"):
            ui.label("SQL draft saved").classes("text-weight-medium")
        if progress.get("evidence"):
            ui.label(f"Evidence preserved · {progress['evidence']} records")
        if total and not lines:
            ui.label(f"{progress['pending']} requirements remaining")
        if available:
            message = "Ready to continue. Your previous work has been saved."
        elif progress.get("stale"):
            message = "Study inputs changed. The affected checks need a new review."
        elif receipt and (result or {}).get("ledger_is_synthetic") is True:
            message = "Paused for a simulated receipt check."
        elif pause in PAUSE_REASONS:
            message = "Paused — " + PAUSE_REASONS[pause]
        elif progress.get("next") == "inspect" and not lines:
            message = "Review recorded. Check the findings before using this SQL."
        else:
            message = "Your previous work has been saved."
        ui.label(message).props("role=status aria-live=polite").classes("c360-detail-note")
        with ui.row().classes("items-center"):
            if resume is not None:
                button = ui.button("Continue review", on_click=resume).props("unelevated no-caps")
                if not available:
                    button.disable()
            if progress.get("sql_saved"):
                ui.link("View SQL", "/case360/review")
        with ui.expansion("View details").classes("w-full"):
            ui.label(f"Study record v{progress['version']} · {progress['source_count']} sources")
            ui.label(f"{progress['receipts']} cost records" if lines else
                     f"{progress['receipts']} cost records · {progress['blocked']} checks paused")
            if progress.get("stale"):
                ui.label(f"{progress['stale']} checks depend on changed inputs.")
            price = proof.get("next_reservation_usd")
            if type(price) in (int, float) and math.isfinite(price) and price > 0:
                ui.label(f"The next group may reserve up to ${price:.2f} USD. "
                         "Both limits are checked again before sending.")
            if note := local_checkpoint_message(proof):
                ui.label(note)
            ui.label("A completed check can still report an issue. SQL is not executed here.")


def saved_sources_message(proof: dict) -> str:
    """Describe a verified stop before the first SQL, without implying approval."""
    if not (proof.get("verified_checkpoint") is True
            and proof.get("mode") == "resume_desktop_generation"
            and proof.get("reuses_saved_sources") is True
            and proof.get("reused_generation") is False):
        return ""
    pending = proof.get("unverified_requirements")
    if type(pending) is not int or not 0 <= pending <= 10000:
        return ""
    status = "Your plan and sources are saved. There is no SQL draft yet."
    if proof.get("replaces_rejected_plan") is True:
        omitted = proof.get("omitted_requirements")
        if type(omitted) is not int or not 0 <= omitted <= 10000:
            return ""
        reason = ("It missed 1 requirement." if omitted == 1
                  else f"It missed {omitted} requirements." if omitted
                  else "Its requirement list did not match the confirmed scope.")
        status = (f"The beta rejected the proposed plan. {reason} There is no SQL draft yet. "
                  "Your answers and source checks are saved. Continuing requests a new paid draft.")
    if pending:
        count = ("1 requirement still needs" if pending == 1
                 else f"{pending} requirements still need")
        status += f" {count} evidence. The draft will stay on hold for review."
    return status


CREDENTIAL_RETRY_MESSAGE = (
    "Sign-in stopped the previous attempt before a new model request was sent. "
    "After signing in, continue from the saved step."
)


def local_checkpoint_message(proof: dict) -> str:
    """A local verification is never a promise to resume paid work."""
    if proof.get("can_resume") is not False or proof.get("verified_checkpoint") is not True:
        return ""
    if proof.get("code") == "REVIEW_BUDGET_HOLD":
        counts = [proof.get(f"{key}_requirements") for key in ("completed", "pending", "total")]
        if not all(type(n) is int and 0 <= n <= 10000 for n in counts):
            return ""
        done, pending, total = counts
        budget = proof.get("budget")
        if not isinstance(budget, dict) or not pending or done + pending != total:
            return ""
        quoted, balance = proof.get("required_reservation_usd"), budget.get("remaining_usd")
        scope = proof.get("budget_scope", "request")
        if (
            scope not in ("request", "tester")
            or not all(
                type(n) in (int, float) and 0 <= n <= 10000 and math.isfinite(n)
                for n in (balance, quoted)
            )
            or not quoted
            or (scope == "request" and quoted <= balance)
            or budget.get("uncertain_reservation_usd") != 0
        ):
            return ""
        if scope == "tester":
            return (
                f"Review paused. {done} of {total} requirements reviewed. {pending} pending. "
                f"The next check needed a ${quoted:.2f} reservation. Your total pilot budget was "
                "already used or reserved. That check was never sent or charged. "
                "Review usage in Beta settings. The saved SQL is available for review."
            )
        return (
            f"Review paused. {done} of {total} requirements reviewed. {pending} pending. "
            f"The next check needed a ${quoted:.2f} reservation. This request had "
            f"${balance:.2f} left. That check was never sent or charged. "
            "The saved SQL is available for review."
        )
    sources = saved_sources_message(proof)
    if sources and proof.get("code") == "RECOVERY_BUDGET_HOLD":
        return (f"{sources} Check the remaining budget and pending charges before continuing. "
                "No model request was sent.")
    if proof.get("code") != "CHECKPOINT_READ_ONLY":
        return ""
    if sources:
        state = sources
    elif proof.get("mode") == "resume_confirmed_planning":
        state = ("Output plan verified. Source checks come next. No SQL draft yet."
                 if proof.get("reuses_confirmed_plan") is True
                 else "Scope verified. Planning is still pending. No SQL draft yet.")
    elif proof.get("reused_generation") is True:
        state = "Saved SQL verified. The draft is available for review."
    else:
        state = "Saved progress verified. SQL drafting is incomplete."
    return (f"{state} Model access is off. Check Beta settings before continuing. "
            "No model request was sent.")


def pending_draft_receipt(result: dict, view: dict | None = None) -> dict | None:
    """Prefer the worker's current attempt. A saved report can only add a hold."""
    current = (view or {}).get("pending_draft_receipt")
    if isinstance(current, dict) and current:
        return current
    if result.get("execution_status") not in ("FAILED", "INTERRUPTED"):
        return None
    ledger = result.get("ledger")
    if not isinstance(ledger, list) or not ledger or not isinstance(ledger[-1], dict):
        return None
    last = ledger[-1]
    phase = last.get("phase")
    if (isinstance(phase, str)
            and re.fullmatch(r"generate(?:-[a-z0-9-]+)?|author-lookup-[0-9]+", phase)
            and last.get("charge_basis") == "full_reservation_uncertain"
            and type(last.get("charge_pico")) is int and last["charge_pico"] > 0
            and not any(last.get(k) for k in ("not_sent", "finish", "response_sha256"))):
        return last
    return None


def draft_receipt_message(result: dict, view: dict | None = None) -> str:
    row = pending_draft_receipt(result, view)
    if not row:
        return ""
    amount = row.get("charge_pico")
    reserved = "The reservation"
    if type(amount) is int and 0 < amount < 2**53:
        reserved = (f"The USD {amount / 1e12:,.2f} reservation" if amount >= 10**10
                    else "The reservation of less than USD 0.01")
    if result.get("ledger_is_synthetic") is True or row.get("simulated") is True:
        return (f"SQL drafting paused. {reserved} is simulated. This step made no real charge. "
                "Your saved answers and sources are available. The beta will not resend it.")
    billing = f"{reserved} remains on hold until usage is verified. The final charge is unknown."
    return (
        f"SQL drafting paused. The last request may have reached the provider. {billing} "
        "Your saved answers and sources are available. The beta will not resend this request. "
        "Check the saved receipt before continuing."
    )


def review_receipt_message(proof: dict, *, draft: bool = False, simulated: bool = False) -> str:
    """Render only bounded, non-content metadata from the local receipt check."""
    result = proof.get("receipt_check")
    if not isinstance(result, dict):
        return "No verified receipt is available. No new request was sent."
    charge = "" if simulated else " The charge is still unknown."
    outcome = {
        "absent": "No response was saved on this computer." + charge,
        "partial": "The saved response is incomplete." + charge,
        "usage_verified": (
            "Usage is verified. The saved response still needs to be matched to this draft."
            if draft else "The saved response includes verified usage. The review still needs "
            "to be matched to the saved checkpoint."
        ),
    }.get(result.get("status"), "The saved response could not be verified for this request.")
    sent = result.get("sent_at")
    reference = result.get("request_ref")
    details = []
    if isinstance(sent, str) and re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", sent):
        details.append(sent[:19].replace("T", " ") + " UTC")
    if isinstance(reference, str) and re.fullmatch(r"[0-9a-f]{16}", reference):
        details.append("Reference " + reference)
    message = f"{outcome} No new request was sent."
    if details:
        message += (" " if simulated else " Keep these details for a billing check. ")
        message += " · ".join(details)
    if draft and not simulated:
        message += " Ask the project billing contact to verify usage before retrying."
    return message


def render_json(value: object, filename: str = "case360-details.json") -> None:
    text = json.dumps(value, ensure_ascii=False, indent=2)
    pages = max(1, (len(text) + PAGE_CHARS - 1) // PAGE_CHARS)
    page = 0
    code = ui.code(text[:PAGE_CHARS], language="json").classes("w-full")
    if pages == 1:
        return
    status = ui.label("")
    ui.label("Large record shown in pages. Download retains the complete JSON.")

    def show(offset: int) -> None:
        nonlocal page
        page = max(0, min(pages - 1, page + offset))
        code.content = text[page * PAGE_CHARS:(page + 1) * PAGE_CHARS]
        status.text = f"Page {page + 1} of {pages}"
        previous.set_enabled(page > 0)
        following.set_enabled(page + 1 < pages)

    with ui.row():
        previous = ui.button("Previous page", on_click=lambda: show(-1))
        following = ui.button("Next page", on_click=lambda: show(1))
        ui.button("Download complete JSON", on_click=lambda: ui.download(
            text.encode("utf-8"), filename, media_type="application/json"))
    show(0)
