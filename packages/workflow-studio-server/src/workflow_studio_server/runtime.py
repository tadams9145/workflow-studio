"""Local trusted authoring and execution service. SQLite owns published versions and receipts."""

import json
import os
from _thread import RLock
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from threading import Event
from time import monotonic
from typing import Any, Literal, cast, overload
from uuid import uuid4

from workflow_studio_sdk.bundles import BundleContent, ConnectorPack, Scenario, WorkflowBundle
from workflow_studio_sdk.certified_types import (
    CertifiedType,
    TypeUnavailable,
    applicable,
    builtin,
    carried,
)
from workflow_studio_sdk.contracts import (
    FieldSpec,
    bound_schema,
    bound_value,
    check_value,
    comparison_key,
    fields_map,
    loads_document,
)
from workflow_studio_sdk.event_models import EventPage, EventType
from workflow_studio_sdk.logic_contract import logic_fields
from workflow_studio_sdk.models import AcceptedRequest, Evidence, UnacceptedRequest
from workflow_studio_sdk.origins import classify_origin
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_sdk.validation import review_annotation

from . import (
    __version__,
    authoring_surface,
    checkpoint_lifecycle,
    custom_logic,
    due_work,
    evidence,
    finance,
    freshness,
    governance,
    logic_engine,
    recording,
    review_deadlines,
    reviews,
    row_upgrade,
    scope_grants,
    type_packs,
    versions,
)
from . import dispatch as dispatch_state
from .api_limits import check_queue
from .audit_chain import AuditChain
from .broker import client as broker_client
from .broker.adapters import FixtureSource, FixtureState
from .broker.core import Broker
from .broker.table import shipped_table
from .contracts import Denied, Operation, Workflow, check_payload, digest, encoded
from .dispatch import UNKNOWN_OUTCOME
from .fixtures import operations, template
from .health import StoreHealth, worker_stopping
from .interfaces.limits import LIMITS, read_limits
from .model_adapter import ModelAdapter, ScriptedAdapter, is_model_call
from .profiles import Profile
from .row_auth import KeyRing, as_ring, cursor_key, environment_key
from .run_events import append_event, event_page
from .store import (
    CLAIMABLE_RUN_STATUSES,
    IDENTITY,
    PENDING_RUN_STATUSES,
    SQLiteStore,
    Store,
    StoreError,
    StoreInUse,
)
from .store.audit import AnchorStream
from .store.due import schedule, stamp
from .store.sqlite import transient_write_error
from .telemetry import Telemetry
from .validation import check_projection, validate

BUILTIN_OPERATION_IDS = frozenset(op.id for op in operations())


def now() -> str:
    return datetime.now(UTC).isoformat()


# A source read that fails later in a run holds the run as waiting for the source, tried again
# on a slowing interval for up to 24 hours, after which the request is closed (4.4). A hold does
# not use the run's worker attempts or its step attempts.
SOURCE_WAIT = timedelta(hours=24)
SOURCE_WAIT_CLOSED = "source_wait_expired"


def source_retry_after(retries: int) -> timedelta:
    """One minute, doubling with each retry, never more than an hour between tries."""
    return timedelta(seconds=min(60 * 2 ** min(retries, 6), 3600))


