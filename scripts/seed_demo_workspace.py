"""Seed a demo workspace through the real API so the Studio opens with data to show.

Usage: STUDIO_STORE_MAC_KEY=<hex> python scripts/seed_demo_workspace.py --database <new file>

Every write goes through the same routes the screens use, signed in as the fixture roles.
All data is synthetic. Start the Studio on the seeded file with the same key:

    python -m workflow_studio_server.server --demo --port <port> --database <that file>

Waiting requests are decidable for 30 minutes after seeding, so seed just before presenting.
"""

import argparse
import os
import secrets
import sys
import time
from contextlib import ExitStack
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"

import workflow_studio_server  # noqa: E402

if ROOT not in Path(workflow_studio_server.__file__).resolve().parents:
    raise SystemExit(
        "workflow_studio_server was imported from another checkout. Set PYTHONPATH to this checkout's "
        "packages/workflow-studio-sdk/src, packages/workflow-studio-server/src and root."
    )

from fastapi.testclient import TestClient  # noqa: E402
from workflow_studio_server import pricing_demo  # noqa: E402
from workflow_studio_server.api import create_app  # noqa: E402
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo  # noqa: E402
from workflow_studio_server.runtime import Studio  # noqa: E402
from workflow_studio_server.store.sqlite_anchors import anchor_files  # noqa: E402
from workflow_studio_server.type_packs import PackFault, format_pack_fault, validate  # noqa: E402

from examples.custom_logic import fixtures as rule_fixtures  # noqa: E402

TEAM = "lab"
WORKFLOW = pricing_demo.WORKFLOW_ID
# (requested price, OPA status, reviewer's decision or None to leave waiting, reason)
REQUESTS = (
    ("120.00", "none", "approve", "The request meets both fictional references."),
    ("118.50", "none", "approve", "Within the fictional reference range."),
    ("105.00", "none", "reject", "The requested price is below the fictional reference."),
    ("121.00", "in_flight", "reject", "The in-flight agreement needs correction before review."),
    ("119.75", "none", None, ""),
    ("120.00", "in_flight", None, ""),
)


def _files(database: Path) -> list[Path]:
    """The database and the side files the store keeps beside it."""
    return [
        database.with_name(database.name + suffix)
        for suffix in ("", ".lock", "-wal", "-shm", "-journal")
    ] + list(anchor_files(database))


def _rule(version: int) -> dict[str, Any]:
    definition: dict[str, Any] = rule_fixtures.support(version)  # type: ignore[no-untyped-call]
    return definition


