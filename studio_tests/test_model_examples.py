"""Each model call is answered with the example of its own pinned operation."""

from contextlib import closing
from typing import Any

import pytest
from workflow_studio_server.contracts import Operation
from workflow_studio_server.demo_identities import seed_local_roles
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type
from studio_tests.test_model_operation_approval import _brief_workflow


class Interleaving(ScriptedAdapter):
    """Runs a second model call in the middle of the first one, every time, in one thread."""

    def __init__(self) -> None:
        super().__init__()
        self.during_first: Any = None
        self.calls = 0

    def _between(self) -> None:
        self.calls += 1
        if self.calls == 1 and self.during_first is not None:
            self.during_first()

    def invoke(self, operation_id, inputs):
        self._between()
        return super().invoke(operation_id, inputs)

    def answer(self, operation_id, inputs, example):
        self._between()
        return super().answer(operation_id, inputs, example)


def _two_workspaces(tmp_path, adapter):
    studio = Studio(
        tmp_path / "two.sqlite", key_provider=disposable_store_key(), model_adapter=adapter
    )
    releases = {}
    spec = _brief_workflow()
    for team in ("lab", "east"):
        # Only the roles: the brief workflow needs none of the pricing review's parts.
        seed_local_roles(studio, team)
        own = Operation.model_validate(
            {**sample_type.MODEL.model_dump(), "fixture_response": {"brief": f"{team} example."}}
        )
        studio.register(team, own, actor="developer")
        studio.approve(team, own.id, actor="release-owner")
        draft = studio.save(team, spec, 0, actor="developer")
        release = studio.publish(team, spec.id, draft["revision"], actor="developer")
        studio.activate(team, release["id"], actor="release-owner")
        releases[team] = release
    return studio, releases


def _brief(studio, team, release, key):
    run = studio.run(
        team, release["id"], {"severity": "normal", "queue": "standard"}, key, actor="developer"
    )
    assert run["status"] == "completed", run.get("reason")
    return studio.receipt(team, run["id"], run["receipts"]["brief"])["payload"]["brief"]


@pytest.mark.parametrize("first", ["lab", "east"])
def test_each_workspace_records_its_own_example_in_either_order(tmp_path, first):
    studio, releases = _two_workspaces(tmp_path, ScriptedAdapter())
    with closing(studio):
        second = "east" if first == "lab" else "lab"
        assert _brief(studio, first, releases[first], "brief-a") == f"{first} example."
        assert _brief(studio, second, releases[second], "brief-b") == f"{second} example."


@pytest.mark.parametrize("first", ["lab", "east"])
def test_each_workspace_records_its_own_example_when_the_calls_interleave(tmp_path, first):
    adapter = Interleaving()
    studio, releases = _two_workspaces(tmp_path, adapter)
    with closing(studio):
        second = "east" if first == "lab" else "lab"
        inner: dict[str, str] = {}
        adapter.during_first = lambda: inner.setdefault(
            second, _brief(studio, second, releases[second], "brief-inner")
        )
        assert _brief(studio, first, releases[first], "brief-outer") == f"{first} example."
        assert inner == {second: f"{second} example."}
        assert adapter.calls == 2
