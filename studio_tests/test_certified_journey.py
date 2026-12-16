"""The second certified type gets the pricing review's safety by its type, over the HTTP API.

Every step is taken by the demo role that takes it in the product: an analyst builds and
publishes, a release owner approves parts and activates, a requester submits and a reviewer
decides. The pack's parts are installed by two other people before anyone starts.
"""

import json
from collections.abc import Iterator
from contextlib import ExitStack
from dataclasses import replace
from typing import Any

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import validation as sdk_validation
from workflow_studio_sdk.bundles import WorkflowBundle
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_server import custom_logic, pricing_demo, type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied, Workflow, digest
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.model_adapter import Reply, ScriptedAdapter
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type
from studio_tests.pricing_fixtures import qualify_pricing_draft

TEAM = "lab"
TYPE = sample_type.TYPE
MODEL = sample_type.MODEL
BRIEF = MODEL.fixture_response["brief"]
CATALOG = {MODEL.id: MODEL}


class Refusing:
    def invoke(self, operation_id, inputs):
        return Reply("refused", None, "synthetic-model", "synthetic-model")


class Unavailable:
    def invoke(self, operation_id, inputs):
        raise TimeoutError("The synthetic model did not answer.")


class Malformed:
    def invoke(self, operation_id, inputs):
        return Reply("candidate", {"brief": 42}, "synthetic-model", "synthetic-model")


class Lab:
    def __init__(self, studio: Studio, clients: dict[str, TestClient]) -> None:
        self.studio, self.clients = studio, clients

    def __getitem__(self, role: str) -> TestClient:
        return self.clients[role]

    def save(self, document: dict[str, Any], revision: int = 0, role: str = "analyst") -> Any:
        route = "logic/workflows" if document.get("schema_version") == 4 else "workflows"
        return self[role].put(
            f"/api/{route}/{document['id']}", json={"spec": document, "revision": revision}
        )

    def publish(self, workflow_id: str, revision: int, role: str = "analyst") -> Any:
        return self[role].post(f"/api/workflows/{workflow_id}/publish", json={"revision": revision})

    def activate(self, release_id: str) -> Any:
        return self["release-owner"].post(f"/api/releases/{release_id}/activate", json={})

    def submit(self, release_id: str, inputs: dict[str, Any], key: str) -> Any:
        body = {"release_id": release_id, "inputs": inputs, "idempotency_key": key}
        return self["requester"].post("/api/submissions", json=body)

    def work(self) -> None:
        for _ in range(20):
            if not self.studio.work_next():
                return

    def run(self, run_id: str) -> dict[str, Any]:
        response = self["requester"].get(f"/api/runs/{run_id}")
        assert response.status_code == 200, response.text
        result: dict[str, Any] = response.json()
        return result

    def qualify_cases(self, workflow_id: str, revision: int) -> None:
        path = f"/api/workflows/{workflow_id}/cases"
        current = self["analyst"].get(path, params={"revision": revision})
        assert current.status_code == 200, current.text
        tested = self["analyst"].post(
            f"{path}/test", json={"revision": revision, "cases": current.json()["cases"]}
        )
        assert tested.status_code == 200, tested.text
        state = tested.json()
        confirmed = self["analyst"].post(
            f"{path}/confirm",
            json={
                "revision": revision,
                "results_digest": state["run"]["results_digest"],
                "summary_digest": state["summary"]["digest"],
            },
        )
        assert confirmed.status_code == 200 and confirmed.json()["ready"], confirmed.text

    def released(self, document: dict[str, Any]) -> dict[str, Any]:
        saved = self.save(document)
        assert saved.status_code == 200, saved.text
        revision = saved.json()["revision"]
        self.qualify_cases(document["id"], revision)
        published = self.publish(document["id"], revision)
        assert published.status_code == 200, published.text
        release: dict[str, Any] = published.json()
        return release

    def active(self, document: dict[str, Any]) -> dict[str, Any]:
        release = self.released(document)
        activated = self.activate(release["id"])
        assert activated.status_code == 200, activated.text
        return release

    def to_review(self, release: dict[str, Any], key: str) -> tuple[dict[str, Any], Any]:
        inputs = {"age_minutes": 10, "severity": "normal", "contract_tier": "standard"}
        submitted = self.submit(release["id"], inputs, key)
        assert submitted.status_code == 202, submitted.text
        self.work()
        run = self.run(submitted.json()["id"])
        assert run["status"] == "awaiting_review", run
        review = self["reviewer"].get(f"/api/reviews/{run['approval']['review_id']}")
        assert review.status_code == 200, review.text
        return run, review.json()


