"""A second certified type for tests: a rule, an optional AI draft, a review and a saved result.

It reserves no workflow ID, so any workflow that carries its pin belongs to it. Tests of the
certified journey share it, so every part of the product is proved on the same second type.
"""

from collections.abc import Mapping
from typing import Any

from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.logic_contract import FrozenLogic, definition_digest
from workflow_studio_server.contracts import Operation, Workflow
from workflow_studio_server.type_packs import (
    Choice,
    ExampleCase,
    FormField,
    ObservedField,
    TypePack,
)

from examples.custom_logic import fixtures as rules

# The type's own model operation and output name. Neither is the pricing review's, so
# anything that still looks for that operation or that field does not find this draft.
MODEL = Operation.model_validate(
    {
        "id": "model.ticket-brief.v1",
        "label": "Draft ticket brief",
        "description": "A deterministic response double. No model is called.",
        "connection": "scripted-model",
        "inputs": [{"name": "severity", "type": "string"}, {"name": "queue", "type": "string"}],
        "outputs": [{"name": "brief", "type": "string"}],
        "example_input": {"severity": "normal", "queue": "standard"},
        "fixture_response": {"brief": "Synthetic draft. Check the ticket before acting on it."},
    }
)
RULE_ID = "choose-support-queue"


def rule(version: int = 1) -> FrozenLogic:
    """Version 1 allows 60 minutes before a ticket is urgent; version 2 allows 45."""
    definition = rules.support(version)
    return FrozenLogic.model_validate(
        {
            "id": definition["id"],
            "version": version,
            "digest": definition_digest(definition),
            "definition": definition,
        }
    )


def workflow(
    *, include_summary: bool = True, version: int = 1, workflow_id: str = "ticket-review"
) -> Workflow:
    data = rules.workflow(workflow_id, rule(version).model_dump(mode="json"), review=True)
    if include_summary:
        data["nodes"].insert(
            1,
            {
                "id": "summary",
                "kind": "operation",
                "label": "Draft a ticket summary",
                "operation": MODEL.id,
                "bindings": {
                    "severity": {"source": "input", "field": "severity"},
                    "queue": {"source": "calculate", "field": "queue"},
                },
            },
        )
        data["edges"] = [
            {"source": "calculate", "target": "summary"},
            {"source": "summary", "target": "review"},
            {"source": "review", "target": "publish", "port": "approved"},
        ]
    return Workflow.model_validate(data)


def _role(name: str, node: str, label: str, kind: str, **more: Any) -> dict[str, Any]:
    return {
        "role": name,
        "node": node,
        "label": label,
        "detail": f"The {label} block.",
        "kind": kind,
        "connect": f"Connect the {label} block as the template shows.",
        "draft_use": "feed another block",
        **more,
    }


TYPE = CertifiedType.model_validate(
    {
        "id": "ticket-review",
        "version": 1,
        "label": "Ticket review",
        "noun": "ticket review",
        "roles": [
            _role("rule", "calculate", "Queue rule", "logic", logic_id=RULE_ID),
            _role(
                "summary",
                "summary",
                "AI summary",
                "operation",
                operation=MODEL.id,
                required=False,
                ai_draft=True,
            ),
            _role("review", "review", "Review", "review"),
            _role("save", "publish", "Save result", "publish"),
        ],
        "variants": [
            workflow(include_summary=True).model_dump(mode="json"),
            workflow(include_summary=False).model_dump(mode="json"),
        ],
    }
)


def pinned_document(**options: Any) -> dict[str, Any]:
    """A ticket review as it is stored once workflows carry their type: its JSON with the pin."""
    return {
        **workflow(**options).model_dump(mode="json"),
        "certified_type": TYPE.pin().model_dump(),
    }


def _build_input(form: Mapping[str, str], now: str) -> dict[str, Any]:
    return {
        "age_minutes": int(form["age_minutes"]),
        "severity": form["severity"],
        "contract_tier": form["contract_tier"],
    }


def _case(name: str, age: int, action: str, outcome: str, queue: str) -> ExampleCase:
    return ExampleCase.model_validate(
        {
            "name": name,
            "form": {"age_minutes": str(age)},
            "action": action,
            "expected_outcome": outcome,
            "expected": {"queue": queue},
        }
    )


PACK = TypePack(
    descriptor=TYPE,
    operations=(MODEL,),
    rules=(rule(1),),
    cases=(
        _case("new-ticket", 0, "approve", "approved", "standard"),
        _case("aging-ticket", 50, "approve", "approved", "standard"),
        _case("disputed-ticket", 10, "reject", "returned", "standard"),
    ),
    form=(
        FormField(name="age_minutes", label="Age in minutes", kind="text", default="10"),
        FormField(
            name="severity",
            label="Severity",
            kind="choice",
            default="normal",
            choices=[
                Choice(value="normal", label="Normal"),
                Choice(value="critical", label="Critical"),
            ],
        ),
        FormField(name="contract_tier", label="Contract tier", kind="text", default="standard"),
    ),
    observed=(ObservedField(name="queue", label="Queue", path=["queue"]),),
    build_input=_build_input,
)


def offer(monkeypatch: Any) -> None:
    """Make the Studio offer this type beside its own for the rest of one test.

    Its operations and rule are not installed in any workspace; a test does that itself.
    """
    from workflow_studio_server import type_packs

    type_packs.check(PACK)
    found, pinned = type_packs._registry()
    registry = ((*found, PACK), {**pinned, TYPE.pin(): PACK})
    monkeypatch.setattr(type_packs, "_registry", lambda: registry)
