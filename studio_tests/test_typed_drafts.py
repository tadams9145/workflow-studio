"""Which AI draft a reviewer may see, and what an approval saves, come from the governing type."""

from typing import Any

import pytest
from workflow_studio_sdk import BoundWorkflow, ReleaseContract, StudioRequestError
from workflow_studio_sdk.certified_types import TypeUnavailable, saved_fields
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, Workflow, digest
from workflow_studio_sdk.models import Result, RunStep, RunView
from workflow_studio_sdk.reviews import ReviewDecision, ReviewPacket, ReviewRecord, ReviewSummary
from workflow_studio_sdk.validation import approved_result, review_annotation
from workflow_studio_server import fixtures, pricing_demo, type_packs

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests import test_pricing_validation as pricing_tests

PRICING = type_packs.get("pricing-review").descriptor
TICKETS = sample_type.TYPE
PRICING_WORDS = "The reviewed fields do not match the pinned pricing review."
TICKET_WORDS = "The reviewed fields do not match the pinned ticket review."
REVIEWED = {"remaining_minutes": 60, "queue": "standard", "reason": "within_target"}
ORIGINS = dict.fromkeys(REVIEWED, "derived")
DRAFTED = ({**REVIEWED, "ai_summary": "A draft."}, {**ORIGINS, "ai_summary": "ai_draft"})


def _outcome(call: Any, *args: Any, **more: Any) -> Any:
    try:
        return call(*args, **more)
    except ValueError as error:
        return str(error)


def _ticket(**options: Any) -> Workflow:
    return Workflow.model_validate(sample_type.pinned_document(**options))


def _refused_packets(reviewed: dict[str, Any], origins: dict[str, str]) -> list[Any]:
    """Packets no certified workflow may save, whether or not it has an AI draft."""
    first = next(iter(origins))
    return [
        ({**reviewed, "ai_summary": 7}, {**origins, "ai_summary": "ai_draft"}),
        ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "derived"}),
        ({**reviewed, "other": "text"}, {**origins, "other": "ai_draft"}),
        (
            {**reviewed, "ai_summary": "A draft.", "other": "text"},
            {**origins, "ai_summary": "ai_draft", "other": "ai_draft"},
        ),
        (reviewed, {**origins, first: "ai_draft"}),
        (reviewed, {}),
        (reviewed, {**origins, "ai_summary": "ai_draft"}),
    ]


# The pricing review, by callers that give no types.


@pytest.mark.parametrize("include_summary", [True, False])
def test_the_pricing_review_keeps_its_rules_and_its_words_with_no_types_given(include_summary):
    spec = pricing_demo.workflow(include_summary=include_summary)
    assert review_annotation(spec) == ("summary" if include_summary else None)
    renamed = Workflow.model_validate(pricing_tests._renamed(spec, seed=11))
    model = next((node.id for node in renamed.nodes if node.operation == "model.summary.v1"), None)
    assert review_annotation(renamed) == model and (model is not None) == include_summary

    review = next(node for node in spec.nodes if node.kind == "review")
    reviewed = {name: {"value": name} for name in review.bindings}
    origins = dict.fromkeys(reviewed, "derived")
    drafted = ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "ai_draft"})
    assert approved_result(spec, reviewed, origins) == (reviewed, origins)
    if include_summary:
        assert approved_result(spec, *drafted) == (reviewed, origins)
    else:
        assert _outcome(approved_result, spec, *drafted) == PRICING_WORDS
    for fields, sources in _refused_packets(reviewed, origins):
        assert _outcome(approved_result, spec, fields, sources) == PRICING_WORDS
    # Other definitions given alongside change nothing: the reserved ID decides.
    for known in ([TICKETS], [PRICING], [PRICING, TICKETS]):
        assert review_annotation(spec, types=known) == review_annotation(spec)
        assert _outcome(approved_result, spec, *drafted, types=known) == _outcome(
            approved_result, spec, *drafted
        )


def test_a_pricing_review_whose_draft_is_not_the_step_before_the_review_shows_none():
    for name in ("summary-before-rules", "second-review"):
        data = pricing_demo.workflow().model_dump(mode="json")
        pricing_tests.REFUSALS[name][0](data)
        assert review_annotation(Workflow.model_validate(data)) is None


