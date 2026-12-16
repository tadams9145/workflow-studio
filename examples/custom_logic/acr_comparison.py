"""Rehearse a nonauthoritative ACR line-rule comparison using only local synthetic fixtures."""

import argparse
import json
from collections.abc import Callable
from datetime import datetime, timedelta
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, FinanceClient, StudioRequestError
from workflow_studio_sdk.contracts import digest
from workflow_studio_sdk.logic_contract import FrozenLogic
from workflow_studio_sdk.models import RunView
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_sdk.reviews import ReviewRecord
from workflow_studio_server import finance_domain
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from examples.custom_logic.acr_rule import line_inputs, rule_definition
from examples.finance_review import business

FIXTURE_TIME = "2026-11-16T12:00:00+00:00"
CANDIDATE_WORKFLOW = "acr-demo-line-comparison"
OUTPUTS = ("outcome", "delta", "meets_pc1", "meets_preferred")


class RehearsalMismatch(RuntimeError):
    """An expected evidence comparison or authority control failed."""


def _require(condition: bool, description: str) -> None:
    if not condition:
        raise RehearsalMismatch(description)


def _denied(action: Callable[[], object], code: str, *, status: int = 409) -> str:
    try:
        action()
    except StudioRequestError as error:
        _require(error.status_code == status and error.code == code, "Unexpected authority denial.")
        return code
    raise RehearsalMismatch("A synthetic authority control allowed a prohibited transition.")


def _snapshot(
    acr_id: str,
    *,
    requested: str = "120.00",
    revision: int = 1,
    opa_status: str = "none",
    source_as_of: str = FIXTURE_TIME,
) -> dict[str, Any]:
    dossier = finance_domain.example_dossier(source_as_of)
    document = dossier["documents"][0]
    document["text"] = (
        document["text"]
        .replace(f"|{dossier['acr_id']}|1|", f"|{acr_id}|{revision}|")
        .replace("|120.00|", f"|{requested}|")
        .replace("|none\n", f"|{opa_status}\n")
    )
    dossier.update(acr_id=acr_id, revision=revision, opa_status=opa_status)
    dossier["changes"][0]["requested"] = requested
    return dossier


def _candidate_release(author: Client, activator: Client) -> tuple[ReleaseContract, FrozenLogic]:
    definition = rule_definition()
    saved = author.save_logic_definition(
        definition, revision=0, visibility="private", workflow_id=CANDIDATE_WORKFLOW
    )
    tested = author.test_logic_definition(saved.id, revision=saved.revision, digest=saved.digest)
    _require(
        tested.passed and tested.analysis.status == "proven" and saved.digest == digest(definition),
        "The candidate has not passed exact independent rule qualification.",
    )
    frozen = author.publish_logic_definition(saved.id, revision=saved.revision, digest=saved.digest)
    pin = {"id": frozen.id, "version": frozen.version, "digest": frozen.digest}
    spec = {
        "id": CANDIDATE_WORKFLOW,
        "name": "Fictional ACR line comparison",
        "schema_version": 4,
        "inputs": definition["inputs"],
        "example_input": definition["cases"][0]["inputs"],
        "logic_definitions": {frozen.digest: frozen.model_dump()},
        "nodes": [
            {
                "id": "compare",
                "kind": "logic",
                "label": "Calculate candidate evidence",
                "logic": pin,
                "bindings": {
                    field["name"]: {"source": "input", "field": field["name"]}
                    for field in definition["inputs"]
                },
            },
            {
                "id": "publish",
                "kind": "publish",
                "label": "Save comparison evidence",
                "bindings": {name: {"source": "compare", "field": name} for name in OUTPUTS},
            },
        ],
        "edges": [{"source": "compare", "target": "publish", "port": "next"}],
    }
    draft = author.save(spec, 0)
    published = author.publish(CANDIDATE_WORKFLOW, draft["revision"])
    activator.activate(published["id"])
    contract = author.get_release_contract(published["id"])
    material = contract.release.material
    _require(
        contract.schema_version == 2
        and not material.operations
        and material.spec.logic_definitions == {frozen.digest: frozen}
        and material.spec.nodes[0].logic is not None
        and material.spec.nodes[0].logic.model_dump() == pin
        and contract.release.digest == digest(material),
        "The candidate release did not preserve the separate exact rule pin.",
    )
    return contract, frozen


