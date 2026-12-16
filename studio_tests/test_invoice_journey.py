"""Local P04 qualification with fixture people, real API decisions and exported clients."""

import json
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import pytest
from workflow_studio_sdk import Client, ReleaseContract, StudioRequestError, cli
from workflow_studio_sdk.certified_types import canonical
from workflow_studio_sdk.release_comparison import compare_releases
from workflow_studio_server import recording, scope_grants, type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import STUDIO_PERMISSIONS, seed_demo
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests.test_certified_journey import TEAM, Lab, _sign_in

TYPE = "invoice-discrepancy"
OWNER = "release-owner"
WORKFLOW = "invoice-canvas"
KEY = "synthetic-original-key"


@contextmanager
def workspace(path, provider=None):
    with ExitStack() as stack:
        service = Studio(path, key_provider=provider or disposable_store_key())
        stack.callback(service.close)
        seed_demo(service, TEAM)
        codes = {role: f"synthetic-{role}-invoice" for role in STUDIO_PERMISSIONS}
        app = create_app(service, fixture_access={v: (TEAM, k) for k, v in codes.items()})
        yield Lab(service, {role: _sign_in(stack, app, code) for role, code in codes.items()})


def canvas_release(space):
    created = space["analyst"].post(
        f"/api/workflow-types/{TYPE}/workflows",
        json={"id": WORKFLOW, "name": "Synthetic invoice desk", "optional": []},
    )
    assert created.status_code == 201, created.text
    space.qualify_cases(WORKFLOW, created.json()["revision"])
    submitted = space.publish(WORKFLOW, 1)
    assert submitted.status_code == 200, submitted.text
    return submitted.json()


def grant(space, role, *values):
    url = f"/api/access/scope-grants/{TYPE}/{role}"
    response = (
        space[OWNER].put(url, json={"values": list(values)}) if values else space[OWNER].delete(url)
    )
    assert response.status_code == 200, response.text
    assert response.json()["scope"] == "department"


def form(space, release, invoice, key=KEY):
    return space["requester"].post(
        f"/api/releases/{release}/requests",
        json={"form": {"invoice_id": invoice}, "idempotency_key": key},
    )


def decision(review, answer="approve"):
    return {
        "packet_digest": review["packet_digest"],
        "decision": answer,
        "reason": "Checked the three synthetic documents.",
        "idempotency_key": "decision-" + review["packet"]["id"],
    }


def review_run(space, run_id):
    space.work()
    run = space.run(run_id)
    assert run["status"] == "awaiting_review" and run["result"] is None, run["reason"]
    response = space["reviewer"].get(f"/api/reviews/{run['approval']['review_id']}")
    assert response.status_code == 200, response.text
    return response.json()


def decide(space, review, answer):
    url = f"/api/reviews/{review['packet']['id']}/decisions"
    response = space["reviewer"].post(url, json=decision(review, answer))
    assert response.status_code == 200, response.text
    assert response.json()["decision"]["reviewer"] != review["packet"]["submitter"]
    space.work()


@pytest.fixture
def active(tmp_path):
    with workspace(tmp_path / "local.sqlite") as space:
        release = canvas_release(space)
        assert space.activate(release["id"]).status_code == 200
        yield space, release["id"]


def test_only_the_document_department_grants_access_on_either_submission_path(active):
    space, release = active
    ref = space["requester"].get("/api/runs/run_" + "0" * 24)
    assert ref.status_code == 404
    # New roles start empty. A pricing grant with all divisions cannot satisfy this scope.
    scope_grants.change(space.studio, TEAM, OWNER, "pricing-review", "requester", ["*"])
    assert form(space, release, "INV-100").status_code == 404
    grant(space, "requester", "OPS")
    for invoice in ("INV-108", "INV-404"):
        for rejected in (
            form(space, release, invoice),
            space.submit(release, {"invoice_id": invoice}, KEY),
        ):
            assert (rejected.status_code, rejected.json()) == (404, ref.json())
    assert (
        space.submit(release, {"invoice_id": "INV-108", "department": "OPS"}, KEY).status_code
        >= 400
    )
    assert not space.studio.items("type_request", TEAM)
    assert not space.studio.items("run", TEAM)
    grant(space, "requester", "LAB")
    granted = space.submit(release, {"invoice_id": "INV-108"}, KEY)
    assert granted.status_code == 202, granted.text
    grant(space, "reviewer", "*")
    review = review_run(space, granted.json()["id"])
    assert review["packet"]["fields"]["department"] == "LAB"
    grant(space, "reviewer", "OPS")
    assert space["reviewer"].get("/api/reviews").json() == []


