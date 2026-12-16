import json

import pytest
from workflow_studio_sdk.bundles import WorkflowBundle
from workflow_studio_sdk.codegen import generate_types
from workflow_studio_sdk.workflow_diff import compare_workflows, format_workflow_diff


def branching_bundle() -> WorkflowBundle:
    data = {
        "schema_version": 2,
        "id": "branches",
        "name": "Branches",
        "inputs": [
            {"name": "class", "enum": ["yes", "no"]},
            {"name": "a.b", "format": "decimal"},
            {"name": "a-b", "type": "number", "enum": [1.25], "nullable": True},
            {
                "name": "options",
                "type": "object",
                "required": False,
                "properties": [
                    {
                        "name": "codes",
                        "type": "array",
                        "items": {"enum": ['escaped"\\\n☃', "plain"], "nullable": True},
                        "max_items": 3,
                    }
                ],
            },
        ],
        "example_input": {"class": "yes", "a.b": "1.20", "a-b": None},
        "nodes": [
            {
                "id": "decision",
                "kind": "condition",
                "label": "Decision",
                "equals": "yes",
                "bindings": {"value": {"source": "input", "field": "class"}},
            },
            {
                "id": "left",
                "kind": "publish",
                "label": "Left",
                "bindings": {
                    "amount": {"source": "input", "field": "a.b"},
                    "codes": {"source": "input", "field": "options", "path": ["codes"]},
                },
            },
            {
                "id": "right",
                "kind": "publish",
                "label": "Right",
                "bindings": {"branch": {"source": "decision", "field": "outcome"}},
            },
        ],
        "edges": [
            {"source": "decision", "target": "left", "port": "yes"},
            {"source": "decision", "target": "right", "port": "no"},
        ],
    }
    from workflow_studio_sdk.contracts import Workflow

    return WorkflowBundle.build(Workflow.model_validate(data), [])


def test_generated_declarations_keep_wire_names_presence_and_publish_branches() -> None:
    bundle = branching_bundle()
    python = generate_types(bundle, "python")
    typescript = generate_types(bundle, "typescript")

    compile(python, "workflow_types.py", "exec")
    assert "'class': Literal['yes', 'no']" in python
    assert "'a.b': str" in python
    assert "'a-b': float | None" in python
    assert "'codes': NotRequired[list[Literal[" in python
    assert "WorkflowOutput = WorkflowOutputBranch1 | WorkflowOutputBranch2" in python

    assert '"class": "yes" | "no";' in typescript
    assert '"a.b": string;' in typescript
    assert '"a-b": 1.25 | null;' in typescript
    assert '"codes"?: Array<' in typescript
    assert '"amount"?: never;' in typescript
    assert '"branch"?: never;' in typescript
    assert r"\u2603" in typescript
    assert (
        "export type WorkflowOutput = WorkflowOutputBranch1 | WorkflowOutputBranch2;" in typescript
    )
    assert bundle.content.workflow.example_input["a.b"] not in python


def test_diff_reports_shape_routing_and_result_changes_without_value_disclosure() -> None:
    before = branching_bundle()
    workflow = before.content.workflow.model_copy(deep=True)
    workflow.nodes[0].equals = "no"
    workflow.edges[0].target, workflow.edges[1].target = (
        workflow.edges[1].target,
        workflow.edges[0].target,
    )
    workflow.example_input["a.b"] = "918273645.99"
    options = workflow.inputs[-1]
    options.required = True
    workflow.example_input["options"] = {"codes": ["plain"]}
    options.properties[0].items.enum.append("secret-enum-value")
    after = WorkflowBundle.build(workflow, [])
    report = compare_workflows(before, after)
    paths = {(item.category, item.path) for item in report.changes}

    assert report.changed
    assert ("edge", "/workflow/edges/decision/yes") in paths
    assert ("condition", "/workflow/nodes/decision/equals") in paths
    assert ("input_schema", "/workflow/inputs/options/properties/codes/items") in paths
    assert ("output_schema", "/published/left/fields/codes") in paths
    rendered = format_workflow_diff(report)
    assert "Condition comparison changed." in rendered
    assert "secret-enum-value" not in rendered
    assert "918273645.99" not in json.dumps(report.model_dump())
    assert not compare_workflows(before, before).changed


def test_tooling_rechecks_mutated_bundle_integrity() -> None:
    good = branching_bundle()
    changed = good.model_copy(deep=True)
    changed.content.workflow.nodes[0].equals = "no"
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        generate_types(changed, "typescript")
    with pytest.raises(ValueError, match="Invalid workflow bundle"):
        compare_workflows(good, changed)
