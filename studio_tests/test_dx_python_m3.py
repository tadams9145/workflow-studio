"""Read-only event delivery, cursor recovery, and optional telemetry isolation."""

import asyncio
import json
from collections import deque
from dataclasses import asdict
from threading import Event

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import (
    AsyncClient,
    Client,
    EventPage,
    InstrumentationEvent,
    LoopbackTransport,
    SimulatedEventDisconnect,
    StudioRequestError,
    __version__,
    create_opentelemetry_instrumentation,
    generate_client,
    simulate_event_delivery,
)
from workflow_studio_sdk.doctor import live_readiness
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal, publish_active

RUN = "run_" + "a" * 24
RELEASE = "rel_" + "b" * 24
DIGEST = "c" * 64
KEY = "synthetic-private-request-key"
CURSOR = "opaque-private-cursor"
PATH = f"/api/runs/{RUN}/events"


class Reply:
    def __init__(self, body, status=200):
        self.body = body
        self.status_code = status

    def json(self):
        return self.body


class Transport:
    def __init__(self, *replies):
        self.replies = deque(replies)
        self.calls = []

    def request(self, method, path, **_kwargs):
        self.calls.append((method, path))
        if path == "/api/session":
            return Reply({"csrf": "private-csrf"})
        reply = self.replies.popleft()
        return reply() if callable(reply) else reply


def page(*sequences, cursor=CURSOR, has_more=False, run=RUN, release=RELEASE, event_ids=None):
    identity = {"run_id": run, "release_id": release, "release_digest": DIGEST}
    return {
        "schema_version": 1,
        **identity,
        "events": [
            {
                **identity,
                "event_id": "evt_" + f"{event_ids[index] if event_ids else seq:024x}",
                "sequence": seq,
                "time": "2026-11-12T00:00:00+00:00",
                "type": "worker_started",
                "status": "running",
            }
            for index, seq in enumerate(sequences)
        ],
        "next_cursor": cursor,
        "has_more": has_more,
    }


@pytest.mark.parametrize(
    "bad",
    [
        page(1, run="run_" + "d" * 24),
        page(1, 3),
        page(1, 2, event_ids=[1, 1]),
        page(has_more=True),
        {**page(1), "schema_version": 2},
        {**page(1), "next_cursor": "invalid&extra"},
    ],
)
def test_event_page_rejects_malformed_responses(bad):
    client = Client(Transport(Reply(bad)))
    with pytest.raises(StudioRequestError) as error:
        client.get_run_events(RUN)
    assert (error.value.outcome, error.value.code) == ("read_only", "invalid_response")


@pytest.mark.parametrize(
    ("initial", "second", "message"),
    [
        (None, page(3, cursor="next"), "sequence"),
        (None, page(2, cursor="next", event_ids=[1]), "repeated event"),
        (None, page(2, cursor="next", release="rel_" + "0" * 24), "release changed"),
        ("earlier", page(2, cursor="earlier"), "repeated event or cursor"),
        (None, page(cursor=CURSOR), "sequence"),
    ],
)
def test_iterator_fails_closed_on_cross_page_inconsistency(initial, second, message):
    client = Client(Transport(Reply(page(1, has_more=True)), Reply(second)))
    pages = client.event_pages(RUN, cursor=initial)
    assert next(pages).events[0].sequence == 1
    with pytest.raises(StudioRequestError, match=message):
        next(pages)


def test_page_and_iterator_bounds_and_cursor_validation_precede_dispatch():
    transport = Transport(Reply(page(1, has_more=True)))
    client = Client(transport)
    for bad in (0, 101, True, 1.0):
        with pytest.raises(ValueError):
            client.get_run_events(RUN, limit=bad)
        with pytest.raises(ValueError):
            list(client.event_pages(RUN, max_pages=bad))
    with pytest.raises(ValueError):
        client.get_run_events(RUN, cursor="bad&limit=100")
    assert transport.calls == [("GET", "/api/session")]
    pages = list(client.event_pages(RUN, max_pages=1, limit=1))
    assert pages[0].has_more and pages[0].next_cursor == CURSOR
    assert transport.calls[-1] == ("GET", f"{PATH}?limit=1")

    client = Client(Transport(Reply(page(1, 2))))
    with pytest.raises(StudioRequestError, match="requested run or limit"):
        client.get_run_events(RUN, limit=1)


def test_cursor_error_is_redacted_and_never_retried():
    transport = Transport(Reply({"code": "cursor_expired", "message": "private-transport"}, 410))
    client = Client(transport)
    with pytest.raises(StudioRequestError) as error:
        list(client.event_pages(RUN, cursor=CURSOR))
    assert (error.value.code, error.value.status_code, error.value.outcome) == (
        "cursor_expired",
        410,
        "read_only",
    )
    assert "private" not in str(error.value)
    assert transport.calls == [
        ("GET", "/api/session"),
        ("GET", f"{PATH}?limit=100&cursor={CURSOR}"),
    ]


