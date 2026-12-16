"""Document keys for scoped lists. Only verified reads can authorize or project a row.

The JSON expressions are hints, like the existing status column. Column and path names
come from the fixed selections below. All values, including grant values, are parameters.
"""

from dataclasses import dataclass
from typing import Any

from .interface import PAGE_SIZE, Page, Store

# Keep the expressions aligned with migration 0004. The guard permits indexing
# a store with an unreadable legacy row without trying to cast its contents.
SQLITE_RELEASE_INDEX = (
    "CREATE INDEX IF NOT EXISTS list_release_version ON documents (team, "
    "json_extract(CASE WHEN json_valid(body) THEN body END, '$.workflow_id'), "
    "CAST(json_extract(CASE WHEN json_valid(body) THEN body END, '$.version') AS BIGINT) DESC, id) "
    "WHERE kind='release'"
)

# Preserve existing five-column documents, rowids and outstanding cursors. SQLite
# normally reuses the largest deleted rowid. Remember that floor in the deletion
# transaction, and only move a newly inserted row if it would reuse a position.
# UPSERT updates leave order untouched. The in-memory store already uses AUTOINCREMENT.
SQLITE_LIST_SCHEMA = (
    SQLITE_RELEASE_INDEX,
    "CREATE TABLE IF NOT EXISTS list_watermark "
    "(id INTEGER PRIMARY KEY CHECK(id=1), removed INTEGER NOT NULL)",
    "INSERT OR IGNORE INTO list_watermark VALUES(1,0)",
    """CREATE TRIGGER IF NOT EXISTS list_removed AFTER DELETE ON documents BEGIN
        UPDATE list_watermark SET removed=OLD.rowid WHERE removed<OLD.rowid;
    END""",
    """CREATE TRIGGER IF NOT EXISTS list_inserted AFTER INSERT ON documents
    WHEN NEW.rowid <= (SELECT removed FROM list_watermark) BEGIN
        UPDATE documents SET rowid=(SELECT removed+1 FROM list_watermark) WHERE rowid=NEW.rowid;
    END""",
)


@dataclass(frozen=True)
class RecordFilter:
    """Approved fixture identities in scope for one exact certified type pin."""

    pin: str
    key: str
    identities: tuple[str, ...]


@dataclass(frozen=True)
class Selection:
    workflow_id: str | None = None
    divisions: tuple[str, ...] | None = None
    sender: str | None = None
    state: str | None = None
    # Admission references carry a sender. Their division lives on the accepted run.
    sent_run_kind: str | None = None
    include_waiting: bool = False
    release_status: str | None = None
    pricing_type: str | None = None
    # Trusted clock, current maximum age and default age for absent per-version policy.
    evidence_deadline: tuple[str, int, int] | None = None
    # Only for the direct current-version lookup. Its internal key is a version number.
    by_version: bool = False
    # Generic lists mix unscoped records with Finance and scoped type packs.
    finance: tuple[str, ...] | None = None
    records: tuple[RecordFilter, ...] = ()
    # Clock, expiry ceiling, evidence ceiling and Finance evidence lifetime.
    review_deadline: tuple[str, int, int, int] | None = None


