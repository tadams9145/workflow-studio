"""Write the table of certified-type documents that the SDK and the TypeScript client both answer.

Each row holds a complete document as the exact text a caller would read, and what this SDK
answers for it: a release contract or a workflow bundle that is accepted or refused, what an
approval of a review packet lets a release save, or how two releases compare. The client's
tests read the same rows and must give the same answers, so the two languages cannot drift.

Every document is assembled as plain JSON and its digests are taken with the SDK's `digest`,
because the models refuse to build the documents that must be refused. The answers are never
written by hand: each one is what the SDK returns when the row is built.

Long parts that many rows share, such as an operation or a rule, are stored once under
`parts`; a row's text is the concatenation of its pieces. Run this after a certified type,
the sample ticket type or the release format changes; never edit the table by hand.

`differences` holds the few documents the two languages answer differently on purpose, all
of them documents with no certified type, with what each answers and why.
"""

import argparse
import copy
import json
import sys
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
# Read this checkout's own SDK, Studio, examples and tests, wherever the script is run from
# and whichever checkout the environment was installed from.
sys.path[:0] = [str(ROOT / "packages/workflow-studio-sdk/src"), str(ROOT)]

from workflow_studio_sdk import ReleaseContract, WorkflowBundle, compare_releases  # noqa: E402
from workflow_studio_sdk import certified_types as types  # noqa: E402
from workflow_studio_sdk.bundles import BundleContent  # noqa: E402
from workflow_studio_sdk.certified_types import CertifiedType, TypeUnavailable  # noqa: E402
from workflow_studio_sdk.contracts import (  # noqa: E402
    Operation,
    Workflow,
    digest,
    encoded,
    loads_document,
)
from workflow_studio_sdk.integration import generate_integration_project  # noqa: E402
from workflow_studio_sdk.logic_contract import (  # noqa: E402
    LOGIC_ARTIFACT_MAX_BYTES,
    definition_digest,
)
from workflow_studio_sdk.validation import approved_result, validate, validate_graph  # noqa: E402
from workflow_studio_server import finance_domain, fixtures, pricing_demo  # noqa: E402

from examples.supplier_approval.build_bundle import make_bundle  # noqa: E402
from studio_tests import sample_type  # noqa: E402
from studio_tests import test_certified_types as type_tests  # noqa: E402
from studio_tests import test_pricing_validation as pricing_tests  # noqa: E402

FIXTURE = ROOT / "studio_tests/fixtures/certified_types_parity.json"

TICKETS = sample_type.TYPE
MODEL = sample_type.MODEL
BUILT_IN_MODEL = next(op for op in fixtures.operations() if op.id == pricing_demo.MODEL_OPERATION)
Document = dict[str, Any]
Change = Callable[[Document], None]


def _stored(model: Any) -> Document:
    """A model as it is stored: every entry written out, numbers in their stored form."""
    document: Document = json.loads(encoded(model))
    return document


def _catalog() -> dict[str, Document]:
    """Every operation a row may use, by ID."""
    known = [
        *fixtures.operations(),
        *pricing_demo.operations(),
        *finance_domain.business_operations(),
        *make_bundle().content.operations,
        MODEL,
    ]
    return {operation.id: _stored(operation) for operation in known}


def _used(spec: Document, catalog: dict[str, Document]) -> list[Document]:
    names = sorted({node["operation"] for node in spec["nodes"] if node.get("operation")})
    return [copy.deepcopy(catalog[name]) for name in names]


def _material(
    spec: Document, catalog: dict[str, Document], carried: Any = None, **entries: Any
) -> Document:
    """Release material for a workflow: exactly the operations it uses, and what it carries."""
    material: Document = {
        "spec": spec,
        "operations": {operation["id"]: operation for operation in _used(spec, catalog)},
        "team": "lab",
        **entries,
    }
    if carried is not None:
        material["certified_type"] = carried
    return material


def _content(material: Document) -> Document:
    """The same workflow, operations and carried definition as the content of a bundle."""
    content: Document = {
        "workflow": material["spec"],
        "operations": list(material["operations"].values()),
        "tests": [],
    }
    if "certified_type" in material:
        content["certified_type"] = material["certified_type"]
    return content


def _release(material: Document, number: int = 1, recorded: str | None = None) -> Document:
    spec = material.get("spec")
    version = spec.get("schema_version") if type(spec) is dict else None
    return {
        "schema_version": 2 if version == 4 else 1,
        "release": {
            "id": f"rel_{number:024x}",
            "workflow_id": spec.get("id") if type(spec) is dict else None,
            "version": number,
            "digest": digest(material) if recorded is None else recorded,
            "material": material,
            "created_at": "2026-11-17T00:00:00Z",
        },
    }


def _bundle(content: Document, recorded: str | None = None) -> Document:
    workflow = content.get("workflow")
    version = workflow.get("schema_version") if type(workflow) is dict else None
    return {
        "format": "workflow-studio.bundle",
        "version": 2 if version == 4 else 1,
        "content": content,
        "digest": digest(content) if recorded is None else recorded,
    }


def _pin(definition: Document) -> Document:
    """The pin a workflow would carry for a definition written exactly this way."""
    return {
        "id": definition.get("id"),
        "version": definition.get("version"),
        "digest": digest(definition),
    }


def _normal(spec: Document) -> Document:
    """A changed workflow in its stored form, so that only the change itself is in question."""
    return _stored(Workflow.model_validate(spec))


def _node(spec: Document, **wanted: Any) -> Document:
    found: Document = next(
        node for node in spec["nodes"] if all(node.get(k) == v for k, v in wanted.items())
    )
    return found


# What the SDK answers.


def _triples(issues: Iterable[Any]) -> list[list[str | None]]:
    return [[issue.code, issue.node_id, issue.field] for issue in issues]


def _parts_of(kind: str, wire: Document) -> tuple[Any, Any, Any]:
    """The workflow, the operations and the carried entry of a release or a bundle."""
    if kind == "release":
        release = wire.get("release")
        holder = release.get("material") if type(release) is dict else None
        if type(holder) is not dict:
            return None, None, None
        operations = holder.get("operations")
        listed = list(operations.values()) if type(operations) is dict else None
        return holder.get("spec"), listed, holder
    holder = wire.get("content")
    if type(holder) is not dict:
        return None, None, None
    return holder.get("workflow"), holder.get("operations"), holder


def _document_answer(kind: str, text: str) -> Document:
    """Whether the SDK accepts a document, and what it finds in the parts it can read."""
    answer: Document
    stored = None
    try:
        if kind == "release":
            contract = ReleaseContract.load(text)
            answer = {"accepted": True, "digest": contract.release.digest}
            stored = encoded(contract)
        else:
            bundle = WorkflowBundle.load(text)
            answer = {"accepted": True, "digest": bundle.digest}
            stored = encoded(bundle)
    except ValueError:
        answer = {"accepted": False}
    try:
        wire = loads_document(text, max_bytes=LOGIC_ARTIFACT_MAX_BYTES, max_depth=64)
    except ValueError:
        return {**answer, "refused_by": "text"}
    if stored is not None and stored != encoded(wire):
        # A version-1 bundle read from another way of writing it: what is kept, and what
        # the digest covers, is the stored form.
        answer["as_stored"] = False
    raw_spec, raw_operations, holder = _parts_of(kind, wire)
    carried: CertifiedType | None = None
    if type(holder) is dict and holder.get("certified_type") is not None:
        raw = holder["certified_type"]
        try:
            carried = CertifiedType.model_validate(raw)
        except ValueError:
            answer["carried"] = {"valid": False}
            return answer if answer["accepted"] else {**answer, "refused_by": "definition"}
        answer["carried"] = {
            "valid": True,
            # A definition written any other way than it is stored has the same pin.
            "stored_form": encoded(raw) == encoded(carried.document()),
            "pin": carried.pin().model_dump(),
        }
    try:
        spec = Workflow.model_validate(raw_spec)
        catalog = {
            operation.id: operation
            for operation in (Operation.model_validate(item) for item in raw_operations or [])
        }
    except ValueError:
        return answer if answer["accepted"] else {**answer, "refused_by": "workflow"}
    try:
        known = types.carried(spec, carried)
    except ValueError:
        return answer if answer["accepted"] else {**answer, "refused_by": "carried"}
    try:
        governing = types.applicable(spec, [*known, *types.builtin()])
    except TypeUnavailable:
        answer["type_issues"] = [["certified_type_unavailable", None, None]]
        return answer if answer["accepted"] else {**answer, "refused_by": "type"}
    if governing is not None:
        used = {node.operation for node in spec.nodes if node.operation}
        answer["type_issues"] = _triples(
            [
                *types.structure(spec, governing),
                *types.check_parts(governing, {k: v for k, v in catalog.items() if k in used}),
            ]
        )
    if answer["accepted"]:
        return answer
    issues = validate(spec, catalog, types=known)
    if not issues:
        return {**answer, "refused_by": "form"}
    answer["issues"] = _triples(issues)
    graph = validate_graph(spec, catalog)
    return {**answer, "refused_by": "graph" if graph else "type"}


def text_of(row: Document, parts: dict[str, str]) -> str:
    """The exact text of a row's document, from its pieces."""
    return "".join(piece if type(piece) is str else parts[piece["part"]] for piece in row["text"])


def answer(row: Document, rows: dict[str, Document], parts: dict[str, str]) -> Document:
    """What the SDK answers for one row of the table."""
    kind = row["kind"]
    if kind in ("release", "bundle"):
        return _document_answer(kind, text_of(row, parts))
    if kind == "saved_result":
        material = ReleaseContract.load(text_of(rows[row["release"]], parts)).release.material
        try:
            fields, origins = approved_result(
                material.spec,
                row["fields"],
                row["origins"],
                types=types.carried(material.spec, material.certified_type),
            )
        except ValueError:
            return {"refused": True}
        return {"saved": {"fields": fields, "origins": origins}}
    if kind == "comparison":
        before = ReleaseContract.load(text_of(rows[row["before"]], parts))
        after = ReleaseContract.load(text_of(rows[row["after"]], parts))
        report: Document = compare_releases(before, after).model_dump(mode="json")
        return report
    raise ValueError("Unknown kind of row.")