def ok(response: Any, expected: int = 200) -> Any:
    if response.status_code != expected:
        code = response.json().get("code") if response.content else None
        raise SystemExit(
            f"{response.request.method} {response.request.url.path} "
            f"returned {response.status_code} ({code})."
        )
    return response.json()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--database", type=Path, required=True)
    args = parser.parse_args()
    try:
        # First, so a faulty pack is reported before anything else and no file is created.
        validate()
    except PackFault as fault:
        raise SystemExit(f"type_pack_invalid: {format_pack_fault(fault)}") from None
    database: Path = args.database.resolve()
    if any(path.exists() or path.is_symlink() for path in _files(database)):
        parser.error("Choose a new database file. This one already exists.")
    if not database.parent.is_dir():
        parser.error("The database's directory does not exist.")
    if not os.environ.get("STUDIO_STORE_MAC_KEY"):
        parser.error("Set STUDIO_STORE_MAC_KEY. Start the Studio with the same key afterwards.")

    started = time.monotonic()
    try:
        with ExitStack() as stack:
            studio = Studio(database)
            stack.callback(studio.close)
            seed_demo(studio, TEAM)
            # Process-local codes, as the server issues them. They are never printed or stored.
            codes = {role: secrets.token_urlsafe(24) for role in PERMISSIONS}
            app = create_app(studio, fixture_access={code: (TEAM, r) for r, code in codes.items()})
            clients: dict[str, TestClient] = {}
            for role, code in codes.items():
                client = stack.enter_context(TestClient(app))
                client.headers["x-studio-csrf"] = ok(client.get("/api/session"))["csrf"]
                signed = ok(client.post("/api/session/identity", json={"access_code": code}))
                client.headers["x-studio-csrf"] = signed["csrf"]
                clients[role] = client
            analyst, owner = clients["analyst"], clients["release-owner"]
            requester, reviewer = clients["requester"], clients["reviewer"]
            rule_owner = clients["rule-owner"]

            def work() -> None:
                while studio.work_next():
                    pass

            # 1. The analyst builds the pricing review, proves it and submits it.
            blueprint = ok(analyst.get("/api/pricing-review/blueprint"))
            path = f"/api/workflows/{WORKFLOW}"
            draft = ok(analyst.put(path, json={"spec": blueprint["workflow"], "revision": 0}))
            revision = {"revision": draft["revision"]}

            def submit(cases: list[dict[str, Any]]) -> dict[str, Any]:
                tested = ok(
                    analyst.post(f"{path}/pricing-cases/test", json={**revision, "cases": cases})
                )
                if not all(result["passed"] for result in tested["run"]["results"]):
                    raise SystemExit("An example case did not pass.")
                confirmed = ok(
                    analyst.post(
                        f"{path}/pricing-cases/confirm",
                        json={
                            **revision,
                            "results_digest": tested["run"]["results_digest"],
                            "summary_digest": tested["summary"]["digest"],
                        },
                    )
                )
                if not confirmed["ready"]:
                    raise SystemExit("The summary confirmation did not make the draft ready.")
                published: dict[str, Any] = ok(analyst.post(f"{path}/publish", json=revision))
                return published

            cases = blueprint["cases"]
            first = submit(cases)
            # 2. A different person, the release owner, activates version 1.
            active = ok(owner.post(f"/api/releases/{first['id']}/activate"))
            if active["status"] != "active":
                raise SystemExit("Version 1 was not activated.")

            # 3. Requests against the active version: decided ones first, then two left waiting.
            summary: list[str] = []
            waiting: list[str] = []
            for index, (price, opa, decision, reason) in enumerate(REQUESTS, start=1):
                # The same three calls the request form makes: prepare, register, submit.
                dossier = ok(
                    requester.post(
                        "/api/pricing-review/example-input",
                        json={"requested": price, "opa_status": opa},
                    )
                )["dossier"]
                registered = ok(
                    requester.put(
                        f"/api/finance/cases/{dossier['acr_id']}",
                        json={
                            "dossier": dossier,
                            "expected_generation": 0,
                            "request_key": f"seed-case-{index:02d}-{secrets.token_hex(4)}",
                        },
                    )
                )
                run = ok(
                    requester.post(
                        "/api/submissions",
                        json={
                            "release_id": first["id"],
                            "inputs": {"dossier": dossier, "generation": registered["generation"]},
                            "idempotency_key": f"seed-request-{index:02d}-{secrets.token_hex(4)}",
                        },
                    ),
                    202,
                )
                work()
                pending = [
                    review
                    for review in ok(reviewer.get("/api/reviews"))
                    if review["status"] == "pending" and review["packet"]["run_id"] == run["id"]
                ]
                if len(pending) != 1:
                    raise SystemExit(f"Request {index} did not reach review.")
                review = pending[0]
                label = f"{price} USD, OPA {'in flight' if opa == 'in_flight' else 'none'}"
                if decision is None:
                    waiting.append(review["packet"]["id"])
                    summary.append(f"  waiting   {label}")
                    continue
                ok(
                    reviewer.post(
                        f"/api/reviews/{review['packet']['id']}/decisions",
                        json={
                            "packet_digest": review["packet_digest"],
                            "decision": decision,
                            "reason": reason,
                            "idempotency_key": f"seed-decision-{index:02d}-{secrets.token_hex(4)}",
                        },
                    )
                )
                work()
                status = ok(requester.get(f"/api/runs/{run['id']}"))["status"]
                summary.append(
                    f"  {'approved' if decision == 'approve' else 'returned':9} {label} ({status})"
                )

            # 4. Version 2: the same draft with one more example case, submitted and not activated.
            source_time = cases[0]["inputs"]["dossier"]["source_as_of"]
            more = [
                *cases,
                {
                    "name": "above-reference-repeat",
                    # Built the way the packaged example cases are, at their fixed source time.
                    "inputs": pricing_demo.fresh_input(source_time, acr_id="ACR-6104"),
                    "action": "approve",
                    "expected_route": "route",
                    "expected_outcome": "approved",
                },
            ]
            second = submit(more)
            if second["version"] != first["version"] + 1:
                raise SystemExit("The second submission did not create version 2.")

            # 5. A rule: version 1 published and approved, version 2 published and waiting.
            rule_id = _rule(1)["id"]
            rule_path = f"/api/logic/definitions/{rule_id}"
            rule_revision = 0
            rule_versions = []
            prior_cases: dict[str, dict[str, Any]] = {}
            for version in (1, 2):
                definition = _rule(version)
                current = {case["id"]: case for case in definition["cases"]}
                # The server asks why each test case of the earlier version changed or went away.
                reasons = {
                    case_id: "The urgent threshold moved from 60 to 45 minutes."
                    for case_id, case in prior_cases.items()
                    if current.get(case_id) != case
                }
                prior_cases = current
                saved = ok(
                    rule_owner.put(
                        rule_path,
                        json={
                            "revision": rule_revision,
                            "visibility": "shared",
                            "workflow_id": None,
                            "definition": definition,
                            "case_reasons": reasons,
                        },
                    )
                )
                rule_revision = saved["revision"]
                pin = {"revision": rule_revision, "digest": saved["digest"]}
                if not ok(rule_owner.post(f"{rule_path}/test", json=pin))["passed"]:
                    raise SystemExit("A rule case did not pass.")
                rule_versions.append(ok(rule_owner.post(f"{rule_path}/publish", json=pin)))
            approved = ok(
                owner.post(
                    f"{rule_path}/versions/1/approval", json={"digest": rule_versions[0]["digest"]}
                )
            )
            if approved["status"] != "approved":
                raise SystemExit("Rule version 1 was not approved.")

            deadlines = [
                ok(reviewer.get(f"/api/review-status/{review_id}")).get("decide_by")
                for review_id in waiting
            ]
    except BaseException:
        # A workspace seeded only part of the way would still open, so none is left behind.
        for leftover in _files(database):
            leftover.unlink(missing_ok=True)
        raise

    elapsed = time.monotonic() - started
    print(f"Seeded {database} in {elapsed:.1f} seconds. Synthetic data only.")
    print(
        f"Workflow {WORKFLOW}: version {first['version']} active, version {second['version']} submitted and waiting for activation."
    )
    print("Requests:")
    print("\n".join(summary))
    for deadline in deadlines:
        print(f"  a waiting request must be decided by {deadline}")
    print(f"Rule {rule_id}: version 1 approved by release-owner, version 2 waiting for approval.")
    print("Start the Studio with the same STUDIO_STORE_MAC_KEY:")
    print(f"  python -m workflow_studio_server.server --demo --port <port> --database {database}")


if __name__ == "__main__":
    main()
