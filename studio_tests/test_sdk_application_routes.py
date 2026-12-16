"""Caller routes through the real SDK transports, with synthetic HTTP replies only."""

import json
from collections import deque

import pytest
import workflow_studio_sdk as sdk
from workflow_studio_sdk.transports import ApplicationTransport, LoopbackTransport

from studio_tests.test_sdk05_python import Response, Transport, run_response
from studio_tests.test_sdk_application_pricing import (
    ACK,
    INPUTS,
    KEY,
    REFERENCE,
    REQUESTS,
    RESULT,
    _pricing_contract,
    _status,
)
from studio_tests.test_typed_drafts import _contract, _ticket

RUN = "run_" + "f" * 24
GENERIC_KEY = "synthetic-request-01"
OTHER = "rel_" + "e" * 24
ACCEPTED = {"state": "accepted", "run_id": RUN, "status": "queued"}


@pytest.fixture
def wire(monkeypatch):
    replies = deque()
    calls = []

    class Connection:
        sock = None

        def __init__(self, *_args, **_kwargs):
            pass

        def connect(self):
            pass

        def request(self, method, url, *, body, headers):
            calls.append((method, url, json.loads(body) if body is not None else None))

        def getresponse(self):
            answer = replies.popleft()
            if isinstance(answer, Exception):
                raise answer
            self.status = 200
            self.answer = answer
            return self

        def read(self, limit):
            if isinstance(self.answer, bytes):
                return self.answer
            return json.dumps(self.answer).encode()

        def getheaders(self):
            return []

        def close(self):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", Connection)
    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", Connection)
    return replies, calls


def _eligibility(contract, **updates):
    release = contract.release
    return {
        "workflow_id": release.workflow_id,
        "release_id": release.id,
        "release_digest": release.digest,
        "eligible": True,
        "reason": "active",
        "replacement_id": None,
        "replacement_version": None,
        **updates,
    }


def _queued(contract, **updates):
    release = contract.release
    return run_response(
        id=RUN,
        workflow_name=release.material.spec.name,
        inputs=release.material.spec.example_input,
        version=release.version,
        release_id=release.id,
        release_digest=release.digest,
        **updates,
    ).body


def _generic(client, contract):
    generated = {}
    exec(sdk.generate_client(contract, "python"), generated)
    return generated["bind"](client)


def test_generated_generic_recovers_lost_reply_and_reads_bound_events(wire):
    replies, calls = wire
    contract = _contract(_ticket())
    release = contract.release
    inputs = release.material.spec.example_input
    event_page = {
        "schema_version": 1,
        "run_id": RUN,
        "release_id": release.id,
        "release_digest": release.digest,
        "events": [],
        "next_cursor": "page_1",
        "has_more": False,
    }
    replies.extend(
        [
            TimeoutError(),
            ACCEPTED,
            _queued(contract),
            event_page,
            {"state": "unrecorded"},
            {"state": "abandoned"},
        ]
    )
    with sdk.Client.application("https://studio.invalid", lambda: "synthetic") as client:
        workflow = _generic(client, contract)
        with pytest.raises(sdk.StudioRequestError) as lost:
            workflow.submit(inputs, request_key=GENERIC_KEY)
        assert (lost.value.request_key, lost.value.outcome) == (GENERIC_KEY, "unknown")
        handle = workflow.recover(GENERIC_KEY, inputs)
        assert handle.id == RUN
        assert handle.get_events(limit=25, cursor="page_1").model_dump() == event_page
        assert workflow.get_request_status("unused-key").state == "unrecorded"
        assert workflow.give_up_request("unused-key").state == "abandoned"
    assert calls == [
        (
            "POST",
            "/api/submissions",
            {"release_id": release.id, "inputs": inputs, "idempotency_key": GENERIC_KEY},
        ),
        ("GET", f"/api/submissions/by-key/{GENERIC_KEY}", None),
        ("GET", f"/api/runs/{RUN}", None),
        ("GET", f"/api/runs/{RUN}/events?limit=25&cursor=page_1", None),
        ("GET", "/api/submissions/by-key/unused-key", None),
        ("POST", "/api/submissions/by-key/give-up", {"key": "unused-key"}),
    ]


@pytest.mark.parametrize("method", ["recover", "give_up_request", "get_request_status"])
def test_key_never_exposes_another_release(method):
    contract = _contract(_ticket())
    client = sdk.Client(
        Transport(Response(200, ACCEPTED), Response(200, _queued(contract) | {"release_id": OTHER}))
    )
    with pytest.raises(sdk.StudioRequestError):
        getattr(_generic(client, contract), method)(GENERIC_KEY)


