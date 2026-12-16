"""The sales movers review as an offered type: adapter, stand-in, pack, starter and journey
(lane 11B)."""

import copy
from collections.abc import Iterator
from contextlib import ExitStack
from pathlib import Path
from typing import Any, cast

import pytest
from workflow_studio_sdk import WorkflowBundle, starter
from workflow_studio_sdk.certified_types import carried
from workflow_studio_sdk.contracts import comparison_key, encoded
from workflow_studio_sdk.testkit import ReviewSuite
from workflow_studio_sdk.validation import validate
from workflow_studio_server import type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.logic_engine import evaluate_definition
from workflow_studio_server.model_adapter import ScriptedAdapter
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio
from workflow_studio_server.sales_movers import answer_key, corpus, rule, source

from studio_tests.test_certified_journey import TEAM, Lab, _sign_in
from studio_tests.test_sales_movers_rule import flat

TYPE = "sales-movers-review"
TYPE_PATH = f"/api/workflow-types/{TYPE}"
WORKFLOW = "all-other-movers"
CASES = f"/api/workflows/{WORKFLOW}/cases"
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("report_date", corpus.REPORT_DATES)
def test_the_stand_in_answers_every_date_within_the_read_contract(report_date):
    movers = source.STAND_IN.movers(report_date)
    source.check_movers(movers)
    assert len(movers["rows"]) <= source.MAX_ROWS and len(movers["withheld"]) <= source.MAX_ROWS
    keys = [(row["product_key"], row["mapped_from"]) for row in movers["rows"]]
    assert keys == sorted(keys)
    benchmark = source.STAND_IN.benchmark(report_date)
    assert benchmark["benchmark_name"] == source.BENCHMARK_NAME
    assert benchmark["published_total_change"] == corpus.day(report_date).benchmark_total_change


def test_a_date_the_stand_in_does_not_hold_is_unavailable_and_publishes_nothing():
    for read in (source.STAND_IN.movers, source.STAND_IN.benchmark):
        with pytest.raises(source.Unavailable):
            read("2026-03-07")


def test_the_read_contract_refuses_what_a_source_must_never_return():
    good = source.STAND_IN.movers("2026-03-05")
    broken = []
    overlap = copy.deepcopy(good)
    overlap["rows"].append(dict(overlap["rows"][0], mapped_from="2026-02-01"))
    broken.append(overlap)
    negative = copy.deepcopy(good)
    negative["rows"][0]["current_volume"] = -1
    broken.append(negative)
    both = copy.deepcopy(good)
    both["withheld"].append(dict(both["withheld"][0], product_key=both["rows"][0]["product_key"]))
    broken.append(both)
    backwards = copy.deepcopy(good)
    backwards["rows"][0]["mapped_until"] = backwards["rows"][0]["mapped_from"]
    broken.append(backwards)
    too_many = copy.deepcopy(good)
    too_many["rows"] = [
        dict(good["rows"][0], product_key=f"AO-{n}") for n in range(300, 300 + source.MAX_ROWS + 1)
    ]
    broken.append(too_many)
    unknown_status = copy.deepcopy(good)
    unknown_status["withheld"][0]["status"] = "estimated"
    broken.append(unknown_status)
    for answer in broken:
        with pytest.raises(ValueError):
            source.check_movers(answer)


def test_the_adapter_is_two_reads_whose_approved_cases_are_the_stand_in_answers():
    for operation, read in ((source.MOVERS, "movers"), (source.BENCHMARK, "benchmark")):
        assert operation.connection == "synthetic-fixture"
        assert [field.name for field in operation.inputs] == ["report_date"]
        assert operation.inputs[0].enum == list(corpus.REPORT_DATES)
        answers = {comparison_key(case.inputs): case.response for case in operation.fixture_cases}
        assert answers == {
            comparison_key({"report_date": day}): getattr(source.STAND_IN, read)(day)
            for day in corpus.REPORT_DATES
        }
        assert "Synthetic" in operation.description
    pack = type_packs.get(TYPE)
    assert pack.operations == (source.MOVERS, source.BENCHMARK)


