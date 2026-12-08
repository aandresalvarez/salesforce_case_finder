"""Readable evidence and SQL views; a completed execution is never an approval."""
from __future__ import annotations

import hashlib
import io
import json
import re
import zipfile
from collections.abc import Callable

from nicegui import ui

from ..case360 import session
from .case360_details import pending_draft_receipt, render_json
from .case360_patient_checks import render_patient_checks


def saved_stop_reason(reason: str) -> str:
    message = reason.removeprefix("Error: ")
    if message.startswith("Plan contract invalid:"):
        return ("The proposed plan does not match the confirmed scope. "
                "Review the saved requirements before continuing. Your answers are unchanged.")
    if (message.startswith("Package violates shared contract:")
            and "EXTERNAL_INPUT_NOT_IN_CONTRACT:" in message):
        return ("A study input in the draft is missing or differs from the confirmed scope. "
                "Check the inputs before using this SQL.")
    if message.startswith("Repair proposal was not accepted"):
        return ("The proposed correction did not pass verification. "
                "Your saved SQL is unchanged. Review the checks before using it.")
    if reason in {
        "CREDENTIAL_WINDOW_TOO_SHORT", "GOOGLE_CLI_SIGN_IN_REQUIRED", "GOOGLE_ADC_SIGN_IN_REQUIRED",
    }:
        return (
            "Renew your Google session with gcloud auth login --update-adc in Terminal "
            "or PowerShell. Then return to this saved request and continue. "
            "Your completed work is saved."
        )
    return reason


def _show_missing_requirements(result: dict) -> None:
    reason = str(result.get("stop_reason") or "").removeprefix("Error: ")
    prefix = "Plan contract invalid:"
    if not reason.startswith(prefix):
        return
    # Resolve identifiers only against this saved scope. Never redisplay the
    # rejected proposal or use a newer version's requirement descriptions.
    missing = {part.partition(":")[2] for part in reason[len(prefix):].strip().split(";")
               if part.startswith("REQUIREMENT_OMITTED:")}
    scope = (result.get("contract") or {}).get("requirements", result.get("requirements"))
    details = {r["id"]: r["statement"] for r in scope or []
               if isinstance(r, dict) and r.get("id") in missing and r.get("statement")}
    if details:
        with ui.expansion(f"Missing from the proposed plan ({len(details)})").classes("w-full"):
            for key, statement in details.items():
                ui.label(f"{key} · {statement}")


