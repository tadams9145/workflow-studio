"""Closed, bounded workflow language shared by authoring, API and execution."""

import base64
import hashlib
import json
import math
import re
from datetime import date, datetime
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    PlainValidator,
    SerializerFunctionWrapHandler,
    field_validator,
    model_serializer,
    model_validator,
)

from .logic_contract import FrozenLogic, LogicDigest, LogicPin, ReleaseNumber

if TYPE_CHECKING:
    from .certified_types import CertifiedType

Name = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
Scalar = str | int | float | bool
ReleaseId = Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")]
ReleaseDigest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
ReleaseVersion = Annotated[int, Field(ge=1)]
WireTimestamp = Annotated[
    str,
    Field(
        pattern=(
            r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}"
            r"(?:\.[0-9]{1,6})?(?:Z|[+-][0-9]{2}:[0-5][0-9])$"
        )
    ),
]
_RESERVED = {"__proto__", "prototype", "constructor"}


class Wire(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, revalidate_instances="always"
    )

    @field_validator("schema_version", "version", mode="before", check_fields=False)
    @classmethod
    def strict_version(cls, value: Any) -> Any:
        if isinstance(value, bool) or isinstance(value, float):
            raise ValueError("Use an explicit contract version.")
        return value


class TypePin(Wire):
    """Names the certified type a workflow was built as and the exact definition it used."""

    model_config = ConfigDict(frozen=True)

    id: Name
    version: ReleaseNumber
    digest: ReleaseDigest


class ValueSchema(Wire):
    type: Literal["string", "number", "integer", "boolean", "object", "array"] = "string"
    nullable: bool = False
    enum: Annotated[list[Scalar], Field(max_length=24)] = Field(default_factory=list)
    format: Literal["date", "decimal"] | None = None
    properties: Annotated[list["FieldSpec"], Field(max_length=12)] = Field(default_factory=list)
    items: "ValueSchema | None" = None
    max_items: Annotated[int, Field(ge=1, le=50)] = 50

    @model_validator(mode="after")
    def schema_rules(self) -> "ValueSchema":
        if (self.type == "array") != (self.items is not None):
            raise ValueError("Arrays require an item schema; other types cannot have one.")
        if self.type != "object" and self.properties:
            raise ValueError("Only objects have properties.")
        if self.type != "array" and self.max_items != 50:
            raise ValueError("Only arrays have an item limit.")
        if self.format and self.type != "string":
            raise ValueError("Formats apply to strings.")
        if self.enum and self.type in ("array", "object"):
            raise ValueError("Enums require a scalar schema.")
        fields_map(self.properties)
        seen: set[str] = set()
        for value in self.enum:
            check_value(self, value, enum_check=False)
            key = comparison_key(value)
            if key in seen:
                raise ValueError("Enum values must be unique.")
            seen.add(key)
        check_schema_bounds(self)
        return self


class FieldSpec(ValueSchema):
    name: Name
    required: bool = True

    @model_validator(mode="after")
    def field_rules(self) -> "FieldSpec":
        if self.name in _RESERVED:
            raise ValueError("Reserved field name.")
        return self


def check_schema_bounds(schema: ValueSchema, depth: int = 0) -> int:
    if depth > 4:
        raise ValueError("Schemas support at most four nested levels.")
    count = 1 + sum(check_schema_bounds(f, depth + 1) for f in schema.properties)
    if schema.items:
        count += check_schema_bounds(schema.items, depth + 1)
    if count > 64:
        raise ValueError("Schema has too many fields.")
    return count


def fields_map(fields: list[FieldSpec]) -> dict[str, FieldSpec]:
    result = {f.name: f for f in fields}
    if len(result) != len(fields):
        raise ValueError("Field names must be unique.")
    return result


