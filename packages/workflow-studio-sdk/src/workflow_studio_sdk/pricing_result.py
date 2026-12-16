"""The approved pricing projection, shared by both type versions and every variant.

The schema version belongs to the certified definition. It is never an additional
field on a stored result. The Pydantic models are also the source of generator fields.
"""

from typing import Annotated, Any, Literal, Self

from pydantic import ConfigDict, Field, model_validator

from .contracts import FieldSpec, ReleaseDigest, Wire

PROJECTION = "pricing-approved-v1"
TRACE_FIELDS = ("resubmission", "packet_digest")
_LEVEL_BY_ROUTE = {
    "standard-review": "standard",
    "senior-review": "senior",
    "return-to-preparer": "standard",
}
# Both the fixed source checks and the installed per-line table return a versioned rule ID.
_ID = r"[a-z][a-z0-9_.-]{0,63}"
_VERSION = r"@[1-9][0-9]{0,15}"
_RULE = rf"^({_ID}/{_ID}{_VERSION}|{_ID}{_VERSION}/{_ID})$"


class SavedFinding(Wire):
    model_config = ConfigDict(hide_input_in_errors=True)

    rule_version: Annotated[str, Field(pattern=_RULE)]
    label: Literal["source", "AI-assisted"]


class SavedResult(Wire):
    model_config = ConfigDict(
        hide_input_in_errors=True,
        json_schema_extra={
            "oneOf": [
                {"properties": {"route": {"const": route}, "approval_level": {"const": level}}}
                for route, level in _LEVEL_BY_ROUTE.items()
            ]
        },
    )

    request_id: Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
    resubmission: Annotated[int, Field(ge=0, le=2**53 - 1)]
    route: Literal["standard-review", "senior-review", "return-to-preparer"]
    approval_level: Literal["standard", "senior"]
    # Up to 40 table rows, five fixed source checks and one extra document check.
    findings: Annotated[list[SavedFinding], Field(max_length=50)]
    packet_digest: ReleaseDigest

    def matches_approval(self, request_id: str, resubmission: int, packet_digest: str) -> bool:
        return (
            type(resubmission) is int
            and self.request_id == request_id
            and self.resubmission == resubmission
            and self.packet_digest == packet_digest
        )

    @model_validator(mode="after")
    def consistent_level(self) -> Self:
        if _LEVEL_BY_ROUTE[self.route] != self.approval_level:
            raise ValueError("The approval level does not match the pricing route.")
        return self


def result_fields() -> list[FieldSpec]:
    """Project the closed wire schema into the field vocabulary used by both generators."""
    schema = SavedResult.model_json_schema()

    def fields(obj: dict[str, Any]) -> list[FieldSpec]:
        result = []
        for name, prop in obj["properties"].items():
            if prop["type"] == "array":
                item = schema["$defs"][prop["items"]["$ref"].split("/")[-1]]
                field = FieldSpec.model_validate(
                    {
                        "name": name,
                        "type": "array",
                        "items": {"type": "object", "properties": fields(item)},
                        "max_items": prop["maxItems"],
                    }
                )
            else:
                field = FieldSpec(name=name, type=prop["type"], enum=prop.get("enum", []))
            result.append(field)
        return result

    return fields(schema)


def validate_approved_result(
    value: object, *, request_id: str, resubmission: int, packet_digest: str
) -> dict[str, Any]:
    """Check the response against the independently verified approved status before use."""
    try:
        if type(value) is not dict:
            raise ValueError
        checked = SavedResult.model_validate(value)
        if not checked.matches_approval(request_id, resubmission, packet_digest):
            raise ValueError
        return checked.model_dump(mode="json")
    except (ValueError, TypeError):
        raise ValueError("The result does not match the approved pricing request.") from None