def repair_notice(result: dict) -> str | None:
    """Do not display old repair findings against a different SQL or scope."""
    hold = result.get("repair_hold")
    packages = result.get("packages")
    if (not isinstance(hold, dict) or hold.get("schema") != "case360_repair_hold/1"
            or not packages or result.get("execution_status") not in {"FAILED", "INTERRUPTED"}):
        return None
    parent = packages[-1].get("package_sha256")
    contract = result.get("contract")
    if not isinstance(contract, dict) or not isinstance(parent, str):
        return None
    raw = json.dumps(contract, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    if (not re.fullmatch("[a-f0-9]{64}", parent) or hold.get("base_package_sha256") != parent
            or hold.get("contract_sha256") != hashlib.sha256(raw.encode()).hexdigest()):
        return None
    passed, lost = hold.get("lost_pass"), hold.get("no_longer_testable")
    if any(type(n) is not int or n < 0 for n in (passed, lost)):
        return None
    details = ["The proposed correction was not applied. Your saved SQL is unchanged."]
    if passed:
        details.append(f"The proposal lost confirmation for {passed} previously passing " +
                       ("check." if passed == 1 else "checks."))
    if lost:
        details.append(f"The beta could no longer test {lost} earlier " +
                       ("failure." if lost == 1 else "failures."))
    if hold.get("selection_unverified") is True:
        details.append("The change to who qualifies could not be verified. "
                       "Check the cohort filters and supporting evidence.")
    elif hold.get("unchanged") is True:
        details.append("The proposal repeated the existing SQL and inputs.")
    else:
        details.append("Review the checks and outstanding requirements.")
    return " ".join(details)


def partial_requirements(result: dict) -> list[str]:
    """Use the engine's persistent gaps, even if a model declares all items covered."""
    if not result.get("packages"):
        return []
    plan = result.get("requirement_plan") or {}
    partial = result.get("partial_draft") or plan.get("partial_draft") or {}
    declared = result["packages"][-1].get("package", {}).get("unresolved_requirements", [])
    ids = [*partial.get("requirement_ids", []), *(declared or [])]
    for row in result.get("unresolved_obligations") or []:
        if isinstance(row, dict) and row.get("kind") in {"required_filter", "required_predicate"}:
            ids.extend(row.get("requirement_ids") or [])
    return list(dict.fromkeys(rid for rid in ids if isinstance(rid, str) and rid.strip()))


def _show_partial(result: dict) -> None:
    ids = partial_requirements(result)
    if not ids:
        return
    text = {
        row["id"]: row.get("statement", "")
        for row in (result.get("contract") or {}).get("requirements", [])
        if isinstance(row, dict) and row.get("id")
    }
    with ui.column().classes("w-full gap-2 rounded-lg border border-amber-300 bg-amber-50 p-4"):
        ui.label("Partial SQL draft · Hold").classes("font-semibold text-amber-950")
        ui.label(
            "Some criteria are unverified. The SQL may include the wrong people "
            "or return incorrect counts. "
            "A dry run checks compilation only."
        ).classes("text-amber-950")
        with ui.expansion(f"Criteria to check · {len(ids)}").classes("w-full"):
            for rid in ids:
                criterion = text.get(rid, "").split("Analyst answer: ")[-1]
                ui.label(f"{rid} · {criterion}" if criterion else rid).classes(
                    "font-medium break-words"
                )
                reasons = dict.fromkeys(
                    row["reason"] for row in result.get("unresolved_obligations") or []
                    if isinstance(row, dict) and rid in (row.get("requirement_ids") or [])
                    and isinstance(row.get("reason"), str) and row["reason"].strip()
                )
                for reason in reasons:
                    ui.label(reason).classes("text-sm break-words")
            ui.label(
                "Check Pending for source details and Evidence for the records "
                "used to build this draft."
            )


def render_first_draft(result: dict) -> None:
    package = result["packages"][0]
    _show_partial(result)
    ui.label("First SQL draft · independent review pending")
    render_patient_checks(result)
    ui.code(package["package"]["cohort"]["sql"], language="sql")
    for delivery in package.get("deliveries", []):
        if delivery.get("sql"):
            with ui.expansion(delivery["id"]):
                ui.code(delivery["sql"], language="sql")


def requirement_rows(result: dict) -> list[dict]:
    contract = result.get("contract", {})
    requirements = contract.get("requirements", result.get("requirements", []))
    sources = {r["id"]: r for r in contract.get("sources", [])}
    centers_text = sources.get("CENTERS", {}).get("excerpt", "")
    matrix = result.get("field_matrix", [])
    centers = ([c for c in ("SHC", "LPCH") if c in centers_text]
               or [c for c in ("SHC", "LPCH")
                   if any(str(row.get("site", "")).upper() == c for row in matrix)]
               or ["Unspecified"])
    rows = []
    for requirement in requirements:
        matches = [r for r in matrix if r.get("requirement_id") == requirement["id"]]
        for center in centers:
            selected = [r for r in matches if str(r.get("site", "")).upper() == center]
            if not selected:
                selected = [{"field": None, "status": "NOT_VERIFIED", "candidates": []}]
            for field in selected:
                candidates = field.get("candidates", [])
                rows.append({"key": str(len(rows)), "requirement": requirement["id"],
                    "statement": requirement["statement"],
                    "field": field.get("field") or "Not specified",
                    "center": center, "status": field.get("status", "NOT_VERIFIED"),
                    "sources": (", ".join(r.get("table", "") for r in candidates)
                                or "Not established"),
                    "grain": field.get("grain") or "Unconfirmed", "detail": field,
                    "citations": requirement.get("source_refs", [])})
        for field in matches:
            if field.get("kind") in {"contract_clause", "interpreted_contract_clause"}:
                rows.append({"key": str(len(rows)), "requirement": requirement["id"],
                    "statement": requirement["statement"],
                    "field": field.get("field") or "Contract clause",
                    "center": "Applicability unconfirmed", "status": field.get("status"),
                    "sources": "See clause evidence", "grain": field.get("grain") or "Unconfirmed",
                    "detail": field, "citations": requirement.get("source_refs", [])})
    return rows


def bundle_zip(bundle: dict) -> bytes:
    if bundle.get("schema") != "case360_review_bundle/1":
        raise ValueError("Unsupported export bundle.")
    if not {"README.md", "provenance.json", "pending.json"} <= bundle["files"].keys():
        raise ValueError("The export is missing provenance or pending decisions.")
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in bundle["files"].items():
            if (name.startswith(("/", "\\")) or "\\" in name or ":" in name
                    or any(part in {"", ".", ".."} for part in name.split("/"))):
                raise ValueError("Unsafe export filename.")
            raw = content.encode("utf-8")
            expected = bundle["manifest"].get(name, {})
            if expected != {"sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}:
                raise ValueError("Export content changed.")
            archive.writestr(name, raw)
        archive.writestr("manifest.json", json.dumps(bundle["manifest"], indent=2))
    return output.getvalue()


def _json(value: object) -> None:
    render_json(value)


def render_result(result: dict, run_id: str | None = None, reference: dict | None = None,
                  original_actions: Callable[[], None] | None = None,
                  on_latest_validation: Callable[[dict, dict | None], None] | None = None) -> None:
    def original() -> None:
        if original_actions:
            original_actions()
        _render_original_result(result, run_id, reference)

    if run_id and reference:
        from .case360_sql_revisions import render_versions

        render_versions(result, run_id, reference, original, on_latest_validation)
    else:
        original()


def current_dry_run_status(result: dict) -> str:
    packages = result.get("packages", [])
    if not packages:
        return "Not available"
    package = packages[-1]
    validations = [v for v in result.get("validations", [])
                   if v.get("package_sha256") == package.get("package_sha256")]
    if not validations:
        return "Not verified for this SQL"
    value = validations[-1]
    cohort = value.get("cohort_check", {})
    def sha(sql: str) -> str:
        return hashlib.sha256(sql.encode()).hexdigest()
    if cohort.get("cohort_sha256") != sha(package["package"]["cohort"]["sql"]):
        return "Not verified for this SQL"
    checks = [cohort.get("objective", {}).get("dry", {})]
    for item in package.get("deliveries", []):
        checked = next((d for d in value.get("domain_checks", [])
                        if d.get("sql_sha256") == sha(item.get("sql", ""))), None)
        if not checked:
            return "Not verified for every output"
        checks.append(checked.get("objective", {}).get("dry", {}))
    if all(check.get("sent") is False for check in checks):
        return "Not submitted in this run"
    return "Passed for this SQL and all outputs" if all(
        c.get("valid") is True and c.get("sent") is True for c in checks
    ) else "Needs attention — see Checks"


def verified_saved_review(record: dict, run_id: str, package: dict, reference: dict) -> str:
    sql_hash = hashlib.sha256(package["package"]["cohort"]["sql"].encode()).hexdigest()
    if (record.get("schema") != "case360_saved_sql_review/1"
            or record.get("method") != "local_saved_checks"
            or record.get("run_id") != run_id or record.get("sql_sha256") != sql_hash
            or record.get("source_artifact_sha256") != reference["sha256"]
            or record.get("package_sha256") != package["package_sha256"]):
        raise ValueError("The saved review belongs to a different SQL version.")
    return sql_hash


def _input_status(record: dict, package: dict) -> tuple[list[str], bool]:
    """Check this version's cohort and outputs, including pre-upgrade reports."""
    registers = [("Cohort selection", record.get("cohort_register") or {})]
    registers.extend((f"Output · {item['id']}", item["register"])
                     for item in record.get("outputs", []) if item.get("register"))
    affected = []
    linked = False
    for label, register in registers:
        if register.get("valid") is False or register.get("errors"):
            missing = {
                e.partition(":")[2] for e in register.get("errors", [])
                if re.fullmatch(r"EXTERNAL_INPUT_NOT_IN_CONTRACT:[A-Za-z_][A-Za-z0-9_]{0,127}", e)
            }
            if missing:
                label += " · Missing input " + ", ".join(sorted(missing))
            affected.append(label)
        elif register.get("valid") and any(p.get("name") == "case360_study_rows"
                                            for p in register.get("parameters", [])):
            linked = True
    # Older local checks compared names only, even when the original package
    # explicitly rejected the declaration. A later check cannot erase that.
    if not affected and any(error.startswith("EXTERNAL_INPUT_NOT_IN_CONTRACT:")
                            for error in package.get("errors", [])):
        affected.append("Saved draft")
    return affected, bool(record.get("study_list") and linked and not affected)


def render_saved_sql_review(result: dict, run_id: str, reference: dict) -> None:
    """Show the local verdict for the exact original package that stopped in review."""
    package = result["packages"][-1]
    current = _latest_contrasts(result)
    with ui.column().classes("w-full gap-1") as notices:
        _render_contrasts(current, package)
    client = session.client()
    if "review_saved_sql" not in getattr(client, "capabilities", ()):
        return
    panel = ui.column().classes("w-full gap-2")

    async def load() -> None:
        if panel.is_deleted:
            return
        panel.clear()
        with panel:
            message = ui.label("Checking the saved SQL and its evidence…").props("role=status")
        try:
            saved = await client.request("review_saved_sql", {
                "artifact_sha256": reference["sha256"], "package_sha256": package["package_sha256"],
            }, run_id=run_id)
            # Navigation removes the panel. A newer check also removes this
            # particular message, even when it reuses the same panel.
            if message.is_deleted:
                return
            record = await client.artifact(run_id, saved["artifact"])
            sql_hash = verified_saved_review(record, run_id, package, reference)
        except (RuntimeError, ValueError, OSError, TimeoutError) as error:
            if message.is_deleted:
                return
            message.text = "Could not verify the saved SQL review. " + str(error)
            with panel:
                ui.button("Retry saved checks", on_click=load)
            return
        if message.is_deleted:
            return
        affected, linked = _input_status(record, package)
        message.text = ("Saved SQL review · Hold" if record["status"] == "HOLD" or affected
                        else "Saved SQL review · Saved study checks passed")
        message.classes("text-lg font-semibold")
        with panel:
            rows = record["requirements"]
            tested = sum(r["status"] == "saved study checks passed" for r in rows)
            failed = sum(r["status"] == "failed check" for r in rows)
            unit = "requirement" if len(rows) == 1 else "requirements"
            pending = len(rows) - tested - failed
            ui.label(f"Local checks · SQL version {package['version']} · {len(rows)} {unit} · "
                     f"{tested} passed · {failed} failed · {pending} awaiting evidence")
            if affected:
                ui.label(
                    "The draft could not be matched to the confirmed inputs. "
                    "Check the attached file and confirmed requirements before using the SQL."
                ).classes("text-amber-900").props("role=status")
                for label in dict.fromkeys(affected):
                    ui.label(label)
            elif linked:
                ui.label("The attached study list is registered for this SQL.")
            if record["prior_reviews_for_package"] == 0:
                ui.label("Local checks are separate from the independent review. "
                         "No complete report is recorded for this version.")
            if discovery := record.get("reviewer_discovery"):
                ui.label(f"Recovered {discovery['observations']} observations from "
                         f"{discovery['completed_rounds']} rounds of reviewer searches.")
            # The local review may supplement an older report with the draft's
            # own evidence. Keep the existing warnings until verification succeeds.
            recovered = record.get("condition_contrasts")
            if (not notices.is_deleted and isinstance(recovered, dict) and recovered != current and
                    recovered.get("schema") == "case360_condition_contrasts/1"):
                notices.clear()
                with notices:
                    _render_contrasts(recovered, package)
            for output in record["outputs"]:
                if output["all_null_fields"]:
                    ui.label(f"{output['id']} returns NULL in every checked branch for "
                             + ", ".join(output["all_null_fields"]) + ".")
            with ui.expansion("Review findings and evidence").classes("w-full"):
                ui.label(f"Cohort SQL SHA-256 {sql_hash}")
                for output in record["outputs"]:
                    ui.label(output["id"]).classes("font-semibold")
                    ui.label(f"{output['referenced_columns_checked']} column references checked. "
                             f"Saved BigQuery dry run: {output['saved_dry_run']}.")
                for row in rows:
                    ui.label(f"{row['id']} · {row['status']}").classes("font-semibold")
                    ui.label(row["statement"])
                    if row["linked_outputs"]:
                        ui.label("Related outputs: " + ", ".join(row["linked_outputs"]))
                    if row["failed_checks"]:
                        ui.label("Failed checks: " + ", ".join(row["failed_checks"]))
                ui.button("Download saved review", on_click=lambda: ui.download(
                    json.dumps(record, indent=2).encode(), "saved-sql-review.json",
                    media_type="application/json"))

    ui.timer(0, load, once=True)


def pending_filter_sources(result: dict) -> dict[str, dict]:
    """Group verified dependency reports for the analyst. Keep the full record below."""
    if result.get("scope_confirmation_required"):
        return {}
    pending = {}
    for row in result.get("unresolved_obligations") or []:
        if not isinstance(row, dict) or row.get("kind") != "required_filter":
            continue
        field, lookup = row.get("lookup_field"), row.get("lookup")
        if (row.get("status") == "NEEDS_EVIDENCE" and isinstance(field, str) and field
                and isinstance(lookup, dict) and isinstance(lookup.get("status"), str)):
            pending.setdefault(field, lookup)
    return pending


def _render_lookup_origin(lookup: dict) -> None:
    """Distinguish a definition in the source repository from a deployed code mapping."""
    sample = lookup.get("lookup_examples_only")
    if isinstance(sample, dict) and sample.get("status") == "EXAMPLES_ONLY":
        with ui.expansion("Dated code examples for the analyst").classes("w-full"):
            ui.label("These examples may include values to exclude. Verify the link, "
                     "coverage and dates before choosing a filter.")
            ui.label(f"{sample.get('physical_table')} · {sample.get('observed_at')}").classes(
                "text-sm break-all")
            target = f"{sample.get('catalog')}.{sample.get('key')}"
            ui.label(f"{sample.get('field')} → {target}").classes("text-sm break-all")
            evidence = sample.get("evidence") or {}
            if evidence.get("possible_label_only"):
                ui.label("The schema suggests a matching label. The relationship is unconfirmed.")
            if epic := evidence.get("epic"):
                ui.label(f"Epic {epic['epic_snapshot']} · {epic['relationship_id']}")
            if starr := evidence.get("starr"):
                join = starr["join"]
                ui.label(f"STARR {starr['revision'][:12]} · {join['path']} · line {join['line']}")
                ui.label("Deployment of this version is unconfirmed.")
            for code, label in sample.get("examples", []):
                ui.label(f"{code} · {label}").classes("text-sm break-words")
    if isinstance(lookup.get("possible_label"), str):
        ui.label("Possible label in the same table. Check how it relates to the code.")
        ui.label(lookup["possible_label"]).classes("break-all text-sm")
    source = lookup.get("projection")
    if not isinstance(source, dict) or not source.get("field") or not source.get("revision"):
        return
    ui.label("The STARR definition reads this field from Clarity. "
             "Check the deployed version before using these values.")
    ui.label(str(source["field"])).classes("break-all text-sm")
    join = source.get("join")
    if isinstance(join, dict) and join.get("field") and join.get("key"):
        ui.label("This field contains a label. Check the code used to look it up.")
        ui.label(f"{join['field']} → {join['key']}").classes("break-all text-sm")
    note = {
        "IMPORTED": "This snapshot has a dictionary for the Clarity field. "
                    "Its codes still need verification for the derived field.",
        "MISSING_CATALOG": "This snapshot lacks the code list linked to the Clarity field.",
        "AMBIGUOUS_LOOKUP": "Several dictionaries may apply. Verify the link for this site.",
    }.get(source.get("lookup_status"))
    if note:
        ui.label(note)
    for item in source.get("catalogs") or []:
        if isinstance(item, dict) and item.get("catalog"):
            ui.label(str(item["catalog"])).classes("break-all text-sm")
    ui.label(f"STARR revision {source['revision']}").classes("break-all text-xs")
    for entry in [*(source.get("citations") or []), join]:
        if isinstance(entry, dict) and entry.get("path"):
            line = f" · line {entry['line']}" if entry.get("line") else ""
            ui.label(f"{entry['path']}{line}").classes("break-all text-xs")


def _render_filter_sources(sources: dict[str, dict], *, saved_sql: bool = False) -> None:
    explanations = {
        "MISSING_CATALOG": "The local resources lack codes and labels for this reference table.",
        "AMBIGUOUS_LOOKUP": "Several reference tables could apply. Check which one to use.",
        "MISSING_EPIC_DEFINITION": "The local Epic documentation does not cover this table.",
        "MISSING_SOURCE_COLUMN": "The local schema does not contain this field.",
        "IMPORTED": "The available definitions are incomplete or conflict with each other.",
        "OUTSIDE_CLARITY": "This source needs its own verified code mapping.",
        "NO_DOCUMENTED_LOOKUP": "No code list could be verified for this field at this site.",
    }
    with ui.column().classes("c360-card w-full gap-3"):
        ui.label("Source verification needed").classes("c360-card-title")
        if saved_sql:
            ui.label("The saved SQL is available for review. Check these source mappings "
                     "before relying on the affected filters.")
        else:
            ui.label("Your study answers are saved. The beta could not verify which stored values "
                     "match the study rules. No SQL was drafted in this attempt.")
        ui.label("Check the source details before retrying. The researcher does not need "
                 "to supply database codes.")
        with ui.expansion(f"Source details for the analyst · {len(sources)}").classes("w-full"):
            for field, lookup in sources.items():
                ui.label(field).classes("font-medium break-all")
                ui.label(explanations.get(lookup["status"], "Check the saved source evidence."))
                _render_lookup_origin(lookup)
                for item in lookup.get("options") or []:
                    if isinstance(item, dict) and item.get("catalog"):
                        ui.label(str(item["catalog"])).classes("break-all text-sm")
                note = lookup.get("field_note")
                if isinstance(note, dict) and note.get("epic_snapshot"):
                    ui.label(f"Epic field note · {note['epic_snapshot']}").classes(
                        "text-sm font-medium break-all")
                    if isinstance(note.get("description"), str):
                        ui.label(note["description"]).classes("text-sm break-words")
                    ui.label("Check the referenced fields against the study definition.")
                    for target in note.get("references") or []:
                        if isinstance(target, str):
                            ui.label(target).classes("break-all text-sm")
                    if note.get("additional_references"):
                        ui.label("The full Epic note lists additional fields.")
                key = lookup.get("related_key")
                if isinstance(key, dict) and key.get("field") and key.get("epic_snapshot"):
                    ui.label(f"Related key · Epic {key['epic_snapshot']}").classes(
                        "text-sm font-medium break-all")
                    ui.label(str(key["field"])).classes("break-all text-sm")
                    ui.label("The relationship does not establish eligible values.")


def _latest_contrasts(result: dict) -> dict | None:
    packages = result.get("packages") or []
    if not packages or not (key := packages[-1].get("package_sha256")):
        return None
    for validation in reversed(result.get("validations") or []):
        if validation.get("package_sha256") == key:
            checks = (validation.get("semantic") or {}).get("checks") or {}
            return checks.get("condition_contrasts")
    return None


def _delivery_hashes(package: dict | None) -> dict[str, str]:
    checks = {}
    for delivery in (package or {}).get("deliveries", []):
        sql = delivery.get("sql")
        if isinstance(sql, str) and sql and delivery.get("id"):
            digest = hashlib.sha256(sql.encode()).hexdigest()
            if digest == delivery.get("sql_sha256"):
                checks[delivery["id"]] = digest
    return checks


def _field_usage(report: dict, package: dict | None) -> list[dict]:
    """Bind each warning to the bytes of the delivery the analyst is viewing."""
    checks = _delivery_hashes(package)
    return [row for row in report.get("unresolved_field_usage") or []
            if isinstance(row, dict) and row.get("table") and row.get("delivery_id") in checks
            and row.get("sql_sha256") == checks[row["delivery_id"]]
            and (row.get("not_referenced") or row.get("null_test_only"))]


def _dictionary_pairs(report: dict, package: dict | None) -> list[dict]:
    """Treat optional comparisons as evidence for a particular delivery, never a verdict."""
    pairs = report.get("dictionary_pairs")
    if not package or not isinstance(pairs, list):
        return []
    if "package_sha256" in report and report["package_sha256"] != package.get("package_sha256"):
        return []
    hashes = _delivery_hashes(package)
    safe = []
    for row in pairs:
        if not isinstance(row, dict) or row.get("status") != "UNCHANGED_ON_SYNTHETIC_PAIR":
            continue
        key = row.get("delivery_id")
        if (not isinstance(key, str) or key not in hashes or row.get("sql_sha256") != hashes[key]
                or row.get("rows_each") != 1 or row.get("site") not in ("SHC", "LPCH")
                or row.get("reason") not in ("NULL_TEST_ONLY", "NOT_REFERENCED")
                or not all(isinstance(row.get(k), str) and row[k]
                           for k in ("field", "catalog", "observed_at", "check_id"))
                or not isinstance(row.get("requirement_ids"), list) or not row["requirement_ids"]
                or not all(isinstance(x, str) and x for x in row["requirement_ids"])
                or not isinstance(row.get("same_counts"), dict)
                or not all(type(v) is int for v in row["same_counts"].values())):
            continue
        digests = row.get("pair_sha256")
        if (not isinstance(digests, list) or len(digests) != 2 or digests[0] == digests[1]
                or not all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h)
                           for h in digests)):
            continue
        left, right = row.get("first"), row.get("second")
        if not all(isinstance(x, dict) and all(isinstance(x.get(k), str) and x[k]
                   for k in ("code", "label")) for x in (left, right)):
            continue
        if left["code"] != right["code"] and left["label"] != right["label"]:
            safe.append(row)
    return safe