def _authority_release(author: Client, approver: Client, activator: Client) -> ReleaseContract:
    contract = author.get_release_contract(
        business.install(author, approver=approver, activator=activator)["id"]
    )
    material = contract.release.material
    _require(
        contract.schema_version == 1
        and material.spec.model_dump() == finance_domain.business_workflow().model_dump()
        and {name: digest(op) for name, op in material.operations.items()}
        == finance_domain.operation_digests()
        and not material.spec.logic_definitions
        and contract.release.digest == digest(material),
        "The Finance release did not match the unchanged canonical fixture.",
    )
    return contract


def _pending_review(
    studio: Studio,
    author: Client,
    reviewer: Client,
    release: ReleaseContract,
    source: dict[str, Any],
    key: str,
) -> tuple[RunView, ReviewRecord]:
    inputs = {"generation": source["generation"], "dossier": source["dossier"]}
    accepted = author.submit_run(release.release.id, inputs, f"authority-{key}")
    _require(accepted.status == "queued" and studio.work_next(), "Finance run was not queued.")
    run = author.get_run(accepted.id)
    if run.status != "awaiting_review" or run.approval is None:
        raise RehearsalMismatch("Finance did not pause for independent review.")
    review = reviewer.get_review(run.approval.review_id)
    packet = review.packet
    _require(
        run.release_id == packet.release_id == release.release.id
        and run.release_digest == packet.release_digest == release.release.digest
        and run.id == packet.run_id
        and packet.workflow_id == release.release.workflow_id
        and packet.submitter == "author"
        and review.status == "pending"
        and run.approval.packet_digest == review.packet_digest == digest(packet)
        and digest(run.inputs) == digest(inputs),
        "Finance review was not bound to the exact release and source generation.",
    )
    return run, review


def _decision(
    review: ReviewRecord, verdict: Literal["approve", "reject"], key: str
) -> DecisionRequest:
    return DecisionRequest(
        packet_digest=review.packet_digest,
        decision=verdict,
        reason="Independently checked the exact fictional Finance proposal.",
        idempotency_key=f"verdict-{key}",
    )


def _authority_line(
    reviewer: Client,
    run: RunView,
    review: ReviewRecord,
    source: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any]]:
    dossier = source["dossier"]
    (line,) = dossier["changes"]
    fields = review.packet.fields
    (finding,) = fields["findings"]
    citation = finding["citation"]
    document = next(doc for doc in dossier["documents"] if doc["id"] == line["document_id"])
    cited_line = document["text"].splitlines()[1]
    exact_line = "|".join(
        (
            "CHANGE",
            *(
                line[key]
                for key in (
                    "id",
                    "kind",
                    "current",
                    "requested",
                    "pc1",
                    "preferred",
                    "currency",
                    "unit",
                )
            ),
        )
    )
    assess = reviewer.get_evidence(run.id, run.receipts["assess"])
    dossier_digest = digest(dossier)
    _require(
        fields["synthetic"] is True
        and fields["acr_id"] == source["acr_id"] == dossier["acr_id"]
        and fields["revision"] == source["revision"] == dossier["revision"]
        and fields["agreement_id"] == dossier["agreement_id"]
        and fields["source_as_of"] == dossier["source_as_of"]
        and fields["policy_id"] == dossier["policy_id"]
        and fields["policy_digest"] == finance_domain.POLICY_DIGEST
        and fields["context"]["opa_status"] == dossier["opa_status"]
        and finding["id"] == line["id"]
        and finding["kind"] == line["kind"]
        and citation["document_id"] == document["id"]
        and citation["line"] == 2
        and cited_line == exact_line
        and citation["document_digest"] == sha256(document["text"].encode()).hexdigest()
        and assess.operation_id == finance_domain.ASSESS_OPERATION
        and assess.release_digest == run.release_digest
        and assess.request_digest == digest({"dossier": dossier})
        and assess.lineage["dossier"].value_digest == dossier_digest
        and assess.origin == "synthetic_source"
        and assess.payload == fields
        and assess.content_digest == digest(fields)
        and review.packet.receipt_digests[assess.id]
        == digest(assess.model_dump(mode="json", exclude_unset=True)),
        "Finance assessment evidence did not bind to the exact registered source and cited line.",
    )
    comparison = finding["comparison"]
    if comparison is None:
        opa = reviewer.get_evidence(run.id, run.receipts["opa-in-flight"])
        _require(
            finding["outcome"] == "opa_in_flight"
            and opa.operation_id == finance_domain.OPA_OPERATION
            and opa.release_digest == run.release_digest
            and opa.request_digest == digest({"dossier": dossier})
            and opa.payload == {"opa_status": "in_flight", "held_change_ids": [line["id"]]}
            and review.packet.receipt_digests[opa.id]
            == digest(opa.model_dump(mode="json", exclude_unset=True)),
            "The OPA hold did not preserve the exact reviewed no-comparison evidence.",
        )
    else:
        _require(
            all(
                comparison[key] == line[key]
                for key in ("current", "requested", "pc1", "preferred", "currency", "unit")
            ),
            "Finance comparison used facts different from the source line.",
        )
    projection = {
        "outcome": finding["outcome"],
        **{key: comparison[key] if comparison is not None else None for key in OUTPUTS[1:]},
    }
    return projection, {
        "case_id": source["acr_id"],
        "generation": source["generation"],
        "source_revision": source["revision"],
        "dossier_digest": dossier_digest,
        "line_id": line["id"],
        "line_digest": digest(line),
        "cited_line_sha256": sha256(cited_line.encode()).hexdigest(),
        "document_digest": citation["document_digest"],
        "policy_digest": fields["policy_digest"],
        "finance_run_id": run.id,
        "finance_receipt_id": assess.id,
        "finance_receipt_digest": review.packet.receipt_digests[assess.id],
        "finance_output_digest": assess.content_digest,
        "review_packet_digest": review.packet_digest,
        "recommendation": fields["recommendation"],
    }


