"""The Studio offers each certified type as a pack; a workflow belongs to one type or to none."""

from dataclasses import replace

import pytest
from workflow_studio_sdk.certified_types import CertifiedType, TypeUnavailable
from workflow_studio_sdk.contracts import Workflow
from workflow_studio_server import pricing_demo, type_packs
from workflow_studio_server.fixtures import template

from examples.supplier_approval.build_bundle import make_bundle
from studio_tests import sample_type
from studio_tests import test_pricing_runtime as pricing_runtime


def test_the_pricing_review_is_a_certified_type_with_or_without_its_ai_summary():
    for include_summary in (True, False):
        spec = pricing_demo.workflow(include_summary=include_summary)
        assert type_packs.certified_type_of(spec) == "pricing-review"
        assert type_packs.for_workflow(spec) is type_packs.get("pricing-review")


def test_other_workflows_belong_to_no_certified_type():
    assert type_packs.certified_type_of(template()) is None
    assert type_packs.certified_type_of(make_bundle().content.workflow) is None


def test_every_pack_module_is_offered_once_and_an_unknown_type_is_not():
    # A type may be offered at more than one version (pricing review 1 and 2), each once.
    offered = [(pack.descriptor.id, pack.descriptor.version) for pack in type_packs.packs()]
    assert len(set(offered)) == len(offered) and ("pricing-review", 1) in offered
    pricing = type_packs.get("pricing-review")
    assert type_packs.pinned(pricing.descriptor.pin()) is pricing
    assert type_packs.pinned(sample_type.TYPE.pin()) is None
    with pytest.raises(KeyError):
        type_packs.get("no-such-type")


def test_the_pricing_pack_supplies_its_parts_cases_and_request_form():
    pack = type_packs.get("pricing-review")
    assert [op.id for op in pack.operations] == [op.id for op in pricing_demo.operations()]
    variants = [pricing_demo.workflow(include_summary=flag) for flag in (True, False)]
    assert list(pack.descriptor.variants) == variants

    stored = pricing_demo.example_cases()
    assert [(c.name, c.action, c.expected_outcome, c.expected) for c in pack.cases] == [
        (c.name, c.action, c.expected_outcome, {"route": c.expected_route}) for c in stored
    ]
    assert pack.read_form is not None
    assert [case.form for case in pack.cases] == [pack.read_form(c.inputs) for c in stored]

    assert [field.name for field in pack.form] == ["requested", "opa_status"]
    now = pricing_runtime.NOW
    built = pack.build_input({"requested": "105.00", "opa_status": "in_flight"}, now)
    pricing_demo.PricingInput.model_validate(built)
    dossier = built["dossier"]
    assert pack.read_form(built) == {"requested": "105.00", "opa_status": "in_flight"}
    assert dossier["source_as_of"] == now
    defaults = pack.build_input(type_packs.form_values(pack, {}), now)
    assert pack.read_form(defaults) == {"requested": "120.00", "opa_status": "none"}

    later = "2026-12-03T15:10:00+00:00"
    assert pack.refresh_input(built, later)["dossier"]["source_as_of"] == later
    assert pack.access_notes


@pytest.mark.parametrize(
    "form",
    [
        {"requested": "120.00", "opa_status": "sometimes"},
        {"requested": "a lot", "opa_status": "none"},
        {"requested": "120.00", "opa_status": "none", "discount": "5"},
    ],
)
def test_form_values_a_type_does_not_allow_are_refused_not_guessed(form):
    pack = type_packs.get("pricing-review")
    with pytest.raises(ValueError):
        pack.build_input(type_packs.form_values(pack, form), pricing_runtime.NOW)


def test_a_pack_reads_the_values_a_case_may_assert_on_from_the_review_packet():
    pack = type_packs.get("pricing-review")
    assert pack.observe({"route": {"action": "return", "role": "Demo sales admin"}}) == {
        "route": "return"
    }
    assert pack.observe({"route": "return"}) == {"route": None}
    assert pack.observe({}) == {"route": None}


def test_the_pricing_pack_prepares_a_request_so_that_it_can_be_submitted_and_retried(tmp_path):
    service, release = pricing_runtime._studio(tmp_path)
    try:
        pack = type_packs.for_workflow(pricing_demo.workflow())
        assert pack is not None
        inputs = pack.build_input(type_packs.form_values(pack, {}), service.clock())
        pack.authorize(service, "lab", "requester", "submit")
        pack.before_submit(service, "lab", "requester", inputs)
        run = service.submit("lab", release["id"], inputs, "pack-submit-0001", actor="requester")
        assert service.work_next()
        assert service.view("lab", run["id"])["status"] == "awaiting_review"

        # A retry reuses the inputs built the first time and names the same run.
        pack.before_submit(service, "lab", "requester", inputs)
        again = service.submit("lab", release["id"], inputs, "pack-submit-0001", actor="requester")
        assert again["id"] == run["id"]
    finally:
        service.close()


def test_the_shared_second_type_is_a_complete_pack_with_a_rule_and_an_ai_draft():
    pack = sample_type.PACK
    type_packs.check(pack)
    kinds = {role.kind for role in pack.descriptor.roles}
    assert "logic" in kinds and any(role.ai_draft for role in pack.descriptor.roles)
    assert pack.descriptor.workflow_id is None
    built = pack.build_input(type_packs.form_values(pack, pack.cases[0].form), pricing_runtime.NOW)
    assert built == {"age_minutes": 0, "severity": "normal", "contract_tier": "standard"}


