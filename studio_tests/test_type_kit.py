"""Check the kit before copying the example into a product build."""

from pathlib import Path
from runpy import run_path

from workflow_studio_server import type_packs

from scripts import type_demo_rehearsal as rehearsal

ROOT = Path(__file__).resolve().parents[1]


def test_copyable_pack_and_starter_agree():
    module = run_path(str(ROOT / "docs/type-kit/example_record.py"))
    pack = module["PACK"]
    bundle, suite = module["starter_documents"]()

    assert bundle.content.workflow.certified_type == pack.descriptor.pin()
    assert [item.exercise for item in suite.cases] == ["approve", "reject", "approve"]
    assert rehearsal.shape_problems(pack, [pack.descriptor.id]) == []
    assert rehearsal.applicable(pack) == {"rule": False, "draft": False}
    assert rehearsal.applicable(type_packs.get("supplier-onboarding")) == {
        "rule": True,
        "draft": True,
    }
    assert rehearsal.plan(pack)["returned"]["expected"] == {"record_id": "DEMO-003"}


def test_rehearsal_runs_selected_types_in_separate_workspaces(monkeypatch, tmp_path):
    parser = rehearsal.build_parser()
    evidence = tmp_path / "new"
    args = parser.parse_args(
        [
            "--type",
            "supplier-onboarding",
            "--type",
            "example-record",
            "--evidence",
            str(evidence),
            "--port",
            "8817",
            "--artifacts",
            str(tmp_path),
            "--wheelhouse",
            str(tmp_path),
        ]
    )
    packs = [
        type_packs.get("supplier-onboarding"),
        run_path(str(ROOT / "docs/type-kit/example_record.py"))["PACK"],
    ]
    monkeypatch.setattr(rehearsal, "checked_arguments", lambda *_: packs)
    runs = []

    def run(pack, port, folder, artifacts, wheelhouse):
        runs.append((pack.descriptor.id, port, folder))
        return rehearsal.Run([], [], [])

    monkeypatch.setattr(rehearsal, "run_once", run)
    rehearsal.rehearse(args, parser)

    assert runs == [
        ("supplier-onboarding", 8817, evidence / "supplier-onboarding"),
        ("example-record", 8817, evidence / "example-record"),
    ]