def check_value(schema: ValueSchema, value: Any, *, enum_check: bool = True) -> None:
    if value is None and schema.nullable:
        return
    types = {
        "string": (str,),
        "integer": (int,),
        "number": (int, float),
        "boolean": (bool,),
        "object": (dict,),
        "array": (list,),
    }
    if type(value) not in types[schema.type]:
        raise ValueError("Payload value does not match its declared type.")
    if isinstance(value, str):
        if len(value) > 2000:
            raise ValueError("String is too long.")
        value.encode("utf-8")
        if schema.format == "date":
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
                raise ValueError("Use an ISO date.")
            date.fromisoformat(value)
        if schema.format == "decimal" and not re.fullmatch(
            r"-?(0|[1-9][0-9]{0,17})\.[0-9]{1,6}", value
        ):
            raise ValueError("Use an exact decimal string with one to six fraction digits.")
    if type(value) in (int, float) and (abs(value) > 2**53 - 1 or not math.isfinite(value)):
        raise ValueError("Number is outside the portable JSON range.")
    if (
        enum_check
        and schema.enum
        and comparison_key(value) not in {comparison_key(v) for v in schema.enum}
    ):
        raise ValueError("Value is not in the declared enum.")
    if schema.type == "object":
        check_payload(schema.properties, value)
    if schema.type == "array":
        if len(value) > schema.max_items:
            raise ValueError("Array is too long.")
        assert schema.items is not None
        for item in value:
            check_value(schema.items, item)


def check_payload(fields: list[FieldSpec], value: dict[str, Any]) -> None:
    schema = fields_map(fields)
    if (
        type(value) is not dict
        or set(value) - set(schema)
        or any(f.required and f.name not in value for f in fields)
    ):
        raise ValueError("Payload fields must match the declared schema.")
    if sum(check_schema_bounds(f) for f in fields) > 64:
        raise ValueError("Schema has too many fields.")
    for key, item in value.items():
        check_value(schema[key], item)
    if len(encoded(value).encode()) > 16000:
        raise ValueError("Payload is too large.")


def legacy_fields(fields: list[FieldSpec]) -> bool:
    return all(
        f.type in ("string", "number", "integer", "boolean")
        and not f.nullable
        and f.required
        and not f.enum
        and f.format is None
        for f in fields
    )


class FixtureCase(Wire):
    inputs: dict[str, Any]
    response: dict[str, Any] | None = None
    error: Literal["fixture_unavailable", "stale_source"] | None = None

    @model_validator(mode="after")
    def one_outcome(self) -> "FixtureCase":
        if (self.response is None) == (self.error is None):
            raise ValueError("A fixture case needs exactly one response or bounded failure.")
        return self


class Operation(Wire):
    schema_version: Literal[1, 2] = 1
    id: Name
    label: Annotated[str, Field(min_length=1, max_length=60)]
    description: Annotated[str, Field(max_length=300)] = ""
    connection: Literal[
        "snowflake-fixture", "azure-function-fixture", "scripted-model", "synthetic-fixture"
    ]
    inputs: Annotated[list[FieldSpec], Field(max_length=12)]
    outputs: Annotated[list[FieldSpec], Field(min_length=1, max_length=12)]
    example_input: dict[str, Any]
    fixture_response: dict[str, Any]
    fixture_cases: Annotated[list[FixtureCase], Field(max_length=12)] = Field(default_factory=list)

    @model_validator(mode="after")
    def check_examples(self) -> "Operation":
        check_payload(self.inputs, self.example_input)
        check_payload(self.outputs, self.fixture_response)
        if self.schema_version == 1 and (
            not legacy_fields(self.inputs + self.outputs)
            or self.fixture_cases
            or self.connection == "synthetic-fixture"
        ):
            raise ValueError("Rich contracts require schema version 2.")
        if self.connection == "scripted-model" and self.id != "model.summary.v1":
            from .certified_types import draft_output

            # Any model operation beyond the built-in one writes an AI draft and nothing else.
            draft_output(self)
        if self.fixture_cases and self.connection != "synthetic-fixture":
            raise ValueError("Cases require a synthetic fixture connector.")
        keys: set[str] = set()
        for case in self.fixture_cases:
            check_payload(self.inputs, case.inputs)
            if case.response is not None:
                check_payload(self.outputs, case.response)
            key = comparison_key(case.inputs)
            if key in keys:
                raise ValueError("Fixture inputs must be unique.")
            keys.add(key)
        return self


