"""Async SDK over the same validated request and response paths as Client."""

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from copy import deepcopy
from functools import partial
from types import TracebackType
from typing import Any, Self

from .bundles import ConnectorPack, WorkflowBundle
from .certified_authoring import CaseEvidence, CasePanel, ExampleCase
from .certified_types import CertifiedType
from .client import Client, OfferedType, Transport, _identifier, _run_request_key
from .contracts import Operation, Workflow
from .errors import StudioRequestError, StudioWaitTimeout
from .event_models import EventPage
from .event_observation import _event_query, _EventPages
from .instrumentation import Instrumentation
from .list_iterators import AsyncCollections
from .logic_contract import FrozenLogic
from .logic_records import (
    ImportComparisons,
    LogicAcknowledgement,
    LogicBatchReport,
    LogicDraft,
    LogicProposalReport,
    LogicSharedSummary,
    LogicTestReport,
    LogicUsage,
    SourceFormat,
    Visibility,
)
from .models import AcceptedRequest, Evidence, RunView, UnacceptedRequest
from .observation import EvidenceTrace, _EvidenceWalk, _Observation
from .person_sign_in import PersonSignIn
from .release_contract import ReleaseContract
from .response_models import (
    CatalogResponse,
    ConnectorResponse,
    DraftResponse,
    HistoryResponse,
    ImportPreviewResponse,
    OperationResponse,
    ReleaseResponse,
    ValidationResponse,
)
from .reviews import DecisionRequest, ReviewRecord


