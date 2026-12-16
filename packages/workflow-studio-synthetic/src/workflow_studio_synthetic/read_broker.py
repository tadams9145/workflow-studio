"""In-process, NO-EFFECT fixture for the two ACR read contracts.

A trusted test harness owns the broker and injectable source. It supplies the
release, case bindings, actors and UTC clock (fixed by default). The authored
workflow receives only the worker port. This models the reference-only boundary
and intent lifecycle in memory for M1-04. Python process isolation, C24 and
deployed authority are separate.
"""

import json
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from threading import Lock
from types import MappingProxyType
from typing import Literal, cast
from uuid import uuid4

from workflow_studio_sdk.contracts import digest, encoded

from .cases import Corpus, Request, request_wire
from .cases.contracts import is_case_id
from .cases.corpus import SOURCE_VERSION
from .read_broker_types import (
    ENVIRONMENT,
    EXITS,
    FIXTURE_ADAPTER,
    FIXTURE_NOW,
    FRESHNESS,
    GET_ACR,
    OPEN_PRICE_CHANGE,
    POPULATION,
    REGISTERED_PRODUCTS,
    REGISTRANT,
    SOURCE_OWNER,
    WORKFLOW,
    AdmissionRequest,
    ConsumerGrant,
    FixtureCaseBinding,
    FixtureQuery,
    FixtureReadSource,
    FixtureRelease,
    Product,
    ReadDenial,
    Registration,
    SourceHandle,
    SourceResponse,
)

__all__ = [
    "FIXTURE_ADAPTER",
    "FIXTURE_NOW",
    "GET_ACR",
    "OPEN_PRICE_CHANGE",
    "POPULATION",
    "PRODUCT_DIGESTS",
    "REGISTERED_PRODUCTS",
    "AdmissionRequest",
    "AuditEvent",
    "ConsumerGrant",
    "CorpusFixtureSource",
    "FixtureCaseBinding",
    "FixtureQuery",
    "FixtureReadBroker",
    "FixtureReadSource",
    "FixtureRelease",
    "FixtureWorker",
    "Observation",
    "ReadCounts",
    "ReadDenial",
    "ReadIntent",
    "Registration",
    "SourceHandle",
    "SourceResponse",
    "VerifiedSourceObservation",
    "fixture_release",
]

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def _is_id(value: object) -> bool:
    return isinstance(value, str) and _ID.fullmatch(value) is not None