class Binding(Wire):
    source: Name
    field: Name
    path: Annotated[list[Name], Field(max_length=4)] = Field(default_factory=list)


class Position(Wire):
    x: Annotated[float, Field(ge=-10000, le=10000)] = 0.0
    y: Annotated[float, Field(ge=-10000, le=10000)] = 0.0


class ReviewPolicy(Wire):
    expires_after_seconds: Annotated[int, Field(ge=60, le=86400)] = 3600
    evidence_max_age_seconds: Annotated[int, Field(ge=60, le=86400)] = 86400


class ChildPin(Wire):
    release_id: ReleaseId
    release_digest: ReleaseDigest


class ExtensionLimits(Wire):
    max_steps: Annotated[int, Field(ge=1, le=256)]
    max_bytes: Annotated[int, Field(ge=1, le=4096)]
    timeout_ms: Annotated[int, Field(ge=1, le=1000)]


ExtensionKind = Literal["wasm_i32", "synthetic_service"]
ExtensionEffect = Literal["pure", "write"]


class Extension(Wire):
    id: Name
    version: ReleaseNumber
    label: Annotated[str, Field(min_length=1, max_length=60)]
    kind: ExtensionKind
    inputs: Annotated[list[FieldSpec], Field(max_length=12)]
    outputs: Annotated[list[FieldSpec], Field(min_length=1, max_length=12)]
    permissions: Annotated[list[str], Field(max_length=1)]
    dependencies: Annotated[list[str], Field(max_length=0)]
    limits: ExtensionLimits
    effect: ExtensionEffect
    implementation: dict[str, Any]

    @model_serializer(mode="wrap")
    def preserve_schema(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        # The extension pin covers explicit as well as omitted field defaults.
        result["inputs"] = [
            field.model_dump(mode="json", exclude_unset=True) for field in self.inputs
        ]
        result["outputs"] = [
            field.model_dump(mode="json", exclude_unset=True) for field in self.outputs
        ]
        return result

    @model_validator(mode="after")
    def contract(self) -> "Extension":
        if any(
            not safe_field(name) for name in (*fields_map(self.inputs), *fields_map(self.outputs))
        ):
            raise ValueError("Extension fields require safe names.")
        if self.kind == "wasm_i32":
            if (
                self.effect != "pure"
                or self.permissions
                or len(self.outputs) != 1
                or any(
                    field.type != "integer"
                    or field.nullable
                    or not field.required
                    or any(
                        type(value) is not int or not -(2**31) <= value < 2**31
                        for value in field.enum
                    )
                    for field in self.inputs + self.outputs
                )
                or self.implementation.keys() != {"module_base64", "export_name"}
                or self.implementation["export_name"] != "run"
            ):
                raise ValueError("Invalid Wasm i32 extension declaration.")
            source = self.implementation["module_base64"]
            if type(source) is not str or len(source) > 4 * ((self.limits.max_bytes + 2) // 3):
                raise ValueError("Wasm module exceeds the declared byte limit.")
            try:
                module = base64.b64decode(source, validate=True)
            except (ValueError, TypeError):
                raise ValueError("Use canonical base64 for the Wasm module.") from None
            if (
                not module
                or len(module) > self.limits.max_bytes
                or base64.b64encode(module).decode() != source
            ):
                raise ValueError("Invalid or oversized Wasm module.")
        elif (
            self.effect != "write"
            or self.permissions != ["synthetic_ledger_write"]
            or self.implementation != {"adapter": "synthetic-ledger/1"}
            or [field.name for field in self.inputs] != ["value"]
            or [field.name for field in self.outputs] != ["confirmation"]
            or any(
                field.type != "string"
                or field.nullable
                or not field.required
                or field.format
                or field.enum
                for field in self.inputs + self.outputs
            )
        ):
            raise ValueError("Invalid synthetic ledger extension declaration.")
        return self


class Node(Wire):
    id: Name
    kind: Literal[
        "operation", "condition", "publish", "review", "logic", "subworkflow", "extension"
    ]
    label: Annotated[str, Field(min_length=1, max_length=60)]
    operation: Name | None = None
    bindings: dict[str, Binding] = Field(default_factory=dict, max_length=12)
    equals: Scalar | None = None
    position: Position = Field(default_factory=Position)
    review: ReviewPolicy | None = None
    logic: LogicPin | None = None
    child: ChildPin | None = None
    extension: LogicPin | None = None

    @model_validator(mode="after")
    def immutable_pins(self) -> "Node":
        for kind, key in (("logic", "logic"), ("subworkflow", "child"), ("extension", "extension")):
            if self.kind == kind:
                if getattr(self, key) is None:
                    raise ValueError("This node requires an immutable dependency pin.")
            elif key in self.model_fields_set:
                raise ValueError("The dependency pin does not match the node kind.")
        return self

    @model_serializer(mode="wrap")
    def portable(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.review is None:
            result.pop("review", None)  # Preserve v1/v2 bundle and release digests.
        for key in ("logic", "child", "extension"):
            if getattr(self, key) is None:
                result.pop(key, None)
        return result


class Edge(Wire):
    source: Name
    target: Name
    port: Literal["next", "yes", "no", "approved"] = "next"


class Workflow(Wire):
    schema_version: Literal[1, 2, 3, 4] = 1
    id: Name
    name: Annotated[str, Field(min_length=1, max_length=80)]
    description: Annotated[str, Field(max_length=400)] = ""
    inputs: Annotated[list[FieldSpec], Field(max_length=12)]
    example_input: dict[str, Any]
    nodes: Annotated[list[Node], Field(min_length=1, max_length=20)]
    edges: Annotated[list[Edge], Field(max_length=30)]
    logic_definitions: Annotated[dict[LogicDigest, FrozenLogic], Field(max_length=20)] = Field(
        default_factory=dict
    )

    child_releases: Annotated[dict[ReleaseDigest, "ReleaseRecord"], Field(max_length=20)] = Field(
        default_factory=dict
    )
    extensions: Annotated[dict[LogicDigest, Extension], Field(max_length=20)] = Field(
        default_factory=dict
    )
    # The certified type this workflow was built as, at any schema version.
    certified_type: TypePin | None = None

    @model_validator(mode="before")
    @classmethod
    def bounded_wire_calls(cls, value: Any) -> Any:
        _bound_wire_tree(value)
        return value

    @model_serializer(mode="wrap")
    def portable(self, handler: SerializerFunctionWrapHandler) -> dict[str, Any]:
        result: dict[str, Any] = handler(self)
        if self.schema_version < 4:
            result.pop("logic_definitions", None)
        for key in ("child_releases", "extensions"):
            if key not in self.model_fields_set:
                result.pop(key, None)
        if self.certified_type is None:
            result.pop("certified_type", None)  # A workflow with no type keeps its digests.
        return result

    @model_validator(mode="after")
    def version_rules(self) -> "Workflow":
        if self.schema_version < 4 and (
            bool({"logic_definitions", "child_releases", "extensions"} & self.model_fields_set)
            or any(n.logic or n.child or n.extension for n in self.nodes)
        ):
            raise ValueError("Logic requires workflow schema version 4.")
        if self.schema_version == 4:
            if "logic_definitions" not in self.model_fields_set:
                raise ValueError("Workflow schema version 4 requires a definition map.")
            self.verify_dependencies()
            pins = [node.logic for node in self.nodes if node.logic is not None]
            if {pin.digest for pin in pins} != self.logic_definitions.keys():
                raise ValueError("Include exactly the logic definitions pinned by the workflow.")
            identities: set[tuple[str, int]] = set()
            for key, item in self.logic_definitions.items():
                identity = (item.id, item.version)
                if key != item.digest or identity in identities:
                    raise ValueError("Logic definition keys and versions must be consistent.")
                identities.add(identity)
            for pin in pins:
                frozen = self.logic_definitions[pin.digest]
                if (pin.id, pin.version) != (frozen.id, frozen.version):
                    raise ValueError("The logic pin does not match its frozen definition.")
        if self.schema_version == 1 and (
            not legacy_fields(self.inputs)
            or any(b.path for n in self.nodes for b in n.bindings.values())
        ):
            raise ValueError("Rich contracts require schema version 2.")
        if (
            any(n.kind == "review" or n.review is not None for n in self.nodes)
            and self.schema_version < 3
        ):
            raise ValueError("Review nodes require schema version 3.")
        return self

    def verify_dependencies(self) -> None:
        if (
            "child_releases" in self.model_fields_set
            and not self.child_releases
            or "extensions" in self.model_fields_set
            and not self.extensions
        ):
            raise ValueError("Omit empty child release and extension maps.")
        used_children = [node.child for node in self.nodes if node.child]
        protected_workflows = ("finance-acr-business-v1", "finance-acr-demo-v1")
        if {pin.release_digest for pin in used_children} != self.child_releases.keys():
            raise ValueError("Include exactly the pinned child releases.")
        for pin in used_children:
            child = self.child_releases[pin.release_digest]
            if child.id != pin.release_id or child.digest != pin.release_digest:
                raise ValueError("Child release pins must match embedded records.")
            if child.workflow_id in protected_workflows or child.material.operations.keys() & {
                "finance.acr.business.assess.v1",
                "finance.acr.business.opa-in-flight.v1",
            }:
                raise ValueError("A protected Finance release cannot be embedded.")
        used_extensions = [node.extension for node in self.nodes if node.extension]
        if {pin.digest for pin in used_extensions} != self.extensions.keys():
            raise ValueError("Include exactly the pinned extensions.")
        for extension_pin in used_extensions:
            extension = self.extensions[extension_pin.digest]
            if (extension_pin.id, extension_pin.version) != (
                extension.id,
                extension.version,
            ) or digest(extension) != extension_pin.digest:
                raise ValueError("Extension pins must match exact embedded content.")
        if self.child_releases or self.extensions:
            self.transitive_workflows()

    def transitive_workflows(
        self, *, team: str | None = None, release_id: str | None = None
    ) -> list["Workflow"]:
        workflows: list[Workflow] = []
        child_ids: dict[str, str] = {}
        logic_ids: dict[tuple[str, int], str] = {}
        logic_versions: dict[str, tuple[str, int]] = {}
        extension_ids: dict[tuple[str, int], str] = {}
        workspace = team
        total = 0

        def walk(spec: Workflow, ancestors: frozenset[str], depth: int) -> None:
            nonlocal workspace, total
            total += len(spec.nodes)
            if depth > 3 or total > 60:
                raise ValueError("Child workflows exceed their depth or expanded node limit.")
            workflows.append(spec)
            for pin in spec.logic_definitions.values():
                identity = (pin.id, pin.version)
                if (
                    logic_ids.setdefault(identity, pin.digest) != pin.digest
                    or logic_versions.setdefault(pin.digest, identity) != identity
                ):
                    raise ValueError("Conflicting frozen logic identities across the workflow.")
            for key, extension in spec.extensions.items():
                if extension_ids.setdefault((extension.id, extension.version), key) != key:
                    raise ValueError("Conflicting extension identities across the workflow.")
            for node in spec.nodes:
                if node.child is None:
                    continue
                child = spec.child_releases[node.child.release_digest]
                if (
                    child.id in ancestors
                    or child_ids.setdefault(child.id, child.digest) != child.digest
                ):
                    raise ValueError("Repeated ancestry or conflicting child release identity.")
                if workspace is None:
                    workspace = child.material.team
                if child.material.team != workspace:
                    raise ValueError("Child releases must use the same workspace.")
                walk(child.material.spec, ancestors | {child.id}, depth + 1)

        walk(self, frozenset({release_id}) if release_id else frozenset(), 0)
        return workflows


class RunRequest(Wire):
    release_id: Annotated[str, Field(pattern=r"^rel_[a-f0-9]{24}$")]
    inputs: dict[str, Any]
    idempotency_key: Annotated[str, Field(pattern=r"^[A-Za-z0-9_-]{8,80}$")]

    @model_validator(mode="after")
    def bounded_inputs(self) -> "RunRequest":
        if len(encoded(self.inputs).encode()) > 16000:
            raise ValueError("Inputs are too large.")
        return self


class Issue(Wire):
    code: str
    message: str
    node_id: str | None = None
    field: str | None = None


class Denied(Exception):
    def __init__(self, code: str, message: str, status: int = 422):
        self.code, self.message, self.status = code, message, status
        super().__init__(code)


def encoded(value: Any) -> str:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="json")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value: Any) -> str:
    return hashlib.sha256(encoded(value).encode()).hexdigest()


def comparison_key(value: Any) -> str:
    """Compare JSON values consistently across clients without changing stored digests."""

    def normalize(item: Any) -> Any:
        if type(item) is float and item.is_integer():
            return int(item)
        if type(item) is dict:
            return {key: normalize(value) for key, value in item.items()}
        if type(item) is list:
            return [normalize(value) for value in item]
        return item

    return encoded(normalize(value))


def json_schema(fields: list[FieldSpec]) -> dict[str, Any]:
    def schema(f: ValueSchema) -> dict[str, Any]:
        result: dict[str, Any] = {"type": [f.type, "null"] if f.nullable else f.type}
        if f.type == "object":
            result.update(json_schema(f.properties))
            result["type"] = ["object", "null"] if f.nullable else "object"
        if f.items:
            result.update(items=schema(f.items), maxItems=f.max_items)
        if f.type == "string":
            result["maxLength"] = 2000
        if f.type in ("number", "integer"):
            result.update(minimum=-(2**53 - 1), maximum=2**53 - 1)
        if f.enum:
            result["enum"] = f.enum + ([None] if f.nullable else [])
        if f.format == "date":
            result["format"] = "date"
        if f.format == "decimal":
            result["pattern"] = r"^-?(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$"
        return result

    return {
        "type": "object",
        "properties": {f.name: schema(f) for f in fields},
        "required": [f.name for f in fields if f.required],
        "additionalProperties": False,
    }


def safe_field(name: str) -> bool:
    return name not in _RESERVED and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", name) is not None


def bound_schema(fields: dict[str, FieldSpec], binding: Binding) -> tuple[FieldSpec, bool]:
    field = fields[binding.field]
    required = field.required
    for part in binding.path:
        if field.type != "object" or field.nullable:
            raise ValueError("Only non-null objects support nested field mappings.")
        field = fields_map(field.properties)[part]
        required = required and field.required
    return field, required


def bound_value(payload: dict[str, Any], binding: Binding) -> tuple[bool, Any]:
    value: Any = payload
    for part in [binding.field, *binding.path]:
        if type(value) is not dict:
            raise ValueError("The mapped source is not an object.")
        if part not in value:
            return False, None
        value = value[part]
    return True, value


def assignable(source: ValueSchema, target: ValueSchema) -> bool:
    if source.type != target.type or source.nullable and not target.nullable:
        return False
    if target.format and source.format != target.format:
        return False
    if target.enum and (
        not source.enum
        or not set(map(comparison_key, source.enum)) <= set(map(comparison_key, target.enum))
    ):
        return False
    if source.type == "array":
        return bool(
            source.items
            and target.items
            and source.max_items <= target.max_items
            and assignable(source.items, target.items)
        )
    if source.type == "object":
        a, b = fields_map(source.properties), fields_map(target.properties)
        return not bool(set(a) - set(b)) and all(
            (name in a and (not f.required or a[name].required) and assignable(a[name], f))
            if f.required or name in a
            else True
            for name, f in b.items()
        )
    return True


def _enforce_json_depth(text: str | bytes, maximum: int) -> None:
    plain = text if isinstance(text, str) else text.decode("utf-8")
    depth = 0
    quoted = escaped = False
    for char in plain:
        if quoted:
            if escaped:
                escaped = False
            elif char == chr(92):
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > maximum:
                raise ValueError("JSON exceeds its nesting limit.")
        elif char in "]}":
            depth -= 1


def loads_document(
    text: str | bytes, *, max_bytes: int = 65536, max_depth: int | None = None
) -> dict[str, Any]:
    """Decode bounded plain JSON, refusing duplicate keys and non-finite numbers."""

    def pairs(items: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in items:
            if key in result or key in _RESERVED:
                raise ValueError("Ambiguous or reserved JSON field.")
            result[key] = value
        return result

    def invalid(_value: str) -> Any:
        raise ValueError("Non-finite JSON value.")

    try:
        if len(text.encode() if isinstance(text, str) else text) > max_bytes:
            raise ValueError("Document is too large.")
        if max_depth is not None:
            _enforce_json_depth(text, max_depth)
        result = json.loads(text, object_pairs_hook=pairs, parse_constant=invalid)
        if type(result) is not dict:
            raise ValueError("Expected a JSON object.")
        encoded(result).encode()
        return result
    except (ValueError, TypeError, RecursionError, UnicodeError):
        raise ValueError("Invalid workflow JSON. Check its size, fields and value types.") from None


def _bound_wire_tree(value: Any, depth: int = 0) -> None:
    if type(value) is not dict:
        return
    children = value.get("child_releases", {})
    if type(children) is not dict:
        return
    if children and (depth >= 3 or len(children) > 20):
        raise ValueError("Child workflow nesting exceeds its limit.")
    for child in children.values():
        if type(child) is dict and type(child.get("material")) is dict:
            _bound_wire_tree(child["material"].get("spec"), depth + 1)


def _carried_type(value: Any) -> Any:
    """Read a carried type definition. The type module builds on this one, so it loads late."""
    if value is None:
        return None
    from .certified_types import CertifiedType

    return CertifiedType.model_validate(value)


def _type_document(kind: Any) -> Any:
    return None if kind is None else kind.document()


def _absent(value: object) -> bool:
    return value is None


if TYPE_CHECKING:
    type CarriedType = CertifiedType | None
else:
    CarriedType = Annotated[
        Any,
        PlainValidator(_carried_type, json_schema_input_type=dict[str, Any] | None),
        PlainSerializer(_type_document, return_type=dict[str, Any] | None),
    ]


class ReleaseMaterial(Wire):
    spec: Workflow
    operations: Annotated[dict[Name, Operation], Field(max_length=20)]
    team: Annotated[str, Field(min_length=1, max_length=128)]
    # The full definition of the certified type the workflow is pinned to, and only then.
    # It is left out when there is none, so a release with no type keeps its digest.
    certified_type: CarriedType = Field(default=None, exclude_if=_absent)

    @model_validator(mode="after")
    def pinned_workflow(self) -> "ReleaseMaterial":
        from .certified_types import carried
        from .validation import validate

        self.spec.transitive_workflows(team=self.team)
        used = {node.operation for node in self.spec.nodes if node.operation}
        if used != set(self.operations) or any(
            key != operation.id for key, operation in self.operations.items()
        ):
            raise ValueError("Include exactly the operations pinned by the workflow.")
        if validate(self.spec, self.operations, types=carried(self.spec, self.certified_type)):
            raise ValueError("The published workflow is invalid for its pinned operations.")
        return self


class ReleaseRecord(Wire):
    id: ReleaseId
    workflow_id: Name
    version: ReleaseVersion
    digest: ReleaseDigest
    material: ReleaseMaterial
    created_at: WireTimestamp

    @field_validator("created_at")
    @classmethod
    def valid_timestamp(cls, value: str) -> str:
        datetime.fromisoformat(value)
        return value

    @model_validator(mode="before")
    @classmethod
    def verify_wire_material(cls, value: Any) -> Any:
        if isinstance(value, dict) and isinstance(value.get("material"), dict):
            _bound_wire_tree(value["material"].get("spec"))
            if digest(value["material"]) != value.get("digest"):
                raise ValueError("The release digest does not match the wire material.")
        return value

    @model_validator(mode="after")
    def verified_release(self) -> "ReleaseRecord":
        self.material.spec.transitive_workflows(team=self.material.team, release_id=self.id)
        if self.material.spec.id != self.workflow_id:
            raise ValueError("The release workflow ID does not match its pinned workflow.")
        if self.material.certified_type is not None and self.version > 2**53 - 1:
            # A release that carries a type is read by every client, and no other client
            # reads a larger whole number exactly.
            raise ValueError("The release version is outside the portable JSON range.")
        if digest(self.material) != self.digest:
            raise ValueError("The release digest does not match the validated material.")
        return self


Workflow.model_rebuild()
