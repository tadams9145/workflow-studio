"""Offline tests for the independent Azure Monitor anchor transport."""

import http.client
import json
import operator
import re
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from workflow_studio_server.contracts import digest, encoded
from workflow_studio_server.store.audit import AnchorConflict
from workflow_studio_server.store.entra import Token
from workflow_studio_server.store.monitor_anchors import (
    INGEST_AUDIENCE,
    QUERY_AUDIENCE,
    MonitorAnchors,
    Response,
    open_anchors,
)
from workflow_studio_server.store.postgres import StoreUnavailable

from studio_tests.test_pricing_v2_retention import POLICY, STANDARD, _decide, _later, _send
from studio_tests.test_pricing_v2_retention import v2 as v2

STORE = "0123456789abcdef0123456789abcdef"
AT = "2026-12-12T00:00:00+00:00"
TEST_ENV = {
    "STUDIO_AUDIT_WORKSPACE_ID": "00000000-0000-4000-8000-000000000001",
    "STUDIO_AUDIT_INGESTION_ENDPOINT": "https://synthetic.east.ingest.monitor.azure.com",
    "STUDIO_AUDIT_DCR_ID": "dcr-0123456789abcdef0123456789abcdef",
    "AZURE_CLIENT_ID": "00000000-0000-4000-8000-000000000002",
}


def journal(count: int, *, store=STORE):
    entries = []
    for sequence in range(1, count + 1):
        entry: dict[str, Any] = {
            "sequence": sequence,
            "actor": "studio",
            "actor_kind": "system",
            "action": "retention",
            "kind": "retention",
            "target": "requests=0;access_records=0;deleted_drafts=0",
            "digest": digest([]),
            "time": AT,
            "previous_hash": entries[-1]["hash"] if entries else "0" * 64,
            "changes": [],
        }
        entry["hash"] = digest(["studio.audit.v1", store, "lab", entry])
        entries.append(entry)
    return entries


class Monitor:
    def __init__(self):
        self.written = []
        self.visible = []
        self.audiences = []
        self.queries = []
        self.partial = False
        self.hide_writes = False
        self.fail_write = False
        self.fail_read = False
        self.drop_probe_body = False
        self.hidden_parts = set()

    def fetch(self, audience):
        self.audiences.append(audience)
        return Token("synthetic-token", datetime.fromisoformat(AT).timestamp() + 10_000)

    def send(self, url, headers, data, seconds):
        assert headers["Authorization"] == "Bearer synthetic-token"
        assert headers["Content-Type"] == "application/json"
        assert seconds > 0
        if "/dataCollectionRules/" in url:
            assert url.startswith(TEST_ENV["STUDIO_AUDIT_INGESTION_ENDPOINT"])
            assert len(data) < 1024 * 1024
            if self.fail_write:
                return Response(503, b"provider diagnostic must not escape")
            values = json.loads(data)
            assert all(len(value["Entry"].encode()) <= 64 * 1024 for value in values)
            self.written.extend(values)
            if not self.hide_writes:
                self.visible.extend(
                    {**value, "Entry": ""}
                    if self.drop_probe_body and value["Sequence"] == 0
                    else value
                    for value in values
                    if value["Sequence"] >= 0
                    or json.loads(value["Entry"])["part"] not in self.hidden_parts
                )
            return Response(204, b"")
        assert (
            url
            == "https://api.loganalytics.io/v1/workspaces/"
            + TEST_ENV["STUDIO_AUDIT_WORKSPACE_ID"]
            + "/query"
        )
        if self.fail_read:
            raise http.client.IncompleteRead(b"provider diagnostic must not escape")
        query = json.loads(data)["query"]
        assert "StudioAuditAnchors_CL" in query
        self.queries.append(query)
        candidates = self.visible
        for field in ("StoreId", "Team", "Hash"):
            if match := re.search(rf'{field} == ("[^"]+")', query):
                candidates = [row for row in candidates if row[field] == json.loads(match[1])]
        for match in re.finditer(r"Sequence (>=|>|==) (-?\d+)", query):
            value = int(match[2])
            relation = {">": operator.gt, ">=": operator.ge, "==": operator.eq}[match[1]]
            candidates = [row for row in candidates if relation(row["Sequence"], value)]
        if "distinct " in query:
            fields = re.search(r"distinct ([^|]+)", query)[1].strip().split(", ")
            columns = [
                (field, "datetime" if field == "TimeGenerated" else "string") for field in fields
            ]
            rows = [
                list(row)
                for row in sorted({tuple(item[field] for field in fields) for item in candidates})
            ]
        elif " by Part" in query:
            columns = [("Part", "long"), ("Variants", "dynamic")]
            cursor = int(re.search(r"Part > (-?\d+)", query)[1])
            parts = {}
            for row in candidates:
                number = json.loads(row["Entry"])["part"]
                if number > cursor:
                    parts.setdefault(number, set()).add(row["Entry"])
            rows = [[number, sorted(parts[number])[:2]] for number in sorted(parts)]
        else:
            columns = [("Sequence", "long"), ("Variants", "dynamic")]
            grouped = {}
            for row in candidates:
                grouped.setdefault(row["Sequence"], set()).add(f"{row['Hash']}:{row['Entry']}")
            rows = [[n, sorted(grouped[n])[:2]] for n in sorted(grouped, reverse=" desc" in query)]
        if limit := re.search(r"(?:take|top) (\d+)", query):
            rows = rows[: int(limit[1])]
        response = {
            "tables": [
                {
                    "name": "PrimaryResult",
                    "columns": [{"name": name, "type": kind} for name, kind in columns],
                    "rows": rows,
                }
            ]
        }
        if self.partial:
            response["error"] = {"code": "PartialError"}
        return Response(200, encoded(response).encode())


