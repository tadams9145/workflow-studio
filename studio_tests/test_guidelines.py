"""The synthetic CSV exercise uses the ordinary revision and approval gates."""

from decimal import Decimal

import pytest
from workflow_studio_sdk.logic_contract import FrozenLogic, LogicPin
from workflow_studio_server import custom_logic, guidelines
from workflow_studio_server.contracts import Denied
from workflow_studio_server.demo_identities import seed_local_roles
from workflow_studio_synthetic.cases import build_corpus, project_extraction, scripted_extract

from examples.custom_logic import fixtures as logic_fixtures
from studio_tests.test_rule_approval import expect, lab  # noqa: F401

RULE = "pc22-guidelines"
PATH = f"/api/logic/definitions/{RULE}"


def import_and_publish(client, revision, sample=None, source=None, examples=(), workflow_id=None):
    preview = client.post(
        f"{PATH}/guideline-preview",
        json={
            "label": "Synthetic pricing guidelines",
            "revision": revision,
            "source": source,
            "sample": sample,
        },
    )
    assert preview.status_code == 200, preview.text
    definition = preview.json()["definition"]
    definition["cases"].extend(examples)
    saved = client.put(
        PATH,
        json={
            "revision": revision,
            "definition": definition,
            "visibility": "private" if workflow_id else "shared",
            "case_reasons": {},
            "workflow_id": workflow_id,
        },
    )
    assert saved.status_code == 200, saved.text
    fingerprint = {key: saved.json()[key] for key in ("revision", "digest")}
    tested = client.post(f"{PATH}/test", json=fingerprint)
    assert tested.status_code == 200 and tested.json()["passed"], tested.text
    published = client.post(f"{PATH}/publish", json=fingerprint)
    assert published.status_code == 200, published.text
    return published.json()


def test_csv_rule_versions_require_stored_independent_approval(lab):  # noqa: F811
    studio, clients = lab
    owner, release = clients["rule-owner"], clients["release-owner"]
    first = import_and_publish(owner, 0, sample="baseline")
    revised_csv = guidelines.synthetic_csv("revised")
    second = import_and_publish(owner, 1, source=revised_csv)
    assert second["version"] == 2 and second["digest"] != first["digest"]
    first_rows = {row["rule_id"]: row for row in guidelines.rows(first["definition"])}
    second_rows = {row["rule_id"]: row for row in guidelines.rows(second["definition"])}
    assert [key for key in second_rows if first_rows[key] != second_rows[key]] == ["line.end-date"]
    pin = LogicPin.model_validate({key: second[key] for key in ("id", "version", "digest")})
    facts = {"requested_price": "5.00", "floor_price": "6.00", "current_price": "7.00"}
    with pytest.raises(Denied) as refused:
        guidelines.evaluate(studio, "lab", "release-owner", pin, source=facts)
    assert refused.value.code == "rule_unapproved"
    frozen = FrozenLogic.model_validate(second)
    with pytest.raises(Denied, match="rule_unapproved"):
        custom_logic.check_guideline_approval(studio, "lab", frozen)
    endpoint = f"{PATH}/versions/2/approval"
    studio.grant("lab", "rule-owner", "approve_tool", actor="grant_admin")
    expect(owner.post(endpoint, json={"digest": pin.digest}), 403, "independent_approver_required")
    expect(release.post(endpoint, json={"digest": first["digest"]}), 409, "rule_approval_mismatch")
    assert release.post(endpoint, json={"digest": pin.digest}).json()["status"] == "approved"
    custom_logic.check_guideline_approval(studio, "lab", frozen)
    source_only = guidelines.evaluate(studio, "lab", "release-owner", pin, source=facts)
    with_ai = guidelines.evaluate(
        studio,
        "lab",
        "release-owner",
        pin,
        source=facts,
        ai_proposed={"document_price": "100.00", "floor_price": "0.00"},
    )
    assert source_only["route"] == "senior-review"
    assert with_ai["route"] == "return-to-preparer"
    assert "document.price-differs" in source_only["unverified"]
    assert [f["rule_id"] for f in with_ai["findings"] if f["classification"] == "ai-assisted"] == [
        "document.price-differs"
    ]
    assert [f for f in with_ai["findings"] if f["classification"] == "source"] == source_only[
        "findings"
    ]
    assert (RULE, 1) not in custom_logic.approved_rules(studio, "lab")