def test_recovered_inputs_must_match_and_failed_lookup_does_not_settle_intent():
    contract = _contract(_ticket())
    client = sdk.Client(
        Transport(
            Response(200, ACCEPTED),
            Response(200, _queued(contract)),
            Response(403, {"code": "permission_denied"}),
            Response(200, {"state": "unrecorded"}),
        )
    )
    workflow = _generic(client, contract)
    inputs = contract.release.material.spec.example_input
    for attempt in (
        lambda: workflow.recover(GENERIC_KEY, {**inputs, "age_minutes": 1}),
        lambda: workflow.recover(GENERIC_KEY),
    ):
        with pytest.raises(sdk.StudioRequestError) as failure:
            attempt()
        assert (failure.value.request_key, failure.value.outcome) == (GENERIC_KEY, "unknown")
    assert workflow.recover(GENERIC_KEY) is None


@pytest.mark.parametrize("app", [True, False])
def test_pricing_and_lifecycle_use_the_same_narrow_paths_locally_and_as_application(wire, app):
    replies, calls = wire
    if app:
        client = sdk.Client.application("https://studio.invalid", lambda: "synthetic")
    else:
        replies.append({"csrf": "synthetic"})
        client = sdk.Client.loopback("http://127.0.0.1:8788")
        calls.clear()
    contract = _pricing_contract()
    release = contract.release
    eligibility = _eligibility(contract)
    status = _status(contract)
    replies.extend([eligibility, ACK, status, status, RESULT, {"state": "abandoned"}])
    with client:
        workflow = sdk.PricingWorkflow(client, contract)
        assert workflow.check_release() == eligibility
        assert workflow.submit(INPUTS, request_key=KEY).reference == REFERENCE
        assert workflow.recover(KEY, INPUTS["request_id"]).result() == RESULT
        assert workflow.give_up_request("unused-key") == {"state": "abandoned"}
    assert calls == [
        ("GET", f"/api/releases/{release.id}/eligibility?workflow_id={release.workflow_id}", None),
        (
            "POST",
            REQUESTS,
            {**INPUTS, "workflow_id": release.workflow_id, "release_id": release.id, "key": KEY},
        ),
        ("GET", f"{REQUESTS}/by-key/{KEY}", None),
        ("GET", f"{REQUESTS}/{REFERENCE}/status", None),
        ("GET", f"{REQUESTS}/{REFERENCE}/result?release_id={release.id}", None),
        ("POST", f"{REQUESTS}/by-key/unused-key/give-up", None),
    ]


@pytest.mark.parametrize(
    "method,path",
    [
        ("GET", "/api/submissions"),
        ("POST", "/api/submissions/by-key/read-key"),
        ("GET", "/api/submissions/by-key/a"),
        ("GET", "/api/submissions/by-key/other/key"),
        ("GET", f"/api/runs/{RUN}/events?limit=0"),
        ("GET", f"/api/runs/{RUN}/events?limit=101"),
        ("GET", f"/api/runs/{RUN}/events?limit=1&cursor=x&extra=1"),
        ("GET", "/api/finance/cases/ACR-2/events?limit=1"),
        ("GET", f"/api/releases/{OTHER}/eligibility?workflow_id=other&x=y"),
        ("GET", f"/api/releases/{OTHER}/eligibility?workflow_id=../extra"),
        ("POST", f"/api/releases/{OTHER}/activate"),
        ("GET", REQUESTS),
        ("GET", f"{REQUESTS}/by-key/.."),
        ("POST", f"{REQUESTS}/by-key/./give-up"),
        ("GET", f"{REQUESTS}/by-key/~3"),
        ("GET", f"{REQUESTS}/by-key/~1extra"),
        ("POST", f"{REQUESTS}/by-key/~2"),
        ("GET", f"{REQUESTS}/by-key/%2e"),
        ("GET", f"{REQUESTS}/by-key/{KEY}/give-up"),
        ("POST", f"{REQUESTS}/{REFERENCE}/status"),
        ("GET", f"{REQUESTS}/{REFERENCE}/packet"),
        ("GET", f"{REQUESTS}/{REFERENCE}/result"),
        ("GET", f"{REQUESTS}/{REFERENCE}/result?release_id={OTHER}&extra=1"),
        ("GET", f"{REQUESTS}/adm-bad/result?release_id={OTHER}"),
        ("GET", "/api/pricing-review/v2/inbox"),
        ("POST", "/api/pricing-review/v2/runs/pr2-" + "f" * 32 + "/decision"),
        ("GET", "/api/pricing-review/v2/runs/pr2-" + "b" * 32 + "/result?release_id=" + OTHER),
    ],
)
def test_remain_closed_outside_caller_routes(method, path):
    calls = []
    transport = ApplicationTransport("https://studio.invalid", lambda: calls.append("token"))
    with pytest.raises(ValueError):
        transport.request(method, path, headers={}, json=None)
    assert not calls


