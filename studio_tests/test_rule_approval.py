"""Rule version authoring, independent approval and shipped rules."""

from contextlib import ExitStack

import pytest
from fastapi.testclient import TestClient
from workflow_studio_server import custom_logic
from workflow_studio_server.api import create_app
from workflow_studio_server.contracts import Denied
from workflow_studio_server.demo_identities import PERMISSIONS, seed_demo
from workflow_studio_server.runtime import Studio

from examples.custom_logic import fixtures as logic_fixtures
from studio_tests.certified_support import offer
from studio_tests.sample_type import rule
from studio_tests.test_pricing_hosted import DEVELOPER
from studio_tests.test_pricing_hosted import studio as hosted_studio  # noqa: F401

RULE = rule(1)
PATH = f"/api/logic/definitions/{RULE.id}"
APPROVAL = f"{PATH}/versions/1/approval"


@pytest.fixture
def lab(tmp_path, monkeypatch):
    # These tests count every rule in the workspace, so the offered types are fixed here.
    offer(monkeypatch)
    with ExitStack() as stack:
        studio = Studio(tmp_path / "rules.sqlite")
        stack.callback(studio.close)
        seed_demo(studio, "lab")
        roles = {*PERMISSIONS, "rule-owner", "approver"}
        codes = {r: f"synthetic-role-access-{r}" for r in roles}
        app = create_app(studio, fixture_access={code: ("lab", r) for r, code in codes.items()})
        clients = {}
        for role, code in codes.items():
            client = stack.enter_context(TestClient(app))
            client.headers["x-studio-csrf"] = client.get("/api/session").json()["csrf"]
            signed = client.post("/api/session/identity", json={"access_code": code})
            assert signed.status_code == 200, signed.text
            client.headers["x-studio-csrf"] = signed.json()["csrf"]
            clients[role] = client
        yield studio, clients


def save_body(private=False):
    return {
        "revision": 0,
        "visibility": "private" if private else "shared",
        "workflow_id": "tickets" if private else None,
        "definition": RULE.definition,
        "case_reasons": {},
    }


def publish(client, private=False):
    saved = client.put(PATH, json=save_body(private))
    assert saved.status_code == 200, saved.text
    revision = {"revision": 1, "digest": RULE.digest}
    tested = client.post(f"{PATH}/test", json=revision)
    assert tested.status_code == 200 and tested.json()["passed"], tested.text
    published = client.post(f"{PATH}/publish", json=revision)
    assert published.status_code == 200, published.text
    assert published.json() == RULE.model_dump()


def test_rule_owner_and_developer_can_write(lab):
    studio, clients = lab
    publish(clients["rule-owner"])
    assert clients["rule-owner"].get("/api/session").json()["roles"] == ["Rule owner"]
    definition = {**RULE.definition, "id": "another-rule"}
    saved = clients["developer"].put(
        "/api/logic/definitions/another-rule", json={**save_body(), "definition": definition}
    )
    assert saved.status_code == 200, saved.text


@pytest.mark.parametrize("role", ["analyst", "reviewer", "requester"])
def test_rule_writes_require_rule_authoring(lab, role):
    studio, clients = lab
    client = clients[role]
    revision = {"revision": 1, "digest": RULE.digest}
    for response in (
        client.put(PATH, json=save_body()),
        client.post(f"{PATH}/test", json=revision),
        client.post(f"{PATH}/publish", json=revision),
        client.post("/api/logic/workflows/tickets/qualify", json={"revision": 1}),
    ):
        assert (response.status_code, response.json()["code"]) == (403, "permission_denied")
    assert studio.items("logic_draft", "lab") == []


def counts(studio):
    return tuple(
        len(studio.items(k, "lab", -1))
        for k in ("logic_version", "logic_approval", "security_audit")
    )


def expect(response, status, code):
    assert (response.status_code, response.json().get("code")) == (status, code), response.text


