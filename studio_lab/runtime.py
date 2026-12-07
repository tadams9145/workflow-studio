"""Local trusted authoring and execution service. SQLite owns published versions and receipts."""

import fcntl
import hmac
import json
import sqlite3
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path
from time import monotonic
from typing import Any, Literal, overload
from uuid import uuid4

from eva_workflow_sdk.bundles import BundleContent, ConnectorPack, Scenario, WorkflowBundle
from eva_workflow_sdk.certified_types import (
    CertifiedType,
    TypeUnavailable,
    applicable,
    builtin,
    carried,
)
from eva_workflow_sdk.contracts import (
    FieldSpec,
    bound_schema,
    bound_value,
    check_value,
    comparison_key,
    fields_map,
    loads_document,
)
from eva_workflow_sdk.event_models import EventPage, EventType
from eva_workflow_sdk.logic_contract import logic_fields
from eva_workflow_sdk.models import Evidence
from eva_workflow_sdk.origins import classify_origin
from eva_workflow_sdk.release_contract import ReleaseContract
from eva_workflow_sdk.validation import review_annotation

from . import (
    __version__,
    child_calls,
    custom_logic,
    demo_identities,
    extension_calls,
    finance,
    freshness,
    governance,
    logic_extensions,
    reviews,
    type_cases,
    type_packs,
)
from .contracts import Denied, Operation, Workflow, check_payload, digest, encoded
from .fixtures import operations, template
from .model_adapter import AnswersFromExamples, ModelAdapter, ScriptedAdapter, is_model_call
from .row_auth import cursor_key, environment_key, row_mac
from .run_events import append_event, event_page
from .validation import check_projection, validate

BUILTIN_OPERATION_IDS = frozenset(op.id for op in operations())
UNKNOWN_OUTCOME = "The operation outcome is uncertain; automatic replay is refused."


def now() -> str:
    return datetime.now(UTC).isoformat()


class RetryableFixtureError(Exception):
    """Trusted fixture signals a transient failure known to have produced no effect."""

    def __init__(self) -> None:
        super().__init__("retryable_fixture_failure")


class _FixtureRefusal(Denied):
    """A bounded diagnosis authored by the local synthetic fixture."""


def _model_refusal(status: str) -> _FixtureRefusal:
    return _FixtureRefusal(
        f"model_{status}", "The model produced no usable draft. No result was published.", 409
    )


def _type_unavailable() -> Denied:
    return Denied(
        "certified_type_unavailable",
        "This workflow's certified type is not one this Studio offers. "
        "Choose a certified type again to bring the workflow up to date.",
    )


def _type_changed(type_id: str) -> Denied:
    return Denied(
        "certified_type_changed",
        f"This workflow belongs to the {type_id} type. Keep that type when you save it; "
        "to build something else, give it a new workflow ID.",
        409,
    )


def _unapproved(message: str) -> Denied:
    return Denied("rule_unapproved", message, 409)


@lru_cache(maxsize=64)
def _carried_type(document: str) -> CertifiedType:
    """Read a definition carried by a frozen release once; each one is validated in full."""
    return CertifiedType.model_validate(json.loads(document))


class DatabaseInUse(RuntimeError):
    """A different Studio runtime already owns the file."""


# Principals every local workspace starts with.
_PRINCIPALS: dict[str, list[str]] = {
    "author": [
        "read",
        "author",
        "author_rule",
        "author_uncertified",
        "publish",
        "submit",
        "synthetic_ledger_write",
    ],
    "approver": ["read", "approve_tool"],
    "publisher": [
        "read",
        "publish",
        "author_uncertified",
        "activate",
        "manage_releases",
    ],
    "grant_admin": ["read", "manage_grants"],
    "reviewer": ["read", "review"],
    "observer": ["read"],
    "supervisor": ["read", "submit", "finance_assign"],
}
_SUPERSEDED_PRINCIPALS = {
    1: {
        "author": frozenset({"read", "author", "publish", "submit", "synthetic_ledger_write"}),
        "publisher": frozenset({"read", "publish", "activate", "manage_releases"}),
    },
    2: {"author": frozenset(_PRINCIPALS["author"]) - {"author_rule"}},
}


