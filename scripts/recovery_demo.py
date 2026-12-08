"""Real process-exit rehearsal; supervisor starts only bounded, guarded local children."""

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


def child(action: str, database: Path, stage: str, node: str, workflow: str) -> dict:
    sys.path.insert(0, str(ROOT))
    from studio_lab.offline import install_guard

    attempts = install_guard()
    from eva_workflow_sdk import Client, WorkflowBundle
    from fastapi.testclient import TestClient

    from studio_lab.api import create_app
    from studio_lab.runtime import Studio
    from studio_lab.type_packs import PackFault, validate

    try:
        # Before a workspace is opened, as every start of the Studio checks.
        validate()
    except PackFault as fault:
        print(json.dumps({"code": "type_pack_invalid", "message": str(fault)}))
        raise SystemExit(PACK_FAULT) from None
    service = Studio(database)
    try:
        if action == "work":
            if stage:

                def crash(current: str, _run_id: str, node_id: str = "") -> None:
                    if current == stage and (not node or node_id == node):
                        import os

                        # Deliberately bypass Python cleanup to exercise committed SQLite state.
                        os._exit(73)

                service._boundary = crash
            processed = service.work_next()
            return {"processed": processed, "forbidden_attempts": len(attempts)}
        with TestClient(create_app(service)) as transport:
            client = Client(transport)
            if action == "prepare":
                if workflow == "supplier":
                    bundle = WorkflowBundle.load(
                        (ROOT / "examples/supplier_review/workflow.bundle.json").read_bytes()
                    )
                    draft = client.import_bundle(bundle)
                    for op in bundle.content.operations:
                        client.approve(op.id)
                    workflow_id = bundle.content.workflow.id
                    inputs = bundle.content.workflow.example_input
                else:
                    workflow_id, inputs = "service-brief", {"case_id": "CASE-1042"}
                    draft = client.workflows()[0]
                release = client.publish(workflow_id, draft["revision"])
                run = client.submit_run(release["id"], inputs, "recovery-demo-key")
            else:
                run = client.get_run(client.history()[0]["id"])
            trace = []
            for receipt_id in run.receipts.values():
                receipt = client.get_evidence(run.id, receipt_id)
                trace.append(
                    {
                        "id": receipt.id,
                        "operation": receipt.operation_id,
                        "content_digest": receipt.content_digest,
                        "lineage": {
                            key: entry.receipt_id for key, entry in receipt.lineage.items()
                        },
                    }
                )
            replay = client.submit_run(run.release_id, run.inputs, "recovery-demo-key")
            assert replay.id == run.id
            assert not attempts
            return {
                "run": run.model_dump(),
                "trace": trace,
                "request_replay": True,
                "forbidden_attempts": len(attempts),
            }
    finally:
        service.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--child", choices=["prepare", "work", "inspect"])
    parser.add_argument("--database", type=Path)
    parser.add_argument("--stage", default="")
    parser.add_argument("--node", default="")
    parser.add_argument("--workflow", choices=["service", "supplier"], default="service")
    args = parser.parse_args()
    if args.child:
        if args.database is None:
            parser.error("Child needs a disposable database.")
        print(json.dumps(child(args.child, args.database, args.stage, args.node, args.workflow)))
        return

    # This setup supervisor deliberately launches child interpreters. All application
    # code and SDK inspection run inside children with IP/DNS/process access guarded.
    def launch(
        action: str, db: Path, stage: str = "", node: str = "", workflow: str = "service"
    ) -> tuple[int, dict]:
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
                "--node",
                node,
                "--workflow",
                workflow,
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
            raise RuntimeError(
                "The guarded recovery child failed; no raw child diagnostics are emitted."
            )
        return result.returncode, json.loads(result.stdout) if result.stdout else {}

    report = {"mode": "synthetic/offline", "cases": []}
    with TemporaryDirectory(prefix="eva-recovery-demo-") as directory:
        for name, stage, node, workflow in [
            ("receipt_gap", "after_commit", "case", "service"),
            ("branch_gap", "after_commit", "priority", "service"),
            ("uncertain_outcome", "after_dispatch", "case", "service"),
            ("publication_gap", "after_commit", "publish", "service"),
            ("supplier_receipt_gap", "after_commit", "lookup", "supplier"),
        ]:
            database = Path(directory) / f"{name}.sqlite"
            _, admitted = launch("prepare", database, workflow=workflow)
            assert admitted["run"]["status"] == "queued"
            exit_code, _ = launch("work", database, stage, node)
            assert exit_code == 73
            _, before = launch("inspect", database)
            launch("work", database)
            _, after = launch("inspect", database)
            expected = "blocked" if name == "uncertain_outcome" else "completed"
            assert after["run"]["status"] == expected
            assert after["run"]["id"] == admitted["run"]["id"]
            assert all(
                after["run"]["receipts"][key] == receipt
                for key, receipt in before["run"]["receipts"].items()
            )
            if expected == "blocked":
                assert after["run"]["reason"]["code"] == "outcome_unknown"
                assert after["run"]["result"] is None and after["trace"] == []
            else:
                assert sum(item["operation"] == "publish" for item in after["trace"]) == 1
            report["cases"].append(
                {
                    "name": name,
                    "crash_exit": exit_code,
                    "before": before,
                    "after": after,
                    "passed": True,
                }
            )
    report["passed"] = all(case["passed"] for case in report["cases"])
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
