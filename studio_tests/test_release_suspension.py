"""A release owner suspends and restores a version through the HTTP API and the public SDK."""

from contextlib import ExitStack
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, DecisionRequest, StudioRequestError
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.runtime import Studio

from examples.supplier_approval.build_bundle import make_bundle

ROLES = ("developer", "analyst", "release-owner", "requester", "reviewer")
START = datetime(2026, 12, 3, 15, 0, tzinfo=UTC)


class Clock:
    """A settable server clock for one test."""

    def __init__(self) -> None:
        self.now = START

    def __call__(self) -> str:
        return self.now.isoformat()

    def at(self, seconds: float) -> None:
        self.now = START + timedelta(seconds=seconds)


@dataclass
class Role:
    client: Client
    http: TestClient

    def post(self, path: str, body: object = None):
        return self.http.post(path, json=body, headers={"x-studio-csrf": self.client.csrf or ""})

    def get(self, path: str):
        return self.http.get(path)


@dataclass
class Workspace:
    studio: Studio
    clock: Clock
    roles: dict[str, Role]

    def __getitem__(self, role: str) -> Role:
        return self.roles[role]


def workspace(tmp_path, stack: ExitStack, name: str = "workspace") -> Workspace:
    studio = Studio(tmp_path / f"{name}.sqlite")
    stack.callback(studio.close)
    clock = Clock()
    studio.clock = clock
    seed_demo(studio, "lab")
    codes = {role: f"synthetic-{role}-access-code" for role in ROLES}
    app = create_app(studio, fixture_access={code: ("lab", role) for role, code in codes.items()})
    roles = {}
    for role, code in codes.items():
        http = stack.enter_context(TestClient(app))
        client = Client(http)
        client.sign_in_fixture(code)
        roles[role] = Role(client, http)
    return Workspace(studio, clock, roles)


def supplier_release(space: Workspace, *, builder: str = "developer") -> tuple[str, dict]:
    """Import, approve and publish the supplier example; return its release and inputs."""
    bundle = make_bundle()
    workflow = bundle.content.workflow
    draft = space[builder].client.import_bundle(bundle)
    for operation in bundle.content.operations:
        space["release-owner"].client.approve(operation.id)
    release = space[builder].client.publish(workflow.id, draft["revision"])
    return release["id"], dict(workflow.example_input)


def waiting_review(space: Workspace, release_id: str, inputs: dict, key: str) -> tuple[str, str]:
    """Submit as the requester and run the worker until the review pauses the run."""
    run = space["requester"].client.submit_run(release_id, inputs, key=key)
    while space.studio.work_next():
        pass
    view = space.studio.view("lab", run.id)
    assert view["status"] == "awaiting_review", view["reason"]
    return run.id, view["approval"]["review_id"]


def decision(space: Workspace, review_id: str, choice: str = "approve", key: str = "decision-0001"):
    packet = space["reviewer"].client.get_review(review_id)
    return DecisionRequest(
        packet_digest=packet.packet_digest,
        decision=choice,
        reason="Checked the synthetic supplier evidence.",
        idempotency_key=key,
    )


def statuses(space: Workspace) -> dict[str, str]:
    listed = space["requester"].get("/api/releases")
    assert listed.status_code == 200, listed.text
    return {item["id"]: item["status"] for item in listed.json()}


