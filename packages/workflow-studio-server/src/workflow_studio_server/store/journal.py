"""Indexed, team-scoped audit and retention reads shared by the three stores.

The canonical, zero-padded journal ID is the sequence. Document insertion order is
unrelated (especially after restoring a backup). Never use the unsigned structured
copy of a body to identify a request family.
"""

import re
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from typing import Any

from ..contracts import Denied
from ..recording import AUTHORITY_KINDS
from .audit import JOURNAL_KINDS, Entry, JournalReadError
from .interface import INTEGRITY_FAILED, PAGE_SIZE, Page

_JOURNAL = "kind IN ('security_audit', 'audit_access')"
_RELATED = "kind IN ('request', 'attachment_download_intent', 'attachment_download_receipt')"
_SQLITE_RUN = (
    "CASE WHEN json_valid(body) THEN CASE WHEN kind='request' THEN json_extract(body,'$.run_id') "
    "ELSE json_extract(body,'$.binding.run_id') END END"
)
_RETENTION_STATUSES = {
    "run": "('completed','blocked','rejected')",
    # A still-open pricing review can expire during the sweep.
    "pricing_v2_run": "('approved','returned','expired','closed','in_review')",
}
_SQLITE_STATUS = "json_extract(CASE WHEN json_valid(body) THEN body END, '$.status')"

# The verifier reads authority records and, for review decisions, the referenced
# evidence. Keep the PostgreSQL trigger in migration 6 aligned with these sets.
_EVIDENCE = AUTHORITY_KINDS | {
    "receipt",
    "receipt_source",
    "broker_receipt",
    "broker_attempts",
    "broker_intent",
}
_LINKS = {"request", "type_request", "attachment_download_intent", "attachment_download_receipt"}


def _prepared_form(key: str, saved: Entry) -> bool:
    """Recognize only signed unadmitted forms in the UAT-3 or explicit pending shape."""
    return (
        set(saved) - {"run_id"} == {"release_id", "form_digest", "inputs"}
        and saved.get("run_id") is None
        and isinstance(saved["inputs"], dict)
        and isinstance(saved["release_id"], str)
        and isinstance(saved["form_digest"], str)
        and re.fullmatch(r"rel_[0-9a-f]{24}", saved["release_id"]) is not None
        and re.fullmatch(r"[0-9a-f]{64}", saved["form_digest"]) is not None
        and re.fullmatch(r"[0-9a-f]{64}", key) is not None
    )


@dataclass(frozen=True)
class AuditRevision:
    journal: int = 0
    rewrites: int = 0
    authority: int = 0
    bindings: int = 0
    external: int = 0

    def extends(self, earlier: "AuditRevision") -> bool:
        """Only new journal rows can extend an already verified prefix."""
        return (
            self.rewrites == earlier.rewrites
            and self.external == earlier.external
            and self.journal >= earlier.journal
        )


def _revision_trigger(event: str) -> str:
    row = "OLD" if event == "DELETE" else "NEW"
    when = event if event != "UPDATE" else "UPDATE OF kind,id,team,body,digest"
    journal = f"{row}.kind IN {JOURNAL_KINDS}"
    evidence = f"{row}.kind IN {tuple(sorted(_EVIDENCE))}"
    binding = f"{row}.kind IN {tuple(sorted(_LINKS))}"
    rewrite = journal if event != "INSERT" else "0"
    return f"""CREATE TEMP TRIGGER IF NOT EXISTS audit_revision_{event} AFTER {when} ON documents
        WHEN {journal} OR {evidence} OR {binding} BEGIN
        INSERT INTO studio_audit_revisions(team,journal,rewrites,authority,bindings)
        VALUES ({row}.team,{journal},{rewrite},{evidence},{binding})
        ON CONFLICT(team) DO UPDATE SET journal=journal+excluded.journal,
            rewrites=rewrites+excluded.rewrites, authority=authority+excluded.authority,
            bindings=bindings+excluded.bindings;
        END"""


