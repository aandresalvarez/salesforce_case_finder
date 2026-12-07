"""On-demand comparison of saved draft text. No model, database or write access."""
from __future__ import annotations

from difflib import unified_diff

from nicegui import ui


def _queries(record: dict) -> dict[tuple[str, str], str]:
    queries = {}
    if "revision" in record:
        cohort, deliveries = record["sql"], record.get("additional_sql", [])
    else:
        cohort = record["package"]["cohort"]["sql"]
        deliveries = record.get("deliveries", [])
    if not isinstance(cohort, str) or not cohort.strip():
        raise ValueError("Missing cohort")
    queries[("cohort", "")] = cohort
    for row in deliveries:
        name = row.get("id") or row.get("label") or row.get("domain_id")
        if (not isinstance(name, str) or not name or ("delivery", name) in queries
                or not isinstance(row.get("sql"), str) or not row["sql"].strip()):
            raise ValueError("Ambiguous SQL delivery")
        queries[("delivery", name)] = row["sql"]
    return queries


def render_comparison(before: dict, after: dict, *, source: str) -> None:
    """Only compare a revision with its bound source or consecutive author versions."""
    if not before or not after:
        return
    panel = ui.column().classes("w-full gap-2")

    def compare() -> None:
        panel.clear()
        with panel:
            try:
                left, right = _queries(before), _queries(after)
            except (KeyError, TypeError, ValueError, AttributeError):
                ui.label("Some queries could not be paired. Review each saved version separately.")
                return
            ui.label(f"Changes from {source}").classes("font-semibold")
            ui.label("Minus lines were removed. Plus lines were added. "
                     "This comparison does not validate the SQL.")
            changed = False
            for key in dict.fromkeys([*left, *right]):
                old, new = left.get(key, ""), right.get(key, "")
                if old == new:
                    continue
                changed = True
                label = "Cohort" if key[0] == "cohort" else key[1]
                action = "Added" if not old else "Removed" if not new else "Modified"
                ui.label(f"{label} · {action}").classes("font-medium")
                if len(old) + len(new) > 240_000 or old.count("\n") + new.count("\n") > 4_000:
                    ui.label("Large query. Inspect the two saved versions separately.")
                    continue
                lines = unified_diff(old.splitlines(), new.splitlines(), fromfile=source,
                                     tofile="Selected draft", lineterm="", n=2)
                patch = "\n".join(lines)
                if patch:
                    ui.code(patch, language="diff").classes("w-full")
                else:
                    ui.label("Only line endings changed.")
            if not changed:
                ui.label("The SQL is identical. Check the study list and scope separately.")
            ui.button("Close comparison", on_click=panel.clear).props("flat no-caps")

    ui.button(f"Compare SQL with {source}", on_click=compare).props("flat no-caps")
