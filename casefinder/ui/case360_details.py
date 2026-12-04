"""Page large evidence records without discarding their complete contents."""
from __future__ import annotations

import json
import re

from nicegui import ui

PAGE_CHARS = 12_000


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
