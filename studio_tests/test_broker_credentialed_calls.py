"""Credentialed calls go only to their configured address, and a source's as-of time is its
own (``06-SPECS.md`` 4.3, 4.6 and 7; lanes 7D and 9A).

The network is an in-process stand-in: no socket is opened, every address is synthetic and
never resolved, and no token or credential is real.
"""

import email.message
import io
import urllib.request
import urllib.response
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from workflow_studio_server import freshness
from workflow_studio_server.broker import gateway
from workflow_studio_server.broker.adapters import Unreachable
from workflow_studio_server.broker.gateway import (
    GatewayAdapter,
    ManagedIdentityToken,
    urllib_transport,
)
from workflow_studio_server.broker.pricing_source import AS_OF_HEADER, DATA_HEADER, VERSION_HEADER
from workflow_studio_server.broker.pricing_source import SourceError as ContractSourceError
from workflow_studio_server.broker.remote import BrokerUnreachable, RemoteBroker
from workflow_studio_server.broker.source_http import HttpContractSource

from studio_tests.test_broker import CASE, SUMMARY, _call

# --- credentialed calls go to their configured address only --------------------------------


class _Network(urllib.request.BaseHandler):
    """An in-process stand-in for the network, ahead of urllib's own HTTP handlers. A request
    to ``FIRST`` is answered with a redirect to ``SECOND``; one to ``SECOND`` with ``{}``. No
    socket is opened: every address is synthetic and never resolved."""

    handler_order = 1

    def __init__(self) -> None:
        self.seen: list[tuple[str, str, str]] = []

    def _open(self, request: urllib.request.Request):
        authorization = request.get_header("Authorization") or ""
        self.seen.append((request.get_method(), request.full_url, authorization))
        headers = email.message.Message()
        if request.full_url.startswith(FIRST):
            headers["Location"] = SECOND
            code, reason = 302, "Found"
        else:
            headers["Content-Type"] = "application/json"
            code, reason = 200, "OK"
        answer = urllib.response.addinfourl(io.BytesIO(b"{}"), headers, request.full_url, code)
        answer.msg = reason
        return answer

    http_open = https_open = _open


FIRST = "https://first.invalid"
SECOND = "https://second.invalid/elsewhere"


@pytest.fixture
def network(monkeypatch):
    stand_in = _Network()
    monkeypatch.setattr(gateway, "_opener", gateway.credentialed_opener(stand_in))
    return stand_in


def test_the_stand_in_would_show_a_followed_redirect():
    """The check below means something: urllib's usual opener, given the same stand-in, follows
    the redirect and sends the token on to the other address."""
    stand_in = _Network()
    usual = urllib.request.build_opener(stand_in)
    request = urllib.request.Request(
        FIRST + "/v1/chat", data=b"{}", headers={"Authorization": "Bearer synthetic"}
    )
    with usual.open(request, timeout=5):
        pass
    assert [(url, token) for _, url, token in stand_in.seen] == [
        (FIRST + "/v1/chat", "Bearer synthetic"),
        (SECOND, "Bearer synthetic"),
    ]


def test_the_credentialed_transport_does_not_follow_a_redirect(network):
    answer = urllib_transport(
        FIRST + "/v1/chat",
        {"Authorization": "Bearer synthetic-token", "Content-Type": "application/json"},
        b"{}",
        5,
    )
    assert answer.status == 302
    assert [(method, url) for method, url, _ in network.seen] == [("POST", FIRST + "/v1/chat")]


def test_a_redirected_model_gateway_answers_unavailable(network):
    adapter = GatewayAdapter(
        endpoint=FIRST + "/v1/chat",
        deployment="synthetic-deployment",
        audience="synthetic-audience",
        token=lambda audience: "synthetic-token",
        operations={SUMMARY.id: SUMMARY}.get,
    )
    reply = adapter.invoke(SUMMARY.id, dict(SUMMARY.example_input))
    assert (reply.status, reply.output) == ("unavailable", None)
    assert [url for _, url, _ in network.seen] == [FIRST + "/v1/chat"]


