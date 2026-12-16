"""Small HTTP SDK: the same API used by the visual studio. No credential discovery."""

import hashlib
import re
import time
from collections.abc import Callable, Iterator
from copy import deepcopy
from functools import wraps
from types import TracebackType
from typing import Any, Protocol, Self, cast
from uuid import uuid4

from pydantic import BaseModel, Field, ValidationError, model_validator

from .bundles import ConnectorPack, WorkflowBundle
from .certified_authoring import (
    CaseConfirmInput,
    CaseEvidence,
    CasePanel,
    CaseRunInput,
    CreateTypeWorkflow,
    ExampleCase,
    PricingCaseRunInput,
)
from .certified_types import CertifiedType, Label
from .contracts import (
    Name,
    Operation,
    TypePin,
    Wire,
    Workflow,
    comparison_key,
    encoded,
    loads_document,
    safe_field,
)
from .errors import StudioRequestError, StudioWaitTimeout, _diagnostic
from .event_models import EventPage
from .event_observation import _check_event_page, _event_query, _EventPages
from .instrumentation import Instrumentation, _measure, _TraceFields
from .list_iterators import Collections
from .logic_contract import (
    LOGIC_ARTIFACT_MAX_BYTES,
    FrozenLogic,
    definition_digest,
    validate_definition_shape,
)
from .logic_records import (
    ImportComparisons,
    LogicAcknowledgement,
    LogicBatchReport,
    LogicDraft,
    LogicDraftWrite,
    LogicProposalReport,
    LogicRevision,
    LogicSharedSummary,
    LogicTestReport,
    LogicTestRequest,
    LogicUsage,
    SourceFormat,
    Visibility,
)
from .models import (
    AcceptedRequest,
    Evidence,
    GiveUpRequest,
    RequestStatus,
    RunView,
    UnacceptedRequest,
)
from .observation import EvidenceTrace, _EvidenceWalk, _Observation
from .person_sign_in import PersonSignIn, PersonTransport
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
from .transports import ApplicationTransport, LoopbackTransport, _ApplicationNotSent

__all__ = ["Client", "OfferedType", "StudioRequestError", "StudioWaitTimeout", "Transport"]


# A standby answers writes with 503 not_writer and a one-second retry time (06-SPECS 2.2).
_STANDBY_ATTEMPTS = 30
_standby_sleep = time.sleep


class Transport(Protocol):
    def request(
        self, method: str, url: str, *, json: Any, headers: dict[str, str], follow_redirects: bool
    ) -> Any: ...


def _mutation[**Params, Result](method: Callable[Params, Result]) -> Callable[Params, Result]:
    @wraps(method)
    def wrapped(*args: Params.args, **kwargs: Params.kwargs) -> Result:
        try:
            return method(*args, **kwargs)
        except StudioRequestError as error:
            error.mark_dispatched()
            raise

    return wrapped


def _identifier(value: Any, pattern: str = r"[a-z][a-z0-9_.-]{0,63}") -> str:
    if not isinstance(value, str) or re.fullmatch(pattern, value) is None:
        raise ValueError("Invalid Studio identifier.")
    return value


def _run_request_key(key: str | None, *, recovery: bool) -> str:
    if key is None:
        if recovery:
            raise ValueError("A recovery submission requires the original request key.")
        return uuid4().hex
    return _identifier(key, r"[A-Za-z0-9_-]{8,80}")


_DRAFT = {"spec": dict, "revision": int, "saved_at": str}
_OPERATION = {"operation": dict, "status": str}
_RELEASE = {"id": str, "workflow_id": str, "version": int, "digest": str}
_HISTORY = {"id": str, "status": str, "workflow_name": str}
Shape = dict[str, Any]


def _record(value: Any, shape: Shape) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(
        key in value and type(value[key]) in (kind if isinstance(kind, tuple) else (kind,))
        for key, kind in shape.items()
    ):
        raise StudioRequestError("Invalid Studio response shape.")
    return value


def _expect_identity(record: dict[str, Any], key: str, expected: str) -> None:
    if record.get(key) != expected:
        raise StudioRequestError("The Studio response did not match the requested item.")


def _read_model[Model: BaseModel](model: type[Model], value: Any) -> Model:
    try:
        return model.model_validate(value)
    except (ValueError, TypeError, RecursionError):
        pass
    raise StudioRequestError("Invalid Studio response shape or state.")


def _authoring_input[Model: BaseModel](model: type[Model], value: object) -> Model:
    try:
        return model.model_validate(value)
    except ValidationError as error:
        parts = error.errors(include_input=False, include_url=False)[0]["loc"]
        fields = {
            "id",
            "name",
            "optional",
            "revision",
            "cases",
            "form",
            "inputs",
            "expected",
            "action",
            "expected_outcome",
            "expected_route",
            "results_digest",
            "summary_digest",
        }
        path = (
            ".".join(
                str(part) if isinstance(part, int) or part in fields else "field" for part in parts
            )
            or "document"
        )
        raise StudioRequestError(
            f"Check {path} in the authoring input.",
            code="invalid_request",
            outcome="not_sent",
            field=path,
        ) from None


def _logic_path(logic_id: str) -> str:
    return f"/api/logic/definitions/{_identifier(logic_id)}"


def _logic_records(value: Any) -> list[Any]:
    if type(value) is not list:
        raise StudioRequestError("Invalid Studio logic response.")
    return value