class AsyncClient(AsyncCollections):
    """Offload synchronous transports while serializing a session's cookie and CSRF use."""

    def __init__(self, client: Client):
        self._client = client
        self._gate = asyncio.Lock()
        self._idle = asyncio.Event()
        self._idle.set()
        self._cleanup: asyncio.Task[None] | None = None

    @classmethod
    async def connect(
        cls, transport: Transport, *, instrumentation: Instrumentation | None = None
    ) -> Self:
        """Open a session on an injected, caller-owned synchronous transport."""
        return await cls._open(partial(Client, transport, instrumentation=instrumentation))

    @classmethod
    async def loopback(
        cls,
        base_url: str,
        *,
        timeout: float | None = None,
        instrumentation: Instrumentation | None = None,
    ) -> Self:
        """Open a session on an SDK-owned loopback transport."""
        return await cls._open(
            partial(Client.loopback, base_url, timeout=timeout, instrumentation=instrumentation)
        )

    @classmethod
    async def login(
        cls,
        origin: str,
        config: PersonSignIn,
        *,
        timeout: float = 120,
        request_timeout: float | None = None,
    ) -> Self:
        return await cls._open(
            partial(Client.login, origin, config, timeout=timeout, request_timeout=request_timeout)
        )

    @classmethod
    async def _open(cls, factory: Callable[[], Client]) -> Self:
        opening = asyncio.create_task(asyncio.to_thread(factory))
        try:
            client = await asyncio.shield(opening)
        except asyncio.CancelledError:
            opening.add_done_callback(cls._discard_session)
            raise
        return cls(client)

    @staticmethod
    def _discard_session(opening: asyncio.Task[Client]) -> None:
        if not opening.cancelled() and opening.exception() is None:
            opening.result().close()

    async def _execute[Result](
        self, action: Callable[[], Result], *, write: bool = False, key: str | None = None
    ) -> Result:
        async with self._gate:
            await self._idle.wait()
            if self._cleanup is not None:
                raise StudioRequestError(
                    "The Studio client is closed.", code="client_closed", outcome="not_sent"
                )
            self._idle.clear()
            task = asyncio.create_task(asyncio.to_thread(action))
            task.add_done_callback(self._finish)
            try:
                return await asyncio.shield(task)
            except asyncio.CancelledError as error:
                if write:
                    error.add_note(
                        "The write outcome may be unknown. Inspect saved Studio records."
                    )
                    # Preserve cancellation semantics while exposing the dispatched replay key.
                    error.request_key = key  # type: ignore[attr-defined]
                raise

    def _finish(self, task: asyncio.Task[Any]) -> None:
        if not task.cancelled():
            task.exception()
        self._idle.set()

    async def _close(self) -> None:
        await self._idle.wait()
        await asyncio.to_thread(self._client.close)

    async def aclose(self) -> None:
        if self._cleanup is None:
            self._cleanup = asyncio.create_task(self._close())
        await asyncio.shield(self._cleanup)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self.aclose()

    async def workflows(self) -> list[DraftResponse]:
        return await self._execute(self._client.workflows)

    async def catalog(self) -> list[CatalogResponse]:
        return await self._execute(self._client.catalog)

    async def register(self, operation: dict[str, Any] | Operation) -> OperationResponse:
        return await self._execute(partial(self._client.register, deepcopy(operation)), write=True)

    async def register_connector(self, pack: ConnectorPack) -> ConnectorResponse:
        return await self._execute(
            partial(self._client.register_connector, pack.model_copy(deep=True)), write=True
        )

    async def preview_import(self, document: str) -> ImportPreviewResponse:
        return await self._execute(partial(self._client.preview_import, document))

    async def import_bundle(self, bundle: WorkflowBundle) -> DraftResponse:
        return await self._execute(
            partial(self._client.import_bundle, bundle.model_copy(deep=True)), write=True
        )

    async def logic_import_comparisons(self, draft: DraftResponse) -> ImportComparisons:
        return await self._execute(partial(self._client.logic_import_comparisons, deepcopy(draft)))

    async def qualify_logic_import(
        self,
        draft: DraftResponse,
        *,
        acknowledgements: dict[str, LogicAcknowledgement] | None = None,
        case_reasons: dict[str, dict[str, str]] | None = None,
    ) -> list[FrozenLogic]:
        return await self._execute(
            partial(
                self._client.qualify_logic_import,
                deepcopy(draft),
                acknowledgements=deepcopy(acknowledgements),
                case_reasons=deepcopy(case_reasons),
            ),
            write=True,
        )

    async def logic_definitions(self) -> list[LogicDraft | LogicSharedSummary]:
        return await self._execute(self._client.logic_definitions)

    async def get_logic_definition(self, logic_id: str) -> LogicDraft:
        return await self._execute(partial(self._client.get_logic_definition, logic_id))

    async def save_logic_definition(
        self,
        definition: dict[str, Any],
        *,
        revision: int,
        visibility: Visibility,
        workflow_id: str | None = None,
        case_reasons: dict[str, str] | None = None,
    ) -> LogicDraft:
        return await self._execute(
            partial(
                self._client.save_logic_definition,
                deepcopy(definition),
                revision=revision,
                visibility=visibility,
                workflow_id=workflow_id,
                case_reasons=deepcopy(case_reasons),
            ),
            write=True,
        )

    async def test_logic_definition(
        self,
        logic_id: str,
        *,
        revision: int,
        digest: str,
        cases: list[dict[str, Any]] | None = None,
    ) -> LogicTestReport:
        return await self._execute(
            partial(
                self._client.test_logic_definition,
                logic_id,
                revision=revision,
                digest=digest,
                cases=deepcopy(cases),
            ),
        )

    async def publish_logic_definition(
        self,
        logic_id: str,
        *,
        revision: int,
        digest: str,
        acknowledgement: LogicAcknowledgement | None = None,
    ) -> FrozenLogic:
        return await self._execute(
            partial(
                self._client.publish_logic_definition,
                logic_id,
                revision=revision,
                digest=digest,
                acknowledgement=deepcopy(acknowledgement),
            ),
            write=True,
        )

    async def logic_versions(self, logic_id: str) -> list[FrozenLogic]:
        return await self._execute(partial(self._client.logic_versions, logic_id))

    async def get_logic_version(self, logic_id: str, version: int) -> FrozenLogic:
        return await self._execute(partial(self._client.get_logic_version, logic_id, version))

    async def logic_usage(self, logic_id: str) -> list[LogicUsage]:
        return await self._execute(partial(self._client.logic_usage, logic_id))

    async def preview_logic_source(
        self,
        definition: dict[str, Any],
        *,
        format: SourceFormat,
        source: str,
        mapping: dict[str, Any],
    ) -> LogicProposalReport:
        return await self._execute(
            partial(
                self._client.preview_logic_source,
                deepcopy(definition),
                format=format,
                source=source,
                mapping=deepcopy(mapping),
            )
        )

    async def test_logic_proposal(self, definition: dict[str, Any]) -> LogicBatchReport:
        return await self._execute(partial(self._client.test_logic_proposal, deepcopy(definition)))

    async def export_bundle(self, workflow_id: str) -> WorkflowBundle:
        return await self._execute(partial(self._client.export_bundle, workflow_id))

    async def approve(self, operation_id: str) -> OperationResponse:
        return await self._execute(partial(self._client.approve, operation_id), write=True)

    async def history(self) -> list[HistoryResponse]:
        return await self._execute(self._client.history)

    async def inspect(self, run_id: str) -> dict[str, Any]:
        return await self._execute(partial(self._client.inspect, run_id))

    async def validate(self, spec: dict[str, Any] | Workflow) -> ValidationResponse:
        return await self._execute(partial(self._client.validate, deepcopy(spec)))

    async def save(self, spec: dict[str, Any] | Workflow, revision: int) -> DraftResponse:
        return await self._execute(partial(self._client.save, deepcopy(spec), revision), write=True)

    async def publish(self, workflow_id: str, revision: int) -> ReleaseResponse:
        return await self._execute(partial(self._client.publish, workflow_id, revision), write=True)

    async def activate(self, release_id: str) -> dict[str, Any]:
        return await self._execute(partial(self._client.activate, release_id), write=True)

    async def quarantine(self, release_id: str) -> dict[str, Any]:
        return await self._execute(partial(self._client.quarantine, release_id), write=True)

    async def restore(self, release_id: str) -> dict[str, Any]:
        return await self._execute(partial(self._client.restore, release_id), write=True)

    async def get_release_contract(self, release_id: str) -> ReleaseContract:
        return await self._execute(partial(self._client.get_release_contract, release_id))

    async def run(
        self,
        release_id: str,
        inputs: dict[str, Any],
        key: str | None = None,
        *,
        recovery: bool = False,
    ) -> dict[str, Any]:
        key = _run_request_key(key, recovery=recovery)
        return await self._execute(
            partial(self._client.run, release_id, deepcopy(inputs), key, recovery=recovery),
            write=True,
            key=key,
        )

    async def start_run(
        self,
        release_id: str,
        inputs: dict[str, Any],
        key: str | None = None,
        *,
        recovery: bool = False,
    ) -> RunView:
        key = _run_request_key(key, recovery=recovery)
        return await self._execute(
            partial(self._client.start_run, release_id, deepcopy(inputs), key, recovery=recovery),
            write=True,
            key=key,
        )

    async def submit_run(
        self, release_id: str, inputs: dict[str, Any], key: str, *, recovery: bool = False
    ) -> RunView:
        _identifier(key, r"[A-Za-z0-9_-]{8,80}")
        return await self._execute(
            partial(self._client.submit_run, release_id, deepcopy(inputs), key, recovery=recovery),
            write=True,
            key=key,
        )

    async def types(self) -> list[OfferedType]:
        return await self._execute(self._client.types)

    async def get_type(self, type_id: str, *, version: int | None = None) -> CertifiedType:
        return await self._execute(partial(self._client.get_type, type_id, version=version))

    async def create_from_type(
        self,
        type_id: str,
        workflow_id: str,
        name: str,
        *,
        optional: list[str] | None = None,
        version: int | None = None,
    ) -> DraftResponse:
        return await self._execute(
            partial(
                self._client.create_from_type,
                type_id,
                workflow_id,
                name,
                optional=deepcopy(optional),
                version=version,
            ),
            write=True,
        )

    async def read_cases(self, workflow_id: str, revision: int) -> CasePanel:
        return await self._execute(partial(self._client.read_cases, workflow_id, revision))

    async def run_cases(
        self,
        workflow_id: str,
        revision: int,
        cases: list[ExampleCase] | list[dict[str, Any]],
    ) -> CasePanel:
        return await self._execute(
            partial(self._client.run_cases, workflow_id, revision, deepcopy(cases)), write=True
        )

    async def confirm_cases(self, workflow_id: str, panel: CasePanel) -> CasePanel:
        return await self._execute(
            partial(self._client.confirm_cases, workflow_id, panel.model_copy(deep=True)),
            write=True,
        )

    async def submit_for_activation(self, workflow_id: str, revision: int) -> ReleaseResponse:
        return await self.publish(workflow_id, revision)

    async def read_release_evidence(self, release_id: str) -> CaseEvidence:
        return await self._execute(partial(self._client.read_release_evidence, release_id))

    async def get_request_status(self, key: str) -> AcceptedRequest | UnacceptedRequest:
        return await self._execute(partial(self._client.get_request_status, key))

    async def give_up_request(self, key: str) -> AcceptedRequest | UnacceptedRequest:
        return await self._execute(partial(self._client.give_up_request, key), write=True, key=key)

    async def get_run(self, run_id: str) -> RunView:
        return await self._execute(partial(self._client.get_run, run_id))

    async def get_run_events(
        self, run_id: str, *, cursor: str | None = None, limit: int = 100
    ) -> EventPage:
        return await self._execute(
            partial(self._client.get_run_events, run_id, cursor=cursor, limit=limit)
        )

    async def event_pages(
        self,
        run_id: str,
        *,
        cursor: str | None = None,
        limit: int = 100,
        max_pages: int = 10,
    ) -> AsyncIterator[EventPage]:
        """Yield bounded pages. Cancellation only stops local reading."""
        _event_query(cursor, limit)
        progress = _EventPages(cursor, max_pages)
        for _ in range(max_pages):
            page = await self.get_run_events(run_id, cursor=progress.cursor, limit=limit)
            progress.accept(page)
            has_more = page.has_more
            yield page
            if not has_more:
                return

    async def evidence(self, run_id: str, receipt_id: str) -> dict[str, Any]:
        return await self._execute(partial(self._client.evidence, run_id, receipt_id))

    async def get_evidence(self, run_id: str, receipt_id: str) -> Evidence:
        return await self._execute(partial(self._client.get_evidence, run_id, receipt_id))

    async def watch_run(
        self,
        run_id: str,
        *,
        timeout: float = 30,
        interval: float = 0.2,
        max_polls: int = 150,
    ) -> AsyncIterator[RunView]:
        """Yield changed snapshots. Cancelling observation leaves the Studio run available."""
        _identifier(run_id, r"run_[a-f0-9]{24}")
        observation = _Observation(run_id, timeout, interval, max_polls)
        while True:
            if observation.polls == 0 and timeout == 0:
                run = await self.get_run(run_id)
            else:
                try:
                    async with asyncio.timeout(observation.remaining()):
                        run = await self.get_run(run_id)
                except TimeoutError:
                    raise StudioWaitTimeout(run_id) from None
            if observation.accept(run):
                yield run
            if observation.settled:
                return
            await asyncio.sleep(observation.delay())
            observation.check_deadline()

    async def wait_for_run(
        self, run_id: str, *, timeout: float = 30, interval: float = 0.2
    ) -> RunView:
        latest = None
        async for run in self.watch_run(
            run_id, timeout=timeout, interval=interval, max_polls=30_001
        ):
            latest = run
        assert latest is not None
        return latest

    async def trace_evidence(
        self,
        run_id: str,
        receipt_id: str,
        *,
        max_depth: int = 8,
        max_receipts: int = 64,
    ) -> EvidenceTrace:
        _identifier(run_id, r"run_[a-f0-9]{24}")
        _identifier(receipt_id, r"rcp_[a-f0-9]{24}")
        walk = _EvidenceWalk(receipt_id, max_depth, max_receipts)
        while walk.pending:
            current, depth = walk.pending.popleft()
            walk.accept(await self.get_evidence(run_id, current), depth)
        return walk.finish()

    async def sign_in_fixture(
        self, access_code: str, *, expected_subject: str | None = None
    ) -> None:
        await self._execute(
            partial(self._client.sign_in_fixture, access_code, expected_subject=expected_subject),
            write=True,
        )

    async def reviews(self) -> list[ReviewRecord]:
        return await self._execute(self._client.reviews)

    async def get_review(self, review_id: str) -> ReviewRecord:
        return await self._execute(partial(self._client.get_review, review_id))

    async def decide_review(
        self, review_id: str, request: DecisionRequest, *, recovery: bool = False
    ) -> ReviewRecord:
        snapshot = request.model_copy(deep=True)
        # The synchronous client revalidates the snapshot before dispatch.
        key: str | None = snapshot.idempotency_key
        if type(key) is not str or re.fullmatch(r"[A-Za-z0-9_-]{8,80}", key) is None:
            key = None
        return await self._execute(
            partial(self._client.decide_review, review_id, snapshot, recovery=recovery),
            write=True,
            key=key,
        )