def test_the_type_is_offered_reserves_no_workflow_id_and_uses_no_model():
    pack = type_packs.get(TYPE)
    type_packs.check(pack)
    kind = pack.descriptor
    assert kind.workflow_id is None
    assert not any(role.ai_draft for role in kind.roles)
    assert all(op.connection != "scripted-model" for op in pack.operations)
    assert [role.role for role in kind.roles] == ["movers", "benchmark", "rank", "review", "save"]
    assert pack.rules == (rule.ranking_rule(),)
    (variant,) = kind.templates()
    review, save = (next(n for n in variant.nodes if n.id == name) for name in ("review", "save"))
    assert review.bindings == save.bindings
    outputs = [field["name"] for field in pack.rules[0].definition["output_fields"]]
    assert set(review.bindings) == {
        "report_date",
        "compared_with",
        "group_total_change",
        "benchmark_total_change",
        *outputs,
    }
    assert "Synthetic" in kind.description and "no sales platform or model" in kind.description
    assert any("synthetic" in note for note in pack.access_notes)


def test_every_example_case_expects_what_the_answer_key_says():
    pack = type_packs.get(TYPE)
    dates = [case.form["report_date"] for case in pack.cases if case.form]
    assert dates == ["2026-03-03", "2026-03-04", "2026-03-05", "2026-03-06"]
    for case in pack.cases:
        assert case.form is not None
        key = answer_key.answer(corpus.day(case.form["report_date"]))
        assert case.expected == {check: key[check] for check in answer_key.CHECKS}
    assert {case.expected_outcome for case in pack.cases} == {"approved", "returned"}
    choices = [choice.value for choice in pack.form[0].choices]
    assert choices == list(corpus.REPORT_DATES) and pack.form[0].default == choices[0]


def test_the_starter_matches_its_generator_and_validates_offline(tmp_path: Path) -> None:
    from examples.sales_movers_review.build_bundle import starter_documents

    assert TYPE in starter.TEMPLATES
    template = ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates" / TYPE
    bundle, suite = starter_documents()
    assert (template / starter.STARTER_BUNDLE).read_bytes() == bundle.dumps().encode()
    assert (template / starter.STARTER_REVIEW_CASES).read_bytes() == (
        suite.model_dump_json(indent=2) + "\n"
    ).encode()
    scaffolded = starter.init_project(tmp_path / "project", TYPE)
    loaded = WorkflowBundle.load((tmp_path / "project" / starter.STARTER_BUNDLE).read_bytes())
    assert loaded.digest == scaffolded.digest
    workflow = loaded.content.workflow
    definitions = carried(workflow, loaded.content.certified_type)
    assert definitions[0].id == TYPE
    assert not validate(
        workflow, {op.id: op for op in loaded.content.operations}, types=definitions
    )
    cases = ReviewSuite.load(
        (tmp_path / "project" / starter.STARTER_REVIEW_CASES).read_bytes(), loaded
    ).cases
    assert {case.exercise for case in cases} == {"approve", "reject"}
    assert all(not case.expected_fields for case in cases if case.exercise == "reject")


# --- The journey through the Studio's API -------------------------------------------------


@pytest.fixture
def lab(tmp_path: Path) -> Iterator[Lab]:
    with ExitStack() as stack:
        studio = Studio(
            tmp_path / "movers.sqlite",
            key_provider=disposable_store_key(),
            model_adapter=ScriptedAdapter(),
        )
        stack.callback(studio.close)
        seed_demo(studio, TEAM)
        codes = {role: f"synthetic-{role}-sales-movers" for role in PERMISSIONS}
        app = create_app(studio, fixture_access={code: (TEAM, r) for r, code in codes.items()})
        yield Lab(studio, {role: _sign_in(stack, app, code) for role, code in codes.items()})