def test_approval_checks_the_reader_author_and_digest_before_any_write(lab):
    studio, clients = lab
    owner = clients["rule-owner"]
    release = clients["release-owner"]
    publish(owner, private=True)
    studio.grant("lab", "rule-owner", "approve_tool", actor="grant_admin")
    start = counts(studio)
    for client, path, status, code, digest in (
        (owner, APPROVAL, 403, "independent_approver_required", RULE.digest),
        (release, APPROVAL, 404, "unavailable", RULE.digest),
        (release, APPROVAL.replace("/1/", "/2/"), 404, "unavailable", RULE.digest),
    ):
        expect(client.post(path, json={"digest": digest}), status, code)
        assert counts(studio) == start
    assert release.get("/api/logic/approvals").json() == []
    expect(release.get(APPROVAL), 404, "unavailable")
    shared = owner.put(PATH, json={**save_body(), "revision": 1})
    assert shared.status_code == 200
    assert (
        owner.post(f"{PATH}/publish", json={"revision": 2, "digest": RULE.digest}).status_code
        == 200
    )
    expect(release.post(APPROVAL, json={"digest": "0" * 64}), 409, "rule_approval_mismatch")
    expect(
        clients["reviewer"].post(APPROVAL, json={"digest": RULE.digest}), 403, "permission_denied"
    )
    assert counts(studio) == start


def test_hosted_author_cannot_switch_roles_to_approve(hosted_studio):  # noqa: F811
    studio, _, sign_in = hosted_studio
    publish(sign_in(DEVELOPER, "RuleOwner"))
    start = counts(studio)
    release = sign_in(DEVELOPER, "ReleaseOwner")
    expect(
        release.post(APPROVAL, json={"digest": RULE.digest}), 403, "independent_approver_required"
    )
    assert counts(studio) == start
    context = release.get("/api/logic/approvals?include_context=true").json()[0]
    assert context["is_author"] and context["shared"]


def test_first_approval_stands_and_all_readers_see_it(lab, monkeypatch):
    studio, clients = lab
    publish(clients["rule-owner"])
    monkeypatch.setattr(studio, "clock", lambda: "2026-11-11T11:11:11+00:00")
    first = clients["release-owner"]
    pending = {
        "logic_id": RULE.id,
        "version": 1,
        "digest": RULE.digest,
        "status": "unapproved",
        "approved_by": None,
        "approved_at": None,
    }
    assert first.get(APPROVAL).json() == pending
    assert first.get("/api/logic/approvals").json() == [pending]
    start = counts(studio)
    response = first.post(APPROVAL, json={"digest": RULE.digest})
    assert response.status_code == 200, response.text
    entry = response.json()
    assert entry == {
        **pending,
        "status": "approved",
        "approved_by": "release-owner",
        "approved_at": studio.clock(),
    }
    assert clients["approver"].post(APPROVAL, json={"digest": RULE.digest}).json() == entry
    assert clients["requester"].get(APPROVAL).json() == entry
    assert clients["requester"].get("/api/logic/approvals").json() == [entry]
    assert counts(studio) == (start[0], start[1] + 1, start[2] + 1)
    assert any(
        a["action"] == "approve_rule"
        and a["digest"] == RULE.digest
        and a["actor"] == "release-owner"
        for a in studio.items("security_audit", "lab")
    )


def install(studio, frozen=RULE, author="rule-owner", approver="release-owner"):
    custom_logic.install_version(studio, "lab", frozen, author=author, approver=approver)


def test_shipped_rules_are_shared_qualified_and_idempotent(lab):
    studio, clients = lab
    for number in (1, 2):
        expected = rule(number)
        install(studio, expected)
        start = counts(studio)
        install(studio, expected)
        assert counts(studio) == start
        assert clients["requester"].get(f"{PATH}/versions/{number}").json() == expected.model_dump()
        entry = studio.get("logic_version", f"{RULE.id}:{number}", "lab")
        assert entry["acl"] == {"owner": "rule-owner", "visibility": "shared", "workflow_id": None}
        assert entry["attestation"]["digest"] == expected.digest
    assert custom_logic.approved_rules(studio, "lab") == {
        (RULE.id, n): rule(n).digest for n in (1, 2)
    }
    start = counts(studio)
    with pytest.raises(Denied, match="logic_conflict"):
        install(studio, rule(2).model_copy(update={"version": 1}))
    assert counts(studio) == start