def test_request_replay_is_idempotent_and_another_key_cannot_create_a_second_review(active):
    space, release = active
    grant(space, "requester", "OPS")
    grant(space, "developer", "OPS")
    grant(space, "reviewer", "OPS")
    invoice = {"invoice_id": "INV-101"}
    first = form(space, release, "INV-101")
    assert first.status_code == 202, first.text
    run_id = first.json()["id"]
    assert space.submit(release, invoice, KEY).json()["id"] == run_id
    assert space.submit(release, {"invoice_id": "INV-102"}, KEY).status_code == 409
    assert space.submit(release, invoice, "new-duplicate-key").status_code == 409
    other = space["developer"].post(
        "/api/submissions",
        json={
            "inputs": invoice,
            "release_id": release,
            "idempotency_key": "other-caller-key",
        },
    )
    assert other.status_code == 404 and run_id not in other.text
    review = review_run(space, run_id)
    decide(space, review, "approve")
    assert form(space, release, "INV-101", "second-form-key").status_code == 409
    assert form(space, release, "INV-101").json()["result"]["review"] == "approved"
    assert len(space.studio.items("run", TEAM)) == len(space.studio.items("review", TEAM)) == 1
    assert (
        len(space.studio.items("request", TEAM))
        == len(space.studio.items("type_request", TEAM))
        == 1
    )


def test_scope_is_checked_again_for_every_read_decision_and_replay(active):
    space, release = active
    for role in ("requester", "reviewer"):
        grant(space, role, "OPS")
    run_id = form(space, release, "INV-100").json()["id"]
    review = review_run(space, run_id)
    run = space.run(run_id)
    packet = review["packet"]
    assert packet["fields"]["finding"] == "exact_match"
    read = f"/api/runs/{run_id}"
    path = f"/api/reviews/{packet['id']}"
    grant(space, "reviewer", "LAB")
    for url in (
        read,
        read + "/outline",
        read + "/events",
        read + "/evidence/" + run["receipts"]["invoice"],
        path,
        path + "/changes",
        f"/api/review-status/{packet['id']}",
    ):
        response = space["reviewer"].get(url)
        assert response.status_code == 404, (url, response.text)
    assert space["reviewer"].get("/api/runs").json() == []
    assert space["reviewer"].get("/api/reviews").json() == []
    assert space["reviewer"].get("/api/review-status").json() == []
    assert space["auditor"].get(read + "/access-records").status_code == 404
    assert space["reviewer"].post(path + "/decisions", json=decision(review)).status_code == 404
    # Even if the requester also holds the review right and the department, self-review fails.
    recording.principal(
        space.studio,
        TEAM,
        "studio",
        "requester",
        {
            "enabled": True,
            "permissions": ["read", "submit", "review"],
        },
    )
    own = space["requester"].post(path + "/decisions", json=decision(review))
    assert own.status_code == 403 and own.json()["code"] == "independent_reviewer"
    grant(space, "reviewer", "OPS")
    grant(space, "requester")
    assert space["requester"].get(read).status_code == 404
    assert space["requester"].get(f"/api/submissions/by-key/{KEY}").status_code == 404
    assert form(space, release, "INV-100").status_code == 404
    assert space.submit(release, {"invoice_id": "INV-100"}, KEY).status_code == 404
    assert space["reviewer"].post(path + "/decisions", json=decision(review)).status_code == 404
    grant(space, "requester", "*")
    decide(space, review, "approve")
    grant(space, "reviewer")
    assert space["reviewer"].post(path + "/decisions", json=decision(review)).status_code == 404
    grant(space, "auditor", "OPS")
    assert space["auditor"].get(read).json()["result"]["fields"] == packet["fields"]
    assert any(
        row["reader"] == "auditor" for row in space["auditor"].get(read + "/access-records").json()
    )


def test_scope_removed_after_approval_blocks_publication(active):
    space, release = active
    for role in ("requester", "reviewer"):
        grant(space, role, "OPS")
    run_id = form(space, release, "INV-102").json()["id"]
    review = review_run(space, run_id)
    url = f"/api/reviews/{review['packet']['id']}/decisions"
    assert space["reviewer"].post(url, json=decision(review)).status_code == 200
    grant(space, "reviewer", "LAB")
    space.work()
    run = space.run(run_id)
    assert run["status"] == "blocked" and run["result"] is None