def _output_gaps(
    report: dict, package: dict | None, key: str, reasons: tuple[str, ...], field: str,
) -> list[dict]:
    """Display trace gaps only for the affected SQL bytes and linked requirements."""
    rows = report.get(key)
    if not package or not isinstance(rows, list) or not rows:
        return []
    if report.get("package_sha256", package.get("package_sha256")) != package.get("package_sha256"):
        return []
    hashes = _delivery_hashes(package)
    linked = {d["id"]: d.get("requirement_ids")
              for d in package.get("deliveries", []) if d.get("id")}
    valid = {}
    for row in rows:
        if (not isinstance(row, dict) or row.get("status") != "UNKNOWN"
                or row.get("reason") not in reasons):
            continue
        target, source = row.get("delivery_id"), row.get("table")
        columns, ids = row.get(field), row.get("requirement_ids")
        if (
            not isinstance(target, str) or target not in hashes
            or hashes[target] != row.get("sql_sha256")
            or not isinstance(source, str)
            or not re.fullmatch(r"[\w-]+(?:\.[\w-]+){0,2}", source, re.ASCII)
            or not re.fullmatch("[0-9a-f]{64}", str(row.get("observation_sha256")))
            or not isinstance(columns, list) or not columns
            or not all(isinstance(c, str) and re.fullmatch(r"[A-Za-z_]\w{0,127}", c, re.ASCII)
                       for c in columns)
            or not isinstance(ids, list) or not ids or not isinstance(linked.get(target), list)
            or not all(isinstance(k, str) and k and k in linked[target] for k in ids)
        ):
            continue
        if key == "state_gaps" and (
            not isinstance(row.get("family"), str)
            or row["family"] not in _STATE_EXAMPLES
            or not isinstance(row.get("usage"), str)
            or row["usage"] not in _STATE_USE
            or (row["reason"] == "EVENT_STATUS_RESTRICTED") != (row["usage"] == "RESTRICTED")
        ):
            continue
        fingerprint = (target, source, tuple(columns), tuple(ids), row["observation_sha256"])
        if key == "state_gaps":
            fingerprint += (row["family"], row["usage"])
        valid[fingerprint] = row
    return list(valid.values())