class _Table:
    def __init__(self) -> None:
        self.rows: dict[str, Document] = {}
        self.parts: dict[str, str] = {}
        self.differences: dict[str, Document] = {}

    def share(self, name: str, value: Any) -> None:
        """Store the text of a long value once; rows refer to it by name."""
        self.parts[name] = encoded(value)

    def _pieces(self, text: str) -> list[Any]:
        pieces: list[Any] = [text]
        for name, part in sorted(self.parts.items(), key=lambda item: (-len(item[1]), item[0])):
            split: list[Any] = []
            for piece in pieces:
                if type(piece) is not str:
                    split.append(piece)
                    continue
                for index, rest in enumerate(piece.split(part)):
                    if index:
                        split.append({"part": name})
                    if rest:
                        split.append(rest)
            pieces = split
        return pieces

    def _add(self, name: str, row: Document, accepted: bool | None = None) -> Document:
        if name in self.rows:
            raise ValueError(f"Two rows are named {name}.")
        row["expect"] = answer(row, self.rows, self.parts)
        if accepted is not None and row["expect"].get("accepted") is not accepted:
            # The SDK did not answer as this row was written to show.
            raise ValueError(f"{name}: {row['expect']}")
        self.rows[name] = row
        return row

    def document(self, kind: str, name: str, about: str, text: str, accepted: bool) -> Document:
        row = {"name": name, "kind": kind, "about": about, "text": self._pieces(text)}
        return self._add(name, row, accepted)

    def release(
        self,
        name: str,
        about: str,
        material: Document,
        *,
        accepted: bool,
        number: int = 1,
        recorded: str | None = None,
    ) -> Document:
        text = encoded(_release(material, number, recorded))
        return self.document("release", name, about, text, accepted)

    def bundle(
        self,
        name: str,
        about: str,
        content: Document,
        *,
        accepted: bool,
        recorded: str | None = None,
    ) -> Document:
        return self.document("bundle", name, about, encoded(_bundle(content, recorded)), accepted)

    def difference(self, kind: str, name: str, about: str, wire: Document, why: str) -> None:
        """Record a document the client answers differently from the SDK, and why."""
        if name in self.differences:
            raise ValueError(f"Two differences are named {name}.")
        text = self._pieces(encoded(wire))
        row: Document = {"name": name, "kind": kind, "about": about, "text": text}
        row["expect"] = answer(row, self.rows, self.parts)
        # The client was not run here; its tests hold it to the answer written down.
        row["client"] = {"accepted": not row["expect"]["accepted"]}
        row["why"] = why
        self.differences[name] = row

    def saved(
        self, name: str, about: str, release: str, fields: Document, origins: Document
    ) -> Document:
        row = {
            "name": name,
            "kind": "saved_result",
            "about": about,
            "release": release,
            "fields": fields,
            "origins": origins,
        }
        return self._add(name, row)

    def comparison(self, name: str, about: str, before: str, after: str) -> Document:
        row = {"name": name, "kind": "comparison", "about": about, "before": before, "after": after}
        return self._add(name, row)


# The pricing review, which its built-in type governs through its reserved workflow ID.


def _pricing(include_summary: bool) -> Document:
    return _stored(pricing_demo.workflow(include_summary=include_summary))


def _pricing_rows(table: _Table, catalog: dict[str, Document]) -> None:
    pricing = types.builtin()[0]
    for include_summary in (True, False):
        label = "with-summary" if include_summary else "without-summary"
        plain = _material(_pricing(include_summary), catalog)
        table.release(
            f"pricing/release/{label}",
            "The pricing review as shipped; its built-in type governs it by its workflow ID.",
            plain,
            accepted=True,
        )
        table.bundle(
            f"pricing/bundle/{label}",
            "The same pricing review as a bundle.",
            _content(plain),
            accepted=True,
        )
        saved = _normal(
            pricing_tests._renamed(pricing_demo.workflow(include_summary=include_summary), 11)
        )
        table.release(
            f"pricing/release/{label}-as-the-canvas-saves-it",
            "The same review with other block IDs, labels, positions and order.",
            _material(saved, catalog),
            accepted=True,
        )
    for name, include_summary in type_tests._REFUSED:
        label = "with-summary" if include_summary else "without-summary"
        spec, _ = type_tests._recorded(name, include_summary)
        material = _material(_stored(spec), catalog)
        row = table.release(
            f"pricing/refused/{name}/{label}",
            f"The recorded refused change '{name}', as a release.",
            material,
            accepted=False,
        )
        if row["expect"]["refused_by"] == "type":
            table.bundle(
                f"pricing/refused/{name}/{label}/bundle",
                f"The refused change '{name}' as a bundle; only the type refuses it.",
                _content(material),
                accepted=False,
            )

    changed, _ = type_tests._recorded("changed-condition", True)
    bare = _content(_material(_stored(changed), catalog))
    stored = digest(bare)
    _without_defaults(bare)
    table.bundle(
        "pricing/refused/changed-condition/with-summary/bundle-with-defaults-left-out",
        "The same refused change in a version-1 bundle that leaves its defaults out.",
        bare,
        accepted=False,
        recorded=stored,
    )

    pinned = {**_pricing(True), "certified_type": pricing.pin().model_dump()}
    table.release(
        "pricing/pinned-and-carried",
        "The pricing review may also name its built-in type and carry that exact definition.",
        _material(pinned, catalog, pricing.document()),
        accepted=True,
    )
    table.release(
        "pricing/carried-without-a-pin",
        "A workflow governed through its reserved ID alone carries nothing.",
        _material(_pricing(True), catalog, pricing.document()),
        accepted=False,
    )
    rival = {**pricing.document(), "id": "another-pricing-type"}
    table.release(
        "pricing/a-second-type-reserving-the-id",
        "No other type may take the workflow ID a built-in type reserves.",
        _material({**_pricing(True), "certified_type": _pin(rival)}, catalog, rival),
        accepted=False,
    )
    reworded = {**pricing.document(), "noun": "price review"}
    table.release(
        "pricing/another-definition-of-the-built-in-type",
        "Nor may a different definition under the built-in type's own ID and version.",
        _material({**_pricing(True), "certified_type": _pin(reworded)}, catalog, reworded),
        accepted=False,
    )
    table.release(
        "pricing/pinned-to-the-ticket-type",
        "The reserved ID belongs to the pricing type, whatever the workflow names.",
        _material(
            {**_pricing(True), "certified_type": TICKETS.pin().model_dump()},
            catalog,
            TICKETS.document(),
        ),
        accepted=False,
    )
    elsewhere = {**_pricing(True), "id": "pricing-elsewhere"}
    table.release(
        "pricing/type-under-another-workflow-id",
        "The pricing type accepts its one workflow ID only.",
        _material(
            {**elsewhere, "certified_type": pricing.pin().model_dump()}, catalog, pricing.document()
        ),
        accepted=False,
    )
    table.release(
        "pricing/same-graph-under-another-id",
        "The same graph under an ID no type reserves is an ordinary workflow.",
        _material(elsewhere, catalog),
        accepted=True,
    )

    plain_model = copy.deepcopy(catalog)
    plain_model[BUILT_IN_MODEL.id]["connection"] = "snowflake-fixture"
    table.release(
        "pricing/summary-operation-that-writes-no-draft",
        "The block marked as the AI draft must run an operation that writes one.",
        _material(_pricing(True), plain_model),
        accepted=False,
    )
    two_outputs = copy.deepcopy(catalog)
    model = two_outputs[BUILT_IN_MODEL.id]
    model["outputs"].append({**model["outputs"][0], "name": "tone"})
    model["fixture_response"]["tone"] = "calm"
    table.release(
        "pricing/summary-operation-with-two-outputs",
        "The built-in model operation keeps its old rule, but a type holds it to one text field.",
        _material(_pricing(True), two_outputs),
        accepted=False,
    )
    drafting = copy.deepcopy(catalog)
    drafting[finance_domain.OPA_OPERATION]["connection"] = "scripted-model"
    table.release(
        "pricing/in-flight-check-on-the-model-connection",
        "A model operation of any other ID returns exactly one text field, so this is no operation.",
        _material(_pricing(True), drafting),
        accepted=False,
    )


# The sample ticket type: pinned by the workflow and carried by the release or the bundle.


def _ticket(**options: Any) -> Document:
    return sample_type.pinned_document(**options)


def _remove(spec: Document, **wanted: Any) -> None:
    """Take a block and every connection to or from it out of a workflow."""
    gone = _node(spec, **wanted)
    spec["nodes"].remove(gone)
    spec["edges"] = [edge for edge in spec["edges"] if gone["id"] not in edge.values()]


def _no_review(spec: Document) -> None:
    _remove(spec, kind="review")
    spec["edges"].append({"source": "summary", "target": "publish", "port": "next"})