def _compare_line(
    studio: Studio,
    author: Client,
    contract: ReleaseContract,
    frozen: FrozenLogic,
    source: dict[str, Any],
    baseline: dict[str, Any],
    key: str,
) -> dict[str, Any]:
    dossier = source["dossier"]
    (line,) = dossier["changes"]
    projected = line_inputs(dossier, line)
    expected_inputs = {
        "opa_status": dossier["opa_status"],
        **{
            name: line[name]
            for name in ("kind", "currency", "unit", "current", "requested", "pc1", "preferred")
        },
    }
    _require(projected == expected_inputs, "Candidate inputs differ from the cited line.")
    accepted = author.submit_run(contract.release.id, projected, f"candidate-{key}")
    _require(accepted.status == "queued" and studio.work_next(), "Candidate run was not queued.")
    run = author.get_run(accepted.id)
    if run.status != "completed" or run.result is None:
        raise RehearsalMismatch("The separate candidate did not produce comparison evidence.")
    receipt = author.get_evidence(run.id, run.receipts["compare"])
    _require(
        run.release_id == contract.release.id
        and run.release_digest == receipt.release_digest == contract.release.digest
        and digest(run.inputs) == receipt.request_digest == digest(projected)
        and receipt.logic is not None
        and receipt.logic.pin.id == frozen.id
        and receipt.logic.pin.version == frozen.version
        and receipt.logic.pin.digest == frozen.digest
        and receipt.logic.evaluator == frozen.definition["evaluator"]
        and receipt.logic.error is None
        and run.approval is None
        and run.result.review == "pending"
        and digest(run.result.fields) == receipt.content_digest
        and digest(receipt.payload) == receipt.content_digest == digest(baseline),
        "Candidate evidence did not match the authoritative line comparison exactly.",
    )
    if receipt.logic is None:
        raise RehearsalMismatch("Candidate evidence has no explanation.")
    explanation = receipt.logic.explanation
    expected_row = (
        "in-flight-machine-price" if baseline["outcome"] == "opa_in_flight" else "otherwise"
    )
    _require(
        explanation.selected_row == expected_row, "Candidate selected an unexpected policy branch."
    )
    if expected_row == "in-flight-machine-price":
        clauses = {entry["clause_id"] for entry in explanation.entries}
        _require(
            not explanation.truncated
            and {"held-delta", "held-pc1", "held-preferred"} <= clauses
            and "price-delta" not in clauses,
            "The OPA hold did not skip calculation.",
        )
    return {
        "comparison": "match",
        "checked_fields": list(OUTPUTS),
        "authority_line_output_digest": digest(baseline),
        "candidate_output_digest": receipt.content_digest,
        "candidate_input_digest": receipt.request_digest,
        "candidate_run_id": run.id,
        "candidate_receipt_id": receipt.id,
        "candidate_selected_row": explanation.selected_row,
    }


