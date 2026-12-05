"""Bind a local study roster to a saved SQL package."""

from __future__ import annotations

import base64
import hashlib
import json
import re

from nicegui import ui


async def bind_csv(client, run_id, data, params):
    if not 0 < len(data) <= 20 * 1024 * 1024:
        raise ValueError("Choose a CSV between 1 byte and 20 MB.")
    fingerprint = hashlib.sha256(data).hexdigest()
    for offset in range(0, len(data), 49152):
        chunk = data[offset : offset + 49152]
        reply = await client.request(
            "study_list_chunk",
            {
                "sha256": fingerprint,
                "bytes": len(data),
                "offset": offset,
                "data_base64": base64.b64encode(chunk).decode("ascii"),
            },
            run_id=run_id,
        )
        if reply.get("offset") != offset + len(chunk):
            raise ValueError("The upload stopped before the full list was saved.")
    return await client.request("bind_study_list", {**params, "sha256": fingerprint}, run_id=run_id)


def accepts_study_list(sql: str) -> bool:
    return bool(re.search(
        r"\bunnest\s*\(\s*(?:\[|array\s*<\s*struct\s*<|@case360_study_rows\b)",
        sql, re.IGNORECASE,
    ))


def render_study_list(client, run_id, reference, parent, record, last_revision, reload):
    if not parent or "study_lists" not in getattr(client, "capabilities", ()):
        return
    if record and not record.get("study_input"):
        return
    if not record and not accepts_study_list(parent["package"]["cohort"]["sql"]):
        return
    revision = record["revision"] if record else 0
    params = {
        "artifact_sha256": reference["sha256"],
        "parent_package_sha256": parent["package_sha256"],
        "revision": revision,
        "expected_revision": last_revision,
    }
    with ui.expansion("Study list", value=True).classes("w-full"):
        ui.label(
            "Choose another comma-separated file with the same columns. The SQL stays unchanged."
            if record
            else (
                "Choose the original comma-separated file to create a reusable version. "
                "The original SQL is preserved."
            )
        )
        status = ui.label("").props("role=status aria-live=polite")

        async def upload(event):
            picker.disable()
            try:
                await bind_csv(client, run_id, event.content.read(20 * 1024 * 1024 + 1), params)
                await reload()
            except (ValueError, OSError, RuntimeError, TimeoutError) as error:
                status.text = str(error)
                picker.enable()

        picker = ui.upload(
            label="Choose study list (.csv or .txt)",
            on_upload=upload,
            auto_upload=True,
            max_file_size=20 * 1024 * 1024,
        ).props('accept=".csv,.txt" flat bordered')
        if record:

            async def current():
                try:
                    info = await client.request(
                        "get_study_list", {"revision": revision}, run_id=run_id
                    )
                    if not info:
                        status.text = "Choose a list to finish binding this version."
                        return
                    status.text = f"Selected list · {info['rows']} rows · {info['sha256'][:12]}"

                    async def download():
                        binding = await client.artifact(run_id, info["artifact"])
                        ui.download.content(
                            json.dumps(binding["queryParameters"], indent=2),
                            "study-list-parameters.json",
                        )

                    with status.parent_slot:
                        ui.button("Download query parameters", on_click=download).props(
                            "flat no-caps"
                        )
                except (RuntimeError, OSError, ValueError, TimeoutError) as error:
                    status.text = str(error)

            ui.timer(0, current, once=True)