def test_loopback_rejects_noncanonical_queries():
    with LoopbackTransport("http://127.0.0.1:8788") as transport:
        for url in (
            f"{REQUESTS}/{REFERENCE}/result?release_id=other",
            f"/api/releases/{OTHER}/eligibility?workflow_id=desk&extra=1",
        ):
            with pytest.raises(ValueError):
                transport.request("GET", url, headers={}, json=None)


@pytest.mark.parametrize("replacement,version", [(None, None), (OTHER, 2)])
def test_online_release_check_reports_replacement_without_retargeting(replacement, version):
    contract = _contract(_ticket())
    active = _eligibility(contract)
    retired = _eligibility(
        contract,
        eligible=False,
        reason="retired",
        replacement_id=replacement,
        replacement_version=version,
    )
    body = {
        "code": "release_retired",
        "replacement_id": replacement,
        "replacement_version": version,
        "message": "private-canary",
    }
    transport = Transport(Response(200, active), Response(200, retired), Response(409, body))
    workflow = _generic(sdk.Client(transport), contract)
    assert workflow.check_release() == active
    assert workflow.check_release() == retired
    with pytest.raises(sdk.StudioRequestError) as failure:
        workflow.submit(contract.release.material.spec.example_input, request_key=GENERIC_KEY)
    error = failure.value
    assert (error.outcome, error.code, error.replacement_id, error.replacement_version) == (
        "rejected",
        "release_retired",
        replacement,
        version,
    )
    assert "private" not in str(error)
    assert transport.calls[-1][2]["json"]["release_id"] == contract.release.id


@pytest.mark.parametrize(
    "mutation",
    [
        {"workflow_id": "other"},
        {"release_id": OTHER},
        {"release_digest": "0" * 64},
        {"eligible": 1},
        {"reason": "active"},
        {"reason": "private-canary"},
        {"reason": "release_inactive"},
        {"reason": "release_retired"},
        {"reason": "release_declined"},
        {"reason": "pricing_source_unavailable"},
        {"replacement_id": "private-canary"},
        {"replacement_version": 0},
        {"replacement_version": True},
        {"replacement_version": 2**53},
        {"replacement_id": None},
        {"replacement_version": None},
        {"replacement_id": "rel_" + f"{5:024x}"},
        {"extra": "private-canary"},
    ],
)
def test_invalid_eligibility_is_not_reported(mutation):
    contract = _contract(_ticket())
    answer = _eligibility(
        contract,
        eligible=False,
        reason="suspended",
        replacement_id=OTHER,
        replacement_version=3,
    )
    client = sdk.Client(Transport(Response(200, answer | mutation)))
    with pytest.raises(sdk.StudioRequestError) as failure:
        _generic(client, contract).check_release()
    assert failure.value.outcome == "read_only"
    assert "private" not in str(failure.value)


@pytest.mark.parametrize(
    "status,code,first",
    [
        (409, "pricing_v2_admission_only", "rejected"),
        (403, "application_workflow_denied", "rejected"),
        (503, "pricing_v2_admission_only", "unknown"),
        (503, "pricing_source_unavailable", "unknown"),
        (409, "pricing_release_mismatch", "unknown"),
        (403, "content_not_permitted", "unknown"),
        (409, "request_retained", "unknown"),
        (409, "request_integrity", "unknown"),
        (409, "private-canary", "unknown"),
    ],
)
def test_exact_refusal_pairs_and_ambiguous_writes(status, code, first):
    response = Response(status, {"code": code, "message": "private-canary"})
    client = sdk.Client(Transport(response, response))
    for recovery, expected in [(False, first), (True, "unknown")]:
        with pytest.raises(sdk.StudioRequestError) as failure:
            client.submit_run(OTHER, {}, GENERIC_KEY, recovery=recovery)
        assert (failure.value.request_key, failure.value.outcome) == (GENERIC_KEY, expected)
        if expected == "rejected":
            assert failure.value.code == code
        assert "private" not in str(failure.value) and "private" not in failure.value.code


