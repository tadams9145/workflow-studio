"""Step 3 and step 4 evidence: cases, the plain-language summary and the submission gate."""

from pathlib import Path
from typing import Any

import pytest
from workflow_studio_sdk.contracts import digest
from workflow_studio_server import finance_domain, pricing_demo
from workflow_studio_server.contracts import Denied, Workflow
from workflow_studio_server.demo_identities import seed_local_roles
from workflow_studio_server.pricing_case_runner import Observed, judge, run_cases
from workflow_studio_server.pricing_cases import (
    CaseRunRequest,
    ConfirmRequest,
    confirm,
    release_evidence,
    require_submission,
    run_tests,
    snapshot_release,
    state,
)
from workflow_studio_server.pricing_summary import summarize
from workflow_studio_server.runtime import Studio

TEAM = "lab"


def catalog() -> dict[str, Any]:
    return {op.id: op for op in pricing_demo.operations()}


# --- summary -------------------------------------------------------------------------------


def test_summary_names_every_block_and_setting_without_internal_ids() -> None:
    spec = pricing_demo.workflow()
    for index, node in enumerate(spec.nodes):  # canvas-style random identifiers
        for edge in spec.edges:
            edge.source = f"n{index}x7q" if edge.source == node.id else edge.source
            edge.target = f"n{index}x7q" if edge.target == node.id else edge.target
        for other in spec.nodes:
            for binding in other.bindings.values():
                if binding.source == node.id:
                    binding.source = f"n{index}x7q"
        node.id = f"n{index}x7q"
    summary = summarize(spec, catalog())
    text = "\n".join(summary.text())
    assert len(summary.blocks) == len(spec.nodes)
    for node in spec.nodes:
        block = next(b for b in summary.blocks if b.label == node.label)
        assert node.id not in text
        for name, binding in node.bindings.items():
            assert any(name in line and binding.field in line for line in block.settings)
    review = next(n for n in spec.nodes if n.kind == "review")
    assert f"{review.review.expires_after_seconds} seconds" in text
    assert f"{review.review.evidence_max_age_seconds} seconds" in text
    assert "in_flight" in text  # the condition's comparison value
    assert summary.ai_drafts and "AI draft" in summary.ai_drafts[0]
    assert any("Draft service brief" in line for line in summary.ai_drafts)
    assert summary.reads and summary.rules and summary.decides and summary.saves
    assert any("scripted-model" in line for line in summary.access)
    assert summary.digest == summarize(spec, catalog()).digest


def test_moving_a_block_keeps_the_summary_and_changing_a_setting_changes_it() -> None:
    spec = pricing_demo.workflow()
    before = summarize(spec, catalog())
    moved = spec.model_copy(deep=True)
    moved.nodes[0].position.x += 300
    moved.nodes[-1].position.y -= 120
    assert summarize(moved, catalog()) == before
    changed = spec.model_copy(deep=True)
    next(n for n in changed.nodes if n.kind == "review").review.expires_after_seconds = 1800
    after = summarize(changed, catalog())
    assert after.digest != before.digest
    assert "1800 seconds" in "\n".join(after.text())
    relabelled = spec.model_copy(deep=True)
    relabelled.nodes[0].equals = "none"
    assert summarize(relabelled, catalog()).digest != before.digest


def test_summary_is_unambiguous_for_repeated_labels_and_every_port() -> None:
    spec = pricing_demo.workflow()
    for node in spec.nodes:
        if node.kind == "operation":
            node.label = "Check"
    summary = summarize(spec, catalog())
    names = [b.label for b in summary.blocks]
    assert len(set(names)) == len(names) and sum("Check (block" in n for n in names) == 3
    text = "\n".join(summary.text())
    for port in ("then", "when yes", "when no", "when approved"):
        assert port in text
    broken = pricing_demo.workflow()  # an invalid draft still gets a summary, not an error
    broken.edges.append(type(broken.edges[0])(source="ghost", target="also-ghost", port="no"))
    assert "“?” when no → “?”" in "\n".join(summarize(broken, {}).text())


def test_summary_without_a_model_step_says_no_ai_draft() -> None:
    summary = summarize(pricing_demo.workflow(include_summary=False), catalog())
    assert summary.ai_drafts == ["No step drafts text with AI."]


# --- judging observed outcomes -------------------------------------------------------------