def open_fixture(monitor, *, store=STORE):
    return open_anchors(
        TEST_ENV,
        store,
        transport=monitor.send,
        fetch=monitor.fetch,
        clock=lambda: 0,
        now=lambda: datetime.fromisoformat(AT),
    )


def test_workspace_and_ingestion_are_proved_by_a_read_back_canary():
    monitor = Monitor()
    stream = open_fixture(monitor)
    assert monitor.audiences == [QUERY_AUDIENCE, INGEST_AUDIENCE]
    assert stream.teams(STORE) == []
    assert stream.head(STORE, "lab") is None
    assert len(monitor.written) == 1 and monitor.written[0]["Sequence"] == 0
    stream.close()


@pytest.mark.parametrize(
    "setting",
    [
        "STUDIO_AUDIT_WORKSPACE_ID",
        "STUDIO_AUDIT_INGESTION_ENDPOINT",
        "STUDIO_AUDIT_DCR_ID",
        "AZURE_CLIENT_ID",
    ],
)
def test_missing_configuration_refuses_before_transport(setting):
    monitor = Monitor()
    with pytest.raises(StoreUnavailable, match=setting):
        open_anchors({**TEST_ENV, setting: ""}, STORE, transport=monitor.send, fetch=monitor.fetch)
    assert not monitor.queries and not monitor.written


def test_send_is_ordered_and_readback_pages_and_deduplicates(monkeypatch):
    monkeypatch.setattr(MonitorAnchors, "page_size", 2)
    monitor = Monitor()
    stream = open_fixture(monitor)
    entries = journal(5)
    with pytest.raises(AnchorConflict):
        stream.send(STORE, "lab", entries[1], AT)
    for entry in entries:
        stream.send(STORE, "lab", entry, AT)
    stream.send(STORE, "lab", entries[-1], "2026-12-12T01:00:00+00:00")
    assert [record["Sequence"] for record in monitor.written] == [0, 1, 2, 3, 4, 5, 5]
    assert stream.teams(STORE) == ["lab"]
    assert stream.head(STORE, "lab") == entries[-1]
    assert stream.after(STORE, "lab", 1) == entries[1:]
    assert stream.after(STORE, "lab", 1, 1) == entries[1:2]
    assert sum("Sequence >" in query and "| take" in query for query in monitor.queries) >= 3


