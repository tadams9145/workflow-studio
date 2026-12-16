"""Synthetic application wire exchanges for the pinned pricing request handle."""

from copy import deepcopy

import pytest
import workflow_studio_sdk as sdk
from workflow_studio_sdk.contracts import ReleaseMaterial, ReleaseRecord, digest
from workflow_studio_server.packs import pricing_review_v2, pricing_review_v3

from studio_tests.test_sdk05_python import Response, Transport
from studio_tests.test_typed_drafts import _contract, _ticket

REQUESTS = "/api/pricing-review/v2/requests"
KEY = "synthetic:pricing.01"
REFERENCE = "adm-" + "a" * 32
RUN = "pr2-" + "b" * 32
INPUTS = {"request_id": "SYN-ACR-1"}
ACK = {"state": "being_admitted", "reference": REFERENCE}
FINDING = {"rule_version": "pricing-guideline/document.price-differs@1", "label": "AI-assisted"}
RESULT = {
    **INPUTS,
    "resubmission": 0,
    "packet_digest": "e" * 64,
    "route": "return-to-preparer",
    "approval_level": "standard",
    "findings": [
        FINDING,
        {"rule_version": "pricing-v2-guidelines@1/line.price", "label": "source"},
    ],
}


def _pricing_contract(kind=pricing_review_v2.DESCRIPTOR, variant=0):
    spec = kind.templates()[variant].model_copy(
        update={"id": "synthetic-desk", "certified_type": kind.pin()}
    )
    used = {node.operation for node in spec.nodes}
    material = ReleaseMaterial(
        spec=spec,
        operations={op.id: op for op in pricing_review_v2.PACK.operations if op.id in used},
        team="lab",
        certified_type=kind,
    )
    return sdk.ReleaseContract(
        schema_version=2,
        release=ReleaseRecord(
            id="rel_" + "b" * 24,
            version=7,
            workflow_id=spec.id,
            material=material,
            digest=digest(material),
            created_at="2026-12-01T12:00:00Z",
        ),
    )


@pytest.fixture(scope="module")
def contract():
    return _pricing_contract()


def _status(contract, **updates):
    release = contract.release
    return {
        **INPUTS,
        "reference": REFERENCE,
        "state": "admitted",
        "workflow_id": release.workflow_id,
        "release_id": release.id,
        "release_digest": release.digest,
        "run_id": RUN,
        "existing": False,
        "run_status": "approved",
        "resubmission": 0,
        "packet_digest": RESULT["packet_digest"],
        **updates,
    }


def _pending(contract):
    release = contract.release
    return {
        **ACK,
        **INPUTS,
        "workflow_id": release.workflow_id,
        "release_id": release.id,
        "release_digest": release.digest,
    }


def _bind(contract, *answers):
    transport = Transport(*answers)
    return sdk.PricingWorkflow(sdk.Client(transport), contract), transport


def _calls(transport):
    return [(method, url, opts["json"]) for method, url, opts in transport.calls[1:]]


@pytest.mark.parametrize("kind", [pricing_review_v2.DESCRIPTOR, pricing_review_v3.DESCRIPTOR])
@pytest.mark.parametrize("variant", range(4))
def test_pricing_submit_is_pinned_and_confirms_the_key_before_reading_by_reference(kind, variant):
    contract = _pricing_contract(kind, variant)
    status = _status(contract)
    transport = Transport(
        Response(202, ACK), Response(200, status), Response(200, status), Response(200, RESULT)
    )
    generated = {}
    exec(sdk.generate_client(contract, "python"), generated)
    workflow = generated["bind"](sdk.Client(transport))
    assert isinstance(workflow, sdk.PricingWorkflow)
    inputs = dict(INPUTS)
    handle = workflow.submit(inputs, request_key=KEY)
    inputs["request_id"] = "changed"
    assert isinstance(handle, sdk.PricingRequestHandle)
    assert handle.reference == REFERENCE
    assert handle.status() == status
    assert handle.result() == RESULT
    release = contract.release
    assert _calls(transport) == [
        (
            "POST",
            REQUESTS,
            {**INPUTS, "key": KEY, "workflow_id": release.workflow_id, "release_id": release.id},
        ),
        ("GET", f"{REQUESTS}/by-key/{KEY}", None),
        ("GET", f"{REQUESTS}/{REFERENCE}/status", None),
        ("GET", f"{REQUESTS}/{REFERENCE}/result?release_id={release.id}", None),
    ]


