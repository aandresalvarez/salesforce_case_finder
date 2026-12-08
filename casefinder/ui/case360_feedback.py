"""Local, append-only notes on a saved report. Opening a report needs no extra calls."""
from __future__ import annotations

import hashlib
import re

from nicegui import ui

from ..case360 import preferences, session

CATEGORIES = {
    "general": "General",
    "missing_source": "Missing source",
    "incorrect_source": "Incorrect source",
    "omission": "Missing information",
    "semantic_failure": "Incorrect interpretation",
}
USEFUL = {"unset": "Not assessed", "yes": "Useful", "no": "Not useful"}


def _targets(result: dict, report: str, copy: dict | None) -> list[tuple[str, dict]]:
    """Use displayed query bytes and positions. Labels and requirement text can repeat."""
    packages = result.get("packages") or []
    versions = [p.get("version") for p in packages if isinstance(p, dict)]
    choices = []
    for item in reversed(packages):
        if not isinstance(item, dict):
            continue
        version = item.get("version")
        parent = item.get("package_sha256")
        if (type(version) is not int or version < 1 or versions.count(version) != 1
                or not isinstance(parent, str) or not re.fullmatch("[a-f0-9]{64}", parent)):
            continue
        title = f"SQL v{version}"
        rev = 0
        if copy is not None:
            link = copy.get("parent") or {}
            rev = copy.get("revision")
            if (not isinstance(link, dict) or type(rev) is not int or rev < 1
                    or link.get("artifact_sha256") != report
                    or link.get("version") != version or link.get("package_sha256") != parent):
                continue
            title = f"Review copy {rev} of {title}"
            cohort, outputs = copy.get("sql"), copy.get("additional_sql")
        else:
            package = item.get("package")
            group = package.get("cohort") if isinstance(package, dict) else None
            cohort = group.get("sql") if isinstance(group, dict) else None
            outputs = item.get("deliveries")
        if not isinstance(outputs, list):
            outputs = []
        for index, row in enumerate([{"sql": cohort}, *outputs]):
            if not isinstance(row, dict):
                continue
            sql = row.get("sql") if row.get("sql") is not None else row.get("sql_template")
            if not isinstance(sql, str) or not sql.strip():
                continue
            name = row.get("domain_id") or row.get("id") or row.get("label")
            output = "Cohort" if not index else f"Output {index}" + (f" · {name}" if name else "")
            choices.append((f"{title} · {output}", {
                "version": version, "package_sha256": parent, "revision": rev,
                "query_index": index, "sql_sha256": hashlib.sha256(sql.encode()).hexdigest(),
            }))
    return choices


def _target_name(record: dict, choices: list[tuple[str, dict]], same_report: bool) -> str:
    target = record.get("correction_target")
    if not isinstance(target, dict) or any(type(target.get(k)) is not int
                                         for k in ("version", "revision", "query_index")):
        return "SQL link unavailable"
    if same_report:
        for label, expected in choices:
            if expected == target:
                return label
    label = f"SQL v{target['version']}"
    if target["revision"]:
        label = f"Review copy {target['revision']} of {label}"
    index = target["query_index"]
    label += f" · Output {index}" if index else " · Cohort"
    return label + (" · Not verified in this view" if same_report else " · Another saved report")


async def _history(client, run_id: str) -> list[dict]:
    view = await client.request("list_feedback", run_id=run_id)
    history = await client.artifact(run_id, view["artifact"])
    rows = history.get("records") if isinstance(history, dict) else None
    if (not isinstance(rows, list) or history.get("schema") != "case360_feedback_history/1"
            or len(rows) != view.get("revision")
            or any(not isinstance(row, dict) or row.get("run_id") != run_id
                   or row.get("revision") != pos
                   or row.get("schema") != "case360_analyst_feedback/1"
                   or not isinstance(row.get("requirement_ids"), list)
                   for pos, row in enumerate(rows, start=1))):
        raise ValueError("Feedback history could not be verified.")
    return rows