def _window_gaps(report: dict, package: dict | None) -> list[dict]:
    return _output_gaps(
        report, package, "window_gaps", ("EVENT_WINDOW_NOT_TRACED",), "date_columns",
    )


_STATE_EXAMPLES = {
    "results": "a final result and a preliminary result",
    "administrations": "a dose given and a dose held",
    "visits": "a completed visit and a canceled visit",
    "collections": "a collected sample and an order awaiting collection",
    "deliveries": "a delivered item and a returned item",
    "payments": "a settled payment and a declined payment",
    "inspections": "a completed inspection and a scheduled inspection",
}


_STATE_USE = {
    "DISPLAY_ONLY": "Reads the status without using it to select records",
    "NOT_READ": "Does not read these status fields",
    "RESTRICTED": "Filters by status although the study asks for every status",
}


def _state_gaps(report: dict, package: dict | None) -> list[dict]:
    return _output_gaps(
        report, package, "state_gaps", ("EVENT_STATUS_NOT_TRACED", "EVENT_STATUS_RESTRICTED"),
        "status_columns",
    )


def _render_state_gaps(rows: list[dict]) -> None:
    if not rows:
        return
    ui.label("Check which events count").classes("font-semibold")
    ui.label("Some records may be counted or left out by mistake. "
             "Verify how this site records each status before using the draft.")
    for family in dict.fromkeys(row["family"] for row in rows):
        ui.label(f"Compare {_STATE_EXAMPLES[family]} for the same participant. "
                 "Check both the individual records and the totals.").classes("font-medium")
        for row in rows:
            if row["family"] != family:
                continue
            label = _STATE_USE[row["usage"]]
            ui.label(f"{row['delivery_id']} · {label}.").classes("break-words")
            ui.label(f"{row['table']} · {', '.join(row['status_columns'])} · "
                     f"Requirements {', '.join(row['requirement_ids'])} · "
                     f"SQL {row['sql_sha256'][:12]} · "
                     f"Schema {row['observation_sha256'][:12]}").classes(
                "text-xs text-slate-600 break-all"
            )