def _sign_in(stack: ExitStack, app: Any, code: str) -> TestClient:
    client = stack.enter_context(TestClient(app))
    client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
    signed = client.post("/api/session/identity", json={"access_code": code})
    assert signed.status_code == 200, signed.text
    client.headers["x-studio-csrf"] = signed.json()["csrf"]
    return client


@pytest.fixture
def open_lab(tmp_path, monkeypatch) -> Iterator[Any]:
    """Open a demo workspace that offers the ticket type, with a chosen model adapter."""
    sample_type.offer(monkeypatch)
    with ExitStack() as stack:

        def opened(adapter: Any = None, name: str = "journey") -> Lab:
            studio = Studio(
                tmp_path / f"{name}.sqlite",
                key_provider=disposable_store_key(),
                model_adapter=adapter or ScriptedAdapter(),
            )
            stack.callback(studio.close)
            seed_demo(studio, TEAM)
            type_packs.install(
                studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
            )
            codes = {role: f"synthetic-{role}-journey" for role in PERMISSIONS}
            app = create_app(studio, fixture_access={c: (TEAM, r) for r, c in codes.items()})
            return Lab(studio, {role: _sign_in(stack, app, code) for role, code in codes.items()})

        yield opened


@pytest.fixture
def lab(open_lab) -> Lab:
    built: Lab = open_lab()
    return built


def _refused(response: Any, status: int, code: str) -> dict[str, Any]:
    assert (response.status_code, response.json()["code"]) == (status, code), response.text
    body: dict[str, Any] = response.json()
    return body


def _decide(lab: Lab, review: dict[str, Any], decision: str = "approve") -> None:
    body = {
        "packet_digest": review["packet_digest"],
        "decision": decision,
        "reason": "Checked against the synthetic ticket.",
        "idempotency_key": f"decision-{review['packet']['id']}",
    }
    decided = lab["reviewer"].post(f"/api/reviews/{review['packet']['id']}/decisions", json=body)
    assert decided.status_code == 200, decided.text


def _texts(value: Any) -> list[str]:
    if isinstance(value, dict):
        return [text for item in value.values() for text in _texts(item)]
    if isinstance(value, list):
        return [text for item in value for text in _texts(item)]
    return [value] if isinstance(value, str) else []


def _summary_receipt(lab: Lab, run: dict[str, Any]) -> dict[str, Any]:
    response = lab["requester"].get(f"/api/runs/{run['id']}/evidence/{run['receipts']['summary']}")
    assert response.status_code == 200, response.text
    receipt: dict[str, Any] = response.json()
    return receipt


# The certified journey ----------------------------------------------------------------------


def test_a_ticket_review_is_built_released_run_and_reviewed_with_its_draft_kept_out(lab):
    release = lab.active(sample_type.pinned_document())
    assert release["material"]["certified_type"] == TYPE.document()
    assert release["material"]["spec"]["certified_type"] == TYPE.pin().model_dump()
    governance = lab["requester"].get(f"/api/releases/{release['id']}/governance").json()
    assert governance["status"] == "active" and "analyst" in governance["authors"]

    run, review = lab.to_review(release, "ticket-journey-01")
    packet = review["packet"]
    assert packet["fields"]["ai_summary"] == BRIEF
    assert packet["origins"]["ai_summary"] == "ai_draft"
    assert "brief" not in packet["fields"]
    assert _summary_receipt(lab, run)["model"]["status"] == "candidate"

    _decide(lab, review)
    lab.work()
    done = lab.run(run["id"])
    assert done["status"] == "completed", done
    assert set(done["result"]["fields"]) == {"remaining_minutes", "queue", "reason"}
    assert "ai_draft" not in done["result"]["origins"].values()
    assert BRIEF not in _texts(done["result"])


@pytest.mark.parametrize(
    ("adapter", "status"),
    [(Refusing(), "refused"), (Unavailable(), "unavailable"), (Malformed(), "refused")],
    ids=["refused", "unavailable", "malformed"],
)
def test_a_ticket_review_reaches_review_without_a_draft_the_model_did_not_give(
    open_lab, adapter, status
):
    lab = open_lab(adapter)
    release = lab.active(sample_type.pinned_document())
    run, review = lab.to_review(release, f"ticket-{status}-01")
    assert "ai_summary" not in review["packet"]["fields"]
    receipt = _summary_receipt(lab, run)
    assert receipt["model"]["status"] == status and receipt["payload"] == {}
    _decide(lab, review)
    lab.work()
    done = lab.run(run["id"])
    assert done["status"] == "completed" and "ai_draft" not in done["result"]["origins"].values()


