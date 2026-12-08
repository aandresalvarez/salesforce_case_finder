"""A background read cannot select a study on behalf of the analyst."""

import asyncio
from types import SimpleNamespace

import pytest

from casefinder.case360.intake import IntakeSession
from casefinder.ui import case360_conversation as conversation


@pytest.mark.parametrize("chosen", ["run-second", None])
def test_late_restore_cannot_undo_history_selection_or_new_request(tmp_path, monkeypatch, chosen):
    monkeypatch.setattr(conversation.preferences, "data_root", lambda: tmp_path)
    monkeypatch.setattr(
        conversation, "discover", lambda: SimpleNamespace(runs_root=tmp_path / "runs")
    )
    navigated = []
    monkeypatch.setattr(conversation.ui.navigate, "to", navigated.append)

    async def switch():
        waiting = asyncio.Event()
        resume = asyncio.Event()

        class Delayed:
            async def request(self, command, *, run_id):
                assert (command, run_id) == ("intake_get", "run-first")
                return {"artifact": "first"}

            async def artifact(self, run_id, reference):
                waiting.set()
                await resume.wait()
                return {"original_text": "First request"}

        def select(value):
            conversation.active_request(value, save=True)

        select("run-first")
        old = IntakeSession(Delayed(), select)
        task = asyncio.create_task(old.load("run-first"))
        await asyncio.wait_for(waiting.wait(), timeout=3)
        if chosen:
            conversation.open_saved_request(chosen)
            assert navigated == ["/case360"]
        else:
            select(None)
        assert conversation.active_request() == chosen
        resume.set()
        assert (await task)["original_text"] == "First request"
        assert conversation.active_request() == chosen

    asyncio.run(switch())


def test_creation_and_new_revision_still_select_the_saved_request():
    selected = []

    class Saved:
        async def request(self, command, *args, **kwargs):
            if command == "intake_create":
                return {"run_id": "first"}
            if command == "prepare_intake":
                return {"run_id": "next"}
            assert command == "intake_get"
            return {"artifact": kwargs["run_id"]}

        async def artifact(self, run_id, reference):
            assert reference == run_id
            return {"revision": 1}

    async def write():
        session = IntakeSession(Saved(), selected.append)
        await session.ensure("Test request")
        await session.prepare("clarify")
        assert selected == ["first", "next"]
        await session.load("next")
        assert selected == ["first", "next"]

    asyncio.run(write())