def test_shipped_rules_check_both_principals_and_qualification_before_writing(lab):
    studio, _ = lab
    studio.grant("lab", "rule-owner", "approve_tool", actor="grant_admin")
    for author, approver, code in (
        ("rule-owner", "rule-owner", "independent_approver_required"),
        ("analyst", "release-owner", "permission_denied"),
        ("rule-owner", "reviewer", "permission_denied"),
    ):
        start = counts(studio)
        with pytest.raises(Denied) as denied:
            install(studio, author=author, approver=approver)
        assert denied.value.code == code
        assert counts(studio) == start
    from workflow_studio_sdk.logic_contract import FrozenLogic, definition_digest

    invalid = {**RULE.definition, "cases": []}
    pin = FrozenLogic.model_validate(
        {**RULE.model_dump(), "definition": invalid, "digest": definition_digest(invalid)}
    )
    with pytest.raises(Denied) as denied:
        install(studio, pin)
    assert denied.value.code == "case_failure"
    assert counts(studio) == start


@pytest.mark.parametrize("change", [{"digest": "0" * 64}, {"approved_by": "rule-owner"}])
def test_approved_lookup_skips_invalid_approvals(lab, change):
    studio, clients = lab
    publish(clients["rule-owner"])
    assert custom_logic.approved_rules(studio, "lab") == {}
    clients["release-owner"].post(APPROVAL, json={"digest": RULE.digest}).raise_for_status()
    key = f"{RULE.id}:1"
    bad = {**studio.get("logic_approval", key, "lab"), **change}
    studio.put("logic_approval", key, "lab", bad)
    assert custom_logic.approved_rules(studio, "lab") == {}
    assert studio.get("logic_approval", key, "lab") == bad


def test_uncertified_workflow_runs_with_an_unapproved_rule(lab):
    studio, clients = lab
    publish(clients["rule-owner"])
    spec = logic_fixtures.workflow("uncertified-tickets", RULE.model_dump())
    dev = clients["developer"]
    saved = dev.put("/api/logic/workflows/uncertified-tickets", json={"spec": spec, "revision": 0})
    assert saved.status_code == 200, saved.text
    response = dev.post("/api/workflows/uncertified-tickets/publish", json={"revision": 1})
    assert response.status_code == 200, response.text
    release = response.json()["id"]
    clients["release-owner"].post(f"/api/releases/{release}/activate").raise_for_status()
    from workflow_studio_sdk import Client

    accepted = Client(clients["requester"]).submit_run(
        release, spec["example_input"], key="unapproved-ticket-01"
    )
    assert studio.work_next()
    assert clients["requester"].get(f"/api/runs/{accepted.id}").json()["status"] == "completed"


def test_a_shipped_rule_already_stored_must_belong_to_the_named_author(lab):
    studio, clients = lab
    publish(clients["rule-owner"])
    studio.grant("lab", "rule-owner", "approve_tool", actor="grant_admin")
    # Naming someone else as the author would let the rule's own author be recorded as approver.
    start = counts(studio)
    with pytest.raises(Denied) as denied:
        install(studio, author="developer", approver="rule-owner")
    assert denied.value.code == "logic_conflict"
    assert counts(studio) == start and custom_logic.approved_rules(studio, "lab") == {}
    # Once a second person has approved it, a call naming the wrong author is still refused.
    clients["release-owner"].post(APPROVAL, json={"digest": RULE.digest}).raise_for_status()
    start = counts(studio)
    with pytest.raises(Denied) as denied:
        install(studio, author="developer", approver="approver")
    assert denied.value.code == "logic_conflict"
    assert counts(studio) == start
    assert studio.get("logic_approval", f"{RULE.id}:1", "lab")["approved_by"] == "release-owner"
    install(studio, author="rule-owner", approver="approver")  # the true author: nothing to do
    assert counts(studio) == start