# A workflow that no type governs.


def _ungoverned() -> list[Workflow]:
    renamed = {**pricing_demo.workflow().model_dump(mode="json"), "id": "another-review"}
    return [
        fixtures.template(),
        make_bundle().content.workflow,
        Workflow.model_validate(renamed),
        sample_type.workflow(),
        sample_type.workflow(include_summary=False, workflow_id="tickets-emea"),
    ]


@pytest.mark.parametrize("case", range(5))
def test_a_workflow_no_type_governs_shows_no_draft_and_saves_the_exact_packet(case):
    spec = _ungoverned()[case]
    for known in ([], [TICKETS], [PRICING, TICKETS]):
        assert review_annotation(spec, types=known) is None
        for fields, origins in (DRAFTED, (REVIEWED, ORIGINS), ({}, {}), (REVIEWED, {})):
            saved = approved_result(spec, fields, origins, types=known)
            assert saved[0] is fields and saved[1] is origins
    assert review_annotation(spec) is None
    assert approved_result(spec, *DRAFTED) == DRAFTED


# A second type, resolved from the definition given with the workflow.


@pytest.mark.parametrize("workflow_id", ["ticket-review", "tickets-emea"])
def test_a_second_type_s_draft_is_named_by_its_own_definition(workflow_id):
    with_draft = _ticket(workflow_id=workflow_id)
    assert review_annotation(with_draft, types=[TICKETS]) == "summary"
    assert review_annotation(with_draft, types=[PRICING, TICKETS]) == "summary"
    renamed = pricing_tests._renamed(with_draft, seed=5)
    model = next(n["id"] for n in renamed["nodes"] if n["operation"] == sample_type.MODEL.id)
    assert review_annotation(Workflow.model_validate(renamed), types=[TICKETS]) == model
    without = _ticket(include_summary=False, workflow_id=workflow_id)
    assert review_annotation(without, types=[TICKETS]) is None


def test_a_second_type_saves_what_was_reviewed_less_its_one_labelled_draft():
    with_draft, without = _ticket(), _ticket(include_summary=False)
    for spec in (with_draft, without):
        assert approved_result(spec, REVIEWED, ORIGINS, types=[TICKETS]) == (REVIEWED, ORIGINS)
        for fields, origins in _refused_packets(REVIEWED, ORIGINS):
            assert _outcome(approved_result, spec, fields, origins, types=[TICKETS]) == TICKET_WORDS
    assert approved_result(with_draft, *DRAFTED, types=[TICKETS]) == (REVIEWED, ORIGINS)
    assert _outcome(approved_result, without, *DRAFTED, types=[TICKETS]) == TICKET_WORDS
    # Version 2 of the rule is the same type, so it saves by the same rule.
    assert approved_result(_ticket(version=2), *DRAFTED, types=[TICKETS]) == (REVIEWED, ORIGINS)


# Origins the shared policy admits as not written by AI, and some it has never heard of.
ADMITTED = ("caller", "synthetic_source", "derived", "human_decision")
UNRECOGNISED = ("model-gateway", "mcp", "unknown-new-kind", "AI_DRAFT", "Derived", "", "ai-draft")


@pytest.mark.parametrize("governed", ["pricing", "tickets"])
def test_a_kept_field_must_carry_an_origin_the_shared_policy_admits(governed):
    if governed == "pricing":
        spec, kind, words = pricing_demo.workflow(), PRICING, PRICING_WORDS
        review = next(node for node in spec.nodes if node.kind == "review")
        reviewed = {name: {"value": name} for name in review.bindings}
    else:
        spec, kind, words, reviewed = _ticket(), TICKETS, TICKET_WORDS, REVIEWED
    first = next(iter(reviewed))
    for origin in ADMITTED:
        origins = {**dict.fromkeys(reviewed, "derived"), first: origin}
        assert saved_fields(spec, kind, reviewed, origins) == (reviewed, origins)
        drafted = ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "ai_draft"})
        assert saved_fields(spec, kind, *drafted) == (reviewed, origins)
    for origin in UNRECOGNISED:
        origins = {**dict.fromkeys(reviewed, "derived"), first: origin}
        # A producer nobody has admitted is treated as AI-written, so it is never saved.
        assert _outcome(saved_fields, spec, kind, reviewed, origins) == words, origin
        assert _outcome(approved_result, spec, reviewed, origins, types=[kind]) == words, origin
        drafted = ({**reviewed, "ai_summary": "A draft."}, {**origins, "ai_summary": "ai_draft"})
        assert _outcome(saved_fields, spec, kind, *drafted) == words, origin
        # Nor does an unrecognised origin make a field the one labelled draft.
        mislabelled = (
            {**reviewed, "ai_summary": "A draft."},
            {**dict.fromkeys(reviewed, "derived"), "ai_summary": origin},
        )
        assert _outcome(saved_fields, spec, kind, *mislabelled) == words, origin


