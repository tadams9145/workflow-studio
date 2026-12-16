"""Exercise recovery flags through injected transports and the exported Python worker."""

import asyncio
import importlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from workflow_studio_sdk import AsyncClient, Client, FinanceClient, StudioRequestError
from workflow_studio_sdk.bound_workflow import BoundWorkflow
from workflow_studio_sdk.reviews import DecisionRequest

from studio_tests.test_dx_consumer_project import release as release
from studio_tests.test_pricing_export import exported as exported
from studio_tests.test_sdk05_python import Response, Transport, run_response

_FIXTURES = Path(__file__).parent / "fixtures"
_ROWS = json.loads((_FIXTURES / "recovery_outcomes.json").read_text())
_REFUSALS = json.loads((_FIXTURES / "refusal_outcomes.json").read_text())
_RELEASE = "rel_" + "c" * 24
_RUN = "run_" + "a" * 24
_KEY = "synthetic-recovery"
_INPUTS = {"case_id": "CASE-1"}
_SEND_MODES = [
    pytest.param({}, "rejected", id="omitted"),
    pytest.param({"recovery": False}, "rejected", id="false"),
    pytest.param({"recovery": True}, "unknown", id="true"),
]


class UnreadableResponse(Response):
    def json(self):
        raise ValueError("Unreadable response")


def _response(row):
    if row["response"] == "unreadable":
        return UnreadableResponse(row["status"], None)
    return Response(row["status"], {"code": row["response"], "message": "Fixture refusal"})


def _permission_denied():
    return Transport(Response(403, {"code": "permission_denied"}))


def _assert_permission_denied(error, outcome):
    assert (error.status_code, error.code, error.outcome, error.request_key) == (
        403,
        "permission_denied",
        outcome,
        _KEY,
    )


async def _submit(transport, method, asynchronous, **options):
    if asynchronous:
        async with await AsyncClient.connect(transport) as client:
            return await getattr(client, method)(_RELEASE, _INPUTS, _KEY, **options)
    return getattr(Client(transport), method)(_RELEASE, _INPUTS, _KEY, **options)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("row", _ROWS, ids=[row["response"] for row in _ROWS])
def test_recovery_outcomes_match_the_shared_table(row, asynchronous):
    transport = Transport(*(_response(row) for _ in range(3)))
    messages = []
    for options, expected in [
        ({}, "first"),
        ({"recovery": False}, "first"),
        ({"recovery": True}, "recovery"),
    ]:
        with pytest.raises(StudioRequestError) as refused:
            asyncio.run(_submit(transport, "submit_run", asynchronous, **options))
        error = refused.value
        assert (error.status_code, error.code, error.outcome, error.request_key) == (
            row["status"],
            row["code"],
            row[expected],
            _KEY,
        )
        messages.append(str(error))
    assert messages[0] == messages[1] == messages[2]
    calls = [call for call in transport.calls if call[0:2] == ("POST", "/api/submissions")]
    assert len(calls) == 3
    assert calls[0] == calls[1] == calls[2]


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize(
    "status,code,outcome",
    [
        (status, code, row["outcome"])
        for code, row in _REFUSALS.items()
        for status in row["statuses"]
    ],
)
def test_first_submission_keeps_every_frozen_refusal(status, code, outcome, asynchronous):
    transport = Transport(*[Response(status, {"code": code}) for _ in range(2)])
    for options in [{}, {"recovery": False}]:
        with pytest.raises(StudioRequestError) as refused:
            asyncio.run(_submit(transport, "submit_run", asynchronous, **options))
        assert (refused.value.status_code, refused.value.code, refused.value.outcome) == (
            status,
            code,
            outcome,
        )


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_recovery_keeps_a_successful_admission(asynchronous):
    transport = Transport(run_response(), run_response())
    first = asyncio.run(_submit(transport, "submit_run", asynchronous))
    recovered = asyncio.run(_submit(transport, "submit_run", asynchronous, recovery=True))
    assert first.id == _RUN
    assert first == recovered