def _untyped_brief() -> dict[str, Any]:
    from studio_tests.test_model_operation_approval import _brief_workflow

    return _brief_workflow().model_dump(mode="json")


def test_the_same_refusal_still_stops_a_workflow_no_type_governs(open_lab):
    lab = open_lab(Refusing())
    document = _untyped_brief()
    saved = lab.save(document, role="developer")
    assert saved.status_code == 200, saved.text
    published = lab.publish(document["id"], saved.json()["revision"], role="developer")
    assert published.status_code == 200, published.text
    assert "certified_type" not in published.json()["material"]
    assert lab.activate(published.json()["id"]).status_code == 200
    body = {
        "release_id": published.json()["id"],
        "inputs": document["example_input"],
        "idempotency_key": "untyped-refusal-01",
    }
    run = lab["requester"].post("/api/runs", json=body)
    assert run.status_code == 201, run.text
    assert run.json()["status"] == "blocked"
    assert run.json()["reason"]["code"] == "model_refused" and run.json()["result"] is None


# Refused at publication ---------------------------------------------------------------------


def _without_review(document):
    document["nodes"] = [n for n in document["nodes"] if n["kind"] != "review"]
    document["edges"] = [
        {"source": "calculate", "target": "summary"},
        {"source": "summary", "target": "publish"},
    ]


def _draft_saved(document):
    publish = next(n for n in document["nodes"] if n["kind"] == "publish")
    publish["bindings"]["brief"] = {"source": "summary", "field": "brief"}


def _extra_block(document):
    review = next(n for n in document["nodes"] if n["kind"] == "review")
    document["nodes"].append({**review, "id": "second-review", "label": "Second review"})
    document["edges"].append({"source": "summary", "target": "second-review"})


@pytest.mark.parametrize(
    ("change", "code"),
    [
        (_without_review, "type_block_missing"),
        (_draft_saved, "draft_authority"),
        (_extra_block, "type_block_duplicate"),
    ],
)
def test_a_ticket_review_that_departs_from_its_type_is_refused_at_publication(lab, change, code):
    document = sample_type.pinned_document()
    change(document)
    expected = sdk_validation.validate(Workflow.model_validate(document), CATALOG, types=[TYPE])
    # Without its type the same graph is checked as a plain graph, so the refusal is the type's.
    plain = sdk_validation.validate_graph(Workflow.model_validate(document), CATALOG)
    assert code in {issue.code for issue in expected} - {issue.code for issue in plain}
    saved = lab.save(document)
    assert saved.status_code == 200, saved.text
    refused = _refused(
        lab.publish(document["id"], saved.json()["revision"]), 422, "invalid_workflow"
    )
    assert refused["message"] == expected[0].message
    assert lab.studio.items("release", TEAM) == []


def _publish_rule_two(lab: Lab) -> None:
    """A developer publishes version 2 of the shipped rule; nobody approves it."""
    second = sample_type.rule(2)
    path = f"/api/logic/definitions/{second.id}"
    body = {
        "revision": 0,
        "visibility": "shared",
        "workflow_id": None,
        "definition": second.definition,
        "case_reasons": {
            case["id"]: "Version 2 allows 45 minutes."
            for case in sample_type.rule(1).definition["cases"]
            if case not in second.definition["cases"]
        },
    }
    saved = lab["developer"].put(path, json=body)
    assert saved.status_code == 200, saved.text
    revision = {"revision": saved.json()["revision"], "digest": second.digest}
    assert lab["developer"].post(f"{path}/test", json=revision).status_code == 200
    published = lab["developer"].post(f"{path}/publish", json=revision)
    assert published.status_code == 200, published.text
    assert published.json() == second.model_dump()
    assert (second.id, 2) not in custom_logic.approved_rules(lab.studio, TEAM)


def test_a_rule_version_nobody_approved_is_refused_at_publication(lab):
    _publish_rule_two(lab)
    document = sample_type.pinned_document(version=2)
    saved = lab.save(document)
    assert saved.status_code == 200, saved.text
    _refused(lab.publish(document["id"], saved.json()["revision"]), 409, "rule_unapproved")
    assert lab.studio.items("release", TEAM) == []


def _withdraw_rule_approval(lab: Lab) -> None:
    rule = sample_type.rule(1)
    with lab.studio.lock, lab.studio.db:
        lab.studio.db.execute(
            "DELETE FROM documents WHERE kind = 'logic_approval' AND team = ? AND id LIKE ?",
            (TEAM, f"%{rule.id}%"),
        )
    assert (rule.id, 1) not in custom_logic.approved_rules(lab.studio, TEAM)