def test_incomplete_read_and_conflicting_anchors_fail_closed():
    monitor = Monitor()
    stream = open_fixture(monitor)
    first, second = journal(2)
    stream.send(STORE, "lab", first, AT)
    stream.send(STORE, "lab", second, AT)
    monitor.partial = True
    with pytest.raises(OSError):
        stream.head(STORE, "lab")
    with pytest.raises(OSError):
        stream.after(STORE, "lab", 0)
    monitor.partial = False
    monitor.visible.append({**monitor.visible[-1], "Hash": "0" * 64})
    with pytest.raises(AnchorConflict):
        stream.head(STORE, "lab")
    with pytest.raises(AnchorConflict):
        stream.after(STORE, "lab", 0)


def test_ingestion_acknowledgement_is_not_a_readback_and_outages_are_retryable():
    monitor = Monitor()
    stream = open_fixture(monitor)
    first, second = journal(2)
    monitor.hide_writes = True
    stream.send(STORE, "lab", first, AT)
    assert stream.head(STORE, "lab") is None
    monitor.fail_write = True
    with pytest.raises(OSError, match="delivery"):
        stream.send(STORE, "lab", second, AT)
    monitor.fail_write = False
    monitor.visible.append(monitor.written[-1])
    monitor.hide_writes = False
    stream.send(STORE, "lab", second, AT)
    assert stream.after(STORE, "lab", 0) == [first, second]
    monitor.fail_read = True
    with pytest.raises(OSError, match="read"):
        stream.head(STORE, "lab")


def test_unknown_metadata_cannot_be_uploaded():
    monitor = Monitor()
    stream = open_fixture(monitor)
    [entry] = journal(1)
    entry["content"] = "synthetic field that cannot leave the store"
    with pytest.raises(AnchorConflict):
        stream.send(STORE, "lab", entry, AT)
    assert [record["Sequence"] for record in monitor.written] == [0]


def test_startup_refuses_when_the_write_never_reaches_its_query_stream():
    monitor = Monitor()
    monitor.hide_writes = True
    seconds = 0.0

    def advance(sleep):
        nonlocal seconds
        seconds += sleep

    with pytest.raises(StoreUnavailable, match="read-back timed out"):
        open_anchors(
            TEST_ENV,
            STORE,
            transport=monitor.send,
            fetch=monitor.fetch,
            clock=lambda: seconds,
            now=lambda: datetime.fromisoformat(AT),
            wait=advance,
        )
    assert seconds == 420
    assert [item["Sequence"] for item in monitor.written] == [0]


def test_startup_observes_a_delayed_canary_after_transient_query_failure():
    monitor = Monitor()
    monitor.hide_writes = True
    seconds = 0.0

    def advance(sleep):
        nonlocal seconds
        seconds += sleep
        monitor.fail_read = seconds == 185
        if seconds == 190:
            monitor.visible.extend(monitor.written)

    stream = open_anchors(
        TEST_ENV,
        STORE,
        transport=monitor.send,
        fetch=monitor.fetch,
        clock=lambda: seconds,
        now=lambda: datetime.fromisoformat(AT),
        wait=advance,
    )
    assert seconds == 190
    assert len(monitor.written) == 1
    stream.close()


def test_startup_refuses_a_readable_probe_whose_payload_was_dropped():
    monitor = Monitor()
    monitor.drop_probe_body = True
    with pytest.raises(AnchorConflict, match="readiness witness"):
        open_fixture(monitor)


def test_startup_refuses_a_stream_bound_to_another_database():
    monitor = Monitor()
    stream = open_fixture(monitor)
    stream.send(STORE, "lab", journal(1)[0], AT)
    stream.close()
    with pytest.raises(AnchorConflict, match="database"):
        open_fixture(monitor, store="a" * 32)