def _render_window_gaps(rows: list[dict]) -> None:
    if not rows:
        return
    ui.label("Check the study period").classes("font-semibold")
    ui.label("These outputs may include records outside the agreed dates. "
             "Sorting by date or filtering another output does not limit which records count.")
    ui.label("Check the event date against the study rules. "
             "Compare two records for one participant, "
             "one just inside the period and one just outside.")
    for row in rows:
        ui.label(f"{row['delivery_id']} · {row['table']}").classes("font-medium break-all")
        ui.label(f"Dates read without a matching time filter: {', '.join(row['date_columns'])}. "
                 "Confirm which date represents the event.").classes("break-words")
        ui.label(f"Requirements {', '.join(row['requirement_ids'])} · "
                 f"SQL {row['sql_sha256'][:12]} · "
                 f"Schema {row['observation_sha256'][:12]}").classes("text-xs text-slate-600")


def _event_dates(report: dict, package: dict | None) -> list[dict]:
    """Show date evidence only for this delivery, with a complete row inventory."""
    rows = report.get("event_dates")
    if not package or not isinstance(rows, list) or len(rows) > 6:
        return []
    if "package_sha256" in report and report["package_sha256"] != package.get("package_sha256"):
        return []
    hashes = _delivery_hashes(package)
    tallies = {"missing_column", "null_date", "invalid_date", "same_day", "different_days"}
    for item in rows:
        if not isinstance(item, dict) or item.get("status") != "CHECK_EVENT_DATE":
            return []
        target, counts = item.get("delivery_id"), item.get("coverage")
        keys = item.get("requirement_ids")
        if (
            not isinstance(target, str)
            or target not in hashes
            or hashes[target] != item.get("sql_sha256")
            or not isinstance(keys, list)
            or not keys
            or not all(isinstance(k, str) and k for k in keys)
            or not all(isinstance(item.get(k), str) and item[k] for k in ("epic_snapshot", "table"))
            or not re.fullmatch("[0-9a-f]{64}", str(item.get("observation_sha256")))
            or not isinstance(counts, dict)
            or set(counts) != tallies | {"fixtures", "rows"}
            or not all(type(n) is int and n >= 0 for n in counts.values())
            or counts["fixtures"] > counts["rows"]
            or bool(counts["fixtures"]) != bool(counts["rows"])
            or sum(counts[k] for k in tallies) != counts["rows"]
        ):
            return []
        a, b = item.get("planned"), item.get("alternative")
        if not all(
            isinstance(field, dict)
            and field.get("type") in ("DATE", "DATETIME")
            and isinstance(field.get("column"), str)
            and re.fullmatch("[a-z_][a-z0-9_]{0,127}", field["column"])
            and isinstance(field.get("description"), str)
            and 0 < len(field["description"]) <= 320
            for field in (a, b)
        ):
            return []
        if a["column"] == b["column"] or a["type"] != b["type"]:
            return []
    return rows


def render_event_dates(rows: list[dict]) -> None:
    if not rows:
        return
    ui.label("Check which date determines eligibility").classes("font-semibold")
    for item in rows:
        planned, other, coverage = item["planned"], item["alternative"], item["coverage"]
        ui.label(f"The SQL reads {planned['column']}. The study wording also matches "
                 f"{other['column']}, which the SQL does not read.").classes("break-all")
        if not coverage["different_days"]:
            ui.label("No passing whole-query test compared these dates on different days.")
        with ui.expansion("Compare date definitions and test coverage").classes("w-full"):
            for field in (planned, other):
                ui.label(field["column"]).classes("font-semibold break-all")
                ui.label(field["description"]).classes("text-sm")
            ui.label(f"Synthetic tests with rows from this table · {coverage['fixtures']}")
            ui.label(
                f"Rows missing a column · {coverage['missing_column']}   "
                f"Null date · {coverage['null_date']}   Invalid date · {coverage['invalid_date']}"
            )
            ui.label(
                f"Same day · {coverage['same_day']}   Different days · {coverage['different_days']}"
            )
            ui.label(
                "Compare the study definition with the source. Test dates on opposite sides of "
                "a boundary and a missing date. Synthetic rows do not establish "
                "completeness in the hospital data."
            )
            ui.label("Study requirements · " + ", ".join(item["requirement_ids"]))
            ui.label(
                f"{item['table']} · Epic {item['epic_snapshot']} · SQL {item['sql_sha256'][:12]}"
            ).classes("text-sm break-all")


