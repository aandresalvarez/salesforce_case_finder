import hashlib

import pytest

from casefinder.ui.case360_result import verified_saved_review


def test_only_display_the_verdict_for_the_open_request_and_sql():
    sql = "SELECT participant FROM sample.registry"
    digest = hashlib.sha256(sql.encode()).hexdigest()
    package = {"package_sha256": "1" * 64, "package": {"cohort": {"sql": sql}}}
    reference = {"sha256": "2" * 64}
    record = {"schema": "case360_saved_sql_review/1", "method": "local_saved_checks",
              "run_id": "run-one", "sql_sha256": digest,
              "package_sha256": package["package_sha256"],
              "source_artifact_sha256": reference["sha256"]}
    assert verified_saved_review(record, "run-one", package, reference) == digest
    for key in ("run_id", "sql_sha256", "package_sha256", "source_artifact_sha256", "method"):
        with pytest.raises(ValueError, match="different SQL version"):
            verified_saved_review({**record, key: "other"}, "run-one", package, reference)