SQLITE_INDEXES = (
    # The witness lives for this connection only. Other connections invalidate
    # all optimistic checks through pragma_data_version, including on old files.
    """CREATE TEMP TABLE IF NOT EXISTS studio_audit_revisions (
        team TEXT PRIMARY KEY, journal INTEGER DEFAULT 0, rewrites INTEGER DEFAULT 0,
        authority INTEGER DEFAULT 0, bindings INTEGER DEFAULT 0)""",
    *(_revision_trigger(event) for event in ("INSERT", "UPDATE", "DELETE")),
    """CREATE TEMP TRIGGER IF NOT EXISTS audit_move AFTER UPDATE OF kind,team ON documents
        WHEN OLD.team IS NOT NEW.team OR OLD.kind IS NOT NEW.kind BEGIN
        INSERT INTO studio_audit_revisions(team, rewrites) VALUES(OLD.team, 1)
        ON CONFLICT(team) DO UPDATE SET rewrites=rewrites+1;
        END""",
    f"CREATE INDEX IF NOT EXISTS documents_journal ON documents(team,id,kind) WHERE {_JOURNAL}",
    f"CREATE INDEX IF NOT EXISTS documents_related ON documents(kind,team,({_SQLITE_RUN}),id) "
    f"WHERE {_RELATED}",
    # SQLite includes rowid as the final key, so this also serves list_page's cursor.
    "CREATE INDEX IF NOT EXISTS documents_listing ON documents(kind,team)",
    *(
        f"CREATE INDEX IF NOT EXISTS retention_{kind} ON documents(team) "
        f"WHERE kind='{kind}' AND {_SQLITE_STATUS} IN {states}"
        for kind, states in _RETENTION_STATUSES.items()
    ),
)