class Studio:
    def __init__(
        self,
        path: Path,
        *,
        key_provider: Callable[[], bytes] | None = None,
        model_adapter: ModelAdapter | None = None,
        _case_rehearsal: bool = False,
    ):
        # A faulty shipped type pack stops the start before any file is opened or created.
        type_packs.validate()
        # Deployment configuration chooses the adapter here. Nothing in a workflow can.
        self._model_adapter: ModelAdapter = model_adapter or ScriptedAdapter()
        # Only disposable offline test workspaces can publish the draft they are rehearsing.
        self._case_rehearsal = _case_rehearsal
        self._mac_key = (key_provider or environment_key)()
        if not isinstance(self._mac_key, bytes) or len(self._mac_key) < 32:
            raise ValueError("The external store MAC key is invalid.")
        self.source_provider: Callable[[str, Operation], dict[str, Any]] | None = None
        self.review_policy = freshness.Policy()
        self._store_id = ""
        self.lock = threading.RLock()
        self.closed = False
        # Recovery must never classify a different runtime's active run as interrupted.
        path = path.resolve()
        if path.exists() and path.stat().st_nlink > 1:
            raise DatabaseInUse("Use a Studio database without hard links.")
        # Use a sidecar because locking the database itself conflicts with SQLite on macOS.
        self._owner = path.with_name(f"{path.name}.lock").open("ab")
        try:
            try:
                fcntl.flock(self._owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DatabaseInUse("This Studio database is already open.") from None
            self.db = sqlite3.connect(path, check_same_thread=False)
            self.db.execute("PRAGMA synchronous=FULL")
            try:
                self._initialize()
            except BaseException:
                self.db.close()
                raise
        except BaseException:
            self._owner.close()
            raise

    def _initialize(self) -> None:
        self.db.execute(
            "CREATE TABLE IF NOT EXISTS documents (kind TEXT, id TEXT, team TEXT, body TEXT, digest TEXT, PRIMARY KEY(kind,id,team))"
        )
        self.db.commit()
        identity = self.get("store_identity", "root", "_store", required=False)
        if identity is None:
            if self.db.execute("SELECT 1 FROM documents LIMIT 1").fetchone():
                raise Denied("integrity_failed", "The store requires a reviewed migration.", 409)
            identity = {"id": uuid4().hex}
            self.put("store_identity", "root", "_store", identity)
        self._store_id = identity["id"]
        self._event_key = cursor_key(self._mac_key, self._store_id)
        for team in ("lab", "other"):
            demo_identities.seed_roles(self, team, "studio", _PRINCIPALS, _SUPERSEDED_PRINCIPALS)
            finance.provision(self, team)
            for op in operations():
                if self.get("operation", op.id, team, required=False) is None:
                    self.put(
                        "operation",
                        op.id,
                        team,
                        {"operation": op.model_dump(), "status": "approved"},
                    )
                    self.put(
                        "operation_governance",
                        op.id,
                        team,
                        {
                            "registered_by": "fixture-producer",
                            "approved_by": "fixture-qualifier",
                            "approved_at": self.clock(),
                            "operation_digest": digest(op),
                        },
                    )
            with self.db:
                for op in operations():
                    freshness.seed(self, team, op)
            if self.get("draft", "service-brief", team, required=False) is None:
                self.save(team, template(), 0)
        # Only new durable submissions have enough metadata to recover safely.
        for run_id, team, run in self._pending_runs():
            if run["status"] == "running":
                execution = run.get("_execution")
                if not execution:
                    self.block(
                        team,
                        run_id,
                        "process_interrupted",
                        "This legacy run cannot resume. Inspect its receipts and start a new run.",
                    )
                elif execution["phase"] == "dispatching":
                    self.block(
                        team,
                        run_id,
                        "outcome_unknown",
                        "The process stopped during an operation. Its outcome is uncertain; automatic replay is refused.",
                    )
                elif execution["attempt"] >= execution.get("max_attempts", 3):
                    self.block(
                        team,
                        run_id,
                        "recovery_limit",
                        "The recovery limit was reached. Inspect the retained evidence.",
                    )
                else:
                    if execution["phase"] == "evaluating":
                        try:
                            self._verify_pure_checkpoint(team, run)
                        except (Denied, KeyError, ValueError, StopIteration):
                            self.block(
                                team,
                                run_id,
                                "checkpoint_integrity",
                                "The interrupted pure step failed verification.",
                            )
                            continue
                        execution["resume_evaluation"] = execution.pop("evaluation")
                        execution["phase"] = "ready"
                    elif execution["phase"] != "ready":
                        self.block(
                            team,
                            run_id,
                            "checkpoint_integrity",
                            "The interrupted step could not be classified safely.",
                        )
                        continue
                    run["status"] = "recovering"
                    execution["epoch"] += 1
                    self._event(run, "recovery_queued")
                    self.put("run", run_id, team, run)

    def close(self) -> None:
        with self.lock:
            self.closed = True
            try:
                self.db.close()
            finally:
                self._owner.close()

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[True] = True
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[False]
    ) -> dict[str, Any] | None: ...

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        with self.lock:
            row = self.db.execute(
                "SELECT body,digest FROM documents WHERE kind=? AND id=? AND team=?",
                (kind, key, team),
            ).fetchone()
        if row is None:
            if required:
                raise Denied("unavailable", "This item is not available in your workspace.", 404)
            return None
        try:
            body = json.loads(row[0])
            if isinstance(body, dict) and hmac.compare_digest(
                self.row_mac(kind, key, team, body), row[1]
            ):
                return body
        except (ValueError, TypeError, RecursionError):
            pass
        raise Denied(
            "integrity_failed",
            "Stored evidence could not be verified. Start a fresh run after investigation.",
            409,
        )

    def row_mac(self, kind: str, key: str, team: str, body: Any) -> str:
        namespace = (
            "" if (kind, key, team) == ("store_identity", "root", "_store") else self._store_id
        )
        return row_mac(self._mac_key, kind, key, team, body, namespace)

    def put(self, kind: str, key: str, team: str, body: Any) -> None:
        with self.lock, self.db:
            self.db.execute(
                "INSERT INTO documents VALUES(?,?,?,?,?) ON CONFLICT(kind,id,team) DO UPDATE SET body=excluded.body,digest=excluded.digest",
                (kind, key, team, encoded(body), self.row_mac(kind, key, team, body)),
            )

    def keys(self, kind: str, team: str, limit: int = 100) -> list[str]:
        """Newest first, without reading or verifying the records."""
        with self.lock:
            rows = self.db.execute(
                "SELECT id FROM documents WHERE kind=? AND team=? ORDER BY rowid DESC LIMIT ?",
                (kind, team, limit),
            ).fetchall()
        return [row[0] for row in rows]

    def items(self, kind: str, team: str, limit: int = 100) -> list[dict[str, Any]]:
        with self.lock:
            return [self.get(kind, key, team) for key in self.keys(kind, team, limit)]

    def _verified_run(self, team: str, run_id: str) -> dict[str, Any] | None:
        try:
            return self.get("run", run_id, team)
        except Denied as error:
            if error.code != "integrity_failed":
                raise
            # Leave the unreadable row untouched. A direct inspection still reports 409.
            return None

    def _pending_run_keys(self, team: str | None = None) -> list[tuple[str, str]]:
        # JSON status is only a scheduling hint. Verify the whole row before using it.
        # Count unreadable JSON against capacity because its status is unknown.
        query = """
            SELECT id, team FROM documents WHERE kind='run'
            AND CASE WHEN json_valid(body)
                THEN json_extract(body, '$.status') IN ('queued', 'running', 'recovering', 'awaiting_review')
                ELSE 1 END
        """
        if team is not None:
            query += " AND team=?"
        rows = self.db.execute(query + " ORDER BY rowid", (team,) if team is not None else ())
        return [(run_id, owner) for run_id, owner in rows]

    def _pending_runs(self) -> Iterator[tuple[str, str, dict[str, Any]]]:
        for run_id, owner in self._pending_run_keys():
            run = self._verified_run(owner, run_id)
            if run is not None:
                yield run_id, owner, run

    def catalog(self, team: str) -> dict[str, Operation]:
        return {
            r["operation"]["id"]: Operation.model_validate(r["operation"])
            for r in self.items("operation", team, -1)
            if r["status"] == "approved"
        }

    @contextmanager
    def joined(self) -> Iterator[None]:
        """Run in the transaction already open on this Studio, or in a new one.

        Several writes that each need a transaction can then be done as one, so a refusal
        part of the way through leaves nothing behind. Whoever opened the transaction ends it.
        """
        with self.lock:
            if self.db.in_transaction:
                yield
            else:
                with finance.transaction(self):
                    yield

    def register(self, team: str, op: Operation, *, actor: str = "author") -> dict[str, Any]:
        with self.lock:
            finance.verify_operation(op)
            if self.get("operation", op.id, team, required=False):
                raise Denied(
                    "operation_exists", "That operation version already exists. Use a new ID.", 409
                )
            if len(self.items("operation", team)) >= 100:
                raise Denied(
                    "catalog_limit",
                    "This experimental workspace supports up to 100 operations.",
                    409,
                )
            if op.id in BUILTIN_OPERATION_IDS:
                raise Denied("reserved_operation", "Built-in operation IDs cannot be registered.")
            record: dict[str, Any] = {"operation": op.model_dump(), "status": "draft"}
            with self.joined():
                reviews.authorize(self, team, actor, "author")
                self._insert("operation", op.id, team, record)
                governance.registration(self, team, op.model_dump(), actor)
            return record

    def approve(self, team: str, operation_id: str, *, actor: str | None = None) -> dict[str, Any]:
        with self.joined():
            reviews.authorize(self, team, actor or "", "approve_tool")
            assert actor is not None
            record = self.get("operation", operation_id, team)
            owner = self.get("operation_governance", operation_id, team)
            if owner["registered_by"] == actor:
                raise Denied(
                    "independent_approver_required", "The registrant cannot approve this tool.", 403
                )
            operation = Operation.model_validate(record["operation"])
            finance.verify_operation(operation)
            owner.update(
                approved_by=actor,
                approved_at=self.clock(),
                operation_digest=digest(record["operation"]),
            )
            record["status"] = "approved"
            finance.write(self, team, "operation", operation_id, record)
            finance.write(self, team, "operation_governance", operation_id, owner)
            governance.audit(self, team, actor, "approve", operation_id, owner["operation_digest"])
            return record

    def activate(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        self._require_offered(team, release_id, actor, "activate")
        return governance.transition(self, team, release_id, actor, "activate")

    def quarantine(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        # Suspending a version is always possible, even once its type is withdrawn.
        return governance.transition(self, team, release_id, actor, "quarantine")

    def restore(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        self._require_offered(team, release_id, actor, "manage_releases")
        return governance.transition(self, team, release_id, actor, "restore")

    def _require_offered(self, team: str, release_id: str, actor: str, right: str) -> None:
        """Refuse to put a certified release into service unless a pack offers its type.

        The pack's hooks are part of every check on an action, so without one nothing is
        done. Reading the release still works from the definition it carries.
        """
        with self.lock:
            reviews.authorize(self, team, actor, right)
            self.release_pack(self.release(team, release_id))

    def grant(self, team: str, subject: str, permission: str, *, actor: str) -> None:
        governance.grant(self, team, actor, subject, permission, revoke=False)

    def revoke(self, team: str, subject: str, permission: str, *, actor: str) -> None:
        governance.grant(self, team, actor, subject, permission, revoke=True)

    def register_connector(
        self, team: str, pack: ConnectorPack, *, actor: str = "author"
    ) -> dict[str, Any]:
        """Register an entire data-only extension atomically; approval stays separate."""
        with self.lock:
            for op in pack.operations:
                finance.verify_operation(op)
            if any(self.get("operation", op.id, team, required=False) for op in pack.operations):
                raise Denied(
                    "operation_exists", "An operation version already exists. Use new IDs.", 409
                )
            if any(op.id in BUILTIN_OPERATION_IDS for op in pack.operations):
                raise Denied("reserved_operation", "Built-in operation IDs cannot be registered.")
            if len(self.items("operation", team, -1)) + len(pack.operations) > 100:
                raise Denied("catalog_limit", "The workspace operation limit was reached.", 409)
            with finance.transaction(self):
                reviews.authorize(self, team, actor, "author")
                for op in pack.operations:
                    self._insert(
                        "operation", op.id, team, {"operation": op.model_dump(), "status": "draft"}
                    )
                    governance.registration(self, team, op.model_dump(), actor)
            return {
                "id": pack.id,
                "version": pack.version,
                "operations": [op.id for op in pack.operations],
                "status": "draft",
            }

    def _insert(self, kind: str, key: str, team: str, body: Any) -> None:
        self.db.execute(
            "INSERT INTO documents VALUES(?,?,?,?,?)",
            (kind, key, team, encoded(body), self.row_mac(kind, key, team, body)),
        )

    def import_preview(
        self,
        team: str,
        document: str,
        *,
        logic: bool = False,
        actor: str = "author",
    ) -> dict[str, Any]:
        try:
            data = loads_document(
                document,
                max_bytes=16 * 1024 * 1024 if logic else 65536,
                max_depth=64 if logic else None,
            )
            if logic and (data.get("format"), data.get("version")) != ("eva.workflow.bundle", 2):
                raise ValueError("Logic import requires bundle schema 2.")
            if data.get("format") == "eva.workflow.bundle":
                bundle = WorkflowBundle.load(document)
                spec, ops, tests = (
                    bundle.content.workflow,
                    bundle.content.operations,
                    bundle.content.tests,
                )
            else:
                spec, ops, tests = Workflow.model_validate(data), [], []
            if logic != (spec.schema_version == 4):
                raise ValueError("Use the matching workflow import route.")
            if data.get("format") == "eva.workflow.bundle":
                kind = bundle.content.certified_type
                if kind is not None and type_packs.pinned(kind.pin()) is None:
                    # A carried definition must be one this Studio offers.
                    raise _type_unavailable()
            if logic:
                reviews.authorize(self, team, actor, "author")
                child_calls.verify_releases(self, team, spec, author=actor)
                extension_calls.validate_extensions(spec)
                for pin in spec.logic_definitions.values():
                    custom_logic._validate(pin.definition)
            # A preview answers as the import would: a dropped or swapped type is refused.
            self._keep_type(team, spec)
            for op in ops:
                finance.verify_operation(op)
            issues = validate(
                spec,
                {**self.catalog(team), **{op.id: op for op in ops}},
                **self._draft_checks(team, spec, approval=False),
            )
        except (ValueError, TypeError, RecursionError):
            raise Denied(
                "invalid_import", "Check the workflow JSON, schemas, tests and bundle digest."
            ) from None
        return {
            "workflow": spec.model_dump(),
            "operations": [op.model_dump() for op in ops],
            "tests": [t.model_dump() for t in tests],
            "valid": not issues,
            "issues": [i.model_dump() for i in issues],
        }

    def import_workflow(
        self,
        team: str,
        document: str,
        *,
        logic: bool = False,
        actor: str = "author",
    ) -> dict[str, Any]:
        with self.lock:
            if logic:
                reviews.authorize(self, team, actor, "author")
            preview = self.import_preview(team, document, logic=logic, actor=actor)
            spec = Workflow.model_validate(preview["workflow"])
            self._keep_type(team, spec)
            self._authorize_type(team, actor, spec)
            if not preview["valid"]:
                raise Denied("invalid_workflow", "Resolve the workflow issues before importing.")
            if self.get("draft", spec.id, team, required=False):
                raise Denied(
                    "workflow_exists",
                    "That workflow already exists. Give the import a new ID.",
                    409,
                )
            new = []
            for op_data in preview["operations"]:
                op = Operation.model_validate(op_data)
                existing = self.get("operation", op.id, team, required=False)
                if existing:
                    if digest(Operation.model_validate(existing["operation"])) != digest(op):
                        raise Denied(
                            "operation_conflict",
                            "An operation ID has different content. Use a new versioned ID.",
                            409,
                        )
                elif op.id in BUILTIN_OPERATION_IDS:
                    raise Denied(
                        "reserved_operation",
                        "Built-in operation IDs cannot be imported as extensions.",
                    )
                else:
                    new.append(op)
            if len(self.items("operation", team, -1)) + len(new) > 100:
                raise Denied("catalog_limit", "The workspace operation limit was reached.", 409)
            record = {"spec": spec.model_dump(), "revision": 1, "saved_at": now()}
            new_definitions = custom_logic.prepare_import(self, team, actor, spec) if logic else []
            with self.db:
                for kind, key, definition in new_definitions:
                    self._insert(kind, key, team, definition)
                for op in new:
                    self._insert(
                        "operation", op.id, team, {"operation": op.model_dump(), "status": "draft"}
                    )
                    governance.registration(self, team, op.model_dump(), actor)
                governance.author(self, team, spec.id, actor, record["revision"])
                self._insert("draft", spec.id, team, record)
                self._insert("suite", spec.id, team, {"tests": preview["tests"]})
            return record

    def export_bundle(
        self, team: str, workflow_id: str, *, actor: str = "author"
    ) -> WorkflowBundle:
        with self.lock:
            spec = Workflow.model_validate(self.get("draft", workflow_id, team)["spec"])
            custom_logic.workflow_access(self, team, actor, spec)
            child_calls.verify_releases(self, team, spec, author=actor)
            ops = [
                Operation.model_validate(self.get("operation", key, team)["operation"])
                for key in sorted({n.operation for n in spec.nodes if n.operation})
            ]
            suite = self.get("suite", workflow_id, team, required=False)
            tests = [Scenario.model_validate(t) for t in suite["tests"]] if suite else []
            pack = self.draft_pack(spec)
            # A pinned workflow travels with its type's definition; any other carries none.
            kind = pack.descriptor if pack and spec.certified_type else None
            try:
                if spec.schema_version == 4:
                    content = BundleContent(
                        workflow=spec, operations=ops, tests=tests, certified_type=kind
                    )
                    envelope = {
                        "format": "eva.workflow.bundle",
                        "version": 2,
                        "content": content.model_dump(mode="json"),
                        "digest": digest(content),
                    }
                    custom_logic.require_size(envelope, 8 * 1024 * 1024)
                    return WorkflowBundle.model_validate(envelope)
                return WorkflowBundle.build(spec, ops, tests, certified_type=kind)
            except ValueError:
                raise Denied(
                    "invalid_workflow",
                    "Check the workflow and its test inputs before exporting a bundle.",
                ) from None

    def save(
        self,
        team: str,
        spec: Workflow,
        revision: int,
        *,
        actor: str = "author",
    ) -> dict[str, Any]:
        with self.lock:
            reviews.authorize(self, team, actor, "author")
            # Continuity of the workflow ID's type comes before the right to author it, so
            # every caller who drops or swaps a type gets the same answer.
            self._keep_type(team, spec)
            self._authorize_type(team, actor, spec)
            if spec.schema_version == 4:
                custom_logic.workflow_access(self, team, actor, spec)
                child_calls.verify_releases(self, team, spec, author=actor)
                extension_calls.validate_extensions(spec)
                custom_logic.require_size(
                    {"spec": spec.model_dump(), "revision": revision}, 8 * 1024 * 1024 - 256
                )
            old = self.get("draft", spec.id, team, required=False)
            if old and old["spec"].get("schema_version") == 4:
                existing = Workflow.model_validate(old["spec"])
                custom_logic.workflow_access(self, team, actor, existing)
                child_calls.verify_releases(self, team, existing, author=actor)
            if revision != (old["revision"] if old else 0):
                raise Denied(
                    "draft_conflict",
                    "This draft changed in another window. Reload it before saving.",
                    409,
                )
            record: dict[str, Any] = {
                "spec": spec.model_dump(),
                "revision": revision + 1,
                "saved_at": now(),
            }
            with self.db:
                finance.write(self, team, "draft", spec.id, record)
                governance.author(self, team, spec.id, actor, record["revision"])
            return record

    def publish(
        self, team: str, workflow_id: str, revision: int, *, actor: str = "author"
    ) -> dict[str, Any]:
        with self.lock:
            reviews.authorize(self, team, actor, "publish")
            draft = self.get("draft", workflow_id, team)
            if revision != draft["revision"]:
                raise Denied(
                    "draft_conflict", "Save and validate the latest draft before publishing.", 409
                )
            spec = Workflow.model_validate(draft["spec"])
            self._authorize_type(team, actor, spec)
            if spec.schema_version == 4:
                custom_logic.workflow_access(self, team, actor, spec, qualify=True)
                child_calls.verify_releases(self, team, spec, author=actor)
                extension_calls.validate_extensions(spec)
            pack = self.draft_pack(spec)
            self._type_authorize(team, actor, spec, pack, "publish")
            issues = validate(spec, self.catalog(team), **self._draft_checks(team, spec))
            if issues:
                own = next(
                    (
                        i
                        for i in issues
                        if i.code in ("rule_unapproved", "certified_type_unavailable")
                    ),
                    None,
                )
                if own is not None and own.code == "rule_unapproved":
                    raise _unapproved(own.message)
                if own is not None:
                    raise _type_unavailable()
                raise Denied("invalid_workflow", issues[0].message)
            catalog = self.catalog(team)
            pinned = {
                n.operation: catalog[n.operation].model_dump() for n in spec.nodes if n.operation
            }
            finance_pin = finance.release_pin(spec, pinned)
            capture_cases = pack is not None and not self._case_rehearsal
            confirmation = None
            if capture_cases and pack is not None:
                if type_cases.is_pricing(pack):
                    finance.authorize(self, team, actor, "publish")
                confirmation = type_cases.require_submission(
                    self, team, workflow_id, revision, pack
                )
            material = {"spec": spec.model_dump(), "operations": pinned, "team": team}
            if pack is not None and spec.certified_type is not None:
                # A pinned workflow's release carries its type, so it is checked by that
                # definition wherever it is read; a reserved-ID type carries nothing.
                material["certified_type"] = pack.descriptor.document()
            existing = [
                r for r in self.items("release", team, -1) if r["workflow_id"] == workflow_id
            ]
            for old in existing:
                if old["digest"] == digest(material):
                    if confirmation is not None and pack is not None:
                        evidence = self.get(
                            type_cases.evidence_kind(pack), old["id"], team, required=False
                        )
                        if not evidence or evidence["confirmation"] != confirmation.model_dump():
                            continue
                    if finance_pin is not None:
                        finance.verify_release(self, team, old)
                    return old
            record: dict[str, Any] = {
                "id": "rel_" + uuid4().hex[:24],
                "workflow_id": workflow_id,
                "version": len(existing) + 1,
                "digest": digest(material),
                "material": material,
                "created_at": now(),
            }
            if spec.schema_version == 4:
                contract_data = {"schema_version": 2, "release": record}
                custom_logic.require_size(contract_data, 8 * 1024 * 1024)
                try:
                    contract = ReleaseContract.model_validate(contract_data)
                    self.export_bundle(team, workflow_id, actor=actor)
                    custom_logic.require_size(contract.manifest(__version__), 256 * 1024)
                    for language in ("python", "typescript"):
                        custom_logic.integration_project(contract, language)
                except ValueError:
                    raise Denied(
                        "invalid_release", "Check the frozen release and bundle material."
                    ) from None
            with finance.transaction(self):
                reviews.authorize(self, team, actor, "publish")
                self._authorize_type(team, actor, spec)
                for op in pinned.values():
                    self._assert_approved(team, Operation.model_validate(op))
                governance.publication(self, team, record, actor, revision)
                self._insert("release", record["id"], team, record)
                if capture_cases and pack is not None:
                    type_cases.snapshot_release(self, team, record, revision, pack)
                if finance_pin is not None:
                    self._insert(
                        "finance_release",
                        record["id"],
                        team,
                        {"release_digest": record["digest"], "pin": finance_pin},
                    )
            return record

    @staticmethod
    def offered_types() -> tuple[CertifiedType, ...]:
        """The certified types this Studio offers now, which a draft is held to."""
        return tuple(pack.descriptor for pack in type_packs.packs())

    @staticmethod
    def draft_pack(spec: Workflow) -> type_packs.TypePack | None:
        """The offered pack a draft belongs to, or None for an uncertified draft.

        Only the current pin of an offered type is accepted. An unknown, older or mismatched
        pin is refused, never treated as uncertified.
        """
        try:
            pack = type_packs.for_workflow(spec)
        except TypeUnavailable:
            raise _type_unavailable() from None
        if pack is None and any(kind.workflow_id == spec.id for kind in builtin()):
            # The ID belongs to a type the SDK ships. Without its pack the draft cannot be
            # held to that type's gate, and it is never handled as an uncertified workflow.
            raise _type_unavailable()
        return pack

    def _reserving_types(self) -> tuple[CertifiedType, ...]:
        """The types that hold a workflow ID: those offered now and those the SDK ships.

        A reserved workflow stays certified when its pack is withdrawn. It then has no pack,
        so its releases can be read and nothing can be done with them.
        """
        offered = tuple(kind for kind in self.offered_types() if kind.workflow_id is not None)
        return (*offered, *builtin())

    def _draft_checks(self, team: str, spec: Workflow, *, approval: bool = True) -> dict[str, Any]:
        """What a certified draft is validated with: the offered types and rule approvals.

        An uncertified draft gets the plain graph check, which needs neither.
        """
        if self.draft_pack(spec) is None:
            return {}
        checks: dict[str, Any] = {"types": self.offered_types()}
        if approval and any(node.logic is not None for node in spec.nodes):
            # Only a rule block is checked for approval, so a workflow with none never
            # reads the workspace's approvals.
            checks["approved_rules"] = custom_logic.approved_rules(self, team)
        return checks

    def _keep_type(self, team: str, spec: Workflow) -> None:
        """Refuse a save or import that drops or swaps the type of an existing certified draft."""
        old = self.get("draft", spec.id, team, required=False)
        if old is None:
            return
        previous = Workflow.model_validate(old["spec"])
        if previous.certified_type is not None:
            before: str | None = previous.certified_type.id
        else:
            before = next(
                (kind.id for kind in self.offered_types() if kind.workflow_id == previous.id), None
            )
        if before is None:
            return
        pack = self.draft_pack(spec)
        if pack is None or pack.descriptor.id != before:
            raise _type_changed(before)

    def release_types(self, release: Mapping[str, Any]) -> tuple[CertifiedType, ...]:
        """The definitions a frozen release is held to: the one it carries, and the types
        that reserve a workflow ID."""
        document = release["material"].get("certified_type")
        own = () if document is None else (_carried_type(encoded(document)),)
        return (*own, *self._reserving_types())

    def release_type(self, release: Mapping[str, Any]) -> CertifiedType | None:
        """The certified type that governs a frozen release, or None for an uncertified one.

        A release whose type cannot be resolved is refused, never run as uncertified.
        """
        material = release["material"]
        reserved = {kind.workflow_id for kind in self._reserving_types()}
        if (
            "certified_type" not in material
            and "certified_type" not in material["spec"]
            and release["workflow_id"] not in reserved
        ):
            return None
        try:
            spec = Workflow.model_validate(material["spec"])
            types = self.release_types(release)
            document = material.get("certified_type")
            carried(spec, None if document is None else types[0])
            return applicable(spec, types)
        except ValueError:
            raise _type_unavailable() from None

    def release_pack(self, release: Mapping[str, Any]) -> type_packs.TypePack | None:
        """The offered pack of a frozen release's type; its type must still be offered."""
        kind = self.release_type(release)
        if kind is None:
            return None
        try:
            return type_packs.get(kind.id)
        except KeyError:
            raise _type_unavailable() from None

    def _release_checks(self, team: str, release: Mapping[str, Any]) -> dict[str, Any]:
        """What a frozen release is validated with. An uncertified one gets the plain check."""
        if self.release_type(release) is None:
            return {}
        checks: dict[str, Any] = {"types": self.release_types(release)}
        if any(node.get("logic") is not None for node in release["material"]["spec"]["nodes"]):
            checks["approved_rules"] = custom_logic.approved_rules(self, team)
        return checks

    def certified_release_check(self, team: str, release: Mapping[str, Any]) -> None:
        """Refuse a certified release whose type or rule approvals no longer hold."""
        checks = self._release_checks(team, release)
        if not checks:
            return
        spec = Workflow.model_validate(release["material"]["spec"])
        operations = {
            key: Operation.model_validate(value)
            for key, value in release["material"]["operations"].items()
        }
        issues = validate(spec, operations, **checks)
        refused = next((issue for issue in issues if issue.code == "rule_unapproved"), None)
        if refused is not None:
            raise _unapproved(refused.message)
        if issues:
            raise Denied(
                "release_unavailable", "This version no longer fits its certified type.", 409
            )

    def _type_authorize(
        self, team: str, actor: str, spec: Workflow, pack: "type_packs.TypePack | None", right: str
    ) -> None:
        """Apply a certified type's own access rule where its domain needs one.

        The original and demo Finance workflows already run the Finance checks at these
        points, keyed on their IDs. Disposable rehearsals use their own fixture identities
        and do not have the workspace's domain grants.
        """
        if not self._case_rehearsal and pack is not None and not finance.protected(spec):
            pack.authorize(self, team, actor, right)

    def type_read_check(self, team: str, actor: str, release: Mapping[str, Any]) -> None:
        """Apply a certified type's own rule for reading a release, its runs and its reviews.

        Skipped for workflows the Finance checks cover, as every other type hook is. A
        release whose type is no longer offered is still read from the definition it
        carries; there is no pack whose hook could be asked, so none is.
        """
        kind = self.release_type(release)
        if kind is None:
            return
        spec = Workflow.model_validate(release["material"]["spec"])
        try:
            pack = type_packs.get(kind.id)
        except KeyError:
            return
        self._type_authorize(team, actor, spec, pack, "read")

    def _authorize_type(self, team: str, actor: str, spec: Workflow) -> None:
        """A workflow that is not a certified type needs the right to author any workflow."""
        if self.draft_pack(spec) is not None:
            return
        try:
            reviews.authorize(self, team, actor, "author_uncertified")
        except Denied as error:
            if error.code != "permission_denied":
                raise
            raise Denied(
                "uncertified_workflow",
                "This role can build certified workflow types only. "
                "Choose a certified type, or ask a developer.",
                403,
            ) from None

    def release(self, team: str, release_id: str) -> dict[str, Any]:
        release = self.get("release", release_id, team)
        if release["material"]["team"] != team or digest(release["material"]) != release["digest"]:
            raise Denied(
                "release_integrity", "The published version failed its integrity check.", 409
            )
        if finance.protected_id(release["workflow_id"]) or finance.OPERATION_IDS.intersection(
            release["material"]["operations"]
        ):
            pin = self.get("finance_release", release_id, team, required=False)
            if pin is None or pin.get("release_digest") != release["digest"]:
                raise finance.release_error()
        self.release_type(release)
        return release

    def _assert_approved(self, team: str, operation: Operation) -> None:
        current = self.get("operation", operation.id, team, required=False)
        approval = self.get("operation_governance", operation.id, team, required=False)
        if (
            not approval
            or not approval.get("approved_by")
            or approval["approved_by"] == approval["registered_by"]
            or approval["operation_digest"] != digest(operation)
            or current is None
            or current["status"] != "approved"
            or digest(Operation.model_validate(current["operation"])) != digest(operation)
        ):
            raise Denied(
                "operation_revoked",
                "This operation changed or was revoked. Publish a reviewed version.",
                403,
            )

    @staticmethod
    def request_key(actor: str, key: str) -> str:
        return digest(["eva.request.v1", actor, key])

    def _replay(
        self,
        team: str,
        release_id: str,
        inputs: dict[str, Any],
        key: str,
        *,
        durable: bool,
        actor: str,
        parent: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Return the saved run for an exact, authorized retry; None for an unused key.

        Raises for any other use of a known key. The release must still verify, but its
        version need not be active: an accepted request keeps its run.
        """
        owner = self.get(
            "request_owner", digest(["eva.request.owner.v1", key]), team, required=False
        )
        if owner is not None and owner["actor"] != actor:
            raise Denied("idempotency_conflict", "Use a new request key for this caller.", 409)
        prior = self.get("request", self.request_key(actor, key), team, required=False)
        if not prior:
            return None
        if prior.get("actor") != actor:
            raise Denied("request_integrity", "The request owner failed verification.", 409)
        original = self.view(team, prior["run_id"])
        raw = self.get("run", prior["run_id"], team)
        if raw.get("_parent") != parent:
            raise Denied("idempotency_conflict", "That intent is reserved for a child call.", 409)
        if raw.get("_finance"):
            finance.authorize(self, team, actor, "submit", finance.bound(raw)["division"])
            if not durable or actor != raw["_submitter"]:
                raise Denied(
                    "finance_role_denied",
                    "Use the original fixture submission identity.",
                    403,
                )
        if prior["digest"] != digest(
            {"release": original["release_id"], "inputs": original["inputs"]}
        ):
            raise Denied("request_integrity", "The saved request failed its integrity check.", 409)
        if original["release_id"] != release_id or comparison_key(
            original["inputs"]
        ) != comparison_key(inputs):
            raise Denied("idempotency_conflict", "Use a new request key for changed inputs.", 409)
        # Digest, workspace, Finance pin and attributed publication; any status.
        governance.state(self, team, release_id)
        # The verified release must be the one the saved run was accepted against.
        release = self.release(team, release_id)
        if release["digest"] != raw["release_digest"]:
            raise Denied(
                "release_integrity", "The run's published version failed verification.", 409
            )
        protected = finance.protected(Workflow.model_validate(release["material"]["spec"]))
        if (protected or raw.get("_finance")) and (
            finance.verify_release(self, team, release) != finance.bound(raw)["pin"]
        ):
            # `bound` refuses a Finance run that has lost its binding.
            raise finance.release_error()
        return original

    def _admit(
        self,
        team: str,
        release_id: str,
        inputs: dict[str, Any],
        key: str,
        *,
        durable: bool = False,
        actor: str = "author",
        parent: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        with self.lock:
            reviews.authorize_submitter(self, team, actor)
            request_hash = digest({"release": release_id, "inputs": inputs})
            scoped_key = self.request_key(actor, key)
            key_digest = digest(["eva.request.owner.v1", key])
            try:
                replay = self._replay(
                    team, release_id, inputs, key, durable=durable, actor=actor, parent=parent
                )
            except Denied:
                # Only an exact retry may learn anything about a key while the version is
                # inactive; every other request is refused as inactive before its conflict.
                governance.require_active(self, team, release_id)
                raise
            if replay is not None:
                return replay
            governance.require_active(self, team, release_id)
            release = self.release(team, release_id)
            spec = Workflow.model_validate(release["material"]["spec"])
            is_finance = finance.protected(spec)
            needs_review = any(n.kind == "review" for n in spec.nodes)
            reviews.authorize_submitter(self, team, actor)
            self._type_authorize(team, actor, spec, self.release_pack(release), "submit")
            for extension in spec.extensions.values():
                if extension.effect == "write" and not durable:
                    raise Denied(
                        "durable_required", "Synthetic writes require durable submission.", 409
                    )
                for permission in extension.permissions:
                    reviews.authorize(self, team, actor, permission)
            if spec.child_releases:
                if not durable:
                    raise Denied("durable_required", "Child calls require durable submission.", 409)
                child_calls.verify_releases(self, team, spec, actor=actor)
            if needs_review:
                if not durable:
                    raise Denied(
                        "durable_required", "Review workflows require durable submission.", 409
                    )
                reviews.authorize(self, team, actor, "submit")
            try:
                check_payload(spec.inputs, inputs)
            except ValueError:
                raise Denied(
                    "invalid_inputs", "Run inputs must match the workflow's input schema."
                ) from None
            issues = validate(spec, self.catalog(team), **self._release_checks(team, release))
            refused = next((issue for issue in issues if issue.code == "rule_unapproved"), None)
            if refused is not None:
                raise _unapproved(refused.message)
            if issues:
                raise Denied(
                    "release_unavailable", "A required operation is no longer available.", 409
                )
            root = next(n.id for n in spec.nodes if not any(e.target == n.id for e in spec.edges))
            run_id = "run_" + uuid4().hex[:24]
            run: dict[str, Any] = {
                "id": run_id,
                "team": team,
                "workflow_name": spec.name,
                "release_id": release_id,
                "version": release["version"],
                "release_digest": release["digest"],
                "inputs": inputs,
                "status": "queued" if durable else "running",
                "next_node": root,
                "steps": [],
                "receipts": {},
                "result": None,
                "reason": None,
                "created_at": self.clock() if is_finance else now(),
                "finished_at": None,
            }
            run["_submitter"] = actor
            if parent is not None:
                run["_parent"] = parent
            if durable:
                if len(self._pending_run_keys(team)) >= 100:
                    raise Denied("queue_full", "This local workspace has 100 unfinished runs.", 409)
                run["_execution"] = {
                    "version": 1,
                    "epoch": 0,
                    "attempt": 0,
                    "phase": "ready",
                    "node_attempts": {},
                    "events": [],
                }
                if needs_review:
                    run["_execution"]["max_attempts"] = 6
            with finance.transaction(self) if is_finance else self.db:
                if is_finance:
                    finance.bind_admission(self, team, actor, release, run)
                self._event(run, "submitted")
                self._insert("run", run_id, team, run)
                self._insert(
                    "request",
                    scoped_key,
                    team,
                    {"digest": request_hash, "run_id": run_id, "actor": actor},
                )
                self._insert("request_owner", key_digest, team, {"actor": actor})
            return self.view(team, run_id)

    def submit(
        self, team: str, release_id: str, inputs: dict[str, Any], key: str, *, actor: str = "author"
    ) -> dict[str, Any]:
        """Durably admit without executing. Same request key always names the same run."""
        return self._admit(team, release_id, inputs, key, durable=True, actor=actor)

    def run(
        self,
        team: str,
        release_id: str,
        inputs: dict[str, Any],
        key: str,
        *,
        actor: str = "author",
    ) -> dict[str, Any]:
        from .graph import execute

        with self.lock:
            admitted = self._admit(team, release_id, inputs, key, actor=actor)
            run_id = admitted["id"]
            if admitted["status"] != "running" or admitted.get("execution"):
                return admitted
            spec = Workflow.model_validate(self.release(team, release_id)["material"]["spec"])
            try:
                execute(self, team, run_id, spec)
            except Denied as error:
                self.block(team, run_id, error.code, error.message)
            except Exception:
                self.block(
                    team,
                    run_id,
                    "execution_unavailable",
                    "The local run stopped safely. Inspect its last committed step.",
                )
            if self.get("run", run_id, team)["status"] == "running":
                self.block(
                    team,
                    run_id,
                    "execution_incomplete",
                    "The run did not reach a saved result. Inspect its last committed step.",
                )
            return self.view(team, run_id)

    clock = staticmethod(now)

    def _event(self, run: dict[str, Any], code: EventType) -> None:
        timestamp = self.clock() if run.get("_finance") else now()
        prior = None
        if code != "submitted" and "_event_feed" not in run:
            prior = self.get("run", run["id"], run["team"])
        if code == "blocked" and (run.get("reason") or {}).get("code") == "access_revoked":
            code = "run_blocked"
        append_event(run, code, timestamp, prior)
        if run.get("_execution"):
            events = run["_execution"]["events"]
            events.append({"sequence": len(events) + 1, "code": code, "time": timestamp})

    def _boundary(self, stage: str, run_id: str, node_id: str = "") -> None:
        """Local test seam; no request, workflow or SDK can configure fault injection."""

    def assert_worker(self, team: str, run_id: str, epoch: int) -> dict[str, Any]:
        if self.closed:
            raise Denied("worker_fenced", "This worker no longer owns the run.", 409)
        run = self.get("run", run_id, team)
        execution = run.get("_execution", {})
        if execution.get("epoch") != epoch or run["status"] not in (
            "running",
            "completed",
            "rejected",
        ):
            raise Denied("worker_fenced", "This worker no longer owns the run.", 409)
        return run

    def _verify_pure_checkpoint(self, team: str, run: dict[str, Any]) -> None:
        execution = run["_execution"]
        checkpoint = execution["evaluation"]
        release = self.release(team, run["release_id"])
        if release["digest"] != run["release_digest"]:
            raise Denied("checkpoint_integrity", "The interrupted release is unavailable.", 409)
        spec = Workflow.model_validate(release["material"]["spec"])
        node = next(n for n in spec.nodes if n.id == run["next_node"])
        started = run["steps"][-1]
        pin = None
        if node.kind == "logic":
            pin = node.logic
        elif node.kind == "extension":
            extension = extension_calls.resolve(spec, node)
            if extension.kind == "wasm_i32" and extension.effect == "pure":
                logic_extensions.validate_extension(extension.model_dump())
                pin = node.extension
        if (
            pin is None
            or checkpoint
            != {
                "node_id": node.id,
                "pin": pin.model_dump(),
                "kind": node.kind,
                "input_digest": started["input_digest"],
                "epoch": execution["epoch"],
                "attempt": execution["node_attempts"][node.id],
                "invocation_id": started["invocation_id"],
            }
            or started["node_id"] != node.id
            or started["status"] != "started"
            or node.id in run["receipts"]
            or not (1 <= checkpoint["attempt"] <= 3)
        ):
            raise Denied(
                "checkpoint_integrity", "The interrupted pure step failed verification.", 409
            )

    def _assert_invocation(
        self,
        team: str,
        run_id: str,
        epoch: int,
        invocation: str,
        *,
        evaluation: dict[str, Any] | None = None,
        observing: bool = False,
    ) -> dict[str, Any]:
        run = self.assert_worker(team, run_id, epoch)
        phase = "ready" if observing else "evaluating" if evaluation else "dispatching"
        if (
            run["status"] != "running"
            or run["_execution"]["phase"] != phase
            or run["_execution"].get("evaluation") != evaluation
            or run["steps"][-1].get("invocation_id") != invocation
        ):
            raise Denied("worker_fenced", "This invocation no longer owns the step.", 409)
        return run

    def _block_worker(self, team: str, run_id: str, epoch: int, code: str, message: str) -> None:
        with self.lock:
            if self.closed:
                return
            current = self._verified_run(team, run_id)
            if current is None or current.get("_execution", {}).get("epoch") != epoch:
                return
            if (
                code != "access_revoked"
                and current["_execution"]["phase"] == "dispatching"
                and (
                    code == "execution_unavailable"
                    or current.get("next_node") in current.get("_service_intents", {})
                )
            ):
                code, message = "outcome_unknown", UNKNOWN_OUTCOME
            self.block(team, run_id, code, message)

    def work_next(self) -> bool:
        """One foreground owner claims one durable run; no public dispatch endpoint."""
        from .graph import execute_durable

        with self.lock:
            if self.closed:
                return False
            expired = reviews.expire_waiting(self)
            chosen = next(
                (
                    item
                    for item in self._pending_runs()
                    if item[2]["status"] in ("queued", "recovering")
                    and not child_calls.waiting(self, item[1], item[2])
                ),
                None,
            )
            if chosen is None:
                return expired
            run_id, team, run = chosen
            execution = run["_execution"]
            if execution["attempt"] >= execution.get("max_attempts", 3):
                # Approval queues a continuation after the waiting claim. It does
                # not grant an extra worker attempt beyond the durable run limit.
                execution["epoch"] += 1
                run.update(
                    status="blocked",
                    reason={
                        "code": "recovery_limit",
                        "message": "The recovery limit was reached. Inspect the retained evidence.",
                    },
                    finished_at=now(),
                )
                self._event(run, "blocked")
                self.put("run", run_id, team, run)
                return True
            execution["epoch"] += 1
            execution["attempt"] += 1
            epoch = execution["epoch"]
            run["status"] = "running"
            self._event(run, "worker_started")
            self.put("run", run_id, team, run)
        try:
            self._boundary("claimed", run_id)
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            governance.require_active(self, team, run["release_id"])
            release = self.release(team, run["release_id"])
            if release["digest"] != run["release_digest"]:
                raise Denied(
                    "release_integrity", "The run's published version failed verification.", 409
                )
            # Verify retained receipts before allowing any checkpoint to resume.
            self.view(team, run_id)
            spec = Workflow.model_validate(release["material"]["spec"])
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            issues = validate(spec, self.catalog(team), **self._release_checks(team, release))
            refused = next((issue for issue in issues if issue.code == "rule_unapproved"), None)
            if refused is not None:
                raise _unapproved(refused.message)
            if issues:
                raise Denied(
                    "release_unavailable", "A required operation is no longer approved.", 409
                )
            for pinned in release["material"]["operations"].values():
                self._assert_approved(team, Operation.model_validate(pinned))
            child_calls.verify_releases(self, team, spec, actor=run.get("_submitter"))
            interrupted = execute_durable(self, team, run_id, spec, epoch)
            with self.lock:
                current = self.assert_worker(team, run_id, epoch)
                if interrupted:
                    saved = reviews.record(self, team, current["_review_id"])
                    if saved["status"] != "pending":
                        raise Denied(
                            "review_integrity", "The paused decision state is inconsistent.", 409
                        )
                    current["status"] = "awaiting_review"
                    self._event(current, "review_waiting")
                    self.put("run", run_id, team, current)
                    self._boundary("review_waiting", run_id)
                elif current["status"] not in ("completed", "rejected"):
                    self.block(
                        team,
                        run_id,
                        "execution_incomplete",
                        "The run did not reach a saved result.",
                    )
        except child_calls.WaitingChild:
            pass
        except RetryableFixtureError:
            self._block_worker(
                team, run_id, epoch, "retry_limit", "This step reached its three-attempt limit."
            )
        except Denied as error:
            self._block_worker(team, run_id, epoch, error.code, error.message)
        except Exception:
            self._block_worker(
                team,
                run_id,
                epoch,
                "execution_unavailable",
                "The local execution failed. Inspect the retained evidence before starting another run.",
            )
        return True

    def block(self, team: str, run_id: str, code: str, message: str) -> None:
        with self.lock:
            run = self.get("run", run_id, team)
            if run["status"] != "running":
                return
            run["status"], run["reason"], run["finished_at"] = (
                "blocked",
                {"code": code, "message": message},
                now(),
            )
            self._event(run, "blocked")
            run["steps"].append(
                {
                    "sequence": len(run["steps"]) + 1,
                    "node_id": run["next_node"],
                    "status": "blocked",
                    "label": "Run stopped",
                    "time": now(),
                    "code": code,
                }
            )
            self.put("run", run_id, team, run)

    def receipt(self, team: str, run_id: str, receipt_id: str) -> dict[str, Any]:
        run = self.get("run", run_id, team)
        receipt = self.get("receipt", receipt_id, team)
        if receipt["run_id"] != run_id or run["receipts"].get(receipt["node_id"]) != receipt_id:
            raise Denied("unavailable", "This receipt is not part of this run.", 404)
        if (
            digest(receipt["payload"]) != receipt["content_digest"]
            or receipt["release_digest"] != run["release_digest"]
        ):
            raise Denied("evidence_integrity", "The receipt failed its integrity check.", 409)
        special = {"logic", "subworkflow", "extension"}
        if receipt["operation_id"] in special or any(
            name in receipt for name in ("logic", "child", "extension", "model")
        ):
            try:
                raw = self.release(team, run["release_id"])
                if raw["digest"] != run["release_digest"]:
                    raise ValueError("The receipt release must remain pinned.")
                spec = Workflow.model_validate(raw["material"]["spec"])
                node = next(n for n in spec.nodes if n.id == receipt["node_id"])
                if node.kind == "logic":
                    typed = Evidence.model_validate(receipt)
                    if typed.logic is None or typed.logic.pin != node.logic:
                        raise ValueError("The evidence pin must match the frozen release.")
                    frozen = spec.logic_definitions[typed.logic.pin.digest]
                    if typed.logic.evaluator != frozen.definition["evaluator"]:
                        raise ValueError(
                            "The evidence evaluator must match the frozen declaration."
                        )
                    if typed.logic.error is not None and typed.payload:
                        raise ValueError("An unsuccessful evaluation cannot produce output.")
                elif node.kind == "subworkflow":
                    child_calls.verify_receipt(self, team, run, node, receipt)
                elif node.kind == "extension":
                    extension_calls.verify_receipt(self, team, run, spec, node, receipt)
                elif any(name in receipt for name in ("logic", "child", "extension")):
                    raise ValueError("The evidence type must match the frozen node.")
                if "model" in receipt:
                    pinned = raw["material"]["operations"].get(node.operation)
                    typed = Evidence.model_validate(receipt)
                    if (
                        pinned is None
                        or not is_model_call(node.operation, pinned["connection"])
                        or receipt["operation_id"] != node.operation
                    ):
                        raise ValueError("Model evidence must come from a pinned model step.")
                    if typed.payload:
                        check_payload(Operation.model_validate(pinned).outputs, typed.payload)
            except (ValueError, KeyError, StopIteration):
                raise Denied(
                    "evidence_integrity", "The pinned receipt failed its integrity check.", 409
                ) from None
        return receipt

    def step(self, team: str, run_id: str, node_id: str, *, epoch: int | None = None) -> str:
        with self.lock:
            run = (
                self.assert_worker(team, run_id, epoch)
                if epoch is not None
                else self.get("run", run_id, team)
            )
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            governance.require_active(self, team, run["release_id"])
            execution = run.get("_execution")
            if execution:
                if epoch is None:
                    raise Denied(
                        "worker_fenced", "Durable steps require a current worker claim.", 403
                    )
                if execution["phase"] != "ready":
                    raise Denied("step_in_flight", "An invocation already owns this step.", 409)
                if node_id in run["receipts"]:
                    self.receipt(team, run_id, run["receipts"][node_id])
                    # A receipt can be newer than the last graph checkpoint. Reuse it.
                    return str(
                        next(
                            s["outcome"]
                            for s in run["steps"]
                            if s["node_id"] == node_id and s["status"] == "completed"
                        )
                    )
            if run["status"] != "running" or run["next_node"] != node_id:
                raise Denied(
                    "step_denied", "This step is not authorized at this point in the run.", 403
                )
            release = self.release(team, run["release_id"])
            if release["digest"] != run["release_digest"]:
                raise Denied(
                    "release_integrity", "The run's published version failed verification.", 409
                )
            spec = Workflow.model_validate(release["material"]["spec"])
            node = next(n for n in spec.nodes if n.id == node_id)
            is_finance = finance.protected(spec)
            timestamp = self.clock if is_finance else now
            if is_finance:
                finance.eligible(self, team, run)
            values: dict[str, Any] = {}
            lineage: dict[str, Any] = {}
            classes: dict[str, str] = {}
            tainted = False
            for field, binding in node.bindings.items():
                if binding.source == "input":
                    source, origin, ref = run["inputs"], "caller", None
                    declared = fields_map(spec.inputs)
                else:
                    receipt = self.receipt(team, run_id, run["receipts"][binding.source])
                    source, origin, ref = (
                        receipt["payload"],
                        receipt["origin"],
                        receipt["id"],
                    )
                    source_node = next(n for n in spec.nodes if n.id == binding.source)
                    if source_node.kind == "operation":
                        source_operation = Operation.model_validate(
                            release["material"]["operations"][source_node.operation]
                        )
                        declared = fields_map(source_operation.outputs)
                    elif source_node.kind == "logic" and source_node.logic is not None:
                        frozen_source = spec.logic_definitions[source_node.logic.digest]
                        declared = fields_map(logic_fields(frozen_source.definition, "outputs"))
                    elif source_node.kind == "subworkflow" and source_node.child is not None:
                        from eva_workflow_sdk.validation import child_output_fields

                        child = spec.child_releases[source_node.child.release_digest]
                        declared = fields_map(child_output_fields(child))
                    elif source_node.kind == "extension":
                        declared = fields_map(extension_calls.resolve(spec, source_node).outputs)
                    elif source_node.kind == "condition":
                        declared = {"outcome": FieldSpec(name="outcome")}
                    else:
                        raise Denied("invalid_binding", "This step cannot supply an input.")
                try:
                    field_schema, required = bound_schema(declared, binding)
                    exists, value = bound_value(source, binding)
                    if exists:
                        check_value(field_schema, value)
                    elif required:
                        raise ValueError("A required source is absent.")
                except (ValueError, KeyError):
                    raise Denied(
                        "invalid_binding", "A mapped source field is unavailable or invalid."
                    ) from None
                tainted = tainted or origin == "ai_draft"
                if origin == "ai_draft" and node.kind not in ("publish", "logic"):
                    raise Denied(
                        "draft_authority",
                        "AI output cannot authorize a source read or decision.",
                        403,
                    )
                if not exists:
                    continue
                values[field] = value
                classes[field] = origin
                lineage[field] = {
                    "receipt_id": ref,
                    "source": binding.source,
                    "field": binding.field,
                    "value_digest": digest(value),
                    "origin": origin,
                }
                if binding.path:
                    lineage[field]["path"] = binding.path
            outcome = "next"
            operation = None
            model_step = False
            if node.kind == "operation":
                frozen_operation = release["material"]["operations"][node.operation]
                operation = Operation.model_validate(frozen_operation)
                self._assert_approved(team, operation)
                check_payload(operation.inputs, values)
                # The release as frozen says whether this step asks the model, so nothing
                # changed in memory afterwards can send a fixture there or a model elsewhere.
                model_step = is_model_call(node.operation, frozen_operation["connection"])
                as_frozen = operation.model_copy(
                    update={"connection": frozen_operation["connection"]}
                )
            child_evidence = None
            if node.kind == "subworkflow":
                if execution is None or epoch is None:
                    raise Denied("durable_required", "Child calls require durable submission.", 409)
                payload, origin, child_evidence = child_calls.dispatch(
                    self, team, run, spec, node, values, epoch
                )
            extension = extension_calls.resolve(spec, node) if node.kind == "extension" else None
            service_intent = None
            if extension and extension.effect == "write":
                if execution is None or epoch is None:
                    raise Denied(
                        "durable_required", "Synthetic writes require durable submission.", 409
                    )
                service_intent = extension_calls.prepare_write(
                    self, team, run, node, extension, values
                )
            pure_pin = node.logic if node.kind == "logic" else None
            if extension and extension.kind == "wasm_i32":
                logic_extensions.validate_extension(extension.model_dump())
                pure_pin = node.extension
            observing = child_evidence is not None or (
                service_intent is not None and "reconciled" in service_intent
            )
            invocation = "inv_" + uuid4().hex[:24]
            evaluation = None
            started_step = {
                "sequence": len(run["steps"]) + 1,
                "node_id": node_id,
                "label": node.label,
                "status": "started",
                "time": timestamp(),
                "invocation_id": invocation,
            }
            if execution:
                attempts = execution["node_attempts"].get(node_id, 0)
                if attempts >= 3:
                    raise Denied("retry_limit", "This step reached its three-attempt limit.")
                execution["node_attempts"][node_id] = attempts + 1
                resume = execution.pop("resume_evaluation", None)
                if resume and (
                    pure_pin is None
                    or resume["node_id"] != node_id
                    or resume["kind"] != node.kind
                    or resume["pin"] != pure_pin.model_dump()
                    or resume["input_digest"] != digest(values)
                    or resume["attempt"] != attempts
                    or resume["epoch"] >= epoch
                ):
                    raise Denied(
                        "checkpoint_integrity", "The interrupted inputs failed verification.", 409
                    )
                execution["phase"] = "ready" if observing else "dispatching"
                if pure_pin is not None:
                    started_step["input_digest"] = digest(values)
                    evaluation = {
                        "node_id": node_id,
                        "pin": pure_pin.model_dump(),
                        "kind": node.kind,
                        "input_digest": started_step["input_digest"],
                        "epoch": epoch,
                        "attempt": attempts + 1,
                        "invocation_id": invocation,
                    }
                    execution.update(phase="evaluating", evaluation=evaluation)
            run["steps"].append(started_step)
            self.put("run", run_id, team, run)
            if execution:
                self._boundary("before_dispatch", run_id, node_id)
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            source_snapshot = freshness.observe(self, team, operation) if operation else None
            logic_evidence = None
            extension_evidence = None
            model_evidence = None
            logic_error = None
            if operation:
                try:
                    if execution:
                        # The foreground worker owns execution, but status/admission must
                        # stay available while a fixture is running. Recheck the fence
                        # after reacquiring the database lock, before committing anything.
                        self.lock.release()
                        try:
                            if model_step:
                                draft, model_evidence = self._model_reply(operation, values)
                            else:
                                payload = self.invoke(as_frozen, values)
                        finally:
                            self.lock.acquire()
                    elif model_step:
                        draft, model_evidence = self._model_reply(operation, values)
                    else:
                        payload = self.invoke(as_frozen, values)
                    if model_evidence is not None:
                        draft_place = review_annotation(spec, types=self.release_types(release))
                        if draft is None and draft_place != node_id:
                            # Only a certified type's AI draft is optional; anywhere else a
                            # model step that gives no draft stops the run.
                            raise _model_refusal(model_evidence["status"])
                        payload = draft or {}
                    if model_evidence is None or draft is not None:
                        check_payload(operation.outputs, payload)
                except RetryableFixtureError:
                    if not execution:
                        raise
                    assert epoch is not None
                    current = self._assert_invocation(team, run_id, epoch, invocation)
                    self._assert_approved(team, operation)
                    current["_execution"]["phase"] = "ready"
                    if current["_execution"]["node_attempts"][node_id] < 3:
                        self._event(current, "retry_scheduled")
                    self.put("run", run_id, team, current)
                    raise RetryableFixtureError() from None
                except _FixtureRefusal as error:
                    raise Denied(error.code, error.message, error.status) from None
                except Exception:
                    if execution:
                        raise Denied("outcome_unknown", UNKNOWN_OUTCOME) from None
                    raise Denied(
                        "execution_unavailable",
                        "The local run stopped safely. Inspect its last committed step.",
                    ) from None
                origin = classify_origin(operation.connection)
            elif extension is not None and node.extension is not None:
                extension_evidence = {"pin": node.extension.model_dump(), "kind": extension.kind}
                if service_intent is not None:
                    payload = service_intent.get("reconciled")
                    if payload is None:
                        deadline = monotonic() + extension.limits.timeout_ms / 1000
                        payload = logic_extensions.dispatch_synthetic(
                            self,
                            team,
                            run["_submitter"],
                            extension.model_dump(),
                            values,
                            service_intent["key"],
                        )
                        if monotonic() > deadline:
                            raise Denied(
                                "extension_deadline",
                                "The service exceeded its operational deadline.",
                                503,
                            )
                    if len(encoded(payload).encode()) > extension.limits.max_bytes:
                        raise Denied(
                            "extension_output", "The service output exceeds its declared bound."
                        )
                    extension_evidence.update(
                        intent_key=service_intent["key"],
                        reconciled="reconciled" in service_intent,
                    )
                    origin = "synthetic_source"
                else:
                    self.lock.release()
                    try:
                        payload = logic_extensions.execute_pure(extension.model_dump(), values)
                    finally:
                        self.lock.acquire()
                    origin = "derived"
                check_payload(extension.outputs, payload)
            elif child_evidence is not None:
                # Child result is already verified by dispatch against its independent receipt.
                pass
            elif node.kind == "logic" and node.logic is not None:
                frozen = spec.logic_definitions[node.logic.digest]
                deadline = monotonic() + 5
                self.lock.release()
                try:
                    evaluated = custom_logic.logic_engine.evaluate_definition(
                        frozen.definition, values
                    )
                finally:
                    self.lock.acquire()
                if monotonic() > deadline:
                    raise Denied(
                        "evaluation_deadline",
                        "The evaluation exceeded its operational deadline.",
                        503,
                    )
                logic_evidence = {
                    "pin": node.logic.model_dump(),
                    "evaluator": frozen.definition["evaluator"],
                    "explanation": evaluated["explanation"],
                }
                if evaluated["kind"] == "output":
                    payload = evaluated["outputs"]
                    check_payload(logic_fields(frozen.definition, "outputs"), payload)
                else:
                    logic_error = {
                        key: evaluated[key]
                        for key in ("kind", "code", "field", "clause_id")
                        if key in evaluated
                    }
                    logic_evidence["error"] = logic_error
                    payload = {}
                origin = "ai_draft" if tainted else "derived"
            elif node.kind == "condition":
                value = values.get("value")
                same_kind = type(value) is type(node.equals) or (
                    type(value) in (int, float) and type(node.equals) in (int, float)
                )
                if type(value) not in (str, int, float, bool) or not same_kind:
                    raise Denied(
                        "condition_type",
                        "The condition needs a present scalar of the declared type.",
                    )
                outcome = "yes" if values["value"] == node.equals else "no"
                payload, origin = {"outcome": outcome}, "derived"
            else:
                if not values:
                    raise Denied(
                        "empty_result", "Map at least one available field into the result."
                    )
                check_projection(spec, release["material"]["operations"], node, values)
                payload, origin = values, "saved_result"
            if execution:
                self._boundary("after_dispatch", run_id, node_id)
                execution["phase"] = "ready"
                execution.pop("evaluation", None)
            receipt_id = "rcp_" + uuid4().hex[:24]
            receipt = {
                "id": receipt_id,
                "run_id": run_id,
                "node_id": node_id,
                "invocation_id": invocation,
                "operation_id": operation.id if operation else node.kind,
                "release_digest": run["release_digest"],
                "request_digest": digest(values),
                "content_digest": digest(payload),
                "origin": origin,
                "payload": payload,
                "lineage": lineage,
                "captured_at": timestamp(),
                "integrity": "verified",
            }
            if logic_evidence is not None:
                receipt["logic"] = logic_evidence
            if child_evidence is not None:
                receipt["child"] = child_evidence
            if extension_evidence is not None:
                receipt["extension"] = extension_evidence
            if model_evidence is not None:
                receipt["model"] = model_evidence
            run["receipts"][node_id] = receipt_id
            run["steps"].append(
                {
                    "sequence": len(run["steps"]) + 1,
                    "node_id": node_id,
                    "label": node.label,
                    "status": "completed",
                    "time": timestamp(),
                    "receipt_id": receipt_id,
                    "outcome": outcome,
                }
            )
            saved = None
            if logic_error is not None:
                failed_step = run["steps"][-1]
                failed_step.update(status="blocked", code=logic_error["code"])
                del failed_step["outcome"]
                run.update(
                    status="blocked",
                    reason={
                        "code": logic_error["code"],
                        "message": "The logic evaluation stopped.",
                    },
                    finished_at=timestamp(),
                )
                self._event(run, "blocked")
            elif node.kind == "publish":
                if run.get("_review_id"):
                    saved = reviews.record(self, team, run["_review_id"])
                    reviews.live(self, team, run, saved)
                    if (
                        saved["status"] != "approved"
                        or saved["packet"]["node_id"] not in run["receipts"]
                        or digest(values) != digest(reviews.approved_fields(self, team, run, saved))
                    ):
                        raise Denied("review_denied", "This result was not approved.", 403)
                run["result"] = {
                    "fields": payload,
                    "origins": classes,
                    "receipt_id": receipt_id,
                    "review": "approved" if run.get("_review_id") else "pending",
                }
                run["status"], run["next_node"], run["finished_at"] = "completed", None, timestamp()
                self._event(run, "completed")
            else:
                run["next_node"] = next(
                    e.target for e in spec.edges if e.source == node_id and e.port == outcome
                )
            if execution:
                self._boundary("before_commit", run_id, node_id)
            # Review checks, the disposition pointer, and the receipt commit together.
            with finance.transaction(self) if is_finance else self.db:
                reviews.authorize_submitter(self, team, run.get("_submitter"))
                governance.require_active(self, team, run["release_id"])
                if execution:
                    assert epoch is not None
                    self._assert_invocation(
                        team,
                        run_id,
                        epoch,
                        invocation,
                        evaluation=evaluation,
                        observing=observing,
                    )
                    reviews.authorize_submitter(self, team, run.get("_submitter"))
                if is_finance:
                    finance.eligible(self, team, run)
                if operation and execution:
                    self._assert_approved(team, operation)
                if extension is not None:
                    for permission in extension.permissions:
                        reviews.authorize(self, team, run["_submitter"], permission)
                if node.kind == "publish" and execution:
                    child_calls.verify_releases(self, team, spec, actor=run.get("_submitter"))
                    for child_id in run.get("_children", {}).values():
                        child_calls.validate_completed(self, team, self.get("run", child_id, team))
                    for pinned in release["material"]["operations"].values():
                        self._assert_approved(team, Operation.model_validate(pinned))
                    if saved is not None:
                        saved = reviews.record(self, team, run["_review_id"])
                        reviews.live(self, team, run, saved)
                if is_finance and node.kind == "publish":
                    if (
                        saved is None
                        or saved["status"] != "approved"
                        or digest(values) != digest(reviews.approved_fields(self, team, run, saved))
                    ):
                        raise finance.run_error()
                    finance.record_disposition(self, team, run, saved)
                freshness.bind(self, team, operation, receipt, source_snapshot)
                finance.write(self, team, "receipt", receipt_id, receipt)
                finance.write(self, team, "run", run_id, run)
            if execution:
                self._boundary("after_commit", run_id, node_id)
            if logic_error is not None:
                raise Denied(logic_error["code"], "The logic evaluation stopped.")
            return outcome

    def _model_reply(
        self, operation: Operation, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        """Ask the configured adapter. Return a schema-valid draft or none, and what answered."""
        status, requested, served, output = "unavailable", "unknown", "none", None
        try:
            inputs = json.loads(encoded(values))
            if isinstance(self._model_adapter, AnswersFromExamples):
                # The pinned operation's own example goes with this one call.
                example = json.loads(encoded(operation.fixture_response))
                reply = self._model_adapter.answer(operation.id, inputs, example)
            else:
                reply = self._model_adapter.invoke(operation.id, inputs)
            names = (reply.requested_model, reply.served_model)
            if all(
                type(n) is str and 0 < len(n) <= 120 and n.isascii() and n.isprintable()
                for n in names
            ):
                requested, served = names
            if reply.status in ("candidate", "refused", "unavailable"):
                status, output = reply.status, reply.output
        except Exception:  # The adapter is a boundary: its failure is recorded, never raised.
            status, output = "unavailable", None
        draft = None
        if status == "candidate":
            try:
                draft = json.loads(encoded(dict(output or {})))
                check_payload(operation.outputs, draft)
            except (ValueError, TypeError, RecursionError):
                # A reply that fails the operation's output schema is treated as refused.
                status, draft = "refused", None
        return draft, {"status": status, "requested_model": requested, "served_model": served}

    def invoke(self, operation: Operation, values: dict[str, Any]) -> dict[str, Any]:
        """Run one operation outside a workflow: a model operation asks the adapter."""
        if is_model_call(operation.id, operation.connection):
            draft, evidence = self._model_reply(operation, values)
            if draft is None:
                raise _model_refusal(evidence["status"])
            return draft
        return self._fixture(operation, values)

    def _fixture(self, operation: Operation, values: dict[str, Any]) -> dict[str, Any]:
        """Answer a step that is not a model call from its trusted fixture."""
        if operation.id in finance.OPERATION_IDS:
            try:
                return finance.invoke(operation, values)
            except Denied as error:
                raise _FixtureRefusal(error.code, error.message, error.status) from None
        response: dict[str, Any] = json.loads(encoded(operation.fixture_response))
        if operation.connection == "synthetic-fixture" and operation.fixture_cases:
            key = comparison_key(values)
            case = next(
                (c for c in operation.fixture_cases if comparison_key(c.inputs) == key), None
            )
            if case is None:
                raise _FixtureRefusal(
                    "fixture_unavailable", "No approved synthetic case matches these inputs.", 409
                )
            if case.error:
                message = (
                    "The synthetic source is stale. No result was published."
                    if case.error == "stale_source"
                    else "This synthetic fixture is unavailable. No result was published."
                )
                raise _FixtureRefusal(case.error, message, 409)
            assert case.response is not None
            result: dict[str, Any] = json.loads(encoded(case.response))
            return result
        if operation.id == "case.lookup.v1":
            if values["case_id"] == "CASE-STALE":
                raise _FixtureRefusal(
                    "stale_source",
                    "The service case is 26 hours old; this workflow allows 24 hours. No result was published.",
                    409,
                )
            if values["case_id"] not in ("CASE-1042", "CASE-1043"):
                raise _FixtureRefusal(
                    "case_unavailable",
                    "Use CASE-1042, CASE-1043, or CASE-STALE in this synthetic demo.",
                    409,
                )
            response["case_id"] = values["case_id"]
            response["priority"] = "high" if values["case_id"] == "CASE-1042" else "normal"
        elif operation.id == "customer.lookup.v1" and values["customer_id"] != "CUST-208":
            raise _FixtureRefusal(
                "customer_unavailable",
                "This customer is not available in the synthetic fixture.",
                409,
            )
        return response

    def events(self, team: str, run_id: str, cursor: str | None, limit: int) -> EventPage:
        with self.lock:
            run = self.get("run", run_id, team)
            return event_page(self._event_key, run, team, run_id, cursor, limit)

    def view(self, team: str, run_id: str) -> dict[str, Any]:
        with self.lock:
            run = self.get("run", run_id, team)
            receipts = {
                receipt_id: self.receipt(team, run_id, receipt_id)
                for receipt_id in run["receipts"].values()
            }
            result = run["result"]
            verified = result is None
            if run["status"] == "completed":
                evidence = (
                    receipts.get(result.get("receipt_id")) if isinstance(result, dict) else None
                )
                verified = False
                if evidence and evidence["operation_id"] == "publish":
                    expected = {
                        "fields": evidence["payload"],
                        "origins": {
                            key: item["origin"] for key, item in evidence["lineage"].items()
                        },
                        "receipt_id": evidence["id"],
                        "review": "approved" if run.get("_review_id") else "pending",
                    }
                    verified = digest(result) == digest(expected)
            if not verified:
                raise Denied(
                    "evidence_integrity", "The saved result failed its evidence check.", 409
                )
            view = {
                k: v
                for k, v in run.items()
                if k not in ("team", "next_node") and not k.startswith("_")
            }
            view["steps"] = [
                {k: v for k, v in step.items() if k != "input_digest"} for step in run["steps"]
            ]
            if run.get("_review_id"):
                saved = reviews.record(self, team, run["_review_id"])
                reviews.binding(self, team, run, saved)
                view["approval"] = {
                    "review_id": saved["packet"]["id"],
                    "packet_digest": saved["packet_digest"],
                    "status": saved["status"],
                }
            if run.get("_execution"):
                execution = run["_execution"]
                view["execution"] = {
                    "mode": "durable",
                    "attempt": execution["attempt"],
                    "max_attempts": execution.get("max_attempts", 3),
                    "next_node": run["next_node"],
                    "events": execution["events"],
                    "step_attempts": execution["node_attempts"],
                }
            return view