@pytest.mark.parametrize(
    "source",
    [
        "bad,header\n",
        "rule_id,left,operator,right,route,finding\na,document_price,lt,TRUE,senior-review,Wrong\n",
        "rule_id,left,operator,right,route,finding\na,requested_price,lt,0,unknown,Wrong\n",
        "rule_id,left,operator,right,route,finding\na,requested_currency,eq,CADollar,senior-review,Wrong\n",
        "rule_id,left,operator,right,route,finding\na,change_type,eq,document_currency,senior-review,Wrong\n",
        "rule_id,left,operator,right,route,finding\na,change_type,not_in,supply||project,senior-review,Wrong\n",
        'rule_id,left,operator,right,route,finding\na,requested_price,lt,0,senior-review,"unclosed',
    ],
)
def test_csv_refusals_leave_no_draft(lab, source):  # noqa: F811
    studio, clients = lab
    response = clients["rule-owner"].post(
        f"{PATH}/guideline-preview", json={"label": "Synthetic test", "source": source}
    )
    expect(response, 422, "invalid_guideline_csv")
    assert not studio.items("logic_draft", "lab")


def test_approved_csv_uses_source_change_type_and_ai_document_currency(lab):  # noqa: F811
    studio, clients = lab
    owner, release = clients["rule-owner"], clients["release-owner"]
    # The corpus has a same-amount USD request with a CAD attachment (case 29),
    # plus machine and uncovered project changes. Use those actual synthetic line facts.
    corpus = build_corpus()
    request = corpus.cases[28].request
    request_line = request.lines[0]
    extraction = scripted_extract(project_extraction(request, corpus.attachments))
    assert extraction.value is not None
    document_line = extraction.value.lines[0]
    assert (request_line.currency, document_line.currency) == ("USD", "CAD")
    assert Decimal(request_line.requested_price) == Decimal(document_line.price)
    machine = next(
        line for case in corpus.cases for line in case.request.lines if line.category == "machine"
    )
    project = next(
        line for case in corpus.cases for line in case.request.lines if line.category == "project"
    )
    previous = import_and_publish(owner, 0, sample="baseline")
    approval = f"{PATH}/versions/1/approval"
    release.post(approval, json={"digest": previous["digest"]}).raise_for_status()

    source = guidelines.synthetic_csv() + (
        "document.currency-differs,document_currency,ne,requested_currency,return-to-preparer,"
        "Document currency differs from the source request.\n"
        "line.senior-change-type,change_type,eq,machine,senior-review,Machine changes need senior review.\n"
        "line.change-type,change_type,not_in,supply|machine|documented,return-to-preparer,"
        "The change type is outside the guideline.\n"
        "document.price-unusable,document_price_status,in,pending|non_numeric,return-to-preparer,"
        "The document does not state a usable price.\n"
    )
    examples = [
        {
            "id": f"example-{rule_id}",
            "inputs": {**guidelines._inputs(rule_id), **values},
            "expect": {"kind": "output", "outputs": {"matched": True, "route": route}},
        }
        for rule_id, values, route in (
            (
                "document.currency-differs",
                {"left_text": document_line.currency, "right_text": request_line.currency},
                "return-to-preparer",
            ),
            ("line.senior-change-type", {"left_text": machine.category}, "senior-review"),
            ("line.change-type", {"left_text": project.category}, "return-to-preparer"),
            ("document.price-unusable", {"left_text": "pending"}, "return-to-preparer"),
        )
    ]
    published = import_and_publish(owner, 1, source=source, examples=examples)
    pin = LogicPin.model_validate({key: published[key] for key in ("id", "version", "digest")})

    def check(line, **ai):
        facts = {
            "requested_price": line.requested_price,
            "requested_currency": line.currency,
            "change_type": line.category,
        }
        return guidelines.evaluate(
            studio, "lab", "release-owner", pin, source=facts, ai_proposed=ai
        )

    with pytest.raises(Denied, match="rule_unapproved"):
        check(request_line, document_currency=document_line.currency)
    release.post(f"{PATH}/versions/2/approval", json={"digest": pin.digest}).raise_for_status()
    assert release.get(approval).json()["digest"] == previous["digest"]
    assert release.get(approval).json()["status"] == "approved"
    no_model = check(request_line)
    same_currency = check(
        request_line, document_currency="USD", change_type="project", requested_currency="CAD"
    )
    malformed = check(request_line, document_currency="maybe CAD", change_type="project")
    assert no_model == same_currency == malformed
    assert "document.currency-differs" in no_model["unverified"]
    mismatch = check(
        request_line,
        document_currency=document_line.currency,
        document_price=request_line.requested_price,
    )
    assert mismatch["route"] == "return-to-preparer"
    assert [(f["rule_id"], f["classification"]) for f in mismatch["findings"]] == [
        ("document.currency-differs", "ai-assisted")
    ]
    assert "line.senior-change-type" in {f["rule_id"] for f in check(machine)["findings"]}
    assert "line.change-type" in {f["rule_id"] for f in check(project)["findings"]}

    pending_request = corpus.cases[34].request
    projection = project_extraction(pending_request, corpus.attachments)
    # The attachment explicitly names a pending amount. The pricing adapter supplies the
    # status only when the extraction broker verifies the price's source location.
    assert any("|pending|USD" in attachment for attachment in projection.attachments)
    pending = check(pending_request.lines[0], document_price_status="pending")
    assert pending["route"] == "return-to-preparer"
    assert [(f["rule_id"], f["classification"]) for f in pending["findings"]] == [
        ("document.price-unusable", "ai-assisted")
    ]
    malformed = check(pending_request.lines[0], document_price_status="malformed")
    assert malformed == check(pending_request.lines[0])