@pytest.mark.parametrize(
    "endpoint",
    [
        "http://synthetic.east.ingest.monitor.azure.com",
        "https://synthetic.east.ingest.monitor.azure.com.example.test",
        "https://user@synthetic.east.ingest.monitor.azure.com",
        "https://synthetic.east.ingest.monitor.azure.com/alternate",
    ],
)
def test_refused_origin_gets_no_credentials(endpoint):
    monitor = Monitor()
    with pytest.raises(StoreUnavailable, match="STUDIO_AUDIT_INGESTION_ENDPOINT"):
        open_anchors(
            {**TEST_ENV, "STUDIO_AUDIT_INGESTION_ENDPOINT": endpoint},
            STORE,
            transport=monitor.send,
            fetch=monitor.fetch,
        )
    assert monitor.audiences == []


def test_readback_reports_a_missing_sequence_instead_of_returning_half_a_restore():
    monitor = Monitor()
    stream = open_fixture(monitor)
    for entry in journal(3):
        stream.send(STORE, "lab", entry, AT)
    monitor.visible = [row for row in monitor.visible if row["Sequence"] != 2]
    with pytest.raises(OSError, match="missing sequence"):
        stream.after(STORE, "lab", 0)


def test_studio_retries_an_outage_and_reconciles_a_real_restore(tmp_path):
    import shutil
    from contextlib import closing

    from workflow_studio_server.row_auth import as_ring
    from workflow_studio_server.runtime import Studio
    from workflow_studio_server.store import IDENTITY, SQLiteStore

    path = tmp_path / "studio.sqlite"
    backup = tmp_path / "before-restriction.sqlite"
    monitor = Monitor()
    key = as_ring(bytes(range(32)))

    def open_studio():
        store = SQLiteStore(path, key=key)
        anchors = open_fixture(monitor, store=store.get(*IDENTITY)["id"])
        return Studio(store, key_provider=lambda: key, anchors=anchors)

    with closing(open_studio()) as s:
        release = s.publish("lab", "service-brief", 1)["id"]
        s.activate("lab", release, actor="publisher")
    shutil.copyfile(path, backup)

    with closing(open_studio()) as s:
        before = s.audit_chain.anchors.head(s._store_id, "lab")
        decision_time = datetime.now(UTC)
        clock = decision_time
        s.clock = lambda: clock.isoformat()
        monitor.fail_write = True
        s.quarantine("lab", release, actor="publisher")
        s.audit_chain.flush()
        assert s.audit_chain.anchor_failures == 1
        assert s.get("release_governance", release, "lab")["status"] == "quarantined"
        assert s.audit_chain.anchors.head(s._store_id, "lab") == before
        monitor.fail_write = False
        clock += timedelta(hours=1)
        s.audit_chain.flush()
        newest = s.audit_chain.anchors.head(s._store_id, "lab")
        assert newest["action"] == "quarantine"
        delivery = next(
            row
            for row in reversed(monitor.written)
            if row["Team"] == "lab" and row["Sequence"] == newest["sequence"]
        )
        assert delivery["TimeGenerated"] == clock.isoformat()
        assert json.loads(delivery["Entry"])["time"] == decision_time.isoformat()
        clock += timedelta(hours=1)
        s.audit_chain.flush(heartbeat=True)
        heartbeat = next(
            row
            for row in reversed(monitor.written)
            if row["Team"] == "lab" and row["Sequence"] == newest["sequence"]
        )
        assert heartbeat == {**delivery, "TimeGenerated": clock.isoformat()}
        assert s.audit_chain.verify("lab")["status"] == "ok"
    shutil.copyfile(backup, path)

    with closing(open_studio()) as s:
        assert s.audit_chain.status("lab") == "restore_required"
        restored = s.audit_chain.reconcile("lab", "publisher")
        assert restored["restrictions"] == [newest]
        assert s.get("release_governance", release, "lab")["status"] == "quarantined"
        assert s.audit_chain.verify("lab")["status"] == "ok"
        s.audit_chain.flush()
        last = next(row for row in reversed(monitor.visible) if row["Team"] == "lab")
        monitor.visible.append({**last, "Hash": "0" * 64})
        assert s.audit_chain.verify("lab")["reason"] == "anchor_conflict"