def test_judge_derives_pass_only_from_observed_route_and_outcome() -> None:
    approve, ret, _ = pricing_demo.example_cases()
    ok = judge(approve, Observed(status="completed", route="route", saved=True))
    assert ok.passed and ok.actual_outcome == "approved" and ok.failures == []
    wrong = approve.model_copy(update={"expected_outcome": "returned"})
    bad = judge(wrong, Observed(status="completed", route="route", saved=True))
    assert not bad.passed and any("returned" in reason for reason in bad.failures)
    routed = judge(ret, Observed(status="rejected", route="route", saved=False))
    assert not routed.passed and any("route" in reason for reason in routed.failures)
    blocked = judge(ret, Observed(status="blocked", route=None, saved=False, code="stale_source"))
    assert not blocked.passed and blocked.actual_outcome is None
    assert any("stale_source" in reason for reason in blocked.failures)


# --- the real isolated harness -------------------------------------------------------------


def _business_cases() -> list[pricing_demo.PricingCase]:
    cases = pricing_demo.example_cases()
    for case in cases:  # The original ID shares the evaluator and dossier contract.
        case.inputs = dict(case.inputs)
    return cases


def test_isolated_harness_runs_approve_and_return_on_the_original_pricing_review() -> None:
    results = run_cases(
        finance_domain.business_workflow(), finance_domain.business_operations(), _business_cases()
    )
    assert [r.passed for r in results] == [True, True, True], results
    assert [r.actual_outcome for r in results] == ["approved", "returned", "returned"]
    assert [r.actual_route for r in results] == ["route", "return", "return"]
    broken = _business_cases()
    broken[0].expected_outcome = "returned"
    failed = run_cases(
        finance_domain.business_workflow(), finance_domain.business_operations(), broken
    )
    assert not failed[0].passed and failed[0].failures and failed[1].passed


def test_cases_run_through_the_shared_in_process_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    from workflow_studio_server import case_execution

    calls = []
    real = case_execution.evaluate_case

    def spy(runtime: Any, bundle: Any, inputs: Any, **options: Any) -> Any:
        calls.append((runtime, inputs, options))
        return real(runtime, bundle, inputs, **options)

    monkeypatch.setattr(case_execution, "evaluate_case", spy)
    cases = _business_cases()
    results = run_cases(
        finance_domain.business_workflow(), finance_domain.business_operations(), cases
    )
    assert len(calls) == len(cases) == len(results)
    assert len({id(runtime) for runtime, _, _ in calls}) == len(cases)
    assert [options["action"] for _, _, options in calls] == [case.action for case in cases]
    assert [result.name for result in results] == [case.name for case in cases]


def test_isolated_harness_runs_the_demo_workflow_cases() -> None:
    """Depends on the Finance lane: the demo ID must be publishable and FinanceClient-ready."""
    results = run_cases(pricing_demo.workflow(), pricing_demo.operations(), _business_cases())
    assert [r.passed for r in results] == [True, True, True], results


# --- service flow and the submission gate ---------------------------------------------------


def stub_runner(spec: Workflow, operations: list[Any], cases: list[Any]) -> list[Any]:
    """A trusted test double that derives the same observations from the pinned evaluator."""
    out = []
    for case in cases:
        route = finance_domain.evaluate(case.inputs["dossier"])["route"]["action"]
        approved = case.action == "approve"
        out.append(
            judge(
                case,
                Observed(
                    status="completed" if approved else "rejected", route=route, saved=approved
                ),
            )
        )
    return out


@pytest.fixture
def studio(tmp_path: Path):
    service = Studio(tmp_path / "cases.sqlite")
    seed_local_roles(service, TEAM)
    for op in finance_domain.business_operations():  # as the --demo seed does
        service.register(TEAM, op, actor="analyst")
        service.approve(TEAM, op.id, actor="release-owner")
    service.clock = lambda: "2026-12-03T14:00:00Z"
    try:
        yield service
    finally:
        service.close()


def save_demo(service: Studio, spec: Workflow | None = None, revision: int = 0) -> int:
    return service.save(TEAM, spec or pricing_demo.workflow(), revision, actor="analyst")[
        "revision"
    ]


def cases_body(revision: int, **change: Any) -> CaseRunRequest:
    cases = pricing_demo.example_cases()
    if change:
        cases[0] = cases[0].model_copy(update=change)
    return CaseRunRequest(revision=revision, cases=cases)


def ready(service: Studio) -> tuple[int, Any]:
    revision = save_demo(service)
    tested = run_tests(
        service, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
    )
    confirmed = confirm(
        service,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        ConfirmRequest(
            revision=revision,
            results_digest=tested.run.results_digest,
            summary_digest=tested.summary.digest,
        ),
    )
    return revision, confirmed