def render_dictionary_pairs(rows: list[dict]) -> None:
    if not rows:
        return
    ui.label("Changing a code left the result unchanged").classes("font-semibold")
    ui.label("The same SQL returned the same row in both local tests. Check whether the "
             "study requires a different result. These tests use synthetic data only.")
    for row in rows:
        a, b = row["first"], row["second"]
        label = f"{a['label']} ({a['code']}) → {b['label']} ({b['code']})"
        with ui.expansion(label).classes("w-full"):
            ui.label("The SQL only checks whether this field is empty."
                     if row["reason"] == "NULL_TEST_ONLY" else
                     "The SQL does not read this field.")
            if row.get("input_added"):
                ui.label("The saved example lacked this field. Both tests added it.")
            for column, value in row["same_counts"].items():
                ui.label(f"{column} · {value} in both tests").classes("text-sm break-all")
            ui.label("Study requirements · " + ", ".join(row["requirement_ids"]))
            ui.label(f"{row['field']} · {row['catalog']} · {row['observed_at'][:10]}").classes(
                "text-sm break-all")
            if row.get("deployment_verified") is False:
                ui.label("The STARR definition is documented. Deployment is unconfirmed.")
            ui.label(f"{row['delivery_id']} · SQL {row['sql_sha256'][:12]} · "
                     f"{row['check_id']}").classes("text-sm break-all")


def _render_field_usage(rows: list[dict]) -> None:
    if not rows:
        return
    ui.label("The draft lists possible sources for unresolved rules. "
             "Check which field actually decides each rule. Some fields are alternatives.")
    for row in rows:
        ui.label(f"{row['delivery_id']} · {row['table']}").classes("text-sm font-medium break-all")
        if fields := row.get("null_test_only"):
            ui.label("The SQL only checks whether a value is present. "
                     "It treats any two non-null values alike.")
            ui.label(", ".join(fields)).classes("text-sm break-all")
        if fields := row.get("not_referenced"):
            ui.label("The SQL does not read these fields. Differences in them alone "
                     "cannot change this result.")
            ui.label(", ".join(fields)).classes("text-sm break-all")


def render_study_list_check(check: dict | None, package: dict | None) -> None:
    """Show local observations only for the exact source file and cohort SQL."""
    if check is None:
        return
    cohort = ((package or {}).get("package") or {}).get("cohort") or {}
    sql = cohort.get("sql")
    bound = [x["local_study_list"].get("sha256") for x in cohort.get("external_inputs") or []
             if isinstance(x, dict) and x.get("name") == "case360_study_rows"
             and isinstance(x.get("local_study_list"), dict)]
    vocabulary = {"ZERO_ONE": "0 / 1", "TRUE_FALSE": "true / false",
                  "YES_NO": "yes / no", "Y_N": "Y / N"}
    fields = check.get("fields") if isinstance(check, dict) else None
    if (not isinstance(fields, list) or not 1 <= len(fields) <= 64 or not isinstance(sql, str)
            or not sql or hashlib.sha256(sql.encode()).hexdigest() != check.get("cohort_sha256")
            or not re.fullmatch(r"[0-9a-f]{64}", str(check.get("source_sha256")))
            or bound != [check["source_sha256"]]
            or not all(isinstance(row, dict) and isinstance(row.get("name"), str)
                       and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,127}", row["name"])
                       and isinstance(row.get("encoding"), str) and row["encoding"] in vocabulary
                       and row.get("tests") in ([], ["PRESENCE"], ["VALUE_TEST"],
                                                ["PRESENCE", "VALUE_TEST"])
                       for row in fields)):
        ui.label("The study list check could not be verified for this SQL draft.")
        return
    ui.label("Study list filters").classes("font-semibold")
    ui.label("Check each field against the study rules. Some fields may be for reporting only.")
    for row in fields:
        detail = (
            "The presence check accepts either value. Verify which one qualifies."
            if row["tests"] == ["PRESENCE"] else
            "The SQL compares a value. Verify that the correct side qualifies."
            if "VALUE_TEST" in row["tests"] else
            "No simple filter could be verified. Inspect the SQL if this field affects eligibility."
        )
        ui.label(f'{row["name"]} ({vocabulary[row["encoding"]]}) · {detail}')
    if check.get("more_fields"):
        ui.label("Additional two-value fields were outside this check.")


def _render_contrasts(report: dict | None, package: dict | None = None) -> None:
    """Keep study questions separate from gaps in the analyst's evidence."""
    if not isinstance(report, dict) or report.get("schema") != "case360_condition_contrasts/1":
        return
    render_study_list_check(report.get("study_list"), package)
    reasons = {
        "NO_EXAMPLES": "No passing example covers the related requirements yet.",
        "NO_INPUT": "The passing examples contain no recorded value for this field.",
        "SINGLE_VALUE": "The passing examples use only one value for this field.",
        "UNBOUND_VALUES": "The examples use several values. Check which local values qualify.",
        "PREDICATE_UNVERIFIED": "Check whether the SQL applies the required filter.",
        "NO_VERIFIED_ALTERNATIVE": "A second documented value is needed for this test.",
        "UNBOUND_COUNT": "Identify which returned count this rule should change.",
        "NO_ISOLATED_POSITIVE": "A qualifying example that isolates this rule is missing.",
        "CONTROL_UNVERIFIED": "The local test could not verify the alternative value.",
        "MEMBERSHIP_UNCHANGED": "Changing the category did not remove the participant.",
        "COUNT_UNCHANGED": "Changing the category did not change the requested count.",
        "COUNT_OR_ROW_NOT_PRESERVED": "Expected the same row with only this count at zero.",
    }
    pending = [item for item in report.get("items", []) if item.get("status") != "PASS"]
    unbound = report.get("unbound_fields") or []
    usage = _field_usage(report, package)
    pairs = _dictionary_pairs(report, package)
    dates = _event_dates(report, package)
    gaps = _window_gaps(report, package)
    states = _state_gaps(report, package)
    if not any((pending, unbound, usage, pairs, dates, gaps, states)):
        return
    routes = report.get("source_routes") or {}
    original = routes.get("status") == "ORIGINAL_SNAPSHOT"
    sources = (routes.get("fields") or {}) if original else {}
    with ui.column().classes("w-full gap-1"):
        ui.label("Filters to check before using this draft").classes("font-semibold")
        ui.label("Check who qualifies separately from what counts for each participant.")
        _render_window_gaps(gaps)
        _render_state_gaps(states)
        render_event_dates(dates)
        render_dictionary_pairs(pairs)
        if usage:
            with ui.expansion("How the SQL uses the proposed fields").classes("w-full"):
                _render_field_usage(usage)
        if not pending and not unbound:
            return
        with ui.expansion("See the evidence for each filter").classes("w-full"):
            for rows, title in [(pending, "Study rules"), (unbound, "Possible fields to verify")]:
                if not rows:
                    continue
                ui.label(title).classes("font-semibold")
                if rows is unbound and original:
                    ui.label("Source details reflect the snapshot used for this draft.")
                elif rows is unbound and routes.get("status") == "UNVERIFIED_ORIGINAL_SOURCES":
                    ui.label("The original source snapshot could not be verified. "
                             "Check the mappings before relying on the filters.")
                for item in rows:
                    path = f"{item.get('table', '')}.{item.get('column', '')}"
                    lookup = sources.get(path) if rows is unbound else None
                    if column := item.get("output_column"):
                        path += f" → {column}"
                    ui.label(path).classes("break-all")
                    ui.label(reasons.get(item.get("reason"), "Check the local source evidence."))
                    if isinstance(lookup, dict):
                        _render_lookup_origin(lookup)
                if rows is unbound:
                    ui.label("Confirm the mapping for this site before choosing codes. "
                             "These fields are suggestions for the analyst.")


