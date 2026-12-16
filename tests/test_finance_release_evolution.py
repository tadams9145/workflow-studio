"""Verify release evolution and exact generation over the public SDK."""

import importlib.util
import json
from collections.abc import Iterator
from pathlib import Path
from secrets import token_urlsafe
from shutil import copyfile
from types import ModuleType

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import (
    Client,
    DecisionRequest,
    ReleaseContract,
    WorkflowBundle,
    generate_client,
)
from workflow_studio_sdk.release_comparison import compare_releases
from workflow_studio_server.api import create_app
from workflow_studio_server.developer import run_bundle_tests
from workflow_studio_server.runtime import Studio

from examples.finance_review.catalog import install
from examples.finance_review.evolution import make_bundle
from studio_tests.security_fixtures import install_fixture

_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def workspace(tmp_path: Path) -> Iterator[tuple[Studio, Client, Client, ReleaseContract]]:
    studio = Studio(tmp_path / "finance.sqlite")
    author_code, reviewer_code = token_urlsafe(24), token_urlsafe(24)
    app = create_app(
        studio,
        fixture_access={author_code: ("lab", "author"), reviewer_code: ("lab", "reviewer")},
    )
    try:
        with TestClient(app) as author_transport, TestClient(app) as reviewer_transport:
            author, reviewer = Client(author_transport), Client(reviewer_transport)
            author.sign_in_fixture(author_code)
            reviewer.sign_in_fixture(reviewer_code)
            release = install_fixture(install, author)
            yield studio, author, reviewer, author.get_release_contract(release["id"])
    finally:
        studio.close()