def _read_frozen(
    value: Any, logic_id: str | None = None, version: int | None = None
) -> FrozenLogic:
    try:
        record = FrozenLogic.model_validate(value)
        if (logic_id is None or record.id == logic_id) and (
            version is None or record.version == version
        ):
            return record
    except (ValueError, TypeError, RecursionError):
        pass
    raise StudioRequestError("Invalid Studio logic version response.")


def _diagnostic_locations(body: Any) -> tuple[set[str], set[str]]:
    if type(body) is not dict:
        return set(), set()
    spec = body.get("spec", body)
    if type(spec) is not dict:
        return set(), set()
    raw_inputs = spec.get("inputs")
    fields: set[str] = set()
    if type(raw_inputs) is dict:
        fields.update(key for key in raw_inputs if type(key) is str and safe_field(key))
    elif type(raw_inputs) is list:
        fields.update(
            item["name"]
            for item in raw_inputs
            if type(item) is dict and type(item.get("name")) is str and safe_field(item["name"])
        )
    nodes: set[str] = set()
    raw_nodes = spec.get("nodes")
    if type(raw_nodes) is list:
        for node in raw_nodes:
            if type(node) is not dict:
                continue
            node_id = node.get("id")
            if type(node_id) is str and re.fullmatch(r"[a-z][a-z0-9_.-]{0,63}", node_id):
                nodes.add(node_id)
            bindings = node.get("bindings")
            if type(bindings) is dict:
                fields.update(key for key in bindings if type(key) is str and safe_field(key))
    return fields, nodes


def _request_inputs_key(inputs: dict[str, Any]) -> str:
    try:
        return comparison_key(inputs)
    except (ValueError, TypeError, RecursionError):
        pass
    raise StudioRequestError(
        "Invalid Studio run inputs.", code="invalid_inputs", outcome="not_sent"
    )


def _run_trace(run: RunView) -> _TraceFields:
    fields: _TraceFields = {"run_id": run.id, "release_id": run.release_id, "status": run.status}
    if run.steps:
        fields["step_id"] = run.steps[-1].node_id
    return fields


class OfferedType(Wire):
    """A version offered by Studio. Workspace approvals are checked separately."""

    id: Name
    version: int = Field(ge=1, lt=2**31)
    workflow_id: Name | None
    label: Label
    noun: Label
    description: str = Field(max_length=400)
    pin: TypePin

    @model_validator(mode="after")
    def matches_pin(self) -> Self:
        if (self.id, self.version) != (self.pin.id, self.pin.version):
            raise ValueError("The offered type must match its pin.")
        return self


def _type_path(type_id: str, version: int | None, suffix: str = "") -> str:
    path = f"/api/workflow-types/{_identifier(type_id)}{suffix}"
    if version is None:
        return path
    if type(version) is not int or not 1 <= version < 2**31:
        raise ValueError("Choose a positive certified type version.")
    return f"{path}?version={version}"