def test_release_owner_suspends_and_restores_a_version(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack)
        release_id, inputs = supplier_release(space)
        assert statuses(space)[release_id] == "published"
        space["release-owner"].client.activate(release_id)
        assert statuses(space)[release_id] == "active"

        accepted = space["requester"].client.submit_run(release_id, inputs, key="before-0001")
        run_id, review_id = waiting_review(space, release_id, inputs, "waiting-0001")
        before = space.studio.get("review", review_id, "lab")

        for role in ("analyst", "requester", "reviewer", "developer"):
            refused = space[role].post(f"/api/releases/{release_id}/quarantine")
            assert (refused.status_code, refused.json()["code"]) == (403, "permission_denied")
            with pytest.raises(StudioRequestError) as sdk_refused:
                space[role].client.quarantine(release_id)
            assert sdk_refused.value.code == "permission_denied"
            assert sdk_refused.value.outcome == "rejected"
        assert statuses(space)[release_id] == "active"

        suspended = space["release-owner"].client.quarantine(release_id)
        assert suspended["status"] == "quarantined"
        assert suspended["changed_by"] == "release-owner"
        assert statuses(space)[release_id] == "quarantined"
        governance = space["requester"].get(f"/api/releases/{release_id}/governance").json()
        assert governance["status"] == "quarantined"

        again = space["release-owner"].post(f"/api/releases/{release_id}/quarantine")
        assert (again.status_code, again.json()["code"]) == (409, "release_state")

        # A new request is refused before anything is written.
        runs_before = {run["id"] for run in space.studio.items("run", "lab")}
        with pytest.raises(StudioRequestError) as refused:
            space["requester"].client.submit_run(release_id, inputs, key="after-0001")
        assert (refused.value.code, refused.value.status_code) == ("release_inactive", 409)
        assert refused.value.outcome == "rejected"
        assert {run["id"] for run in space.studio.items("run", "lab")} == runs_before

        # A retry of a request accepted before suspension returns its saved run.
        retried = space["requester"].client.submit_run(release_id, inputs, key="before-0001")
        assert retried.id == accepted.id
        assert {run["id"] for run in space.studio.items("run", "lab")} == runs_before

        # The reviewer cannot decide while the version is suspended, and nothing is recorded.
        response = space["reviewer"].post(
            f"/api/reviews/{review_id}/decisions",
            decision(space, review_id).model_dump(mode="json"),
        )
        assert (response.status_code, response.json()["code"]) == (409, "release_inactive")
        assert space.studio.get("review", review_id, "lab") == before
        assert space.studio.view("lab", run_id)["status"] == "awaiting_review"

        # Past runs and their evidence stay readable.
        view = space["requester"].client.get_run(run_id)
        assert view.id == run_id
        for receipt_id in space.studio.get("run", run_id, "lab")["receipts"].values():
            evidence = space["requester"].get(f"/api/runs/{run_id}/evidence/{receipt_id}")
            assert evidence.status_code == 200, evidence.text
        assert space["reviewer"].client.get_review(review_id).status == "pending"

        for role in ("analyst", "requester", "reviewer", "developer"):
            refused = space[role].post(f"/api/releases/{release_id}/restore")
            assert (refused.status_code, refused.json()["code"]) == (403, "permission_denied")
        restored = space["release-owner"].client.restore(release_id)
        assert restored["status"] == "published"
        assert statuses(space)[release_id] == "published"
        again = space["release-owner"].post(f"/api/releases/{release_id}/restore")
        assert (again.status_code, again.json()["code"]) == (409, "release_state")

        # Restored is not active: it runs again only after an independent activation.
        with pytest.raises(StudioRequestError) as still_inactive:
            space["requester"].client.submit_run(release_id, inputs, key="restored-0001")
        assert still_inactive.value.code == "release_inactive"
        with pytest.raises(StudioRequestError) as author_refused:
            space["developer"].client.activate(release_id)
        assert author_refused.value.code == "permission_denied"
        space["release-owner"].client.activate(release_id)
        assert statuses(space)[release_id] == "active"
        resumed = space["requester"].client.submit_run(release_id, inputs, key="restored-0001")
        assert resumed.id not in runs_before


def test_release_owner_who_authored_a_version_cannot_activate_it_after_restore(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "author-owner")
        release_id, _ = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space["release-owner"].client.quarantine(release_id)
        space["release-owner"].client.restore(release_id)
        record = space.studio.get("release_governance", release_id, "lab")
        record["authors"] = [*record["authors"], "release-owner"]
        space.studio.put("release_governance", release_id, "lab", record)

        refused = space["release-owner"].post(f"/api/releases/{release_id}/activate")
        assert (refused.status_code, refused.json()["code"]) == (
            403,
            "independent_activator_required",
        )
        assert statuses(space)[release_id] == "published"


def test_release_list_items_carry_only_the_added_status(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "list")
        release_id, _ = supplier_release(space)
        (item,) = [
            i for i in space["requester"].get("/api/releases").json() if i["id"] == release_id
        ]
        assert set(item) == {"id", "workflow_id", "version", "digest", "created_at", "status"}