def test_both_authoring_paths_freeze_equivalent_definitions_with_separate_owners(
    tmp_path, monkeypatch, capsys
):
    monkeypatch.setenv("STUDIO_CERTIFICATION", "required")
    with workspace(tmp_path / "definitions.sqlite") as space:
        canvas = canvas_release(space)
        developer = Client(space["developer"])
        workflow = "invoice-python"
        draft = developer.create_from_type(TYPE, workflow, "Synthetic Python desk", version=1)
        # Save a separate SDK definition with its own block IDs, including every binding
        # and edge. Canonical equivalence must not rely on the server returning one template.
        spec = draft["spec"]
        names = {node["id"]: f"py-{node['id']}" for node in spec["nodes"]}
        for node in spec["nodes"]:
            node["id"] = names[node["id"]]
            for binding in node["bindings"].values():
                binding["source"] = names.get(binding["source"], binding["source"])
        for edge in spec["edges"]:
            for side in ("source", "target"):
                edge[side] = names[edge[side]]
        rev = developer.save(spec, draft["revision"])["revision"]
        assert rev == 2
        examples = developer.read_cases(workflow, rev)
        tested = developer.run_cases(workflow, rev, examples.cases)
        assert tested.run and all(case["passed"] for case in tested.run.results)
        assert developer.confirm_cases(workflow, tested).ready
        python = developer.submit_for_activation(workflow, rev)
        failed = space.activate(canvas["id"])
        assert failed.status_code == 409 and failed.json()["code"] == "certification_required"
        signed = space[OWNER].post(
            "/api/certifications",
            json={
                "type_id": TYPE,
                "version": 1,
                "process_owner": "synthetic-owner",
                "security_reviewer": "synthetic-reviewer",
                "signed_on": "2026-01-01",
                "filed_at": "synthetic-example-only",
            },
        )
        assert signed.status_code == 200, signed.text
        kind = type_packs.get(TYPE).descriptor
        assert signed.json()["digest"] == kind.pin().digest
        contracts = []
        for release, role in ((canvas, "analyst"), (python, "developer")):
            evidence = developer.read_release_evidence(release["id"])
            assert evidence.run.ran_by == role
            assert len(evidence.run.results) == 10
            assert space.activate(release["id"]).status_code == 200
            contracts.append(developer.get_release_contract(release["id"]))
        left, right = contracts
        assert left.release.workflow_id != right.release.workflow_id
        assert left.release.digest != right.release.digest
        left_spec, right_spec = left.release.material.spec, right.release.material.spec
        assert {n.id for n in left_spec.nodes}.isdisjoint(n.id for n in right_spec.nodes)
        assert left_spec.certified_type == right_spec.certified_type == kind.pin()
        assert left_spec.logic_definitions == right_spec.logic_definitions
        assert left.release.material.operations == right.release.material.operations
        assert canonical(left_spec, kind) == canonical(right_spec, kind)
        assert compare_releases(left, right).status == "breaking"  # a pin cannot change workflows
        baseline, candidate = (tmp_path / name for name in ("baseline.json", "candidate.json"))
        baseline.write_text(left.dumps())
        candidate.write_text(right.dumps())
        assert cli.main(["compare-releases", str(baseline), str(baseline)]) == 0
        assert json.loads(capsys.readouterr().out)["status"] == "compatible"
        assert cli.main(["compare-releases", str(baseline), str(candidate)]) == 2
        assert (
            json.loads(capsys.readouterr().out)["changes"][0]["code"] == "workflow_identity_changed"
        )
        grant(space, "requester", "OPS")
        grant(space, "reviewer", "OPS")
        assert form(space, canvas["id"], "INV-100").status_code == 202
        assert form(space, python["id"], "INV-100", "new-workflow-id").status_code == 409
        returned = form(space, python["id"], "INV-107", "python-request-key").json()["id"]
        packet = review_run(space, returned)
        assert packet["packet"]["fields"]["finding"] == "missing_receipt"
        decide(space, packet, "reject")
        assert space.run(returned)["result"] is None
        assert space.run(returned)["status"] == "rejected"


