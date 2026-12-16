"""Exercise the installed package drivers against local Studio without a listener."""

import json
import runpy
import sys
from io import StringIO
from pathlib import Path

from workflow_studio_sdk import DecisionRequest, __version__
from workflow_studio_sdk.starter import init_project
from workflow_studio_server.runtime import Studio

from scripts import dx_consumer_journey as dx

ROOT = Path(__file__).resolve().parents[1]


def assert_independent(service, release_id):
    record = service.get("release_governance", release_id, "lab")
    assert record["publisher"] == "developer"
    assert record["changed_by"] == "release-owner"
    assert record["status"] == "active"


def test_packaged_consumer_rehearsal_uses_four_distinct_identities(tmp_path, monkeypatch, capsys):
    workspace = tmp_path / "starter"
    bundle = init_project(workspace, "human-review")
    actors = []

    def consume(
        language, workspace, origin, requester, reviewer, codes, package, tsc, app, service
    ):
        assert len(set(codes.values())) == 4
        release_id = json.loads((tmp_path / language / "consumer-lock.json").read_text())[
            "release_id"
        ]
        assert_independent(service, release_id)
        run = requester.submit_run(
            release_id, bundle.content.workflow.example_input, f"consumer-{language}"
        )
        assert service.work_next()
        assert service.get("run", run.id, "lab")["_submitter"] == "requester"
        pending = requester.get_run(run.id)
        approval = pending.approval
        decision = reviewer.decide_review(
            approval.review_id,
            DecisionRequest(
                packet_digest=approval.packet_digest,
                decision="approve",
                reason="Independently checked the synthetic proposal.",
                idempotency_key=f"decision-{language}",
            ),
        )
        assert decision.status == "approved" and service.work_next()
        assert requester.get_run(run.id).status == "completed"
        actors.append(language)
        return {"status": "completed"}

    monkeypatch.setattr(dx, "check_language", consume)
    monkeypatch.setattr(dx, "check_branch_projects", lambda *_args: {})
    monkeypatch.setattr(dx, "check_review_suite", lambda *_args: [])
    monkeypatch.setattr(sys, "stdin", StringIO("{}"))
    monkeypatch.setattr(sys, "argv", ["journey", "asgi", str(workspace), "", "", __version__])
    dx.main()
    assert json.loads(capsys.readouterr().out)["immutable_exports"]
    assert actors == ["python", "typescript"]


def test_preview_reopens_independently_activated_logic_versions(tmp_path, monkeypatch):
    directory = ROOT / "examples/custom_logic"
    monkeypatch.syspath_prepend(str(directory))
    preview = runpy.run_path(str(directory / "preview.py"))
    database = tmp_path / "preview.sqlite"
    releases = preview["seed"](database, True)
    assert releases["intake-v1"]["logic_version"] == 1
    assert releases["intake-v2"]["logic_version"] == 2
    assert len(releases) == 7
    service = Studio(database)
    try:
        for entry in releases.values():
            assert_independent(service, entry["release_id"])
    finally:
        service.close()
