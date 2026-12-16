"""Indexed scheduling hints. Only a verified document can authorize a transition.

The SQLite stores index guarded expressions on the signed JSON. PostgreSQL indexes its
structured copy of that same document (migrations 3 and 5). Verify signed times after selection.
No index build rewrites a historical document or its signature.
"""

import sqlite3
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from threading import Event
from typing import Any

from .interface import CLAIMABLE_RUN_STATUSES, Store

Keys = list[tuple[str, str]]
Cursor = tuple[str | datetime, str | int, str | int]
_QUEUE = "('queued','recovering')"
_WAITING = "('queued','recovering','awaiting_review')"


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).isoformat()


class Schedule:
    """Lives on the one connection. Access from the writer under its store lock."""

    def __init__(self, execute: Callable[..., Any], *, postgres: bool) -> None:
        self._execute = execute
        self.postgres = postgres
        self.queries = 0
        self.wake = Event()
        self._queued = False
        self._deadlines = False
        self.dirty = True
        self.next_sweep: datetime | None = None
        self.next_holds: datetime | None = None
        self.generation = 0
        self.rollbacks = 0
        self._cursor: tuple[str, str, str] | None = None
        self._damage_cursor: tuple[str, str] | None = None
        self._pages: dict[str, Cursor] = {}
        self._immediate_after: int | None = None
        self._retry_after: tuple[str, int] | None = None
        self._claimed_position: tuple[int, str] | None = None
        self.more_claims = False
        self._checking_policy = False
        self._counted: dict[tuple[str, str], tuple[bool, bool]] | None = None
        self._changes: dict[tuple[str, str], tuple[bool, bool] | None] = {}
        self._running = self._held = 0
        self.refreshing: set[tuple[str, str]] = set()

    def begin(self) -> None:
        self._queued = self._deadlines = False
        self._changes.clear()
        # Store transactions nest under one outer begin. The cursors are part
        # of that transaction, just like the claim markers in the database.
        self._claim_at_begin = (
            self._immediate_after,
            self._retry_after,
            self._claimed_position,
            self.more_claims,
        )

    def rolled_back(self) -> None:
        self.rollbacks += 1
        (
            self._immediate_after,
            self._retry_after,
            self._claimed_position,
            self.more_claims,
        ) = self._claim_at_begin
        self.begin()

    def deleted(self, kind: str, key: str, team: str) -> None:
        if kind == "run":
            if not self.postgres:
                self._execute(
                    "DELETE FROM generic_pending WHERE id=:key AND team=:team", key=key, team=team
                )
            self._changes[key, team] = None

    def written(self, kind: str, key: str, team: str, body: Mapping[str, Any]) -> None:
        if kind == "run":
            state = body.get("status")
            if not self.postgres:
                if state in CLAIMABLE_RUN_STATUSES:
                    self.released(key, team)
                else:
                    self.deleted(kind, key, team)
            self._changes[key, team] = None
            if state in CLAIMABLE_RUN_STATUSES or state == "running":
                held = body.get("_source_hold")
                self._changes[key, team] = (
                    state == "running",
                    isinstance(held, Mapping) and held.get("since") is not None,
                )
            if state in CLAIMABLE_RUN_STATUSES:
                self._queued = self._deadlines = True
            elif state == "awaiting_review":
                self._deadlines = True
        elif kind == "release_governance" and body.get("status") == "retired":
            self._deadlines = self._queued = True

    def committed(self) -> None:
        # Only the current writer maintains this content-free active set. A failed
        # transaction discards its delta, including multiple writes of the same run.
        if self._counted is not None:
            for key, state in self._changes.items():
                before = self._counted.pop(key, (False, False))
                self._running -= before[0]
                self._held -= before[1]
                if state is not None:
                    self._counted[key] = state
                    self._running += state[0]
                    self._held += state[1]
        if self._deadlines:
            self.dirty = True
        if self._queued:
            self.wake.set()
        self.begin()

    def recover(self) -> None:
        self.generation += 1
        self.refreshing.clear()
        self._cursor = None
        self._damage_cursor = None
        self._pages.clear()
        self.reset_claim_page()
        self._checking_policy = False
        self.dirty = True
        # No other writer can hold a claim. An old process may have committed
        # a marker without moving its queued run to running.
        if self.postgres:
            self._execute(
                "UPDATE documents SET claimed_by=NULL WHERE kind='run' "
                f"AND status IN {_QUEUE} AND claimed_by IS NOT NULL"
            )
        else:
            self._execute("DELETE FROM generic_pending")
            self._execute(self._sqlite_pending())
        self._load_counts()

    def _load_counts(self) -> None:
        # Rebuild once per lease, never once per sample. No bodies, finished
        # runs or waiting reviews enter the cache. This only informs telemetry.
        status, held = self._value("status"), self._value("_source_hold.since")
        rows = self._query(
            f"SELECT id,team,{status},{held} IS NOT NULL "
            f"FROM documents{self._index('status')} WHERE kind='run' "
            f"AND {status} IN ('queued','recovering','running')"
        )
        self._counted = {(k, t): (state == "running", bool(h)) for k, t, state, h in rows}
        self._running = sum(row[0] for row in self._counted.values())
        self._held = sum(row[1] for row in self._counted.values())

    @property
    def more_reviews(self) -> bool:
        return "expiry" in self._pages or self._checking_policy

    @property
    def more_retired(self) -> bool:
        return "retired" in self._pages

    @property
    def more_holds(self) -> bool:
        return "hold" in self._pages

    def _value(self, path: str, alias: str = "") -> str:
        if self.postgres:
            if path == "status":
                return alias + "status"
            return f"({alias}data #>> '{{{path.replace('.', ',')}}}')"
        # An unreadable body must not break index maintenance or disappear from capacity.
        body = alias + "body"
        return f"(CASE WHEN json_valid({body}) THEN json_extract({body},'$.{path}') END)"

    def _entered(self) -> str:
        return f"coalesce({self._value('_state_since')},{self._value('created_at')})"

    @staticmethod
    def _sqlite_time(value: str) -> str:
        # SQLite rounds subsecond input to milliseconds. Convert whole seconds
        # with their original offset, then attach the exact fractional digits.
        zone = f"substr({value},-6,1) IN ('+','-')"
        whole = f"substr({value},1,19)||CASE WHEN {zone} THEN substr({value},-6) ELSE '' END"
        digits = f"length(rtrim({value},'Z'))-20-CASE WHEN {zone} THEN 6 ELSE 0 END"
        return (
            f"(CASE WHEN length({value})<19 THEN {value} ELSE "
            f"strftime('%Y-%m-%dT%H:%M:%S',{whole})||'.'||"
            f"CASE WHEN substr({value},20,1)='.' THEN "
            f"substr(substr({value},21,{digits})||'000000',1,6) ELSE '000000' END END)"
        )

    @staticmethod
    def _postgres_time(value: str) -> str:
        # A text-to-timestamptz cast depends on the session timezone and cannot
        # be indexed. Build the UTC timestamp from the ISO fields explicitly.
        # Express fields relative to a known year start. Numeric damage to a
        # legacy month or day must not make an index build abort on an invalid date.
        year, month, day, hour, minute = (
            f"CAST(substr({value},{start},{length}) AS int)"
            for start, length in ((1, 4), (6, 2), (9, 2), (12, 2), (15, 2))
        )
        seconds = (
            f"CAST(substring({value} FROM 18 FOR length(rtrim({value},'Z'))-17-"
            f"CASE WHEN right({value},6) ~ '^[+-]' THEN 6 ELSE 0 END) AS double precision)"
        )
        offset = (
            f"CASE WHEN right({value},6) ~ '^[+-]' THEN "
            f"(CASE WHEN left(right({value},6),1)='-' THEN -1 ELSE 1 END)*"
            f"(60*CAST(left(right({value},5),2) AS int)+CAST(right({value},2) AS int)) ELSE 0 END"
        )
        return (
            f"(CASE WHEN {value} ~ '^[0-9]{{4}}-[0-9]{{2}}-[0-9]{{2}}[T ][0-9]{{2}}:[0-9]{{2}}:[0-9]{{2}}([.][0-9]{{1,6}})?(Z|[+-][0-9]{{2}}:[0-9]{{2}})?$' THEN "
            f"TIMESTAMP '0001-01-01'+make_interval(years=>{year}-1,months=>{month}-1,"
            f"days=>{day}-1,hours=>{hour},mins=>{minute}-({offset}),secs=>{seconds}) END)"
        )

    def _held_since(self) -> str:
        held = self._value("_source_hold.since")
        return self._postgres_time(held) if self.postgres else self._sqlite_time(held)

    def _ready(self, alias: str = "") -> str:
        second = self._value("_source_hold.next_at", alias)
        if self.postgres:
            first = f"timezone('UTC',{alias}not_before)"
            return f"greatest({first},{self._postgres_time(second)},TIMESTAMP '-infinity')"
        first = self._value("not_before", alias)
        return (
            f"max(coalesce({self._sqlite_time(first)},''),coalesce({self._sqlite_time(second)},''))"
        )

    def _retirement(self, alias: str = "") -> str:
        state = self._value("retired_from", alias)
        changed = self._value("changed_at", alias)
        return f"(CASE WHEN {state}='active' THEN {changed} ELSE '' END)"

    def _identity(self, alias: str) -> str:
        # SQLite can seek both terms of the expression index only when the comparison
        # operand has no column affinity. Unary plus removes affinity without conversion.
        return alias + ".id" if self.postgres else "+" + alias + ".id"

    def _index(self, name: str) -> str:
        return "" if self.postgres else f" INDEXED BY generic_{name}"

    def indexes(self) -> list[str]:
        """Keep these expressions aligned with the PostgreSQL schema-only migration."""
        v, status = self._value, self._value("status")
        queued = f"kind='run' AND {status} IN {_QUEUE}"
        review = f"kind='review' AND coalesce({status},'pending')='pending'"
        waiting = f"kind='run' AND {status}='awaiting_review'"
        sequence = ",seq" if self.postgres else ""
        definitions = [
            (
                "status",
                f"{status},team,id,{v('_source_hold.since')},({self._entered()})",
                "kind='run'",
            ),
            (
                "ready",
                f"({self._ready()}){sequence}",
                queued + (" AND claimed_by IS NULL" if self.postgres else ""),
            ),
            ("held", f"{self._held_since()},team,id", queued),
            (
                "age_queued",
                f"({self._entered()})",
                queued + f" AND {v('_source_hold.since')} IS NULL",
            ),
            ("age_running", f"({self._entered()})", f"kind='run' AND {status}='running'"),
            (
                "age_held",
                self._held_since(),
                f"kind='run' AND {status} IN ('queued','recovering','running')",
            ),
            ("review", f"team,{v('_review_id')}", waiting),
            ("expiry", f"(coalesce({v('_review_expires_at')},'')),team,id", waiting),
            ("created", f"{v('packet.created_at')},team,id", review),
            ("refresh", f"(coalesce({v('_refresh_at')},'')),team,id", waiting),
            (
                "release",
                f"team,{v('release_id')}{sequence}",
                f"kind='run' AND {status} IN {_WAITING}",
            ),
            (
                "retired",
                self._retirement() + sequence,
                f"kind='release_governance' AND {status}='retired'",
            ),
        ]
        return [
            f"CREATE INDEX IF NOT EXISTS generic_{name} ON documents ({fields}) WHERE {predicate}"
            for name, fields, predicate in definitions
        ]

    def _query(self, sql: str, **params: Any) -> list[Any]:
        self.queries += 1
        return list(self._execute(sql, **params))

    def _sqlite_pending(self) -> str:
        # A connection-local copy of just the available keys keeps refused or
        # in-flight claims out of the ready index without changing historical rows.
        return (
            "INSERT OR REPLACE INTO generic_pending(seq,id,team,due) "
            f"SELECT rowid,id,team,{self._ready()} FROM documents "
            f"WHERE kind='run' AND {self._value('status')} IN {_QUEUE}"
        )

    def reset_claim_page(self) -> None:
        self._immediate_after = self._retry_after = self._claimed_position = None
        self.more_claims = False

    def rejected_hint(self) -> None:
        # Track the index position, not the signed time that disagreed with it.
        # A full rejected page must not become the next poll's first page again.
        if self._claimed_position is None:
            return
        seq, due = self._claimed_position
        if due in ("", "-infinity"):
            self._immediate_after = seq
        else:
            self._retry_after = due, seq

    def _ready_query(self, params: dict[str, Any]) -> str:
        # Two seeks: the oldest immediate run and the earliest eligible retry.
        # Break ties by insertion sequence. Neither class can indefinitely
        # overtake the other by submitting new work with an earlier time key.
        table = "documents" if self.postgres else "generic_pending"
        order = "d.seq"
        instant = "timezone('UTC',CAST(:moment AS timestamptz))" if self.postgres else ":moment"
        immediate = "TIMESTAMP '-infinity'" if self.postgres else "''"
        due = self._ready("d.") if self.postgres else "d.due"
        head = f"SELECT {order} FROM {table} d WHERE "
        if self.postgres:
            head += f"d.kind='run' AND d.status IN {_QUEUE} AND d.claimed_by IS NULL AND "
        immediate_seek = ""
        if self._immediate_after is not None:
            params["after_seq"] = self._immediate_after
            immediate_seek = f" AND {order}>:after_seq"
        earliest = immediate
        if self._retry_after is not None:
            params["after_due"], params["after_retry"] = self._retry_after
            earliest = "CAST(:after_due AS timestamp)" if self.postgres else ":after_due"
        retry = f"({head}{due}>{earliest} AND {due}<={instant} ORDER BY {due},{order} LIMIT 1)"
        if self._retry_after is not None:
            # SQLite can walk every earlier row at the same timestamp for a tuple
            # comparison. Seek the remainder of the tie before the next instant.
            same = (
                f"({head}{due}={earliest} AND {order}>:after_retry AND {earliest}<={instant} "
                f"ORDER BY {order} LIMIT 1)"
            )
            retry = f"coalesce({same},{retry})"
        return (
            f" FROM {table} d WHERE {order} IN ("
            f"({head}{due}={immediate}{immediate_seek} ORDER BY {order} LIMIT 1),"
            f"{retry})"
            f" ORDER BY {order} LIMIT 1"
        )

    def _moment(self, now: str) -> str:
        if self.postgres or len(now) < 19:
            return now
        value = datetime.fromisoformat(now)
        return value.astimezone(UTC).replace(tzinfo=None).isoformat(timespec="microseconds")

    def ready(self, now: str) -> Keys:
        params: dict[str, Any] = {"moment": self._moment(now)}
        query = self._ready_query(params)
        return [(r, t) for r, t in self._query("SELECT d.id,d.team" + query, **params)]

    def claim(self, worker: str, now: str) -> list[Any]:
        params: dict[str, Any] = {"moment": self._moment(now)}
        query = self._ready_query(params)
        if self.postgres:
            rows = self._query(
                "UPDATE documents SET claimed_by=:worker WHERE seq=(SELECT d.seq"
                + query
                + " FOR UPDATE OF d SKIP LOCKED) RETURNING id,team,body,digest,seq,"
                + f"CAST({self._ready()} AS text)",
                worker=worker,
                **params,
            )
        else:
            rows = self._query(
                "DELETE FROM generic_pending WHERE seq=(SELECT d.seq"
                + query
                + ") RETURNING id,team,seq,due",
                **params,
            )
        if not rows:
            self.reset_claim_page()
            return []
        self._claimed_position = rows[0][-2], rows[0][-1]
        return [rows[0][:-2]]

    def released(self, key: str, team: str) -> None:
        query = (
            "UPDATE documents SET claimed_by=NULL WHERE kind='run' AND id=:key AND team=:team "
            f"AND status IN {_QUEUE}"
            if self.postgres
            else self._sqlite_pending() + " AND id=:key AND team=:team"
        )
        self._execute(query, key=key, team=team)

    def _keys(self, sql: str, limit: int, **params: Any) -> Keys:
        if not 1 <= limit <= 100:
            raise ValueError("Invalid due-work batch size.")
        return [(r, t) for r, t in self._query(sql + " LIMIT :n", n=limit, **params)]

    def _range_rows(
        self,
        name: str,
        field: str,
        identity: str,
        query: str,
        cutoff: str,
        limit: int,
        cursor: Cursor | None,
    ) -> list[Any]:
        """Read adjacent index ranges in order, stopping as soon as the page fills."""
        rows: list[Any] = []
        order = f"{field},{identity}"

        def take(where: str, ordering: str, **params: Any) -> None:
            if len(rows) < limit:
                rows.extend(
                    self._query(
                        f"{query} AND {field}<=:cutoff{where} ORDER BY {ordering} LIMIT :n",
                        cutoff=cutoff,
                        n=limit - len(rows),
                        **params,
                    )
                )

        if cursor is None:
            take("", order)
            return rows

        # A tuple beginning with an expression makes SQLite start at the
        # beginning of the index. Finish ties first, then seek strictly later
        # times. Omit the fixed time from ORDER BY to avoid sorting the ties.
        previous, owner, key = cursor
        same = f" AND {field}=:previous"
        if name == "retired":
            # The release and run sequence are on different indexes. Seek
            # within the previous release before moving to later releases.
            release, run = identity.split(",")
            take(
                f"{same} AND {release}=:owner AND {run}>:key",
                run,
                previous=previous,
                owner=owner,
                key=key,
            )
            take(f"{same} AND {release}>:owner", identity, previous=previous, owner=owner)
        else:
            take(
                f"{same} AND ({identity})>(:owner,:key)",
                identity,
                previous=previous,
                owner=owner,
                key=key,
            )
        take(f" AND {field}>:previous", order, previous=previous)
        return rows

    def _page(
        self, name: str, field: str, identity: str, query: str, cutoff: str, limit: int
    ) -> Keys:
        """Seek after the last *examined* key, even if none could be verified."""
        if not 1 <= limit <= 100:
            raise ValueError("Invalid due-work batch size.")
        rows = self._range_rows(
            name,
            field,
            identity,
            query,
            cutoff,
            limit + 1,
            self._pages.pop(name, None),
        )
        if len(rows) > limit:
            self._pages[name] = tuple(rows[limit - 1][2:5])
        # The SQLite retirement sweep also budgets one row for a release with
        # no waiting run. It moves the cursor but yields no work.
        return [(r[0], r[1]) for r in rows[:limit] if r[0] is not None]

    def holds(self, since: datetime, limit: int) -> Keys:
        status, held = self._value("status"), self._held_since()
        return self._page(
            "hold",
            held,
            "team,id",
            f"SELECT id,team,{held},team,id FROM documents{self._index('held')} WHERE kind='run' AND "
            f"{status} IN {_QUEUE}",
            self._moment(stamp(since)),
            limit,
        )

    def _waiting_page(self, name: str, cutoff: datetime, limit: int) -> Keys:
        expires = f"coalesce({self._value('_review_expires_at')},'')"
        return self._page(
            name,
            expires,
            "team,id",
            f"SELECT id,team,{expires},team,id FROM documents{self._index('expiry')} "
            f"WHERE kind='run' AND {self._value('status')}='awaiting_review'",
            stamp(cutoff),
            limit,
        )

    def review_checks(self, limit: int) -> Keys:
        """On dispatch, prioritize malformed packets and rotate through other waits."""
        if not 1 <= limit <= 100:
            raise ValueError("Invalid due-work batch size.")
        v = self._value
        # Missing packet times are indexed as NULL, outside every normal
        # deadline range. Bound the packet seek even when earlier damaged rows
        # are retained after their runs have already been blocked.
        where = ""
        params = {}
        if self._damage_cursor is not None:
            where = " AND (p.team,p.id)>(:owner,:key)"
            params["owner"], params["key"] = self._damage_cursor
        rows = self._query(
            f"SELECT p.team,p.id,(SELECT r.id FROM documents r{self._index('review')} "
            f"WHERE r.kind='run' AND {v('status', 'r.')}='awaiting_review' "
            f"AND r.team=p.team AND {v('_review_id', 'r.')}={self._identity('p')} LIMIT 1) "
            f"FROM documents p{self._index('created')} WHERE p.kind='review' "
            f"AND coalesce({v('status', 'p.')},'pending')='pending' "
            f"AND {v('packet.created_at', 'p.')} IS NULL{where} ORDER BY p.team,p.id LIMIT :n",
            n=limit,
            **params,
        )
        self._damage_cursor = (rows[-1][0], rows[-1][1]) if len(rows) == limit else None
        suspects = [(run, team) for team, _, run in rows if run is not None]
        if suspects:
            return suspects
        # Missing rows and invalid signatures may leave all indexed hints
        # intact. Check one binding per dispatch without driving the idle loop.
        return self._waiting_page("integrity", datetime.max.replace(tzinfo=UTC), 1)

    def expiry(self, moment: datetime, seconds: int, limit: int) -> Keys:
        # The signed run carries the deadline even if its review has vanished.
        # Legacy runs without a hint are immediately checked and backfilled.
        v = self._value
        late: Keys = []
        if not self._checking_policy:
            late = self._waiting_page("expiry", moment, limit)
            # Even an exactly full last page must give the policy pass a turn.
            self._checking_policy = "expiry" not in self._pages
            if len(late) == limit:
                return late
        # A shorter current review policy may preempt the original deadline.
        join = "JOIN" if self.postgres else "CROSS JOIN"
        field = v("packet.created_at", "p.")
        late.extend(
            self._page(
                "created",
                field,
                "p.team,p.id",
                f"SELECT r.id,r.team,{field},p.team,p.id FROM documents p{self._index('created')} "
                f"{join} documents r{self._index('review')} ON r.team=p.team "
                f"AND {v('_review_id', 'r.')}={self._identity('p')} WHERE p.kind='review' AND "
                f"coalesce({v('status', 'p.')},'pending')='pending' AND "
                f"r.kind='run' AND {v('status', 'r.')}='awaiting_review'",
                stamp(moment - timedelta(seconds=seconds)),
                limit - len(late),
            )
        )
        self._checking_policy = "created" in self._pages
        return list(dict.fromkeys(late))

    def retired(
        self, cutoff: datetime, limit: int, team: str | None, release_id: str | None
    ) -> Keys:
        v = self._value
        predicate = ""
        params = {}
        if team is not None:
            predicate += " AND g.team=:owner"
            params["owner"] = team
        if release_id is not None:
            predicate += " AND g.id=:release"
            params["release"] = release_id
        retired = self._retirement("g.")
        # Keep empty releases in the SQLite sweep so LIMIT bounds the work
        # under the writer lock even when the entire history has no waits.
        join = "JOIN" if self.postgres else ("CROSS JOIN" if predicate else "LEFT JOIN")
        # An explicit release lookup can seek directly by the document key.
        index = self._index("retired") if release_id is None else ""
        source = (
            f" FROM documents g{index} "
            f"{join} documents r{self._index('release')} ON r.team=g.team "
            f"AND {v('release_id', 'r.')}={self._identity('g')} "
            f"AND r.kind='run' AND {v('status', 'r.')} IN {_WAITING} "
            f"WHERE g.kind='release_governance' AND {v('status', 'g.')}='retired'"
        )
        if predicate:
            # An explicit retirement is independent of the worker's current sweep.
            return self._keys(
                f"SELECT r.id,r.team{source}{predicate} AND {retired}<=:cutoff ORDER BY {retired}",
                limit,
                cutoff=stamp(cutoff),
                **params,
            )
        # Many runs can share a retirement. Both sequences are needed to resume
        # inside a damaged group without sorting or skipping its remaining runs.
        identity = "g.seq,r.seq" if self.postgres else "g.rowid,r.rowid"
        position = identity if self.postgres else "g.rowid,coalesce(r.rowid,0)"
        return self._page(
            "retired",
            retired,
            identity,
            f"SELECT r.id,r.team,{retired},{position}{source}",
            stamp(cutoff),
            limit,
        )

    def refresh(self, moment: datetime, limit: int) -> Keys:
        # Missing hints in older checkpoint sets are populated lazily by the writer.
        due = f"coalesce({self._value('_refresh_at')},'')"
        if not 1 <= limit <= 100:
            raise ValueError("Invalid due-work batch size.")
        # Move past a page even if every row in it is damaged or access was withdrawn.
        # Wrap when the end is reached, so a later grant or earlier insert is observed.
        cursor = self._cursor
        while True:
            rows = self._range_rows(
                "refresh",
                due,
                "team,id",
                f"SELECT {due},team,id FROM documents{self._index('refresh')} WHERE kind='run' "
                f"AND {self._value('status')}='awaiting_review'",
                stamp(moment),
                limit,
                cursor,
            )
            if rows or cursor is None:
                break
            cursor = None
        self._cursor = (rows[-1][0], rows[-1][1], rows[-1][2]) if len(rows) == limit else None
        return [(key, team) for _, team, key in rows]

    def queue(self) -> tuple[int, int, int, str | None, str | None, str | None]:
        status = self._value("status")
        held = self._value("_source_hold.since")
        since = self._entered()
        if self._counted is None:
            self._load_counts()
        assert self._counted is not None

        def first(name: str, field: str, predicate: str) -> str:
            # PostgreSQL holds are UTC timestamps, while queue entry hints are text.
            # Cast only the minimum so the seek still uses the expression index.
            minimum, lower = f"min({field})", "''"
            if self.postgres and name == "held":
                minimum, lower = f"CAST({minimum} AS text)", "TIMESTAMP '-infinity'"
            return (
                f"SELECT {minimum} FROM documents{self._index('age_' + name)} "
                f"WHERE kind='run' AND {predicate} AND {field}>{lower}"
            )

        oldest = first("queued", since, f"{status} IN {_QUEUE} AND {held} IS NULL")
        started = first("running", since, f"{status}='running'")
        source = first("held", self._held_since(), f"{status} IN ('queued','recovering','running')")
        queued_row, running_row, held_row = self._query(
            f"{oldest} UNION ALL {started} UNION ALL {source}"
        )
        return (
            len(self._counted) - self._running,
            self._running,
            self._held,
            queued_row[0],
            running_row[0],
            datetime.fromisoformat(held_row[0]).replace(tzinfo=UTC).isoformat()
            if held_row[0]
            else None,
        )