@dataclass(frozen=True)
class _SQL:
    postgres: bool

    def field(self, path: str, alias: str = "d") -> str:
        if self.postgres:
            return f"({alias}.data #>> '{{{path.replace('.', ',')}}}')"
        return f"json_extract(CASE WHEN json_valid({alias}.body) THEN {alias}.body END, '$.{path}')"

    def status(self, alias: str) -> str:
        return f"{alias}.status" if self.postgres else self.field("status", alias)

    def version(self, alias: str) -> str:
        version = self.field("version", alias)
        if self.postgres:
            return f"(CASE WHEN {version} ~ '^[1-9][0-9]{{0,18}}$' THEN CAST({version} AS numeric) END)"
        return f"CAST({version} AS BIGINT)"

    def versions(self, alias: str) -> str:
        table = f"documents {alias}"
        return table if self.postgres else table + " INDEXED BY list_release_version"

    def governance(self, alias: str, state: str) -> str:
        # Make the SQLite planner follow the release index in version order.
        join = "JOIN" if self.postgres else "CROSS JOIN"
        return (
            f"{join} documents {state} ON {state}.team={alias}.team AND {state}.id={alias}.id "
            f"AND {state}.kind='release_governance'"
        )

    def pricing_candidate(self) -> str:
        # One representative per workflow, in version order across all pins. If
        # the highest row is another type, keep it only when an older pricing
        # release might still be current after governance verification.
        active = (
            f"FROM {self.versions('v')} {self.governance('v', 'vg')} "
            f"WHERE v.kind='release' AND v.team=d.team AND {self.field('workflow_id', 'v')}="
            f"{self.field('workflow_id')} AND {self.status('vg')}='active' "
            f"AND {self.version('v')} IS NOT NULL"
        )
        pin = "material.spec.certified_type.id"
        # Check the row's own state first. Otherwise SQLite seeks another version
        # for every published and retired row too.
        return (
            f"CASE WHEN {self.status('g')}='active' THEN CASE WHEN "
            f"d.id=(SELECT v.id {active} ORDER BY {self.version('v')} DESC LIMIT 1) "
            f"THEN ({self.field(pin)}=:pricing OR "
            f"EXISTS (SELECT 1 {active} AND {self.field(pin, 'v')}=:pricing)) END END"
        )

    def seconds(self, path: str) -> str:
        field = self.field(path)
        value = f"CAST({field} AS INTEGER)"
        if self.postgres:
            return f"CASE WHEN pg_input_is_valid({field}, 'integer') THEN {value} END"
        return value

    def due(self, mark: str, seconds: str) -> str:
        if self.postgres:
            # A malformed hint must not abort the entire page. PostgreSQL also
            # accepts non-date literals such as infinity, which cannot be subtracted.
            safe = (
                f"CASE WHEN {mark} ~ '^[0-9]{{4}}-' AND pg_input_is_valid({mark}, 'timestamptz') "
                f"THEN CAST({mark} AS timestamptz) END"
            )
            return f"EXTRACT(EPOCH FROM (CAST(:checked AS timestamptz) - {safe})) >= {seconds}"
        # Include the sub-millisecond rounding boundary. Verified records and
        # the exact server clock decide eligibility after retrieval.
        return f"(julianday(:checked) - julianday({mark})) * 86400 >= {seconds} - 0.002"

    def minimum(self, column: str) -> str:
        return f"{'LEAST' if self.postgres else 'min'}(:ceiling, {column})"

    def review_due(self) -> str:
        # A refresh may have backed off. Its next scheduled retry is not the
        # evidence deadline. Follow only the source receipts pinned in this packet.
        if self.postgres:
            pins = "(d.data #> '{packet,receipt_digests}')"
            keys = (
                f"jsonb_object_keys(CASE WHEN jsonb_typeof({pins})='object' THEN {pins} END) "
                "AS pins(key)"
            )
        else:
            keys = "json_each(CASE WHEN json_valid(d.body) THEN d.body END, '$.packet.receipt_digests') pins"
        age = self.minimum(self.seconds("packet.evidence_max_age_seconds"))
        source = self.due(self.field("as_of", "src"), age)
        # SQLite otherwise starts from all the workspace's source receipts and
        # walks this packet's keys once for each one.
        join = "JOIN" if self.postgres else "CROSS JOIN"
        terms = [
            self.due(self.field("packet.expires_at"), "0"),
            self.due(self.field("packet.created_at"), ":expiry"),
            self.due(self.field("_finance.source_as_of", "r"), ":finance_age"),
            f"EXISTS (SELECT 1 FROM {keys} {join} documents src ON src.kind='receipt_source' "
            f"AND src.team=d.team AND src.id=pins.key WHERE {source})",
        ]
        return "(" + " OR ".join(terms) + ")"

    def scope(self, selection: Selection, alias: str, params: dict[str, Any]) -> list[str]:
        tests = []
        if selection.finance is not None:
            division = self.field("_finance.division", alias)
            allowed = _membership(division, selection.finance, "finance_division", params)
            tests.append(f"({division} IS NULL OR {allowed})")
        for i, record in enumerate(selection.records):
            pin = self.field("material.spec.certified_type.digest", "rel")
            params[f"pin{i}"] = record.pin
            if self.postgres:
                value = f"({alias}.data -> 'inputs' ->> CAST(:key{i} AS text))"
                path = record.key
            else:
                value = f"json_extract(CASE WHEN json_valid({alias}.body) THEN {alias}.body END, :key{i})"
                path = f'$.inputs."{record.key}"'
            if record.identities:
                params[f"key{i}"] = path
            allowed = _membership(value, record.identities, f"allowed{i}_", params)
            tests.append(f"({pin} IS NULL OR {pin}<>:pin{i} OR {allowed})")
        return tests


def _membership(column: str, values: tuple[str, ...], prefix: str, params: dict[str, Any]) -> str:
    if not values:
        return "FALSE"
    names = {f"{prefix}{i}": value for i, value in enumerate(values)}
    params.update(names)
    return f"{column} IN ({','.join(':' + key for key in names)})"


