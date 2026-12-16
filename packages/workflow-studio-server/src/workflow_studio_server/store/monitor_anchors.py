"""Independent C-11 delivery and C-21 read-back for Studio's dedicated anchor table."""

import base64
import http.client
import json
import re
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from itertools import batched
from typing import Any
from uuid import uuid4

from ..contracts import digest, encoded
from .audit import AnchorConflict, Entry
from .entra import DatabaseTokens, Fetch, platform_fetch, token_opener
from .postgres import StoreUnavailable

TABLE = "StudioAuditAnchors_CL"
STREAM = f"Custom-{TABLE}"
INGEST_AUDIENCE = "https://monitor.azure.com"
QUERY_AUDIENCE = "https://api.loganalytics.io"
_PROBE = "studio-anchor-probe"
_TIMEOUT = 8.0
_READY_FOR = 420.0
_MAX_REPLY = 16 * 1024 * 1024
# Azure's field limit applies to each cell. Base64 of a 40 KiB part fits with its
# envelope, and eight such records fit within the Logs Ingestion request limit.
_MAX_ENTRY = 64 * 1024
_PART_BYTES = 40 * 1024
_PART_BATCH = 8
_MAX_PENDING = 256
_MAX_SEQUENCE = (1 << 63) - 1
_MAX_TEAMS = 1000
_HEX = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[0-9a-f]{32}")
_GUID = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_DCR = re.compile(r"dcr-[0-9a-f]{32}")
_INGEST_HOST = re.compile(r"[a-z0-9.-]+\.ingest\.monitor\.azure\.com")
_OPENER = token_opener(urllib.request.ProxyHandler({}))
_ENTRY_COLUMNS = (("Sequence", "long"), ("Variants", "dynamic"))
_PART_COLUMNS = (("Part", "long"), ("Variants", "dynamic"))
_META = ("actor", "action", "kind", "target")
_REQUIRED = frozenset(
    (*_META, "actor_kind", "sequence", "digest", "time", "previous_hash", "hash", "changes")
)
_OPTIONAL = frozenset(
    {
        "packet_digest",
        "request_id",
        "removed_right",
        "reconciliation",
        "restored_range",
        "retired_from",
        "retention_proofs",
    }
)


class AnchorUnavailable(OSError):
    """Delivery or read-back did not establish a usable anchor."""


class _TransientRead(AnchorUnavailable):
    """Only the startup canary may retry a temporary query failure."""


@dataclass(frozen=True)
class Response:
    status: int
    body: bytes


Transport = Callable[[str, Mapping[str, str], bytes, float], Response]


def _post(url: str, headers: Mapping[str, str], data: bytes, seconds: float) -> Response:
    request = urllib.request.Request(url, data=data, headers=dict(headers), method="POST")
    try:
        with _OPENER.open(request, timeout=seconds) as answer:
            return Response(answer.status, answer.read(_MAX_REPLY + 1))
    except urllib.error.HTTPError as error:
        with error:
            return Response(error.code, b"")


def _setting(environ: Mapping[str, str], name: str, pattern: re.Pattern[str]) -> str:
    value = environ.get(name, "")
    if not pattern.fullmatch(value):
        raise StoreUnavailable(f"Set {name} for the independent audit anchor stream.")
    return value


def _ingestion_endpoint(environ: Mapping[str, str]) -> str:
    name = "STUDIO_AUDIT_INGESTION_ENDPOINT"
    value = environ.get(name, "").removesuffix("/")
    host = value.removeprefix("https://")
    if value != f"https://{host}" or not _INGEST_HOST.fullmatch(host):
        raise StoreUnavailable(f"Set {name} to the Azure Monitor Logs Ingestion HTTPS origin.")
    return value