class SourceHold(Exception):
    """The worker holds the run until its source answers, and tries the read again later."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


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


# A different Studio runtime already owns the store.
DatabaseInUse = StoreInUse


class SynchronousRun:
    """Keep the original writer and last committed run through every graph callback.

    A synchronous run has no durable epoch. Its signed state includes the started step's
    invocation ID. Advance the expected digest only after this invocation's own commits.
    All checks and updates take place under the store lock.
    """

    def __init__(self, service: "WorkflowRuntime", team: str, run_id: str) -> None:
        self.service, self.team, self.run_id = service, team, run_id
        self.lease = service.store.lease
        self.client = service.broker_client
        self.stopping = service._writer_stopping
        self.generation = schedule(service.store).generation
        self.expected = digest(service.get("run", run_id, team))

    def require_writer(self) -> None:
        s = self.service
        s._require_local_writer()
        if (
            self.lease is not s.store.lease
            or self.client is not s.broker_client
            or self.stopping is not s._writer_stopping
        ):
            raise Denied("worker_fenced", "This writer no longer owns the run.", 409)

    def current(self, *, final: bool = False) -> dict[str, Any]:
        self.require_writer()
        s = self.service
        current = s.get("run", self.run_id, self.team)
        if final and current["status"] in ("blocked", "completed"):
            # Recovery or a successful publication already settled the run. Read only.
            return current
        if (
            current["status"] != "running"
            or self.generation != schedule(s.store).generation
            or digest(current) != self.expected
        ):
            raise Denied("worker_fenced", "This invocation no longer owns the step.", 409)
        return current

    def authorize(self) -> None:
        run = self.current()
        dispatch_state.authorize(self.service, self.team, run)
        release = self.service.release(self.team, run["release_id"])
        scope_grants.require_record(
            self.service, self.team, run["_submitter"], release, run["inputs"]
        )


class WorkflowRuntime:
    _private_case = False
    # Fixture identities and operations; token sign-in turns them off (06-SPECS 3.4).
    fixtures = True
    # The running profile, set by the hosted start from its configuration (06-SPECS 11).
    # Certification also counts a production process setting, so this default weakens nothing.
    profile: Profile = "development"

    def __init__(
        self,
        store: Store | Path,
        *,
        key_provider: Callable[[], bytes | KeyRing] | None = None,
        anchors: AnchorStream | None = None,
        model_adapter: ModelAdapter | None = None,
        broker_factory: Callable[[FixtureState], broker_client.BrokerLike] | None = None,
        _case_rehearsal: bool = False,
        fixtures: bool = True,
    ):
        """The Studio is handed its store. A path is shorthand for the SQLite store at
        that path. The key from ``key_provider``, or the environment, signs cursors and,
        for a path, the store's rows."""
        # A faulty shipped type pack stops the start before any file is opened or created.
        type_packs.validate()
        self._configure_runtime(model_adapter, _case_rehearsal, fixtures, broker_factory)
        try:
            ring = as_ring((key_provider or environment_key)())
        except BaseException:
            if not isinstance(store, Path):
                store.close()
            raise
        opened: Store = SQLiteStore(store, key=ring) if isinstance(store, Path) else store
        self.store = opened
        self.lock = cast(RLock, opened.lock)
        try:
            self._ring = ring
            self._store_id = opened.get(*IDENTITY)["id"]
            self._event_key = cursor_key(ring.keys[ring.current], self._store_id)
            self._prior_event_keys = tuple(
                cursor_key(key, self._store_id)
                for name, key in ring.keys.items()
                if name != ring.current
            )
            if anchors is None:
                # SQLite keeps a local journal beside its file; another store must be
                # handed, or configured with, an independent stream, or nothing starts.
                open_anchors = getattr(opened, "open_anchors", None)
                if open_anchors is None:
                    raise ValueError("Supply an independent audit anchor stream for this store.")
                anchors = open_anchors()
            self.audit_chain = AuditChain(self, anchors)
            try:
                opened.after_commit = self.audit_chain.notify
                self._initialize()
                self.audit_chain.flush()
            except BaseException:
                self.audit_chain.anchors.close()
                raise
        except BaseException:
            opened.close()
            raise

    def _configure_runtime(
        self,
        model_adapter: ModelAdapter | None,
        _case_rehearsal: bool,
        fixtures: bool = True,
        broker_factory: Callable[[FixtureState], broker_client.BrokerLike] | None = None,
    ) -> None:
        """The setup every runtime shares: the Studio's own and a case run's private one."""
        # Deployment configuration chooses the adapter here. Nothing in a workflow can. Only
        # the broker calls it; this Studio reaches the broker through its client (AR-24).
        # With the broker as a service, this Studio holds no model adapter at all (4.3).
        self.broker: broker_client.BrokerLike = (
            broker_factory(self._fixture_state)
            if broker_factory is not None
            else Broker(
                model=model_adapter or ScriptedAdapter(),
                table=shipped_table(workspace_operations=True),
                sources={"fixture": FixtureSource(self._fixture_state)},
                # The configured ceilings hold in-process as in the service (4.5, SE-13).
                limits=read_limits(os.environ, "broker"),
            )
        )
        # The three model limits, as configured (section 10), checked before a model call.
        self.broker_client = broker_client.BrokerClient(
            self, self.broker, limits=read_limits(os.environ, "broker_client")
        )
        # The wall clock for source holds; a test sets its own, so nothing sleeps.
        self.hold_clock: Callable[[], datetime] = lambda: datetime.now(UTC)
        self._local_run_lock = RLock()
        self._writer_stopping: Event | None = None
        self.telemetry = Telemetry()
        self._next_queue_sample = 0.0
        # Only disposable offline test workspaces can publish the draft they are rehearsing.
        self._case_rehearsal = _case_rehearsal
        # Token sign-in starts with no fixture identity, fixture operation or template draft
        # (06-SPECS 3.4). Local and header sign-in keep them, as before.
        self.fixtures = fixtures
        self.source_provider: Callable[[str, Operation], dict[str, Any]] | None = None
        self.review_policy = freshness.Policy()
        self._checkpoint_flushes: set[tuple[str, str]] = set()
        self._checkpoint_cursor: str | None = None
        self._checkpoint_upgrade_pending = False
        self.closed = False
        # Metadata-only telemetry (lane 7F); the hosted app replaces it when it is on.
        self.telemetry = Telemetry()
        self._next_queue_sample = 0.0

    @property
    def _model_adapter(self) -> ModelAdapter:
        """The in-process broker's model adapter: a test seam that the principle tests use.

        With the broker as a service this Studio holds no adapter, and there is none to give.
        """
        if not isinstance(self.broker, Broker):
            raise AttributeError("_model_adapter")
        return self.broker.model

    def _initialize(self) -> None:
        if not self.store.lease.held:
            # A standby writes nothing. The writer seeds, verifies and recovers; a standby
            # that takes the lease recovers through ``recover_worker``.
            return
        if self.fixtures:
            from . import demo_identities

            demo_identities.verify_workspace_principals(self)
        self.audit_chain.bootstrap()
        self.audit_chain.tick()
        shapes = getattr(self.store, "shapes", None)
        if shapes is not None:
            row_upgrade.rewrite(self, shapes)
        self.audit_chain.resign()
        for team in ("lab", "other") if self.fixtures else ():
            if self.audit_chain.status(team) != "ok":
                continue
            demo_identities.seed_workspace_principals(self, team)
            finance.provision(self, team)
            for op in operations():
                if self.get("operation", op.id, team, required=False) is None:
                    governance.seed_operation(self, team, op)
            with self.store.write():
                for op in operations():
                    freshness.seed(self, team, op)
            if self.get("draft", "service-brief", team, required=False) is None:
                self.save(team, template(), 0)
        self.recover_worker()

    @property
    def work_wake(self) -> Event:
        return schedule(self.store).wake

    def recover_worker(self) -> None:
        with self.lock:
            if worker_stopping() or self.closed or not self.store.lease.held:
                return
            schedule(self.store).recover()
            self._recover_runs()
            self.telemetry._emit("generic_recovery", count=1)
            self._checkpoint_upgrade_pending = True
            checkpoint_lifecycle.drain(self)

    def _recover_runs(self) -> None:
        # Only new durable submissions have enough metadata to recover safely.
        for run_id, team in self.store.queued_everywhere(("running",)):
            run = self._verified_run(team, run_id)
            if run is None or self.audit_chain.status(team) != "ok":
                continue
            if run["status"] == "running":
                self._recover_run(team, run_id, run)

    def _recover_run(self, team: str, run_id: str, run: dict[str, Any]) -> None:
        """The same classification on writer takeover and after an interrupted worker."""
        execution = run.get("_execution")
        if not execution:
            self.block(
                team,
                run_id,
                "process_interrupted",
                "This legacy run cannot resume. Inspect its receipts and start a new run.",
            )
            return
        try:
            checkpoint_lifecycle.require_compatible(execution)
            if execution["phase"] == "dispatching" or execution.get("dispatch"):
                if execution["version"] == 1 and "dispatch" not in execution:
                    # Upgrade a verified legacy intent and account for any unknown spend
                    # together. A crash cannot leave a partial migration or charge twice.
                    with self.store.write():
                        dispatch_state.upgrade(self, team, run)
                        self.put("run", run_id, team, run)
                dispatch_state.reconcile(self, team, run)
                execution["phase"] = "ready"
            elif execution["phase"] == "evaluating":
                self._verify_pure_checkpoint(team, run)
                execution["resume_evaluation"] = execution.pop("evaluation")
                execution["phase"] = "ready"
            elif execution["phase"] != "ready":
                raise dispatch_state.invalid()
        except Denied as error:
            self.block(team, run_id, error.code, error.message)
            return
        except (KeyError, ValueError, StopIteration, TypeError, IndexError):
            self.block(
                team, run_id, "checkpoint_integrity", "The interrupted step failed verification."
            )
            return
        if execution["attempt"] >= execution.get("max_attempts", 3):
            self.block(
                team,
                run_id,
                "recovery_limit",
                "The recovery limit was reached. Inspect the retained evidence.",
            )
            return
        run["status"] = "recovering"
        execution["epoch"] += 1
        self._event(run, "recovery_queued")
        self.put("run", run_id, team, run)

    def close(self) -> None:
        if self.closed:
            return
        if not getattr(self.store, "closed", False):
            self.audit_chain.flush()
        with self.lock:
            if self.closed:
                return
            self.closed = True
            try:
                self.audit_chain.anchors.close()
            finally:
                self.store.close()

    def store_health(self) -> StoreHealth:
        # Open stores support this build. A lightweight read proves the store still answers.
        if not self.lock.acquire(timeout=0.25):
            return StoreHealth(None, False, None)
        try:
            if self.closed:
                return StoreHealth(None, False, False)
            self.store.get(*IDENTITY)
            return StoreHealth(self.store.schema_number(), True, self.store.lease.held)
        except Exception:
            return StoreHealth(None, False, None)
        finally:
            self.lock.release()

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[True] = True
    ) -> dict[str, Any]: ...

    @overload
    def get(
        self, kind: str, key: str, team: str, required: Literal[False]
    ) -> dict[str, Any] | None: ...

    def get(self, kind: str, key: str, team: str, required: bool = True) -> dict[str, Any] | None:
        if required:
            return self.store.get(kind, key, team)
        return self.store.get(kind, key, team, required=False)

    def put(self, kind: str, key: str, team: str, body: Any) -> None:
        recording.put(self, kind, key, team, body)

    def keys(self, kind: str, team: str, limit: int = 100) -> list[str]:
        """Newest first, without reading or verifying the records."""
        return self.store.keys(kind, team, limit)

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

    def _pending_run_keys(
        self, team: str | None = None, *, queued_only: bool = False
    ) -> list[tuple[str, str]]:
        # The queue's capacity counts runs still waiting for the worker; recovery and the
        # worker's own scan also take the runs in progress. Status here is a scheduling
        # hint: the whole row is verified before anyone acts on it.
        statuses = ("queued", "recovering") if queued_only else PENDING_RUN_STATUSES
        if team is None:
            return list(self.store.queued_everywhere(statuses))
        return [(run_id, team) for run_id in self.store.queued(team, statuses)]

    def _pending_runs(self) -> Iterator[tuple[str, str, dict[str, Any]]]:
        for run_id, owner in self._pending_run_keys():
            run = self._verified_run(owner, run_id)
            if run is not None:
                yield run_id, owner, run

    def _sample_queue(self) -> None:
        now = monotonic()
        if not self.telemetry.enabled or now < self._next_queue_sample:
            return
        self._next_queue_sample = now + 5
        try:
            due_work.sample_queue(self)
        except Exception:
            return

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
        with self.store.write():
            yield

    def register(
        self, team: str, op: Operation, *, actor: str = "author", shipped: bool = False
    ) -> dict[str, Any]:
        """Register an operation as a draft. `shipped` admits a built-in one from a pack."""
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
            if op.id in BUILTIN_OPERATION_IDS and not shipped:
                raise Denied("reserved_operation", "Built-in operation IDs cannot be registered.")
            with self.joined():
                reviews.authorize(self, team, actor, "author")
                return governance.registration(
                    self, team, op.model_dump(), actor, actor_kind="system" if shipped else "person"
                )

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
            governance.approve_operation(self, team, actor, operation_id, record, owner)
            return record

    def activate(
        self, team: str, release_id: str, *, actor: str, profile: Profile = "development"
    ) -> dict[str, Any]:
        self._require_offered(team, release_id, actor, "activate")
        return governance.transition(self, team, release_id, actor, "activate", profile=profile)

    def quarantine(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        # Suspending a version is always possible, even once its type is withdrawn.
        return governance.transition(self, team, release_id, actor, "quarantine")

    def restore(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        self._require_offered(team, release_id, actor, "manage_releases")
        return governance.transition(self, team, release_id, actor, "restore")

    def decline(self, team: str, release_id: str, *, actor: str, reason: str) -> dict[str, Any]:
        return governance.transition(self, team, release_id, actor, "decline", reason=reason)

    def retire(self, team: str, release_id: str, *, actor: str) -> dict[str, Any]:
        return governance.transition(self, team, release_id, actor, "retire")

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
            with self.store.write():
                reviews.authorize(self, team, actor, "author")
                for op in pack.operations:
                    governance.registration(self, team, op.model_dump(), actor)
            return {
                "id": pack.id,
                "version": pack.version,
                "operations": [op.id for op in pack.operations],
                "status": "draft",
            }

    def _insert(self, kind: str, key: str, team: str, body: Any) -> None:
        with self.store.write() as tx:
            if kind == "run" and body.get("_execution"):
                execution = body["_execution"]
                execution["checkpoint"] = checkpoint_lifecycle.admission(execution["version"])
            tx.insert(kind, key, team, body)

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
            if logic and (data.get("format"), data.get("version")) != ("workflow-studio.bundle", 2):
                raise ValueError("Logic import requires bundle schema 2.")
            if data.get("format") == "workflow-studio.bundle":
                bundle = WorkflowBundle.load(document)
                spec, ops, tests, cases = (
                    bundle.content.workflow,
                    bundle.content.operations,
                    bundle.content.tests,
                    bundle.content.cases,
                )
            else:
                spec, ops, tests, cases = Workflow.model_validate(data), [], [], None
            if logic != (spec.schema_version == 4):
                raise ValueError("Use the matching workflow import route.")
            if data.get("format") == "workflow-studio.bundle":
                kind = bundle.content.certified_type
                if kind is not None and type_packs.pinned(kind.pin()) is None:
                    # A carried definition must be one this Studio offers.
                    raise _type_unavailable()
            if logic:
                reviews.authorize(self, team, actor, "author")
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
            **({"cases": [case.model_dump() for case in cases]} if cases is not None else {}),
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
        surface: authoring_surface.Surface = "python",
    ) -> dict[str, Any]:
        from . import type_cases

        with self.lock:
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
            record: dict[str, Any] = {
                "spec": spec.model_dump(),
                "revision": 1,
                "saved_at": now(),
                "authoring_surface": surface,
            }
            new_definitions = custom_logic.prepare_import(self, team, actor, spec) if logic else []
            with self.store.write():
                for kind, key, definition in new_definitions:
                    self._insert(kind, key, team, definition)
                for op in new:
                    governance.registration(self, team, op.model_dump(), actor)
                governance.author(self, team, spec.id, actor, record["revision"])
                self._insert("draft", spec.id, team, record)
                self._insert("suite", spec.id, team, {"tests": preview["tests"]})
                if "cases" in preview:
                    from . import type_cases

                    pack = self.draft_pack(spec)
                    if pack is None:
                        raise _type_unavailable()
                    type_cases.initialize(
                        self,
                        team,
                        spec.id,
                        pack,
                        [type_packs.ExampleCase.model_validate(case) for case in preview["cases"]],
                    )
            return record

    def export_bundle(
        self, team: str, workflow_id: str, *, actor: str = "author", include_cases: bool = True
    ) -> WorkflowBundle:
        from . import type_cases

        with self.lock:
            draft = self.get("draft", workflow_id, team)
            spec = Workflow.model_validate(draft["spec"])
            custom_logic.workflow_access(self, team, actor, spec)
            ops = [
                Operation.model_validate(self.get("operation", key, team)["operation"])
                for key in sorted({n.operation for n in spec.nodes if n.operation})
            ]
            suite = self.get("suite", workflow_id, team, required=False)
            tests = [Scenario.model_validate(t) for t in suite["tests"]] if suite else []
            pack = self.draft_pack(spec)
            # A pinned workflow travels with its type's definition; any other carries none.
            kind = pack.descriptor if pack and spec.certified_type else None
            from . import type_cases

            cases = (
                type_cases.bundle_cases(self, team, actor, workflow_id, draft["revision"], pack)
                if include_cases and pack and not self._case_rehearsal
                else None
            )
            try:
                if spec.schema_version == 4:
                    content = BundleContent(
                        workflow=spec, operations=ops, tests=tests, certified_type=kind, cases=cases
                    )
                    envelope = {
                        "format": "workflow-studio.bundle",
                        "version": 2,
                        "content": content.model_dump(mode="json"),
                        "digest": digest(content),
                    }
                    custom_logic.require_size(envelope, 8 * 1024 * 1024)
                    return WorkflowBundle.model_validate(envelope)
                return WorkflowBundle.build(spec, ops, tests, certified_type=kind, cases=cases)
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
        surface: authoring_surface.Surface = "python",
    ) -> dict[str, Any]:
        with self.lock:
            reviews.authorize(self, team, actor, "author")
            # Continuity of the workflow ID's type comes before the right to author it, so
            # every caller who drops or swaps a type gets the same answer.
            self._keep_type(team, spec)
            self._authorize_type(team, actor, spec)
            if spec.schema_version == 4:
                custom_logic.workflow_access(self, team, actor, spec)
                custom_logic.require_size(
                    {"spec": spec.model_dump(), "revision": revision}, 8 * 1024 * 1024 - 256
                )
            old = self.get("draft", spec.id, team, required=False)
            if old and old["spec"].get("schema_version") == 4:
                existing = Workflow.model_validate(old["spec"])
                custom_logic.workflow_access(self, team, actor, existing)
            if revision != (old["revision"] if old else 0):
                raise Denied(
                    "draft_conflict",
                    "This draft changed in another window. Reload it before saving.",
                    409,
                )
            if old:
                authoring_surface.require(old, surface)
            record: dict[str, Any] = {
                "spec": spec.model_dump(),
                "authoring_surface": surface,
                "revision": revision + 1,
                "saved_at": now(),
            }
            with self.store.write():
                finance.write(self, team, "draft", spec.id, record)
                governance.author(self, team, spec.id, actor, record["revision"])
            return record

    def publish(
        self,
        team: str,
        workflow_id: str,
        revision: int,
        *,
        actor: str = "author",
        surface: authoring_surface.Surface = "python",
    ) -> dict[str, Any]:
        from . import type_cases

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
            pack = self.draft_pack(spec)
            self._type_authorize(team, actor, spec, pack, "publish")
            authoring_surface.require(draft, surface)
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
                    if not self._private_case:
                        # Publishing already qualified the cases under the publish right.
                        self.export_bundle(team, workflow_id, actor=actor, include_cases=False)
                        custom_logic.require_size(contract.manifest(__version__), 256 * 1024)
                        for language in ("python", "typescript"):
                            custom_logic.integration_project(contract, language)
                except ValueError:
                    raise Denied(
                        "invalid_release", "Check the frozen release and bundle material."
                    ) from None
            with self.store.write():
                reviews.authorize(self, team, actor, "publish")
                self._authorize_type(team, actor, spec)
                for op in pinned.values():
                    self._assert_approved(team, Operation.model_validate(op))
                governance.publication(self, team, record, actor, revision)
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

    def offered_types(self) -> tuple[CertifiedType, ...]:
        """The certified types this Studio offers now, which a draft is held to."""
        return tuple(pack.descriptor for pack in type_packs.packs())

    def draft_pack(self, spec: Workflow) -> type_packs.TypePack | None:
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
        reserving = self._reserving_types()
        if document is None:
            return reserving
        own = _carried_type(encoded(document))
        return (own, *(kind for kind in reserving if kind.id != own.id))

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
            return type_packs.for_frozen(kind)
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
        points, keyed on their IDs. Disposable rehearsals use their own actors and do not carry the workspace's
        domain grants.
        """
        if not self._case_rehearsal and pack is not None and not finance.protected(spec):
            pack.authorize(self, team, actor, right)

    def type_read_check(
        self, team: str, actor: str, release: Mapping[str, Any], *, run_id: str | None = None
    ) -> None:
        """Apply a certified type's own rule for reading a release, its runs and its reviews.

        Skipped for workflows the Finance checks cover, as every other type hook is. A
        release whose type is no longer offered is still read from the definition it
        carries. A record-level policy always needs its exact resolver before showing a run.
        """
        if run_id is not None:
            scope_grants.require_run(self, team, actor, release, run_id)
        kind = self.release_type(release)
        if kind is None:
            return
        spec = Workflow.model_validate(release["material"]["spec"])
        try:
            pack = type_packs.for_frozen(kind)
        except KeyError:
            if any(p.descriptor.id == kind.id for p in type_packs.packs()):
                raise _type_unavailable() from None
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
        material = release.get("material")
        if (
            not isinstance(material, dict)
            or material.get("team") != team
            or release.get("id") != release_id
            or not isinstance(release.get("workflow_id"), str)
            or not isinstance(material.get("operations"), dict)
            or not isinstance(material.get("spec"), dict)
            or digest(material) != release.get("digest")
        ):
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
        return digest(["workflow-studio.request.v1", actor, key])

    def request_status(
        self, team: str, actor: str, key: str, *, give_up: bool = False
    ) -> AcceptedRequest | UnacceptedRequest:
        with self.lock:
            reviews.authorize(self, team, actor, "read")
            if give_up:
                reviews.authorize(self, team, actor, "submit")
            scoped_key = self.request_key(actor, key)
            prior = self.get("request", scoped_key, team, required=False)
            if prior is None:
                if self.get("abandoned_request", scoped_key, team, required=False) is not None:
                    return UnacceptedRequest(state="abandoned")
                if give_up:
                    with self.store.write():
                        self._insert("abandoned_request", scoped_key, team, {"actor": actor})
                    return UnacceptedRequest(state="abandoned")
                return UnacceptedRequest(state="unrecorded")

            if (
                prior.get("actor") == actor
                and self.get("run", prior.get("run_id", ""), team, required=False) is None
            ):
                # The same answer as a replay: retained on signed proof, otherwise a fault.
                from .content_access import settled_request

                raise settled_request(self, team, prior["run_id"])
            try:
                run_id = prior["run_id"]
                run = self.get("run", run_id, team)
                if (
                    prior["actor"] != actor
                    or run["_submitter"] != actor
                    or run.get("_parent") is not None
                    or prior["digest"]
                    != digest({"release": run["release_id"], "inputs": run["inputs"]})
                ):
                    raise ValueError("Invalid request binding")
                status = AcceptedRequest(run_id=run_id, status=run["status"])
            except (KeyError, ValueError, TypeError):
                raise Denied(
                    "request_integrity", "The saved request failed its integrity check.", 409
                ) from None
            if run.get("_finance"):
                finance.authorize(self, team, actor, "read", finance.bound(run)["division"])
            else:
                self.type_read_check(
                    team, actor, self.release(team, run["release_id"]), run_id=run_id
                )
            return status

    def _replay(
        self,
        team: str,
        release_id: str,
        inputs: dict[str, Any],
        key: str,
        *,
        durable: bool,
        actor: str,
    ) -> dict[str, Any] | None:
        """Return the saved run for an exact, authorized retry; None for an unused key.

        Raises for any other use of a known key. The release must still verify, but its
        version need not be active: an accepted request keeps its run.
        """
        scoped_key = self.request_key(actor, key)
        if self.get("abandoned_request", scoped_key, team, required=False) is not None:
            raise Denied("request_abandoned", "This request key was given up. Use a new key.", 409)
        owner = self.get(
            "request_owner", digest(["workflow-studio.request.owner.v1", key]), team, required=False
        )
        if owner is not None and owner["actor"] != actor:
            raise Denied("idempotency_conflict", "Use a new request key for this caller.", 409)
        prior = self.get("request", scoped_key, team, required=False)
        if not prior:
            if owner is not None:
                raise Denied(
                    "request_integrity", "The saved request failed its integrity check.", 409
                )
            return None
        if prior.get("actor") != actor:
            raise Denied("request_integrity", "The request owner failed verification.", 409)
        if self.get("run", prior["run_id"], team, required=False) is None:
            # Retained on signed proof, otherwise a fault; a new run is never made.
            from .content_access import settled_request

            raise settled_request(self, team, prior["run_id"])
        original = self.view(team, prior["run_id"])
        raw = self.get("run", prior["run_id"], team)
        if raw.get("_parent") is not None:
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
        scope_grants.require_record(self, team, actor, release, raw["inputs"])
        protected = finance.protected(Workflow.model_validate(release["material"]["spec"]))
        if (protected or raw.get("_finance")) and (
            finance.verify_release(self, team, release) != finance.bound(raw)["pin"]
        ):
            # `bound` refuses a Finance run that has lost its binding.
            raise finance.release_error()
        return original

    queue_capacity = LIMITS["queued_runs"].default

    def check_admission_capacity(self, *, durable: bool, internal: bool = False) -> None:
        """Check a new run under the admission lock, after exact replay has been ruled out."""
        from .pricing_v2 import scheduling

        if durable:
            check_queue(
                len(self._pending_run_keys(queued_only=True)) + scheduling.queued(self),
                self.queue_capacity,
            )
        if not internal and not self._case_rehearsal:
            scheduling.charge(self, check_only=True)

    def _admit(
        self,
        team: str,
        release_id: str,
        inputs: dict[str, Any],
        key: str,
        *,
        durable: bool = False,
        actor: str = "author",
    ) -> dict[str, Any]:
        with self.lock:
            reviews.authorize_submitter(self, team, actor)
            request_hash = digest({"release": release_id, "inputs": inputs})
            scoped_key = self.request_key(actor, key)
            key_digest = digest(["workflow-studio.request.owner.v1", key])
            try:
                replay = self._replay(team, release_id, inputs, key, durable=durable, actor=actor)
            except Denied:
                # Only an exact retry may learn anything about a key while the version is
                # inactive; every other request is refused as inactive before its conflict.
                governance.require_active(self, team, release_id)
                raise
            if replay is not None:
                return replay
            governance.require_active(self, team, release_id)
            prepared = self.get("type_request", scoped_key, team, required=False)
            if prepared is not None:
                if prepared.get("run_id") is not None or "inputs" not in prepared:
                    raise Denied(
                        "request_integrity", "The saved request failed its integrity check.", 409
                    )
                if prepared.get("release_id") != release_id or comparison_key(
                    prepared["inputs"]
                ) != comparison_key(inputs):
                    raise Denied(
                        "idempotency_conflict", "Use a new request key for changed inputs.", 409
                    )
            release = self.release(team, release_id)
            spec = Workflow.model_validate(release["material"]["spec"])
            # Pricing review version 2 takes requests only by source request ID through its own
            # admission (lane 9B), never through this shared entry. An exact retry above still
            # replays; anything new is refused here, before a run, queue item or result exists.
            pinned = spec.certified_type
            if pinned is not None and pinned.id == "pricing-review" and pinned.version in (2, 3):
                raise Denied(
                    "pricing_v2_admission_only",
                    "Send a version 2 pricing review request by its source request ID.",
                    409,
                )
            is_finance = finance.protected(spec)
            needs_review = any(n.kind == "review" for n in spec.nodes)
            reviews.authorize_submitter(self, team, actor)
            self._type_authorize(team, actor, spec, self.release_pack(release), "submit")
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
            claim = scope_grants.require_record(self, team, actor, release, inputs, new=True)
            self.check_admission_capacity(durable=durable)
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
            if durable:
                run["_execution"] = {
                    "version": checkpoint_lifecycle.EXECUTOR,
                    "epoch": 0,
                    "attempt": 0,
                    "phase": "ready",
                    "node_attempts": {},
                    "events": [],
                }
                if needs_review:
                    run["_execution"]["max_attempts"] = 6
            from .pricing_v2 import scheduling

            with self.store.write() as tx:
                if not self._case_rehearsal:
                    scheduling.charge(self)
                if is_finance:
                    finance.bind_admission(self, team, actor, release, run)
                if claim is not None:
                    self._insert(scope_grants.CLAIM, claim, team, {"run_id": run_id})
                self._event(run, "submitted")
                # A queued run wakes the writer on the outermost store commit.
                # A typed request can still roll back after this block returns.
                self._insert("run", run_id, team, run)
                self._insert(
                    "request",
                    scoped_key,
                    team,
                    {"digest": request_hash, "run_id": run_id, "actor": actor},
                )
                self._insert("request_owner", key_digest, team, {"actor": actor})
                if prepared is not None:
                    tx.put("type_request", scoped_key, team, {**prepared, "run_id": run_id})
            return self.view(team, run_id)

    def submit(
        self, team: str, release_id: str, inputs: dict[str, Any], key: str, *, actor: str = "author"
    ) -> dict[str, Any]:
        """Durably admit without executing. Same request key always names the same run."""
        return self._admit(team, release_id, inputs, key, durable=True, actor=actor)

    def _require_local_writer(self) -> None:
        if (
            self.closed
            or worker_stopping()
            or (self._writer_stopping is not None and self._writer_stopping.is_set())
            or not self.store.lease.held
        ):
            raise Denied("worker_fenced", "This writer no longer owns the run.", 409)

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

        with self._local_run_lock:
            with self.lock:
                self._require_local_writer()
                admitted = self._admit(team, release_id, inputs, key, actor=actor)
                run_id = admitted["id"]
                if admitted["status"] != "running" or admitted.get("execution"):
                    return admitted
                spec = Workflow.model_validate(self.release(team, release_id)["material"]["spec"])
                local = SynchronousRun(self, team, run_id)
            try:
                execute(self, team, run_id, spec, local)
            except Denied as error:
                code, message = error.code, error.message
            except Exception:
                code = "execution_unavailable"
                message = "The local run stopped safely. Inspect its last committed step."
            else:
                code = "execution_incomplete"
                message = "The run did not reach a saved result. Inspect its last committed step."
            with self.lock:
                if local.current(final=True)["status"] == "running":
                    with self.store.write():
                        self.block(team, run_id, code, message)
                        local.require_writer()
                return self.view(team, run_id)

    clock = staticmethod(now)

    def _event(self, run: dict[str, Any], code: EventType) -> None:
        timestamp = self.clock() if run.get("_finance") else now()
        if code in (
            "submitted",
            "worker_started",
            "recovery_queued",
            "review_decided",
        ) or (code == "retry_scheduled" and run["status"] != "running"):
            run["_state_since"] = self.clock()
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
        if worker_stopping() or self.closed or not self.store.lease.held:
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

    def _block_worker(
        self,
        team: str,
        run_id: str,
        epoch: int,
        code: str,
        message: str,
        *,
        write_rejected: bool = False,
    ) -> None:
        with self.lock:
            if worker_stopping() or self.closed:
                return
            current = self._verified_run(team, run_id)
            if current is None or current.get("_execution", {}).get("epoch") != epoch:
                return
            if current["status"] != "running" or not self.store.lease.held:
                return
            execution = current["_execution"]
            if code == "execution_unavailable":
                # Do not requeue a rejected decision transaction. A recorded decision
                # receipt may, however, be ahead of the head after a worker interruption.
                review = (
                    self.get("review", current["_review_id"], team, required=False)
                    if current.get("_review_id") and execution["phase"] == "ready"
                    else None
                )
                if write_rejected and execution["phase"] == "dispatching":
                    # A rejected write stays held. After a temporary rollback the signed
                    # run and its attempt ledger decide whether another try is safe.
                    code, message = "outcome_unknown", UNKNOWN_OUTCOME
                elif (
                    execution["phase"] == "dispatching"
                    or execution.get("dispatch")
                    or execution.get("last_dispatch_epoch") == epoch
                    or (review and review["packet"]["node_id"] in current["receipts"])
                ):
                    self._recover_run(team, run_id, current)
                    return
            self.block(team, run_id, code, message)

    def _claim(self) -> tuple[str, str, dict[str, Any]] | None:
        """The index skips future retries. Verify each signed candidate inside the claim."""
        # Release early claims at transaction end, keeping only the two index
        # positions across full batches. A completed pass revisits those keys.
        rejected: list[tuple[str, str]] = []
        index = schedule(self.store)
        try:
            for _ in range(due_work.BATCH_SIZE):
                moment = self.hold_clock()
                try:
                    claim = self.store.claim_next("studio", stamp(moment))
                except Denied as error:
                    if error.code != "integrity_failed":
                        raise
                    continue
                if claim is None:
                    return None
                run = dict(claim.body)
                if (
                    run.get("status") not in CLAIMABLE_RUN_STATUSES
                    or not self._source_due(run, moment)
                    or (
                        run.get("not_before") and datetime.fromisoformat(run["not_before"]) > moment
                    )
                ):
                    rejected.append((claim.run_id, claim.team))
                    index.rejected_hint()
                    continue
                index.reset_claim_page()
                return claim.run_id, claim.team, run
            index.more_claims = True
            return None
        finally:
            for key, owner in rejected:
                index.released(key, owner)

    def work_next(self) -> bool:
        """One foreground owner claims one durable run; no public dispatch endpoint."""
        from .graph import execute_durable

        with due_work.poll(self) as timing:
            with timing.locked(self.lock):
                if worker_stopping() or self.closed or not self.store.lease.held:
                    return False
                generation = schedule(self.store).generation
                expired = due_work.deadlines(self)
                expired = checkpoint_lifecycle.drain(self) or expired
                self._sample_queue()
            refreshed = versions.reread_stale(self, timing=timing)
            with timing.locked(self.lock):
                if (
                    worker_stopping()
                    or self.closed
                    or not self.store.lease.held
                    or schedule(self.store).generation != generation
                ):
                    return False
                # The claim and the run's change to running (or blocked) commit together, so a
                # stop between them leaves the run queued and claimable again.
                with self.store.write():
                    chosen = self._claim()
                    if chosen is None:
                        return expired or refreshed or schedule(self.store).more_claims
                    run_id, team, run = chosen
                    if self._expire_source_wait(team, run, self.hold_clock()):
                        return True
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
                        checkpoint_lifecycle.finish(self, team, run_id, execution["epoch"])
                        return True
                    execution["epoch"] += 1
                    execution["attempt"] += 1
                    epoch = execution["epoch"]
                    run["status"] = "running"
                    self._event(run, "worker_started")
                    self.put("run", run_id, team, run)
        try:
            self._boundary("claimed", run_id)
            checkpoint_lifecycle.require_compatible(execution)
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            versions.require_runnable(self, team, run["release_id"])
            release = self.release(team, run["release_id"])
            if release["digest"] != run["release_digest"]:
                raise Denied(
                    "release_integrity", "The run's published version failed verification.", 409
                )
            scope_grants.require_record(self, team, run["_submitter"], release, run["inputs"])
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
            self._type_authorize(
                team, run["_submitter"], spec, self.release_pack(release), "submit"
            )
            if execution.get("dispatch"):
                dispatch_state.reconcile(self, team, run)
            with self.lock:
                versions.prepare_fixtures(
                    self, team, run, self.review_policy.evidence_max_age_seconds
                )
            with checkpoint_lifecycle.flushing(self, team, run_id):
                interrupted = execute_durable(self, team, run_id, spec, epoch)
                self._boundary("checkpoint_flush_complete", run_id)
            with self.lock:
                current = self.assert_worker(team, run_id, epoch)
                if interrupted:
                    saved = reviews.record(self, team, current["_review_id"])
                    if saved["status"] != "pending":
                        raise Denied(
                            "review_integrity", "The paused decision state is inconsistent.", 409
                        )
                    current["status"] = "awaiting_review"
                    review_deadlines.schedule_refresh(self, team, current, saved["packet"])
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
        except SourceHold:
            self._requeue_held(team, run_id, epoch)
        except RetryableFixtureError:
            self._block_worker(
                team, run_id, epoch, "retry_limit", "This step reached its three-attempt limit."
            )
        except Denied as error:
            self._block_worker(team, run_id, epoch, error.code, error.message)
        except Exception as error:
            self._block_worker(
                team,
                run_id,
                epoch,
                "execution_unavailable",
                "The local execution failed. Inspect the retained evidence before starting another run.",
                write_rejected=isinstance(error, StoreError) and not transient_write_error(error),
            )
        checkpoint_lifecycle.finish(self, team, run_id, epoch)
        return True

    def step_inputs(self, team: str, run: Mapping[str, Any], node_id: str) -> dict[str, Any]:
        """The values a step was given, rebuilt from the run's inputs and its receipts. Its
        receipt's request digest says whether they are the same values."""
        release = self.release(team, run["release_id"])
        spec = Workflow.model_validate(release["material"]["spec"])
        node = next(n for n in spec.nodes if n.id == node_id)
        values: dict[str, Any] = {}
        for field, binding in node.bindings.items():
            source = (
                run["inputs"]
                if binding.source == "input"
                else self.receipt(team, run["id"], run["receipts"][binding.source])["payload"]
            )
            exists, value = bound_value(source, binding)
            if exists:
                values[field] = value
        return values

    @staticmethod
    def _read_before(run: dict[str, Any], spec: Workflow, release: Mapping[str, Any]) -> bool:
        """Whether a source read of this run has already answered. The first read admits the
        request; until lane 9B's admission reads by source request ID, it stands in for it."""
        operations = release["material"]["operations"]
        nodes = {n.id: n for n in spec.nodes}
        for step in run["steps"]:
            node = nodes.get(step["node_id"])
            if step["status"] != "completed" or node is None or node.kind != "operation":
                continue
            frozen = operations.get(node.operation or "")
            if frozen and not is_model_call(node.operation, frozen["connection"]):
                return True
        return False

    def _hold_step(
        self, team: str, run_id: str, epoch: int, invocation: str, node_id: str, code: str
    ) -> None:
        """Record why the run waits, and when the read is next tried. Its step attempt and the
        started step are given back: waiting for a source is not a failed attempt."""
        current = self._assert_invocation(team, run_id, epoch, invocation)
        execution = current["_execution"]
        execution["phase"] = "ready"
        execution.pop("dispatch", None)
        attempts = execution["node_attempts"].get(node_id, 1) - 1
        if attempts > 0:
            execution["node_attempts"][node_id] = attempts
        else:
            execution["node_attempts"].pop(node_id, None)
        steps = current["steps"]
        if steps and steps[-1].get("invocation_id") == invocation:
            steps.pop()
        moment = self.hold_clock()
        held = current.get("_source_hold")
        if not held or held.get("node_id") != node_id:
            held = {"node_id": node_id, "since": moment.isoformat(), "retries": 0}
        held.update(code=code, next_at=(moment + source_retry_after(held["retries"])).isoformat())
        held["retries"] += 1
        current["_source_hold"] = held
        self.put("run", run_id, team, current)

    def _requeue_held(self, team: str, run_id: str, epoch: int) -> None:
        with self.lock:
            current = self.assert_worker(team, run_id, epoch)
            execution = current["_execution"]
            execution["epoch"] += 1
            # The claim that met the hold does not count against the run's worker attempts.
            execution["attempt"] = max(0, execution["attempt"] - 1)
            current["status"] = "recovering" if execution["attempt"] else "queued"
            self._event(current, "retry_scheduled")
            self.put("run", run_id, team, current)

    @staticmethod
    def _source_due(run: Mapping[str, Any], moment: datetime) -> bool:
        held = run.get("_source_hold")
        return not held or datetime.fromisoformat(held["next_at"]) <= moment

    def check_source_deadline(self, run: Mapping[str, Any]) -> None:
        held = run.get("_source_hold")
        if held and self.hold_clock() - datetime.fromisoformat(held["since"]) >= SOURCE_WAIT:
            raise Denied(SOURCE_WAIT_CLOSED, "The source did not answer within 24 hours.", 409)

    def _close_source_waits(self) -> bool:
        """Close each request whose source has not answered within 24 hours, and say why."""
        moment = self.hold_clock()
        closed = False
        for run_id, team in schedule(self.store).holds(moment - SOURCE_WAIT, due_work.BATCH_SIZE):
            run = self._verified_run(team, run_id)
            if run is not None and self._expire_source_wait(team, run, moment):
                closed = True
        return closed

    def _expire_source_wait(self, team: str, run: dict[str, Any], moment: datetime) -> bool:
        held = run.get("_source_hold")
        if not held or run["status"] not in CLAIMABLE_RUN_STATUSES:
            return False
        if moment - datetime.fromisoformat(held["since"]) < SOURCE_WAIT:
            return False
        run["_execution"]["epoch"] += 1
        run.update(
            status="blocked",
            reason={
                "code": SOURCE_WAIT_CLOSED,
                "message": "The source did not answer within 24 hours, so this request "
                "was closed. Submit it again when the source is back.",
            },
            finished_at=now(),
        )
        run.pop("_source_hold")
        self._event(run, "blocked")
        self.put("run", run["id"], team, run)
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
        self.broker_client.verify(team, receipt)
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
                elif any(name in receipt for name in ("logic", "child", "extension")):
                    # A stored receipt that carries child or extension evidence is refused:
                    # no workflow embeds another or runs an extension (BU-06).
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

    def step(
        self,
        team: str,
        run_id: str,
        node_id: str,
        *,
        epoch: int | None = None,
        local: SynchronousRun | None = None,
    ) -> str:
        with self.lock, ExitStack() as observations:
            if local is not None:
                run = local.current()
            elif epoch is not None:
                run = self.assert_worker(team, run_id, epoch)
            else:
                run = self.get("run", run_id, team)
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            versions.require_runnable(self, team, run["release_id"])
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
            if not execution and local is None:
                raise Denied("worker_fenced", "A synchronous step needs its original writer.", 409)
            release = self.release(team, run["release_id"])
            if release["digest"] != run["release_digest"]:
                raise Denied(
                    "release_integrity", "The run's published version failed verification.", 409
                )
            spec = Workflow.model_validate(release["material"]["spec"])
            node = next(n for n in spec.nodes if n.id == node_id)
            if node.guideline_operation is not None:
                raise Denied(
                    "guideline_operation_not_generic",
                    "This check requires its installed pricing runtime.",
                    409,
                )
            call_id = None
            if self.telemetry.enabled:
                call_id = broker_client.call_id(team, run_id, node_id)
                observations.enter_context(self.telemetry.step(node.kind, node.operation, call_id))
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
                        evidence.consumed(receipt["origin"]),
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
            pure_pin = node.logic if node.kind == "logic" else None
            # No step resumes by observing an earlier outcome: those were child calls and
            # service writes, which no workflow has any more (BU-06).
            observing = False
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
            resuming = execution and execution.get("dispatch")
            if execution and resuming:
                if operation is None or resuming["intent"]["binding"]["step_id"] != node_id:
                    raise dispatch_state.invalid()
                invocation = resuming["invocation_id"]
                execution["phase"] = "dispatching"
            elif execution:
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
            if not resuming:
                run["steps"].append(started_step)
            broker_call = broker_client.StepCall(
                team,
                run_id,
                node_id,
                "case" if self._case_rehearsal else "real",
                durable=execution is not None,
                admission=not self._read_before(run, spec, release),
                local_guard=local.authorize if local else None,
            )
            with self.store.write():
                if execution and operation:
                    slot = dispatch_state.identity(self, run, operation, digest(values))
                    if resuming and slot != {**resuming, "epoch": epoch}:
                        raise dispatch_state.invalid()
                    broker_call.dispatch = execution["dispatch"] = slot
                    self.broker_client.prepare(broker_call, operation, values)
                    execution["version"] = 2
                self.put("run", run_id, team, run)
                if local is not None:
                    local.require_writer()
            if local is not None:
                local.expected = digest(run)
            if execution:
                self._boundary("before_dispatch", run_id, node_id)
            reviews.authorize_submitter(self, team, run.get("_submitter"))
            scope_grants.require_record(self, team, run["_submitter"], release, run["inputs"])
            # With the broker as a service, the source's version is the broker's own answer
            # to this step's read, taken after it; in-process, the source is observed first.
            remote_source = self.broker_client.remote
            source_snapshot = (
                freshness.observe(self, team, operation)
                if operation and not remote_source
                else None
            )
            logic_evidence = None
            model_evidence = None
            logic_error = None
            confirmation = None
            if remote_source and node.kind == "publish" and run.get("_review_id"):
                assert epoch is not None
                self.lock.release()
                try:
                    confirmation = freshness.confirm_running(self, team, run_id, epoch)
                finally:
                    self.lock.acquire()
                if confirmation is not None:
                    confirmation.validate(self)
            if operation:
                try:
                    with self.broker_client.bound(broker_call), ExitStack() as dispatch:
                        call = (
                            dispatch.enter_context(
                                self.telemetry.broker_call(
                                    operation.id,
                                    call_id,
                                    execution["node_attempts"][node_id] if execution else 1,
                                    "model" if model_step else "synthetic-source",
                                )
                            )
                            if call_id is not None
                            else None
                        )
                        # The foreground worker owns execution, but status/admission must
                        # stay available while a fixture is running. Recheck the fence
                        # after reacquiring the database lock, before committing anything.
                        if execution or remote_source:
                            self.lock.release()
                        try:
                            if model_step:
                                draft, model_evidence = self._model_reply(operation, values)
                            else:
                                payload = self.invoke(as_frozen, values)
                        finally:
                            if execution or remote_source:
                                self.lock.acquire()
                            if local is not None:
                                local.current()
                        if call is not None and model_evidence is not None:
                            call.status = model_evidence["status"]
                    if remote_source and not model_step:
                        source_snapshot = self.broker_client.read_snapshot(broker_call, operation)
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
                    current["_execution"].pop("dispatch", None)
                    if current["_execution"]["node_attempts"][node_id] < 3:
                        self._event(current, "retry_scheduled")
                    self.put("run", run_id, team, current)
                    raise RetryableFixtureError() from None
                except SourceHold as hold:
                    assert epoch is not None and execution
                    self._hold_step(team, run_id, epoch, invocation, node_id, hold.code)
                    raise
                except _FixtureRefusal as error:
                    raise Denied(error.code, error.message, error.status) from None
                except Exception:
                    if execution and broker_call.reserved is None:
                        # The registered broker consumed the reservation. Reconcile the
                        # attempt before re-entry, without exposing adapter diagnostics.
                        raise Denied(
                            "execution_unavailable", "The operation was interrupted.", 409
                        ) from None
                    if execution:
                        raise Denied("outcome_unknown", UNKNOWN_OUTCOME) from None
                    raise Denied(
                        "execution_unavailable",
                        "The local run stopped safely. Inspect its last committed step.",
                    ) from None
                origin = classify_origin(operation.connection)
            elif node.kind == "logic" and node.logic is not None:
                frozen = spec.logic_definitions[node.logic.digest]
                custom_logic.check_guideline_approval(self, team, frozen)
                deadline = monotonic() + 5
                self.lock.release()
                try:
                    evaluated = logic_engine.evaluate_definition(frozen.definition, values)
                finally:
                    self.lock.acquire()
                    if local is not None:
                        local.current()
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
                if execution.pop("dispatch", None):
                    execution["last_dispatch_epoch"] = epoch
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
            if model_evidence is not None:
                receipt["model"] = model_evidence
            run["receipts"][node_id] = receipt_id
            run.pop("_source_hold", None)  # The source answered; the run waits no longer.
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
            if origin in {"derived", "synthetic_source"}:
                route = payload.get("route")
                if finance.protected(spec) and isinstance(route, dict):
                    route = route.get("action")
                if isinstance(route, str) and route in {
                    "standard_review",
                    "enhanced_review",
                    "return_missing_documents",
                    "senior_review",
                    "return_to_preparer",
                    "route",
                    "return",
                }:
                    run["steps"][-1]["recommended_route"] = route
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
            with self.store.write():
                if local is not None:
                    local.current()
                    if operation:
                        self._assert_approved(team, operation)
                reviews.authorize_submitter(self, team, run.get("_submitter"))
                versions.require_runnable(self, team, run["release_id"])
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
                scope_grants.require_record(self, team, run["_submitter"], release, run["inputs"])
                if is_finance:
                    finance.eligible(self, team, run)
                if operation and execution:
                    assert broker_call.dispatch is not None
                    dispatch_state.guard(self, team, run_id, broker_call.dispatch)
                if node.kind == "publish" and execution:
                    if confirmation is not None:
                        confirmation.validate(self)
                    for pinned in release["material"]["operations"].values():
                        self._assert_approved(team, Operation.model_validate(pinned))
                    if saved is not None:
                        saved = reviews.record(self, team, run["_review_id"])
                        reviews.live(self, team, run, saved)
                disposition = None
                if is_finance and node.kind == "publish":
                    if (
                        saved is None
                        or saved["status"] != "approved"
                        or digest(values) != digest(reviews.approved_fields(self, team, run, saved))
                    ):
                        raise finance.run_error()
                    disposition = finance.record_disposition(self, team, run, saved)
                freshness.bind(self, team, operation, receipt, source_snapshot)
                self.broker_client.save_receipt(
                    lambda kind, key, body: finance.write(
                        cast("Studio", self), team, kind, key, body
                    ),
                    receipt_id,
                    broker_call,
                    content_digest=receipt["content_digest"],
                )
                finance.write(self, team, "receipt", receipt_id, receipt)
                if node.kind == "publish" and run["result"] is not None:
                    governance.saved_result(self, team, run, disposition)
                else:
                    finance.write(self, team, "run", run_id, run)
                if local is not None:
                    local.require_writer()
            if local is not None:
                local.expected = digest(run)
            if execution:
                self._boundary("after_commit", run_id, node_id)
            if logic_error is not None:
                raise Denied(logic_error["code"], "The logic evaluation stopped.")
            return outcome

    def _model_reply(
        self, operation: Operation, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, dict[str, str]]:
        """Ask the broker. Return a schema-valid draft or none, and what answered."""
        try:
            return self.broker_client.generate(operation, values)
        except broker_client.Refusal as refusal:
            raise _FixtureRefusal(refusal.code, refusal.message, refusal.status) from None

    def invoke(self, operation: Operation, values: dict[str, Any]) -> dict[str, Any]:
        """Run one operation through the broker: a model operation asks the model."""
        if is_model_call(operation.id, operation.connection):
            draft, evidence = self._model_reply(operation, values)
            if draft is None:
                raise _model_refusal(evidence["status"])
            return draft
        try:
            return self.broker_client.read(operation, values)
        except broker_client.Refusal as refusal:
            raise _FixtureRefusal(refusal.code, refusal.message, refusal.status) from None
        except broker_client.StillUnavailable:
            raise RetryableFixtureError() from None
        except broker_client.WaitForSource as wait:
            raise SourceHold(wait.code) from None

    def _fixture_state(self, team: str, operation: Operation) -> dict[str, Any] | None:
        """The synthetic fixture source's version, which this Studio records for it."""
        if self.source_provider:
            return self.source_provider(team, operation)
        return self.get("fixture_source", operation.id, team, required=False)

    def events(self, team: str, run_id: str, cursor: str | None, limit: int) -> EventPage:
        with self.lock:
            run = self.get("run", run_id, team)
            return event_page(
                self._event_key,
                run,
                team,
                run_id,
                cursor,
                limit,
                prior_keys=self._prior_event_keys,
            )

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


class Studio(WorkflowRuntime):
    """The persistent, API-facing workflow service."""