@pytest.mark.parametrize("stage", ["provider", "invalid_token", "connect"])
def test_application_transport_knows_when_nothing_was_dispatched(monkeypatch, stage):
    def token():
        if stage == "provider":
            raise OSError("private-canary")
        return "invalid value" if stage == "invalid_token" else "synthetic"

    class Unconnected:
        def __init__(self, *_args, **_kwargs):
            pass

        def connect(self):
            raise TimeoutError("private-canary")

        def close(self):
            pass

    monkeypatch.setattr("http.client.HTTPSConnection", Unconnected)
    transport = ApplicationTransport("https://studio.invalid", token)
    with pytest.raises(sdk.StudioRequestError) as failure:
        transport.request("POST", "/api/submissions", json={}, headers={})
    assert (failure.value.outcome, failure.value.code) == ("not_sent", "application_not_sent")
    assert failure.value.__context__ is None
    assert "private-canary" not in str(failure.value)


def test_duplicate_acknowledgement_fields_never_settle_an_intent(wire):
    replies, calls = wire
    raw = json.dumps(ACK)
    replies.append((raw[:-1] + ', "reference": "' + REFERENCE + '"}').encode())
    with sdk.Client.application("https://studio.invalid", lambda: "synthetic") as client:
        with pytest.raises(sdk.StudioRequestError) as failure:
            sdk.PricingWorkflow(client, _pricing_contract()).submit(INPUTS, request_key=KEY)
    assert (failure.value.code, failure.value.outcome) == ("invalid_response", "unknown")
    assert len(calls) == 1


@pytest.mark.parametrize("code", ["host_denied", "role_required"])
def test_application_gate_denies_before_admission(code):
    denial = Response(403, {"code": code})
    client = sdk.Client(Transport(denial, denial))
    for recovery, outcome in [(False, "rejected"), (True, "unknown")]:
        with pytest.raises(sdk.StudioRequestError) as error:
            client.submit_run(OTHER, {}, GENERIC_KEY, recovery=recovery)
        assert (error.value.code, error.value.outcome) == (code, outcome)


def test_two_active_pins_stay_independent_and_retirement_does_not_retarget_a_replay():
    older = _pricing_contract()
    newer = older.model_copy(deep=True)
    newer.release.id = OTHER
    newer.release.version += 1
    retired = _eligibility(
        older,
        eligible=False,
        reason="retired",
        replacement_id=OTHER,
        replacement_version=newer.release.version,
    )
    transport = Transport(
        Response(200, _eligibility(newer)),
        Response(200, _eligibility(older)),
        TimeoutError(),
        Response(200, retired),
        Response(202, ACK),
        Response(200, _status(older)),
        Response(200, RESULT),
    )
    client = sdk.Client(transport)
    bound = sdk.PricingWorkflow(client, older)
    assert sdk.PricingWorkflow(client, newer).check_release()["eligible"]
    assert bound.check_release()["eligible"]
    with pytest.raises(sdk.StudioRequestError) as lost:
        bound.submit(INPUTS, request_key=KEY)
    assert lost.value.outcome == "unknown"
    assert bound.check_release() == retired
    assert bound.submit(INPUTS, request_key=KEY, recovery=True).result() == RESULT
    sends = [options["json"] for method, _, options in transport.calls if method == "POST"]
    assert len(sends) == 2 and sends[0] == sends[1]
    assert sends[0]["release_id"] == older.release.id


@pytest.mark.parametrize("version", [True, 0, 2**53, "private-canary"])
def test_untrusted_replacement_metadata_is_not_a_referral(version):
    body = {"code": "release_inactive", "replacement_id": OTHER, "replacement_version": version}
    client = sdk.Client(Transport(Response(409, body)))
    contract = _contract(_ticket())
    with pytest.raises(sdk.StudioRequestError) as refused:
        _generic(client, contract).submit(
            contract.release.material.spec.example_input, request_key=GENERIC_KEY
        )
    assert refused.value.outcome == "rejected"
    assert (refused.value.replacement_id, refused.value.replacement_version) == (None, None)
    assert "private-canary" not in str(refused.value)


@pytest.mark.parametrize("pricing", [False, True])
@pytest.mark.parametrize("recovery", [False, True])
def test_provider_failure_before_first_send_or_during_recovery(pricing, recovery):
    def provider():
        raise TimeoutError("private-canary")

    with sdk.Client.application("https://studio.invalid", provider) as client:
        with pytest.raises(sdk.StudioRequestError) as failure:
            if pricing:
                workflow = sdk.PricingWorkflow(client, _pricing_contract())
                workflow.submit(INPUTS, request_key=KEY, recovery=recovery)
            else:
                client.submit_run("rel_" + "a" * 24, {}, "generic-key", recovery=recovery)
    assert failure.value.request_key == (KEY if pricing else "generic-key")
    assert failure.value.code == "application_not_sent"
    assert failure.value.outcome == ("unknown" if recovery else "not_sent")
    assert failure.value.__context__ is None
    assert "private-canary" not in str(failure.value)