def _draft_saved(spec: Document) -> None:
    for node in spec["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["drafted"] = {"source": "summary", "field": "brief"}


def _reviewed_field_dropped(spec: Document) -> None:
    for node in spec["nodes"]:
        if node["kind"] in ("review", "publish"):
            del node["bindings"]["reason"]


def _summary_reads_another_field(spec: Document) -> None:
    _node(spec, id="summary")["bindings"]["queue"]["field"] = "reason"


def _built_in_model_in_place_of_the_summary(spec: Document) -> None:
    reads = {"source": "input", "field": "severity"}
    _node(spec, id="summary").update(
        operation=BUILT_IN_MODEL.id,
        bindings={field.name: dict(reads) for field in BUILT_IN_MODEL.inputs},
    )


def _extra_condition(spec: Document) -> None:
    spec["nodes"].append(
        {
            "id": "gate",
            "kind": "condition",
            "label": "Only when critical",
            "bindings": {"value": {"source": "input", "field": "severity"}},
            "equals": "critical",
        }
    )
    spec["edges"] = [
        {"source": "calculate", "target": "gate"},
        {"source": "gate", "target": "summary", "port": "yes"},
        {"source": "gate", "target": "review", "port": "no"},
        {"source": "summary", "target": "review"},
        {"source": "review", "target": "publish", "port": "approved"},
    ]


def _extra_request_field(spec: Document) -> None:
    spec["inputs"].append({"name": "region", "type": "string", "required": False})


def _summary_before_the_rule(spec: Document) -> None:
    _node(spec, id="summary")["bindings"]["queue"] = {"source": "input", "field": "severity"}
    spec["edges"] = [
        {"source": "summary", "target": "calculate"},
        {"source": "calculate", "target": "review"},
        {"source": "review", "target": "publish", "port": "approved"},
    ]


def _loop(spec: Document) -> None:
    spec["edges"].append({"source": "summary", "target": "calculate"})


def _another_rule(spec: Document) -> None:
    definition = {**sample_type.rule(1).definition, "id": "choose-another-queue"}
    frozen = {
        "id": definition["id"],
        "version": 1,
        "digest": definition_digest(definition),
        "definition": definition,
    }
    _node(spec, id="calculate")["logic"] = {key: frozen[key] for key in ("id", "version", "digest")}
    spec["logic_definitions"] = {frozen["digest"]: frozen}


TICKET_REFUSALS: dict[str, tuple[Change, str]] = {
    "no-review": (_no_review, "A ticket review with no review block."),
    "draft-saved": (_draft_saved, "The AI draft mapped into the review and the saved result."),
    "reviewed-field-dropped": (
        _reviewed_field_dropped,
        "A reviewed field left out of the review and the saved result.",
    ),
    "summary-reads-another-field": (
        _summary_reads_another_field,
        "The AI summary reading a rule output its type does not give it.",
    ),
    "built-in-model-in-place-of-the-summary": (
        _built_in_model_in_place_of_the_summary,
        "An operation that is no part of the type in place of the AI summary.",
    ),
    "second-review": (pricing_tests._second_review, "A second review block."),
    "extra-condition": (_extra_condition, "A condition, which this type has no place for."),
    "extra-request-field": (_extra_request_field, "A request field the type does not have."),
    "summary-before-the-rule": (
        _summary_before_the_rule,
        "The AI summary placed before the rule, not just before the review.",
    ),
    "loop": (_loop, "A connection from the AI summary back to the rule."),
    "another-rule": (_another_rule, "A rule block that runs a rule the type does not name."),
}


def _ticket_rows(table: _Table, catalog: dict[str, Document]) -> None:
    carried = TICKETS.document()
    for include_summary in (True, False):
        label = "with-summary" if include_summary else "without-summary"
        material = _material(_ticket(include_summary=include_summary), catalog, carried)
        table.release(
            f"tickets/release/{label}",
            "A ticket review that names its type and carries that exact definition.",
            material,
            accepted=True,
        )
        table.bundle(
            f"tickets/bundle/{label}",
            "The same pinned ticket review as a bundle.",
            _content(material),
            accepted=True,
        )
    table.release(
        "tickets/release/second-release",
        "The same pinned ticket review published again.",
        _material(_ticket(), catalog, carried),
        accepted=True,
        number=2,
    )
    expects = {
        "name": "expects",
        "inputs": _ticket()["example_input"],
        "status": "completed",
        "expected_fields": {"amount": 2**53},
        "reason": None,
    }
    table.bundle(
        "tickets/refused/bundle-expecting-a-number-no-client-reads-exactly",
        "A version-2 bundle that carries a type holds no number outside the range every "
        "client reads exactly either.",
        {**_content(_material(_ticket(), catalog, carried)), "tests": [expects]},
        accepted=False,
    )
    table.release(
        "tickets/refused/release-numbered-beyond-every-client",
        "Nor may a version-2 release that carries a type have a version beyond that range.",
        _material(_ticket(), catalog, carried),
        accepted=False,
        number=2**53,
    )
    table.release(
        "tickets/release/rule-version-2",
        "A rule block accepts any version of its rule.",
        _material(_ticket(version=2), catalog, carried),
        accepted=True,
        number=2,
    )
    table.release(
        "tickets/release/another-workflow-id",
        "A type that reserves no workflow ID governs any workflow that carries its pin.",
        _material(_ticket(workflow_id="tickets-emea"), catalog, carried),
        accepted=True,
    )
    saved = pricing_tests._renamed(Workflow.model_validate(_ticket()), 5)
    table.release(
        "tickets/release/as-the-canvas-saves-it",
        "The same ticket review with other block IDs, labels, positions and order.",
        _material(_normal(saved), catalog, carried),
        accepted=True,
    )
    for name, (change, about) in TICKET_REFUSALS.items():
        spec = _ticket()
        change(spec)
        material = _material(_normal(spec), catalog, carried)
        row = table.release(f"tickets/refused/{name}", about, material, accepted=False)
        if row["expect"]["refused_by"] == "type":
            table.bundle(
                f"tickets/refused/{name}/bundle",
                f"{about[:-1]}, as a bundle; only the carried type refuses it.",
                _content(material),
                accepted=False,
            )
    drafted = _ticket()
    _draft_saved(drafted)
    del drafted["certified_type"]
    table.release(
        "unpinned/tickets-draft-saved-as-a-note",
        "With no pin, the graph that saves an AI draft is an ordinary workflow.",
        _material(_normal(drafted), catalog),
        accepted=True,
    )
    plain_model = copy.deepcopy(catalog)
    plain_model[MODEL.id]["connection"] = "snowflake-fixture"
    table.release(
        "tickets/refused/summary-operation-that-writes-no-draft",
        "The operation behind the AI summary block must write an AI draft.",
        _material(_ticket(), plain_model, carried),
        accepted=False,
    )

    two = type_tests._two_optional_blocks()
    both = two.variants[2].model_dump(mode="json")
    both["nodes"].append(_stored(_node_of(two, "summary")))
    both["edges"] = [
        {"source": "lookup", "target": "calculate"},
        {"source": "calculate", "target": "summary"},
        {"source": "summary", "target": "review"},
        {"source": "review", "target": "publish", "port": "approved"},
    ]
    both["certified_type"] = two.pin().model_dump()
    table.release(
        "tickets/refused/optional-blocks-no-variant-combines",
        "A type with two optional blocks that no accepted graph combines.",
        _material(_normal(both), catalog, two.document()),
        accepted=False,
    )
    each = {**_stored(two.variants[2]), "certified_type": two.pin().model_dump()}
    table.release(
        "tickets/release/the-other-optional-block",
        "The same type with the one optional block its third graph has.",
        _material(each, catalog, two.document()),
        accepted=True,
    )

    prefixed = {**carried, "code_prefix": "tickets"}
    spec = {**_ticket(), "certified_type": _pin(prefixed)}
    _reviewed_field_dropped(spec)
    table.release(
        "tickets/refused/reviewed-field-dropped-under-a-code-prefix",
        "A type with a refusal prefix of its own names its refusals by it.",
        _material(spec, catalog, prefixed),
        accepted=False,
    )


def _node_of(kind: CertifiedType, node_id: str) -> Any:
    return next(node for node in kind.variants[0].nodes if node.id == node_id)


# Definitions that break a rule every certified type keeps.


def _roles(definition: Document, **wanted: Any) -> Document:
    found: Document = next(
        role for role in definition["roles"] if all(role[k] == v for k, v in wanted.items())
    )
    return found


def _same_role_name(d: Document) -> None:
    d["roles"][1]["role"] = d["roles"][0]["role"]


def _without_the_optional_block(d: Document) -> None:
    """Leave a type with its required blocks and the one graph that has only those."""
    d["roles"] = [role for role in d["roles"] if role["required"]]
    del d["variants"][0]


def _same_block_id(d: Document) -> None:
    # Nothing else is wrong with it: the second role's block is in every graph.
    again = {**_roles(d, kind="review"), "role": "again", "kind": "condition"}
    d["roles"].insert(0, {**again, "node": d["roles"][0]["node"]})


def _two_roles_for_one_rule(d: Document) -> None:
    # Nothing else is wrong with it: every graph runs the rule a second time, in that block.
    d["roles"].append({**d["roles"][0], "role": "again", "node": "again"})
    for graph in d["variants"]:
        after = next(edge for edge in graph["edges"] if edge["source"] == "calculate")
        graph["nodes"].append({**copy.deepcopy(_node(graph, id="calculate")), "id": "again"})
        graph["edges"].append({"source": "again", "target": after["target"], "port": "next"})
        after["target"] = "again"


def _without_the_review(graph: Document) -> None:
    """Take the review out of a graph and save straight after the step before it."""
    before = next(edge["source"] for edge in graph["edges"] if edge["target"] == "review")
    _remove(graph, kind="review")
    graph["edges"].append({"source": before, "target": "publish", "port": "next"})


def _no_review_role(d: Document) -> None:
    # Nothing else is wrong with it: its one graph has no review block either.
    _without_the_optional_block(d)
    d["roles"] = [role for role in d["roles"] if role["kind"] != "review"]
    _without_the_review(d["variants"][0])


def _two_ai_drafts(d: Document) -> None:
    # Nothing else is wrong with it: a third graph has the second draft and not the first.
    d["roles"].append(
        {**_roles(d, ai_draft=True), "role": "second", "node": "second", "operation": "model.b.v1"}
    )
    third = copy.deepcopy(d["variants"][0])
    _node(third, id="summary").update(id="second", operation="model.b.v1")
    for edge in third["edges"]:
        for end in ("source", "target"):
            edge[end] = "second" if edge[end] == "summary" else edge[end]
    d["variants"].append(third)


def _result_that_differs_from_the_review(d: Document) -> None:
    del _node(d["variants"][1], kind="publish")["bindings"]["reason"]


def _block_that_runs_another_operation(d: Document) -> None:
    _node(d["variants"][0], id="summary")["operation"] = "model.other.v1"


def _graph_without_its_review(d: Document) -> None:
    _without_the_review(d["variants"][1])


def _graph_with_an_unknown_block(d: Document) -> None:
    _extra_condition(d["variants"][0])
    d["variants"][0] = _normal(d["variants"][0])


def _reserved_packet_field(d: Document) -> None:
    for node in d["variants"][1]["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"]["ai_summary"] = copy.deepcopy(node["bindings"]["reason"])


def _draft_not_just_before_the_review(d: Document) -> None:
    _summary_before_the_rule(d["variants"][0])
    d["variants"][0] = _normal(d["variants"][0])


def _block_that_reads_the_draft(d: Document) -> None:
    _draft_saved(d["variants"][0])
    d["variants"][0] = _normal(d["variants"][0])


def _graphs_with_different_request_fields(d: Document) -> None:
    _extra_request_field(d["variants"][1])
    d["variants"][1] = _normal(d["variants"][1])


def _two_graphs_with_the_same_optional_blocks(d: Document) -> None:
    d["variants"].append(copy.deepcopy(d["variants"][1]))


def _optional_block_in_no_graph(d: Document) -> None:
    del d["variants"][0]


def _optional_block_in_every_graph(d: Document) -> None:
    del d["variants"][1]


def _optional_review(d: Document) -> None:
    # Nothing else is wrong with it: one graph has the review and the other has none.
    _roles(d, kind="review")["required"] = False
    _without_the_review(d["variants"][1])


def _operation_role_without_an_operation(d: Document) -> None:
    _roles(d, kind="operation")["operation"] = None


def _review_role_naming_an_operation(d: Document) -> None:
    _roles(d, kind="review")["operation"] = "review.step.v1"


def _rule_role_without_a_rule(d: Document) -> None:
    _roles(d, kind="logic")["logic_id"] = None


def _ai_draft_that_is_no_operation(d: Document) -> None:
    # Nothing else is wrong with it: the rule is the one draft, it is the step just before
    # the review, and no block reads it.
    d["roles"] = [role for role in d["roles"] if role["kind"] != "operation"]
    _roles(d, kind="logic")["ai_draft"] = True
    del d["variants"][0]
    for node in d["variants"][0]["nodes"]:
        if node["kind"] in ("review", "publish"):
            node["bindings"] = {"severity": {"source": "input", "field": "severity", "path": []}}


def _one_role(d: Document) -> None:
    d["roles"] = d["roles"][:1]


def _no_graphs(d: Document) -> None:
    # Nothing else is wrong with it: no optional block is left without a graph.
    _without_the_optional_block(d)
    d["variants"] = []


def _field_no_operation_could_declare(d: Document) -> None:
    # Nothing else is wrong with it: what the operation accepts is not known to a type.
    bindings = _node(d["variants"][0], id="summary")["bindings"]
    bindings["Severity"] = bindings.pop("severity")


def _reserved_id_no_graph_uses(d: Document) -> None:
    d["workflow_id"] = "tickets-only"


def _label_too_long(d: Document) -> None:
    d["label"] = "T" * 41


def _empty_noun(d: Document) -> None:
    d["noun"] = ""


def _unknown_entry(d: Document) -> None:
    d["owner"] = "support"


def _another_format_version(d: Document) -> None:
    d["schema_version"] = 2


def _version_as_a_fraction(d: Document) -> None:
    d["version"] = 1.0


def _unknown_kind_of_block(d: Document) -> None:
    # Every graph has a block of the role's kind, and a block is matched to a role by its
    # kind. The kind is the extension block that lane 7A removed (BU-06), which no type has
    # and no graph may hold any longer, so the block is written in stored form by hand.
    d["roles"].append(
        {
            **_roles(d, kind="review"),
            "role": "sum",
            "node": "sum",
            "label": "Sum",
            "kind": "extension",
        }
    )
    for index, graph in enumerate(d["variants"]):
        after = next(edge for edge in graph["edges"] if edge["source"] == "calculate")
        graph["nodes"].append(
            {
                "id": "sum",
                "kind": "extension",
                "label": "Add the minutes",
                "bindings": {
                    "left": {"source": "input", "field": "age_minutes", "path": []},
                    "right": {"source": "calculate", "field": "remaining_minutes", "path": []},
                },
                "equals": None,
                "operation": None,
                "position": {"x": 0.0, "y": 0.0},
            }
        )
        graph["edges"].append({"source": "sum", "target": after["target"], "port": "next"})
        after["target"] = "sum"
        d["variants"][index] = graph


def _step_role(d: Document, number: int, *, required: bool) -> None:
    d["roles"].append(
        {
            **_roles(d, kind="operation"),
            "role": f"step{number}",
            "node": f"step{number}",
            "label": f"Step {number}",
            "operation": f"extra.step-{number}.v1",
            "required": required,
            "ai_draft": False,
        }
    )


def _with_steps(graph: Document, numbers: list[int]) -> Document:
    """A graph with extra operation blocks, which read nothing, straight after the rule."""
    graph = copy.deepcopy(graph)
    for number in numbers:
        name = f"step{number}"
        before = next(edge for edge in graph["edges"] if edge["source"] == "calculate")
        graph["nodes"].append(
            {
                "id": name,
                "kind": "operation",
                "label": f"Step {number}",
                "operation": f"extra.step-{number}.v1",
                "bindings": {},
            }
        )
        graph["edges"].append({"source": name, "target": before["target"], "port": "next"})
        before["target"] = name
    return _normal(graph)


def _description_of(length: int) -> Change:
    def change(d: Document) -> None:
        d["description"] = "d" * length

    return change


def _roles_numbering(count: int) -> Change:
    def change(d: Document) -> None:
        # Nothing else is wrong with it: each extra role is a required block of every graph.
        numbers = list(range(1, count - len(d["roles"]) + 1))
        for number in numbers:
            _step_role(d, number, required=True)
        d["variants"] = [_with_steps(graph, numbers) for graph in d["variants"]]

    return change


def _graphs_numbering(count: int) -> Change:
    def change(d: Document) -> None:
        # Nothing else is wrong with it: two more optional blocks give a graph for each
        # alone and, as the fifth, one for both, so every graph has its own set of them.
        for number in (1, 2):
            _step_role(d, number, required=False)
        plain = d["variants"][1]
        together = [[1, 2]] if count == 5 else []
        d["variants"].extend(_with_steps(plain, numbers) for numbers in ([1], [2], *together))

    return change


def _roles_in_no_fixed_order(d: Document) -> None:
    d["roles"] = {role["role"]: role for role in d["roles"]}


def _graph_with_no_blocks(d: Document) -> None:
    d["variants"][0]["nodes"] = []


def _malformed_code_prefix(d: Document) -> None:
    d["code_prefix"] = "Tickets"


def _role_sentence_too_long(d: Document) -> None:
    d["roles"][0]["connect"] = "c" * 201


BROKEN_DEFINITIONS: dict[str, tuple[Change, str]] = {
    "same-role-name": (_same_role_name, "Two roles with one name."),
    "same-block-id": (_same_block_id, "Two roles with one block ID."),
    "two-roles-for-one-rule": (_two_roles_for_one_rule, "Two roles for the same rule."),
    "no-review-role": (_no_review_role, "A type with no review."),
    "two-ai-drafts": (_two_ai_drafts, "A type with two AI drafts."),
    "result-that-differs-from-the-review": (
        _result_that_differs_from_the_review,
        "An accepted graph whose saved result is not exactly what was reviewed.",
    ),
    "block-that-runs-another-operation": (
        _block_that_runs_another_operation,
        "An accepted graph whose block does not match its role.",
    ),
    "graph-without-its-review": (
        _graph_without_its_review,
        "An accepted graph that lacks a required block.",
    ),
    "graph-with-an-unknown-block": (
        _graph_with_an_unknown_block,
        "An accepted graph with a block the type has no role for.",
    ),
    "reserved-packet-field": (
        _reserved_packet_field,
        "An accepted graph that maps a block into the AI draft's place in the review packet.",
    ),
    "draft-not-just-before-the-review": (
        _draft_not_just_before_the_review,
        "An accepted graph whose AI draft is not the step just before the review.",
    ),
    "block-that-reads-the-draft": (
        _block_that_reads_the_draft,
        "An accepted graph in which a block reads the AI draft.",
    ),
    "graphs-with-different-request-fields": (
        _graphs_with_different_request_fields,
        "Accepted graphs that do not share one set of request fields.",
    ),
    "two-graphs-with-the-same-optional-blocks": (
        _two_graphs_with_the_same_optional_blocks,
        "Two accepted graphs with the same set of optional blocks.",
    ),
    "optional-block-in-no-graph": (
        _optional_block_in_no_graph,
        "An optional block that no accepted graph contains.",
    ),
    "optional-block-in-every-graph": (
        _optional_block_in_every_graph,
        "A block every accepted graph contains, marked optional.",
    ),
    "optional-review": (_optional_review, "A review that is not required."),
    "operation-role-without-an-operation": (
        _operation_role_without_an_operation,
        "An operation role that names no operation.",
    ),
    "review-role-naming-an-operation": (
        _review_role_naming_an_operation,
        "A review role that names an operation.",
    ),
    "rule-role-without-a-rule": (_rule_role_without_a_rule, "A rule role that names no rule."),
    "ai-draft-that-is-no-operation": (
        _ai_draft_that_is_no_operation,
        "A rule marked as the AI draft.",
    ),
    "one-role": (_one_role, "A type with a single role."),
    "no-graphs": (_no_graphs, "A type with no accepted graph."),
    "field-no-operation-could-declare": (
        _field_no_operation_could_declare,
        "An accepted graph that maps into a field name no operation could declare.",
    ),
    "reserved-id-no-graph-uses": (
        _reserved_id_no_graph_uses,
        "A reserved workflow ID that the accepted graphs do not use.",
    ),
    "label-too-long": (_label_too_long, "A label longer than 40 characters."),
    "empty-noun": (_empty_noun, "An empty noun."),
    "unknown-entry": (_unknown_entry, "An entry the format does not have."),
    "another-format-version": (_another_format_version, "A format version other than 1."),
    "version-as-a-fraction": (_version_as_a_fraction, "A version written as 1.0."),
    "unknown-kind-of-block": (
        _unknown_kind_of_block,
        "A role for a kind of block no type has, with that block in every graph.",
    ),
    "description-of-401-characters": (
        _description_of(401),
        "A description one character longer than the format allows.",
    ),
    "thirteen-roles": (_roles_numbering(13), "One role more than a type may have."),
    "five-graphs": (_graphs_numbering(5), "One accepted graph more than a type may have."),
    "roles-in-no-fixed-order": (_roles_in_no_fixed_order, "Roles given as a mapping."),
    "graph-with-no-blocks": (_graph_with_no_blocks, "An accepted graph with no blocks."),
    "malformed-code-prefix": (_malformed_code_prefix, "A refusal prefix that is not a name."),
    "role-sentence-too-long": (
        _role_sentence_too_long,
        "A role sentence longer than 200 characters.",
    ),
}


def _reworded(d: Document) -> None:
    d["noun"] = "helpdesk review"


def _next_version(d: Document) -> None:
    d["version"] = 2


def _another_type(d: Document) -> None:
    d["id"] = "helpdesk-review"


def _described_beyond_ascii(d: Document) -> None:
    d["description"] = 'Révision des tickets — 票 \U0001f3ab,   and "quotes".'


def _reserving_its_own_id(d: Document) -> None:
    d["workflow_id"] = "ticket-review"


def _graph_that_names_a_type(d: Document) -> None:
    d["variants"][0]["certified_type"] = {"id": "anything", "version": 3, "digest": "ab" * 32}


OTHER_DEFINITIONS: dict[str, tuple[Change, str]] = {
    "reworded": (_reworded, "The ticket type under another noun: a different definition."),
    "next-version": (_next_version, "The ticket type as version 2."),
    "another-type": (_another_type, "The same blocks and graphs under another type ID."),
    "described-beyond-ascii": (
        _described_beyond_ascii,
        "A description outside ASCII, which the digest covers in its escaped form.",
    ),
    "description-of-400-characters": (
        _description_of(400),
        "The longest description the format allows.",
    ),
    "twelve-roles": (_roles_numbering(12), "As many roles as a type may have."),
    "four-graphs": (_graphs_numbering(4), "As many accepted graphs as a type may have."),
    "reserving-its-own-id": (
        _reserving_its_own_id,
        "A carried type that reserves the workflow ID its graphs use.",
    ),
    "graph-that-names-a-type": (
        _graph_that_names_a_type,
        "An accepted graph may itself carry a pin; no check reads it.",
    ),
}


def _spec_for(definition: Document) -> Document:
    """A workflow that fits a definition as closely as one can: its first graph, pinned to it."""
    variants = definition.get("variants")
    first = variants[0] if type(variants) is list and variants else None
    spec = copy.deepcopy(first) if type(first) is dict and first.get("nodes") else _ticket()
    return {**spec, "certified_type": _pin(definition)}


def _definition_rows(table: _Table, catalog: dict[str, Document]) -> None:
    step = {
        **_score_lookup("string", "done"),
        "inputs": [],
        "example_input": {},
        "outputs": [_field("done")],
        "fixture_response": {"done": "yes"},
    }
    catalog = {
        **catalog,
        **{name: {**catalog[MODEL.id], "id": name} for name in ("model.other.v1", "model.b.v1")},
        **{name: {**step, "id": name} for name in (f"extra.step-{n}.v1" for n in range(1, 10))},
    }
    for name, (change, about) in BROKEN_DEFINITIONS.items():
        definition = TICKETS.document()
        change(definition)
        table.release(
            f"definitions/refused/{name}",
            about,
            _material(_spec_for(definition), catalog, definition),
            accepted=False,
        )
    for name, (change, about) in OTHER_DEFINITIONS.items():
        definition = TICKETS.document()
        change(definition)
        table.release(
            f"definitions/release/{name}",
            about,
            _material(_spec_for(definition), catalog, definition),
            accepted=True,
            number=2,
        )
    reserving = TICKETS.document()
    _reserving_its_own_id(reserving)
    elsewhere = {**_ticket(workflow_id="tickets-emea"), "certified_type": _pin(reserving)}
    table.release(
        "definitions/refused/reserved-id-under-another-workflow-id",
        "A carried type that reserves a workflow ID accepts that ID only.",
        _material(elsewhere, catalog, reserving),
        accepted=False,
    )


# One wire form for the certified-type entries, and pins that do not name what is carried.


def _no_description(carried: Document) -> None:
    del carried["description"]


def _no_code_prefix(carried: Document) -> None:
    del carried["code_prefix"]


def _role_without_its_defaults(carried: Document) -> None:
    del carried["roles"][0]["required"], carried["roles"][0]["ai_draft"]


def _graph_without_a_default(carried: Document) -> None:
    del carried["variants"][0]["nodes"][0]["equals"]


def _whole_number_position(carried: Document) -> None:
    position = carried["variants"][0]["nodes"][0]["position"]
    position["x"] = int(position["x"])


def _explicit_empty_pin_in_a_graph(carried: Document) -> None:
    carried["variants"][0]["certified_type"] = None


OTHER_FORMS: dict[str, tuple[Change, str]] = {
    "no-description": (_no_description, "The carried definition without its empty description."),
    "no-code-prefix": (_no_code_prefix, "The carried definition without its default prefix."),
    "role-without-its-defaults": (
        _role_without_its_defaults,
        "A role of the carried definition without its default entries.",
    ),
    "graph-without-a-default": (
        _graph_without_a_default,
        "A block of an accepted graph without an entry that has a default.",
    ),
    "whole-number-position": (
        _whole_number_position,
        "A block position written as a whole number where the stored form has a fraction.",
    ),
    "explicit-empty-pin-in-a-graph": (
        _explicit_empty_pin_in_a_graph,
        "An accepted graph that says in so many words that it has no type.",
    ),
}

MALFORMED_PINS: dict[str, Any] = {
    "digest-that-is-no-digest": {"digest": "not-a-digest"},
    "version-zero": {"version": 0},
    "version-true": {"version": True},
    "version-as-a-fraction": {"version": 1.0},
    "id-that-is-no-name": {"id": "Ticket Review"},
    "extra-entry": {"label": "Ticket review"},
}


def _form_rows(table: _Table, catalog: dict[str, Document]) -> None:
    carried = TICKETS.document()
    pin = TICKETS.pin().model_dump()
    for name, (change, about) in OTHER_FORMS.items():
        other = TICKETS.document()
        change(other)
        material = _material(_ticket(), catalog, other)
        # The digest is that of the text as written, so only the form is in question.
        table.release(f"forms/refused/{name}", about, material, accepted=False)
    for name in ("no-description", "whole-number-position"):
        other = TICKETS.document()
        OTHER_FORMS[name][0](other)
        table.bundle(
            f"forms/refused/{name}/bundle",
            f"{OTHER_FORMS[name][1][:-1]}, in a bundle.",
            _content(_material(_ticket(), catalog, other)),
            accepted=False,
        )
    table.release(
        "forms/refused/definition-in-another-form-under-the-stored-digest",
        "The same other form under the digest of the stored form.",
        _material(_ticket(), catalog, {k: v for k, v in carried.items() if k != "description"}),
        accepted=False,
        recorded=digest(_material(_ticket(), catalog, carried)),
    )

    plain = _stored(sample_type.workflow())
    for name, level in (("workflow", "spec"), ("release", "material"), ("both", "both")):
        material = _material(copy.deepcopy(plain), catalog)
        if level in ("spec", "both"):
            material["spec"]["certified_type"] = None
        if level in ("material", "both"):
            material["certified_type"] = None
        table.release(
            f"forms/refused/empty-entry-on-the-{name}",
            "A release with no type cannot say so with an empty entry.",
            material,
            accepted=False,
        )
    for name in ("workflow", "content"):
        content = _content(_material(copy.deepcopy(plain), catalog))
        (content["workflow"] if name == "workflow" else content)["certified_type"] = None
        table.bundle(
            f"forms/refused/empty-entry-on-the-bundle-{name}",
            "A bundle with no type cannot say so with an empty entry.",
            content,
            accepted=False,
        )

    reworded = {**carried, "noun": "something else"}
    wrong: dict[str, tuple[Document, str]] = {
        "pinned-with-nothing-carried": (
            _material(_ticket(), catalog),
            "A pin for a type that is neither carried nor built in.",
        ),
        "pinned-with-an-empty-entry": (
            _material(_ticket(), catalog, certified_type=None),
            "A pinned workflow whose release says it carries no definition.",
        ),
        "another-definition-carried": (
            _material(_ticket(), catalog, reworded),
            "A pin for one definition beside a different definition.",
        ),
        "definition-with-no-pin": (
            _material(plain, catalog, carried),
            "A carried definition beside a workflow that names no type.",
        ),
        "pin-with-another-digest": (
            _material(
                {**_ticket(), "certified_type": {**pin, "digest": "0" * 64}}, catalog, carried
            ),
            "A pin whose digest is not that of the carried definition.",
        ),
        "pin-with-another-version": (
            _material({**_ticket(), "certified_type": {**pin, "version": 2}}, catalog, carried),
            "A pin for another version of the carried definition.",
        ),
        "pin-with-another-id": (
            _material({**_ticket(), "certified_type": {**pin, "id": "helpdesk"}}, catalog, carried),
            "A pin for another type ID with the carried definition's digest.",
        ),
        "pin-in-place-of-the-definition": (
            _material(_ticket(), catalog, pin),
            "Only a pin where the definition belongs.",
        ),
        "two-definitions": (
            _material(_ticket(), catalog, [carried, carried]),
            "Two definitions where one belongs.",
        ),
    }
    for name, (material, about) in wrong.items():
        table.release(f"pins/refused/{name}", about, material, accepted=False)
    for name in ("pinned-with-nothing-carried", "another-definition-carried"):
        material, about = wrong[name]
        table.bundle(
            f"pins/refused/{name}/bundle",
            f"{about[:-1]}, in a bundle.",
            _content(material),
            accepted=False,
        )
    for name, entries in MALFORMED_PINS.items():
        spec = {**_ticket(), "certified_type": {**pin, **entries}}
        table.release(
            f"pins/refused/{name}",
            "A pin that is not an ID, a whole version and a digest.",
            _material(spec, catalog, carried),
            accepted=False,
        )
    for name, value in (
        ("pin-without-a-digest", {"id": pin["id"], "version": pin["version"]}),
        ("pin-as-a-name", "ticket-review"),
        ("pin-in-a-list", [pin]),
    ):
        table.release(
            f"pins/refused/{name}",
            "A pin that is not an ID, a whole version and a digest.",
            _material({**_ticket(), "certified_type": value}, catalog, carried),
            accepted=False,
        )

    accepted = _release(_material(_ticket(), catalog, carried))

    def reordered(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: reordered(value[key]) for key in reversed(list(value))}
        return [reordered(item) for item in value] if isinstance(value, list) else value

    table.document(
        "release",
        "forms/release/keys-in-another-order",
        "Key order and white space are not part of the one form: the digest is of the content.",
        json.dumps(reordered(accepted)),
        True,
    )
    table.document(
        "bundle",
        "forms/bundle/keys-in-another-order",
        "The same for a bundle.",
        json.dumps(reordered(_bundle(_content(accepted["release"]["material"])))),
        True,
    )
    text = encoded(accepted)
    entry = '"certified_type":' + encoded(pin)
    table.document(
        "release",
        "forms/refused/an-entry-written-twice",
        "A document that gives one entry twice is ambiguous.",
        text.replace(entry, f"{entry},{entry}", 1),
        False,
    )


# Version-1 documents: a workflow of schema version 3, pinned to a type made from its own graph.


def _supplier_rows(table: _Table, catalog: dict[str, Document]) -> None:
    kind = type_tests._supplier_type()
    plain = _stored(make_bundle().content.workflow)
    pinned = {**plain, "certified_type": kind.pin().model_dump()}
    material = _material(pinned, catalog, kind.document())
    table.release(
        "supplier/release/pinned",
        "A version-1 release contract that carries a type with no rule and no AI draft.",
        material,
        accepted=True,
    )
    table.bundle(
        "supplier/bundle/pinned",
        "A version-1 bundle that carries the same type.",
        _content(material),
        accepted=True,
    )
    other = kind.document()
    del other["description"]
    table.bundle(
        "supplier/refused/definition-in-another-form",
        "A version-1 bundle keeps the one form for its carried definition as well.",
        _content(_material(pinned, catalog, other)),
        accepted=False,
    )
    empty = _content(_material(copy.deepcopy(plain), catalog))
    empty["workflow"]["certified_type"] = None
    table.bundle(
        "supplier/refused/empty-entry-on-the-workflow",
        "A version-1 bundle with no type cannot say so with an empty entry.",
        empty,
        accepted=False,
    )
    swapped = copy.deepcopy(pinned)
    for node in swapped["nodes"]:
        if node["kind"] in ("review", "publish"):
            del node["bindings"][sorted(node["bindings"])[0]]
    table.release(
        "supplier/refused/reviewed-field-dropped",
        "A version-1 release whose workflow departs from the type it carries.",
        _material(swapped, catalog, kind.document()),
        accepted=False,
    )

    # A version-1 bundle is verified against its content as the SDK stores it, so ordinary
    # entries may be left out; the carried definition alone keeps its one form.
    def content() -> Document:
        return _content(copy.deepcopy(material))

    tested = {**content(), "tests": [_stored(test) for test in make_bundle().content.tests]}
    table.bundle(
        "supplier/bundle/pinned-with-tests",
        "The pinned version-1 bundle with the example's saved tests.",
        tested,
        accepted=True,
    )
    left_out: dict[str, tuple[Change, str]] = {
        "workflow-default-left-out": (
            lambda c: c["workflow"]["inputs"][0].pop("nullable"),
            "A request field without an entry that has a default.",
        ),
        "operation-default-left-out": (
            lambda c: c["operations"][0]["inputs"][0].pop("nullable"),
            "An operation field without an entry that has a default.",
        ),
        "every-default-left-out": (_without_defaults, "Every entry that has a default left out."),
        "whole-number-positions-and-an-empty-review-entry": (
            _other_ordinary_forms,
            "Block positions written as whole numbers, and blocks that say they have no review.",
        ),
    }
    for name, (change, about) in left_out.items():
        other = copy.deepcopy(tested)
        change(other)
        table.bundle(
            f"supplier/bundle/{name}",
            f"{about[:-1]}, under the digest of the content as it is stored.",
            other,
            accepted=True,
            recorded=_stored_digest(other),
        )
    other = copy.deepcopy(tested)
    _without_defaults(other)
    bare = {"content": other, "digest": _stored_digest(other)}
    table.document(
        "bundle",
        "supplier/bundle/format-and-version-left-out",
        "A version-1 bundle may leave out its format and version as well.",
        encoded(bare),
        True,
    )
    other = content()
    other["workflow"]["inputs"][0].pop("nullable")
    table.bundle(
        "supplier/refused/default-left-out-under-the-digest-of-the-text",
        "The recorded digest is that of the stored content, not of the text as written.",
        other,
        accepted=False,
    )
    other = content()
    other["workflow"]["nodes"][0]["position"]["x"] = 7
    table.bundle(
        "supplier/refused/changed-position-under-the-stored-digest",
        "A position that differs from the stored one is a different bundle.",
        other,
        accepted=False,
        recorded=digest(content()),
    )

    # A whole number is stored as a fraction, and a whole number has no minus zero: a
    # coordinate written -0 is stored as 0.0. Only one written -0.0 is stored as -0.0.
    def coordinate(axis: str, value: Any) -> Document:
        other = content()
        other["workflow"]["nodes"][0]["position"][axis] = value
        return other

    for axis in ("x", "y"):
        zero = _stored_digest(coordinate(axis, 0.0))
        minus_zero = _stored_digest(coordinate(axis, -0.0))
        written = {
            f"bundle/coordinate-{axis}-written-minus-zero": (
                "-0",
                zero,
                "A coordinate written -0 is the whole number zero, stored as 0.0.",
            ),
            f"refused/coordinate-{axis}-written-minus-zero-under-the-digest-of-minus-zero-point-zero": (
                "-0",
                minus_zero,
                "So its digest is not that of a bundle whose coordinate is -0.0.",
            ),
            f"bundle/coordinate-{axis}-written-minus-zero-point-zero": (
                "-0.0",
                minus_zero,
                "A coordinate written -0.0 is stored as -0.0.",
            ),
            f"refused/coordinate-{axis}-written-minus-zero-point-zero-under-the-digest-of-zero": (
                "-0.0",
                zero,
                "So its digest is not that of a bundle whose coordinate is 0.0.",
            ),
        }
        for name, (token, recorded, about) in written.items():
            # The exact token is put in after encoding, which would write a whole zero as 0.
            text = encoded(_bundle(coordinate(axis, "@coordinate@"), recorded))
            table.document(
                "bundle",
                f"supplier/{name}",
                about,
                text.replace('"@coordinate@"', token),
                name.startswith("bundle/"),
            )

    def expecting(value: Any) -> Document:
        scenario = {
            "name": "expects",
            "inputs": pinned["example_input"],
            "status": "completed",
            "expected_fields": {"amount": value},
            "reason": None,
        }
        return {**content(), "tests": [scenario]}

    scenarios: dict[str, tuple[Any, bool, str]] = {
        "expecting-a-nested-result": (
            _nested(29),
            True,
            "An expected result may be nested deeper than 24 levels in a bundle that carries a type.",
        ),
        "expecting-a-result-nested-as-deep-as-the-format-allows": (
            _nested(59),
            True,
            "The document as a whole may nest 64 levels.",
        ),
        "expecting-a-result-nested-too-deep": (_nested(60), False, "It may not nest 65 levels."),
        "expecting-an-empty-list-nested-too-deep": (
            _nested(59, []),
            False,
            "An empty list at the 65th level is a level too.",
        ),
        "expecting-the-largest-number-every-client-reads": (
            2**53 - 1,
            True,
            "An expected result may hold the largest whole number every client reads exactly.",
        ),
        "expecting-a-number-no-client-reads-exactly": (
            2**53,
            False,
            "A bundle that carries a type holds no number outside that range.",
        ),
        "expecting-a-fraction-no-client-writes-alike": (
            1e16,
            False,
            "Nor a fraction outside it, which two clients would write differently.",
        ),
        "expecting-a-number-of-310-digits": (
            10**309,
            False,
            "Nor a whole number too long for any fraction to hold, refused in the ordinary way.",
        ),
    }
    for name, (value, accepted, about) in scenarios.items():
        folder = "bundle" if accepted else "refused"
        table.bundle(f"supplier/{folder}/{name}", about, expecting(value), accepted=accepted)
    table.release(
        "supplier/release/numbered-as-high-as-every-client-reads",
        "A release that carries a type may have the largest version every client reads exactly.",
        material,
        accepted=True,
        number=2**53 - 1,
    )
    table.release(
        "supplier/refused/release-numbered-beyond-every-client",
        "It may not have a version beyond that.",
        material,
        accepted=False,
        number=2**53,
    )


def _stored_digest(content: Document) -> str:
    """The digest a version-1 bundle records: that of its content as the SDK stores it."""
    return digest(BundleContent.model_validate(content))


def _nested(levels: int, inside: Any = 0) -> Any:
    for _ in range(levels):
        inside = [inside]
    return inside


_FIELD_DEFAULTS: Document = {
    "type": "string",
    "nullable": False,
    "enum": [],
    "format": None,
    "properties": [],
    "items": None,
    "max_items": 50,
    "required": True,
}


def _drop(entries: Document, defaults: Document) -> None:
    for key, value in defaults.items():
        if key in entries and entries[key] == value and type(entries[key]) is type(value):
            del entries[key]


def _field_without_defaults(field: Document) -> None:
    for inner in field.get("properties", []):
        _field_without_defaults(inner)
    if field.get("items") is not None:
        _field_without_defaults(field["items"])
    _drop(field, _FIELD_DEFAULTS)


def _without_defaults(content: Document) -> None:
    """Leave out every entry of a bundle's content that the SDK would fill in itself."""
    workflow = content["workflow"]
    _drop(workflow, {"schema_version": 1, "description": ""})
    for field in workflow["inputs"]:
        _field_without_defaults(field)
    for node in workflow["nodes"]:
        _drop(node, {"operation": None, "equals": None, "position": {"x": 0.0, "y": 0.0}})
        _drop(node.get("position", {}), {"x": 0.0, "y": 0.0})
        _drop(node.get("review", {}), {"expires_after_seconds": 3600})
        _drop(node.get("review", {}), {"evidence_max_age_seconds": 86400})
        for binding in node["bindings"].values():
            _drop(binding, {"path": []})
        _drop(node, {"bindings": {}})
    for edge in workflow["edges"]:
        _drop(edge, {"port": "next"})
    for operation in content["operations"]:
        for field in (*operation["inputs"], *operation["outputs"]):
            _field_without_defaults(field)
        for case in operation["fixture_cases"]:
            _drop(case, {"response": None})
            _drop(case, {"error": None})
        _drop(operation, {"schema_version": 1, "description": "", "fixture_cases": []})
    for test in content["tests"]:
        _drop(test, {"expected_fields": {}, "reason": None})
    _drop(content, {"tests": []})


def _other_ordinary_forms(content: Document) -> None:
    for node in content["workflow"]["nodes"]:
        position = node["position"]
        for axis in ("x", "y"):
            if position[axis].is_integer():
                position[axis] = int(position[axis])
        if node["kind"] != "review":
            node["review"] = None


# Workflows that no type governs, and the rule for model operations.


def _handover(model: Document) -> Document:
    """A small workflow that drafts a note with a model operation and saves it as a note."""
    spec = Workflow.model_validate(
        {
            "id": "handover",
            "name": "Handover",
            "inputs": [{"name": "topic", "type": "string"}],
            "example_input": {"topic": "A fictional handover."},
            "nodes": [
                {
                    "id": "draft",
                    "kind": "operation",
                    "label": "Draft the note",
                    "operation": model["id"],
                    "bindings": {
                        field["name"]: {"source": "input", "field": "topic"}
                        for field in model["inputs"]
                    },
                },
                {
                    "id": "save",
                    "kind": "publish",
                    "label": "Save",
                    "bindings": {"note": {"source": "draft", "field": model["outputs"][0]["name"]}},
                },
            ],
            "edges": [{"source": "draft", "target": "save"}],
        }
    )
    return _stored(spec)


def _field(name: str, **more: Any) -> Document:
    return {
        "name": name,
        "type": "string",
        "nullable": False,
        "enum": [],
        "format": None,
        "properties": [],
        "items": None,
        "max_items": 50,
        "required": True,
        **more,
    }


def _model(**changes: Any) -> Document:
    """A second scripted model operation, written out in full: one required text output."""
    return {
        "schema_version": 1,
        "id": "model.handover-note.v1",
        "label": "Draft handover note",
        "description": "",
        "connection": "scripted-model",
        "inputs": [_field("topic")],
        "outputs": [_field("note")],
        "example_input": {"topic": "A fictional handover."},
        "fixture_response": {"note": "Synthetic draft. Check it before use."},
        "fixture_cases": [],
        **changes,
    }


def _model_rows(table: _Table) -> None:
    def release(name: str, about: str, model: Document, accepted: bool) -> None:
        spec = _handover(model)
        # A workflow of schema version 1 cannot use a rich operation.
        spec["schema_version"] = max(spec["schema_version"], model["schema_version"])
        table.release(name, about, _material(spec, {model["id"]: model}), accepted=accepted)

    release(
        "models/release/second-model-operation",
        "A model operation with its own ID and one required text output is an AI draft.",
        _model(),
        True,
    )
    release(
        "models/release/another-version-of-the-built-in-id",
        "Any ID may use the model connection, the built-in one's next version included.",
        _model(id="model.summary.v2"),
        True,
    )
    text = _field("text")
    refused: dict[str, tuple[Document, str]] = {
        "two-outputs": (
            _model(
                outputs=[_field("note"), _field("tone")],
                fixture_response={"note": "Synthetic.", "tone": "calm"},
            ),
            "A new model operation that returns two fields.",
        ),
        "optional-output": (
            _model(schema_version=2, outputs=[_field("note", required=False)], fixture_response={}),
            "A new model operation whose text may be missing.",
        ),
        "nullable-output": (
            _model(
                schema_version=2,
                outputs=[_field("note", nullable=True)],
                fixture_response={"note": None},
            ),
            "A new model operation whose text may be null.",
        ),
        "number-output": (
            _model(outputs=[_field("note", type="number")], fixture_response={"note": 0.5}),
            "A new model operation that returns a number.",
        ),
        "object-output": (
            _model(
                schema_version=2,
                outputs=[_field("note", type="object", properties=[text])],
                fixture_response={"note": {"text": "x"}},
            ),
            "A new model operation that returns an object.",
        ),
        "list-output": (
            _model(
                schema_version=2,
                outputs=[_field("note", type="array", items={**text, "name": None})],
                fixture_response={"note": ["x"]},
            ),
            "A new model operation that returns a list.",
        ),
    }
    for name, (model, about) in refused.items():
        if model["outputs"][0]["items"] is not None:
            # An item schema has no name and no presence of its own.
            model["outputs"][0]["items"] = {
                key: value
                for key, value in model["outputs"][0]["items"].items()
                if key not in ("name", "required")
            }
        release(f"models/refused/{name}", about, model, False)
        release(
            f"models/release/{name}-on-a-fixture-connection",
            "The same contract on a connection that writes no draft is an ordinary operation.",
            {**model, "schema_version": 2, "connection": "synthetic-fixture"},
            True,
        )
    built_in = _stored(BUILT_IN_MODEL)
    built_in["outputs"].append({**built_in["outputs"][0], "name": "tone"})
    built_in["fixture_response"]["tone"] = "calm"
    release(
        "models/release/built-in-with-two-outputs",
        "The built-in model operation was never held to a shape here, and still is not.",
        built_in,
        True,
    )


def _unpinned_rows(table: _Table, catalog: dict[str, Document]) -> None:
    for include_summary in (True, False):
        label = "with-summary" if include_summary else "without-summary"
        spec = _stored(sample_type.workflow(include_summary=include_summary))
        material = _material(spec, catalog)
        table.release(
            f"unpinned/tickets/release/{label}",
            "The ticket graph with no pin is an ordinary workflow that carries nothing.",
            material,
            accepted=True,
        )
        table.bundle(
            f"unpinned/tickets/bundle/{label}",
            "The same unpinned workflow as a bundle.",
            _content(material),
            accepted=True,
        )
    wider = _stored(sample_type.workflow())
    wider["inputs"].append(_field("region"))
    wider["example_input"]["region"] = "emea"
    table.release(
        "unpinned/tickets/release/with-another-request-field",
        "The unpinned ticket workflow with one more required request field.",
        _material(wider, catalog),
        accepted=True,
        number=3,
    )
    supplier = make_bundle()
    table.document(
        "bundle",
        "unpinned/supplier/bundle",
        "The supplier example exactly as its bundle is stored today.",
        supplier.dumps(),
        True,
    )
    table.release(
        "unpinned/supplier/release",
        "The supplier example as a version-1 release contract.",
        _material(_stored(supplier.content.workflow), catalog),
        accepted=True,
    )
    for version in (1, 2):
        spec = {**_stored(fixtures.template()), "schema_version": version}
        table.release(
            f"unpinned/service-brief/release/schema-{version}",
            f"The starter workflow at schema version {version}.",
            _material(spec, catalog),
            accepted=True,
        )
    business = _stored(finance_domain.business_workflow())
    table.release(
        "unpinned/finance-business/release",
        "The original Finance workflow, which no certified type governs.",
        _material(business, catalog),
        accepted=True,
    )


# A type whose condition compares a number, for how number forms are compared.


def _gate_type(equals: Any = 1) -> CertifiedType:
    def role(name: str, label: str, kind: str, **more: Any) -> Document:
        return {
            "role": name,
            "node": name,
            "label": label,
            "detail": f"The {label} block.",
            "kind": kind,
            "connect": f"Connect the {label} block as the template shows.",
            "draft_use": "feed another block",
            **more,
        }

    return CertifiedType.model_validate(
        {
            "id": "score-gate",
            "version": 1,
            "label": "Score gate",
            "noun": "score gate",
            "roles": [
                role("lookup", "Score lookup", "operation", operation="score.lookup.v1"),
                role("gate", "Gate", "condition", required=False),
                role("review", "Review", "review"),
                role("save", "Save result", "publish"),
            ],
            "variants": [_gate(equals, [1, 2]), _gate(equals, [1, 2], with_gate=False)],
        }
    )


def _gate(equals: Any, levels: list[Any], *, with_gate: bool = True) -> Document:
    saved = {
        "case_id": {"source": "input", "field": "case_id"},
        "level": {"source": "input", "field": "level"},
    }
    gate = {
        "id": "gate",
        "kind": "condition",
        "label": "Is the score one",
        "bindings": {"value": {"source": "lookup", "field": "score"}},
        "equals": equals,
    }
    through_the_gate = [
        {"source": "lookup", "target": "gate"},
        {"source": "gate", "target": "review", "port": "yes"},
        {"source": "gate", "target": "review", "port": "no"},
    ]
    return _stored(
        Workflow.model_validate(
            {
                "schema_version": 3,
                "id": "score-gate",
                "name": "Score gate",
                "inputs": [
                    {"name": "case_id", "type": "string"},
                    {"name": "level", "type": "number", "enum": levels},
                ],
                "example_input": {"case_id": "CASE-1", "level": levels[0]},
                "nodes": [
                    {
                        "id": "lookup",
                        "kind": "operation",
                        "label": "Look up the score",
                        "operation": "score.lookup.v1",
                        "bindings": {"case_id": {"source": "input", "field": "case_id"}},
                    },
                    *([gate] if with_gate else []),
                    {
                        "id": "review",
                        "kind": "review",
                        "label": "Review",
                        "bindings": saved,
                        "review": {},
                    },
                    {"id": "save", "kind": "publish", "label": "Save", "bindings": saved},
                ],
                "edges": [
                    *(
                        through_the_gate
                        if with_gate
                        else [{"source": "lookup", "target": "review"}]
                    ),
                    {"source": "review", "target": "save", "port": "approved"},
                ],
            }
        )
    )


def _score_lookup(kind: str, score: Any) -> Document:
    return {
        "schema_version": 1,
        "id": "score.lookup.v1",
        "label": "Look up a score",
        "description": "",
        "connection": "snowflake-fixture",
        "inputs": [_field("case_id")],
        "outputs": [_field("score", type=kind)],
        "example_input": {"case_id": "CASE-1"},
        "fixture_response": {"score": score},
        "fixture_cases": [],
    }


def _number_rows(table: _Table) -> None:
    kind = _gate_type()
    pin = kind.pin().model_dump()
    rows: dict[str, tuple[Any, list[Any], Document, bool, str]] = {
        "as-the-type-writes-it": (
            1,
            [1, 2],
            _score_lookup("integer", 1),
            True,
            "A condition and a request field written with the numbers the type uses.",
        ),
        "whole-numbers-as-fractions": (
            1.0,
            [1.0, 2.0],
            _score_lookup("number", 1.0),
            True,
            "1.0 where the type says 1 is the same number, though the digests differ.",
        ),
        "true-for-one": (
            True,
            [1, 2],
            _score_lookup("boolean", True),
            False,
            "true is not the number 1: a condition that compares with it departs from the type.",
        ),
        "another-number": (
            2,
            [1, 2],
            _score_lookup("integer", 2),
            False,
            "A condition that compares with another number departs from the type.",
        ),
        "another-request-level": (
            1,
            [1, 3],
            _score_lookup("integer", 1),
            False,
            "A request field that allows another number departs from the type.",
        ),
        "text-for-one": (
            "1",
            [1, 2],
            {
                **_score_lookup("integer", 1),
                "outputs": [_field("score")],
                "fixture_response": {"score": "1"},
            },
            False,
            'The text "1" is not the number 1.',
        ),
    }
    for name, (equals, levels, lookup, accepted, about) in rows.items():
        spec = {**_gate(equals, levels), "certified_type": pin}
        material = _material(spec, {lookup["id"]: lookup}, kind.document())
        folder = "release" if accepted else "refused"
        table.release(f"numbers/{folder}/{name}", about, material, accepted=accepted)

    yes = _gate_type(True)
    flag = _score_lookup("boolean", True)
    for name, equals, lookup, accepted, about in (
        (
            "true-where-the-type-says-true",
            True,
            flag,
            True,
            "A boolean equals the same boolean.",
        ),
        (
            "one-where-the-type-says-true",
            1,
            _score_lookup("integer", 1),
            False,
            "The number 1 is not true.",
        ),
    ):
        spec = {**_gate(equals, [1, 2]), "certified_type": yes.pin().model_dump()}
        material = _material(spec, {lookup["id"]: lookup}, yes.document())
        folder = "release" if accepted else "refused"
        table.release(f"numbers/{folder}/{name}", about, material, accepted=accepted)

    # A graph the workflow does not use is part of the definition all the same.
    lookup = _score_lookup("integer", 1)
    plain = _gate(1, [1, 2], with_gate=False)
    table.release(
        "numbers/release/without-the-optional-condition",
        "The same type without its optional condition.",
        _material({**plain, "certified_type": pin}, {lookup["id"]: lookup}, kind.document()),
        accepted=True,
    )
    for name, equals, accepted, about in (
        (
            "largest-number-every-client-reads-in-another-graph",
            2**53 - 1,
            True,
            "A graph may compare with the largest whole number every client reads exactly.",
        ),
        (
            "number-no-client-reads-exactly-in-another-graph",
            2**53,
            False,
            "A definition holds no number outside the range every client reads exactly, "
            "even in a graph this workflow does not use and beside an operation it cannot see.",
        ),
        (
            "fraction-no-client-writes-alike-in-another-graph",
            1e16,
            False,
            "Nor a fraction outside that range, which two clients would write differently.",
        ),
        (
            "number-of-310-digits-in-another-graph",
            10**309,
            False,
            "Nor a whole number too long for any fraction to hold, refused in the ordinary way.",
        ),
    ):
        definition = kind.document()
        _node(definition["variants"][0], id="gate")["equals"] = equals
        material = _material(
            {**plain, "certified_type": _pin(definition)}, {lookup["id"]: lookup}, definition
        )
        folder = "release" if accepted else "refused"
        table.release(f"numbers/{folder}/{name}", about, material, accepted=accepted)


# What an approval of a review packet lets a release save.

ADMITTED = ("caller", "synthetic_source", "derived", "human_decision")
UNRECOGNISED = ("model-gateway", "mcp", "unknown-new-kind", "AI_DRAFT", "Derived", "", "ai-draft")


def _reviewed(table: _Table, release: str) -> Document:
    """A packet of every field the release's review shows, with values of several JSON kinds."""
    wire = json.loads(text_of(table.rows[release], table.parts))
    review = next(n for n in wire["release"]["material"]["spec"]["nodes"] if n["kind"] == "review")
    values: list[Any] = ["standard", 60, 0.5, {"value": [1, 2.0, None]}, True, None]
    return {name: values[index % len(values)] for index, name in enumerate(review["bindings"])}


def _saved_rows(table: _Table) -> None:
    governed = {
        "pricing-with-summary": "pricing/release/with-summary",
        "pricing-without-summary": "pricing/release/without-summary",
        "pricing-as-the-canvas-saves-it": "pricing/release/with-summary-as-the-canvas-saves-it",
        "tickets-with-summary": "tickets/release/with-summary",
        "tickets-without-summary": "tickets/release/without-summary",
        "tickets-rule-version-2": "tickets/release/rule-version-2",
        "supplier-pinned": "supplier/release/pinned",
        "score-gate": "numbers/release/as-the-type-writes-it",
    }
    for label, release in governed.items():
        reviewed = _reviewed(table, release)
        origins = dict.fromkeys(reviewed, "derived")
        first = next(iter(reviewed))
        draft = ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "ai_draft"})
        packets: dict[str, tuple[Document, Document, str]] = {
            "reviewed-fields": (reviewed, origins, "Exactly the reviewed fields."),
            "with-the-labelled-draft": (*draft, "The reviewed fields and one labelled AI draft."),
            "draft-that-is-not-text": (
                {**reviewed, "ai_summary": 7},
                draft[1],
                "A draft that is not text.",
            ),
            "draft-not-labelled-as-one": (
                draft[0],
                {**origins, "ai_summary": "derived"},
                "A draft that is not labelled as written by AI.",
            ),
            "another-extra-field": (
                {**reviewed, "other": "text"},
                {**origins, "other": "ai_draft"},
                "A field the review did not show, under another name.",
            ),
            "draft-and-another-extra-field": (
                {**draft[0], "other": "text"},
                {**draft[1], "other": "ai_draft"},
                "The labelled draft and one more field the review did not show.",
            ),
            "reviewed-field-written-by-ai": (
                reviewed,
                {**origins, first: "ai_draft"},
                "A reviewed field labelled as written by AI.",
            ),
            "no-origins": (reviewed, {}, "Fields with no origins."),
            "origin-without-its-field": (
                reviewed,
                draft[1],
                "An origin for a field the packet does not have.",
            ),
            "admitted-origins": (
                reviewed,
                {
                    name: ADMITTED[index % len(ADMITTED)]
                    for index, name in enumerate(reversed(list(reviewed)))
                },
                "Every origin the shared policy admits as not written by AI.",
            ),
            "one-reviewed-field-missing": (
                {name: value for name, value in reviewed.items() if name != first},
                {name: value for name, value in origins.items() if name != first},
                "Fewer fields than were reviewed; their presence is checked elsewhere.",
            ),
            "whole-number-written-as-a-fraction": (
                {**reviewed, first: 1.0},
                origins,
                "A reviewed number written 1.0 is saved as 1.0, the form its digest covers.",
            ),
            "whole-number": (
                {**reviewed, first: 1},
                origins,
                "A reviewed number written 1 is saved as 1.",
            ),
            "fraction-beside-the-labelled-draft": (
                {**draft[0], first: 1.0},
                draft[1],
                "The number keeps its written form when the labelled draft is left out.",
            ),
            "whole-number-beside-the-labelled-draft": (
                {**draft[0], first: 1},
                draft[1],
                "So does a number written without a fraction.",
            ),
        }
        if label.startswith("tickets-with"):
            for origin in UNRECOGNISED:
                packets[f"unrecognised-origin-{origin or 'empty'}"] = (
                    reviewed,
                    {**origins, first: origin},
                    "A producer the shared policy has never admitted is treated as AI.",
                )
            packets["draft-under-an-unrecognised-origin"] = (
                draft[0],
                {**origins, "ai_summary": "model-gateway"},
                "An unrecognised origin does not make a field the one labelled draft.",
            )
        else:
            packets["unrecognised-origin"] = (
                reviewed,
                {**origins, first: "model-gateway"},
                "A producer the shared policy has never admitted is treated as AI.",
            )
        for name, (fields, sources, about) in packets.items():
            table.saved(f"saved/{label}/{name}", about, release, fields, sources)

    ungoverned = {
        "tickets-unpinned": "unpinned/tickets/release/with-summary",
        "tickets-draft-saved-as-a-note": "unpinned/tickets-draft-saved-as-a-note",
        "supplier-unpinned": "unpinned/supplier/release",
        "finance-business": "unpinned/finance-business/release",
        "pricing-graph-under-another-id": "pricing/same-graph-under-another-id",
    }
    for label, release in ungoverned.items():
        reviewed = _reviewed(table, release) or {"note": "text"}
        origins = dict.fromkeys(reviewed, "derived")
        for name, fields, sources in (
            ("reviewed-fields", reviewed, origins),
            (
                "with-a-draft",
                {**reviewed, "ai_summary": "A draft."},
                {**origins, "ai_summary": "ai_draft"},
            ),
            ("no-origins", reviewed, {}),
            ("unrecognised-origin", reviewed, dict.fromkeys(reviewed, "model-gateway")),
        ):
            table.saved(
                f"saved/{label}/{name}",
                "A workflow that no type governs saves the exact packet.",
                release,
                fields,
                sources,
            )