def partial_source_review(result: dict) -> dict | None:
    """Show only the decision bound to the latest, unchanged package."""
    report = result.get("partial_evidence_review")
    packages = result.get("packages")
    if not isinstance(report, dict) or not packages or result.get("quality_status") != "HOLD":
        return None
    try:
        body = {k: v for k, v in report.items() if k != "report_sha256"}
        raw = json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                         allow_nan=False).encode()
        ids = {r["id"] for r in result["requirements"]}
        pending = body["pending_evidence"]
        if (hashlib.sha256(raw).hexdigest() != report["report_sha256"]
                or body["schema"] != "case360_partial_evidence_review/1"
                or body["verdict"] != "HOLD" or body["review_complete"] is not False
                or not re.fullmatch("[0-9a-f]{64}", body["package_sha256"])
                or body["package_sha256"] != packages[-1]["package_sha256"]
                or not isinstance(pending, list) or not pending
                or any(not isinstance(row["requirement_ids"], list) or not row["requirement_ids"]
                       or not set(row["requirement_ids"]) <= ids
                       or not all(isinstance(row[k], str) and row[k].strip()
                                  for k in ("question", "next_lookup")) for row in pending)
                or not isinstance(body["findings"], list)
                or any(row["requirement_id"] not in ids or not isinstance(row["finding"], str)
                       or not re.fullmatch("[0-9a-f]{64}", row["result_sha256"])
                       for row in body["findings"])):
            return None
        return body
    except (KeyError, ValueError, TypeError, IndexError, AttributeError):
        return None


def render_source_review(report: dict) -> None:
    pending = report["pending_evidence"]
    total = len(pending)
    with ui.column().classes("w-full gap-2 rounded-lg border border-amber-200 bg-amber-50 p-4"):
        ui.label("Partial source review").classes("cf-h2")
        ui.label(f"{total} source check{'s' if total != 1 else ''} still open. "
                 "The SQL draft is saved. Review these gaps before approval.")
        ui.label("These are technical checks for the analyst. Your study answers are saved.")
        with ui.expansion("Evidence to verify", value=True).classes("w-full"):
            for row in pending:
                ui.label(row["question"]).classes("font-semibold")
                ui.label("Next check · " + row["next_lookup"])
                ui.label("Requirements · " + ", ".join(row["requirement_ids"])).classes("text-xs")
        if report["findings"]:
            with ui.expansion("Preliminary observations").classes("w-full"):
                for row in report["findings"]:
                    ui.label(row["requirement_id"] + " · " + row["finding"])
                    ui.label("Source SHA256 · " + row["result_sha256"]).classes("text-xs break-all")


