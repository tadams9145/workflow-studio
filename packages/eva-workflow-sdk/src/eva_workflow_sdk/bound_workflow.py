"""Release-specific runtime shared by the generated Python modules."""

from collections.abc import Iterator
from copy import deepcopy
from dataclasses import dataclass
from typing import Any, Literal, cast

from .certified_types import carried
from .client import Client, _identifier
from .codegen import _published_fields
from .contracts import FieldSpec, check_payload, check_value, digest
from .errors import StudioRequestError
from .event_models import EventPage
from .logic_contract import logic_fields
from .models import ChildRun, Evidence, RunView
from .observation import EvidenceTrace
from .release_contract import ReleaseContract
from .validation import approved_result, child_output_fields

SettledState = Literal["completed", "awaiting_review", "blocked", "rejected"]


@dataclass(frozen=True)
class RunOutcome[Output]:
    state: SettledState
    run: RunView
    fields: Output | None
    approved: bool


def _validate_inputs(fields: list[FieldSpec], inputs: dict[str, Any]) -> None:
    try:
        check_payload(fields, inputs)
        return
    except (ValueError, TypeError, RecursionError):
        pass

    # Only report field names supplied by the validated release contract.
    field = None
    if type(inputs) is dict:
        for spec in fields:
            try:
                if spec.name in inputs:
                    check_value(spec, inputs[spec.name])
                elif spec.required:
                    raise ValueError("Missing required input.")
            except (ValueError, TypeError, RecursionError):
                field = spec.name
                break
    raise StudioRequestError(
        "Inputs do not match the pinned release schema.",
        code="invalid_inputs",
        outcome="not_sent",
        field=field,
    )


def _check_release_identity(contract: ReleaseContract, run: RunView) -> None:
    release = contract.release
    if (
        run.release_id != release.id
        or run.release_digest != release.digest
        or run.version != release.version
        or run.workflow_name != release.material.spec.name
    ):
        raise StudioRequestError("The run did not match the pinned release.")