def test_identical_replay_of_a_recorded_decision_still_returns_it_after_suspension(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "replay")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        _, review_id = waiting_review(space, release_id, inputs, "replay-0001")
        request = decision(space, review_id)
        recorded = space["reviewer"].client.decide_review(review_id, request)
        space["release-owner"].client.quarantine(release_id)

        replayed = space["reviewer"].client.decide_review(review_id, request)
        assert replayed == recorded
        other = request.model_copy(update={"decision": "reject"})
        conflict = space["reviewer"].post(
            f"/api/reviews/{review_id}/decisions", other.model_dump(mode="json")
        )
        assert (conflict.status_code, conflict.json()["code"]) == (409, "review_conflict")


def test_api_description_covers_suspension_status_and_audit_routes(tmp_path):
    studio = Studio(tmp_path / "description.sqlite")
    try:
        rows = {
            (row["method"], row["path"]): row
            for row in create_app(studio).openapi()["x-workflow-studio-schema-audit"]["operations"]
        }
    finally:
        studio.close()
    expected = {
        ("POST", "/api/releases/{release_id}/quarantine"): "release_state",
        ("POST", "/api/releases/{release_id}/restore"): "release_state",
        ("GET", "/api/releases"): "status",
        ("GET", "/api/review-status"): "GET /api/reviews",
        ("GET", "/api/review-status/{review_id}"): "blocker",
        ("GET", "/api/audit"): "newest first",
        ("POST", "/api/reviews/{review_id}/decisions"): "release_inactive",
        ("POST", "/api/submissions"): "release_inactive",
    }
    for key, phrase in expected.items():
        row = rows[key]
        assert any(phrase in note for note in row["notes"]), (key, row["notes"])
    for key in list(expected)[:6]:
        assert rows[key]["response"] == "typed"