def _difference_rows(table: _Table, catalog: dict[str, Document]) -> None:
    """Documents with no certified type that the client has always read more strictly."""
    stored_form = (
        "The client reads a version-1 bundle that names no type in its stored form only, as "
        "it did before types; the SDK verifies it against its content as validated."
    )
    range_of_numbers = (
        "The client refuses a number outside the range it reads exactly anywhere in a "
        "document, and cannot write a larger one as the SDK does; the SDK limits numbers "
        "only where a schema owns them, unless the document carries a type."
    )
    supplier = _content(_material(_stored(make_bundle().content.workflow), catalog))
    supplier["tests"] = [_stored(test) for test in make_bundle().content.tests]

    def expecting(content: Document, value: Any) -> Document:
        scenario = {
            "name": "expects",
            "inputs": content["workflow"]["example_input"],
            "status": "completed",
            "expected_fields": {"amount": value},
            "reason": None,
        }
        return {**copy.deepcopy(content), "tests": [scenario]}

    other = copy.deepcopy(supplier)
    other["workflow"]["inputs"][0].pop("nullable")
    table.difference(
        "bundle",
        "unpinned/supplier/bundle/default-left-out",
        "A version-1 bundle with no type and one default left out.",
        _bundle(other, _stored_digest(other)),
        stored_form,
    )
    pricing = _content(_material(_pricing(True), catalog))
    _without_defaults(pricing)
    table.difference(
        "bundle",
        "unpinned/pricing/bundle/every-default-left-out",
        "The pricing review, governed through its workflow ID alone, with its defaults left out.",
        _bundle(pricing, _stored_digest(pricing)),
        stored_form,
    )
    table.difference(
        "bundle",
        "unpinned/supplier/bundle/expecting-a-nested-result",
        "A version-1 bundle with no type whose expected result nests 29 levels.",
        _bundle(expecting(supplier, _nested(29))),
        "The client reads a version-1 bundle that names no type to 24 levels, as it did "
        "before types; the SDK reads every bundle to 64.",
    )
    table.difference(
        "bundle",
        "unpinned/supplier/bundle/expecting-a-number-no-client-reads-exactly",
        "A version-1 bundle with no type whose expected result is 2 to the power 53.",
        _bundle(expecting(supplier, 2**53)),
        range_of_numbers,
    )
    table.difference(
        "bundle",
        "unpinned/supplier/bundle/expecting-a-number-of-310-digits",
        "A version-1 bundle with no type whose expected result is a whole number of 310 digits.",
        _bundle(expecting(supplier, 10**309)),
        range_of_numbers,
    )
    # The ticket workflow without its AI summary, whose model operation the client refused
    # outright before it read types: these differences are older than that.
    plain = _stored(sample_type.workflow(include_summary=False))
    tickets = _content(_material(plain, catalog))
    table.difference(
        "bundle",
        "unpinned/tickets/bundle/expecting-a-number-no-client-reads-exactly",
        "A version-2 bundle with no type whose expected result is 2 to the power 53.",
        _bundle(expecting(tickets, 2**53)),
        range_of_numbers,
    )
    table.difference(
        "bundle",
        "unpinned/tickets/bundle/expecting-an-empty-list-nested-too-deep",
        "A version-2 bundle with no type whose expected result ends in an empty list at "
        "the 65th level.",
        _bundle(expecting(tickets, _nested(59, []))),
        "The client counts a level when it reads what is inside it, so an empty list at "
        "the 65th level passes; the SDK counts every list. A bundle that carries a type "
        "is counted as the SDK counts.",
    )
    table.difference(
        "release",
        "unpinned/supplier/release/numbered-beyond-every-client",
        "A release with no type whose version is 2 to the power 53.",
        _release(_material(_stored(make_bundle().content.workflow), catalog), 2**53),
        "The SDK bounds a release's version only when the release carries a type; the "
        "client reads no number it cannot read exactly.",
    )


