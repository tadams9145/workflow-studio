"""Check write refusal diagnostics through the public Python client."""

import json
from pathlib import Path

import pytest
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_sdk.errors import _CODES_BY_STATUS, _REJECTED

from studio_tests.test_sdk05_python import Response, Transport

_ROWS = json.loads((Path(__file__).parent / "fixtures/refusal_outcomes.json").read_text())


def test_refusal_inventory_matches_fixture():
    by_status: dict[int, set[str]] = {}
    for code, row in _ROWS.items():
        for status in row["statuses"]:
            by_status.setdefault(status, set()).add(code)

    assert _CODES_BY_STATUS == by_status
    assert _REJECTED == {code for code, row in _ROWS.items() if row["outcome"] == "rejected"}


@pytest.mark.parametrize(
    "status,code,outcome",
    [(status, code, row["outcome"]) for code, row in _ROWS.items() for status in row["statuses"]],
)
def test_write_refusal_matches_fixture(status, code, outcome):
    client = Client(Transport(Response(status, {"code": code, "message": "Fixture refusal"})))

    with pytest.raises(StudioRequestError) as refused:
        client.publish("synthetic-workflow", 1)

    assert (refused.value.status_code, refused.value.code, refused.value.outcome) == (
        status,
        code,
        outcome,
    )


def test_the_shared_table_survives_the_server_error_boundary(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from workflow_studio_server.api import create_app
    from workflow_studio_server.contracts import Denied
    from workflow_studio_server.runtime import Studio

    studio = Studio(tmp_path / "refusals.sqlite")
    try:
        from workflow_studio_server.demo_identities import seed_demo

        seed_demo(studio, "lab")
        code_value = "synthetic-refusal-developer"
        with TestClient(
            create_app(studio, fixture_access={code_value: ("lab", "developer")})
        ) as transport:
            client = Client(transport)
            client.sign_in_fixture(code_value)

            def refuse(*_args, **_kwargs):
                raise Denied(code, "Synthetic diagnostic.", status)

            monkeypatch.setattr(studio, "publish", refuse)
            for code, row in _ROWS.items():
                for status in row["statuses"]:
                    with pytest.raises(StudioRequestError) as refused:
                        client.publish("synthetic-workflow", 1)
                    error = refused.value
                    assert (error.status_code, error.code, error.outcome) == (
                        status,
                        code,
                        row["outcome"],
                    )
    finally:
        studio.close()