def selected_keys(
    store: Store,
    kind: str,
    team: str,
    *,
    status: str | None = None,
    selection: Selection,
    cursor: str | None = None,
    limit: int = PAGE_SIZE,
) -> Page:
    from .memory import MemoryStore
    from .postgres import PostgresStore
    from .sqlite import SQLiteStore

    if not 1 <= limit <= PAGE_SIZE:
        raise ValueError("Invalid page size.")
    if selection == Selection():
        return store.list_page(kind, team, status=status, cursor=cursor, limit=limit)
    if selection.divisions == ():
        return Page((), None)

    sql = _SQL(isinstance(store, PostgresStore))
    joins = []
    params: dict[str, Any] = {"team": team, "size": limit + 1}
    where = ["d.team=:team"]
    if selection.by_version:
        if kind != "release" or selection.workflow_id is None:
            raise ValueError("Version order requires a workflow's releases.")
        source = sql.versions("d")
        pos = sql.version("d")
        where.extend(["d.kind='release'", f"{pos} IS NOT NULL"])
    else:
        source = "documents d"
        where.append("d.kind=:kind")
        params["kind"] = kind
        if isinstance(store, MemoryStore):
            joins.append("JOIN document_sequence seqs USING (kind, id, team)")
            pos = "seqs.seq"
        else:
            pos = "d.seq" if sql.postgres else "d.rowid"
    if cursor is not None:
        where.append(f"{pos} < :boundary")
        params["boundary"] = int(cursor)
    if status is not None:
        column = sql.status("d")
        where.append(
            f"{column} IN (:status, 'in_review')"
            if selection.include_waiting
            else f"{column} = :status"
        )
        params["status"] = status
    if kind in ("run", "review"):
        run = "d" if kind == "run" else "r"
        if kind == "review" and (
            selection.records or selection.finance is not None or selection.review_deadline
        ):
            joins.append(
                "LEFT JOIN documents r ON r.team=d.team AND r.kind='run' "
                f"AND r.id={sql.field('packet.run_id')}"
            )
        if selection.records or (kind == "run" and selection.workflow_id is not None):
            joins.append(
                "LEFT JOIN documents rel ON rel.team=d.team AND rel.kind='release' "
                f"AND rel.id={sql.field('release_id', run)}"
            )
        where.extend(sql.scope(selection, run, params))
    if selection.workflow_id is not None:
        if kind == "draft":
            workflow = "d.id"
        elif kind == "review":
            workflow = sql.field("packet.workflow_id")
        elif kind == "run":
            workflow = sql.field("workflow_id", "rel")
        else:
            workflow = sql.field("workflow_id")
        where.append(f"{workflow} = :workflow")
        params["workflow"] = selection.workflow_id
    if selection.release_status is not None:
        joins.append(sql.governance("d", "g"))
        where.append(f"{sql.status('g')} = :governance")
        params["governance"] = selection.release_status
    if selection.pricing_type is not None:
        where.append(sql.pricing_candidate())
        params["pricing"] = selection.pricing_type
    if selection.review_deadline is not None:
        now, expiry, ceiling, finance_age = selection.review_deadline
        params.update(checked=now, expiry=expiry, ceiling=ceiling, finance_age=finance_age)
        where.append(sql.review_due())
    if selection.evidence_deadline is not None:
        now, ceiling, default = selection.evidence_deadline
        params.update(checked=now, ceiling=ceiling, default_age=default)
        age = sql.minimum(
            f"COALESCE({sql.seconds('release.review_policy.evidence_max_age_seconds')}, :default_age)"
        )
        marks = [sql.field("source_evidence." + name) for name in ("as_of", "latest")]
        where.append("(" + " OR ".join(sql.due(mark, age) for mark in marks) + ")")
    if selection.sender is not None:
        submitter = "packet.submitter" if kind == "review" else "submitter"
        where.append(f"{sql.field(submitter)} = :sender")
        params["sender"] = selection.sender
    if selection.state is not None:
        where.append(f"{sql.field('state')} = :admission")
        params["admission"] = selection.state
    if selection.divisions is not None:
        if selection.sent_run_kind is None:
            where.append(
                _membership(sql.field("division"), selection.divisions, "division", params)
            )
        else:
            # Pending and refused references have no trusted division. The empty-grant
            # guard above applies to them as well. A missing run requires independent
            # retention proof during the verified read, so keep it as a candidate.
            joins.append(
                "LEFT JOIN documents sent ON sent.team=d.team AND sent.kind=:sent_run_kind "
                f"AND {sql.field('state')}='admitted' AND sent.id={sql.field('run_id')}"
            )
            params["sent_run_kind"] = selection.sent_run_kind
            allowed = _membership(
                sql.field("division", "sent"), selection.divisions, "division", params
            )
            where.append(f"(sent.id IS NULL OR {allowed})")
    query = (
        f"SELECT {pos}, d.id FROM {source} {' '.join(joins)} WHERE "
        + " AND ".join(where)
        + f" ORDER BY {pos} DESC LIMIT :size"
    )
    with store.lock:
        rows: list[Any]
        if isinstance(store, PostgresStore):
            rows = store._run(query, **params)
        elif isinstance(store, SQLiteStore):
            rows = store._db.execute(query, params).fetchall()
        elif isinstance(store, MemoryStore):
            rows = store.connection.execute(query, params).fetchall()
        else:
            raise TypeError("The store does not support scoped document queries.")
    return Page(
        tuple(row[1] for row in rows[:limit]),
        str(rows[limit - 1][0]) if len(rows) > limit else None,
    )