def test_a_workflow_import_cannot_stage_a_rule_without_the_right_to_write_rules(lab):
    studio, _ = lab
    studio.put(
        "principal",
        "importer",
        "lab",
        {"enabled": True, "permissions": ["read", "author", "author_uncertified", "publish"]},
    )
    spec = custom_logic.Workflow.model_validate(
        logic_fixtures.workflow("imported-tickets", RULE.model_dump())
    )
    with pytest.raises(Denied) as denied:
        custom_logic.prepare_import(studio, "lab", "importer", spec)
    assert denied.value.code == "permission_denied"
    assert studio.items("logic_draft", "lab") == [] and counts(studio)[0] == 0
    studio.grant("lab", "importer", "author_rule", actor="grant_admin")
    assert custom_logic.prepare_import(studio, "lab", "importer", spec)


def test_the_owner_of_a_private_rule_reads_it_only_while_they_may_write_rules(lab):
    studio, clients = lab
    owner = clients["rule-owner"]
    publish(owner, private=True)
    assert owner.get(f"{PATH}/versions/1").status_code == 200
    studio.revoke("lab", "rule-owner", "author_rule", actor="grant_admin")
    expect(owner.get(f"{PATH}/versions/1"), 404, "unavailable")
    expect(owner.get(APPROVAL), 404, "unavailable")
    assert owner.get("/api/logic/approvals").json() == []


@pytest.mark.parametrize(
    "change", [{"digest": "0" * 64}, {"approved_by": "rule-owner"}, {"approved_at": None}]
)
def test_a_record_that_approves_nothing_is_shown_as_unapproved_and_cannot_be_replaced(lab, change):
    studio, clients = lab
    publish(clients["rule-owner"])
    key = f"{RULE.id}:1"
    clients["release-owner"].post(APPROVAL, json={"digest": RULE.digest}).raise_for_status()
    bad = {**studio.get("logic_approval", key, "lab"), **change}
    studio.put("logic_approval", key, "lab", bad)
    reader = clients["requester"]
    assert reader.get(APPROVAL).json()["status"] == "unapproved"
    assert [entry["status"] for entry in reader.get("/api/logic/approvals").json()] == [
        "unapproved"
    ]
    start = counts(studio)
    expect(clients["approver"].post(APPROVAL, json={"digest": RULE.digest}), 409, "logic_integrity")
    assert counts(studio) == start and studio.get("logic_approval", key, "lab") == bad


def test_one_unverifiable_approval_row_does_not_hide_the_other_rules(lab):
    studio, clients = lab
    publish(clients["rule-owner"])
    install(studio, rule(2))
    clients["release-owner"].post(APPROVAL, json={"digest": RULE.digest}).raise_for_status()
    studio.db.execute(
        "UPDATE documents SET digest='broken' WHERE kind='logic_approval' AND id=?",
        (f"{RULE.id}:1",),
    )
    listed = clients["requester"].get("/api/logic/approvals")
    assert listed.status_code == 200, listed.text
    assert {entry["version"]: entry["status"] for entry in listed.json()} == {
        1: "unapproved",
        2: "approved",
    }
    assert custom_logic.approved_rules(studio, "lab") == {(RULE.id, 2): rule(2).digest}


def test_the_approved_lookup_skips_a_stored_version_of_the_wrong_shape(lab):
    studio, clients = lab
    publish(clients["rule-owner"])
    install(studio, rule(2))
    clients["release-owner"].post(APPROVAL, json={"digest": RULE.digest}).raise_for_status()
    key = f"{RULE.id}:1"
    entry = studio.get("logic_version", key, "lab")
    studio.put("logic_version", key, "lab", {**entry, "frozen": {"id": RULE.id, "version": 1}})
    assert custom_logic.approved_rules(studio, "lab") == {(RULE.id, 2): rule(2).digest}