def test_a_release_whose_rule_approval_is_withdrawn_is_refused_at_activation(lab):
    release = lab.released(sample_type.pinned_document())
    _withdraw_rule_approval(lab)
    _refused(lab.activate(release["id"]), 409, "rule_unapproved")
    status = lab["requester"].get(f"/api/releases/{release['id']}/governance").json()["status"]
    assert status == "published"


def test_a_release_whose_rule_approval_is_withdrawn_is_refused_at_admission(lab):
    release = lab.active(sample_type.pinned_document())
    _withdraw_rule_approval(lab)
    inputs = {"age_minutes": 10, "severity": "normal", "contract_tier": "standard"}
    _refused(lab.submit(release["id"], inputs, "ticket-withdrawn-01"), 409, "rule_unapproved")
    assert lab.studio.items("run", TEAM) == []


# Pins ---------------------------------------------------------------------------------------


def test_dropping_the_pin_under_the_same_workflow_id_is_refused(lab):
    document = sample_type.pinned_document()
    saved = lab.save(document)
    assert saved.status_code == 200, saved.text
    unpinned = {key: value for key, value in document.items() if key != "certified_type"}
    _refused(
        lab.save(unpinned, saved.json()["revision"], role="developer"),
        409,
        "certified_type_changed",
    )
    draft = lab.studio.get("draft", document["id"], TEAM)
    assert draft["revision"] == 1 and draft["spec"]["certified_type"] == TYPE.pin().model_dump()


def _older() -> CertifiedType:
    return TYPE.model_copy(update={"label": "Ticket review, first draft"})


def _unknown() -> CertifiedType:
    return TYPE.model_copy(update={"id": "unknown-review"})


@pytest.mark.parametrize("kind", [_older, _unknown], ids=["older", "unknown"])
def test_a_pin_the_studio_does_not_offer_is_refused_on_save_and_publish(lab, kind):
    pin = kind().pin()
    assert pin != TYPE.pin()
    document = {**sample_type.pinned_document(), "certified_type": pin.model_dump()}
    _refused(lab.save(document), 422, "certified_type_unavailable")
    assert lab.studio.get("draft", document["id"], TEAM, required=False) is None
    # A draft that was saved under the offered pin and then edited in the store is refused
    # when it is published, never treated as uncertified.
    saved = lab.save(sample_type.pinned_document())
    assert saved.status_code == 200, saved.text
    draft = lab.studio.get("draft", document["id"], TEAM)
    draft["spec"]["certified_type"] = pin.model_dump()
    lab.studio.put("draft", document["id"], TEAM, draft)
    _refused(lab.publish(document["id"], draft["revision"]), 422, "certified_type_unavailable")


def _bundle(document: dict[str, Any], kind: CertifiedType | None) -> dict[str, Any]:
    spec = Workflow.model_validate(document)
    bundle: dict[str, Any] = json.loads(
        WorkflowBundle.build(spec, [MODEL], [], certified_type=kind).dumps()
    )
    return bundle


def test_an_import_carries_and_keeps_only_a_definition_the_studio_offers(lab):
    document = {**sample_type.pinned_document(), "id": "imported-tickets"}
    offered = _bundle(document, TYPE)
    preview = lab["developer"].post("/api/logic/import/preview", json={"document": offered})
    assert preview.status_code == 200, preview.text
    assert preview.json()["valid"] and preview.json()["workflow"]["certified_type"]
    imported = lab["developer"].post("/api/logic/import", json={"document": offered})
    assert imported.status_code == 201, imported.text
    draft = lab.studio.get("draft", document["id"], TEAM)
    assert draft["spec"]["certified_type"] == TYPE.pin().model_dump()
    exported = lab["analyst"].get(f"/api/workflows/{document['id']}/bundle")
    assert exported.status_code == 200, exported.text
    assert exported.json()["content"]["certified_type"] == TYPE.document()

    older = _older()
    stale = {**document, "id": "stale-tickets", "certified_type": older.pin().model_dump()}
    for route in ("/api/logic/import/preview", "/api/logic/import"):
        response = lab["developer"].post(route, json={"document": _bundle(stale, older)})
        _refused(response, 422, "certified_type_unavailable")
    assert lab.studio.get("draft", "stale-tickets", TEAM, required=False) is None


def test_an_analyst_still_cannot_save_an_uncertified_workflow(lab):
    document = {
        key: value
        for key, value in sample_type.pinned_document().items()
        if key != "certified_type"
    }
    _refused(lab.save(document), 403, "uncertified_workflow")
    assert lab.studio.get("draft", document["id"], TEAM, required=False) is None