def _retyped(pack, change):
    data = pack.descriptor.model_dump(mode="json")
    change(data)
    return replace(pack, descriptor=CertifiedType.model_validate(data))


def _unmarked_ai(data):
    next(role for role in data["roles"] if role["ai_draft"])["ai_draft"] = False


def _case(pack, **update):
    return (pack.cases[0].model_copy(update=update), *pack.cases[1:])


@pytest.mark.parametrize(
    ("broken", "message"),
    [
        (lambda p: _retyped(p, _unmarked_ai), "AI operations"),
        (lambda p: replace(p, operations=p.operations[:-1]), "exactly the operations"),
        (lambda p: replace(p, operations=(*p.operations, p.operations[0])), "exactly the operat"),
        (lambda p: replace(p, cases=_case(p, expected={"mood": "calm"})), "example cases"),
        (lambda p: replace(p, cases=_case(p, expected={"route": "sideways"})), "example cases"),
        (lambda p: replace(p, cases=_case(p, form={"opa_status": "sometimes"})), "example cases"),
        (lambda p: replace(p, cases=_case(p, form={"discount": "5"})), "example cases"),
        (lambda p: replace(p, cases=_case(p, name=p.cases[1].name)), "differently named"),
        (lambda p: replace(p, cases=p.cases[:2]), "three to twelve"),
        (lambda p: replace(p, form=(*p.form, p.form[0])), "repeats"),
        (lambda p: replace(p, observed=(*p.observed, p.observed[0])), "repeats"),
    ],
)
def test_a_pack_that_does_not_fit_its_type_is_refused(broken, message):
    pack = type_packs.get("pricing-review")
    type_packs.check(pack)
    with pytest.raises(ValueError, match=message):
        type_packs.check(broken(pack))


def test_a_pack_must_ship_exactly_the_rule_versions_its_type_pins():
    for rules in ((), (sample_type.rule(2),), (sample_type.rule(1), sample_type.rule(2))):
        with pytest.raises(ValueError, match="exactly the rule versions"):
            type_packs.check(replace(sample_type.PACK, rules=rules))


def test_a_pack_s_starting_cases_can_pass_the_gate():
    pack = type_packs.get("pricing-review")
    approved = tuple(
        case.model_copy(update={"action": "approve", "expected_outcome": "approved"})
        for case in pack.cases
    )
    with pytest.raises(ValueError, match="approved and one returned"):
        type_packs.check(replace(pack, cases=approved))


def test_a_case_written_as_a_complete_request_keeps_every_line_of_it():
    pack = type_packs.get("pricing-review")
    stored = pricing_demo.example_cases()[0].inputs
    two_lines = {**stored, "dossier": {**stored["dossier"]}}
    second = {**stored["dossier"]["changes"][0], "id": "LINE-2"}
    two_lines["dossier"]["changes"] = [stored["dossier"]["changes"][0], second]
    case = type_packs.ExampleCase(
        name="two-lines", inputs=two_lines, action="approve", expected_outcome="approved"
    )
    later = "2026-12-03T15:10:00+00:00"
    built = type_packs.build(pack, case, later)
    assert [line["id"] for line in built["dossier"]["changes"]] == [
        stored["dossier"]["changes"][0]["id"],
        "LINE-2",
    ]
    assert built["dossier"]["source_as_of"] == later
    assert pack.read_form is not None
    with pytest.raises(ValueError):  # the form cannot express it, so it is not reduced to one
        pack.read_form(two_lines)
    for both_or_neither in ({"form": {}, "inputs": stored}, {}):
        with pytest.raises(ValueError):
            type_packs.ExampleCase(
                name="odd", action="approve", expected_outcome="approved", **both_or_neither
            )


def test_a_pack_is_checked_as_shipped_even_when_its_parts_were_copied_past_validation():
    pack = type_packs.get("pricing-review")
    both = pack.cases[0].model_copy(update={"inputs": {"generation": 1}})
    neither = pack.cases[0].model_copy(update={"form": None})
    for case in (both, neither):
        with pytest.raises(ValueError, match="not valid"):
            type_packs.check(replace(pack, cases=(case, *pack.cases[1:])))

    disagrees = pack.cases[0].model_copy(update={"expected_outcome": "returned"})
    with pytest.raises(ValueError, match="its action cannot give"):
        type_packs.check(replace(pack, cases=(disagrees, *pack.cases[1:])))

    altered = sample_type.rule(1)
    altered.definition["label"] = "A different rule under the same digest"
    with pytest.raises(ValueError, match="not valid"):
        type_packs.check(replace(sample_type.PACK, rules=(altered,)))


def test_a_test_can_have_the_studio_offer_the_shared_second_type(monkeypatch):
    pinned = Workflow.model_validate(sample_type.pinned_document())
    with pytest.raises(TypeUnavailable):
        type_packs.for_workflow(pinned)
    sample_type.offer(monkeypatch)
    assert type_packs.get("ticket-review") is sample_type.PACK
    assert type_packs.pinned(sample_type.TYPE.pin()) is sample_type.PACK
    assert type_packs.for_workflow(pinned) is sample_type.PACK
    assert type_packs.certified_type_of(sample_type.workflow()) is None  # unpinned, no reserved ID
    assert type_packs.for_workflow(pricing_demo.workflow()) is type_packs.get("pricing-review")
