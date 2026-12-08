"""Real process-exit rehearsal; supervisor starts only bounded, guarded local children."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
# The exit status of this script's pack check when a shipped type pack is faulty.
PACK_FAULT = 78
FAULT_LIMIT = 1000


def fault_report(message: str) -> bytes:
    """The one line the pack check writes to its report file for a faulty pack.

    The message is cut to plain text of a bounded length, so that every fault can be reported.
    """
    plain = "".join(mark if mark.isprintable() else "?" for mark in message)
    if len(plain) > FAULT_LIMIT:
        plain = plain[: FAULT_LIMIT - 1] + "…"
    return (json.dumps({"code": "type_pack_invalid", "message": plain}) + "\n").encode()


def reported_fault(returncode: int, report: Path) -> str | None:
    """The fault the pack check reported, or None.

    This is the one thing a child writes that is repeated, and only as the exact line
    fault_report() writes for it: nothing added, repeated or padded. Whatever a child prints
    stays withheld.
    """
    if returncode != PACK_FAULT:
        return None
    try:
        with report.open("rb") as kept:
            # Longer than any report, so a larger file is never read whole.
            written = kept.read(16 * FAULT_LIMIT)
        document = json.loads(written)
    except (OSError, ValueError, RecursionError):
        return None
    message = document.get("message") if isinstance(document, dict) else None
    if not isinstance(message, str) or not message:
        return None
    return message if written == fault_report(message) else None


def pack_check(report: Path) -> int:
    """Child mode: check the shipped type packs as every start of the Studio does.

    A fault goes to `report`, apart from anything a pack prints, with the status PACK_FAULT.
    """
    sys.path.insert(0, str(ROOT))
    from studio_lab.offline import install_guard

    install_guard()
    from studio_lab.type_packs import PackFault, validate

    try:
        validate()
    except PackFault as fault:
        report.write_bytes(fault_report(str(fault)))
        return PACK_FAULT
    return 0


def pack_fault(directory: Path) -> str | None:
    """Run the pack check before any workspace is prepared; the fault it reports, or None.

    The check is given no store key, so its report cannot repeat one. A check that reports
    no fault changes nothing: the rehearsal goes on as before.
    """
    report = directory / "pack-fault.json"
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("EVA_STORE_MAC_KEY")
    }
    done = subprocess.run(
        [sys.executable, str(Path(__file__).resolve()), "--pack-check", str(report)],
        cwd=ROOT,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=30,
    )
    return reported_fault(done.returncode, report)


def child(action: str, database: Path, stage: str, node: str, workflow: str) -> dict:
    sys.path.insert(0, str(ROOT))
    from studio_lab.offline import install_guard

    attempts = install_guard()
    from eva_workflow_sdk import Client, WorkflowBundle
    from fastapi.testclient import TestClient

    from studio_lab.api import create_app
    from studio_lab.runtime import Studio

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
    if "--pack-check" in sys.argv[1:]:
        # The supervisor's own first child; this mode takes its report file and nothing else.
        if len(sys.argv) != 3 or sys.argv[1] != "--pack-check":
            parser.error("--pack-check takes its report file and nothing else.")
        raise SystemExit(pack_check(Path(sys.argv[2])))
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
        if result.returncode not in (0, 73):
            raise RuntimeError(
                "The guarded recovery child failed; no raw child diagnostics are emitted."
            )
        return result.returncode, json.loads(result.stdout) if result.stdout else {}

    report = {"mode": "synthetic/offline", "cases": []}
    with TemporaryDirectory(prefix="eva-recovery-demo-") as directory:
        fault = pack_fault(Path(directory))
        if fault is not None:
            raise SystemExit(f"type_pack_invalid: {fault}")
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
