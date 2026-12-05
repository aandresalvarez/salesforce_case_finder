import asyncio
import base64
import hashlib

import pytest

from casefinder.ui.case360_study_lists import accepts_study_list, bind_csv


def test_show_version_action_for_typed_inputs_and_the_declared_parameter():
    assert accepts_study_list("FROM UNNEST(ARRAY<STRUCT<station_id STRING>>[('001')])")
    assert accepts_study_list("FROM UNNEST(@case360_study_rows)")
    assert not accepts_study_list("WHERE code IN UNNEST(@valid_codes)")


def test_category_parameters_do_not_prompt_for_a_study_roster():
    from types import SimpleNamespace

    from casefinder.ui.case360_study_lists import render_study_list

    client = SimpleNamespace(capabilities=["study_lists"])
    parent = {"package": {"cohort": {"sql": "SELECT 1 WHERE 'a' IN UNNEST(@allowed_codes)"}}}
    render_study_list(client, "run", {}, parent, None, 0, None)


def test_upload_is_bound_to_the_version_after_the_last_chunk():
    data = b"specimen\n" + b"00420\n" * 10000
    calls = []

    class Client:
        async def request(self, method, params, run_id):
            calls.append((method, params, run_id))
            if method == "study_list_chunk":
                return {"offset": params["offset"] + len(base64.b64decode(params["data_base64"]))}
            return {"revision": 1}

    assert asyncio.run(bind_csv(Client(), "run", data, {"revision": 0})) == {"revision": 1}
    assert [method for method, _, _ in calls] == [
        "study_list_chunk",
        "study_list_chunk",
        "bind_study_list",
    ]
    assert calls[-1][1] == {"revision": 0, "sha256": hashlib.sha256(data).hexdigest()}
    assert b"".join(base64.b64decode(p["data_base64"]) for _, p, _ in calls[:-1]) == data
    with pytest.raises(ValueError):
        asyncio.run(bind_csv(Client(), "run", b"", {}))