def _render_notes(rows: list[dict], report: str, requirements: dict[str, str],
                  choices: list[tuple[str, dict]]) -> None:
    if not rows:
        ui.label("No feedback yet.").classes("text-secondary")
        return
    for index, row in enumerate(reversed(rows)):
        same_report = row.get("artifact_sha256") == report
        category = CATEGORIES.get(row.get("category"), "Feedback")
        if "correction_target" in row:
            title = (f"Correction request {row['revision']} · "
                     + _target_name(row, choices, same_report))
        else:
            title = f"Note {row['revision']} · {category} · "
            title += "This report" if same_report else "Another saved report"
        with ui.expansion(title, value=index == 0).classes("w-full"):
            rating = {None: "Not assessed", True: "Useful", False: "Not useful"}[row["useful"]]
            ui.label(f"{row['analyst']} · {row['created_at'][:10]} · {rating}")
            if "correction_target" in row:
                ui.label(category).classes("text-secondary")
            if row.get("proposal"):
                ui.label(row["proposal"]).classes("whitespace-pre-wrap break-words w-full")
            for key in row["requirement_ids"]:
                # Requirement IDs may be reused with new meanings after a scope change.
                ui.label(requirements.get(key, key) if same_report else key)
            if row.get("correction_minutes") is not None:
                ui.label(f"Correction time · {row['correction_minutes']:g} minutes")