@pytest.mark.parametrize("method", ["run", "start_run"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("options,outcome", _SEND_MODES)
def test_run_refusal_respects_recovery(method, asynchronous, options, outcome):
    transport = _permission_denied()
    with pytest.raises(StudioRequestError) as refused:
        asyncio.run(_submit(transport, method, asynchronous, **options))
    _assert_permission_denied(refused.value, outcome)


@pytest.mark.parametrize("method", ["run", "start_run"])
@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
def test_recovery_requires_original_key(method, asynchronous):
    transport = _permission_denied()

    async def recover():
        if asynchronous:
            async with await AsyncClient.connect(transport) as client:
                await getattr(client, method)(_RELEASE, _INPUTS, recovery=True)
        else:
            getattr(Client(transport), method)(_RELEASE, _INPUTS, recovery=True)

    with pytest.raises(ValueError, match="requires the original request key"):
        asyncio.run(recover())
    assert [(verb, path) for verb, path, _ in transport.calls] == [("GET", "/api/session")]


@pytest.mark.parametrize("options,outcome", _SEND_MODES)
def test_bound_workflow_refusal_respects_recovery(release, options, outcome):
    client = Client(_permission_denied())
    workflow = BoundWorkflow(client, release)
    with pytest.raises(StudioRequestError) as refused:
        workflow.submit(release.release.material.spec.example_input, request_key=_KEY, **options)
    _assert_permission_denied(refused.value, outcome)


@pytest.mark.parametrize("asynchronous", [False, True], ids=["sync", "async"])
@pytest.mark.parametrize("options,outcome", _SEND_MODES)
def test_review_decision_refusal_respects_recovery(asynchronous, options, outcome):
    transport = _permission_denied()
    request = DecisionRequest(
        packet_digest="1" * 64, reason="Synthetic review", decision="approve", idempotency_key=_KEY
    )
    review_id = "rev_" + "a" * 24

    async def decide():
        if asynchronous:
            async with await AsyncClient.connect(transport) as client:
                await client.decide_review(review_id, request, **options)
        else:
            Client(transport).decide_review(review_id, request, **options)

    with pytest.raises(StudioRequestError) as refused:
        asyncio.run(decide())
    _assert_permission_denied(refused.value, outcome)


@pytest.mark.parametrize("method", ["update_case", "consume", "append_event", "assign"])
@pytest.mark.parametrize("options,outcome", _SEND_MODES)
def test_finance_refusal_respects_recovery(method, options, outcome):
    finance = FinanceClient(Client(_permission_denied()))
    args, kwargs = {
        "update_case": (("ACR-1", {}), {"expected_generation": 0}),
        "consume": ((_RUN,), {}),
        "append_event": (("ACR-1", {}), {}),
        "assign": (("ACR-1", "synthetic"), {"expected_generation": 0}),
    }[method]
    with pytest.raises(StudioRequestError) as refused:
        getattr(finance, method)(*args, **kwargs, request_key=_KEY, **options)
    _assert_permission_denied(refused.value, outcome)


def test_exported_worker_preserves_a_refused_replay_and_consumes_once(exported, tmp_path):
    worker = importlib.import_module("worker")
    inputs = json.loads(exported["files"]["example-input.json"])
    submissions = []
    state = "lost"
    approved = False
    recorded = False

    def submit(value, *, request_key, recovery=False):
        nonlocal recorded
        submissions.append((value, request_key, recovery))
        if state == "lost":
            raise StudioRequestError("Fixture lost acknowledgement.", outcome="unknown")
        if state == "refused":
            raise StudioRequestError(
                "Fixture refused replay.", outcome="unknown" if recovery else "rejected"
            )
        recorded = True
        return SimpleNamespace(id=_RUN)

    def get_request_status(key):
        assert key == _KEY
        if recorded:
            return SimpleNamespace(state="accepted", run_id=_RUN)
        return SimpleNamespace(state="unrecorded")

    def reopen(run_id):
        assert run_id == _RUN
        run = SimpleNamespace(id=run_id, inputs=inputs, approval=None)
        return SimpleNamespace(
            inspect=lambda: run,
            observe=lambda **_: SimpleNamespace(
                state="completed" if approved else "awaiting_review",
                approved=approved,
                fields={"result": "synthetic"},
                run=run,
            ),
        )

    workflow = SimpleNamespace(
        validate_inputs=lambda value: value,
        submit=submit,
        reopen=reopen,
        get_request_status=get_request_status,
    )
    path = tmp_path / "worker.sqlite"
    store = worker.Store(path)
    try:
        assert worker.execute(workflow, store, "submit", _KEY, inputs) == {
            "state": "unknown",
            "request_key": _KEY,
        }
    finally:
        store.close()
    state = "refused"
    store = worker.Store(path)
    try:
        result = worker.execute(workflow, store, "replay", _KEY)
        assert result["state"] == "unknown"
        assert result["request_key"] == _KEY
        assert result["effect_recorded"] is False
        assert "replay" in result["message"]
        assert store.read(_KEY)["run_id"] is None
        assert json.loads(store.read(_KEY)["inputs"]) == inputs
        assert store.db.execute("SELECT COUNT(*) FROM intents").fetchone()[0] == 1
        assert store.db.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 0
        assert worker.execute(workflow, store, "submit", _KEY, inputs)["state"] == "unknown"

        state = "ready"
        assert worker.execute(workflow, store, "replay", _KEY)["run_id"] == _RUN
        assert worker.execute(workflow, store, "consume", _KEY)["effect_recorded"] is False
        approved = True
        assert worker.execute(workflow, store, "consume", _KEY)["effect_recorded"] is True
        assert worker.execute(workflow, store, "consume", _KEY)["effect_recorded"] is False
        assert worker.execute(workflow, store, "replay", _KEY)["effect_recorded"] is False
        assert worker.execute(workflow, store, "submit", _KEY, inputs)["effect_recorded"] is False
        assert submissions == [(inputs, _KEY, False), (inputs, _KEY, True), (inputs, _KEY, True)]
        assert store.db.execute("SELECT COUNT(*) FROM effects").fetchone()[0] == 1
    finally:
        store.close()


def test_exported_pricing_starter_distinguishes_first_admission_from_registration_recovery(
    exported, monkeypatch
):
    starter = importlib.import_module("pricing_request")
    worker = importlib.import_module("worker")
    registrations = []
    admissions = []

    class Finance:
        def __init__(self, client):
            pass

        def update_case(self, acr_id, dossier, *, expected_generation, request_key, recovery=False):
            registrations.append((acr_id, dossier, request_key, recovery))
            assert expected_generation == 0
            return {"generation": 1}

    def submit(inputs, *, request_key, recovery=False):
        admissions.append((inputs, request_key, recovery))
        raise StudioRequestError(
            "Fixture refused admission.", outcome="unknown" if recovery else "rejected"
        )

    workflow = SimpleNamespace(validate_inputs=lambda value: value, submit=submit)
    monkeypatch.setattr(starter, "FinanceClient", Finance)
    monkeypatch.setattr(starter, "bind", lambda _: workflow)
    store = worker.Store(exported["project"] / "pricing-recovery.sqlite")
    try:
        with pytest.raises(StudioRequestError) as refused:
            starter.submit(None, store, _KEY)
        assert refused.value.outcome == "rejected"
        assert starter.submit(None, store, _KEY)["state"] == "unknown"
        assert len(admissions) == 1
        assert admissions[0][1:] == (_KEY, False)
        assert len(registrations) == 2
        assert registrations[0][:-1] == registrations[1][:-1]
        assert [attempt[3] for attempt in registrations] == [False, True]
    finally:
        store.close()