def refused(call: Any, code: str) -> Denied:
    with pytest.raises(Denied) as error:
        call()
    assert error.value.code == code, error.value.message
    return error.value


def test_new_draft_offers_the_three_examples_and_is_not_ready(studio: Studio) -> None:
    revision = save_demo(studio)
    current = state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, revision)
    assert [c.name for c in current.cases] == [c.name for c in pricing_demo.example_cases()]
    assert current.run is None and current.confirmation is None and not current.ready
    assert current.summary.digest == summarize(pricing_demo.workflow(), catalog()).digest
    refused(
        lambda: require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision),
        "pricing_cases_required",
    )
    refused(lambda: state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, 99), "draft_conflict")


def test_passing_cases_and_confirmed_summary_open_the_gate(studio: Studio) -> None:
    revision, confirmed = ready(studio)
    assert confirmed.ready and confirmed.blockers == []
    assert confirmed.confirmation.confirmed_by == "analyst"
    assert confirmed.run.ran_by == "analyst" and confirmed.run.mode == "synthetic/offline"
    require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision)


def test_changed_expected_outcome_fails_and_the_server_refuses_submission(studio: Studio) -> None:
    revision, _ = ready(studio)
    failing = run_tests(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        cases_body(revision, expected_outcome="returned"),
        stub_runner,
    )
    assert not failing.run.results[0].passed and failing.confirmation is None
    assert not failing.ready and not failing.can_confirm  # exactly three, one failing
    error = refused(
        lambda: require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision),
        "pricing_cases_required",
    )
    assert "pass" in error.message
    refused(
        lambda: confirm(
            studio,
            TEAM,
            "analyst",
            pricing_demo.WORKFLOW_ID,
            ConfirmRequest(
                revision=revision,
                results_digest=failing.run.results_digest,
                summary_digest=failing.summary.digest,
            ),
        ),
        "pricing_cases_failing",
    )


def test_four_pricing_cases_require_all_pass_before_confirmation_and_submission(
    studio: Studio,
) -> None:
    revision = save_demo(studio)
    approve, ret, opa = pricing_demo.example_cases()
    extra = approve.model_copy(update={"name": "wrong-expectation", "expected_outcome": "returned"})
    tested = run_tests(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        CaseRunRequest(revision=revision, cases=[approve, ret, opa, extra]),
        stub_runner,
    )
    assert [r.passed for r in tested.run.results] == [True, True, True, False]
    assert tested.run.results[3].failures  # the failing case stays visible with its reason
    assert not tested.can_confirm and not tested.ready
    assert "Every example case must pass." in tested.blockers
    refused(
        lambda: confirm(
            studio,
            TEAM,
            "analyst",
            pricing_demo.WORKFLOW_ID,
            ConfirmRequest(
                revision=revision,
                results_digest=tested.run.results_digest,
                summary_digest=tested.summary.digest,
            ),
        ),
        "pricing_cases_failing",
    )
    refused(
        lambda: require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision),
        "pricing_cases_required",
    )

    repaired = extra.model_copy(update={"expected_outcome": "approved"})
    passing = run_tests(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        CaseRunRequest(revision=revision, cases=[approve, ret, opa, repaired]),
        stub_runner,
    )
    confirmed = confirm(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        ConfirmRequest(
            revision=revision,
            results_digest=passing.run.results_digest,
            summary_digest=passing.summary.digest,
        ),
    )
    assert confirmed.ready and confirmed.blockers == [] and len(confirmed.run.results) == 4
    require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision)
    record = _release_record(studio, revision)
    with studio.lock, studio.db:
        snapshot_release(studio, TEAM, record, revision)
    evidence = release_evidence(studio, TEAM, "release-owner", record["id"])
    assert [r.passed for r in evidence.run.results] == [True, True, True, True]


def test_under_minimum_and_non_demo_case_runs_are_refused(studio: Studio) -> None:
    revision = save_demo(studio)
    with pytest.raises(ValueError):
        CaseRunRequest(revision=revision, cases=pricing_demo.example_cases()[:2])
    other = finance_domain.business_workflow()
    other.id = "another-pricing-copy"
    other_revision = studio.save(TEAM, other, 0, actor="developer")["revision"]
    refused(
        lambda: run_tests(
            studio,
            TEAM,
            "analyst",
            other.id,
            cases_body(other_revision),
            stub_runner,
        ),
        "pricing_cases_unavailable",
    )