def _is_utc(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() == timedelta(0)


def _digest(value: object) -> str:
    return f"sha256:{digest(value)}"


_PRODUCT_DIGEST_BY_PIN = MappingProxyType(
    {pin: _digest(asdict(product)) for pin, product in REGISTERED_PRODUCTS.items()}
)
PRODUCT_DIGESTS = tuple(_PRODUCT_DIGEST_BY_PIN.items())


def fixture_release(release_digest: str, team: str, application: str) -> FixtureRelease:
    return FixtureRelease(release_digest, team, application, PRODUCT_DIGESTS)


@dataclass(frozen=True)
class WorkerBinding:
    run: str
    team: str
    scope: str
    release_digest: str
    worker_id: str
    token: str = field(repr=False)


class FixtureWorker:
    """Worker-side read port bound by admission. Only opaque handles cross it."""

    __slots__ = ("__read",)

    def __init__(self, read: Callable[..., SourceHandle | ReadDenial]) -> None:
        self.__read = read

    def read(self, product: str, *args: SourceHandle) -> SourceHandle | ReadDenial:
        return self.__read(product, *args)


@dataclass(frozen=True)
class AuditEvent:
    run: str | None
    product: str | None
    code: str
    effect: str


@dataclass(frozen=True)
class ReadCounts:
    intents: int
    dispatches: int
    receipts: int


@dataclass(frozen=True)
class ReadIntent:
    ref: str
    run: str
    release_digest: str
    product: str
    parameter_digest: str
    scope: str
    edition: str


@dataclass(frozen=True)
class VerifiedSourceObservation:
    """Synthetic acknowledgement supplied by a separately configured reconciler."""

    intent: ReadIntent
    response: SourceResponse


@dataclass(frozen=True)
class Observation:
    intent: ReadIntent
    handle: SourceHandle
    team: str
    application: str
    workflow: str
    product_digest: str
    source_version: str
    source_as_of: datetime
    report_date: date | None
    data_through_date: date | None
    watermark_quality: str
    population: str
    complete: Literal[True]
    field_labels: tuple[tuple[str, str], ...]
    inputs: tuple[SourceHandle, ...]
    effective_pins: tuple[str, ...]
    policy_digest: str
    content_digest: str
    captured_at: datetime
    _projection_json: str = field(repr=False)

    @property
    def projection(self) -> dict[str, object]:
        """Return a copy of the canonical source projection for trusted fixture checks."""
        return cast(dict[str, object], json.loads(self._projection_json))


@dataclass(frozen=True)
class _AdmittedRun:
    request: AdmissionRequest
    release: FixtureRelease
    worker: WorkerBinding


@dataclass
class _PendingRead:
    intent: ReadIntent
    query: FixtureQuery
    parent: SourceHandle | None
    result: SourceHandle | ReadDenial | None = None
    dispatched: bool = False


class FixtureReadBroker:
    def __init__(
        self,
        source: FixtureReadSource,
        *,
        releases: Iterable[FixtureRelease],
        admitted_cases: Iterable[FixtureCaseBinding],
        workers: Iterable[str],
        reconcilers: Iterable[str] = (),
        clock: Callable[[], datetime] = lambda: FIXTURE_NOW,
    ) -> None:
        self._source = source
        self._releases: dict[str, FixtureRelease] = {}
        for release in releases:
            if release.release_digest in self._releases:
                raise ValueError("duplicate_fixture_release")
            self._releases[release.release_digest] = release
        self._cases = frozenset(admitted_cases)
        self._workers = set(workers)
        self._reconcilers = frozenset(reconcilers) - self._workers - {REGISTRANT, SOURCE_OWNER}
        self._clock = clock
        self._max_age = FRESHNESS
        self._lock = Lock()
        self._runs: dict[str, _AdmittedRun] = {}
        self._quarantined: set[str] = set()
        self._revoked_runs: set[str] = set()
        self._reads: dict[tuple[str, str], _PendingRead] = {}
        self._intents: dict[str, _PendingRead] = {}
        self._receipts: dict[str, Observation] = {}
        self._audit: list[AuditEvent] = []
        approved_at = self._clock()
        self._registrations = {
            pin: Registration(pin, value, REGISTRANT, SOURCE_OWNER, "approved", approved_at)
            for pin, value in PRODUCT_DIGESTS
        }
        self._grants = {
            pin: ConsumerGrant(
                pin,
                WORKFLOW,
                ENVIRONMENT,
                POPULATION,
                ("agent",),
                EXITS,
                SOURCE_OWNER,
                f"consumer-{product.registration}",
                "approved",
            )
            for pin, product in REGISTERED_PRODUCTS.items()
        }

    def registration(self, product: str) -> Registration:
        with self._lock:
            return self._registrations[product]

    def consumer_grant(self, product: str) -> ConsumerGrant:
        with self._lock:
            return self._grants[product]

    def set_registration(self, registration: Registration) -> None:
        with self._lock:
            self._registrations[registration.product] = registration

    def set_consumer_grant(self, grant: ConsumerGrant) -> None:
        with self._lock:
            self._grants[grant.product] = grant

    def revoke_actor(self, worker_id: str) -> None:
        with self._lock:
            self._workers.discard(worker_id)

    def revoke_run(self, run: str) -> None:
        with self._lock:
            self._revoked_runs.add(run)

    def quarantine_release(self, release_digest: str) -> None:
        with self._lock:
            self._quarantined.add(release_digest)

    def tighten_freshness(self, max_age: timedelta) -> None:
        with self._lock:
            if not timedelta(0) <= max_age <= self._max_age:
                raise ValueError("invalid_fixture_freshness")
            self._max_age = max_age

    def _deny(self, run: str | None, product: Product | None, denial: ReadDenial) -> ReadDenial:
        self._audit.append(
            AuditEvent(run, product.product if product else None, denial.code, denial.effect)
        )
        return denial

    def _grant_denial(self, product: Product) -> str | None:
        registration = self._registrations[product.product]
        now = self._clock()
        if (
            registration.status != "approved"
            or registration.product_digest != _PRODUCT_DIGEST_BY_PIN[product.product]
            or registration.independent_owner_delegate != SOURCE_OWNER
            or not _is_id(registration.proposer)
            or registration.proposer == registration.independent_owner_delegate
            or registration.approved_at is None
            or not _is_utc(registration.approved_at)
            or not _is_utc(now)
            or registration.approved_at > now
        ):
            return "product_unapproved"
        grant = self._grants[product.product]
        if (
            grant.status != "approved"
            or grant.workflow != WORKFLOW
            or grant.environment != ENVIRONMENT
            or grant.scope != product.population
            or grant.modes != product.run_as
            or grant.exits != product.exits
            or grant.issuer != registration.independent_owner_delegate
            or not _is_id(grant.decision)
        ):
            return "consumer_denied"
        return None

    def _release_denial(self, release: FixtureRelease) -> str | None:
        if (
            release.release_digest in self._quarantined
            or release.workflow != WORKFLOW
            or release.environment != ENVIRONMENT
            or release.product_digests != PRODUCT_DIGESTS
            or release.allowed_adapters != (FIXTURE_ADAPTER,)
            or self._source.pin != FIXTURE_ADAPTER
        ):
            return "release_denied"
        return None

    def admit(self, request: AdmissionRequest) -> FixtureWorker | ReadDenial:
        """Evaluate trusted admission and return the same port binding on an exact replay."""
        with self._lock:
            if (
                not all(
                    _is_id(value)
                    for value in (
                        request.run,
                        request.team,
                        request.application,
                        request.scope,
                        request.edition,
                        request.worker_id,
                    )
                )
                or not is_case_id(request.acr_id)
                or not isinstance(request.release_digest, str)
                or _DIGEST.fullmatch(request.release_digest) is None
            ):
                return self._deny(None, None, ReadDenial("admission_denied"))
            prior = self._runs.get(request.run)
            release = self._releases.get(request.release_digest)
            if (
                release is None
                or (request.team, request.application) != (release.team, release.application)
                or FixtureCaseBinding(request.acr_id, request.scope, request.edition)
                not in self._cases
                or request.worker_id not in self._workers
                or request.run in self._revoked_runs
                or (prior is not None and prior.request != request)
            ):
                return self._deny(None, None, ReadDenial("admission_denied"))
            if code := self._release_denial(release):
                return self._deny(None, None, ReadDenial(code))
            for product in REGISTERED_PRODUCTS.values():
                if code := self._grant_denial(product):
                    return self._deny(None, product, ReadDenial(code, product.step_id))
            if prior is None:
                worker = WorkerBinding(
                    request.run,
                    request.team,
                    request.scope,
                    request.release_digest,
                    request.worker_id,
                    uuid4().hex,
                )
                self._runs[request.run] = _AdmittedRun(request, release, worker)
            else:
                worker = prior.worker
        return FixtureWorker(lambda product, *args: self.read(worker, product, *args))

    def _current_denial(self, run: _AdmittedRun, product: Product) -> str | None:
        if run.worker.worker_id not in self._workers or run.worker.run in self._revoked_runs:
            return "worker_denied"
        return self._release_denial(run.release) or self._grant_denial(product)

    def _source_allowed(self, query: FixtureQuery) -> bool:
        try:
            return self._source.authorize(replace(query, intent_ref=None)) is True
        except Exception:
            return False

    def _receipt_denial(self, observation: Observation) -> str | None:
        intent = observation.intent
        item = self._intents[intent.ref]
        run = self._runs[intent.run]
        product = REGISTERED_PRODUCTS[intent.product]
        if code := self._current_denial(run, product):
            return code
        if not self._source_allowed(item.query):
            return "source_scope_denied"
        if not self._fresh(observation.source_as_of, self._clock()):
            return "source_stale"
        if item.parent is not None:
            return self._receipt_denial(self._receipts[item.parent.ref])
        return None

    def _lookup(self, handle: object, run: _AdmittedRun | None = None) -> Observation | None:
        if type(handle) is not SourceHandle or not isinstance(handle.ref, str):
            return None
        observation = self._receipts.get(handle.ref)
        if (
            observation is None
            or observation.handle != handle
            or (run is not None and observation.intent.run != run.request.run)
        ):
            return None
        return observation

    def observation(self, handle: SourceHandle) -> Observation | ReadDenial:
        """Resolve a currently usable receipt inside the trusted harness."""
        with self._lock:
            observation = self._lookup(handle)
            if observation is None:
                return ReadDenial("invalid_source_handle")
            if code := self._receipt_denial(observation):
                return ReadDenial(code, observation.handle.step_id)
            return observation

    def read(
        self, worker: WorkerBinding, pin: str, *args: SourceHandle
    ) -> SourceHandle | ReadDenial:
        """Fixture transport boundary. The binding is issued by admission."""
        with self._lock:
            run = self._runs.get(worker.run) if _is_id(worker.run) else None
            product = REGISTERED_PRODUCTS.get(pin) if isinstance(pin, str) else None
            if run is None or run.worker != worker:
                return self._deny(None, product, ReadDenial("worker_denied"))
            if product is None:
                return self._deny(worker.run, None, ReadDenial("undeclared_product"))
            item = self._reserve(run, product, args)
            if not isinstance(item, _PendingRead):
                return item
            item.dispatched = True
        # The intent is committed under the lock. Release the lock while the
        # source runs so permission changes and competing calls can be observed.
        try:
            response = self._source.read(item.query)
        except Exception:
            response = SourceResponse("outcome_unknown")
        with self._lock:
            return self._settle(item, response)

    def _reserve(
        self,
        run: _AdmittedRun,
        product: Product,
        args: tuple[SourceHandle, ...],
    ) -> _PendingRead | SourceHandle | ReadDenial:
        request = run.request

        def deny(code: str) -> ReadDenial:
            return self._deny(request.run, product, ReadDenial(code, product.step_id))

        if code := self._current_denial(run, product):
            return deny(code)
        parent = None
        if product.product == GET_ACR and not args:
            parameters = {"acr_id": request.acr_id}
        elif product.product == OPEN_PRICE_CHANGE and len(args) == 1:
            observation = self._lookup(args[0], run)
            if observation is None or observation.intent.product != GET_ACR:
                return deny("unbound_parameter")
            if code := self._receipt_denial(observation):
                return deny(code)
            parent = observation.handle
            agreement = observation.projection["agreement_id"]
            assert isinstance(agreement, str)
            parameters = {"agreement_id": agreement}
        else:
            return deny("unbound_parameter")
        query = FixtureQuery(
            product.product, MappingProxyType(parameters), request.scope, request.edition
        )
        if not self._source_allowed(query):
            return deny("source_scope_denied")
        parameter_digest = _digest(parameters)
        key = (request.run, product.step_id)
        existing = self._reads.get(key)
        if existing is not None:
            if existing.intent.parameter_digest != parameter_digest or existing.parent != parent:
                return deny("idempotency_conflict")
            if isinstance(existing.result, SourceHandle):
                if code := self._receipt_denial(self._receipts[existing.result.ref]):
                    return deny(code)
            if existing.result is None:
                return self._deny(request.run, product, self._unknown(product))
            return existing.result

        intent = ReadIntent(
            uuid4().hex,
            request.run,
            request.release_digest,
            product.product,
            parameter_digest,
            request.scope,
            request.edition,
        )
        item = _PendingRead(intent, replace(query, intent_ref=intent.ref), parent)
        self._reads[key] = item
        self._intents[intent.ref] = item
        return item

    def _fresh(self, source_as_of: object, now: object) -> bool:
        return (
            isinstance(source_as_of, datetime)
            and _is_utc(source_as_of)
            and isinstance(now, datetime)
            and _is_utc(now)
            and timedelta(0) <= now - source_as_of <= self._max_age
        )

    @staticmethod
    def _unknown(product: Product) -> ReadDenial:
        return ReadDenial("outcome_unknown", product.step_id, "unknown", "after_clearance")

    def _settle(self, item: _PendingRead, response: SourceResponse) -> SourceHandle | ReadDenial:
        intent = item.intent
        run = self._runs[intent.run]
        product = REGISTERED_PRODUCTS[intent.product]

        def hold(code: str) -> ReadDenial:
            item.result = ReadDenial(code, product.step_id, "rejected")
            return self._deny(intent.run, product, item.result)

        if type(response) is not SourceResponse or response.status == "outcome_unknown":
            item.result = self._unknown(product)
            return self._deny(intent.run, product, item.result)
        if code := self._current_denial(run, product):
            return hold(code)
        if not self._source_allowed(item.query):
            return hold("source_scope_denied")
        if item.parent is not None:
            if code := self._receipt_denial(self._receipts[item.parent.ref]):
                return hold(code)
        if response.status == "missing":
            return hold("source_missing")
        if response.status in ("source_unavailable", "masked_required_field"):
            return hold(response.status)
        if response.status != "ok":
            return hold("source_invalid")
        if (
            not _is_id(response.source_version)
            or response.edition != intent.edition
            or response.population != product.population
            or (response.report_date is not None and type(response.report_date) is not date)
            or (
                response.data_through_date is not None
                and type(response.data_through_date) is not date
            )
        ):
            return hold("source_invalid")
        if response.complete is not True or response.watermark_quality != "complete":
            return hold("population_incomplete")
        now = self._clock()
        if not self._fresh(response.source_as_of, now):
            return hold("source_stale")
        projection = self._projection(item.query, response.projection)
        if projection is None:
            return hold("source_invalid")
        source_as_of, source_version = response.source_as_of, response.source_version
        assert source_as_of is not None and source_version is not None
        handle = SourceHandle(uuid4().hex, intent.run, intent.release_digest, product.step_id)
        self._receipts[handle.ref] = Observation(
            intent=intent,
            handle=handle,
            team=run.request.team,
            application=run.request.application,
            workflow=run.release.workflow,
            product_digest=_PRODUCT_DIGEST_BY_PIN[product.product],
            source_version=source_version,
            source_as_of=source_as_of.astimezone(UTC),
            report_date=response.report_date,
            data_through_date=response.data_through_date,
            watermark_quality=response.watermark_quality,
            population=product.population,
            complete=True,
            field_labels=product.field_labels,
            inputs=(item.parent,) if item.parent is not None else (),
            effective_pins=(
                product.product,
                product.adapter,
                product.parameter_contract,
                product.projection_schema,
                product.population,
                product.policy_binding,
                product.freshness,
            ),
            policy_digest=_digest(
                {
                    "binding": product.policy_binding,
                    "consumer_decision": self._grants[product.product].decision,
                    "environment": run.release.environment,
                    "freshness_seconds": self._max_age.total_seconds(),
                    "registration": product.registration,
                }
            ),
            content_digest=_digest(projection),
            captured_at=now.astimezone(UTC),
            _projection_json=encoded(projection),
        )
        item.result = handle
        return handle

    @staticmethod
    def _projection(
        query: FixtureQuery,
        raw: Mapping[str, object] | None,
    ) -> dict[str, object] | None:
        if raw is None or not isinstance(raw, Mapping):
            return None
        if query.product == GET_ACR:
            try:
                request = Request.from_wire(dict(raw))
            except ValueError:
                return None
            if (request.acr_id, request.edition) != (query.parameters["acr_id"], query.edition):
                return None
            return request_wire(request)
        if set(raw) != {"agreement_id", "open_changes"}:
            return None
        agreement = raw["agreement_id"]
        changes = raw["open_changes"]
        if (
            agreement != query.parameters["agreement_id"]
            or type(changes) is not list
            or not all(_is_id(change) for change in changes)
            or len(set(changes)) != len(changes)
        ):
            return None
        return {"agreement_id": agreement, "open_changes": list(changes)}

    def intents(self, run: str) -> tuple[ReadIntent, ...]:
        with self._lock:
            return tuple(item.intent for item in self._intents.values() if item.intent.run == run)

    def counts(self, run: str) -> ReadCounts:
        with self._lock:
            selected = [item for item in self._intents.values() if item.intent.run == run]
            return ReadCounts(
                len(selected),
                sum(item.dispatched for item in selected),
                sum(isinstance(item.result, SourceHandle) for item in selected),
            )

    def audit_events(self) -> tuple[AuditEvent, ...]:
        with self._lock:
            return tuple(self._audit)

    def reconcile(
        self,
        operator: str,
        intent_ref: str,
        verified: VerifiedSourceObservation | None = None,
    ) -> SourceHandle | ReadDenial:
        """Trusted harness command for a verified acknowledgement or hold of the exact intent."""
        with self._lock:
            item = self._intents.get(intent_ref)
            if (
                operator not in self._reconcilers
                or item is None
                or not isinstance(item.result, ReadDenial)
                or item.result.code != "outcome_unknown"
                or (verified is not None and verified.intent != item.intent)
            ):
                return self._deny(None, None, ReadDenial("reconciliation_denied"))
            if verified is not None:
                return self._settle(item, verified.response)
            product = REGISTERED_PRODUCTS[item.intent.product]
            item.result = ReadDenial("reconciled_hold", product.step_id, "rejected")
            return self._deny(item.intent.run, product, item.result)


class CorpusFixtureSource:
    """Adapter for the generated corpus. Scope bindings are owned by the harness."""

    pin = FIXTURE_ADAPTER

    def __init__(
        self,
        corpus: Corpus,
        bindings: Iterable[FixtureCaseBinding],
        *,
        source_as_of: datetime = FIXTURE_NOW,
    ) -> None:
        self._corpus = corpus
        case_bindings = tuple(bindings)
        self._acr_scope = frozenset(
            (case.scope, case.edition, case.acr_id) for case in case_bindings
        )
        self._agreement_scope = frozenset(
            (case.scope, case.edition, request.agreement_id)
            for case in case_bindings
            if (request := corpus.request_at(case.acr_id, case.edition)) is not None
        )
        self._source_as_of = source_as_of

    def authorize(self, query: FixtureQuery) -> bool:
        if query.product == GET_ACR and query.parameters.keys() == {"acr_id"}:
            return (query.scope, query.edition, query.parameters["acr_id"]) in self._acr_scope
        if query.product == OPEN_PRICE_CHANGE and query.parameters.keys() == {"agreement_id"}:
            return (
                query.scope,
                query.edition,
                query.parameters["agreement_id"],
            ) in self._agreement_scope
        return False

    def read(self, query: FixtureQuery) -> SourceResponse:
        if query.intent_ref is None or not self.authorize(query):
            return SourceResponse("source_unavailable")
        if query.product == GET_ACR:
            request = self._corpus.request_at(query.parameters["acr_id"], query.edition)
            if request is None:
                return SourceResponse("missing")
            projection = request_wire(request)
        else:
            agreement = query.parameters["agreement_id"]
            projection = {
                "agreement_id": agreement,
                "open_changes": list(self._corpus.open_change_ids(agreement, query.edition)),
            }
        return SourceResponse(
            "ok",
            SOURCE_VERSION,
            query.edition,
            self._source_as_of,
            POPULATION,
            True,
            projection,
        )