def refusal(response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


def admission_records(studio: Studio) -> dict[str, int]:
    return {
        kind: len(studio.items(kind, "lab", 1000)) for kind in ("run", "request", "request_owner")
    }


def test_only_an_exact_retry_learns_anything_about_a_key_on_a_suspended_version(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "probe")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        accepted = space["requester"].client.submit_run(release_id, inputs, key="owned-0001")
        changed = {**inputs, "supplier_id": "SUP-CHANGED"}
        space["release-owner"].client.quarantine(release_id)
        before = admission_records(space.studio)

        def submit(role: str, key: str, body: dict):
            return space[role].post(
                "/api/submissions",
                {"release_id": release_id, "inputs": body, "idempotency_key": key},
            )

        # Another submitter cannot tell a used key from an unused one.
        assert refusal(submit("developer", "owned-0001", inputs)) == (409, "release_inactive")
        assert refusal(submit("developer", "unused-0001", inputs)) == (409, "release_inactive")
        # The owner of the key learns nothing new from a changed request either.
        assert refusal(submit("requester", "owned-0001", changed)) == (409, "release_inactive")
        assert admission_records(space.studio) == before

        # Only the exact retry returns its saved run.
        retried = submit("requester", "owned-0001", inputs)
        assert retried.status_code == 202, retried.text
        assert retried.json()["id"] == accepted.id
        assert admission_records(space.studio) == before

        # On an active version every conflict refusal is unchanged.
        space["release-owner"].client.restore(release_id)
        space["release-owner"].client.activate(release_id)
        assert refusal(submit("developer", "owned-0001", inputs)) == (409, "idempotency_conflict")
        assert refusal(submit("requester", "owned-0001", changed)) == (409, "idempotency_conflict")


def test_an_exact_retry_on_a_suspended_version_still_verifies_the_release(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "replay-integrity")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space["requester"].client.submit_run(release_id, inputs, key="verified-0001")
        space["release-owner"].client.quarantine(release_id)
        body = {"release_id": release_id, "inputs": inputs, "idempotency_key": "verified-0001"}

        release = space.studio.get("release", release_id, "lab")
        tampered = {**release, "digest": "0" * 64}
        space.studio.put("release", release_id, "lab", tampered)
        refused = space["requester"].post("/api/submissions", body)
        assert refusal(refused) == (409, "release_integrity")

        space.studio.put("release", release_id, "lab", release)
        assert space["requester"].post("/api/submissions", body).status_code == 202
        record = space.studio.get("release_governance", release_id, "lab")
        space.studio.put(
            "release_governance", release_id, "lab", {**record, "release_digest": "0" * 64}
        )
        assert refusal(space["requester"].post("/api/submissions", body)) == (
            409,
            "release_inactive",
        )


def test_run_route_returns_only_an_exact_retry_on_a_suspended_version(tmp_path):
    from studio_tests.security_fixtures import enroll_test_principal, publish_active

    studio = Studio(tmp_path / "runs.sqlite")
    try:
        studio.put(
            "principal", "second", "lab", {"enabled": True, "permissions": ["read", "submit"]}
        )
        app = create_app(studio)
        with TestClient(app) as author, TestClient(app) as second, TestClient(app) as owner:
            enroll_test_principal(author, "author")
            enroll_test_principal(second, "second")
            enroll_test_principal(owner, "publisher")
            clients = {
                name: Client(http)
                for name, http in (("author", author), ("second", second), ("owner", owner))
            }
            release = publish_active(clients["author"], "service-brief", 1)
            assert release["id"]
            original = clients["author"].run(
                release["id"], {"case_id": "CASE-1042"}, key="brief-0001"
            )

            def run(name: str, http: TestClient, key: str, case: str = "CASE-1042"):
                return http.post(
                    "/api/runs",
                    json={
                        "release_id": release["id"],
                        "inputs": {"case_id": case},
                        "idempotency_key": key,
                    },
                    headers={"x-studio-csrf": clients[name].csrf or ""},
                )

            clients["owner"].quarantine(release["id"])
            before = admission_records(studio)
            assert refusal(run("second", second, "brief-0001")) == (409, "release_inactive")
            assert refusal(run("second", second, "brief-0002")) == (409, "release_inactive")
            assert refusal(run("author", author, "brief-0001", "CASE-1043")) == (
                409,
                "release_inactive",
            )
            replay = run("author", author, "brief-0001")
            assert replay.status_code == 201, replay.text
            assert replay.json()["id"] == original["id"]
            assert admission_records(studio) == before

            clients["owner"].restore(release["id"])
            clients["owner"].activate(release["id"])
            assert refusal(run("second", second, "brief-0001")) == (409, "idempotency_conflict")
            assert refusal(run("author", author, "brief-0001", "CASE-1043")) == (
                409,
                "idempotency_conflict",
            )
    finally:
        studio.close()


def permissions(studio: Studio, subject: str) -> set[str]:
    return set(studio.get("principal", subject, "lab")["permissions"])


def forget_role_table(studio: Studio) -> None:
    """Make the store look like one an earlier version wrote, which kept no such record."""
    with studio.db:
        studio.db.execute("DELETE FROM documents WHERE kind='role_table'")


def test_role_records_seeded_by_an_earlier_version_are_upgraded(tmp_path):
    from workflow_studio_server.demo_identities import PERMISSIONS

    earlier = {
        "developer": ["read", "submit"],
        "release-owner": ["read", "approve_tool", "activate"],
    }
    legacy = {
        "author": ["read", "author", "publish", "submit", "synthetic_ledger_write"],
        "publisher": ["read", "publish", "activate", "manage_releases"],
    }
    studio = Studio(tmp_path / "upgraded.sqlite")
    for subject, rights in {**earlier, **legacy}.items():
        studio.put("principal", subject, "lab", {"enabled": True, "permissions": rights})
    forget_role_table(studio)
    studio.close()

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "upgraded")
        for subject in earlier:
            assert permissions(space.studio, subject) == set(PERMISSIONS[subject])
        assert "author_uncertified" in permissions(space.studio, "author")
        assert "author_uncertified" in permissions(space.studio, "publisher")
        release_id, _ = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        space["release-owner"].client.quarantine(release_id)
        assert space["release-owner"].client.restore(release_id)["status"] == "published"


def test_role_records_changed_by_hand_are_left_alone(tmp_path):
    changed = {
        "release-owner": ["read", "approve_tool"],
        "developer": ["read", "submit", "review"],
        "author": ["read", "author", "publish", "submit"],
        "publisher": ["read", "publish", "activate"],
    }
    studio = Studio(tmp_path / "changed.sqlite")
    for subject, rights in changed.items():
        studio.put("principal", subject, "lab", {"enabled": True, "permissions": rights})
    forget_role_table(studio)
    studio.close()

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "changed")
        for subject, rights in changed.items():
            assert space.studio.get("principal", subject, "lab") == {
                "enabled": True,
                "permissions": rights,
            }