def test_a_redirected_broker_service_is_unreachable(network):
    remote = RemoteBroker(FIRST, "synthetic-audience", lambda audience: "synthetic-token")
    with pytest.raises(BrokerUnreachable):
        remote.invoke(_call(CASE))
    assert len(network.seen) == 1 and network.seen[0][1].startswith(FIRST)


def test_a_redirected_identity_endpoint_gives_no_token(network):
    token = ManagedIdentityToken(
        {"IDENTITY_ENDPOINT": FIRST + "/token", "IDENTITY_HEADER": "synthetic-header"}
    )
    with pytest.raises(Unreachable):
        token("synthetic-audience")
    assert len(network.seen) == 1 and network.seen[0][1].startswith(FIRST)


class _Auth(httpx.Auth):
    def auth_flow(self, request):
        request.headers["Authorization"] = "Bearer synthetic-token"
        yield request


@pytest.mark.parametrize(
    "endpoint", ["http://source.invalid", "http://10.0.0.5:8080", "http://localhost:8804"]
)
def test_a_source_credential_is_never_sent_over_plain_http_off_this_machine(endpoint):
    with pytest.raises(ValueError, match="invalid_source_endpoint"):
        HttpContractSource(endpoint, "synthetic", auth=_Auth())
    # Without a credential the in-process synthetic stand-ins keep working.
    assert HttpContractSource(endpoint, "synthetic").endpoint == endpoint


@pytest.mark.parametrize("endpoint", ["https://source.invalid", "http://127.0.0.1:8804"])
def test_a_source_credential_is_accepted_over_https_or_on_this_machine(endpoint):
    assert HttpContractSource(endpoint, "synthetic", auth=_Auth()).endpoint == endpoint


def test_a_source_redirect_is_refused_and_not_followed():
    seen: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url.host))
        return httpx.Response(
            302,
            headers={"Location": "https://elsewhere.invalid/v1/request", DATA_HEADER: "synthetic"},
        )

    source = HttpContractSource(
        "https://source.invalid", "synthetic", auth=_Auth(), transport=httpx.MockTransport(respond)
    )
    with pytest.raises(ContractSourceError) as refused:
        source.read("request", request_id="REQ-1")
    assert refused.value.status == "refused"
    assert seen == ["source.invalid"]


# --- the source's own as-of time, and the time the adapter observed the answer -------------


def _request_answer(headers):
    body = (
        b'{"agreement_id":"AGR-1","change_type":"price","raiser_id":"R-1","edition":"e1",'
        b'"resubmission":0,"status":"submitted","notes":""}'
    )
    return httpx.MockTransport(
        lambda request: httpx.Response(
            200,
            content=body,
            headers={
                "Content-Type": "application/json",
                DATA_HEADER: "synthetic",
                VERSION_HEADER: "v1",
                **headers,
            },
        )
    )


def test_the_source_as_of_time_is_its_own_and_otherwise_the_adapters_observation():
    observed = datetime(2026, 12, 1, 12, tzinfo=UTC)
    stated = observed - timedelta(minutes=5)
    given = HttpContractSource(
        "https://source.invalid",
        "synthetic",
        transport=_request_answer({AS_OF_HEADER: stated.isoformat()}),
        clock=lambda: observed,
    ).read("request", request_id="REQ-1")
    assert given.observation.as_of == stated
    none_given = HttpContractSource(
        "https://source.invalid",
        "synthetic",
        transport=_request_answer({}),
        clock=lambda: observed,
    ).read("request", request_id="REQ-1")
    assert none_given.observation.as_of == observed


def test_a_source_time_after_the_check_never_counts_as_fresh():
    """A source cannot make its answer look fresher than the moment it is checked: the review's
    freshness rule takes an as-of time later than now as not fresh, so the packet is read
    again rather than decided on."""
    now = datetime(2026, 12, 1, 12, tzinfo=UTC)
    assert freshness.source_is_fresh(now, now - timedelta(seconds=30), 60)
    assert not freshness.source_is_fresh(now, now + timedelta(seconds=1), 60)
    assert not freshness.source_is_fresh(now, now + timedelta(days=365), 60)