def _safe_string(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 1024 and value.isprintable()


def _hex(value: Any) -> bool:
    return isinstance(value, str) and _HEX.fullmatch(value) is not None


def _sequence(value: Any) -> bool:
    return type(value) is int and 0 < value <= _MAX_SEQUENCE


def _time(value: Any) -> bool:
    try:
        return isinstance(value, str) and datetime.fromisoformat(value).utcoffset() is not None
    except ValueError:
        return False


def _interval(value: Any) -> bool:
    return (
        isinstance(value, (list, tuple))
        and len(value) == 2
        and all(_sequence(number) for number in value)
        and value[0] <= value[1]
    )


def _variants(value: Any) -> list[str]:
    if isinstance(value, str):
        value = json.loads(value)
    if not isinstance(value, list) or not value or not all(isinstance(item, str) for item in value):
        raise ValueError()
    return value


def _entry(store: str, team: str, entry: Any) -> Entry:
    def valid_link(row: Any) -> bool:
        return (
            isinstance(row, dict)
            and set(row) == {"kind", "id", "digest"}
            and _safe_string(row["kind"])
            and _safe_string(row["id"])
            and _hex(row["digest"])
        )

    if (
        not isinstance(entry, dict)
        or not _REQUIRED <= entry.keys()
        or bool(entry.keys() - _REQUIRED - _OPTIONAL)
        or not all(_safe_string(entry[field]) for field in _META)
        or entry["actor_kind"] not in ("person", "application", "rehearsal_application", "system")
        or not _sequence(entry["sequence"])
        or not _time(entry["time"])
        or not all(_hex(entry[field]) for field in ("previous_hash", "hash", "digest"))
        or (entry["sequence"] == 1 and entry["previous_hash"] != "0" * 64)
        or not isinstance(entry["changes"], list)
        or not all(valid_link(row) for row in entry["changes"])
    ):
        raise AnchorConflict("The anchor contains invalid audit metadata.")
    validators: dict[str, Callable[[Any], bool]] = {
        "packet_digest": _hex,
        "request_id": _safe_string,
        "removed_right": _safe_string,
        "reconciliation": _sequence,
        "restored_range": _interval,
        "retired_from": lambda value: value in ("active", "quarantined"),
        "retention_proofs": lambda value: isinstance(value, list) and all(map(_hex, value)),
    }
    if any(field in entry and not test(entry[field]) for field, test in validators.items()):
        raise AnchorConflict("The anchor contains invalid audit metadata.")
    content = {field: value for field, value in entry.items() if field != "hash"}
    if digest(["studio.audit.v1", store, team, content]) != entry["hash"]:
        raise AnchorConflict("The anchor did not match its audit hash.")
    return entry


class MonitorAnchors:
    """An append-only stream. Read-back never treats a send acknowledgement as evidence."""

    page_size = 64

    def __init__(
        self,
        store: str,
        ingest: str,
        query: str,
        fetch: Fetch,
        transport: Transport,
        clock: Callable[[], float],
    ) -> None:
        self._store = store
        self._ingest_url = ingest
        self._query_url = query
        self._transport = transport
        self._tokens = {
            INGEST_AUDIENCE: DatabaseTokens(fetch, audience=INGEST_AUDIENCE, clock=clock),
            QUERY_AUDIENCE: DatabaseTokens(fetch, audience=QUERY_AUDIENCE, clock=clock),
        }
        self._lock = threading.RLock()
        self._tail: dict[str, tuple[int, str]] = {}
        self._observed: dict[str, tuple[int, str]] = {}
        self._pending: dict[str, dict[int, str]] = {}

    def _call(self, audience: str, url: str, data: object, status: int, label: str) -> bytes:
        try:
            reply = self._transport(
                url,
                {
                    "Authorization": f"Bearer {self._tokens[audience]()}",
                    "Content-Type": "application/json",
                },
                encoded(data).encode(),
                _TIMEOUT,
            )
            if audience == QUERY_AUDIENCE and reply.status in (408, 429, 500, 502, 503, 504):
                raise _TransientRead("Audit anchor read-back was unavailable.")
            if reply.status != status or len(reply.body) > _MAX_REPLY:
                raise ValueError()
        except (OSError, http.client.HTTPException):
            error = _TransientRead if audience == QUERY_AUDIENCE else AnchorUnavailable
            raise error(f"Audit anchor {label} was unavailable.") from None
        except (ValueError, StoreUnavailable, KeyError):
            # Neither credential values nor a provider's diagnostic body cross this boundary.
            raise AnchorUnavailable(f"Audit anchor {label} was unavailable.") from None
        return reply.body

    def _rows(
        self,
        query: str,
        columns: tuple[tuple[str, str], ...],
        limit: int,
    ) -> list[list[Any]]:
        raw = self._call(QUERY_AUDIENCE, self._query_url, {"query": query}, 200, "read-back")
        try:
            response = json.loads(raw)
            tables = response["tables"]
            if response.get("error") is not None or len(tables) != 1:
                raise ValueError()
            table = tables[0]
            received = tuple((item["name"], item["type"]) for item in table["columns"])
            rows = table["rows"]
            if (
                table["name"] != "PrimaryResult"
                or received != columns
                or not isinstance(rows, list)
                or len(rows) > limit
                or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)
            ):
                raise ValueError()
        except (ValueError, KeyError, AttributeError, TypeError, IndexError, RecursionError):
            raise AnchorUnavailable("Audit anchor read-back was incomplete.") from None
        return rows

    def _identity(self, store: str, team: str | None = None) -> None:
        if store != self._store or (team is not None and not _safe_string(team)):
            raise AnchorConflict("The audit stream identity did not match.")

    def _selection(self, store: str, team: str | None = None) -> str:
        self._identity(store, team)
        query = f"{TABLE} | where StoreId == {encoded(store)} | where Sequence > 0"
        return query if team is None else f"{query} | where Team == {encoded(team)}"

    def _distinct(self, query: str, column: str, limit: int) -> list[str]:
        rows = self._rows(
            f"{query} | distinct {column} | take {limit}", ((column, "string"),), limit
        )
        names = [row[0] for row in rows]
        if any(not _safe_string(name) for name in names) or len(names) != len(set(names)):
            raise AnchorUnavailable("Audit anchor read-back returned invalid identities.")
        return sorted(names)

    def teams(self, store: str) -> list[str]:
        teams = self._distinct(self._selection(store), "Team", _MAX_TEAMS + 1)
        if len(teams) > _MAX_TEAMS:
            raise AnchorUnavailable("Audit anchor read-back exceeded the team bound.")
        return teams

    def _read_parts(self, team: str, number: int, fingerprint: str, size: int) -> bytes:
        # Negative sequences are staging rows. They never count as delivered anchors.
        query = (
            f"{TABLE} | where StoreId == {encoded(self._store)} | where Team == {encoded(team)}"
            f" | where Sequence == {-number} | where Hash == {encoded(fingerprint)}"
            " | extend Part = tolong(parse_json(Entry).part)"
        )
        parts: list[bytes] = []
        while len(parts) < size:
            cursor = len(parts) - 1
            page = self._rows(
                f"{query} | where Part > {cursor}"
                " | summarize Variants = make_set(Entry, 2) by Part"
                f" | project Part, Variants | order by Part asc | take {self.page_size}",
                _PART_COLUMNS,
                self.page_size,
            )
            if not page:
                raise AnchorUnavailable("Audit anchor parts are incomplete.")
            for index, raw in page:
                if type(index) is not int or index < 0 or index >= size:
                    raise AnchorConflict("Audit anchor parts have an invalid index.")
                if index != len(parts):
                    raise AnchorUnavailable("Audit anchor parts are incomplete.")
                try:
                    variants = _variants(raw)
                    if len(variants) != 1:
                        raise AnchorConflict("Different audit anchor parts share an index.")
                    part = json.loads(variants[0])
                    if (
                        set(part) != {"part", "data"}
                        or type(part["part"]) is not int
                        or part["part"] != index
                    ):
                        raise ValueError()
                    data = base64.b64decode(part["data"], validate=True)
                    if not 0 < len(data) <= _PART_BYTES or (
                        index < size - 1 and len(data) != _PART_BYTES
                    ):
                        raise ValueError()
                except AnchorConflict:
                    raise
                except (ValueError, TypeError, KeyError, RecursionError):
                    raise AnchorConflict("An audit anchor part is malformed.") from None
                parts.append(data)
        return b"".join(parts)

    def _read_entry(self, team: str, number: int, fingerprint: str, body: str) -> Entry:
        entry = json.loads(body)
        if isinstance(entry, dict) and "parts" in entry:
            if (
                set(entry) != {"parts", "time"}
                or not _sequence(entry["parts"])
                or not _time(entry["time"])
                or not _hex(fingerprint)
            ):
                raise AnchorConflict("The audit anchor parts manifest is invalid.")
            clock = entry["time"]
            payload = self._read_parts(team, number, fingerprint, entry["parts"])
            entry = json.loads(payload)
            if (
                not isinstance(entry, dict)
                or entry.get("time") != clock
                or encoded(entry).encode() != payload
            ):
                raise AnchorConflict("The audit anchor parts did not match their manifest.")
        return _entry(self._store, team, entry)

    def _entries(self, query: str, team: str, limit: int, *, order: str) -> list[Entry]:
        query += (
            ' | summarize Variants = make_set(strcat(Hash, ":", Entry), 2) by Sequence'
            f" | project Sequence, Variants | order by Sequence {order} | take {limit}"
        )
        result = []
        for number, raw in self._rows(query, _ENTRY_COLUMNS, limit):
            try:
                variants = _variants(raw)
                if not _sequence(number):
                    raise ValueError()
                if len(variants) != 1:
                    raise AnchorConflict("Different audit witnesses share an anchor number.")
                fingerprint, separator, body = variants[0].partition(":")
                if not separator or len(body.encode()) > _MAX_ENTRY:
                    raise ValueError()
                entry = self._read_entry(team, number, fingerprint, body)
            except AnchorConflict:
                raise
            except (ValueError, TypeError, KeyError, RecursionError):
                raise AnchorUnavailable(
                    "Audit anchor read-back did not contain a complete witness."
                ) from None
            if entry["sequence"] != number or entry["hash"] != fingerprint:
                raise AnchorConflict("The audit witness did not match its anchor.")
            result.append(entry)
        return result

    def after(self, store: str, team: str, sequence: int, limit: int = -1) -> list[Entry]:
        selection = self._selection(store, team)
        if type(sequence) is not int or not 0 <= sequence <= _MAX_SEQUENCE:
            raise AnchorConflict("The audit anchor cursor was invalid.")
        entries: list[Entry] = []
        while limit < 0 or len(entries) < limit:
            size = self.page_size if limit < 0 else min(self.page_size, limit - len(entries))
            page = self._entries(
                f"{selection} | where Sequence > {sequence}", team, size, order="asc"
            )
            for entry in page:
                if entry["sequence"] != sequence + 1:
                    raise AnchorUnavailable("Audit anchor read-back had a missing sequence.")
                if entries and entry["previous_hash"] != entries[-1]["hash"]:
                    raise AnchorConflict("Audit witnesses did not form a chain.")
                entries.append(entry)
                sequence += 1
            if len(page) < size:
                break
        return entries

    def head(self, store: str, team: str) -> Entry | None:
        query = (
            f"let selected = {self._selection(store, team)}; "
            "let newest = toscalar(selected | summarize max(Sequence)); "
            "selected | where Sequence == newest"
        )
        latest = self._entries(query, team, 1, order="desc")
        witnessed = latest[0] if latest else None
        with self._lock:
            previous = self._observed.get(team)
            if previous is not None:
                if witnessed is None or witnessed["sequence"] < previous[0]:
                    raise AnchorUnavailable("Audit anchor read-back moved behind its last witness.")
                if witnessed["sequence"] == previous[0] and witnessed["hash"] != previous[1]:
                    raise AnchorConflict("The external audit witness changed.")
            recent, fingerprint = self._tail.setdefault(team, (0, "0" * 64))
            if witnessed is not None:
                position, witness_hash = witnessed["sequence"], witnessed["hash"]
                pending = self._pending.get(team, {})
                if position in pending and pending[position] != witness_hash:
                    raise AnchorConflict("The external audit witness disagreed with delivery.")
                if position > recent:
                    self._tail[team] = (position, witness_hash)
                elif position == recent and witness_hash != fingerprint:
                    raise AnchorConflict("The external audit witness disagreed with delivery.")
                for number in [number for number in pending if number <= position]:
                    del pending[number]
                self._observed[team] = (position, witness_hash)
        return witnessed

    def _deliver(self, *records: Mapping[str, Any]) -> None:
        self._call(INGEST_AUDIENCE, self._ingest_url, records, 204, "delivery")

    def _stage(self, record: Mapping[str, Any], payload: bytes, clock: str) -> str:
        # Send complete, individually bounded batches. Keep the source bytes and signed
        # journal unchanged, even if this was written before Monitor support existed.
        size = (len(payload) + _PART_BYTES - 1) // _PART_BYTES
        number = record["Sequence"]
        rows = (
            {
                **record,
                "Sequence": -number,
                "Entry": encoded(
                    {
                        "part": index,
                        "data": base64.b64encode(payload[offset : offset + _PART_BYTES]).decode(
                            "ascii"
                        ),
                    }
                ),
            }
            for index, offset in enumerate(range(0, len(payload), _PART_BYTES))
        )
        for batch in batched(rows, _PART_BATCH):
            self._deliver(*batch)
        read_back = self._read_parts(record["Team"], number, record["Hash"], size)
        if read_back != payload:
            raise AnchorConflict("Audit anchor read-back parts changed their payload.")
        return encoded({"parts": size, "time": clock})

    def send(self, store: str, team: str, entry: Entry, sent_at: str) -> None:
        self._identity(store, team)
        entry = _entry(store, team, entry)
        body = encoded(entry)
        if not _time(sent_at):
            raise AnchorConflict("The audit anchor timestamp was invalid.")
        number = entry["sequence"]
        with self._lock:
            if team not in self._tail:
                self.head(store, team)
            position, recent_hash = self._tail[team]
            pending = self._pending.setdefault(team, {})
            if number < position:
                fingerprint = pending.get(number)
                if fingerprint is None:
                    prior = self.after(store, team, number - 1, 1)
                    if not prior:
                        raise AnchorUnavailable("Audit anchor read-back has not caught up.")
                    fingerprint = prior[0]["hash"]
                if fingerprint != entry["hash"]:
                    raise AnchorConflict("Different audit witnesses share an anchor number.")
                return
            if number == position:
                if recent_hash != entry["hash"]:
                    raise AnchorConflict("Different audit witnesses share an anchor number.")
            elif number != position + 1 or recent_hash != entry["previous_hash"]:
                raise AnchorConflict("Audit anchor delivery was out of order.")
            elif len(pending) >= _MAX_PENDING:
                raise AnchorUnavailable("Audit anchor delivery is waiting for read-back.")
            # Delivery time drives silence monitoring. Entry.time stays hash-bound to the
            # original event, so retries and heartbeats have the same place in its history.
            record = {
                "TimeGenerated": sent_at,
                "StoreId": store,
                "Team": team,
                "Sequence": number,
                "Hash": entry["hash"],
                "Entry": body,
            }
            payload = body.encode()
            if len(payload) > _MAX_ENTRY:
                record["Entry"] = self._stage(record, payload, entry["time"])
            self._deliver(record)
            if number > position:
                pending[number] = entry["hash"]
                self._tail[team] = (number, entry["hash"])

    def ready(
        self,
        clock: Callable[[], float],
        now: Callable[[], datetime],
        wait: Callable[[float], None],
    ) -> None:
        known = self._distinct(f"{TABLE} | where Sequence > 0", "StoreId", 2)
        if known and known != [self._store]:
            raise AnchorConflict("The database does not match this audit anchor stream.")
        nonce = uuid4().hex
        fingerprint = digest(["studio.audit.probe.v1", nonce])
        sent_at = now()
        body = encoded({"probe": nonce})
        self._deliver(
            {
                "TimeGenerated": sent_at.isoformat(),
                "StoreId": _PROBE,
                "Team": nonce,
                "Sequence": 0,
                "Hash": fingerprint,
                "Entry": body,
            }
        )
        deadline = clock() + _READY_FOR
        query = (
            f"{TABLE} | where StoreId == {encoded(_PROBE)} | where Team == {encoded(nonce)}"
            " | where Sequence == 0 | distinct TimeGenerated, Hash, Entry | take 2"
        )
        while True:
            try:
                rows = self._rows(
                    query,
                    (("TimeGenerated", "datetime"), ("Hash", "string"), ("Entry", "string")),
                    2,
                )
            except _TransientRead:
                # Keep the same nonce and deadline. Never resend or accept an unverified write.
                rows = []
            if rows:
                observed_at, observed_hash, observed_body = rows[0]
                if (
                    len(rows) == 1
                    and _time(observed_at)
                    and datetime.fromisoformat(observed_at) == sent_at
                    and observed_hash == fingerprint
                    and observed_body == body
                ):
                    return
                raise AnchorConflict("The audit anchor readiness witness did not match.")
            if (remaining := deadline - clock()) <= 0:
                raise AnchorUnavailable("Audit anchor readiness read-back timed out.")
            wait(min(5, remaining))

    def close(self) -> None:
        with self._lock:
            self._tokens.clear()
            self._tail.clear()
            self._observed.clear()
            self._pending.clear()