def _checked_source(source: dict[str, Any], dossier: dict[str, Any], generation: int) -> None:
    _require(
        source["generation"] == generation
        and source["acr_id"] == dossier["acr_id"]
        and source["revision"] == dossier["revision"]
        and digest(source["dossier"]) == digest(dossier),
        "The registered source did not match the synthetic fixture.",
    )


def _rehearse(
    studio: Studio, author: Client, reviewer: Client, approver: Client, activator: Client
) -> dict[str, Any]:
    authority = _authority_release(author, approver, activator)
    candidate, frozen = _candidate_release(author, activator)
    finance = FinanceClient(author)

    def register(dossier: dict[str, Any], key: str, *, previous: int = 0) -> dict[str, Any]:
        saved = finance.update_case(
            dossier["acr_id"],
            dossier,
            expected_generation=previous,
            request_key=f"source-{key}",
            reason="Replaced the exact synthetic case snapshot." if previous else None,
        )
        observed = finance.case(dossier["acr_id"])
        _checked_source(saved, dossier, previous + 1)
        _checked_source(observed, dossier, previous + 1)
        _require(
            saved["current_run"] is None and observed["current_run"] is None,
            "Registering a source unexpectedly submitted a run.",
        )
        return observed

    def verify(
        source: dict[str, Any],
        key: str,
        recommendation: Literal["continue", "return"],
        verdict: Literal["approve", "reject"],
        expected: tuple[str, str | None, bool | None, bool | None],
        *,
        claim: bool = False,
    ) -> dict[str, Any]:
        _require(source["source_fresh"], "A stale source cannot enter the comparison.")
        run, review = _pending_review(studio, author, reviewer, authority, source, key)
        current = finance.case(source["acr_id"])
        _checked_source(current, source["dossier"], source["generation"])
        _require(current["current_run"]["run_id"] == run.id, "Finance current-run binding changed.")
        baseline, report = _authority_line(reviewer, run, review, source)
        _require(
            report["recommendation"] == recommendation
            and baseline == dict(zip(OUTPUTS, expected, strict=True)),
            "The unchanged Finance proposal differed from the independent synthetic oracle.",
        )
        reviewed = reviewer.decide_review(review.packet.id, _decision(review, verdict, key))
        _require(
            reviewed.decision is not None
            and reviewed.decision.decision == verdict
            and reviewed.decision.reviewer == "reviewer"
            and reviewed.packet_digest == review.packet_digest
            and studio.work_next(),
            "The qualified independent review did not produce the expected verdict.",
        )
        finished = author.get_run(run.id)
        report.update(verdict=verdict, finance_status=finished.status)
        if verdict == "approve":
            _require(
                finished.status == "completed"
                and finished.result is not None
                and finished.result.review == "approved"
                and finished.result.fields == review.packet.fields,
                "Finance completed without the exact approved proposal.",
            )
            if claim:
                handoff = finance.consume(run.id, request_key=f"claim-{key}")
                _require(
                    handoff["current"]
                    and handoff["generation"] == source["generation"]
                    and handoff["packet_digest"] == review.packet_digest
                    and handoff["fields"] == review.packet.fields
                    and handoff["result_digest"] == digest(review.packet.fields),
                    "The local claim did not bind to the exact Finance decision.",
                )
                report["local_claim_id"] = handoff["claim_id"]
        else:
            _require(
                finished.status == "rejected" and finished.result is None,
                "A genuinely rejected proposal produced a Finance result.",
            )
            report["claim_denial"] = _denied(
                lambda: finance.consume(run.id, request_key=f"claim-{key}"),
                "finance_claim_unavailable",
            )
        finance_state = finance.case(source["acr_id"])
        report.update(_compare_line(studio, author, candidate, frozen, source, baseline, key))
        report["candidate_claim_denial"] = _denied(
            lambda: finance.consume(
                report["candidate_run_id"], request_key=f"claim-candidate-{key}"
            ),
            "finance_claim_unavailable",
        )
        _require(
            finance.case(source["acr_id"]) == finance_state,
            "Candidate execution or claim inspection changed the Finance case.",
        )
        return report

    original = _snapshot("ACR-5101")
    first_source = register(original, "continue")
    first = verify(
        first_source, "continue", "continue", "approve", ("passes", "20.00", True, True), claim=True
    )
    pending, superseded_review = _pending_review(
        studio, author, reviewer, authority, first_source, "superseded"
    )
    revised = _snapshot("ACR-5101", requested="105.00")
    next_source = register(revised, "replacement", previous=1)
    _require(
        next_source["current_disposition"] is None
        and first_source["revision"] == next_source["revision"]
        and digest(original) != digest(revised),
        "The material update failed to supersede the previous disposition at the same revision.",
    )
    superseded = {
        "case_id": original["acr_id"],
        "previous_generation": first_source["generation"],
        "current_generation": next_source["generation"],
        "previous_source_revision": first_source["revision"],
        "current_source_revision": next_source["revision"],
        "pending_run_id": pending.id,
        "review_denial": _denied(
            lambda: reviewer.decide_review(
                superseded_review.packet.id, _decision(superseded_review, "approve", "superseded")
            ),
            "finance_case_superseded",
        ),
        "admission_denial": _denied(
            lambda: author.submit_run(
                authority.release.id,
                {"generation": first_source["generation"], "dossier": original},
                "authority-stale-generation",
            ),
            "finance_case_superseded",
        ),
        "new_claim_denial": _denied(
            lambda: finance.consume(first["finance_run_id"], request_key="claim-superseded-new"),
            "finance_case_superseded",
        ),
    }
    exact_claim = finance.consume(first["finance_run_id"], request_key="claim-continue")
    _require(
        not exact_claim["current"]
        and exact_claim["claim_id"] == first["local_claim_id"]
        and exact_claim["packet_digest"] == first["review_packet_digest"],
        "Exact historical claim replay reinstated or changed prior Finance evidence.",
    )
    superseded["historical_claim_current"] = exact_claim["current"]
    returned = verify(
        next_source,
        "return",
        "return",
        "approve",
        ("below_reference", "5.00", False, False),
        claim=True,
    )
    rejected_source = register(_snapshot("ACR-5102", requested="105.00"), "rejection")
    rejected = verify(
        rejected_source, "rejection", "return", "reject", ("below_reference", "5.00", False, False)
    )
    hold_source = register(_snapshot("ACR-5103", opa_status="in_flight"), "hold")
    held = verify(hold_source, "hold", "return", "approve", ("opa_in_flight", None, None, None))
    held["calculation"] = "skipped"

    old_source_time = (datetime.fromisoformat(FIXTURE_TIME) - timedelta(seconds=1801)).isoformat()
    stale_dossier = _snapshot("ACR-5104", source_as_of=old_source_time)
    stale_source = register(stale_dossier, "stale")
    _require(
        not stale_source["source_fresh"], "The stale fixture unexpectedly passed source freshness."
    )
    history = author.history()
    stale = {
        "case_id": stale_source["acr_id"],
        "generation": stale_source["generation"],
        "dossier_digest": digest(stale_source["dossier"]),
        "admission_denial": _denied(
            lambda: author.submit_run(
                authority.release.id,
                {"generation": stale_source["generation"], "dossier": stale_dossier},
                "authority-stale-source",
            ),
            "stale_source",
        ),
    }
    _require(
        finance.case(stale_dossier["acr_id"])["current_run"] is None,
        "The stale source produced a current assessment.",
    )
    _require(author.history() == history, "The stale denial created a run.")
    missing_dossier = _snapshot("ACR-5105")
    missing_dossier["changes"][0]["requested"] = None
    missing_document = missing_dossier["documents"][0]
    missing_document["text"] = missing_document["text"].replace("|120.00|", "|MISSING|")
    missing_source = register(missing_dossier, "missing")
    accepted = author.submit_run(
        authority.release.id,
        {"generation": missing_source["generation"], "dossier": missing_dossier},
        "authority-missing-facts",
    )
    _require(
        accepted.status == "queued" and studio.work_next(), "The missing-facts run was not queued."
    )
    missing_run = author.get_run(accepted.id)
    reason = missing_run.reason
    if reason is None:
        raise RehearsalMismatch("The missing-facts run has no failure reason.")
    _require(
        missing_run.status == "blocked"
        and reason.code == "missing_facts"
        and missing_run.release_digest == authority.release.digest
        and digest(missing_run.inputs["dossier"]) == digest(missing_source["dossier"])
        and missing_run.approval is None
        and missing_run.result is None
        and "assess" not in missing_run.receipts
        and finance.case(missing_source["acr_id"])["current_disposition"] is None,
        "Missing source facts unexpectedly yielded an assessment or review.",
    )
    missing = {
        "case_id": missing_source["acr_id"],
        "generation": missing_source["generation"],
        "source_revision": missing_source["revision"],
        "dossier_digest": digest(missing_source["dossier"]),
        "finance_run_id": missing_run.id,
        "finance_status": missing_run.status,
        "reason": reason.code,
        "review_created": False,
        "candidate_created": False,
        "claim_denial": _denied(
            lambda: finance.consume(missing_run.id, request_key="claim-missing-facts"),
            "finance_claim_unavailable",
        ),
    }
    _require(
        {item["id"] for item in author.history()} - {item["id"] for item in history}
        == {missing_run.id},
        "The missing-facts control submitted an unexpected candidate.",
    )
    corrected_source = register(_snapshot("ACR-5105"), "corrected-source", previous=1)
    _require(
        corrected_source["revision"] == missing_source["revision"],
        "The fixture source revision changed.",
    )
    corrected = verify(
        corrected_source, "revalidated", "continue", "approve", ("passes", "20.00", True, True)
    )
    _require(
        author.get_run(missing_run.id).status == "blocked",
        "The corrected source changed the historical blocked run.",
    )
    history = author.history()
    old_run = author.get_run(first["candidate_run_id"])
    old_receipt = author.get_evidence(old_run.id, first["candidate_receipt_id"])
    old_finance = author.get_run(first["finance_run_id"])
    _require(
        old_run.result is not None
        and old_receipt.content_digest
        == first["candidate_output_digest"]
        == digest(old_run.result.fields)
        and old_finance.status == "completed"
        and old_finance.result is not None
        and digest(old_finance.result.fields) == first["finance_output_digest"]
        and author.history() == history,
        "Historical inspection changed or resubmitted the accepted records.",
    )
    superseded["historical_candidate_unchanged"] = True
    stale["run_created"] = False
    return {
        "schema_version": 1,
        "synthetic": True,
        "transport": "in_process",
        "authority_release_id": authority.release.id,
        "authority_release_digest": authority.release.digest,
        "candidate_release_id": candidate.release.id,
        "candidate_release_digest": candidate.release.digest,
        "candidate_definition_digest": frozen.digest,
        "scenarios": {
            "approved_continue": first,
            "approved_return": returned,
            "rejected_return": rejected,
            "opa_hold": held,
            "superseded_generation": superseded,
            "stale_source": stale,
            "missing_source_facts": missing,
            "corrected_source_review": corrected,
        },
    }