class JournalQueries:
    _journal_id = "id"
    _related_run = _SQLITE_RUN
    _canonical = "length(id)=23 AND substr(id,5) NOT GLOB '*[^0-9]*'"

    def _journal_rows(self, sql: str, **params: Any) -> Sequence[Sequence[Any]]:
        raise NotImplementedError

    def _verified(self, kind: str, key: str, team: str, text: str, check: str) -> Entry:
        raise NotImplementedError

    def journal_teams(self) -> list[str]:
        # Seek past each workspace in the partial index. A DISTINCT scan would
        # still walk every historical entry on each heartbeat.
        teams: list[str] = []
        while True:
            lower = "AND team>:previous" if teams else ""
            rows = self._journal_rows(
                f"SELECT team FROM documents WHERE {_JOURNAL} {lower} ORDER BY team LIMIT 1",
                **({"previous": teams[-1]} if teams else {}),
            )
            if not rows:
                return teams
            teams.append(rows[0][0])

    def journal_count(self, team: str) -> int:
        # Include legacy/malformed IDs. An out-of-range key may not escape verification.
        rows = self._journal_rows(
            f"SELECT count(*) FROM documents WHERE team=:team AND {_JOURNAL}", team=team
        )
        return int(rows[0][0])

    def journal_prefix_length(self, team: str, through: str) -> int:
        # Counting every row alone lets a duplicate in another kind hide an
        # earlier deletion. Group on the journal index, excluding malformed IDs.
        key = self._journal_id
        rows = self._journal_rows(
            f"SELECT count(*) FROM (SELECT 1 FROM documents WHERE {_JOURNAL} "
            f"AND team=:team AND {key}>'seq_0000000000000000000' AND {key}<=:through "
            f"AND {self._canonical} GROUP BY {key} HAVING count(*)=1) AS positions",
            team=team,
            through=through,
        )
        return int(rows[0][0])

    def _seek(
        self, team: str, after: str, before: str, reverse: bool, limit: int, *, keys_only: bool
    ) -> Sequence[Sequence[Any]]:
        if not 1 <= limit <= 100:
            raise ValueError("A journal page holds 1 to 100 entries.")
        columns = "kind,id" if keys_only else "kind,id,body,digest"
        order = "DESC" if reverse else "ASC"
        key = self._journal_id
        rows = self._journal_rows(
            f"SELECT {columns} FROM documents WHERE team=:team AND {_JOURNAL} "
            f"AND {key}>:lower AND {key}<:upper ORDER BY {key} {order} LIMIT :size",
            team=team,
            lower=after,
            upper=before,
            size=limit + 1,
        )
        # The primary key includes kind. Look one row past the page so a conflicting
        # second kind can never disappear behind an exclusive sequence cursor.
        for current, following in zip(rows, rows[1:], strict=False):
            if current[1] == following[1]:
                raise JournalReadError(current[1])
        return rows[:limit]

    def journal_head(self, team: str) -> tuple[str, str] | None:
        rows = self._seek(team, "seq_", "seq`", True, 1, keys_only=True)
        return (rows[0][0], rows[0][1]) if rows else None

    def journal_range(
        self,
        team: str,
        *,
        after: str = "seq_",
        before: str = "seq`",
        reverse: bool = False,
        limit: int = 100,
    ) -> list[tuple[str, str, Entry]]:
        rows = self._seek(team, after, before, reverse, limit, keys_only=False)
        verified = []
        for kind, key, text, check in rows:
            try:
                verified.append((kind, key, self._verified(kind, key, team, text, check)))
            except Denied:
                raise JournalReadError(key) from None
        return verified

    @property
    def _postgres(self) -> bool:
        from .postgres import PostgresStore

        return isinstance(self, PostgresStore)

    def retention_candidates(self, kind: str, team: str, *, cursor: str | None, limit: int) -> Page:
        """Bound discovery to states that can finish. The signed body and date decide."""
        states = _RETENTION_STATUSES[kind]
        if not 1 <= limit <= PAGE_SIZE:
            raise ValueError("Invalid retention page size.")
        if self._postgres:
            hint, position, status = "", "seq", "status"
        else:
            hint, position, status = f"INDEXED BY retention_{kind}", "rowid", _SQLITE_STATUS
        bound = f"AND {position}<:cursor" if cursor else ""
        rows = self._journal_rows(
            f"SELECT {position},id FROM documents {hint} WHERE kind='{kind}' AND team=:team "
            f"AND {status} IN {states} {bound} ORDER BY {position} DESC LIMIT :size",
            team=team,
            size=limit + 1,
            **({"cursor": int(cursor)} if cursor else {}),
        )
        next_cursor = str(rows[limit - 1][0]) if len(rows) > limit else None
        return Page(tuple(row[1] for row in rows[:limit]), next_cursor)

    @property
    def _binding_run(self) -> str:
        if self._postgres:
            # Keep malformed legacy rows out of the expression index. They remain
            # visible to the independent signature check, which refuses deletion.
            return f"CASE WHEN body IS JSON OBJECT THEN {self._related_run} END"
        return self._related_run

    @property
    def in_transaction(self) -> bool:
        raise NotImplementedError

    def retention_revision(self, team: str, *, writing: bool = False) -> AuditRevision | None:
        """Fence only changes that can affect this workspace's verification.

        SQLite's immediate transaction excludes other writers. On PostgreSQL lock
        the exact counter row through commit, including for a migrated workspace
        with no changes yet. Transactional triggers cover writes by older builds
        and direct SQL as well as the current writer.
        """
        if self.in_transaction != writing:
            return None
        if self._postgres:
            if writing:
                self._journal_rows(
                    "INSERT INTO studio_audit_revisions (team) VALUES (:team) "
                    "ON CONFLICT (team) DO NOTHING",
                    team=team,
                )
            query = (
                "SELECT journal,rewrites,authority,bindings,0 FROM studio_audit_revisions "
                "WHERE team=:team" + (" FOR UPDATE" if writing else "")
            )
        else:
            query = (
                "SELECT coalesce(journal,0),coalesce(rewrites,0),coalesce(authority,0),"
                "coalesce(bindings,0),data_version FROM pragma_data_version "
                "LEFT JOIN temp.studio_audit_revisions ON team=:team"
            )
        rows = self._journal_rows(query, team=team)
        return AuditRevision(*rows[0]) if rows else AuditRevision()

    def _verify_legacy_run_links(self, team: str) -> None:
        """A pre-upgrade form has no run marker. Rule out a lost request first.

        Check this workspace once per affected sweep in bounded pages, outside
        the retention transaction. Signed requests must confirm the index hints.
        """
        cursor = ""
        while True:
            rows = self._journal_rows(
                "SELECT d.id,r.id,r.body,r.digest,CASE WHEN r.id IS NULL THEN d.body END,"
                "CASE WHEN r.id IS NULL THEN d.digest END FROM documents d LEFT JOIN "
                f"(SELECT id,body,digest,({self._binding_run}) AS run_id FROM documents "
                f"WHERE {_RELATED} AND kind='request' AND team=:team) r ON r.run_id=d.id "
                "WHERE d.kind='run' AND d.team=:team AND d.id>:cursor ORDER BY d.id LIMIT :size",
                team=team,
                cursor=cursor,
                size=PAGE_SIZE,
            )
            for run_id, key, text, check, run_text, run_check in rows:
                if key is None:
                    # A signed freshness continuation belongs to the original
                    # admission. Its predecessor may already have been retained.
                    run = self._verified("run", run_id, team, run_text, run_check)
                    link = run.get("_continues")
                    if not (
                        run.get("id") == run_id
                        and run.get("team") == team
                        and isinstance(link, dict)
                        and isinstance(link.get("run_id"), str)
                        and link["run_id"]
                        and link["run_id"] != run_id
                        and isinstance(link.get("review_id"), str)
                        and link["review_id"]
                        and isinstance(link.get("sources"), list)
                        and link["sources"]
                    ):
                        raise Denied(INTEGRITY_FAILED, "Missing request binding.", 409)
                elif (
                    not key
                    or self._verified("request", key, team, text, check).get("run_id") != run_id
                ):
                    raise Denied(INTEGRITY_FAILED, "Missing request binding.", 409)
                cursor = run_id
            if len(rows) < PAGE_SIZE:
                return

    def verify_retention_bindings(self, team: str) -> None:
        """Prove membership independently of the mutable run-ID expression index.

        Start from the content that could be orphaned. A typed form names its
        request by key. Downloads carry their own signed binding. Only after
        checking all such links may deletion use the narrow per-run lookup.
        """
        legacy_pending = False
        for kind in ("type_request", "attachment_download_intent", "attachment_download_receipt"):
            form = kind == "type_request"
            related = (
                "LEFT JOIN documents r ON r.team=d.team AND r.id=d.id AND r.kind='request'"
                if form
                else ""
            )
            columns = (
                "r.kind,r.body,r.digest,d.body AS form_body,d.digest AS form_check"
                if form
                else "d.kind,d.body,d.digest,NULL AS form_body,NULL AS form_check"
            )
            cursor: str | None = None
            while True:
                where = "AND d.id>:after" if cursor is not None else ""
                rows = self._journal_rows(
                    f"SELECT id,body,digest,({self._binding_run}),form_body,form_check FROM ("
                    f"SELECT d.id,{columns} FROM documents d {related} "
                    f"WHERE d.team=:team AND d.kind=:kind {where} ORDER BY d.id LIMIT :size"
                    ") AS bindings ORDER BY id",
                    team=team,
                    kind=kind,
                    size=PAGE_SIZE,
                    **({"after": cursor} if cursor is not None else {}),
                )
                for key, text, check, indexed_run, form_text, form_check in rows:
                    cursor = key
                    if form:
                        saved = self._verified(kind, key, team, form_text, form_check)
                        if text is None and check is None:
                            if not _prepared_form(key, saved):
                                raise Denied(INTEGRITY_FAILED, "Missing request binding.", 409)
                            legacy_pending |= "run_id" not in saved
                            continue
                        if saved.get("run_id", indexed_run) != indexed_run:
                            raise Denied(INTEGRITY_FAILED, "Mismatched request binding.", 409)
                    if not key or not text or not check:
                        raise Denied(INTEGRITY_FAILED, "Missing request binding.", 409)
                    body = self._verified("request" if form else kind, key, team, text, check)
                    binding = body if form else body.get("binding")
                    if (
                        not isinstance(binding, dict)
                        or not isinstance(binding.get("run_id"), str)
                        or not binding["run_id"]
                        or binding["run_id"] != indexed_run
                        or (
                            not form
                            and (binding.get("workspace") != team or binding.get("call_id") != key)
                        )
                    ):
                        raise Denied(INTEGRITY_FAILED, "Invalid request binding.", 409)
                if len(rows) < PAGE_SIZE:
                    break
        if legacy_pending:
            self._verify_legacy_run_links(team)

    def related_keys(self, kind: str, team: str, run_id: str) -> Iterator[str]:
        """Verify every indexed binding before it can authorize a family deletion."""
        if kind not in ("request", "attachment_download_intent", "attachment_download_receipt"):
            raise ValueError("This kind has no request binding.")
        cursor = ""
        while True:
            rows = self._journal_rows(
                f"SELECT id,body,digest FROM documents WHERE {_RELATED} AND kind=:kind "
                f"AND team=:team AND ({self._binding_run})=:run_id "
                "AND id>:cursor ORDER BY id LIMIT :size",
                kind=kind,
                team=team,
                run_id=run_id,
                cursor=cursor,
                size=PAGE_SIZE,
            )
            for key, text, check in rows:
                body = self._verified(kind, key, team, text, check)
                binding = body if kind == "request" else body["binding"]
                if binding.get("run_id") != run_id:
                    raise Denied(INTEGRITY_FAILED, "Request binding does not match.", 409)
                if kind == "request" or binding.get("workspace") == team:
                    yield key
                cursor = key
            if len(rows) < PAGE_SIZE:
                return