@pytest.mark.parametrize("app", [True, False])
@pytest.mark.parametrize("key,segment", [(".", "~1"), ("..", "~2"), ("...", "..."), (KEY, KEY)])
def test_legacy_pricing_keys_have_canonical_recovery_paths(wire, app, key, segment):
    replies, calls = wire
    if app:
        client = sdk.Client.application("https://studio.invalid", lambda: "synthetic")
    else:
        replies.append({"csrf": "synthetic"})
        client = sdk.Client.loopback("http://127.0.0.1:8788")
        calls.clear()
    contract = _pricing_contract()
    release = contract.release
    status = _status(contract)
    replies.extend([ACK, status, status])
    with client:
        workflow = sdk.PricingWorkflow(client, contract)
        assert workflow.submit(INPUTS, request_key=key).reference == REFERENCE
        assert workflow.recover(key, INPUTS["request_id"]).reference == REFERENCE
        assert workflow.give_up_request(key) == status
    assert calls == [
        (
            "POST",
            REQUESTS,
            {**INPUTS, "workflow_id": release.workflow_id, "release_id": release.id, "key": key},
        ),
        ("GET", f"{REQUESTS}/by-key/{segment}", None),
        ("POST", f"{REQUESTS}/by-key/{segment}/give-up", None),
    ]


@pytest.mark.parametrize("pricing", [False, True])
@pytest.mark.parametrize(
    "reason", ["published", "suspended", "declined", "retired", "pricing_source_unavailable"]
)
def test_eligibility_is_not_a_submission_refusal(pricing, reason):
    contract = _pricing_contract() if pricing else _contract(_ticket())
    response = _eligibility(contract, eligible=False, reason=reason)
    if reason != "pricing_source_unavailable":
        response.update(replacement_id=OTHER, replacement_version=8)
    client = sdk.Client(Transport(Response(200, response)))
    workflow = (sdk.PricingWorkflow if pricing else _generic)(client, contract)
    assert workflow.check_release() == response


@pytest.mark.parametrize("read", ["eligibility", "run"])
def test_caller_registration_read_refusals_keep_their_diagnostic(read):
    client = sdk.Client(
        Transport(
            Response(403, {"code": "application_not_registered", "message": "private-canary"})
        )
    )
    workflow = _generic(client, _contract(_ticket()))
    with pytest.raises(sdk.StudioRequestError) as denied:
        (workflow.check_release if read == "eligibility" else workflow.reopen(RUN).inspect)()
    assert (denied.value.code, denied.value.outcome) == ("application_not_registered", "read_only")
    assert "private" not in str(denied.value)


@pytest.mark.parametrize("version,key", [(2, "."), (3, "..")])
def test_recover_and_consume_against_a_synthetic_token_studio(tmp_path, version, key):
    from studio_tests.test_pricing_application_api import REQUEST_ID, _decision, _desk

    with _desk(tmp_path, version) as (_, _, analyst, owner, reviewer, app, release):
        lock = analyst.get(f"/api/releases/{release['id']}/contract")
        assert lock.status_code == 200
        contract = sdk.ReleaseContract.load(lock.content)
        posts = []

        class InProcessApplication(ApplicationTransport):
            """The Studio fixture supplies a synthetic application identity and worker turn."""

            def request(self, method, url, **options):
                answer = app.request(method, url, **options)
                if method == "POST" and url == REQUESTS and answer.status_code == 202:
                    posts.append(answer.json()["reference"])
                    raise TimeoutError("Synthetic lost acknowledgement")
                return answer

        with sdk.Client(
            InProcessApplication("https://studio.invalid", lambda: "synthetic")
        ) as client:
            workflow = sdk.PricingWorkflow(client, contract)
            assert workflow.check_release()["reason"] == "active"
            with pytest.raises(sdk.StudioRequestError) as lost:
                workflow.submit({"request_id": REQUEST_ID}, request_key=key)
            assert (lost.value.request_key, lost.value.outcome) == (key, "unknown")
            recovered = workflow.recover(key, REQUEST_ID)
            assert posts == [recovered.reference]
            status = recovered.status()
            assert status["run_status"] == "in_review"
            result = _decision(reviewer, status["run_id"])
            assert recovered.result() == result
            assert workflow.give_up_request(key)["run_status"] == "approved"
            assert owner.post(f"/api/releases/{release['id']}/quarantine").status_code == 200
            assert workflow.check_release()["reason"] == "suspended"
            assert posts == [recovered.reference]