def test_production_registers_the_store_bound_factory():
    from workflow_studio_server import hosted

    assert hosted.BUILT.anchors is open_anchors
    assert hosted.load_config({}).production_anchors is None


def test_a_managed_identity_selector_and_its_header_stay_on_the_platform_call(monkeypatch):
    from io import BytesIO
    from urllib.parse import parse_qs, urlsplit

    from workflow_studio_server.store import entra, monitor_anchors

    monitor = Monitor()
    requests = []

    class PlatformResponse(BytesIO):
        status = 200

    class LocalPlatform:
        def open(self, request, *, timeout):
            requests.append(request)
            return PlatformResponse(
                encoded(
                    {
                        "access_token": "synthetic-token",
                        "expires_on": datetime.fromisoformat(AT).timestamp() + 10_000,
                    }
                ).encode()
            )

    def use_local_platform(environ, *, opener, client_id):
        assert client_id == TEST_ENV["AZURE_CLIENT_ID"]
        return entra.platform_fetch(environ, opener=LocalPlatform(), client_id=client_id)

    monkeypatch.setattr(monitor_anchors, "platform_fetch", use_local_platform)
    environment = {
        **TEST_ENV,
        "IDENTITY_ENDPOINT": "http://127.0.0.1/identity",
        "IDENTITY_HEADER": "synthetic-platform-header",
    }
    stream = open_anchors(
        environment, STORE, transport=monitor.send, now=lambda: datetime.fromisoformat(AT)
    )
    stream.close()
    assert len(requests) == 2
    assert {parse_qs(urlsplit(request.full_url).query)["resource"][0] for request in requests} == {
        QUERY_AUDIENCE,
        INGEST_AUDIENCE,
    }
    for request in requests:
        parsed = urlsplit(request.full_url)
        assert parsed.hostname == "127.0.0.1" and parsed.path == "/identity"
        assert parse_qs(parsed.query)["client_id"] == [TEST_ENV["AZURE_CLIENT_ID"]]
        assert request.get_header("X-identity-header") == "synthetic-platform-header"


def test_readback_behind_a_previously_observed_witness_is_unavailable():
    monitor = Monitor()
    stream = open_fixture(monitor)
    for entry in journal(2):
        stream.send(STORE, "lab", entry, AT)
    assert stream.head(STORE, "lab")["sequence"] == 2
    monitor.visible = [item for item in monitor.visible if item["Sequence"] < 2]
    with pytest.raises(OSError, match="last witness"):
        stream.head(STORE, "lab")


def _large_retention():
    from workflow_studio_server.recording import retention_proof

    first, original, following = journal(3)
    kinds = ("pricing_v2_run", "pricing_v2_result", "run", "review")
    original["target"] = "requests=3000;access_records=0;deleted_drafts=0"
    original["retention_proofs"] = sorted(
        retention_proof(
            kinds[i % len(kinds)], f"synthetic_{i:024x}", i + 1, digest(["synthetic", i])
        )
        for i in range(6_000)
    )
    original["hash"] = digest(
        ["studio.audit.v1", STORE, "lab", {k: v for k, v in original.items() if k != "hash"}]
    )
    following["previous_hash"] = original["hash"]
    following["hash"] = digest(
        ["studio.audit.v1", STORE, "lab", {k: v for k, v in following.items() if k != "hash"}]
    )
    assert len(encoded(original).encode()) > 64 * 1024
    return first, original, following