class BoundWorkflow[Input, Output]:
    """Submit and reopen runs for a single validated, immutable release."""

    def __init__(self, client: Client, contract: ReleaseContract):
        self._client = client
        self._contract = ReleaseContract.load(contract.dumps())
        workflow = self._contract.release.material.spec
        self._outputs = _published_fields(self._contract.bundle())
        self._review_node = next(
            (node.id for node in workflow.nodes if node.kind == "review"), None
        )

    def validate_inputs(self, inputs: Input) -> Input:
        """Validate and snapshot inputs before application-side intent persistence."""
        fields = self._contract.release.material.spec.inputs
        _validate_inputs(fields, cast(dict[str, Any], inputs))
        snapshot = deepcopy(inputs)
        _validate_inputs(fields, cast(dict[str, Any], snapshot))
        return snapshot

    def submit(
        self, inputs: Input, *, request_key: str, recovery: bool = False
    ) -> "RunHandle[Output]":
        request_key = _identifier(request_key, r"[A-Za-z0-9_-]{8,80}")
        try:
            snapshot = self.validate_inputs(inputs)
            run = self._client.submit_run(
                self._contract.release.id,
                cast(dict[str, Any], snapshot),
                key=request_key,
                recovery=recovery,
            )
            self._validate_run(run)
            return self.reopen(run.id)
        except StudioRequestError as error:
            error.mark_dispatched()  # Changes only an invalid read-style acknowledgement.
            error.request_key = request_key
            raise

    def reopen(self, run_id: str) -> "RunHandle[Output]":
        """Create a handle for an existing run without dispatching a request."""
        return RunHandle(self, _identifier(run_id, r"run_[a-f0-9]{24}"))

    def _validate_pinned_receipt(self, receipt: Evidence) -> None:
        spec = self._contract.release.material.spec
        node = next((item for item in spec.nodes if item.id == receipt.node_id), None)
        if receipt.child is not None or node is not None and node.child is not None:
            child = node.child if node else None
            if (
                child is None
                or receipt.child is None
                or receipt.child.release_id != child.release_id
                or receipt.child.release_digest != child.release_digest
            ):
                raise StudioRequestError("The receipt did not match the pinned child release.")
            try:
                child_release = spec.child_releases[child.release_digest]
                check_payload(child_output_fields(child_release), receipt.payload)
            except (ValueError, TypeError, RecursionError):
                raise StudioRequestError(
                    "The receipt did not match the pinned child outputs."
                ) from None
        if receipt.extension is not None or node is not None and node.extension is not None:
            extension = node.extension if node else None
            if extension is None or receipt.extension is None or receipt.extension.pin != extension:
                raise StudioRequestError("The receipt did not match the pinned extension.")
            declaration = spec.extensions[extension.digest]
            if declaration.kind != receipt.extension.kind:
                raise StudioRequestError("The receipt did not match the pinned extension kind.")
            try:
                check_payload(declaration.outputs, receipt.payload)
            except (ValueError, TypeError, RecursionError):
                raise StudioRequestError(
                    "The receipt did not match the pinned extension outputs."
                ) from None
        pin = node.logic if node else None
        if pin is None and receipt.logic is None:
            return
        if (
            receipt.operation_id != "logic"
            or pin is None
            or receipt.logic is None
            or receipt.logic.pin != pin
        ):
            raise StudioRequestError("The receipt did not match the pinned logic step.")
        definition = spec.logic_definitions[pin.digest].definition
        if receipt.logic.evaluator != definition["evaluator"]:
            raise StudioRequestError("The receipt did not match the pinned evaluator.")
        try:
            if receipt.logic.error is None:
                check_payload(logic_fields(definition, "outputs"), receipt.payload)
            elif receipt.payload:
                raise ValueError("Unexpected failed logic payload.")
        except (ValueError, TypeError, RecursionError):
            raise StudioRequestError(
                "The receipt did not match the pinned output schema."
            ) from None

    def _validate_run(self, run: RunView) -> bool:
        _check_release_identity(self._contract, run)
        if self._review_node is None and (
            run.approval is not None or run.status in ("awaiting_review", "rejected")
        ):
            raise StudioRequestError("The run did not match the pinned review policy.")
        result = run.result
        try:
            check_payload(self._contract.release.material.spec.inputs, run.inputs)
            if result is not None:
                publish_nodes = self._outputs.keys() & run.receipts.keys()
                if len(publish_nodes) != 1:
                    raise ValueError("Invalid publish branch.")
                publish_node = publish_nodes.pop()
                if (
                    run.receipts[publish_node] != result.receipt_id
                    or list(run.receipts.values()).count(result.receipt_id) != 1
                ):
                    raise ValueError("Invalid publish receipt.")
                final = run.steps[-1] if run.steps else None
                if (
                    final is None
                    or final.status != "completed"
                    or final.node_id != publish_node
                    or final.receipt_id != result.receipt_id
                ):
                    raise ValueError("Invalid publish step.")
                check_payload(self._outputs[publish_node], result.fields)
        except (ValueError, TypeError, RecursionError):
            raise StudioRequestError("The run fields did not match the pinned release.") from None

        if result is None:
            return False
        if result.review == "pending":
            if self._review_node is not None:
                raise StudioRequestError("The result did not match the pinned review policy.")
            return False
        if self._review_node is None or run.approval is None:
            raise StudioRequestError("The result did not match the pinned review policy.")
        record = self._client.get_review(run.approval.review_id)
        packet = record.packet
        material = self._contract.release.material
        try:
            # A certified workflow saves what was reviewed less its labelled AI draft. The
            # type is the one the release carries, or a built-in one for a reserved ID.
            approved_fields, approved_origins = approved_result(
                material.spec,
                packet.fields,
                packet.origins,
                types=carried(material.spec, material.certified_type),
            )
        except ValueError:
            raise StudioRequestError("The result did not match the recorded approval.") from None
        if (
            record.status != "approved"
            or record.decision is None
            or record.packet_digest != run.approval.packet_digest
            or packet.run_id != run.id
            or packet.workflow_id != self._contract.release.workflow_id
            or packet.release_id != run.release_id
            or packet.release_digest != run.release_digest
            or packet.node_id != self._review_node
            or packet.node_id not in run.receipts
            or digest(approved_fields) != digest(result.fields)
            or approved_origins != result.origins
        ):
            raise StudioRequestError("The result did not match the recorded approval.")
        return True


