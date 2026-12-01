import asyncio
import hashlib

import pytest

from casefinder.ui.case360_pilot_review import load_review, pilot_hold_closed, review_reference
from casefinder.ui.case360_sql_revisions import matching_validation


def materials():
    text = "SELECT 2"
    sha = hashlib.sha256(text.encode()).hexdigest()
    version = {"run_id": "synthetic", "revision": 3, "sql": text, "sql_sha256": sha,
               "additional_sql": [], "parent": {"contract_sha256": "c" * 64},
               "scope_changes": ["Synthetic study"], "study_input": {"parameter": "rows"}}
    row = {"id": "R1", "source_id": 1, "topic": "Test", "statement": "Keep one row",
           "status": "verified", "blocks": False, "finding": "Checked", "remaining": ""}
    def ref(char):
        return {"artifact_id": "saved-review-" + char * 64, "sha256": char * 64, "bytes": 100}
    source = {"version_sha256": "d" * 64, "hold": False, "requirements": [
        {**row, "id": 1, "signed_acceptable_scope": row["statement"]}]}
    review = {"schema": "case360_revision_requirement_review/1", "scope": "synthetic_pilot",
              "run_id": version["run_id"], "revision": 3, "revision_sha256": "d" * 64,
              "parent": version["parent"], "scope_changes": version["scope_changes"],
              "decisions": [], "outputs": [{"label": "Cohort", "sha256": sha}],
              "source": ref("e"), "study_list_sha256": "a" * 64, "requirements": [row],
              "reviewer": "Independent reviewer", "hold": False}
    config = {"dryRun": True, "query": {"query": text}}
    result = {"label": "Cohort", "status": "PASS", "http_status": 200, "sql_sha256": sha,
              "request": {"configuration": config},
              "response": {"configuration": config.copy(),
                           "statistics": {"totalBytesProcessed": "0"}}}
    check = {"run_id": "synthetic", "revision": 3, "revision_sha256": "d" * 64, "sequence": 1,
             "study_list_sha256": "a" * 64, "status": "PASS", "results": [result],
             "sql_sha256": sha, "executed_queries": 0, "clinical_approval": False,
             "independent_review": ref("f")}
    history = {"schema": "case360_sql_validation_history/1", "records": [check]}
    class Client:
        async def artifact(self, run_id, reference):
            return (review if reference == ref("f") else source)
        async def request(self, *args, **kwargs):
            return {"sha256": "a" * 64}
    return version, history, Client(), review, source


def test_closure_reopens_for_its_own_version_and_list_only():
    record, history, client, _, _ = materials()
    ref = review_reference(record, history)
    signed = [{"id": "R1", "statement": "Keep one row"}]
    review, selection = asyncio.run(load_review(client, record, ref, signed))
    check = matching_validation(record, history)
    assert pilot_hold_closed(review, check, selection)
    assert not pilot_hold_closed(review, check, "b" * 64)
    assert review_reference({**record, "revision": 2}, history) is None
    assert not pilot_hold_closed(review, None, selection)


@pytest.mark.parametrize("change", ["wrong_statement", "missing_row", "wrong_sql", "scope",
                                     "missing_source_row", "different_verdict", "source_hold"])
def test_mismatched_reviewer_evidence_cannot_clear_the_hold(change):
    record, history, client, review, source = materials()
    if change == "wrong_statement":
        review["requirements"][0]["statement"] = "Keep everyone"
    elif change == "missing_row":
        review["requirements"].clear()
    elif change == "wrong_sql":
        review["outputs"][0]["sha256"] = "b" * 64
    elif change == "scope":
        review["decisions"] = [{"rule": "A different decision"}]
    elif change == "missing_source_row":
        source["requirements"].clear()
    elif change == "different_verdict":
        source["requirements"][0]["status"] = "partial"
    else:
        source["hold"] = True
    with pytest.raises(ValueError):
        asyncio.run(load_review(client, record, review_reference(record, history),
                                [{"id": "R1", "statement": "Keep one row"}]))


@pytest.mark.parametrize("change", ["report_hold", "failed_check", "wrong_version",
                                     "missing_output", "wrong_echo", "partial", "blocks"])
def test_technical_or_reviewer_hold_stays_open(change):
    record, history, _, review, _ = materials()
    check = matching_validation(record, history)
    if change == "report_hold":
        review["hold"] = True
    elif change == "failed_check":
        check["status"] = "FAILED"
    elif change == "wrong_version":
        check["revision_sha256"] = "0" * 64
    elif change == "missing_output":
        check["results"].clear()
    elif change == "wrong_echo":
        check["results"][0]["response"]["configuration"] = {
            "dryRun": True, "query": {"query": "SELECT 3"}}
    elif change == "partial":
        review["requirements"][0]["status"] = "partial"
    else:
        review["requirements"][0]["blocks"] = True
    assert not pilot_hold_closed(review, check, "a" * 64)
