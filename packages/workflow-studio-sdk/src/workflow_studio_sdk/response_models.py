"""Dictionary-compatible response annotations for the existing authoring methods."""

from typing import Any, Literal, NotRequired, TypedDict


class DraftResponse(TypedDict):
    authoring_surface: NotRequired[Literal["python", "canvas", "unresolved"]]
    spec: dict[str, Any]
    revision: int
    saved_at: str


class OperationResponse(TypedDict):
    operation: dict[str, Any]
    status: str


class CatalogResponse(OperationResponse):
    request_schema: dict[str, Any]
    response_schema: dict[str, Any]
    endpoint: str


class ConnectorResponse(TypedDict):
    id: str
    version: str
    operations: list[str]
    status: str


class ValidationResponse(TypedDict):
    valid: bool
    issues: list[Any]


class ImportPreviewResponse(ValidationResponse):
    workflow: dict[str, Any]
    operations: list[dict[str, Any]]
    tests: list[dict[str, Any]]
    cases: NotRequired[list[dict[str, Any]]]


class ReleaseResponse(TypedDict):
    id: str
    workflow_id: str
    version: int
    digest: str
    created_at: str
    material: dict[str, Any]


class HistoryResponse(TypedDict):
    id: str
    status: str
    workflow_name: str
    version: int
    created_at: str
    reason: dict[str, str] | None