def sqlite_schedule(db: sqlite3.Connection) -> Schedule:
    def execute(sql: str, **params: Any) -> sqlite3.Cursor:
        return db.execute(sql, params)

    schedule = Schedule(execute, postgres=False)
    # IF NOT EXISTS alone would keep an incompatible partial index from a
    # previous build. Rebuild only named scheduling indexes whose SQL changed.
    installed = dict(
        db.execute(
            "SELECT name,sql FROM sqlite_master WHERE type='index' "
            "AND tbl_name='documents' AND name GLOB 'generic_*'"
        )
    )
    db.execute("SAVEPOINT scheduling_indexes")
    try:
        for statement in schedule.indexes():
            expected = statement.replace("IF NOT EXISTS ", "", 1)
            name = expected.split(" ", 3)[2]
            if name in installed and installed[name] != expected:
                db.execute(f"DROP INDEX {name}")
            db.execute(statement)
        # Claims share the run transaction and are rebuilt on open and writer recovery.
        db.execute(
            "CREATE TEMP TABLE generic_pending (seq INTEGER PRIMARY KEY,id TEXT,team TEXT,due TEXT,UNIQUE(id,team))"
        )
        db.execute("CREATE INDEX generic_available ON generic_pending(due,seq)")
        db.execute(schedule._sqlite_pending())
    except BaseException:
        db.execute("ROLLBACK TO scheduling_indexes")
        raise
    finally:
        db.execute("RELEASE scheduling_indexes")
    schedule._load_counts()
    return schedule


def schedule(store: Store) -> Schedule:
    """Storage extension shared by the persistent stores and private case store."""
    index = getattr(store, "schedule", None)
    if not isinstance(index, Schedule):
        raise TypeError("The store must implement indexed scheduling.")
    return index