class Client(Collections):
    def __init__(self, transport: Transport, *, instrumentation: Instrumentation | None = None):
        self.transport = transport
        self._instrumentation = instrumentation
        self._owned_transport: LoopbackTransport | PersonTransport | None = None
        self._closed = False
        if self.uses_application_identity:
            self.csrf = ""
            return
        session = self._object("GET", "/api/session", {"csrf": str})
        self.csrf = session["csrf"]
        if isinstance(transport, PersonTransport) and transport.is_token_session(session):
            return
        if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", self.csrf) is None:
            raise StudioRequestError("Invalid Studio session response.")

    @property
    def uses_application_identity(self) -> bool:
        return isinstance(self.transport, ApplicationTransport)

    @classmethod
    def application(
        cls,
        base_url: str,
        token: Callable[[], str],
        *,
        timeout: float = 5,
        allow_insecure_loopback: bool = False,
    ) -> Self:
        """Connect using the application's access token for the Studio API audience."""
        return cls(
            ApplicationTransport(
                base_url, token, timeout=timeout, allow_insecure_loopback=allow_insecure_loopback
            )
        )

    @classmethod
    def loopback(
        cls,
        base_url: str,
        *,
        timeout: float | None = None,
        instrumentation: Instrumentation | None = None,
    ) -> Self:
        transport = LoopbackTransport(base_url, timeout=timeout)
        try:
            client = (
                cls(transport)
                if instrumentation is None
                else cls(transport, instrumentation=instrumentation)
            )
        except BaseException:
            transport.close()
            raise
        client._owned_transport = transport
        return client

    @classmethod
    def login(
        cls,
        origin: str,
        config: PersonSignIn,
        *,
        timeout: float = 120,
        request_timeout: float | None = None,
    ) -> Self:
        """Sign in to development as a person, keeping the token in this client."""
        transport = PersonTransport.login(
            origin, config, timeout=timeout, request_timeout=request_timeout
        )
        try:
            client = cls(transport)
        except BaseException:
            transport.close()
            raise
        client._owned_transport = transport
        return client

    def close(self) -> None:
        self._closed = True
        self.csrf = ""
        if self._owned_transport is not None:
            self._owned_transport.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_value: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        self.close()

    def _call(self, method: str, path: str, body: Any = None) -> Any:
        """Send once; while a standby answers ``not_writer``, wait its retry time and repeat.

        A standby refuses before anything changes, so repeating is safe; a request key or
        the version a change was based on keeps the repeat from landing twice.
        """
        for attempt in range(_STANDBY_ATTEMPTS):
            try:
                return self._call_once(method, path, body)
            except StudioRequestError as error:
                wait = getattr(error, "_standby_retry", None)
                if wait is None or attempt == _STANDBY_ATTEMPTS - 1:
                    raise
                _standby_sleep(wait)
        raise AssertionError("unreachable")

    def _call_once(self, method: str, path: str, body: Any = None) -> Any:
        if self._closed:
            raise StudioRequestError(
                "The Studio client is closed.", code="client_closed", outcome="not_sent"
            )
        write = (
            method != "GET"
            and path
            not in {
                "/api/validate",
                "/api/imports/preview",
                "/api/logic/validate",
                "/api/logic/import/preview",
                "/api/logic/assistance/import",
                "/api/logic/assistance/test",
            }
            and not (path.startswith("/api/logic/definitions/") and path.endswith("/test"))
        )
        fields, nodes = _diagnostic_locations(body)
        status: int | None = None
        received = decoded = transport_closed = application_not_sent = False
        value: Any = None
        try:
            response = self.transport.request(
                method,
                path,
                json=body,
                headers={"x-studio-csrf": getattr(self, "csrf", "")},
                follow_redirects=False,
            )
            received = True
            candidate = response.status_code
            if type(candidate) is int and 100 <= candidate <= 599:
                status = candidate
                value = response.json()
                decoded = True
        except _ApplicationNotSent:
            application_not_sent = not received and self.uses_application_identity
        except StudioRequestError as transport_error:
            transport_closed = (
                not received
                and type(transport_error.outcome) is str
                and transport_error.outcome == "not_sent"
                and type(transport_error.code) is str
                and transport_error.code == "client_closed"
            )
        except Exception:
            pass
        if application_not_sent:
            raise _ApplicationNotSent()
        if transport_closed:
            raise StudioRequestError(
                "The Studio transport is closed.", code="client_closed", outcome="not_sent"
            )
        if status is not None:
            if not 200 <= status < 300:
                error = _diagnostic(
                    status, value, write=write, fields=fields, nodes=nodes, path=path
                )
                retry = value.get("retry_after_seconds") if type(value) is dict else None
                if error.code == "not_writer" and type(retry) is int and 0 < retry <= 60:
                    error._standby_retry = retry  # type: ignore[attr-defined]
                raise error
            if decoded:
                return value
        code = "invalid_response" if received else "transport_error"
        error = StudioRequestError(
            "Studio request failed. Inspect local history before retrying.",
            status_code=status,
            code=code,
        )
        if write:
            error.mark_dispatched()
        raise error

    def _object(self, method: str, path: str, shape: Shape, body: Any = None) -> dict[str, Any]:
        return _record(self._call(method, path, body), shape)

    def _list(self, path: str, shape: Shape) -> list[dict[str, Any]]:
        value = self._call("GET", path)
        if not isinstance(value, list):
            raise StudioRequestError("Invalid Studio response shape.")
        return [_record(item, shape) for item in value]

    def workflows(self) -> list[DraftResponse]:
        return list(self.iter_workflows())

    def catalog(self) -> list[CatalogResponse]:
        return cast(list[CatalogResponse], self._list("/api/catalog", _OPERATION))

    @_mutation
    def register(self, operation: dict[str, Any] | Operation) -> OperationResponse:
        if isinstance(operation, Operation):
            operation = operation.model_dump()
        operation_id = _identifier(operation.get("id"))
        record = self._object("POST", "/api/operations", _OPERATION, operation)
        _expect_identity(record["operation"], "id", operation_id)
        _expect_identity(record, "status", "draft")
        _read_model(Operation, record["operation"])
        return cast(OperationResponse, record)

    @_mutation
    def register_connector(self, pack: ConnectorPack) -> ConnectorResponse:
        record = self._object(
            "POST",
            "/api/connectors",
            {"id": str, "version": str, "operations": list, "status": str},
            pack.model_dump(),
        )
        _expect_identity(record, "id", pack.id)
        _expect_identity(record, "version", pack.version)
        if record["operations"] != [op.id for op in pack.operations] or record["status"] != "draft":
            raise StudioRequestError("Invalid Studio connector response.")
        return cast(ConnectorResponse, record)

    def preview_import(self, document: str) -> ImportPreviewResponse:
        try:
            raw = loads_document(document, max_bytes=LOGIC_ARTIFACT_MAX_BYTES, max_depth=64)
        except ValueError:
            raw = {}
        path = "/api/imports/preview"
        body: dict[str, Any] = {"document": document}
        if raw.get("version") == 2:
            bundle = WorkflowBundle.model_validate(raw)
            path = "/api/logic/import/preview"
            body = {"document": bundle.model_dump(mode="json")}
        return cast(
            ImportPreviewResponse,
            self._object(
                "POST",
                path,
                {"workflow": dict, "operations": list, "valid": bool, "issues": list},
                body,
            ),
        )

    @_mutation
    def import_bundle(self, bundle: WorkflowBundle) -> DraftResponse:
        if bundle.version == 2:
            bundle = WorkflowBundle.model_validate(bundle)
            body = {"document": bundle.model_dump(mode="json")}
            record = self._object("POST", "/api/logic/import", _DRAFT, body)
            imported = _read_model(Workflow, record["spec"])
            if imported.logic_definitions != bundle.content.workflow.logic_definitions:
                raise StudioRequestError(
                    "The imported draft did not match the supplied logic pins."
                )
        else:
            record = self._object("POST", "/api/imports", _DRAFT, {"document": bundle.dumps()})
        _expect_identity(record["spec"], "id", bundle.content.workflow.id)
        if record["revision"] != 1:
            raise StudioRequestError("Invalid Studio draft revision.")
        return cast(DraftResponse, record)

    def logic_import_comparisons(self, draft: DraftResponse) -> ImportComparisons:
        workflow = Workflow.model_validate(draft["spec"])
        path = f"/api/logic/workflows/{_identifier(workflow.id)}/qualify"
        result = _read_model(ImportComparisons, self._call("GET", path))
        if result.revision != draft["revision"] or any(
            item.digest not in workflow.logic_definitions
            or workflow.logic_definitions[item.digest].id != item.id
            or workflow.logic_definitions[item.digest].version != item.version
            for item in result.comparisons
        ):
            raise StudioRequestError("Import comparisons did not match the saved draft.")
        return result

    @_mutation
    def qualify_logic_import(
        self,
        draft: DraftResponse,
        *,
        acknowledgements: dict[str, LogicAcknowledgement] | None = None,
        case_reasons: dict[str, dict[str, str]] | None = None,
    ) -> list[FrozenLogic]:
        workflow = Workflow.model_validate(draft["spec"])
        if (
            workflow.schema_version != 4
            or type(draft["revision"]) is not int
            or draft["revision"] < 1
        ):
            raise ValueError("Supply a saved logic workflow revision.")
        pins = workflow.logic_definitions
        acks = {
            key: LogicAcknowledgement.model_validate(value).model_dump()
            for key, value in (acknowledgements or {}).items()
        }
        if any(key not in pins or value["digest"] != key for key, value in acks.items()):
            raise ValueError("Qualification acknowledgements must match exact logic pins.")
        path = f"/api/logic/workflows/{_identifier(workflow.id)}/qualify"
        payload: dict[str, Any] = {"revision": draft["revision"], "acknowledgements": acks}
        if case_reasons is not None:
            if len(encoded(case_reasons)) > 256 * 1024:
                raise ValueError("Import case reasons exceed the canonical byte limit.")
            if any(
                key not in pins
                or type(reasons) is not dict
                or len(reasons) > 100
                or any(
                    type(reason) is not str or not reason.strip() or len(reason) > 1000
                    for reason in reasons.values()
                )
                for key, reasons in case_reasons.items()
            ):
                raise ValueError("Case reasons must identify changed cases on an exact pin.")
            payload["case_reasons"] = case_reasons
        records = _logic_records(self._call("POST", path, payload))
        frozen = [_read_frozen(item) for item in records]
        if len(frozen) != len(pins) or {item.digest: item for item in frozen} != pins:
            raise StudioRequestError("Qualification response did not match the saved draft pins.")
        return frozen

    def logic_definitions(self) -> list[LogicDraft | LogicSharedSummary]:
        records = _logic_records(self._call("GET", "/api/logic/definitions"))
        return [
            _read_model(LogicDraft, item)
            if type(item) is dict and "revision" in item
            else _read_model(LogicSharedSummary, item)
            for item in records
        ]

    def get_logic_definition(self, logic_id: str) -> LogicDraft:
        record = _read_model(LogicDraft, self._call("GET", _logic_path(logic_id)))
        if record.id != logic_id:
            raise StudioRequestError("The Studio logic definition did not match.")
        return record

    @_mutation
    def save_logic_definition(
        self,
        definition: dict[str, Any],
        *,
        revision: int,
        visibility: Visibility,
        workflow_id: str | None = None,
        case_reasons: dict[str, str] | None = None,
    ) -> LogicDraft:
        body = LogicDraftWrite(
            definition=definition,
            revision=revision,
            visibility=visibility,
            workflow_id=workflow_id,
            case_reasons=case_reasons or {},
        )
        logic_id = body.definition["id"]
        record = _read_model(
            LogicDraft, self._call("PUT", _logic_path(logic_id), body.model_dump(mode="json"))
        )
        if (
            record.id != logic_id
            or record.revision != revision + 1
            or record.visibility != visibility
            or record.workflow_id != workflow_id
            or record.definition != definition
            or record.case_reasons != body.case_reasons
        ):
            raise StudioRequestError("The saved Studio logic did not match the request.")
        return record

    def test_logic_definition(
        self,
        logic_id: str,
        *,
        revision: int,
        digest: str,
        cases: list[dict[str, Any]] | None = None,
    ) -> LogicTestReport:
        body = LogicTestRequest(revision=revision, digest=digest, cases=cases)
        path = f"{_logic_path(logic_id)}/test"
        report = _read_model(
            LogicTestReport, self._call("POST", path, body.model_dump(exclude_none=True))
        )
        if report.revision != revision or report.digest != digest:
            raise StudioRequestError("The Studio logic test did not match the requested revision.")
        return report

    @_mutation
    def publish_logic_definition(
        self,
        logic_id: str,
        *,
        revision: int,
        digest: str,
        acknowledgement: LogicAcknowledgement | None = None,
    ) -> FrozenLogic:
        body = LogicRevision(revision=revision, digest=digest).model_dump()
        if acknowledgement is not None:
            acknowledgement = LogicAcknowledgement.model_validate(acknowledgement)
            if acknowledgement.digest != digest:
                raise ValueError("Qualification acknowledgement must match the definition digest.")
            body["acknowledgement"] = acknowledgement.model_dump()
        path = f"{_logic_path(logic_id)}/publish"
        frozen = _read_frozen(self._call("POST", path, body), logic_id)
        if frozen.digest != digest:
            raise StudioRequestError("The published logic did not match the requested digest.")
        return frozen

    def logic_versions(self, logic_id: str) -> list[FrozenLogic]:
        records = _logic_records(self._call("GET", f"{_logic_path(logic_id)}/versions"))
        versions = [_read_frozen(item, logic_id) for item in records]
        if len({item.version for item in versions}) != len(versions):
            raise StudioRequestError("Studio logic versions must be unique.")
        return versions

    def get_logic_version(self, logic_id: str, version: int) -> FrozenLogic:
        if type(version) is not int or not 1 <= version <= 2**53 - 1:
            raise ValueError("Use a positive logic version.")
        path = f"{_logic_path(logic_id)}/versions/{version}"
        return _read_frozen(self._call("GET", path), logic_id, version)

    def logic_usage(self, logic_id: str) -> list[LogicUsage]:
        records = _logic_records(self._call("GET", f"{_logic_path(logic_id)}/usage"))
        return [_read_model(LogicUsage, item) for item in records]

    def _read_logic_proposal(
        self,
        path: str,
        definition: dict[str, Any],
        source: str,
        body: dict[str, Any],
        provider: str | None,
    ) -> LogicProposalReport:
        source_bytes = source.encode("utf-8")
        if not 1 <= len(source_bytes) <= 65536:
            raise ValueError("Use a source between 1 and 65,536 encoded bytes.")
        base = definition_digest(definition)
        report = _read_model(LogicProposalReport, self._call("POST", path, body))
        if (
            report.base_digest != base
            or report.provider != provider
            or report.source_digest != hashlib.sha256(source_bytes).hexdigest()
            or report.proposal is not None
            and (
                report.proposal["id"] != definition.get("id")
                or definition_digest({"cases": report.proposal["cases"]})
                != definition_digest({"cases": definition.get("cases")})
            )
        ):
            raise StudioRequestError(
                "The proposal did not match the supplied definition and source."
            )
        return report

    def preview_logic_source(
        self,
        definition: dict[str, Any],
        *,
        format: SourceFormat,
        source: str,
        mapping: dict[str, Any],
    ) -> LogicProposalReport:
        if format not in ("csv_table", "json_table", "spreadsheet_formula"):
            raise ValueError("Use a supported logic source format.")
        body = {"definition": definition, "format": format, "source": source, "mapping": mapping}
        return self._read_logic_proposal(
            "/api/logic/assistance/import", definition, source, body, None
        )

    def test_logic_proposal(self, definition: dict[str, Any]) -> LogicBatchReport:
        validate_definition_shape(definition)
        return _read_model(
            LogicBatchReport,
            self._call("POST", "/api/logic/assistance/test", {"definition": definition}),
        )

    def export_bundle(self, workflow_id: str) -> WorkflowBundle:
        workflow_id = _identifier(workflow_id)
        value = self._call("GET", f"/api/workflows/{workflow_id}/bundle")
        try:
            bundle = WorkflowBundle.model_validate(value)
            if bundle.content.workflow.id != workflow_id:
                raise ValueError("Mismatched workflow.")
            return bundle
        except (ValueError, TypeError, RecursionError):
            raise StudioRequestError("Invalid Studio bundle response.") from None

    @_mutation
    def approve(self, operation_id: str) -> OperationResponse:
        operation_id = _identifier(operation_id)
        record = self._object("POST", f"/api/operations/{operation_id}/approve", _OPERATION, {})
        _expect_identity(record["operation"], "id", operation_id)
        _expect_identity(record, "status", "approved")
        _read_model(Operation, record["operation"])
        return cast(OperationResponse, record)

    def history(self) -> list[HistoryResponse]:
        return list(self.iter_history())

    def inspect(self, run_id: str) -> dict[str, Any]:
        return self._inspect(run_id)[0]

    def _inspect(self, run_id: str) -> tuple[dict[str, Any], RunView]:
        run_id = _identifier(run_id, r"run_[a-f0-9]{24}")
        run = self._call("GET", f"/api/runs/{run_id}")
        view = _read_model(RunView, run)
        _expect_identity(run, "id", run_id)
        return run, view

    def validate(self, spec: dict[str, Any] | Workflow) -> ValidationResponse:
        if isinstance(spec, Workflow):
            spec = spec.model_dump()
        path = "/api/validate"
        if spec.get("schema_version") == 4:
            spec = Workflow.model_validate(spec).model_dump(mode="json")
            path = "/api/logic/validate"
        return cast(
            ValidationResponse,
            self._object("POST", path, {"valid": bool, "issues": list}, spec),
        )

    @_mutation
    def save(self, spec: dict[str, Any] | Workflow, revision: int) -> DraftResponse:
        if isinstance(spec, Workflow):
            spec = spec.model_dump()
        workflow_id = _identifier(spec.get("id"))
        base = "/api/workflows"
        if spec.get("schema_version") == 4:
            spec = Workflow.model_validate(spec).model_dump(mode="json")
            base = "/api/logic/workflows"
        draft = self._object(
            "PUT", f"{base}/{workflow_id}", _DRAFT, {"spec": spec, "revision": revision}
        )
        if base == "/api/logic/workflows":
            _read_model(Workflow, draft["spec"])
        _expect_identity(draft["spec"], "id", workflow_id)
        if draft["revision"] != revision + 1:
            raise StudioRequestError("Invalid Studio draft revision.")
        return cast(DraftResponse, draft)

    def types(self) -> list[OfferedType]:
        """List the certified type versions and any reserved workflow IDs in this Studio."""
        rows = self._call("GET", "/api/workflow-types")
        if not isinstance(rows, list):
            raise StudioRequestError("Invalid Studio type list.")
        offered = [_read_model(OfferedType, row) for row in rows]
        if len({(item.id, item.version) for item in offered}) != len(offered):
            raise StudioRequestError("Duplicate Studio type version.")
        return offered

    def get_type(self, type_id: str, *, version: int | None = None) -> CertifiedType:
        """Read an exact, digest-checked definition or the Studio's original default."""
        record = self._object(
            "GET", _type_path(type_id, version), {"definition": dict, "pin": dict}
        )
        kind = _read_model(CertifiedType, record["definition"])
        if (
            kind.id != type_id
            or (version is not None and kind.version != version)
            or kind.pin() != _read_model(TypePin, record["pin"])
        ):
            raise StudioRequestError("The Studio definition did not match the requested type.")
        return kind

    @_mutation
    def create_from_type(
        self,
        type_id: str,
        workflow_id: str,
        name: str,
        *,
        optional: list[str] | None = None,
        version: int | None = None,
    ) -> DraftResponse:
        path = _type_path(type_id, version, "/workflows")
        body = _authoring_input(
            CreateTypeWorkflow, {"id": workflow_id, "name": name, "optional": optional or []}
        )
        draft = self._object("POST", path, _DRAFT, body.model_dump())
        _expect_identity(draft["spec"], "id", workflow_id)
        spec = _read_model(Workflow, draft["spec"])
        if (
            draft["revision"] != 1
            or spec.certified_type is None
            or spec.certified_type.id != type_id
            or (version is not None and spec.certified_type.version != version)
        ):
            raise StudioRequestError("The Studio draft did not match the requested type.")
        return cast(DraftResponse, draft)

    def _case_panel(
        self, method: str, path: str, workflow_id: str, revision: int, body: Any = None
    ) -> CasePanel:
        panel = _read_model(CasePanel, self._call(method, path, body))
        if panel.workflow_id != workflow_id or panel.revision != revision:
            raise StudioRequestError(
                "The Studio response did not match the requested draft revision."
            )
        if panel.run is not None and panel.run.revision != revision:
            raise StudioRequestError("The Studio returned a case run from another revision.")
        return panel

    def read_cases(self, workflow_id: str, revision: int) -> CasePanel:
        workflow_id = _identifier(workflow_id)
        if type(revision) is not int or revision < 1:
            raise StudioRequestError(
                "Check revision.", code="invalid_request", outcome="not_sent", field="revision"
            )
        return self._case_panel(
            "GET", f"/api/workflows/{workflow_id}/cases?revision={revision}", workflow_id, revision
        )

    @_mutation
    def run_cases(
        self, workflow_id: str, revision: int, cases: list[ExampleCase] | list[dict[str, Any]]
    ) -> CasePanel:
        workflow_id = _identifier(workflow_id)
        if type(cases) is list and any(
            isinstance(case, dict) and "expected_route" in case for case in cases
        ):
            payload = _authoring_input(
                PricingCaseRunInput, {"revision": revision, "cases": cases}
            ).model_dump()
        else:
            payload = _authoring_input(
                CaseRunInput, {"revision": revision, "cases": cases}
            ).model_dump()
        return self._case_panel(
            "POST",
            f"/api/workflows/{workflow_id}/cases/test",
            workflow_id,
            revision,
            payload,
        )

    @_mutation
    def confirm_cases(self, workflow_id: str, panel: CasePanel) -> CasePanel:
        workflow_id = _identifier(workflow_id)
        if panel.workflow_id != workflow_id or panel.run is None:
            raise StudioRequestError(
                "Run the example cases for this draft before confirming.",
                code="invalid_request",
                outcome="not_sent",
                field="results_digest",
            )
        body = _authoring_input(
            CaseConfirmInput,
            {
                "revision": panel.revision,
                "results_digest": panel.run.results_digest,
                "summary_digest": panel.summary.get("digest"),
            },
        )
        confirmed = self._case_panel(
            "POST",
            f"/api/workflows/{workflow_id}/cases/confirm",
            workflow_id,
            panel.revision,
            body.model_dump(),
        )
        if (
            confirmed.confirmation is None
            or confirmed.confirmation.results_digest != body.results_digest
            or confirmed.confirmation.summary_digest != body.summary_digest
        ):
            raise StudioRequestError(
                "The Studio did not confirm the requested results and summary."
            )
        return confirmed

    def submit_for_activation(self, workflow_id: str, revision: int) -> ReleaseResponse:
        return self.publish(workflow_id, revision)

    def read_release_evidence(self, release_id: str) -> CaseEvidence:
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        evidence = _read_model(
            CaseEvidence, self._call("GET", f"/api/releases/{release_id}/evidence")
        )
        if (
            evidence.release_id != release_id
            or evidence.run.revision != evidence.revision
            or evidence.confirmation.revision != evidence.revision
            or evidence.confirmation.results_digest != evidence.run.results_digest
            or evidence.confirmation.summary_digest != evidence.summary.get("digest")
        ):
            raise StudioRequestError(
                "The Studio response did not match the requested release evidence."
            )
        return evidence

    @_mutation
    def publish(self, workflow_id: str, revision: int) -> ReleaseResponse:
        workflow_id = _identifier(workflow_id)
        release = self._object(
            "POST", f"/api/workflows/{workflow_id}/publish", _RELEASE, {"revision": revision}
        )
        _expect_identity(release, "workflow_id", workflow_id)
        if (
            re.fullmatch(r"rel_[a-f0-9]{24}", release["id"]) is None
            or re.fullmatch(r"[a-f0-9]{64}", release["digest"]) is None
            or release["version"] < 1
        ):
            raise StudioRequestError("Invalid Studio release response.")
        return cast(ReleaseResponse, release)

    @_mutation
    def activate(self, release_id: str) -> dict[str, Any]:
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        return self._object(
            "POST",
            f"/api/releases/{release_id}/activate",
            {"status": str, "release_digest": str},
            {},
        )

    @_mutation
    def quarantine(self, release_id: str) -> dict[str, Any]:
        """Suspend a version: new requests and review decisions are refused until restored."""
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        return self._object(
            "POST",
            f"/api/releases/{release_id}/quarantine",
            {"status": str, "release_digest": str},
            {},
        )

    @_mutation
    def restore(self, release_id: str) -> dict[str, Any]:
        """Return a suspended version to published; it runs again only after activation."""
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        return self._object(
            "POST",
            f"/api/releases/{release_id}/restore",
            {"status": str, "release_digest": str},
            {},
        )

    def get_release_contract(self, release_id: str) -> ReleaseContract:
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        value = self._call("GET", f"/api/releases/{release_id}/contract")
        contract = _read_model(ReleaseContract, value)
        if contract.release.id != release_id:
            raise StudioRequestError("The Studio release did not match the requested item.")
        return contract

    def run(
        self,
        release_id: str,
        inputs: dict[str, Any],
        key: str | None = None,
        *,
        recovery: bool = False,
    ) -> dict[str, Any]:
        return self._start_run(release_id, inputs, key, recovery=recovery)[0]

    @_mutation
    def _start_run(
        self,
        release_id: str,
        inputs: dict[str, Any],
        key: str | None,
        *,
        durable: bool = False,
        recovery: bool = False,
    ) -> tuple[dict[str, Any], RunView]:
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        request_key = _run_request_key(key, recovery=recovery)
        try:
            snapshot = deepcopy(inputs)
            input_key = _request_inputs_key(snapshot)
            run = self._call(
                "POST",
                "/api/submissions" if durable else "/api/runs",
                {"release_id": release_id, "inputs": snapshot, "idempotency_key": request_key},
            )
            view = _read_model(RunView, run)
            _expect_identity(run, "release_id", release_id)
            if comparison_key(view.inputs) != input_key:
                raise StudioRequestError(
                    "The Studio run response did not match the request inputs."
                )
            return run, view
        except StudioRequestError as error:
            error.request_key = request_key
            error._mark_recovery(recovery)
            raise

    def evidence(self, run_id: str, receipt_id: str) -> dict[str, Any]:
        return self._evidence(run_id, receipt_id)[0]

    def _evidence(self, run_id: str, receipt_id: str) -> tuple[dict[str, Any], Evidence]:
        run_id = _identifier(run_id, r"run_[a-f0-9]{24}")
        receipt_id = _identifier(receipt_id, r"rcp_[a-f0-9]{24}")
        receipt = self._call("GET", f"/api/runs/{run_id}/evidence/{receipt_id}")
        evidence = _read_model(Evidence, receipt)
        _expect_identity(receipt, "id", receipt_id)
        _expect_identity(receipt, "run_id", run_id)
        return receipt, evidence

    def start_run(
        self,
        release_id: str,
        inputs: dict[str, Any],
        key: str | None = None,
        *,
        recovery: bool = False,
    ) -> RunView:
        return self._start_run(release_id, inputs, key, recovery=recovery)[1]

    def get_request_status(self, key: str) -> AcceptedRequest | UnacceptedRequest:
        key = _run_request_key(key, recovery=True)
        result = self._call("GET", f"/api/submissions/by-key/{key}")
        return _read_model(RequestStatus, result).root

    @_mutation
    def give_up_request(self, key: str) -> AcceptedRequest | UnacceptedRequest:
        key = _run_request_key(key, recovery=True)
        result = self._call(
            "POST", "/api/submissions/by-key/give-up", GiveUpRequest(key=key).model_dump()
        )
        status = _read_model(RequestStatus, result).root
        if status.state == "unrecorded":
            raise StudioRequestError("Invalid Studio give-up response.")
        return status

    def get_run(self, run_id: str) -> RunView:
        run_id = _identifier(run_id, r"run_[a-f0-9]{24}")
        return _measure(
            self._instrumentation,
            "get_run",
            lambda: self._inspect(run_id)[1],
            {"run_id": run_id},
            _run_trace,
        )

    def get_evidence(self, run_id: str, receipt_id: str) -> Evidence:
        run_id = _identifier(run_id, r"run_[a-f0-9]{24}")
        return _measure(
            self._instrumentation,
            "get_evidence",
            lambda: self._evidence(run_id, receipt_id)[1],
            {"run_id": run_id},
            lambda evidence: {"step_id": evidence.node_id},
        )

    def submit_run(
        self, release_id: str, inputs: dict[str, Any], key: str, *, recovery: bool = False
    ) -> RunView:
        """Accept durably. Set recovery when resending a key whose admission is unknown."""
        _identifier(key, r"[A-Za-z0-9_-]{8,80}")
        release_id = _identifier(release_id, r"rel_[a-f0-9]{24}")
        return _measure(
            self._instrumentation,
            "submit_run",
            lambda: self._start_run(release_id, inputs, key, durable=True, recovery=recovery)[1],
            {"release_id": release_id},
            _run_trace,
        )

    def get_run_events(
        self, run_id: str, *, cursor: str | None = None, limit: int = 100
    ) -> EventPage:
        """Read one page of retained events without checkpointing or polling."""
        run_id = _identifier(run_id, r"run_[a-f0-9]{24}")
        query = _event_query(cursor, limit)
        return _measure(
            self._instrumentation,
            "get_run_events",
            lambda: self._read_events(run_id, cursor, limit, query),
            {"run_id": run_id},
            lambda page: {
                "release_id": page.release_id,
                "status": page.events[-1].status if page.events else "ok",
            },
        )

    def _read_events(self, run_id: str, cursor: str | None, limit: int, query: str) -> EventPage:
        page = _read_model(EventPage, self._call("GET", f"/api/runs/{run_id}/events?{query}"))
        _check_event_page(page, run_id, cursor, limit)
        return page

    def event_pages(
        self,
        run_id: str,
        *,
        cursor: str | None = None,
        limit: int = 100,
        max_pages: int = 10,
    ) -> Iterator[EventPage]:
        """Yield bounded, contiguous pages. The application decides when to save a cursor."""
        _event_query(cursor, limit)
        progress = _EventPages(cursor, max_pages)
        for _ in range(max_pages):
            page = self.get_run_events(run_id, cursor=progress.cursor, limit=limit)
            progress.accept(page)
            has_more = page.has_more
            yield page
            if not has_more:
                return

    def watch_run(
        self,
        run_id: str,
        *,
        timeout: float = 30,
        interval: float = 0.2,
        max_polls: int = 150,
    ) -> Iterator[RunView]:
        """Yield changed snapshots until a settled state or an observation limit."""
        _identifier(run_id, r"run_[a-f0-9]{24}")
        observation = _Observation(run_id, timeout, interval, max_polls)
        while True:
            run = self.get_run(run_id)
            if observation.accept(run):
                yield run
            if observation.settled:
                return
            time.sleep(observation.delay())
            observation.check_deadline()

    def wait_for_run(self, run_id: str, *, timeout: float = 30, interval: float = 0.2) -> RunView:
        """Poll only. Timeout and transport failure never resubmit or cancel the run."""
        latest = None
        for run in self.watch_run(run_id, timeout=timeout, interval=interval, max_polls=30_001):
            latest = run
        assert latest is not None
        return latest

    def trace_evidence(
        self,
        run_id: str,
        receipt_id: str,
        *,
        max_depth: int = 8,
        max_receipts: int = 64,
    ) -> EvidenceTrace:
        """Read verified receipt lineage within explicit depth and count limits."""
        _identifier(run_id, r"run_[a-f0-9]{24}")
        _identifier(receipt_id, r"rcp_[a-f0-9]{24}")
        walk = _EvidenceWalk(receipt_id, max_depth, max_receipts)
        while walk.pending:
            current, depth = walk.pending.popleft()
            walk.accept(self.get_evidence(run_id, current), depth)
        return walk.finish()

    @_mutation
    def sign_in_fixture(self, access_code: str, *, expected_subject: str | None = None) -> None:
        """Select a local fixture and optionally require a particular role's identity."""
        record = self._object(
            "POST", "/api/session/identity", {"csrf": str}, {"access_code": access_code}
        )
        csrf = record["csrf"]
        if re.fullmatch(r"[A-Za-z0-9_-]{1,256}", csrf) is None:
            raise StudioRequestError("Invalid Studio session response.")
        if expected_subject is not None and record.get("subject") != expected_subject:
            self.close()
            raise StudioRequestError(
                "The access code belongs to a different local fixture.",
                code="fixture_identity_mismatch",
            )
        self.csrf = csrf

    def reviews(self) -> list[ReviewRecord]:
        return list(self.iter_reviews())

    def get_review(self, review_id: str) -> ReviewRecord:
        review_id = _identifier(review_id, r"rev_[a-f0-9]{24}")
        value = _read_model(ReviewRecord, self._call("GET", f"/api/reviews/{review_id}"))
        if value.packet.id != review_id:
            raise StudioRequestError("Mismatched Studio review.")
        return value

    def decide_review(
        self, review_id: str, request: DecisionRequest, *, recovery: bool = False
    ) -> ReviewRecord:
        review_id = _identifier(review_id, r"rev_[a-f0-9]{24}")
        # Models are mutable. Revalidate and bind the response to the dispatched
        # snapshot, even if caller-owned code changes the original while sending.
        try:
            expected = _read_model(DecisionRequest, request).model_dump()
        except StudioRequestError:
            raise StudioRequestError(
                "Invalid Studio decision request.", code="invalid_request", outcome="not_sent"
            ) from None
        try:
            value = _read_model(
                ReviewRecord,
                self._call("POST", f"/api/reviews/{review_id}/decisions", dict(expected)),
            )
            if (
                value.packet.id != review_id
                or value.packet_digest != expected["packet_digest"]
                or value.decision is None
                or any(getattr(value.decision, key) != item for key, item in expected.items())
            ):
                raise StudioRequestError("Mismatched Studio decision.")
            return value
        except StudioRequestError as error:
            error.mark_dispatched()
            error.request_key = expected["idempotency_key"]
            error._mark_recovery(recovery)
            raise