def render_feedback(result: dict, run_id: str, report: str, *,
                    review_copy: dict | None = None) -> None:
    profile = preferences.read()
    options = {r["id"]: f"{r['id']} · {r['statement']}"
               for r in result["contract"]["requirements"]}
    versions = [str(p["version"]) for p in result.get("packages", [])
                if isinstance(p, dict) and "version" in p]
    revision: int | None = None
    busy = False
    with ui.expansion("Analyst feedback").classes("w-full") as panel:
        ui.label("Notes stay with this report. Saving a note leaves SQL and review results "
                 "unchanged. Leave out patient identifiers.")
        if versions and review_copy is None:
            hint = "SQL version " + versions[0] if len(versions) == 1 else (
                "SQL versions " + ", ".join(versions)
            )
            ui.label(hint).classes("font-medium")
        target_slot = ui.column().classes("w-full gap-1")
        target = None
        choices: list[tuple[str, dict]] = []

        def setup_target(client) -> None:
            nonlocal target, choices
            if target is not None or not versions:
                return
            choices = _targets(result, report, review_copy)
            target_slot.clear()
            with target_slot:
                if (not choices
                        or "sql_correction_requests" not in getattr(client, "capabilities", ())):
                    ui.label("General feedback only. Mention the SQL version in your note.")
                    return

                def select(event) -> None:
                    submit.text = "Save correction request" if event.value else "Save feedback"
                    help_text.set_visibility(bool(event.value))

                options = {0: "General feedback on this report"}
                options.update({i: "Request correction · " + title
                                for i, (title, _) in enumerate(choices, 1)})
                target = ui.select(options, value=0, label="Feedback or SQL correction",
                                   on_change=select).classes("w-full")
                help_text = ui.label(
                    "Saved locally for a reviewer. Include SQL and feedback in the review export "
                    "to share the exact query. No model call is made."
                )
                help_text.set_visibility(False)
        with ui.row().classes("w-full gap-3"):
            analyst = ui.input("Analyst", value=profile["analyst"]).classes("w-64 max-w-full")
            environment = ui.input(
                "Environment / installation", value=profile["environment"]
            ).classes("w-64 max-w-full")
        with ui.row().classes("w-full gap-3"):
            useful = ui.select(USEFUL, value="unset", label="Usefulness").classes("w-48")
            category = ui.select(CATEGORIES, value="general",
                                 label="Feedback category").classes("w-64 max-w-full")
            minutes = ui.number("Correction time (minutes, optional)", min=0).classes(
                "w-72 max-w-full")
        affected = ui.select(
            options, multiple=True, value=[], label="Affected requirements"
        ).classes("w-full").props("use-chips")
        affected.set_visibility(bool(options))
        proposal = ui.textarea("Analyst correction or proposal").classes("w-full")
        status = ui.label("").props("role=status").classes("w-full")

        async def load(saved: int | None = None) -> None:
            nonlocal revision
            revision = None
            status.text = "Loading saved feedback…"
            try:
                client = session.client()
                rows = await _history(client, run_id)
                if saved is not None and len(rows) < saved:
                    raise ValueError("The saved note is missing.")
            except (RuntimeError, ValueError, OSError, KeyError, TypeError):
                status.text = (f"Note {saved} was saved. " if saved else "") + (
                    "Could not load the history. Refresh feedback to see the latest notes.")
                return
            if panel.is_deleted:
                return
            notes.clear()
            try:
                setup_target(client)
                with notes:
                    _render_notes(rows, report, options, choices)
            except (KeyError, ValueError, TypeError):
                notes.clear()
                status.text = "Could not display these notes. Refresh feedback to try again."
                return
            revision = len(rows)
            status.text = (f"Note {saved} saved. The original review is unchanged."
                           if saved else "")
            if revision >= 100:
                status.text += " This request has reached its limit of 100 notes."

        def pending(value: bool) -> None:
            nonlocal busy
            busy = value
            if not panel.is_deleted:
                refresh.set_enabled(not busy)
                submit.set_enabled(not busy and revision is not None and revision < 100)

        async def refresh_history() -> None:
            if busy:
                return
            pending(True)
            try:
                await load()
            finally:
                pending(False)

        def fields() -> dict:
            linked = ({"correction_target": choices[target.value - 1][1]}
                      if target is not None and type(target.value) is int
                      and 1 <= target.value <= len(choices) else {})
            return {
                **linked,
                "analyst": analyst.value, "environment": environment.value,
                "useful": {"unset": None, "yes": True, "no": False}[useful.value],
                "requirement_ids": list(affected.value), "category": category.value,
                "proposal": proposal.value or "", "correction_minutes": minutes.value,
            }

        async def save() -> None:
            nonlocal revision
            if busy or revision is None or revision >= 100:
                return
            if not (analyst.value or "").strip() or not (environment.value or "").strip():
                status.text = "Enter your name and installation before saving."
                return
            if len(affected.value) > 40:
                status.text = "Choose up to 40 requirements per note."
                return
            if target is not None and (type(target.value) is not int
                                       or not 0 <= target.value <= len(choices)):
                status.text = "Choose general feedback or select the SQL to correct."
                return
            if target is not None and target.value and not (proposal.value or "").strip():
                status.text = "Describe what needs to change in the selected SQL."
                return
            if (not (proposal.value or "").strip() and useful.value == "unset"
                    and minutes.value is None and not affected.value
                    and category.value == "general"):
                status.text = "Add a note or select a usefulness rating."
                return
            draft = fields()
            payload = {**draft, "artifact_sha256": report, "expected_revision": revision}
            pending(True)
            status.text = "Saving your note…"
            try:
                client = session.client()
                selected = await client.request("get_run", run_id=run_id)
                payload["contract_sha256"] = selected["contract_sha256"]
                ack = await client.request("save_feedback", payload, run_id=run_id)
                if ack.get("revision") != revision + 1:
                    raise ValueError("Could not confirm the note number.")
            except (RuntimeError, ValueError, OSError, KeyError, TypeError) as error:
                revision = None
                if getattr(error, "code", "") == "SNAPSHOT_MISMATCH":
                    status.text = "The report changed. Copy your note and reopen the request."
                else:
                    status.text = ("Could not confirm this note. Refresh feedback and check "
                                   "for it before saving again. Your text is still here.")
            else:
                if not panel.is_deleted:
                    if fields() == draft:
                        if target is not None:
                            target.value = 0
                        proposal.value = ""
                        affected.value = []
                        useful.value = "unset"
                        minutes.value = None
                        category.value = "general"
                    await load(ack["revision"])
            finally:
                pending(False)

        async def opened(event) -> None:
            if event.value:
                await refresh_history()

        with ui.row().classes("w-full items-center"):
            submit = ui.button("Save feedback", on_click=save).props("no-caps")
            refresh = ui.button("Refresh feedback", on_click=refresh_history).props("flat no-caps")
        submit.disable()
        ui.label("Saved feedback").classes("font-medium")
        notes = ui.column().classes("w-full gap-1")
        panel.on_value_change(opened)