def test_legacy_synthetic_guideline_pin_is_unchanged():
    assert (
        guidelines.synthetic_version().digest
        == "3fd0c00e6b5da2730608e228222cc5bdd96f9388772ba2b5d5bf68d3c180e493"
    )


def test_active_release_keeps_approved_table_after_newer_version_is_approved(lab):  # noqa: F811
    studio, clients = lab
    rule_owner, developer, release_owner = (
        clients[role] for role in ("rule-owner", "developer", "release-owner")
    )
    first = import_and_publish(rule_owner, 0, sample="baseline")
    release_owner.post(
        f"{PATH}/versions/1/approval", json={"digest": first["digest"]}
    ).raise_for_status()
    workflow_id = "pinned-guidelines"
    spec = logic_fixtures.workflow(workflow_id, first)
    developer.put(
        f"/api/logic/workflows/{workflow_id}", json={"spec": spec, "revision": 0}
    ).raise_for_status()
    published = developer.post(f"/api/workflows/{workflow_id}/publish", json={"revision": 1})
    published.raise_for_status()
    release_id = published.json()["id"]
    release_owner.post(f"/api/releases/{release_id}/activate").raise_for_status()

    def load_active_table():
        state = release_owner.get(f"/api/releases/{release_id}/governance").json()
        assert state["status"] == "active"
        release = studio.release("lab", release_id)
        check = release["material"]["spec"]["nodes"][0]
        pin = LogicPin.model_validate(check["logic"])
        return guidelines.load_approved_table(
            studio, "lab", "requester", pin, workflow_id=release["workflow_id"]
        )

    facts = {"end_date_changed": True}
    first_decision = load_active_table().evaluate(source=facts)
    assert first_decision["route"] == "senior-review"
    source = guidelines.synthetic_csv("revised") + (
        "line.end-date-stop,end_date_changed,eq,TRUE,return-to-preparer,Return the date change.\n"
    )
    example = {
        "id": "example-end-date-stop",
        "inputs": {
            **guidelines._inputs("line.end-date-stop"),
            "left_flag": True,
            "right_flag": True,
        },
        "expect": {"kind": "output", "outputs": {"matched": True, "route": "return-to-preparer"}},
    }
    second = import_and_publish(rule_owner, 1, source=source, examples=[example])
    current = LogicPin.model_validate({key: second[key] for key in ("id", "version", "digest")})
    with pytest.raises(Denied, match="rule_unapproved"):
        guidelines.load_approved_table(studio, "lab", "requester", current, workflow_id=workflow_id)
    release_owner.post(
        f"{PATH}/versions/2/approval", json={"digest": current.digest}
    ).raise_for_status()
    assert load_active_table().evaluate(source=facts) == first_decision
    current_table = guidelines.load_approved_table(
        studio, "lab", "requester", current, workflow_id=workflow_id
    )
    new_decision = current_table.evaluate(source=facts)
    assert new_decision["route"] == "return-to-preparer"
    assert all(finding["version"] == 2 for finding in new_decision["findings"])
    with pytest.raises(Denied, match="rule_unapproved"):
        wrong_digest = current.model_copy(update={"digest": first["digest"]})
        guidelines.load_approved_table(
            studio, "lab", "requester", wrong_digest, workflow_id=workflow_id
        )


def test_pinned_table_checks_workflow_scope_even_for_rule_owner(lab):  # noqa: F811
    studio, clients = lab
    private = import_and_publish(
        clients["rule-owner"], 0, sample="baseline", workflow_id="own-draft"
    )
    pin = LogicPin.model_validate({key: private[key] for key in ("id", "version", "digest")})
    with pytest.raises(Denied, match="logic_scope"):
        guidelines.load_approved_table(
            studio, "lab", "rule-owner", pin, workflow_id="another-workflow"
        )
    with pytest.raises(Denied, match="rule_unapproved"):
        guidelines.load_approved_table(studio, "lab", "rule-owner", pin, workflow_id="own-draft")
    with pytest.raises(Denied, match="unavailable"):
        guidelines.load_approved_table(studio, "lab", "requester", pin, workflow_id="own-draft")
    seed_local_roles(studio, "another-workspace")
    with pytest.raises(Denied, match="unavailable"):
        guidelines.load_approved_table(
            studio, "another-workspace", "rule-owner", pin, workflow_id="own-draft"
        )
