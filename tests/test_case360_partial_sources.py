"""The original draft remains available after a bounded evidence review."""
import hashlib
import json

import pytest

from casefinder.ui.case360_result import partial_source_review, render_source_review


def draft():
    digest = "9" * 64
    report = {"schema": "case360_partial_evidence_review/1", "verdict": "HOLD",
              "package_sha256": digest, "review_complete": False,
              "pending_evidence": [{"requirement_ids": ["R3"],
                                    "question": "Which time records arrival?",
                                    "next_lookup": "Check the visit dictionary."}],
              "findings": [{"requirement_id": "R2", "finding": "A second timestamp is available.",
                            "result_sha256": "c" * 64}]}
    raw = json.dumps(report, sort_keys=True, separators=(",", ":")).encode()
    report["report_sha256"] = hashlib.sha256(raw).hexdigest()
    return {"packages": [{"package_sha256": digest}], "quality_status": "HOLD",
            "requirements": [{"id": "R2"}, {"id": "R3"}], "partial_evidence_review": report}


def test_reopened_partial_review_shows_the_exact_open_check_and_provenance(render):
    reopened = json.loads(json.dumps(draft()))
    page = render(lambda: render_source_review(partial_source_review(reopened)))
    assert "Partial source review" in page.text
    assert "1 source check still open" in page.text
    assert "Which time records arrival?" in page.text
    assert "Check the visit dictionary." in page.text
    assert "A second timestamp is available." in page.text
    assert "c" * 64 in page.text
    assert "R3" in page.text


@pytest.mark.parametrize("change", ["package", "requirements", "status", "evidence", "missing"])
def test_stale_or_malformed_review_cannot_appear_on_another_draft(change):
    result = draft()
    if change == "package":
        result["packages"].append({"package_sha256": "d" * 64})
    elif change == "requirements":
        result["requirements"].pop()
    elif change == "status":
        result["quality_status"] = "PASS"
    elif change == "evidence":
        result["partial_evidence_review"]["pending_evidence"][0]["question"] = "altered"
    else:
        result.pop("partial_evidence_review")
    assert partial_source_review(result) is None