def _comparison_rows(table: _Table) -> None:
    pairs = {
        "type-added": ("unpinned/tickets/release/with-summary", "tickets/release/second-release"),
        "type-removed": ("tickets/release/second-release", "unpinned/tickets/release/with-summary"),
        "another-definition": ("tickets/release/with-summary", "definitions/release/reworded"),
        "another-version": ("tickets/release/with-summary", "definitions/release/next-version"),
        "another-type": ("tickets/release/with-summary", "definitions/release/another-type"),
        "same-type-published-again": (
            "tickets/release/with-summary",
            "tickets/release/second-release",
        ),
        "same-release": ("tickets/release/with-summary", "tickets/release/with-summary"),
        "same-type-another-rule-version": (
            "tickets/release/with-summary",
            "tickets/release/rule-version-2",
        ),
        "type-added-and-rule-changed": (
            "unpinned/tickets/release/with-summary",
            "tickets/release/rule-version-2",
        ),
        "type-removed-and-request-widened": (
            "tickets/release/with-summary",
            "unpinned/tickets/release/with-another-request-field",
        ),
        "optional-block-removed": (
            "tickets/release/with-summary",
            "tickets/release/without-summary",
        ),
        "no-type-either-side": (
            "unpinned/tickets/release/with-summary",
            "unpinned/tickets/release/without-summary",
        ),
        "pricing-pinned-in-so-many-words": (
            "pricing/release/with-summary",
            "pricing/pinned-and-carried",
        ),
    }
    for name, (before, after) in pairs.items():
        table.comparison(
            f"compare/{name}",
            "How a consumer of the first release should treat the second.",
            before,
            after,
        )