def test_pricing_requires_a_recognized_full_pin(contract):
    client = sdk.Client(Transport())
    kind = pricing_review_v2.DESCRIPTOR
    for unsupported in (
        _contract(_ticket()),
        _pricing_contract(kind.model_copy(update={"version": 4})),
        _pricing_contract(kind.model_copy(update={"label": "Different certification"})),
    ):
        with pytest.raises(ValueError):
            sdk.PricingWorkflow(client, unsupported)
    with pytest.raises(ValueError):
        sdk.BoundWorkflow(client, contract)
    assert not _calls(client.transport)


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        [],
        {"request_id": 4},
        {"request_id": ""},
        {"request_id": "A" * 129},
        {"request_id": "private/canary"},
        {**INPUTS, "workflow_id": "another"},
    ],
)
def test_invalid_inputs_are_not_dispatched(contract, inputs):
    workflow, transport = _bind(contract)
    with pytest.raises(sdk.StudioRequestError) as failure:
        workflow.submit(inputs, request_key=KEY)
    assert (failure.value.outcome, failure.value.request_key) == ("not_sent", KEY)
    assert "private" not in str(failure.value)
    assert not _calls(transport)


@pytest.mark.parametrize("key", ["", "~1", "~2", "../other", "a?b", "x" * 129])
def test_bad_keys_and_references_are_not_dispatched(contract, key):
    workflow, transport = _bind(contract)
    with pytest.raises(ValueError):
        workflow.submit(INPUTS, request_key=key)
    with pytest.raises(ValueError):
        workflow.recover(key, INPUTS["request_id"])
    with pytest.raises(ValueError):
        workflow.give_up_request(key)
    with pytest.raises(ValueError):
        workflow.reopen(key, INPUTS["request_id"])
    with pytest.raises(ValueError):
        workflow.reopen(REFERENCE, "private/canary")
    assert not _calls(transport)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        {"reference": REFERENCE},
        {**ACK, "state": "admitted"},
        {**ACK, "reference": "adm-invalid"},
        {**ACK, "extra": "private-canary"},
    ],
)
def test_bad_ack_preserves_uncertainty_and_key(contract, bad):
    workflow, _ = _bind(contract, Response(202, bad))
    with pytest.raises(sdk.StudioRequestError) as failure:
        workflow.submit(INPUTS, request_key=KEY)
    assert (failure.value.outcome, failure.value.request_key) == ("unknown", KEY)
    assert "private" not in str(failure.value)
    assert failure.value.__context__ is None


def test_recover_lost_ack_without_replaying_and_reopen_offline(contract):
    pending = _pending(contract)
    workflow, transport = _bind(
        contract,
        TimeoutError(),
        Response(200, pending),
        Response(200, pending),
        Response(200, _status(contract)),
        Response(200, RESULT),
    )
    with pytest.raises(sdk.StudioRequestError) as lost:
        workflow.submit(INPUTS, request_key=KEY)
    assert (lost.value.outcome, lost.value.request_key) == ("unknown", KEY)
    handle = workflow.recover(KEY, INPUTS["request_id"])
    assert handle.reference == REFERENCE
    assert handle.status() == pending
    reopened = sdk.PricingWorkflow(sdk.Client(transport), contract).reopen(
        handle.reference, INPUTS["request_id"]
    )
    assert _calls(transport)[-1][1] == "/api/session"
    assert reopened.result() == RESULT
    assert _calls(transport)[1] == ("GET", f"{REQUESTS}/by-key/{KEY}", None)
    assert sum(method == "POST" for method, *_ in _calls(transport)) == 1