def test_transport_accepts_only_the_exact_event_query(monkeypatch):
    sent = []

    class HTTP:
        def __init__(self, *_args, **_kwargs):
            pass

        def request(self, method, path, **_kwargs):
            sent.append((method, path))

        def getresponse(self):
            class Response:
                status = 200

                def read(self, _limit):
                    return b"{}"

                def close(self):
                    pass

            return Response()

        def close(self):
            pass

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", HTTP)
    with LoopbackTransport("http://127.0.0.1:8765") as transport:
        for method, path in [
            ("GET", f"{PATH}?limit=0"),
            ("GET", f"{PATH}?limit=100&cursor=abc&cursor=def"),
            ("GET", f"{PATH}?limit=100&cursor=abc%0A"),
            ("GET", f"{PATH}?limit=100#fragment"),
            ("GET", "/api/session?limit=1"),
            ("POST", f"{PATH}?limit=1"),
        ]:
            with pytest.raises(ValueError):
                transport.request(method, path, json=None, headers={})
        transport.request("GET", f"{PATH}?limit=100&cursor=abc", json=None, headers={})
    assert sent == [("GET", f"{PATH}?limit=100&cursor=abc")]


def test_bound_events_pin_release_even_when_page_is_empty(tmp_path, monkeypatch):
    studio = Studio(tmp_path / "bound-events.sqlite")
    try:
        with TestClient(create_app(studio)) as transport:
            enroll_test_principal(transport)
            client = Client(transport)
            release = publish_active(client, "service-brief", 1)
            contract = client.get_release_contract(release["id"])
            namespace = {}
            exec(generate_client(contract, "python"), namespace)
            bound = namespace["bind"](client)
            handle = bound.submit({"case_id": "CASE-1042"}, request_key=KEY)
            first = handle.get_events(limit=1)
            assert first.release_id == release["id"] and first.events[0].type == "submitted"
            assert studio.work_next()
            rest = list(handle.event_pages(cursor=first.next_cursor, limit=1))
            assert [event.sequence for result in rest for event in result.events] == [2, 3]
            tail = handle.get_events(cursor=rest[-1].next_cursor)
            assert tail.events == [] and tail.next_cursor == rest[-1].next_cursor

            raw = tail.model_dump()
            raw["release_digest"] = "0" * 64
            original = client._call

            def read_wrong_release(method, path, body=None):
                return raw if "/events?" in path else original(method, path, body)

            monkeypatch.setattr(client, "_call", read_wrong_release)
            with pytest.raises(StudioRequestError, match="pinned release"):
                handle.get_events(cursor=tail.next_cursor)
            assert len(client.history()) == 1
    finally:
        studio.close()


def test_cursor_expiry_requires_explicit_snapshot_and_recovery(tmp_path, monkeypatch):
    monkeypatch.setattr("workflow_studio_server.run_events.MAX_RETAINED_EVENTS", 1)
    studio = Studio(tmp_path / "expiring-events.sqlite")
    try:
        with TestClient(create_app(studio)) as transport:
            enroll_test_principal(transport)
            client = Client(transport)
            release = publish_active(client, "service-brief", 1)
            run = client.submit_run(release["id"], {"case_id": "CASE-1042"}, KEY)
            expired = client.get_run_events(run.id).next_cursor
            assert studio.work_next()
            with pytest.raises(StudioRequestError) as error:
                next(client.event_pages(run.id, cursor=expired))
            assert error.value.code == "cursor_expired"
            assert client.get_run(run.id).status == "completed"
            assert [event.type for event in client.get_run_events(run.id).events] == ["completed"]
            assert len(client.history()) == 1
    finally:
        studio.close()


@pytest.mark.asyncio
async def test_event_iteration_cancellation_only_stops_the_local_read():
    loop = asyncio.get_running_loop()
    started, resumed = asyncio.Event(), Event()

    def slow():
        loop.call_soon_threadsafe(started.set)
        assert resumed.wait(2)
        return Reply(page(1))

    transport = Transport(slow, Reply(page(1)))
    async with await AsyncClient.connect(transport) as client:
        events = client.event_pages(RUN)
        reading = asyncio.create_task(anext(events))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            reading.cancel()
            with pytest.raises(asyncio.CancelledError):
                await reading
        finally:
            resumed.set()
        await events.aclose()
        assert (await client.get_run_events(RUN)).events[0].sequence == 1
    assert transport.calls == [
        ("GET", "/api/session"),
        ("GET", f"{PATH}?limit=100"),
        ("GET", f"{PATH}?limit=100"),
    ]


def test_local_delivery_simulates_duplicate_reorder_and_disconnect():
    source = EventPage.model_validate(page(1, 2, 3))
    duplicated = list(simulate_event_delivery(source, fault="duplicate"))
    assert [event.sequence for event in duplicated] == [1, 1, 2, 3]
    assert duplicated[0] == duplicated[1] and duplicated[0] is not duplicated[1]
    reordered = simulate_event_delivery(source, fault="out_of_order")
    assert [event.sequence for event in reordered] == [2, 1, 3]
    interrupted = simulate_event_delivery(source, fault="disconnect")
    assert next(interrupted).sequence == 1
    with pytest.raises(SimulatedEventDisconnect):
        next(interrupted)
    assert source.next_cursor == CURSOR and source.events[0].sequence == 1