def test_a_draft_that_is_not_the_step_before_the_review_is_never_shown_or_saved():
    document = sample_type.pinned_document()
    document["edges"] = [
        {"source": "summary", "target": "calculate"},
        {"source": "calculate", "target": "review"},
        {"source": "review", "target": "publish", "port": "approved"},
    ]
    moved = Workflow.model_validate(document)
    assert review_annotation(moved, types=[TICKETS]) is None
    assert _outcome(approved_result, moved, *DRAFTED, types=[TICKETS]) == TICKET_WORDS


def test_a_workflow_whose_type_is_not_known_here_is_never_treated_as_uncertified():
    pinned = _ticket()
    stale = TICKETS.model_copy(update={"version": 2})
    for known in ([], [PRICING], [stale]):
        with pytest.raises(TypeUnavailable):
            review_annotation(pinned, types=known)
        for fields, origins in (DRAFTED, (REVIEWED, ORIGINS)):
            with pytest.raises(TypeUnavailable):
                approved_result(pinned, fields, origins, types=known)
    with pytest.raises(ValueError):  # the refusal every caller of the saved-result rule handles
        approved_result(pinned, REVIEWED, ORIGINS)
    with pytest.raises(TypeUnavailable):
        review_annotation(pinned)


# A release bound in the SDK uses the definition it carries.

RUN, REVIEW = f"run_{1:024x}", f"rev_{2:024x}"
REVIEW_RECEIPT, PUBLISH_RECEIPT = f"rcp_{3:024x}", f"rcp_{4:024x}"


def _contract(spec: Workflow) -> ReleaseContract:
    used = {node.operation for node in spec.nodes}
    operations = {op.id: op for op in [sample_type.MODEL] if op.id in used}
    carried = TICKETS if spec.certified_type is not None else None
    material = ReleaseMaterial(spec=spec, operations=operations, team="lab", certified_type=carried)
    return ReleaseContract(
        schema_version=2,
        release=ReleaseRecord(
            id=f"rel_{5:024x}",
            workflow_id=spec.id,
            version=1,
            digest=digest(material),
            material=material,
            created_at="2026-11-17T00:00:00Z",
        ),
    )


class _Reviews:
    """The one read a bound workflow makes to confirm an approval."""

    def __init__(self, record: ReviewRecord) -> None:
        self.record = record

    def get_review(self, review_id: str) -> ReviewRecord:
        assert review_id == REVIEW
        return self.record