def test_give_up_is_atomic_and_can_return_an_already_accepted_reference(contract):
    status = _status(contract)
    workflow, transport = _bind(
        contract,
        Response(200, {"state": "unrecorded"}),
        Response(200, {"state": "abandoned"}),
        Response(200, status),
        Response(200, {"state": "abandoned"}),
    )
    assert workflow.recover(KEY, INPUTS["request_id"]) is None
    assert workflow.give_up_request(KEY) == {"state": "abandoned"}
    assert workflow.give_up_request("other") == status
    assert workflow.get_request_status(KEY) == {"state": "abandoned"}
    assert _calls(transport) == [
        ("GET", f"{REQUESTS}/by-key/{KEY}", None),
        ("POST", f"{REQUESTS}/by-key/{KEY}/give-up", None),
        ("POST", f"{REQUESTS}/by-key/other/give-up", None),
        ("GET", f"{REQUESTS}/by-key/{KEY}", None),
    ]


@pytest.mark.parametrize(
    "code,status",
    [
        ("permission_denied", 403),
        ("token_invalid", 401),
        ("sign_in_required", 401),
        ("application_not_registered", 403),
        ("application_workflow_denied", 403),
        ("caller_blocked", 403),
        ("release_retired", 409),
        ("pricing_v2_unavailable", 409),
        ("pricing_source_unavailable", 503),
        ("pricing_v2_release_invalid", 409),
        ("pricing_release_mismatch", 409),
        ("request_key_reused", 409),
        ("request_abandoned", 409),
    ],
)
def test_first_refusal_vs_uncertain_replay(contract, code, status):
    denial = Response(status, {"code": code, "message": "private-canary"})
    workflow, transport = _bind(contract, denial, TimeoutError(), denial, denial)
    with pytest.raises(sdk.StudioRequestError) as first:
        workflow.submit(INPUTS, request_key="distinct")
    assert (first.value.code, first.value.outcome) == (code, "rejected")
    assert "private" not in str(first.value)
    for retry in (False, True):
        with pytest.raises(sdk.StudioRequestError) as failure:
            workflow.submit(INPUTS, request_key=KEY, recovery=retry)
        assert (failure.value.outcome, failure.value.request_key) == ("unknown", KEY)
    assert _calls(transport)[1] == _calls(transport)[2]
    with pytest.raises(sdk.StudioRequestError) as denied:
        workflow.recover(KEY, INPUTS["request_id"])
    assert (denied.value.outcome, denied.value.request_key) == ("unknown", KEY)


@pytest.mark.parametrize(
    "mutation",
    [
        {"workflow_id": "other"},
        {"release_id": "rel_" + "c" * 24},
        {"release_digest": "0" * 64},
        {"request_id": "other"},
        {"reference": "bad"},
        {"state": "being_admitted"},
        {"state": "refused"},
        {"run_status": "other"},
        {"run_id": "bad"},
        {"existing": 1},
        {"packet_digest": "invalid"},
        {"resubmission": False},
        {"resubmission": None},
        {"code": "request_not_available"},
        {"packet": "private-canary"},
    ],
)
def test_status_and_key_lookup_validate_identity_and_state(contract, mutation):
    bad = Response(200, _status(contract, existing=True) | mutation)
    workflow, transport = _bind(contract, bad, bad)
    handle = workflow.reopen(REFERENCE, INPUTS["request_id"])
    for read in (handle.result, lambda: workflow.recover(KEY, INPUTS["request_id"])):
        with pytest.raises(sdk.StudioRequestError) as failure:
            read()
        assert "private" not in str(failure.value)
    assert all("/result" not in url for _, url, _ in _calls(transport))