def test_historical_large_retention_anchor_retries_and_preserves_later_delivery(monkeypatch):
    monkeypatch.setattr(MonitorAnchors, "page_size", 2)
    monitor = Monitor()
    stream = open_fixture(monitor)
    first, old, following = _large_retention()
    canonical = encoded(old)
    later = "2026-12-12T01:00:00+00:00"
    stream.send(STORE, "lab", first, AT)

    monitor.hidden_parts = {1}
    with pytest.raises(OSError, match="incomplete"):
        stream.send(STORE, "lab", old, later)
    assert stream.head(STORE, "lab") == first
    assert not any(row["Sequence"] == old["sequence"] for row in monitor.written)

    monitor.hidden_parts.clear()
    stream.send(STORE, "lab", old, later)
    marker = monitor.written[-1]
    assert marker["Hash"] == old["hash"] and marker["Sequence"] == old["sequence"]
    assert json.loads(marker["Entry"])["time"] == old["time"]
    assert encoded(stream.head(STORE, "lab")) == canonical
    assert any("Part > 1" in query for query in monitor.queries)

    heartbeat = "2026-12-12T02:00:00+00:00"
    stream.send(STORE, "lab", old, heartbeat)
    assert monitor.written[-1] == {**marker, "TimeGenerated": heartbeat}
    stream.send(STORE, "lab", following, heartbeat)
    stream.close()

    reopened = open_fixture(monitor)
    assert reopened.after(STORE, "lab", 0) == [first, old, following]
    assert encoded(old) == canonical


def test_missing_or_conflicting_fragment_refuses_readback_of_a_committed_manifest():
    monitor = Monitor()
    stream = open_fixture(monitor)
    first, old, _ = _large_retention()
    stream.send(STORE, "lab", first, AT)
    stream.send(STORE, "lab", old, AT)
    [removed] = [
        row
        for row in monitor.visible
        if row["Sequence"] == -old["sequence"] and json.loads(row["Entry"])["part"] == 1
    ]
    monitor.visible.remove(removed)
    with pytest.raises(OSError, match="incomplete"):
        stream.head(STORE, "lab")
    monitor.visible.append(removed)
    wrong = {**json.loads(removed["Entry"]), "data": "YQ=="}
    monitor.visible.append({**removed, "Entry": encoded(wrong)})
    with pytest.raises(AnchorConflict, match="parts"):
        stream.head(STORE, "lab")


def test_real_mixed_retention_event_round_trips_without_changing_local_evidence(v2):
    from workflow_studio_server import content_access

    studio, clients = v2
    _, pricing = _send(clients, STANDARD.acr_id, "mixed-anchor-pricing")
    assert _decide(clients, pricing, "approve").status_code == 200
    release = studio.publish("lab", "service-brief", 1)["id"]
    studio.activate("lab", release, actor="publisher")
    ordinary = studio.run(
        "lab", release, {"case_id": "CASE-1042"}, "mixed-anchor-ordinary", actor="requester"
    )
    report = content_access.run_retention(studio, "lab", POLICY, now=_later(31))
    assert set(report.deleted["requests"]) == {ordinary["id"], pricing}
    entries = studio.audit_chain.entries("lab")
    swept = entries[-1]
    assert swept["action"] == "retention" and len(swept["retention_proofs"]) == 3

    monitor = Monitor()
    stream = open_fixture(monitor, store=studio._store_id)
    for entry in entries:
        stream.send(studio._store_id, "lab", entry, AT)
    assert stream.after(studio._store_id, "lab", 0) == entries
    assert studio.audit_chain.entries("lab") == entries
    assert studio.audit_chain.verify("lab")["status"] == "ok"


@pytest.mark.parametrize("size", [64 * 1024, 64 * 1024 + 1])
def test_provider_cell_limit_is_a_transport_boundary(size):
    monitor = Monitor()
    stream = open_fixture(monitor)
    [entry] = journal(1)
    entry["retention_proofs"] = [digest(i) for i in range(970)]
    entry["target"] += "x" * (size - len(encoded(entry).encode()))
    entry["hash"] = digest(
        ["studio.audit.v1", STORE, "lab", {k: v for k, v in entry.items() if k != "hash"}]
    )
    assert len(encoded(entry).encode()) == size
    stream.send(STORE, "lab", entry, AT)
    assert any(row["Sequence"] < 0 for row in monitor.written) == (size > 64 * 1024)
    assert stream.head(STORE, "lab") == entry
