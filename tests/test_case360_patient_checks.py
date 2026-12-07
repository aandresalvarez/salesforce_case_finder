"""These checks use the actual NiceGUI result components without a model or a warehouse."""

import hashlib
import json
from copy import deepcopy

import pytest

from casefinder.ui.case360_patient_checks import render_patient_checks, verified_patient_reports
from casefinder.ui.case360_result import render_first_draft


def _digest(value):
    blob = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def _saved(*statuses):
    contract = {"case_id": "synthetic-loans"}
    controls = {
        "schema": "case360_independent_checks/1",
        "contract_sha256": _digest(contract),
        "panel_sha256": "a" * 64,
        "reports": [],
    }
    result = {"contract": contract, "packages": [], "independent_controls": controls}
    for i, status in enumerate(statuses):
        sql = f"SELECT id FROM loans WHERE n >= {i + 1}"
        delivery = {"id": "report", "sql": "SELECT 'café' AS title"}
        package = _digest([i])
        result["packages"].append(
            {
                "package_sha256": package,
                "package": {"cohort": {"sql": sql}},
                "deliveries": [delivery],
            }
        )
        item = {"requirement_ids": ["R1"], "criterion": "Include borrowers with ≥ 2 loans."}
        row = {
            "status": status,
            "contract_sha256": controls["contract_sha256"],
            "panel_sha256": controls["panel_sha256"],
            "package_sha256": package,
            "sql_identity": _digest([package, sql, ["report", delivery["sql"]]]),
            "results": []
            if status == "UNKNOWN"
            else [
                {
                    **item,
                    "status": status,
                    "reason": "INCORRECT_INCLUSION" if status == "FAIL" else "BOUNDED_MATCH",
                }
            ],
            "gaps": [{**item, "reason": "NO_BINDING"}] if status == "UNKNOWN" else [],
        }
        controls["reports"].append({**row, "report_sha256": _digest(row)})
    return result


def test_failed_first_draft_is_readable_and_remains_in_history(render):
    first = _saved("FAIL")
    page = render(render_first_draft, first).text
    assert "An ineligible patient" in page
    assert "Include borrowers with ≥ 2 loans." in page
    assert "SELECT id FROM loans WHERE n >= 1" in page
    saved = _saved("FAIL", "PASS")
    assert (
        saved["independent_controls"]["reports"][0] == first["independent_controls"]["reports"][0]
    )
    for data in [saved, json.loads(json.dumps(saved))]:
        page = render(render_patient_checks, data).text
        assert "1 matched · 0 failed · 0 unverified" in page
        assert "An ineligible patient" in page
        assert "Examples were fixed before drafting" in page


def test_missing_evidence_and_older_history_do_not_look_verified(render):
    missing = _saved("UNKNOWN")
    assert "still needs a verified data source" in render(render_patient_checks, missing).text
    del missing["independent_controls"]
    assert verified_patient_reports(missing) == []
    assert "Synthetic patient checks" not in render(render_first_draft, missing).text


@pytest.mark.parametrize(
    "mutation", ["cohort", "delivery", "panel", "scope", "duplicate", "report"]
)
def test_changed_result_cannot_inherit_a_pass(render, mutation):
    data = deepcopy(_saved("PASS"))
    controls = data["independent_controls"]
    if mutation == "cohort":
        data["packages"][0]["package"]["cohort"]["sql"] += " "
    elif mutation == "delivery":
        data["packages"][0]["deliveries"][0]["sql"] += " "
    elif mutation == "panel":
        controls["panel_sha256"] = "x" * 64
    elif mutation == "scope":
        data["contract"]["case_id"] = "another-study"
    elif mutation == "duplicate":
        controls["reports"] *= 2
    else:
        controls["reports"][0]["results"][0]["criterion"] = "Replaced"
    with pytest.raises(ValueError):
        verified_patient_reports(data)
    page = render(render_first_draft, data).text
    assert "Synthetic checks unavailable" in page
    assert "SELECT id FROM loans" in page
    assert "matched" not in page


def test_open_from_history_while_review_is_running_shows_same_check_twice(render, monkeypatch):
    import asyncio

    from nicegui import core

    from casefinder.case360 import session
    from casefinder.ui import case360_history

    first = _saved("FAIL")
    first["execution_status"] = "RUNNING"
    artifact = {"sha256": _digest(first)}
    row = {
        "run_id": "synthetic-study",
        "revision": 1,
        "created_at": "synthetic",
        "mode": "request",
        "execution_status": "RUNNING",
        "draft_available": True,
        "process_active": True,
        "artifact": artifact,
    }

    class History:
        async def request(self, method, params=None, **kwargs):
            if method == "list_runs":
                return {"runs": [row], "total": 1}
            assert method == "get_run"
            return row

        async def artifact(self, run_id, reference):
            assert run_id == row["run_id"] and reference == artifact
            return json.loads(json.dumps(first))

    client = History()
    monkeypatch.setattr(session, "client", lambda: client)

    async def reopen():
        monkeypatch.setattr(core, "loop", asyncio.get_running_loop())
        for _ in range(2):
            tree = render(case360_history.render_history)
            with tree.client:
                tree.press(next(b for b in tree.buttons() if b.text == "Refresh history"))
                await asyncio.sleep(0)
                tree.of_type("Select")[0].value = [row["run_id"]]
                tree.press(next(b for b in tree.buttons() if b.text == "Open selected request"))
                await asyncio.sleep(0)
                assert "0 matched · 1 failed" in tree.text
                assert "An ineligible patient" in tree.text
                assert first["packages"][0]["package"]["cohort"]["sql"] in tree.text

    asyncio.run(reopen())


def test_site_checks_and_incomplete_catalog_warnings_survive_reopening(render):
    saved = _saved("PASS")
    row = saved["independent_controls"]["reports"][0]
    row.pop("report_sha256")
    original = row["results"][0]
    row["status"] = "UNKNOWN"
    row["results"] = [
        {**original, "site": site, "identity_checked": True} for site in ("SHC", "LPCH")
    ] + [
        {
            **original,
            "criterion": "Enrolled versus withdrawn",
            "status": "UNKNOWN",
            "reason": "EXAMPLE_CONTRADICTION",
        }
    ]
    row["report_sha256"] = _digest(row)
    for view in (saved, json.loads(json.dumps(saved))):
        page = render(render_first_draft, view).text
        assert "SHC · Include" in page and "LPCH · Include" in page
        assert "supplied visit date matched" in page
        assert "2 matched · 0 failed · 1 unverified" in page
        assert "Catalog examples needing review · 1" in page
        assert "Confirm the local mapping" in page
        assert "This draft failed" not in page
        assert "SELECT id FROM loans" in page