def _project(table: _Table) -> Document:
    """The TypeScript project exported from a pinned release, to be checked where Node runs."""
    release = "tickets/release/with-summary"
    contract = ReleaseContract.load(text_of(table.rows[release], table.parts))
    return {"release": release, "files": generate_integration_project(contract, "typescript")}


def table() -> Document:
    """Every row and what the SDK answers for it now."""
    built = _Table()
    catalog = _catalog()
    for name in sorted(catalog):
        built.share(f"operation:{name}", catalog[name])
    for version in (1, 2):
        built.share(f"rule:{version}", _stored(sample_type.rule(version)))
    built.share("type:tickets", TICKETS.document())
    built.share("type:pricing", types.builtin()[0].document())
    built.share("tickets:roles", TICKETS.document()["roles"])
    for label, graph in zip(("with", "without"), TICKETS.document()["variants"], strict=True):
        built.share(f"tickets:graph:{label}-summary", graph)
    built.share("pricing:request-fields", _pricing(True)["inputs"])
    built.share("pricing:example-request", _pricing(True)["example_input"])
    _pricing_rows(built, catalog)
    _ticket_rows(built, catalog)
    _definition_rows(built, catalog)
    _form_rows(built, catalog)
    _supplier_rows(built, catalog)
    _unpinned_rows(built, catalog)
    _model_rows(built)
    _number_rows(built)
    _saved_rows(built)
    _comparison_rows(built)
    _difference_rows(built, catalog)
    used = {
        piece["part"]
        for row in (*built.rows.values(), *built.differences.values())
        for piece in row.get("text", [])
        if type(piece) is dict
    }
    return {
        "schema_version": 1,
        "generated_by": "scripts/build_type_parity.py",
        "parts": {name: part for name, part in sorted(built.parts.items()) if name in used},
        "rows": list(built.rows.values()),
        "differences": list(built.differences.values()),
        "project": _project(built),
    }


