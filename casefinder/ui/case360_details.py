"""Page large evidence records without discarding their complete contents."""
from __future__ import annotations

import json
import math
import re

from nicegui import ui

PAGE_CHARS = 12_000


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
    if proof.get("code") != "CHECKPOINT_READ_ONLY":
        return ""
    if proof.get("mode") == "resume_confirmed_planning":
        state = ("Output plan verified. Source checks come next. No SQL draft yet."
                 if proof.get("reuses_confirmed_plan") is True
                 else "Scope verified. Planning is still pending. No SQL draft yet.")
    elif proof.get("reused_generation") is True:
        state = "Saved SQL verified. The draft is available for review."
    else:
        state = "Saved progress verified. SQL drafting is incomplete."
    return (f"{state} Model access is off. Check Beta settings before continuing. "
            "No model request was sent.")


def review_receipt_message(proof: dict) -> str:
    """Render only bounded, non-content metadata from the local receipt check."""
    result = proof.get("receipt_check")
    if not isinstance(result, dict):
        return "No verified receipt is available. No new request was sent."
    outcome = {
        "absent": "No response was saved on this computer. The charge is still unknown.",
        "partial": "The saved response is incomplete. The charge is still unknown.",
        "usage_verified": (
            "The saved response includes verified usage. The review still needs "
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
        message += " Keep these details for a billing check. " + " · ".join(details)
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