class RunHandle[Output]:
    """Read-only observation and evidence for a run bound to a published release."""

    def __init__(self, workflow: BoundWorkflow[Any, Output], run_id: str):
        self._workflow = workflow
        self._id = run_id

    @property
    def id(self) -> str:
        return self._id

    def inspect(self) -> RunView:
        run = self._workflow._client.get_run(self.id)
        self._workflow._validate_run(run)
        return run

    def observe(
        self, *, timeout: float = 30, interval: float = 0.2, max_polls: int = 150
    ) -> RunOutcome[Output]:
        """Stop at a settled state or raise a local observation timeout."""
        for run in self._workflow._client.watch_run(
            self.id, timeout=timeout, interval=interval, max_polls=max_polls
        ):
            approved = self._workflow._validate_run(run)
            if run.status in ("completed", "awaiting_review", "blocked", "rejected"):
                fields = cast(Output, run.result.fields) if run.result is not None else None
                return RunOutcome(run.status, run, fields, approved)
        raise StudioRequestError("Studio observation ended without a settled run.")

    def get_children(self) -> list[ChildRun]:
        """Read durable isolated calls and check their parent release pins."""
        self.inspect()
        children = self._workflow._client.get_run_children(self.id)
        workflow = self._workflow._contract.release.material.spec
        pins = {node.id: node.child for node in workflow.nodes if node.child is not None}
        if any(
            child.node_id not in pins
            or child.release_id != pins[child.node_id].release_id
            or child.release_digest != pins[child.node_id].release_digest
            or child.run_id == self.id
            for child in children
        ):
            raise StudioRequestError("The child run did not match the pinned parent release.")
        return children

    def _check_event_release(self, page: EventPage) -> EventPage:
        release = self._workflow._contract.release
        if page.release_id != release.id or page.release_digest != release.digest:
            raise StudioRequestError("The event page did not match the pinned release.")
        return page

    def get_events(self, *, cursor: str | None = None, limit: int = 100) -> EventPage:
        """Read one retained event page and verify its pinned release."""
        return self._check_event_release(
            self._workflow._client.get_run_events(self.id, cursor=cursor, limit=limit)
        )

    def event_pages(
        self, *, cursor: str | None = None, limit: int = 100, max_pages: int = 10
    ) -> Iterator[EventPage]:
        for page in self._workflow._client.event_pages(
            self.id, cursor=cursor, limit=limit, max_pages=max_pages
        ):
            yield self._check_event_release(page)

    def trace(
        self, receipt_id: str | None = None, *, max_depth: int = 8, max_receipts: int = 64
    ) -> EvidenceTrace:
        run = self.inspect()
        if receipt_id is None:
            if run.result is not None:
                receipt_id = run.result.receipt_id
            else:
                receipt_id = next(
                    (step.receipt_id for step in reversed(run.steps) if step.receipt_id), None
                )
            if receipt_id is None:
                return EvidenceTrace()
        if receipt_id not in run.receipts.values():
            raise ValueError("Choose a receipt from this run.")
        trace = self._workflow._client.trace_evidence(
            self.id, receipt_id, max_depth=max_depth, max_receipts=max_receipts
        )
        if any(
            receipt.run_id != run.id
            or receipt.release_digest != run.release_digest
            or run.receipts.get(receipt.node_id) != receipt.id
            for receipt in trace.receipts
        ):
            raise StudioRequestError("The trace did not match the pinned run and release.")
        for receipt in trace.receipts:
            self._workflow._validate_pinned_receipt(receipt)
        if run.result is not None and run.result.receipt_id == receipt_id:
            root = trace.receipts[0]
            if root.operation_id != "publish" or digest(root.payload) != digest(run.result.fields):
                raise StudioRequestError("The receipt did not match the published result.")
        return trace