def test_the_type_qualifies_activates_and_an_fpa_reviewer_issues_or_returns(lab: Lab) -> None:
    offered = lab["analyst"].get("/api/workflow-types")
    assert offered.status_code == 200, offered.text
    assert TYPE in {entry["id"] for entry in offered.json()}
    detail = lab["analyst"].get(TYPE_PATH)
    assert detail.status_code == 200, detail.text
    assert [field["name"] for field in detail.json()["form"]] == ["report_date"]

    created = lab["analyst"].post(
        f"{TYPE_PATH}/workflows", json={"id": WORKFLOW, "name": "All-other movers", "optional": []}
    )
    assert created.status_code == 201, created.text
    summary = lab["analyst"].get(CASES, params={"revision": 1})
    assert summary.status_code == 200, summary.text
    assert rule.RULE_ID in str(summary.json()["summary"]["rules"])
    lab.qualify_cases(WORKFLOW, 1)
    published = lab.publish(WORKFLOW, 1)
    assert published.status_code == 200, published.text
    release = cast(dict[str, Any], published.json())
    evidence = lab["analyst"].get(f"/api/releases/{release['id']}/evidence")
    assert evidence.status_code == 200, evidence.text
    results = evidence.json()["run"]["results"]
    assert all(result["passed"] for result in results)
    assert {result["name"] for result in results} == {
        case.name for case in type_packs.get(TYPE).cases
    }
    activated = lab.activate(release["id"])
    assert activated.status_code == 200, activated.text

    path = f"/api/releases/{release['id']}"
    # Every one of the eight dates, the two that have no example case among them, runs as
    # a real request through the activated version. The reviewer issues what the answer key
    # says is ready and returns what it says needs a check, except the withheld values,
    # which the reviewer accepts.
    pack = type_packs.get(TYPE)
    for report_date in corpus.REPORT_DATES:
        key = answer_key.answer(corpus.day(report_date))
        approve = key["route"] == "ready_to_issue" or report_date == "2026-03-05"
        decision, status = ("approve", "completed") if approve else ("reject", "rejected")
        submitted = lab["requester"].post(
            f"{path}/requests",
            json={"form": {"report_date": report_date}, "idempotency_key": f"movers-{report_date}"},
        )
        assert submitted.status_code == 202, submitted.text
        run_id = submitted.json()["id"]
        lab.work()
        pending = lab.run(run_id)
        assert pending["status"] == "awaiting_review" and pending["result"] is None
        response = lab["reviewer"].get(f"/api/reviews/{pending['approval']['review_id']}")
        assert response.status_code == 200, response.text
        review = response.json()
        packet = review["packet"]
        fields = packet["fields"]
        assert "ai_summary" not in fields
        assert "ai_draft" not in packet["origins"].values()
        item = corpus.day(report_date)
        assert flat(fields) == key == answer_key.answer(item)
        assert pack.expected_outputs is not None
        expected = pack.expected_outputs({"report_date": report_date})
        assert {name: fields[name] for name in expected} == expected
        assert (fields["report_date"], fields["compared_with"]) == (report_date, item.compared_with)
        assert fields["group_total_change"] == item.group_total_change
        assert fields["benchmark_total_change"] == item.benchmark_total_change
        decided = lab["reviewer"].post(
            f"/api/reviews/{packet['id']}/decisions",
            json={
                "packet_digest": review["packet_digest"],
                "decision": decision,
                "reason": "Checked the synthetic ranking against the benchmark.",
                "idempotency_key": f"movers-decision-{report_date}",
            },
        )
        assert decided.status_code == 200, decided.text
        lab.work()
        done = lab.run(run_id)
        assert done["status"] == status
        if decision == "approve":
            assert done["result"]["fields"] == fields
        else:
            assert done["result"] is None


def test_the_answer_key_the_rehearsal_holds_the_rule_to_is_independent_of_the_rule():
    pack = type_packs.get(TYPE)
    assert pack.expected_outputs is not None
    for report_date in corpus.REPORT_DATES:
        expected = pack.expected_outputs({"report_date": report_date})
        given = evaluate_definition(pack.rules[0].definition, source.rule_inputs(report_date))
        assert encoded(expected) == encoded(given["outputs"])
    # It is computed from the corpus by the oracle; the rule's module is not imported by it.
    assert "rule" not in vars(answer_key) and "logic_engine" not in vars(answer_key)


def test_the_rehearsal_plan_carries_the_answer_key_only_for_a_type_that_has_one():
    from scripts import type_demo_rehearsal as rehearsal

    movers = rehearsal.plan(type_packs.get(TYPE))
    for kind in ("approval", "returned", "waiting"):
        item = movers[kind]
        assert item["outputs"] == answer_key.rule_outputs(corpus.day(item["inputs"]["report_date"]))
    supplier = rehearsal.plan(type_packs.get("supplier-onboarding"))
    assert all("outputs" not in supplier[kind] for kind in ("approval", "returned", "waiting"))
