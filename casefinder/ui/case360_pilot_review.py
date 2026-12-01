"""Read the independent pilot review bound to a saved SQL revision."""
from __future__ import annotations

import hashlib
import re


def review_reference(record: dict, history: dict | None) -> dict | None:
    matches = [
        check for check in (history or {}).get("records", [])
        if check.get("run_id") == record["run_id"]
        and check.get("revision") == record["revision"]
        and check.get("independent_review")
    ]
    if not matches:
        return None
    return max(matches, key=lambda c: c["sequence"])["independent_review"]


def verify_review(review: dict, record: dict, requirements: list[dict]) -> None:
    queries = [{"label": "Cohort", "sql": record["sql"]}, *record.get("additional_sql", [])]
    outputs = [{"label": q["label"], "sha256": hashlib.sha256(q["sql"].encode()).hexdigest()}
               for q in queries]
    decisions = (record.get("review_membership") or {}).get("decisions", [])
    if (review.get("schema") != "case360_revision_requirement_review/1"
            or review.get("scope") != "synthetic_pilot"
            or review.get("run_id") != record["run_id"]
            or review.get("revision") != record["revision"]
            or not re.fullmatch(r"[a-f0-9]{64}", review.get("revision_sha256", ""))
            or review.get("parent") != record["parent"]
            or review.get("scope_changes") != record.get("scope_changes")
            or review.get("decisions") != decisions
            or review.get("outputs") != outputs):
        raise ValueError("The independent review belongs to a different SQL version or scope.")
    rows = review.get("requirements", [])
    signed = {r["id"]: r["statement"] for r in requirements}
    if (not signed or len(rows) != len(signed)
            or {r.get("id"): r.get("statement") for r in rows} != signed
            or any(r.get("status") not in {"verified", "partial", "not_implemented",
                                          "insufficient_evidence"}
                   or not isinstance(r.get("blocks"), bool) or not r.get("finding")
                   for r in rows)):
        raise ValueError("The review does not account for every signed requirement.")


def pilot_hold_closed(review: dict, check: dict | None, active_list: str | None) -> bool:
    if not check or check.get("status") != "PASS" or review.get("hold") is not False:
        return False
    if (check.get("revision_sha256") != review["revision_sha256"]
            or check.get("study_list_sha256") != active_list
            or review.get("study_list_sha256") != active_list
            or check.get("executed_queries") != 0 or check.get("clinical_approval") is not False):
        return False
    results = check.get("results", [])
    if not results or len(results) != len(review["outputs"]):
        return False
    for item, output in zip(results, review["outputs"], strict=True):
        echoed = item.get("response", {}).get("configuration", {})
        sql = echoed.get("query", {}).get("query")
        if (item.get("label") != output["label"] or item.get("status") != "PASS"
                or item.get("http_status") != 200 or echoed.get("dryRun") is not True
                or not isinstance(sql, str)
                or hashlib.sha256(sql.encode()).hexdigest() != output["sha256"]):
            return False
    return bool(review["requirements"]) and all(
        r["status"] == "verified" and not r["blocks"] for r in review["requirements"]
    )


async def load_review(client, record: dict, ref: dict, requirements: list[dict]):
    if ref.get("artifact_id") != "saved-review-" + str(ref.get("sha256")):
        raise ValueError("The independent review reference could not be verified.")
    review = await client.artifact(record["run_id"], ref)
    verify_review(review, record, requirements)
    source_ref = review["source"]
    if source_ref.get("artifact_id") != "saved-review-" + str(source_ref.get("sha256")):
        raise ValueError("The original reviewer report could not be verified.")
    source = await client.artifact(record["run_id"], source_ref)
    original_rows = {r["id"]: r for r in source["requirements"]}
    rows = review["requirements"]
    if (source.get("version_sha256") != review["revision_sha256"]
            or not isinstance(review.get("hold"), bool) or source.get("hold") is not review["hold"]
            or len(source["requirements"]) != len(rows) or len(original_rows) != len(rows)
            or set(original_rows) != {r["source_id"] for r in rows}
            or any(any(original_rows[r["source_id"]].get(k) != r[k]
                       for k in ("status", "blocks", "finding", "remaining"))
                   or original_rows[r["source_id"]].get("signed_acceptable_scope") != r["statement"]
                   for r in rows)):
        raise ValueError("The linked requirements differ from the original reviewer report.")
    active = None
    if record.get("study_input"):
        binding = await client.request("get_study_list", {"revision": record["revision"]},
                                       run_id=record["run_id"])
        active = binding.get("sha256")
        if not active:
            raise ValueError("Select the reviewed study list to verify its pilot status.")
    return review, active
