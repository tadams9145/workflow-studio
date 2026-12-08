"""Offline approval rehearsal with actual process exits and API-only evidence inspection."""

import argparse
import json
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
# A child's exit status when a shipped type pack is faulty, so that no Studio can start.
PACK_FAULT = 78


def pack_fault(returncode: int, output: str) -> str | None:
    """The fault a child reported in a shipped type pack, or None.

    This is the one thing a child prints that the supervisor repeats: a single line of plain
    text that names the pack. Whatever else a child prints stays withheld.
    """
    if returncode != PACK_FAULT:
        return None
    try:
        report = json.loads(output)
    except ValueError:
        return None
    if not isinstance(report, dict) or set(report) != {"code", "message"}:
        return None
    message = report["message"]
    if report["code"] != "type_pack_invalid" or not isinstance(message, str):
        return None
    return message if 0 < len(message) <= 400 and message.isprintable() else None


def child(action: str, database: Path, stage: str, decision: str) -> dict:
    sys.path.insert(0, str(ROOT))
    from studio_lab.offline import install_guard

    attempts = install_guard()
    from eva_workflow_sdk import Client, DecisionRequest
    from fastapi.testclient import TestClient

    from studio_lab.api import create_app
    from studio_lab.fixtures import review_template
    from studio_lab.runtime import Studio
    from studio_lab.type_packs import PackFault, validate

    try:
        # Before a workspace is opened, as every start of the Studio checks.
        validate()
    except PackFault as fault:
        print(json.dumps({"code": "type_pack_invalid", "message": str(fault)}))
        raise SystemExit(PACK_FAULT) from None
    service = Studio(database)
    if stage:

        def crash(point, *_):
            if point == stage:
                import os

                os._exit(73)

        service._boundary = crash
    try:
        if action == "work":
            return {"processed": service.work_next(), "forbidden_attempts": len(attempts)}
        # Host-owned synthetic fixture identity; never a real or discovered credential.
        code = "local-review-rehearsal-fixture"
        with TestClient(
            create_app(service, fixture_access={code: ("lab", "reviewer")})
        ) as transport:
            client = Client(transport)
            if action == "prepare":
                spec = review_template()
                draft = client.save(spec, 0)
                release = client.publish(spec.id, draft["revision"])
                run = client.submit_run(release["id"], spec.example_input, "approval-demo-request")
            else:
                run = client.get_run(client.history()[0]["id"])
            if action == "decide":
                client.sign_in_fixture(code)
                packet = client.get_review(run.approval.review_id)
                request = DecisionRequest(
                    packet_digest=packet.packet_digest,
                    decision=decision,
                    reason="Reviewed the synthetic proposal and its source receipts.",
                    idempotency_key="approval-demo-decision",
                )
                decided = client.decide_review(packet.packet.id, request)
                assert client.decide_review(packet.packet.id, request) == decided
                run = client.get_run(run.id)
            trace = [
                client.get_evidence(run.id, identifier).model_dump()
                for identifier in run.receipts.values()
            ]
            packet = (
                client.get_review(run.approval.review_id).model_dump() if run.approval else None
            )
            assert not attempts
            return {
                "run": run.model_dump(),
                "review": packet,
                "trace": trace,
                "forbidden_attempts": len(attempts),
            }
    finally:
        service.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=["prepare", "work", "inspect", "decide"])
    parser.add_argument("--database", type=Path)
    parser.add_argument("--stage", default="")
    parser.add_argument("--decision", choices=["approve", "reject"], default="approve")
    args = parser.parse_args()
    if args.child:
        assert args.database
        print(json.dumps(child(args.child, args.database, args.stage, args.decision)))
        return

    def launch(action, db, stage="", decision="approve"):
        result = subprocess.run(
            [
                sys.executable,
                str(Path(__file__).resolve()),
                "--child",
                action,
                "--database",
                str(db),
                "--stage",
                stage,
                "--decision",
                decision,
            ],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=30,
        )
        fault = pack_fault(result.returncode, result.stdout)
        if fault is not None:
            raise SystemExit(f"type_pack_invalid: {fault}")
        if result.returncode not in (0, 73):
            raise RuntimeError("Guarded approval child failed; raw child diagnostics are withheld.")
        return result.returncode, json.loads(result.stdout) if result.stdout else {}

    report = {"mode": "synthetic/offline", "cases": []}
    with TemporaryDirectory(prefix="eva-approval-demo-") as directory:
        for stage in [
            "review_prepared",
            "review_interrupt_saved",
            "review_waiting",
            "review_decided",
            "review_resume_saved",
            "review_completed",
        ]:
            database = Path(directory) / f"{stage}.sqlite"
            _, prepared = launch("prepare", database)
            if stage in ("review_prepared", "review_interrupt_saved", "review_waiting"):
                code, _ = launch("work", database, stage)
                assert code == 73, stage
                launch("work", database)
                _, paused = launch("inspect", database)
                assert paused["run"]["status"] == "awaiting_review"
                launch("decide", database)
            else:
                launch("work", database)
                _, paused = launch("inspect", database)
                if stage == "review_decided":
                    code, _ = launch("decide", database, stage)
                else:
                    launch("decide", database)
                    code, _ = launch("work", database, stage)
                assert code == 73, stage
            launch("work", database)
            _, finished = launch("inspect", database)
            assert finished["run"]["status"] == "completed", stage
            assert finished["run"]["id"] == prepared["run"]["id"]
            assert all(
                finished["run"]["receipts"][key] == value
                for key, value in paused["run"]["receipts"].items()
            )
            assert len(finished["trace"]) == 5 and finished["review"]["status"] == "approved"
            assert finished["run"]["result"]["fields"] == finished["review"]["packet"]["fields"]
            report["cases"].append(
                {"stage": stage, "passed": True, "before": paused, "after": finished}
            )
        database = Path(directory) / "rejected.sqlite"
        launch("prepare", database)
        launch("work", database)
        launch("decide", database, decision="reject")
        launch("work", database)
        _, rejected = launch("inspect", database)
        assert rejected["run"]["status"] == "rejected" and rejected["run"]["result"] is None
        report["rejection"] = rejected
    report["passed"] = True
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