def test_confirmation_must_echo_the_summary_that_was_read(studio: Studio) -> None:
    revision = save_demo(studio)
    tested = run_tests(
        studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
    )
    refused(
        lambda: confirm(
            studio,
            TEAM,
            "analyst",
            pricing_demo.WORKFLOW_ID,
            ConfirmRequest(
                revision=revision,
                results_digest=tested.run.results_digest,
                summary_digest="1" * 64,
            ),
        ),
        "pricing_summary_changed",
    )
    assert state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, revision).confirmation is None


def test_a_changed_operation_invalidates_results_and_the_release_snapshot(studio: Studio) -> None:
    revision, confirmed = ready(studio)
    assert confirmed.run.operations_digest
    record = _release_record(studio, revision)
    other = dict(record, id="rel_" + "b" * 24)
    other["material"] = dict(record["material"], operations=dict(record["material"]["operations"]))
    model = dict(other["material"]["operations"][pricing_demo.MODEL_OPERATION])
    model["description"] = "A different pinned model contract."
    other["material"]["operations"][pricing_demo.MODEL_OPERATION] = model
    refused(lambda: snapshot_release(studio, TEAM, other, revision), "pricing_cases_required")
    changed = studio.get("operation", pricing_demo.MODEL_OPERATION, TEAM)
    changed["operation"]["description"] = "Changed after the cases ran."
    studio.put("operation", pricing_demo.MODEL_OPERATION, TEAM, changed)
    after = state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, revision)
    assert after.run is None and not after.ready
    refused(
        lambda: require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, revision),
        "pricing_cases_required",
    )


def test_case_reads_need_a_current_finance_division_grant(studio: Studio) -> None:
    revision = save_demo(studio)
    studio.put("principal", "outsider", TEAM, {"enabled": True, "permissions": ["read"]})
    refused(
        lambda: state(studio, TEAM, "outsider", pricing_demo.WORKFLOW_ID, revision),
        "finance_role_denied",
    )
    grant = studio.get("finance_grant", "analyst", TEAM)
    studio.put("finance_grant", "analyst", TEAM, dict(grant, divisions=[]))
    refused(
        lambda: state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, revision),
        "finance_role_denied",
    )
    refused(
        lambda: run_tests(
            studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
        ),
        "finance_role_denied",
    )


def test_both_outcomes_are_required(studio: Studio) -> None:
    revision = save_demo(studio)
    approve, ret, opa = pricing_demo.example_cases()
    only_returns = [ret, opa, ret.model_copy(update={"name": "below-reference-again"})]
    tested = run_tests(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        CaseRunRequest(revision=revision, cases=only_returns),
        stub_runner,
    )
    assert all(r.passed for r in tested.run.results) and not tested.ready
    assert not tested.can_confirm
    assert any("approval" in b for b in tested.blockers)


def test_confirmation_is_bound_to_current_results_and_draft(studio: Studio) -> None:
    revision = save_demo(studio)
    tested = run_tests(
        studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
    )
    refused(
        lambda: confirm(
            studio,
            TEAM,
            "analyst",
            pricing_demo.WORKFLOW_ID,
            ConfirmRequest(
                revision=revision,
                results_digest="0" * 64,
                summary_digest=tested.summary.digest,
            ),
        ),
        "pricing_results_changed",
    )
    confirm(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        ConfirmRequest(
            revision=revision,
            results_digest=tested.run.results_digest,
            summary_digest=tested.summary.digest,
        ),
    )
    changed = pricing_demo.workflow()
    next(n for n in changed.nodes if n.kind == "review").review.expires_after_seconds = 1800
    newer = save_demo(studio, changed, revision)
    after = state(studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, newer)
    assert after.run is None and after.confirmation is None and not after.ready
    assert [c.name for c in after.cases] == [c.name for c in tested.cases]  # carried forward
    kept = studio.get("pricing_cases", f"{pricing_demo.WORKFLOW_ID}@{revision}", TEAM)
    assert kept["run"]["results_digest"] == tested.run.results_digest and kept["confirmation"]
    assert studio.get("pricing_cases", f"{pricing_demo.WORKFLOW_ID}@{newer}", TEAM, False) is None
    refused(
        lambda: require_submission(studio, TEAM, pricing_demo.WORKFLOW_ID, newer),
        "pricing_cases_required",
    )