def exported_observations(space, release):
    """Capture only bytes a scoped requester read through the local synthetic API."""
    for role in ("requester", "reviewer"):
        grant(space, role, "OPS")
    contract = Client(space["developer"]).get_release_contract(release)
    projects = {}
    for language in ("python", "typescript"):
        response = space["developer"].get(
            f"/api/releases/{release}/integration", params={"language": language}
        )
        assert response.status_code == 200, response.text
        projects[language] = files = response.json()["files"]
        assert ReleaseContract.load(files["release-contract.json"]) == contract
        assert json.loads(files["consumer-lock.json"])["release_digest"] == contract.release.digest
        assert json.loads(files["example-input.json"]) == {"invoice_id": "INV-100"}
    module = {}
    exec(compile(projects["python"]["workflow.py"], "workflow.py", "exec"), module)
    client = Client(space["requester"])
    bound = module["bind"](client)
    snapshots = {}
    for invoice, answer in (("INV-100", "approve"), ("INV-107", "reject")):
        handle = bound.submit({"invoice_id": invoice}, request_key=f"invoice-ticket-{invoice}")
        review = review_run(space, handle.id)
        assert not handle.observe(timeout=0).approved
        decide(space, review, answer)
        outcome = bound.reopen(handle.id).observe(timeout=0)
        if answer == "approve":
            assert outcome.approved and outcome.fields == review["packet"]["fields"]
            assert outcome.fields["invoice_unit_cents"] == outcome.fields["po_unit_cents"] == 1000
            malformed = client.get_run(handle.id).model_copy(deep=True)
            malformed.result.fields["received_units"] = "10"
            with patch.object(client, "get_run", return_value=malformed):
                with pytest.raises(StudioRequestError, match="pinned release"):
                    bound.reopen(handle.id).inspect()
        else:
            assert not outcome.approved and outcome.state == "rejected" and outcome.fields is None
        paths = (f"/api/runs/{handle.id}", f"/api/reviews/{review['packet']['id']}")
        snapshots[answer] = {
            "runId": handle.id,
            "responses": {path: space["requester"].get(path).text for path in paths},
        }
    return projects["typescript"]["workflow.ts"], snapshots


def test_exported_client_consumes_an_approval_and_no_result_on_return(active):
    source, snapshots = exported_observations(*active)
    assert source and snapshots["approve"]["runId"] != snapshots["reject"]["runId"]


def test_removing_scope_before_work_prevents_the_first_read(active):
    space, release = active
    grant(space, "requester", "OPS")
    run_id = form(space, release, "INV-103").json()["id"]
    grant(space, "requester")
    space.work()
    grant(space, "requester", "OPS")
    run = space.run(run_id)
    assert run["status"] == "blocked"
    assert run["receipts"] == {} and run["result"] is None


def test_local_demo_grants_only_the_first_named_department_and_preserves_an_explicit_removal(
    active,
):
    space, release = active
    scope_grants.seed_local_records(
        space.studio, TEAM, OWNER, ["requester", "reviewer", "developer"]
    )
    assert form(space, release, "INV-108").status_code == 404
    grant(space, "requester")
    scope_grants.seed_local_records(
        space.studio, TEAM, OWNER, ["requester", "reviewer", "developer"]
    )
    assert form(space, release, "INV-100").status_code == 404
    assert scope_grants.values_for(space.studio, TEAM, "reviewer", TYPE) == {"OPS"}


def test_the_record_claim_and_the_return_survive_a_disposable_store_restart(tmp_path):
    path, provider = tmp_path / "restart.sqlite", disposable_store_key()
    with workspace(path, provider) as space:
        release = canvas_release(space)["id"]
        assert space.activate(release).status_code == 200
        for role in ("requester", "reviewer"):
            grant(space, role, "OPS")
        run_id = form(space, release, "INV-103").json()["id"]
        decide(space, review_run(space, run_id), "reject")
    with workspace(path, provider) as reopened:
        retry = form(reopened, release, "INV-103").json()
        assert retry["id"] == run_id and retry["status"] == "rejected" and retry["result"] is None
        duplicate = form(reopened, release, "INV-103", "another-ticket-key")
        assert duplicate.status_code == 409 and duplicate.json()["code"] == "idempotency_conflict"
        assert len(reopened.studio.items("run", TEAM)) == 1