def run_rehearsal() -> dict[str, Any]:
    """Use a new temporary SQLite workspace and return only metadata from verified observations."""
    fixture_access = {
        "synthetic-acr-author-local": ("lab", "author"),
        "synthetic-acr-reviewer-local": ("lab", "reviewer"),
        "synthetic-acr-approver-local": ("lab", "approver"),
        "synthetic-acr-publisher-local": ("lab", "publisher"),
    }
    with TemporaryDirectory(prefix="workflow-studio-acr-comparison-") as directory:
        studio = Studio(Path(directory) / "study.sqlite")
        studio.clock = lambda: FIXTURE_TIME
        try:
            app = create_app(studio, fixture_access=fixture_access)
            with (
                TestClient(app) as author_http,
                TestClient(app) as reviewer_http,
                TestClient(app) as approver_http,
                TestClient(app) as activator_http,
                Client(approver_http) as approver,
                Client(activator_http) as activator,
                Client(author_http) as author,
                Client(reviewer_http) as reviewer,
            ):
                author.sign_in_fixture("synthetic-acr-author-local")
                reviewer.sign_in_fixture("synthetic-acr-reviewer-local")
                approver.sign_in_fixture("synthetic-acr-approver-local")
                activator.sign_in_fixture("synthetic-acr-publisher-local")
                return _rehearse(studio, author, reviewer, approver, activator)
        finally:
            studio.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New JSON file for metadata-only evidence")
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Choose a new output file.")
    report = run_rehearsal()
    try:
        with args.output.open("x", encoding="utf-8") as output:
            output.write(json.dumps(report, sort_keys=True, indent=2) + "\n")
    except FileExistsError:
        parser.error("Choose a new output file.")


if __name__ == "__main__":
    main()