def test_case_edits_need_author_rights_and_a_current_revision(studio: Studio) -> None:
    revision = save_demo(studio)
    for subject in ("requester", "release-owner", "reviewer"):
        refused(
            lambda subject=subject: run_tests(
                studio, TEAM, subject, pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
            ),
            "permission_denied",
        )
    refused(
        lambda: run_tests(
            studio,
            TEAM,
            "analyst",
            pricing_demo.WORKFLOW_ID,
            cases_body(revision + 1),
            stub_runner,
        ),
        "draft_conflict",
    )


def test_draft_saved_during_a_run_discards_its_results(studio: Studio) -> None:
    revision = save_demo(studio)

    def racing(spec: Workflow, operations: list[Any], cases: list[Any]) -> list[Any]:
        save_demo(studio, pricing_demo.workflow(), revision)
        return stub_runner(spec, operations, cases)

    refused(
        lambda: run_tests(
            studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), racing
        ),
        "draft_conflict",
    )


def test_other_workflows_are_not_gated(studio: Studio) -> None:
    require_submission(studio, TEAM, finance_domain.WORKFLOW_ID, 1)
    require_submission(studio, TEAM, "any-other-workflow", 3)


def _release_record(service: Studio, revision: int) -> dict[str, Any]:
    spec = pricing_demo.workflow()
    material = {
        "spec": spec.model_dump(),
        "operations": {op.id: op.model_dump() for op in pricing_demo.operations()},
        "team": TEAM,
    }
    record = {
        "id": "rel_" + "a" * 24,
        "workflow_id": spec.id,
        "version": 1,
        "digest": digest(material),
        "material": material,
        "created_at": "2026-12-03T14:00:00Z",
    }
    service.put("release", record["id"], TEAM, record)
    pin = {"release_digest": record["digest"], "pin": {}}  # stands in for the Finance pin row
    service.put("finance_release", record["id"], TEAM, pin)
    return record


def test_release_snapshot_is_immutable_and_survives_later_edits(studio: Studio) -> None:
    revision, confirmed = ready(studio)
    record = _release_record(studio, revision)
    with studio.lock, studio.db:
        snapshot_release(studio, TEAM, record, revision)
    later = save_demo(studio, pricing_demo.workflow(), revision)
    run_tests(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        cases_body(later, expected_outcome="returned"),
        stub_runner,
    )
    evidence = release_evidence(studio, TEAM, "release-owner", record["id"])
    assert evidence.release_digest == record["digest"] and evidence.revision == revision
    assert evidence.run == confirmed.run and evidence.confirmation == confirmed.confirmation
    assert all(r.passed for r in evidence.run.results)
    assert evidence.summary == confirmed.summary and evidence.access
    with pytest.raises(Exception):  # noqa: B017 - a second insert must never replace evidence
        with studio.lock, studio.db:
            snapshot_release(studio, TEAM, record, revision)
    refused(lambda: release_evidence(studio, TEAM, "nobody", record["id"]), "finance_role_denied")


def test_release_evidence_refuses_a_release_without_a_snapshot(studio: Studio) -> None:
    record = _release_record(studio, 1)
    refused(
        lambda: release_evidence(studio, TEAM, "release-owner", record["id"]),
        "pricing_evidence_unavailable",
    )


# --- integration with the lead's publish wiring ---------------------------------------------


def test_publish_is_refused_without_case_evidence_and_snapshots_with_it(studio: Studio) -> None:
    """Red until the lead mounts require_submission and snapshot_release in Studio.publish
    and the Finance lane makes the demo ID publishable."""
    revision = save_demo(studio)
    refused(
        lambda: studio.publish(TEAM, pricing_demo.WORKFLOW_ID, revision, actor="analyst"),
        "pricing_cases_required",
    )
    tested = run_tests(
        studio, TEAM, "analyst", pricing_demo.WORKFLOW_ID, cases_body(revision), stub_runner
    )
    confirm(
        studio,
        TEAM,
        "analyst",
        pricing_demo.WORKFLOW_ID,
        ConfirmRequest(
            revision=revision,
            results_digest=tested.run.results_digest,
            summary_digest=tested.summary.digest,
        ),
    )
    release = studio.publish(TEAM, pricing_demo.WORKFLOW_ID, revision, actor="analyst")
    evidence = release_evidence(studio, TEAM, "release-owner", release["id"])
    assert evidence.run.results_digest == tested.run.results_digest
    refused(lambda: studio.activate(TEAM, release["id"], actor="analyst"), "permission_denied")
    assert studio.activate(TEAM, release["id"], actor="release-owner")["status"] == "active"