def test_a_missing_exact_resolver_cannot_expose_a_record_or_replay_it(active, monkeypatch):
    from studio_tests.certified_support import offer

    space, release = active
    grant(space, "requester", "OPS")
    grant(space, "reviewer", "OPS")
    invoice = {"invoice_id": "INV-100"}
    run_id = space.submit(release, invoice, KEY).json()["id"]
    review = review_run(space, run_id)
    offer(monkeypatch)
    assert space["requester"].get(f"/api/runs/{run_id}").status_code == 404
    assert space["reviewer"].get(f"/api/reviews/{review['packet']['id']}").status_code == 404
    assert space.submit(release, invoice, KEY).status_code == 404
    assert space["requester"].get("/api/runs").json() == []


def test_a_source_change_cannot_continue_the_request_after_scope_removal(active):
    from workflow_studio_server import versions
    from workflow_studio_server.contracts import Denied

    space, release = active
    grant(space, "requester", "OPS")
    grant(space, "reviewer", "OPS")
    run_id = form(space, release, "INV-104").json()["id"]
    review_run(space, run_id)
    grant(space, "requester", "LAB")
    with pytest.raises(Denied) as refusal, space.studio.joined():
        run = space.studio.get("run", run_id, TEAM)
        versions._continue(
            space.studio, TEAM, run, [{"operation_id": "invoice", "before": "1", "after": "2"}]
        )
    assert refusal.value.code == "unavailable"
    assert len(space.studio.items("run", TEAM)) == 1


def test_source_admission_does_not_leave_a_partial_form_record(tmp_path):
    from studio_tests import test_pricing_v2_release_journey as pricing

    with workspace(tmp_path / "source.sqlite") as space:
        release, _ = pricing._release(space.studio, space.__getitem__)
        response = space["requester"].post(
            f"/api/releases/{release}/requests",
            json={"form": {"request_id": pricing.DOCUMENT_CASE.acr_id}, "idempotency_key": KEY},
        )
        assert (
            response.status_code == 409 and response.json()["code"] == "pricing_v2_admission_only"
        )
        assert space.studio.items("type_request", TEAM) == []


@pytest.mark.parametrize("stage", ["before_dispatch", "after_commit"])
def test_in_flight_revocation_stops_the_next_read_or_review(active, monkeypatch, stage):
    space, release = active
    grant(space, "requester", "OPS")
    run_id = form(space, release, "INV-105").json()["id"]
    target = "invoice" if stage == "before_dispatch" else "match"

    def remove(current, _, node=""):
        if (current, node) == (stage, target):
            scope_grants.change(space.studio, TEAM, OWNER, TYPE, "requester", [])

    with patch.object(space.studio, "invoke", wraps=space.studio.invoke) as reads:
        monkeypatch.setattr(space.studio, "_boundary", remove)
        space.work()
        assert reads.call_count == (0 if stage == "before_dispatch" else 3)
    assert space.studio.get("run", run_id, TEAM)["status"] == "blocked"
    assert not space.studio.items("review", TEAM)


def test_scoped_operations_require_the_complete_frozen_pack(active):
    from workflow_studio_server.contracts import Denied

    space, release_id = active
    grant(space, "requester", "OPS")
    inputs = {"invoice_id": "INV-100"}

    def require(release):
        return scope_grants.require_record(
            space.studio, TEAM, "requester", release, inputs, new=True
        )

    assert require(space.studio.release(TEAM, release_id))
    for operation in type_packs.get(TYPE).operations:
        release = space.studio.release(TEAM, release_id)
        release["material"]["operations"][operation.id]["label"] = "Different approval"
        with pytest.raises(Denied) as refusal:
            require(release)
        assert refusal.value.code == "unavailable"
    copied = space.studio.release(TEAM, release_id)
    del copied["material"]["certified_type"]
    del copied["material"]["spec"]["certified_type"]
    with pytest.raises(Denied):
        require(copied)


if __name__ == "__main__":
    # Optional offline TypeScript proof. Write a fresh project inside the lane's scratch area.
    destination = Path(".demo-tmp/invoice-client")
    destination.mkdir(parents=True)
    with (
        TemporaryDirectory(dir=destination) as directory,
        workspace(Path(directory) / "proof.sqlite") as local,
    ):
        released = canvas_release(local)
        assert local.activate(released["id"]).status_code == 200
        module, captures = exported_observations(local, released["id"])
    (destination / "workflow.ts").write_text(module)
    (destination / "captures.json").write_text(json.dumps(captures))
    (destination / "package.json").write_text('{"type":"module"}')