def _render_original_result(result: dict, run_id: str | None, reference: dict | None) -> None:
    if not result.get("execution_status"):
        ui.label("This request does not have an analysis result yet.")
        ui.link("Continue your saved request", "/case360")
        return
    pending = pending_filter_sources(result)
    sources = pending if not result.get("packages") else {}
    if sources:
        _render_filter_sources(sources)
    else:
        _show_partial(result)
        ui.label("Dry run: " + current_dry_run_status(result)).classes("cf-h2")
        if partial_source_review(result):
            ui.label("The independent review paused with open evidence checks.").classes("cf-h2")
        else:
            ui.label("Execution: " + result["execution_status"]).classes("cf-h2")
        ui.label("Quality: " + result["quality_status"]).classes("cf-h2")
        if result.get("packages"):
            ui.label("Experimental draft for human review. Compilation is not approval.")
        render_patient_checks(result)
    source_review = partial_source_review(result)
    if source_review:
        render_source_review(source_review)
    if pending_draft_receipt(result):
        ui.label("Drafting is paused until the last request's receipt is verified.")
    elif result.get("stop_reason") and not sources and not source_review and not (
        result.get("partial_draft") and result.get("execution_status") == "COMPLETED"
        and result.get("engine_stage") == "BENCHMARK_COMPLETE_WITH_GAPS"
    ):
        notice = repair_notice(result)
        if notice:
            ui.label("Correction on hold").classes("cf-h2")
            ui.label(notice).classes("text-amber-900")
        elif (result.get("packages") and result["execution_status"] in {"FAILED", "INTERRUPTED"}
              and result["stop_reason"] == "Error: The request is incompatible or incomplete."):
            # Older builds used the same error for a cancellation and an
            # invalid request. Only a separate local check can identify a safe restart.
            ui.label("Review stopped. Check the saved progress before continuing. "
                     "The SQL draft is available for inspection.").props("role=status")
            with ui.expansion("Original stop message"):
                ui.label(result["stop_reason"])
        elif result["execution_status"] == "INTERRUPTED" and result.get("packages"):
            ui.label(saved_stop_reason(str(result["stop_reason"]))).props("role=status")
        else:
            ui.label("Stopped: " + saved_stop_reason(str(result["stop_reason"])))
            _show_missing_requirements(result)
    if result.get("archived_read_only"):
        ui.label("Archived SQL · Review paused").classes("cf-h2")
        ui.label("A saved decision stays with this request. The draft is unchanged. "
                 "Execution cannot resume until the original run is verified.")
        reserved = result.get("budget", {}).get("uncertain_reservation_usd")
        if reserved:
            ui.label(f"Pending provider reservation of USD {reserved:.6f}. "
                     "No new call will be sent when you save an answer.")
    elif (run_id and reference and result.get("packages")
            and result["execution_status"] in {"FAILED", "INTERRUPTED"}):
        render_saved_sql_review(result, run_id, reference)
    elif result.get("packages"):
        _render_contrasts(_latest_contrasts(result), result["packages"][-1])
    if result.get("mode", "synthetic").startswith("synthetic"):
        ui.label("Synthetic evidence and responses.")
    if not sources:
        ui.label("Judge evaluation has not been run.")
        ui.label("Real provider calls: " + str(result.get("real_provider_calls", 0)))
    with ui.tabs().classes("w-full") as tabs:
        for title in ("Requirements", "Evidence", "SQL", "Checks", "Review", "Pending", "Cost"):
            ui.tab(title)
    initial_tab = "SQL" if result.get("conversation") else "Requirements"
    if sources:
        initial_tab = "Pending"
    with ui.tab_panels(tabs, value=initial_tab).classes("w-full"):
        with ui.tab_panel("Requirements"):
            ui.label("Observed schema is not confirmed meaning or complete coverage.")
            rows = requirement_rows(result)
            columns = [{"name": k, "label": k.title(), "field": k, "align": "left"}
                       for k in ("requirement", "field", "center", "status", "sources", "grain")]
            table = ui.table(columns=columns, rows=rows, row_key="key",
                             selection="single", pagination=12).classes("w-full")
            detail = ui.column().classes("w-full")

            def selected() -> None:
                detail.clear()
                if table.selected:
                    row = table.selected[0]
                    with detail:
                        ui.label(row["statement"])
                        ui.label("Contract citations")
                        _json(row["citations"])
                        ui.label("Source observations, columns, keys and dependencies")
                        _json(row["detail"])
            table.on("selection", selected)
            with ui.expansion("Contract and plan").classes("w-full"):
                _json(result.get("contract"))
                _json(result.get("requirement_plan"))
        with ui.tab_panel("Evidence"):
            ui.label("Snapshots identify the evidence used; they do not certify freshness.")
            evidence = result.get("source_evidence", [])
            if isinstance(evidence, dict):
                evidence = [{"tool": key, "result": value} for key, value in evidence.items()]
            for index, observation in enumerate(evidence):
                with ui.expansion(f"{index + 1}. {observation.get('tool', 'Source evidence')}"):
                    _json(observation)
            if not evidence:
                ui.label("No source evidence recorded.")
        with ui.tab_panel("SQL"):
            if result.get("packages"):
                ui.label("Draft SQL. Export for review; execution is not offered here.")
            else:
                ui.label("No SQL draft is available in this report.")
            for index, package in enumerate(reversed(result.get("packages", []))):
                label = "Current SQL" if index == 0 else "Previous SQL"
                with ui.expansion(f"{label} · version {package.get('version', '')}",
                                  value=index == 0):
                    ui.label("Package SHA256: " + str(package.get("package_sha256", "Unavailable")))
                    cohort = package.get("package", {}).get("cohort", {}).get("sql")
                    if cohort:
                        ui.label("Cohort")
                        ui.code(cohort, language="sql")
                    for delivery in package.get("deliveries", []):
                        ui.label(str(delivery.get("domain_id", delivery.get("id", "Delivery"))))
                        ui.code(delivery.get("sql", delivery.get("sql_template", "")),
                                language="sql")
                    _json(package.get("unresolved_requirements", []))
                    if index + 1 < len(result["packages"]):
                        from .case360_compare import render_comparison

                        render_comparison(result["packages"][-index - 2], package,
                                          source="the previous draft")
        with ui.tab_panel("Checks"):
            ui.label("Compilation, semantic tests and coverage are separate evidence.")
            for index, validation in enumerate(result.get("validations", [])):
                with ui.expansion(f"Validation {index + 1}", value=True):
                    for label, key in (("Compilation / dry run", "compile"),
                                       ("Semantic checks and counterexamples", "semantic")):
                        ui.label(label)
                        _json(validation.get(key, {"cohort": validation.get("cohort_check"),
                              "deliveries": validation.get("domain_checks")}
                              if key == "compile" else None))
                    with ui.expansion("Complete check record"):
                        _json(validation)
        with ui.tab_panel("Review"):
            ui.label("Independent reviewer opinion; human approval is still required.")
            _json(result.get("reviews", []))
            _json(result.get("correctness_verdict"))
        with ui.tab_panel("Pending"):
            if pending and not sources:
                _render_filter_sources(pending, saved_sql=True)
            if sources:
                ui.label("The source checks above must be resolved before drafting.")
                if result.get("pending_decisions"):
                    _json(result["pending_decisions"])
                with ui.expansion("Complete record of pending checks").classes("w-full"):
                    ui.label(f"Execution {result['execution_status']} · "
                             f"Quality {result['quality_status']}")
                    if result.get("stop_reason"):
                        ui.label(saved_stop_reason(str(result["stop_reason"])))
                    _json(result["unresolved_obligations"])
            else:
                _json(result.get("pending_decisions", []))
                _json(result.get("unresolved_obligations", []))
        with ui.tab_panel("Cost"):
            if sources:
                ui.label("Real provider calls: " + str(result.get("real_provider_calls", 0)))
            if result.get("ledger_is_synthetic"):
                ui.label("Simulated ledger; these are not newly incurred expenses.")
            _json(result.get("budget"))
            _json(result.get("ledger", []))
            with ui.expansion("Runtime and SDK verification"):
                _json(result.get("runtime_identity"))
                _json(result.get("sdk_attestation"))
    if run_id and reference and not result.get("archived_read_only"):
        render_delivery_actions(result, run_id, reference)


def render_delivery_actions(result: dict, run_id: str, reference: dict) -> None:
    from .case360_feedback import render_feedback

    render_feedback(result, run_id, reference["sha256"])
    sql = ["sql"] if result.get("packages") else []
    title = "Export selected review package" if sql else "Export request details"
    with ui.expansion(title).classes("w-full"):
        status = ui.label("").props("role=status")
        sections = ui.select(["contract", "plan", "requirements", *sql, "sources", "checks",
                              "reviews", "feedback", "accounting"], multiple=True,
                             value=["contract", "requirements", *sql, "checks", "reviews"],
                             label="Include in export").classes("w-full")
        ui.label("Summary, provenance and pending decisions are always included. "
                 "Full prompts, raw traces and credentials are excluded.")
        ui.label("Sources may include selected private evidence. Choose them explicitly.")
        if sql:
            ui.label("If the beta supports correction requests, selecting SQL and feedback "
                     "includes the linked queries from this report, even earlier versions.")

        async def export() -> None:
            try:
                c = session.client()
                view = await c.request("get_run", run_id=run_id)
                response = await c.request("create_export", {"artifact_sha256": reference["sha256"],
                    "contract_sha256": view["contract_sha256"], "sections": sections.value},
                    run_id=run_id)
                bundle = await c.artifact(run_id, response["artifact"])
                ui.download(bundle_zip(bundle), filename=response["filename"],
                            media_type="application/zip")
                status.text = ("Selected review package exported with provenance "
                               "and pending decisions.")
            except (RuntimeError, ValueError, OSError, TimeoutError) as error:
                status.text = str(error)
        ui.button("Export selected package", on_click=export)
