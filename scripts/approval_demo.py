"""Offline approval rehearsal with actual process exits and API-only evidence inspection."""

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


def child(action: str, database: Path, stage: str, decision: str) -> dict:
    sys.path.insert(0, str(ROOT))
    from studio_lab.offline import install_guard

    attempts = install_guard()
    from eva_workflow_sdk import Client, DecisionRequest
    from fastapi.testclient import TestClient

    from studio_lab.api import create_app
    from studio_lab.fixtures import review_template
    from studio_lab.runtime import Studio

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
    if "--pack-check" in sys.argv[1:]:
        # The supervisor's own first child; this mode takes its report file and nothing else.
        if len(sys.argv) != 3 or sys.argv[1] != "--pack-check":
            parser.error("--pack-check takes its report file and nothing else.")
        raise SystemExit(pack_check(Path(sys.argv[2])))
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
        if result.returncode not in (0, 73):
            raise RuntimeError("Guarded approval child failed; raw child diagnostics are withheld.")
        return result.returncode, json.loads(result.stdout) if result.stdout else {}

    report = {"mode": "synthetic/offline", "cases": []}
    with TemporaryDirectory(prefix="eva-approval-demo-") as directory:
        fault = pack_fault(Path(directory))
        if fault is not None:
            raise SystemExit(f"type_pack_invalid: {fault}")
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
