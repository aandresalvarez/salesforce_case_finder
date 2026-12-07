"""Show only evaluator summaries bound to the exact on-screen SQL."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter

from nicegui import ui

_REASONS = {
    "INCORRECT_INCLUSION": "An ineligible patient appeared in the cohort.",
    "INCORRECT_EXCLUSION": "An eligible patient was left out.",
    "INCORRECT_COUNT": "An event changed the wrong count or removed the participant.",
    "DUPLICATE_PATIENT": "The same synthetic participant appeared more than once.",
    "IDENTITY_MISMATCH": "The query returned the wrong participant identifier.",
    "BOUNDED_MATCH": "The tested examples matched the confirmed rule.",
    "NO_CITATION": "This decision needs a source in the current study.",
    "AMBIGUOUS_IDENTITY_LINKED": "A shared record number was linked without a verified site.",
    "EXAMPLE_CONTRADICTION": (
        "The draft differs from this example. Confirm the local mapping before changing SQL."
    ),
    "EXAMPLES_ONLY": "This source has examples only. The local mapping still needs verification.",
    "IDENTITY_UNVERIFIED": "The output could not be matched to the test identifiers.",
    "SYNTHETIC_PARAMETER_MISSING": "A synthetic input for this parameter is missing.",
    "SYNTHETIC_FIELD_MISSING": "The synthetic records lack fields needed for this check.",
    "SYNTHETIC_TABLE_MISSING": "The check still needs a synthetic source table.",
    "NO_BINDING": "The study rule still needs a verified data source.",
    "NO_CONFIRMED_RULES": "No confirmed eligibility rule could be tested.",
    "SOURCE_NOT_VERIFIED": "The field or its local values could not be verified.",
    "UNRESOLVED_SOURCE": "Some source evidence is still missing.",
    "MISSING_OUTPUT": "The required output was missing.",
    "INTERPRETATION_UNVERIFIED": "The rule could not be translated into a reliable example.",
    "CONFLICTING_INPUTS": "The rules need different examples to be tested together.",
    "POSITIVE_CONTROL_UNVERIFIED": "The eligible example could not be confirmed.",
    "LINK_NOT_TESTED": "The link between the records still needs a separate check.",
    "INCOMPLETE_EXECUTION": "The local evaluator could not run this example.",
    "PANEL_UNSUPPORTED": "The local evaluator could not represent this example.",
}


def _digest(value: object) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def verified_patient_reports(result: dict) -> list[dict]:
    """Do not carry a passing check to an edited SQL or another study."""
    controls = result.get("independent_controls")
    if not controls or not result.get("packages"):
        return []
    if controls.get("schema") != "case360_independent_checks/1":
        raise ValueError("Unknown patient check format")
    if controls["contract_sha256"] != _digest(result["contract"]):
        raise ValueError("Patient report belongs to another confirmed scope")
    reports = []
    for package in result["packages"]:
        cohort = package["package"]["cohort"]["sql"]
        deliveries = [[d["id"], d["sql"]] for d in package["deliveries"]]
        identity = _digest([package["package_sha256"], cohort, *deliveries])
        matches = [r for r in controls["reports"] if r["sql_identity"] == identity]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous patient report")
        row = matches[0]
        content = {k: v for k, v in row.items() if k != "report_sha256"}
        if (row["package_sha256"] != package["package_sha256"]
                or row["contract_sha256"] != controls["contract_sha256"]
                or row["panel_sha256"] != controls["panel_sha256"]
                or row["report_sha256"] != _digest(content)):
            raise ValueError("Patient report does not match the saved study")
        statuses = {test["status"] for test in row["results"]}
        status = "FAIL" if "FAIL" in statuses else (
            "UNKNOWN" if row["gaps"] or statuses != {"PASS"} else "PASS"
        )
        if row["status"] != status:
            raise ValueError("Inconsistent patient report")
        reports.append(row)
    return reports


def _details(report: dict) -> None:
    shown = set()
    for item in sorted(
        [*report["results"], *report["gaps"]],
        key=lambda row: (
            {"FAIL": 0, "UNKNOWN": 1, "PASS": 2}.get(row.get("status", "UNKNOWN"), 1),
            row.get("reason") != "EXAMPLE_CONTRADICTION",
        ),
    ):
        rule = item["criterion"]
        reason = _REASONS.get(item.get("reason"), "This example still needs review.")
        if item.get("counted_non_event") and item.get("reason") == "INCORRECT_COUNT":
            reason = "The SQL counted this status as a completed event."
        ids = ", ".join(item["requirement_ids"])
        column = item.get("column")
        missing = ", ".join(item.get("input_names", []))
        site = item.get("site")
        key = (rule, reason, column, ids, missing, site, item.get("identity_checked"))
        if key in shown:
            continue
        shown.add(key)
        with ui.column().classes("gap-1 py-1 w-full"):
            ui.label(f"{site} · {rule}" if site else rule).classes("font-medium break-words")
            ui.label(reason)
            if item.get("identity_checked"):
                if site:
                    ui.label("The site, participant identifiers and supplied visit date matched.")
                else:
                    ui.label("Participant identifiers matched both examples.")
            if missing:
                ui.label(missing).classes("text-caption break-all")
            if ids or column:
                ui.label(" · ".join(x for x in (ids, column) if x)).classes("text-caption")


def render_patient_checks(result: dict) -> None:
    try:
        reports = verified_patient_reports(result)
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        ui.label("Synthetic checks unavailable for this SQL version. Review the draft.").classes(
            "text-amber-900"
        )
        return
    if not reports:
        return
    latest = reports[-1]
    counts = Counter(item["status"] for item in latest["results"])
    warnings = sum(item.get("reason") == "EXAMPLE_CONTRADICTION" for item in latest["results"])
    pending = counts["UNKNOWN"] + len(latest["gaps"])
    with ui.column().classes("w-full gap-1 rounded-lg border border-slate-200 p-4"):
        ui.label("Synthetic patient checks").classes("font-semibold")
        if counts["FAIL"]:
            ui.label("This draft failed a study rule. Review it before use.").classes(
                "text-red-800 font-medium"
            )
        elif pending:
            ui.label("Some study rules still need verification.").classes("text-amber-900")
        if warnings:
            ui.label(
                f"Catalog examples needing review · {warnings}. Verify these codes locally."
            ).classes("text-amber-900 font-medium")
        ui.label(
            f"{counts['PASS']} matched · {counts['FAIL']} failed · {counts['UNKNOWN']} unverified"
        )
        if latest["gaps"]:
            ui.label(
                f"Coverage gaps · {len(latest['gaps'])}. "
                "These are evidence gaps and can overlap across rules."
            ).classes("text-caption")
        if latest.get("saved_review"):
            ui.label(
                "These examples were generated after the saved draft from the original "
                "study decisions and source evidence. They cover only the tested rules."
            )
        else:
            ui.label("Examples were fixed before drafting. Only these examples were tested.")
        if counts["FAIL"] and len(latest["results"]) + len(latest["gaps"]) > 6:
            failures = [row for row in latest["results"] if row["status"] == "FAIL"]
            other = [row for row in latest["results"] if row["status"] != "FAIL"]
            _details({"results": failures, "gaps": []})
            with ui.expansion("Other checks and evidence gaps").classes("w-full"):
                _details({"results": other, "gaps": latest["gaps"]})
        else:
            with ui.expansion(
                "Review patient checks", value=bool(counts["FAIL"] or warnings)
            ).classes("w-full"):
                _details(latest)
        for index, report in reversed(list(enumerate(reports[:-1], 1))):
            with ui.expansion(f"Earlier draft {index} · patient checks").classes("w-full"):
                _details(report)


def saved_repair_candidate(result: dict, view: dict) -> bool:
    """Only ask the local engine to inspect a completed, review-only stop."""
    return bool(
        view.get("mode") == "request" and view.get("execution_status") == "COMPLETED"
        and not view.get("pending_review_receipt") and not view.get("sql_revisions_artifact")
        and not view.get("process_active") and not result.get("archived_read_only")
        and result.get("execution_status") == "COMPLETED" and len(result.get("packages") or []) == 1
        and len(result.get("reviews") or []) == 1 and result.get("review_only_scope_sha256")
        and (result.get("correctness_verdict") or {}).get("full_review_pending") is True
    )


def render_saved_repair(result: dict, proof: dict, on_authorize) -> None:
    """Showing a locally verified plan never dispatches it."""
    try:
        saved = proof["saved_patient_repair"]
        snapshot = {**result, "independent_controls": saved["independent_controls"]}
        report, = verified_patient_reports(snapshot)
        if (saved["schema"] != "case360_saved_patient_repair/1"
                or proof.get("verified_checkpoint") is not True
                or proof.get("mode") != "resume_desktop_repair"
                or saved["package_sha256"] != report["package_sha256"]
                or saved["report_sha256"] != report["report_sha256"]
                or saved["reviewed"] != len(result["reviews"][0]["reviewed_requirement_ids"])
                or (report.get("saved_review") and
                    report["saved_review"]["package_sha256"] != report["package_sha256"])):
            raise ValueError("Saved review changed")
        problems = [row for row in report["results"] if row["status"] == "FAIL"]
        ready = saved.get("ready") is True and bool(problems)
        remaining = proof.get("budget", {}).get("remaining_usd")
        token = proof.get("checkpoint_sha256")
        can_authorize = (
            ready and proof.get("can_resume") is True and proof.get("reused_generation") is True
            and proof.get("preserves_prior_charges") is True
            and proof["budget"].get("uncertain_reservation_usd") == 0
            and type(remaining) in (int, float) and math.isfinite(remaining) and remaining > 0
            and isinstance(token, str) and re.fullmatch(r"[a-f0-9]{64}", token)
        )
    except (AttributeError, TypeError, ValueError, KeyError, IndexError):
        ui.label("The saved checks could not be verified. Your SQL and review are unchanged.")
        return
    ui.label(f"Saved review · {saved['reviewed']} requirements checked").classes("font-semibold")
    render_patient_checks(snapshot)
    if not ready:
        ui.label("There is no verified automatic repair for this draft yet.")
        return
    if saved.get("cohort") is False:
        ui.label("Repair scope · affected output only. Keep cohort selection unchanged.")
    if not can_authorize:
        ui.label("Repair is ready for review. This check was local. No request was sent.")
        if proof.get("code") == "REPAIR_BUDGET_HOLD":
            ui.label("The current request budget cannot cover a new repair.")
        return
    ui.label(f"Repair and review may use up to the remaining ${remaining:.2f} USD. "
             "Your first SQL and completed review will be kept. SQL is not executed.")

    async def confirm() -> None:
        if not button.enabled:
            return
        button.disable()
        try:
            await on_authorize()
        finally:
            if not button.is_deleted:
                button.enable()

    button = ui.button("Authorize repair and review", on_click=confirm).props("unelevated no-caps")