def _approved(
    contract: ReleaseContract, packet: tuple[Any, Any], result: tuple[Any, Any]
) -> tuple[BoundWorkflow[Any, Any], RunView]:
    """A completed run whose reviewer approved `packet` and whose saved result is `result`."""
    release = contract.release
    sent = ReviewPacket(
        id=REVIEW,
        run_id=RUN,
        workflow_id=release.workflow_id,
        release_id=release.id,
        release_digest=release.digest,
        node_id="review",
        submitter="requester",
        fields=packet[0],
        origins=packet[1],
        receipt_digests={},
        created_at="2026-11-17T00:00:00+00:00",
        expires_at="2026-11-17T01:00:00+00:00",
        evidence_max_age_seconds=86400,
    )
    record = ReviewRecord(
        packet=sent,
        packet_digest=digest(sent),
        status="approved",
        decision=ReviewDecision(
            id=f"dec_{6:024x}",
            reviewer="reviewer",
            role="reviewer",
            packet_digest=digest(sent),
            decision="approve",
            reason="Checked against the ticket.",
            decided_at="2026-11-17T00:10:00+00:00",
            idempotency_key="decide-0001",
        ),
    )
    run = RunView(
        id=RUN,
        workflow_name=release.material.spec.name,
        release_id=release.id,
        version=release.version,
        release_digest=release.digest,
        inputs=release.material.spec.example_input,
        status="completed",
        steps=[
            RunStep(
                sequence=1,
                node_id="publish",
                label="Publish result",
                status="completed",
                time="2026-11-17T00:11:00+00:00",
                receipt_id=PUBLISH_RECEIPT,
            )
        ],
        receipts={"review": REVIEW_RECEIPT, "publish": PUBLISH_RECEIPT},
        result=Result(
            fields=result[0], origins=result[1], receipt_id=PUBLISH_RECEIPT, review="approved"
        ),
        reason=None,
        created_at="2026-11-17T00:00:00+00:00",
        finished_at="2026-11-17T00:11:00+00:00",
        approval=ReviewSummary(review_id=REVIEW, packet_digest=digest(sent), status="approved"),
    )
    return BoundWorkflow(_Reviews(record), contract), run  # type: ignore[arg-type]


def test_a_bound_pinned_release_accepts_a_result_saved_without_its_reviewed_draft():
    bound, run = _approved(_contract(_ticket()), DRAFTED, (REVIEWED, ORIGINS))
    assert bound._validate_run(run) is True
    bound, run = _approved(_contract(_ticket()), (REVIEWED, ORIGINS), (REVIEWED, ORIGINS))
    assert bound._validate_run(run) is True


def test_a_bound_pinned_release_refuses_a_result_its_type_would_not_save():
    without = _contract(_ticket(include_summary=False))
    refused = [
        # This graph has no AI draft, so a packet that shows one was not made by it.
        (without, DRAFTED, (REVIEWED, ORIGINS)),
        *(
            (_contract(_ticket()), packet, (REVIEWED, ORIGINS))
            for packet in _refused_packets(REVIEWED, ORIGINS)
        ),
        # The saved result is what was reviewed, never more and never different.
        (_contract(_ticket()), DRAFTED, ({**REVIEWED, "queue": "urgent"}, ORIGINS)),
        (_contract(_ticket()), DRAFTED, (REVIEWED, {**ORIGINS, "queue": "ai_draft"})),
    ]
    reached = 0
    for contract, packet, result in refused:
        try:
            bound, run = _approved(contract, packet, result)
        except ValueError:
            continue  # fields and origins that disagree are not even a review packet
        reached += 1
        with pytest.raises(StudioRequestError, match="did not match the recorded approval"):
            bound._validate_run(run)
    assert reached == len(refused) - 2


@pytest.mark.parametrize("origin", UNRECOGNISED)
def test_a_bound_pinned_release_refuses_a_result_that_keeps_an_unrecognised_origin(origin):
    # The packet and the saved result agree with each other, field for field.
    unknown = {**ORIGINS, "queue": origin}
    for packet in (
        (REVIEWED, unknown),
        ({**REVIEWED, "ai_summary": "A draft."}, {**unknown, "ai_summary": "ai_draft"}),
    ):
        bound, run = _approved(_contract(_ticket()), packet, (REVIEWED, unknown))
        with pytest.raises(StudioRequestError, match="did not match the recorded approval"):
            bound._validate_run(run)
    for admitted in ADMITTED:
        known = {**ORIGINS, "queue": admitted}
        bound, run = _approved(_contract(_ticket()), (REVIEWED, known), (REVIEWED, known))
        assert bound._validate_run(run) is True


def test_a_bound_release_with_no_type_keeps_the_exact_packet_rule():
    contract = _contract(sample_type.workflow())
    bound, run = _approved(contract, (REVIEWED, ORIGINS), (REVIEWED, ORIGINS))
    assert bound._validate_run(run) is True
    bound, run = _approved(contract, DRAFTED, (REVIEWED, ORIGINS))
    with pytest.raises(StudioRequestError, match="did not match the recorded approval"):
        bound._validate_run(run)