def test_invalid_reference_or_changed_run_cannot_supply_an_approval(contract):
    workflow, transport = _bind(
        contract,
        Response(200, _status(contract, reference="adm-" + "1" * 32)),
        Response(200, _status(contract)),
        Response(200, _status(contract, run_id="pr2-" + "d" * 32)),
    )
    with pytest.raises(sdk.StudioRequestError):
        workflow.reopen(REFERENCE, INPUTS["request_id"]).status()
    handle = workflow.recover(KEY, INPUTS["request_id"])
    with pytest.raises(sdk.StudioRequestError):
        handle.result()
    assert all("/result" not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize(
    "state",
    [
        "being_admitted",
        "refused",
        "queued",
        "held",
        "in_review",
        "returned",
        "closed",
        "expired",
    ],
)
def test_unapproved_status_never_fetches_a_result(contract, state):
    status = _pending(contract)
    if state == "refused":
        status.update(state=state, code="request_not_available")
    elif state != "being_admitted":
        status.update(
            state="admitted", run_id=RUN, run_status=state, existing=False, resubmission=0
        )
    workflow, transport = _bind(contract, Response(200, status), Response(200, status))
    handle = workflow.reopen(REFERENCE, INPUTS["request_id"])
    assert handle.status() == status
    with pytest.raises(sdk.StudioRequestError) as failure:
        handle.result()
    assert failure.value.code == "pricing_result_unavailable"
    assert all("/result" not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize("field", list(RESULT))
def test_result_requires_every_saved_field(contract, field):
    incomplete = {key: value for key, value in RESULT.items() if key != field}
    workflow, _ = _bind(contract, Response(200, _status(contract)), Response(200, incomplete))
    with pytest.raises(sdk.StudioRequestError):
        workflow.reopen(REFERENCE, INPUTS["request_id"]).result()


@pytest.mark.parametrize(
    "mutation",
    [
        {"request_id": "other"},
        {"resubmission": 1},
        {"resubmission": False},
        {"resubmission": 0.0},
        {"route": "other"},
        {"approval_level": "senior"},
        {"packet_digest": "f" * 64},
        {"agreement_id": "private-canary"},
        {"findings": {}},
        {"findings": [None]},
        {"findings": [{"rule_version": "rule"}]},
        {"findings": [{**FINDING, "label": "draft"}]},
        {"findings": [{**FINDING, "raw": "private-canary"}]},
        {"findings": [{**FINDING, "rule_version": 1}]},
        {"findings": [{**FINDING, "rule_version": "rule"}]},
        {"findings": [{**FINDING, "rule_version": "a/rule@0"}]},
        {"findings": [FINDING] * 51},
    ],
)
def test_result_is_exact_and_matches_approved_evidence(contract, mutation):
    workflow, _ = _bind(
        contract, Response(200, _status(contract)), Response(200, {**RESULT, **mutation})
    )
    with pytest.raises(sdk.StudioRequestError) as failure:
        workflow.reopen(REFERENCE, INPUTS["request_id"]).result()
    assert "private" not in str(failure.value)
    assert failure.value.__context__ is None


def test_recheck_permissions_and_digest_before_consuming(contract):
    status = _status(contract)
    forbidden = Response(404, {"code": "unavailable", "message": "private-canary"})
    workflow, transport = _bind(
        contract, Response(200, deepcopy(status)), forbidden, Response(200, status), forbidden
    )
    handle = workflow.reopen(REFERENCE, INPUTS["request_id"])
    handle.status()["packet_digest"] = "0" * 64
    for _ in range(2):
        with pytest.raises(sdk.StudioRequestError) as denied:
            handle.result()
        assert (denied.value.code, denied.value.outcome) == ("unavailable", "read_only")
        assert "private" not in str(denied.value)
    assert sum("/result" in url for _, url, _ in _calls(transport)) == 1


@pytest.mark.parametrize("state", ["refused", "returned", "closed", "expired"])
def test_an_observed_terminal_nonapproval_cannot_turn_into_an_approval(contract, state):
    terminal = _pending(contract)
    if state == "refused":
        terminal.update(state=state, code="request_not_available")
    else:
        terminal.update(
            state="admitted", run_id=RUN, existing=False, run_status=state, resubmission=0
        )
    workflow, transport = _bind(
        contract, Response(200, terminal), Response(200, _status(contract)), Response(200, RESULT)
    )
    handle = workflow.recover(KEY, INPUTS["request_id"])
    with pytest.raises(sdk.StudioRequestError):
        handle.result()
    assert all("/result" not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize(
    "field", ["packet_digest", "resubmission", "run_status", "run_id", "existing"]
)
def test_approval_must_supply_all_receipt_identity(contract, field):
    status = _status(contract)
    del status[field]
    workflow, transport = _bind(contract, Response(200, status))
    with pytest.raises(sdk.StudioRequestError):
        workflow.reopen(REFERENCE, INPUTS["request_id"]).result()
    assert all("/result" not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize("kind", [pricing_review_v2.DESCRIPTOR, pricing_review_v3.DESCRIPTOR])
def test_historical_pins_cannot_bind_new_pricing_callers(kind):
    material = kind.document()
    material.pop("capabilities")
    contract = _pricing_contract(sdk.CertifiedType.model_validate(material))
    before = contract.dumps()
    with pytest.raises(ValueError, match="summary"):
        _bind(contract)
    assert contract.dumps() == before


def test_lost_give_up_recovers_abandonment_without_a_second_write(contract):
    workflow, transport = _bind(contract, TimeoutError(), Response(200, {"state": "abandoned"}))
    with pytest.raises(sdk.StudioRequestError) as lost:
        workflow.give_up_request(KEY)
    assert (lost.value.request_key, lost.value.outcome) == (KEY, "unknown")
    with pytest.raises(sdk.StudioRequestError) as recovered:
        workflow.recover(KEY, INPUTS["request_id"])
    assert (recovered.value.request_key, recovered.value.code) == (KEY, "request_abandoned")
    assert recovered.value.outcome == "read_only"
    assert [method for method, *_ in _calls(transport)] == ["POST", "GET"]


def test_unrecorded_give_up_is_not_confirmation(contract):
    workflow, _ = _bind(contract, Response(200, {"state": "unrecorded"}))
    with pytest.raises(sdk.StudioRequestError) as error:
        workflow.give_up_request(KEY)
    assert (error.value.code, error.value.outcome, error.value.request_key) == (
        "invalid_response",
        "unknown",
        KEY,
    )


def test_expired_wait_reason_survives_both_status_reads(contract):
    expired = {**_pending(contract), "state": "refused", "code": "source_wait_expired"}
    workflow, _ = _bind(contract, Response(200, expired), Response(200, expired))
    assert workflow.get_request_status(KEY) == expired
    assert workflow.reopen(REFERENCE, INPUTS["request_id"]).status() == expired


@pytest.mark.parametrize("field", ["existing", "resubmission", "packet_digest", "run_status"])
def test_admitted_requires_complete_identity_and_only_approvals_have_a_digest(contract, field):
    status = _status(contract, run_status="in_review")
    if field != "packet_digest":
        del status["packet_digest"]
        if field == "run_status":
            status["run_status"] = "retained"
        else:
            del status[field]
    workflow, _ = _bind(contract, Response(200, status), Response(200, status))
    for read in (
        workflow.reopen(REFERENCE, INPUTS["request_id"]).status,
        lambda: workflow.get_request_status(KEY),
    ):
        with pytest.raises(sdk.StudioRequestError, match="Studio|pricing"):
            read()


@pytest.mark.parametrize(
    "mutation,code",
    [
        ({"existing": True}, "pricing_request_mismatch"),
        ({"resubmission": 1}, "pricing_request_mismatch"),
        ({"run_id": "pr2-" + "a" * 32}, "pricing_request_mismatch"),
        ({"request_id": "other"}, "pricing_request_mismatch"),
        ({"packet_digest": "a" * 64}, "packet_digest_mismatch"),
        ({"release_digest": "a" * 64}, "pricing_release_mismatch"),
    ],
)
def test_recovery_keeps_the_verified_status_identity(contract, mutation, code):
    workflow, transport = _bind(
        contract, Response(200, _status(contract)), Response(200, _status(contract, **mutation))
    )
    handle = workflow.recover(KEY, INPUTS["request_id"])
    with pytest.raises(sdk.StudioRequestError) as error:
        handle.result()
    assert error.value.code == code
    assert all("/result" not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize(
    "mutation,code",
    [
        ({"request_id": "other"}, "pricing_request_mismatch"),
        ({"resubmission": 1}, "pricing_request_mismatch"),
        ({"packet_digest": "a" * 64}, "packet_digest_mismatch"),
        ({"findings": [{**FINDING, "rule_version": "unverified"}]}, "invalid_response"),
    ],
)
def test_saved_result_reports_the_approval_validation_failure(contract, mutation, code):
    workflow, _ = _bind(
        contract, Response(200, _status(contract)), Response(200, RESULT | mutation)
    )
    with pytest.raises(sdk.StudioRequestError) as error:
        workflow.reopen(REFERENCE, INPUTS["request_id"]).result()
    assert error.value.code == code
    assert error.value.__context__ is None


@pytest.mark.parametrize("early", ["being_admitted", "in_review"])
@pytest.mark.parametrize("submitted", [False, True])
def test_older_overlapping_read_cannot_undo_verified_approval(contract, early, submitted):
    approved = _status(contract)
    delayed = _pending(contract)
    if early == "in_review":
        delayed = _status(contract, run_status=early)
        del delayed["packet_digest"]

    def deliver_after_approval():
        observed = handle.status()
        assert observed == approved
        observed["resubmission"] = 30
        return Response(200, delayed)

    workflow, transport = _bind(
        contract,
        *([Response(202, ACK)] if submitted else []),
        deliver_after_approval,
        Response(200, approved),
        Response(200, approved),
        Response(200, RESULT),
        Response(200, delayed),
    )
    handle = (
        workflow.submit(INPUTS, request_key=KEY)
        if submitted
        else workflow.reopen(REFERENCE, INPUTS["request_id"])
    )
    assert handle.status() == approved
    assert handle.result() == RESULT
    if submitted:
        assert [url for _, url, _ in _calls(transport)[1:4]] == [
            f"{REQUESTS}/by-key/{KEY}",
            f"{REQUESTS}/by-key/{KEY}",
            f"{REQUESTS}/{REFERENCE}/status",
        ]
    # A later, non-overlapping read must still reject the same regression.
    with pytest.raises(sdk.StudioRequestError) as error:
        handle.status()
    assert error.value.code == "pricing_request_mismatch"


def test_result_refusal_preserves_the_pin_diagnostic(contract):
    workflow, _ = _bind(
        contract,
        Response(200, _status(contract)),
        Response(409, {"code": "pricing_release_mismatch", "message": "private-canary"}),
    )
    with pytest.raises(sdk.StudioRequestError) as error:
        workflow.reopen(REFERENCE, INPUTS["request_id"]).result()
    assert (error.value.code, error.value.outcome) == ("pricing_release_mismatch", "read_only")
    assert "private" not in str(error.value)


def test_wrong_status_cannot_certify_no_admission(contract):
    workflow, _ = _bind(contract, Response(500, {"code": "pricing_source_unavailable"}))
    with pytest.raises(sdk.StudioRequestError) as error:
        workflow.submit(INPUTS, request_key=KEY)
    assert error.value.outcome == "unknown"


@pytest.mark.parametrize("action", ["status", "result"])
def test_submitted_handle_checks_the_key_before_trusting_a_valid_earlier_reference(
    contract, action
):
    # Same caller, source ID and release. The earlier resubmission is a real approval,
    # so validating only that reference and its result would accept the wrong one.
    recorded = _status(
        contract,
        reference="adm-" + "c" * 32,
        run_id="pr2-" + "d" * 32,
        resubmission=1,
        packet_digest="f" * 64,
    )
    current = {**RESULT, "resubmission": 1, "packet_digest": recorded["packet_digest"]}
    by_key = f"{REQUESTS}/by-key/{KEY}"

    def reply():
        path = _calls(transport)[-1][1]
        if path == by_key or path == f"{REQUESTS}/{recorded['reference']}/status":
            return Response(200, recorded)
        if path == f"{REQUESTS}/{REFERENCE}/status":
            return Response(200, _status(contract))
        if path.startswith(f"{REQUESTS}/{REFERENCE}/result?"):
            return Response(200, RESULT)
        assert path.startswith(f"{REQUESTS}/{recorded['reference']}/result?")
        return Response(200, current)

    workflow, transport = _bind(contract, Response(202, ACK), *[reply] * 4)
    submitted = workflow.submit(INPUTS, request_key=KEY)
    assert submitted.reference == REFERENCE
    with pytest.raises(sdk.StudioRequestError) as refused:
        getattr(submitted, action)()
    assert (refused.value.code, refused.value.outcome, refused.value.request_key) == (
        "pricing_request_mismatch",
        "unknown",
        KEY,
    )
    assert _calls(transport)[1:] == [("GET", by_key, None)]
    recovered = workflow.recover(KEY, INPUTS["request_id"])
    assert recovered.reference == recorded["reference"]
    assert recovered.result() == current
    assert sum(method == "POST" for method, *_ in _calls(transport)) == 1
    assert all(REFERENCE not in url for _, url, _ in _calls(transport))


@pytest.mark.parametrize(
    "answer,code",
    [
        (TimeoutError(), "transport_error"),
        (Response(403, {"code": "permission_denied"}), "permission_denied"),
        (Response(200, {"state": "unrecorded"}), "pricing_request_mismatch"),
        (Response(200, {"state": "abandoned"}), "request_abandoned"),
        (Response(200, {"state": "being_admitted"}), "invalid_response"),
    ],
)
def test_failed_post_confirmation_remains_uncertain_and_retries_the_lookup(contract, answer, code):
    workflow, transport = _bind(
        contract,
        Response(202, ACK),
        answer,
        Response(200, _status(contract)),
        Response(200, RESULT),
    )
    handle = workflow.submit(INPUTS, request_key="..")
    with pytest.raises(sdk.StudioRequestError) as refused:
        handle.result()
    assert (refused.value.code, refused.value.outcome, refused.value.request_key) == (
        code,
        "unknown",
        "..",
    )
    assert handle.result() == RESULT
    assert _calls(transport)[1:] == [
        ("GET", f"{REQUESTS}/by-key/~2", None),
        ("GET", f"{REQUESTS}/by-key/~2", None),
        ("GET", f"{REQUESTS}/{REFERENCE}/result?release_id={contract.release.id}", None),
    ]


@pytest.mark.parametrize(
    "mutation,code",
    [
        ({"request_id": "other"}, "pricing_request_mismatch"),
        ({"release_id": "rel_" + "c" * 24}, "pricing_release_mismatch"),
        ({"workflow_id": "other"}, "pricing_release_mismatch"),
        ({"release_digest": "1" * 64}, "pricing_release_mismatch"),
    ],
)
def test_submitted_handle_confirms_the_exact_recorded_intent(contract, mutation, code):
    workflow, transport = _bind(
        contract, Response(202, ACK), Response(200, _pending(contract) | mutation)
    )
    with pytest.raises(sdk.StudioRequestError) as failure:
        workflow.submit(INPUTS, request_key=KEY, recovery=True).status()
    assert (failure.value.code, failure.value.outcome, failure.value.request_key) == (
        code,
        "unknown",
        KEY,
    )
    assert _calls(transport)[1:] == [("GET", f"{REQUESTS}/by-key/{KEY}", None)]


@pytest.mark.parametrize("kind", [pricing_review_v2.DESCRIPTOR, pricing_review_v3.DESCRIPTOR])
def test_existing_custom_example_can_recover_directly_but_cannot_be_distributed(kind):
    from workflow_studio_sdk import capabilities
    from workflow_studio_sdk.integration import generate_integration_project

    contract = _pricing_contract(kind)
    material = contract.release.material
    material.spec.example_input = {"request_id": "SYN-CUSTOM-EXAMPLE"}
    contract.release.digest = digest(material)
    before = contract.dumps()
    status = _status(contract)
    workflow, transport = _bind(
        contract, Response(200, status), Response(200, status), Response(200, RESULT)
    )
    recovered = workflow.recover(KEY, INPUTS["request_id"])
    assert recovered.result() == RESULT
    assert all(method == "GET" for method, *_ in _calls(transport))
    assert capabilities.for_release(contract).export_blocker
    bundle = sdk.WorkflowBundle.build(
        material.spec,
        list(material.operations.values()),
        certified_type=material.certified_type,
    )
    for language in ("python", "typescript"):
        with pytest.raises(ValueError, match="example"):
            sdk.generate_types(bundle, language)
        with pytest.raises(ValueError, match="example"):
            sdk.generate_client(contract, language)
        for application in (True, False):
            with pytest.raises(ValueError, match="example"):
                generate_integration_project(contract, language, application=application)
    assert contract.dumps() == before


def test_custom_example_does_not_permit_an_unreviewed_operation():
    contract = _pricing_contract().model_copy(deep=True)
    material = contract.release.material
    material.spec.example_input = {"request_id": "SYN-CUSTOM-EXAMPLE"}
    next(iter(material.operations.values())).label = "Modified definition"
    contract.release.digest = digest(material)
    with pytest.raises(ValueError, match="protocol"):
        _bind(contract)