# The pricing review is unchanged ------------------------------------------------------------

# The release digest each pricing variant had before workflows could carry a type.
PRICING_DIGESTS = {
    True: "f6b9c8c510ceb686a9cfcc71fa0f3cce570c1a74554d32ff22ab2d57b7eccd50",
    False: "25b62b97e8616516addfe8e5d2fa043d2720a457de948034bbd5676b75ee5dd1",
}


@pytest.mark.parametrize("include_summary", [True, False], ids=["with-summary", "without"])
def test_a_pricing_release_carries_no_type_and_keeps_its_digest(lab, include_summary):
    spec = pricing_demo.workflow(include_summary=include_summary)
    saved = lab.save(spec.model_dump(mode="json"))
    assert saved.status_code == 200, saved.text
    qualify_pricing_draft(lab.studio, saved.json()["revision"])
    published = lab.publish(spec.id, saved.json()["revision"])
    assert published.status_code == 200, published.text
    release = published.json()
    assert "certified_type" not in release["material"]
    assert "certified_type" not in release["material"]["spec"]
    assert release["digest"] == digest(release["material"])
    assert release["digest"] == PRICING_DIGESTS[include_summary]


def test_an_import_that_drops_the_pin_under_the_same_workflow_id_is_refused(lab):
    document = sample_type.pinned_document()
    assert lab.save(document).status_code == 200
    unpinned = {key: value for key, value in document.items() if key != "certified_type"}
    for route in ("/api/logic/import/preview", "/api/logic/import"):
        response = lab["developer"].post(route, json={"document": _bundle(unpinned, None)})
        # A preview writes nothing and gives the refusal the import would give.
        _refused(response, 409, "certified_type_changed")
    draft = lab.studio.get("draft", document["id"], TEAM)
    assert draft["spec"]["certified_type"] == TYPE.pin().model_dump()


def test_a_workflow_no_type_governs_never_consults_rule_approval(lab):
    _publish_rule_two(lab)
    document = {
        key: value
        for key, value in sample_type.pinned_document(version=2).items()
        if key != "certified_type"
    }
    document["id"] = "uncertified-tickets"
    saved = lab.save(document, role="developer")
    assert saved.status_code == 200, saved.text
    published = lab.publish(document["id"], saved.json()["revision"], role="developer")
    assert published.status_code == 200, published.text
    assert lab.activate(published.json()["id"]).status_code == 200


def test_the_type_s_own_access_rule_is_asked_at_publication_submission_and_review(
    tmp_path, monkeypatch
):
    asked: list[tuple[str, str]] = []

    def authorize(service, team, actor, permission):
        asked.append((actor, permission))
        if actor == "reviewer" and permission == "review":
            raise Denied("ticket_role_denied", "This person cannot review tickets.", 403)

    pack = replace(sample_type.PACK, authorize=authorize)
    found, pinned = type_packs._registry()
    registry = ((*found, pack), {**pinned, TYPE.pin(): pack})
    monkeypatch.setattr(type_packs, "_registry", lambda: registry)
    with ExitStack() as stack:
        studio = Studio(tmp_path / "hook.sqlite", key_provider=disposable_store_key())
        stack.callback(studio.close)
        seed_demo(studio, TEAM)
        type_packs.install(studio, TEAM, pack, author="developer", approver="release-owner")
        codes = {role: f"synthetic-{role}-hook" for role in PERMISSIONS}
        app = create_app(studio, fixture_access={c: (TEAM, r) for r, c in codes.items()})
        lab = Lab(studio, {role: _sign_in(stack, app, code) for role, code in codes.items()})
        release = lab.active(sample_type.pinned_document())
        run, review = lab.to_review(release, "ticket-hook-01")
        body = {
            "packet_digest": review["packet_digest"],
            "decision": "approve",
            "reason": "Checked against the synthetic ticket.",
            "idempotency_key": "decision-hook-01",
        }
        decided = lab["reviewer"].post(
            f"/api/reviews/{review['packet']['id']}/decisions", json=body
        )
        _refused(decided, 403, "ticket_role_denied")
        assert lab.run(run["id"])["status"] == "awaiting_review"
    assert asked == [
        ("analyst", "read"),
        ("analyst", "author"),
        ("analyst", "author"),
        ("analyst", "author"),
        ("analyst", "publish"),
        ("release-owner", "read"),
        # Admission plus the worker's dispatch and receipt authority checks.
        *[("requester", "submit")] * 5,
        ("requester", "read"),
        ("reviewer", "read"),
        ("reviewer", "read"),
        ("reviewer", "review"),
        ("requester", "read"),
    ]