def fixture_text() -> str:
    """The exact text of the table: one row to a line, so a change to a row reads as one."""
    document = table()

    def line(value: Any) -> str:
        return json.dumps(value, ensure_ascii=True, sort_keys=True, allow_nan=False)

    parts = ",\n".join(f"  {line(name)}: {line(part)}" for name, part in document["parts"].items())
    rows = ",\n".join(f"  {line(row)}" for row in document["rows"])
    differences = ",\n".join(f"  {line(row)}" for row in document["differences"])
    files = ",\n".join(
        f"   {line(name)}: {line(content)}"
        for name, content in sorted(document["project"]["files"].items())
    )
    return (
        "{\n"
        f' "differences": [\n{differences}\n ],\n'
        f' "generated_by": {line(document["generated_by"])},\n'
        f' "parts": {{\n{parts}\n }},\n'
        f' "project": {{\n  "files": {{\n{files}\n  }},\n'
        f'  "release": {line(document["project"]["release"])}\n }},\n'
        f' "rows": [\n{rows}\n ],\n'
        f' "schema_version": {document["schema_version"]}\n'
        "}\n"
    )


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=FIXTURE)
    parser.add_argument(
        "--check", action="store_true", help="Fail if the table differs; write nothing"
    )
    args = parser.parse_args(arguments)
    expected = fixture_text()
    rows = json.loads(expected)["rows"]
    if args.check:
        # Compared as bytes, so a file that differs only in its line endings is stale too.
        current = args.output.read_bytes() if args.output.is_file() else None
        drift = [args.output.name] if current != expected.encode("utf-8") else []
        print(json.dumps({"schema_version": 1, "drift": drift, "rows": len(rows)}))
        return int(bool(drift))
    args.output.write_text(expected, encoding="utf-8", newline="\n")
    print(json.dumps({"output": str(args.output), "rows": len(rows)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