def test_a_release_without_verifiable_governance_is_listed_without_a_status(tmp_path):
    from studio_tests.test_review_status import pricing_release

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "listed")
        broken, _ = supplier_release(space)
        intact = pricing_release(space)
        with space.studio.lock, space.studio.db:
            space.studio.db.execute(
                "DELETE FROM documents WHERE kind='release_governance' AND id=? AND team='lab'",
                (broken,),
            )

        listed = space["requester"].get("/api/releases")
        assert listed.status_code == 200, listed.text
        items = {item["id"]: item for item in listed.json()}
        assert set(items) == {broken, intact}
        assert "status" not in items[broken]
        assert set(items[broken]) == {"id", "workflow_id", "version", "digest", "created_at"}
        assert items[intact]["status"] == "active"
        # Every route that reads or changes the version still refuses it.
        governance = space["requester"].get(f"/api/releases/{broken}/governance")
        assert refusal(governance) == (409, "release_inactive")
        quarantine = space["release-owner"].post(f"/api/releases/{broken}/quarantine")
        assert refusal(quarantine) == (409, "release_inactive")


def test_role_upgrade_runs_once_and_never_restores_revoked_rights(tmp_path):
    from workflow_studio_server.demo_identities import PERMISSIONS

    studio = Studio(tmp_path / "once.sqlite")
    studio.put(
        "principal", "developer", "lab", {"enabled": True, "permissions": ["read", "submit"]}
    )
    studio.put(
        "principal",
        "author",
        "lab",
        {
            "enabled": True,
            "permissions": ["read", "author", "publish", "submit", "synthetic_ledger_write"],
        },
    )
    forget_role_table(studio)
    studio.close()

    studio = Studio(tmp_path / "once.sqlite")
    try:
        assert "author_uncertified" in permissions(studio, "author")
        seed_demo(studio, "lab")
        assert permissions(studio, "developer") == set(PERMISSIONS["developer"])
        for right in ("author", "author_uncertified", "author_rule", "publish"):
            studio.revoke("lab", "developer", right, actor="grant_admin")
        studio.revoke("lab", "author", "author_uncertified", actor="grant_admin")
        seed_demo(studio, "lab")
        assert permissions(studio, "developer") == {"read", "submit"}
    finally:
        studio.close()

    studio = Studio(tmp_path / "once.sqlite")
    try:
        seed_demo(studio, "lab")
        assert permissions(studio, "developer") == {"read", "submit"}
        assert "author_uncertified" not in permissions(studio, "author")
    finally:
        studio.close()


def test_a_new_workspace_starts_at_the_current_role_table(tmp_path):
    studio = Studio(tmp_path / "new.sqlite")
    try:
        seed_demo(studio, "lab")
        studio.revoke("lab", "author", "author_uncertified", actor="grant_admin")
        for right in ("author", "author_uncertified", "author_rule", "publish"):
            studio.revoke("lab", "developer", right, actor="grant_admin")
        seed_demo(studio, "lab")
        assert permissions(studio, "developer") == {"read", "submit"}
    finally:
        studio.close()
    studio = Studio(tmp_path / "new.sqlite")
    try:
        assert "author_uncertified" not in permissions(studio, "author")
    finally:
        studio.close()


def test_a_malformed_governance_record_is_refused_everywhere(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "malformed-governance")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        accepted = space["requester"].client.submit_run(release_id, inputs, key="malformed-0001")
        record = space.studio.get("release_governance", release_id, "lab")
        space.studio.put("release_governance", release_id, "lab", {**record, "status": "withdrawn"})

        listed = space["requester"].get("/api/releases")
        assert listed.status_code == 200, listed.text
        (item,) = [item for item in listed.json() if item["id"] == release_id]
        assert "status" not in item

        runs_before = {run["id"] for run in space.studio.items("run", "lab")}
        for key in ("malformed-0001", "malformed-0002"):
            with pytest.raises(StudioRequestError) as refused:
                space["requester"].client.submit_run(release_id, inputs, key=key)
            assert (refused.value.code, refused.value.status_code) == ("release_inactive", 409)
        assert {run["id"] for run in space.studio.items("run", "lab")} == runs_before
        assert space.studio.view("lab", accepted.id)["id"] == accepted.id

        governance = space["requester"].get(f"/api/releases/{release_id}/governance")
        assert (governance.status_code, governance.json()["code"]) == (409, "release_inactive")
        for action in ("activate", "quarantine", "restore"):
            response = space["release-owner"].post(f"/api/releases/{release_id}/{action}")
            assert (response.status_code, response.json()["code"]) == (409, "release_inactive")
        assert space.studio.get("release_governance", release_id, "lab")["status"] == "withdrawn"