def test_instrumentation_is_safe_and_failure_does_not_change_business_result(tmp_path):
    events = []

    def callback(event):
        events.append(asdict(event))
        raise RuntimeError("private-hook-message")

    studio = Studio(tmp_path / "tracing.sqlite")
    try:
        with TestClient(create_app(studio)) as transport:
            enroll_test_principal(transport)
            client = Client(transport, instrumentation=callback)
            release = publish_active(client, "service-brief", 1)
            run = client.submit_run(release["id"], {"case_id": "CASE-1042"}, KEY)
            assert studio.work_next()
            result = client.get_run(run.id)
            events_page = client.get_run_events(run.id)
            assert client.get_run_events(run.id, cursor=events_page.next_cursor).events == []
            evidence = client.get_evidence(run.id, result.result.receipt_id)
            assert len(client.history()) == 1 and evidence.integrity == "verified"
            assert [event["operation"] for event in events] == [
                "submit_run",
                "get_run",
                "get_run_events",
                "get_run_events",
                "get_evidence",
            ]
            assert events[-1]["step_id"] == evidence.node_id
            assert all(0 <= event["duration_ms"] <= 300_000 for event in events)
            exported = json.dumps(events)
            for private in (
                KEY,
                "CASE-1042",
                events_page.next_cursor,
                "private-hook-message",
                evidence.id,
            ):
                assert private not in exported
    finally:
        studio.close()


def test_opentelemetry_adapter_uses_caller_tracer_and_preserves_original_error():
    spans = []

    class Span:
        def end(self, *, end_time):
            spans[-1]["end_time"] = end_time
            raise RuntimeError("private-adapter-message")

    class Tracer:
        def start_span(self, name, *, attributes, start_time):
            spans.append({"name": name, "attributes": attributes, "start_time": start_time})
            return Span()

    hook = create_opentelemetry_instrumentation(Tracer())
    assert spans == []
    client = Client(
        Transport(Reply({"code": "cursor_expired", "message": "private-cause"}, 410)),
        instrumentation=hook,
    )
    with pytest.raises(StudioRequestError) as error:
        client.get_run_events(RUN, cursor=CURSOR)
    assert error.value.code == "cursor_expired"
    assert spans[0]["name"] == "workflow_studio.get_run_events"
    assert spans[0]["start_time"] <= spans[0]["end_time"]
    assert set(spans[0]["attributes"]) == {
        "workflow_studio.status",
        "workflow_studio.duration_ms",
        "workflow_studio.run_id",
    }
    assert spans[0]["attributes"]["workflow_studio.status"] == "error"
    assert "private" not in json.dumps(spans)


def test_opentelemetry_adapter_filters_direct_calls():
    attrs = []

    class Tracer:
        def start_span(self, _name, *, attributes, start_time):
            attrs.append(attributes)
            raise RuntimeError("private-tracer-message")

    record = create_opentelemetry_instrumentation(Tracer())
    for operation, status, duration in [
        ("private-operation", "ok", 1),
        ("get_run", "private-status", 1),
        ("get_run", "ok", float("inf")),
        ("get_run", "ok", float("nan")),
        ("get_run", "ok", 10**300),
        ("get_run", "ok", -1),
    ]:
        record(InstrumentationEvent(operation=operation, status=status, duration_ms=duration))
    assert attrs == []
    record(
        InstrumentationEvent(
            operation="get_run",
            status="ok",
            duration_ms=1,
            run_id="private-run",
            release_id="private-release",
            step_id="Private step",
        )
    )
    assert attrs == [{"workflow_studio.status": "ok", "workflow_studio.duration_ms": 1}]


def test_doctor_rejects_same_version_runtime_without_event_v1(monkeypatch):
    class CapabilityTransport(Transport):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            pass

    transport = CapabilityTransport(
        Reply(
            {
                "schema_version": 1,
                "runtime_version": __version__,
                "mode": "offline",
                "workflow_schema_versions": [1, 2, 3],
                "release_contract_versions": [1],
                "event_envelope_versions": [],
            }
        )
    )
    monkeypatch.setattr(
        "workflow_studio_sdk.doctor.LoopbackTransport", lambda *_args, **_kwargs: transport
    )
    result = live_readiness(
        "http://127.0.0.1:8765",
        sdk_version=__version__,
        timeout=5,
        release_id=None,
        release_digest=None,
        access_code=None,
    )
    assert result["capabilities"] == "incompatible"
    assert result["code"] == "incompatible_runtime"
    assert result["event_envelope_versions"] == []
    assert result["ready"] is False
    assert transport.calls == [("GET", "/api/session"), ("GET", "/api/capabilities")]