def _load_script(path: Path) -> ModuleType:
    spec = importlib.util.spec_from_file_location(path.stem, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def prepare() -> ModuleType:
    return _load_script(_ROOT / "apps/finance-review-desk/project/prepare.py")


@pytest.fixture
def evolve(tmp_path: Path) -> tuple[ModuleType, Path]:
    project = tmp_path / "external-project"
    project.mkdir()
    copyfile(_ROOT / "apps/finance-review-desk/project/evolve.py", project / "evolve.py")
    for name in (
        "workflow.bundle.json",
        "workflow.v2.bundle.json",
        "workflow.breaking.bundle.json",
    ):
        copyfile(_ROOT / "examples/finance_review" / name, project / name)
    return _load_script(project / "evolve.py"), project


@pytest.mark.parametrize(
    ("name", "breaking"),
    [("workflow.v2.bundle.json", False), ("workflow.breaking.bundle.json", True)],
)
def test_checked_candidates_are_valid_rehearsal_bundles(name: str, breaking: bool) -> None:
    bundle = WorkflowBundle.load((_ROOT / "examples/finance_review" / name).read_bytes())
    assert bundle == make_bundle(breaking=breaking)
    report = run_bundle_tests(bundle)
    assert report["passed"], report
    assert report["case_count"] == 6


def test_publish_keeps_original_pins_and_pending_review(
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    evolve: tuple[ModuleType, Path],
) -> None:
    publisher, project = evolve
    studio, author, reviewer, baseline = workspace
    inputs = baseline.release.material.spec.example_input
    baseline_bytes = baseline.dumps().encode("utf-8")
    prior_operations = {
        item["operation"]["id"]: item
        for item in author.catalog()
        if item["operation"]["id"] in baseline.release.material.operations
    }
    prior = author.submit_run(baseline.release.id, inputs, "before-evolution")
    assert studio.work_next()
    review = author.get_run(prior.id).approval
    assert review is not None
    prior_packet = reviewer.get_review(review.review_id)
    assert prior_packet.packet.fields["recommendation"] == "continue"

    candidate = install_fixture(publisher.publish_candidate, author, project)
    assert candidate.release.version == 2
    assert candidate.release.workflow_id == baseline.release.workflow_id
    assert set(candidate.release.material.operations) == {
        item.removesuffix(".v1") + ".v2" for item in prior_operations
    }
    assert (
        author.get_release_contract(baseline.release.id).dumps().encode("utf-8") == baseline_bytes
    )
    assert {
        item["operation"]["id"]: item
        for item in author.catalog()
        if item["operation"]["id"] in prior_operations
    } == prior_operations
    assert {item["status"] for item in prior_operations.values()} == {"approved"}
    assert reviewer.get_review(review.review_id) == prior_packet
    assert install_fixture(publisher.publish_candidate, author, project) == candidate

    comparison = compare_releases(baseline, candidate)
    assert comparison.status == "review_required"
    assert {change.code for change in comparison.changes} == {
        "operation_changed",
        "operation_content_changed",
    }
    assert candidate.release.material.spec.inputs == baseline.release.material.spec.inputs

    reviewer.decide_review(
        review.review_id,
        DecisionRequest(
            packet_digest=prior_packet.packet_digest,
            decision="approve",
            reason="I reviewed the original fictional packet and its source receipts.",
            idempotency_key="original-v1-decision",
        ),
    )
    assert studio.work_next()
    final = author.get_run(prior.id)
    assert final.result is not None
    assert final.result.fields == prior_packet.packet.fields

    for contract, recommendation, guideline in [
        (baseline, "continue", "synthetic-acr-guidelines-v1"),
        (candidate, "return", "synthetic-acr-guidelines-v2"),
    ]:
        run = author.submit_run(
            contract.release.id, inputs, f"after-latest-v{contract.release.version}"
        )
        assert studio.work_next()
        pending = author.get_run(run.id)
        assert pending.approval is not None
        packet = reviewer.get_review(pending.approval.review_id).packet
        assert packet.release_digest == contract.release.digest
        assert packet.fields["recommendation"] == recommendation
        assert packet.fields["guideline_version"] == guideline
        assert set(packet.fields) == set(prior_packet.packet.fields)
        if contract == candidate:
            assert "separate revision rationale" in packet.fields["findings"][0]


def test_generation_requires_acknowledgement_and_refuses_breaking_output(
    tmp_path: Path,
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    prepare: ModuleType,
    evolve: tuple[ModuleType, Path],
) -> None:
    publisher, project = evolve
    _, author, _, baseline = workspace
    existing = tmp_path / "original"
    existing.mkdir()
    baseline_path = existing / "release.contract.json"
    baseline_path.write_text(baseline.dumps(), encoding="utf-8")
    original_client = generate_client(baseline, "python")
    (existing / "workflow.py").write_text(original_client, encoding="utf-8")
    output = tmp_path / "v2"

    candidate = install_fixture(publisher.publish_candidate, author, project)
    with pytest.raises(ValueError, match="explicitly acknowledge"):
        prepare.prepare_candidate(author, candidate.release.id, baseline_path, output)
    assert not output.exists()
    assert (
        prepare.prepare_candidate(
            author, candidate.release.id, baseline_path, output, acknowledge_behavior_change=True
        )
        == candidate
    )
    generated_contract = output / "release.contract.json"
    assert generated_contract.read_text() == candidate.dumps()
    assert (output / "workflow.py").read_text() == generate_client(candidate, "python")
    assert (output / "workflow.ts").read_text() == generate_client(candidate, "typescript")
    expected_report = compare_releases(baseline, candidate)
    assert json.loads((output / "compatibility.json").read_bytes()) == expected_report.model_dump()

    repeated = tmp_path / "repin-v2"
    # A subsequent generation uses the explicit v2 baseline, so no changed-behavior acknowledgement
    # is due when generating from the same immutable release.
    assert (
        prepare.prepare_candidate(author, candidate.release.id, generated_contract, repeated)
        == candidate
    )
    assert json.loads((repeated / "compatibility.json").read_bytes())["status"] == "compatible"

    broken = install_fixture(publisher.publish_candidate, author, project, breaking=True)
    assert broken.release.version == 3
    report = compare_releases(candidate, broken)
    assert report.status == "breaking"
    assert any(
        change.code == "field_removed"
        and change.path == "/published/publish/fields/guideline_version"
        for change in report.changes
    )
    refused = tmp_path / "breaking"
    with pytest.raises(ValueError, match="changes the Finance consumer contract"):
        prepare.prepare_candidate(
            author, broken.release.id, generated_contract, refused, acknowledge_behavior_change=True
        )
    assert not refused.exists()
    assert baseline_path.read_text() == baseline.dumps()
    assert (existing / "workflow.py").read_text() == original_client


def test_generation_preserves_existing_paths(
    tmp_path: Path, workspace: tuple[Studio, Client, Client, ReleaseContract], prepare: ModuleType
) -> None:
    _, author, _, baseline = workspace
    baseline_path = tmp_path / "release.contract.json"
    baseline_path.write_text(baseline.dumps(), encoding="utf-8")
    occupied = tmp_path / "pinned"
    occupied.mkdir()
    marker = occupied / "workflow.py"
    marker.write_text("preserve me", encoding="utf-8")
    dangling = tmp_path / "dangling"
    dangling.symlink_to(tmp_path / "absent")
    for path in (occupied, dangling):
        with pytest.raises(ValueError, match="new output directory"):
            prepare.prepare_candidate(author, baseline.release.id, baseline_path, path)
    assert marker.read_text() == "preserve me"
    assert dangling.is_symlink()
    assert not (tmp_path / "absent").exists()


def test_publication_preserves_unrelated_draft_edits(
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    evolve: tuple[ModuleType, Path],
) -> None:
    publisher, project = evolve
    _, author, _, baseline = workspace
    original = baseline.release.material.spec
    draft = next(item for item in author.workflows() if item["spec"]["id"] == original.id)
    saved = author.save(
        original.model_copy(update={"description": "Other draft edits made by the author."}),
        draft["revision"],
    )
    prior_catalog = author.catalog()
    with pytest.raises(ValueError, match="other edits"):
        install_fixture(publisher.publish_candidate, author, project)
    assert author.catalog() == prior_catalog
    assert saved in author.workflows()
    assert author.get_release_contract(baseline.release.id) == baseline


def test_generation_recovers_from_partial_output(
    tmp_path: Path,
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    prepare: ModuleType,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _, author, _, baseline = workspace
    baseline_path = tmp_path / "release.contract.json"
    baseline_path.write_text(baseline.dumps(), encoding="utf-8")
    output = tmp_path / "candidate"
    original_open = Path.open

    def fail_one_file(
        path: Path,
        mode: str = "r",
        buffering: int = -1,
        encoding: str | None = None,
        errors: str | None = None,
        newline: str | None = None,
    ) -> object:
        if path == output / "workflow.ts":
            raise OSError("Injected generated-file failure.")
        return original_open(path, mode, buffering, encoding, errors, newline)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", fail_one_file)
        with pytest.raises(OSError, match="Injected generated-file failure"):
            prepare.prepare_candidate(author, baseline.release.id, baseline_path, output)
    assert not output.exists()
    assert prepare.prepare_candidate(author, baseline.release.id, baseline_path, output) == baseline


def test_staging_keeps_workflow_draft_and_release_unchanged(
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    evolve: tuple[ModuleType, Path],
) -> None:
    _, author, _, baseline = workspace
    publisher, project = evolve
    original_drafts = author.workflows()
    install_fixture(publisher.stage_operations, author, project)
    install_fixture(publisher.stage_operations, author, project)
    assert author.workflows() == original_drafts
    assert author.get_release_contract(baseline.release.id) == baseline
    expected = {operation.id for operation in make_bundle().content.operations}
    staged = {
        item["operation"]["id"]: item["status"]
        for item in author.catalog()
        if item["operation"]["id"] in expected
    }
    assert staged == dict.fromkeys(expected, "approved")
    assert install_fixture(publisher.publish_candidate, author, project).release.version == 2


def test_version_collision_preserves_catalog_and_workflow(
    workspace: tuple[Studio, Client, Client, ReleaseContract],
    evolve: tuple[ModuleType, Path],
) -> None:
    _, author, _, _ = workspace
    publisher, project = evolve
    operation = make_bundle().content.operations[1]
    author.register(operation.model_copy(update={"label": "Different fixture"}))
    original_catalog = author.catalog()
    original_drafts = author.workflows()
    with pytest.raises(ValueError, match="Conflicting operation content"):
        install_fixture(publisher.publish_candidate, author, project)
    assert author.catalog() == original_catalog
    assert author.workflows() == original_drafts