def open_anchors(
    environ: Mapping[str, str],
    store: str,
    *,
    transport: Transport = _post,
    fetch: Fetch | None = None,
    clock: Callable[[], float] = time.monotonic,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
    wait: Callable[[float], None] = time.sleep,
) -> MonitorAnchors:
    """Open only an independently readable and writable monitoring stream."""
    workspace = _setting(environ, "STUDIO_AUDIT_WORKSPACE_ID", _GUID)
    endpoint = _ingestion_endpoint(environ)
    dcr = _setting(environ, "STUDIO_AUDIT_DCR_ID", _DCR)
    client = _setting(environ, "AZURE_CLIENT_ID", _GUID)
    if not _ID.fullmatch(store):
        raise AnchorConflict("The database identity cannot bind to the audit anchor stream.")
    fetch = fetch or platform_fetch(environ, opener=_OPENER, client_id=client)
    if fetch is None:
        raise StoreUnavailable("The audit anchor stream needs the platform's managed identity.")
    stream = MonitorAnchors(
        store,
        f"{endpoint}/dataCollectionRules/{dcr}/streams/{STREAM}?api-version=2023-01-01",
        f"{QUERY_AUDIENCE}/v1/workspaces/{workspace}/query",
        fetch,
        transport,
        lambda: now().timestamp(),
    )
    try:
        stream.ready(clock, now, wait)
    except AnchorUnavailable as error:
        stream.close()
        raise StoreUnavailable(str(error)) from None
    except AnchorConflict:
        stream.close()
        raise
    return stream