def test_an_exact_retry_must_match_the_release_its_run_was_accepted_against(tmp_path):
    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "replay-digest")
        release_id, inputs = supplier_release(space)
        space["release-owner"].client.activate(release_id)
        submit = space["requester"].client.submit_run
        accepted = submit(release_id, inputs, key="replay-digest-01")
        assert submit(release_id, inputs, key="replay-digest-01").id == accepted.id
        run = space.studio.get("run", accepted.id, "lab")
        assert run["status"] == "queued"
        space.studio.put("run", accepted.id, "lab", {**run, "release_digest": "0" * 64})

        with pytest.raises(StudioRequestError) as refused:
            submit(release_id, inputs, key="replay-digest-01")
        assert (refused.value.code, refused.value.status_code) == ("release_integrity", 409)


@pytest.mark.parametrize("replaced", ["stored", "bound"])
def test_an_exact_finance_retry_requires_the_pin_its_run_was_bound_to(tmp_path, replaced):
    from workflow_studio_server import finance, pricing_demo
    from workflow_studio_server.finance_models import CaseUpdate

    from studio_tests.test_review_status import pricing_release

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, f"replay-pin-{replaced}")
        release_id = pricing_release(space)
        inputs = pricing_demo.fresh_input(space.clock(), acr_id="ACR-0400")
        update = CaseUpdate(
            dossier=inputs["dossier"], expected_generation=0, request_key="src-ACR-0400"
        )
        finance.update_case(space.studio, "lab", "requester", "ACR-0400", update)
        submit = space["requester"].client.submit_run
        accepted = submit(release_id, inputs, key="replay-pin-01")
        assert submit(release_id, inputs, key="replay-pin-01").id == accepted.id

        studio = space.studio
        if replaced == "stored":
            saved = studio.get("finance_release", release_id, "lab")
            pin = {**saved["pin"], "evaluator_digest": "0" * 64}
            studio.put("finance_release", release_id, "lab", {**saved, "pin": pin})
        else:
            run = studio.get("run", accepted.id, "lab")
            pin = {**run["_finance"]["pin"], "evaluator_digest": "0" * 64}
            studio.put(
                "run", accepted.id, "lab", {**run, "_finance": {**run["_finance"], "pin": pin}}
            )

        with pytest.raises(StudioRequestError) as refused:
            submit(release_id, inputs, key="replay-pin-01")
        assert (refused.value.code, refused.value.status_code) == (
            "finance_release_untrusted",
            409,
        )


def test_a_finance_run_that_lost_its_binding_is_not_returned_on_a_retry(tmp_path):
    from workflow_studio_server import finance, pricing_demo
    from workflow_studio_server.finance_models import CaseUpdate

    from studio_tests.test_review_status import pricing_release

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "replay-unbound")
        release_id = pricing_release(space)
        inputs = pricing_demo.fresh_input(space.clock(), acr_id="ACR-0410")
        update = CaseUpdate(
            dossier=inputs["dossier"], expected_generation=0, request_key="src-ACR-0410"
        )
        finance.update_case(space.studio, "lab", "requester", "ACR-0410", update)
        submit = space["requester"].client.submit_run
        accepted = submit(release_id, inputs, key="replay-unbound-01")
        run = space.studio.get("run", accepted.id, "lab")
        # The run no longer says it is a Finance run; its verified release still does.
        space.studio.put(
            "run", accepted.id, "lab", {k: v for k, v in run.items() if k != "_finance"}
        )

        with pytest.raises(StudioRequestError) as refused:
            submit(release_id, inputs, key="replay-unbound-01")
        assert refused.value.status_code == 409
        assert refused.value.code.startswith("finance_")


def test_a_role_table_record_no_version_wrote_is_refused(tmp_path):
    from workflow_studio_server.contracts import Denied
    from workflow_studio_server.demo_identities import seed_local_roles

    with ExitStack() as stack:
        space = workspace(tmp_path, stack, "role-table-zero")
        studio = space.studio
        studio.revoke("lab", "developer", "author_uncertified", actor="grant_admin")
        before = permissions(studio, "developer")
        studio.put("role_table", "demo", "lab", {"version": 0})
        with pytest.raises(Denied) as refused:
            seed_local_roles(studio, "lab")
        assert refused.value.code == "integrity_failed"
        assert permissions(studio, "developer") == before
