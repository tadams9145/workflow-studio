"""Case evidence and rule qualification belong to the originating editor (SD-09)."""

import pytest
from workflow_studio_sdk.bundles import WorkflowBundle
from workflow_studio_server import custom_logic, pricing_cases, pricing_demo, type_cases
from workflow_studio_server.contracts import Denied, Workflow
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type


@pytest.fixture
def studio(tmp_path):
    service = Studio(tmp_path / "ownership.sqlite")
    try:
        yield service
    finally:
        service.close()


@pytest.fixture(params=["typed", "pricing"])
def draft(studio, monkeypatch, request):
    sample_type.offer(monkeypatch)
    seed_demo(studio, "lab")
    if request.param == "pricing":
        workflow = pricing_demo.workflow()
        records = pricing_cases.RECORDS
        test, confirm = pricing_cases.run_tests, pricing_cases.confirm
        model = pricing_cases.CaseRunRequest
    else:
        workflow = Workflow.model_validate(sample_type.pinned_document(include_summary=False))
        records = type_cases.RECORDS
        test, confirm = type_cases.run_type_cases, records.confirm
        model = type_cases.TypeCaseRunRequest
    studio.save("lab", workflow, 0, actor="analyst", surface="canvas")
    args = (studio, "lab", "analyst", workflow.id)
    cases = records.state(*args, 1).cases
    return args, records, test, confirm, model(revision=1, cases=cases)


def test_direct_case_edits_require_owner_but_reads_do_not(draft):
    args, records, run, confirm, body = draft
    studio, team, _, workflow_id = args
    with pytest.raises(Denied, match="^permission_denied$"):
        run(studio, team, "observer", workflow_id, body)
    with pytest.raises(Denied, match="^authoring_surface_mismatch$"):
        run(*args, body)
    assert records.state(*args, 1).run is None
    checked = run(*args, body, surface="canvas")
    assert checked.can_confirm, checked.blockers
    evidence = type_cases.ConfirmRequest(
        revision=1,
        results_digest=checked.run.results_digest,
        summary_digest=checked.summary.digest,
    )
    with pytest.raises(Denied, match="^authoring_surface_mismatch$"):
        confirm(*args, evidence)
    assert records.state(*args, 1).confirmation is None
    assert confirm(*args, evidence, surface="canvas").ready
    assert records.state(*args, 1).ready


def test_case_run_rechecks_same_revision_owner_before_recording(draft):
    args, records, _, _, body = draft
    studio, team, _, workflow_id = args

    def change_owner(spec, operations, cases, pack):
        results = (
            pricing_cases.run_cases(spec, operations, cases)
            if records is pricing_cases.RECORDS
            else type_cases.run_cases(spec, operations, cases, pack)
        )
        # Simulate an unmarked historical row becoming visible before commit.
        with studio.store.write() as tx:
            row = studio.get("draft", workflow_id, team)
            row.pop("authoring_surface")
            tx.put("draft", workflow_id, team, row)
        return results

    with pytest.raises(Denied, match="^authoring_surface_unknown$"):
        records.run_tests(*args, 1, body.cases, change_owner, surface="canvas")
    assert records.state(*args, 1).run is None


@pytest.fixture
def imported_rule(studio):
    workflow = sample_type.workflow(include_summary=False)
    bundle = WorkflowBundle.build(workflow, [])
    studio.import_workflow("lab", bundle.dumps(), logic=True, surface="canvas")
    return studio, "lab", "author", workflow.id


def test_qualification_of_imported_rule_is_draft_specific(studio, imported_rule):
    args = imported_rule
    assert custom_logic.import_comparisons(*args)["revision"] == 1
    body = custom_logic.QualifyImport(revision=1)
    with pytest.raises(Denied, match="^authoring_surface_mismatch$"):
        custom_logic.qualify_import(*args, body)
    assert not studio.items("logic_version", "lab")
    qualified = custom_logic.qualify_import(*args, body, surface="canvas")
    assert qualified == [sample_type.rule().model_dump()]


def test_imported_rule_qualification_cannot_commit_for_a_changed_draft(imported_rule, monkeypatch):
    studio, team, _, workflow_id = imported_rule
    qualify = custom_logic._qualify

    def qualify_then_change(*args):
        result = qualify(*args)
        with studio.store.write() as tx:
            draft = studio.get("draft", workflow_id, team)
            tx.put("draft", workflow_id, team, {**draft, "revision": 2})
        return result

    monkeypatch.setattr(custom_logic, "_qualify", qualify_then_change)
    with pytest.raises(Denied, match="^draft_conflict$"):
        custom_logic.qualify_import(
            *imported_rule, custom_logic.QualifyImport(revision=1), surface="canvas"
        )
    assert not studio.items("logic_version", team)
