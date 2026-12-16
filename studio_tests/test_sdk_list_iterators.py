"""Public sync and async clients must page through the real collection paths."""

from types import SimpleNamespace

import pytest
from workflow_studio_sdk import AsyncClient, Client, StudioRequestError
from workflow_studio_sdk.transports import LoopbackTransport


class Fake:
    def __init__(self, *pages):
        self.pages = iter(pages)
        self.paths = []

    def request(self, method, path, **options):
        assert method == "GET"
        self.paths.append(path)
        item = {"csrf": "synthetic"} if path == "/api/session" else next(self.pages)
        return SimpleNamespace(status_code=200, json=lambda: item)


def draft(i):
    return {"spec": {"id": f"flow-{i}"}, "revision": 1, "saved_at": "synthetic"}


def test_public_iterators_are_lazy_and_list_methods_follow_every_page():
    first = {"items": [draft(i) for i in range(50)], "next_cursor": "opaque_1"}
    last = {"items": [draft(50)], "next_cursor": None}
    transport = Fake(first, last, first, last)
    client = Client(transport)
    items = client.iter_workflows()
    assert transport.paths == ["/api/session"]
    assert next(items) == draft(0)
    assert transport.paths[-1] == "/api/workflows?limit=50"
    assert list(items) == [draft(i) for i in range(1, 51)]
    assert transport.paths[-1] == "/api/workflows?limit=50&cursor=opaque_1"
    assert client.workflows() == [draft(i) for i in range(51)]


def test_empty_filtered_pages_and_scope_are_preserved():
    transport = Fake(
        {"items": [], "next_cursor": "older"},
        {"items": [], "next_cursor": None},
        {"items": [], "next_cursor": None},
        {"items": [], "next_cursor": None},
        {"items": [], "next_cursor": None},
    )
    client = Client(transport)
    assert (
        list(client.iter_reviews(status="pending", workflow_id="my-flow", needs_attention=True))
        == []
    )
    assert list(client.iter_releases(workflow_id="my-flow", status="active")) == []
    assert list(client.iter_pricing_inbox(needs_attention=True)) == []
    assert list(client.iter_history(status="completed")) == []
    query = "/api/reviews?limit=50&status=pending&workflow_id=my-flow&needs_attention=true"
    assert transport.paths[1:] == [
        query,
        query + "&cursor=older",
        "/api/releases?limit=50&status=active&workflow_id=my-flow",
        "/api/pricing-review/v2/inbox?limit=50&needs_attention=true",
        "/api/runs?limit=50&status=completed",
    ]


@pytest.mark.parametrize(
    "bad",
    [
        {},
        [],
        {"items": [], "next_cursor": ""},
        {"items": [], "next_cursor": "bad&x=1"},
        {"items": [], "next_cursor": "a" * 513},
        {"items": [], "next_cursor": False},
        {"items": [draft(1)] * 51, "next_cursor": None},
        {"items": [{}], "next_cursor": None},
        {"items": [draft(1)], "next_cursor": None, "extra": "invalid"},
    ],
)
def test_malformed_pages_are_refused(bad):
    with pytest.raises(StudioRequestError):
        next(Client(Fake(bad)).iter_workflows())


def test_cycle_rejected_before_yielding_repeated_page():
    transport = Fake(
        *[
            {"items": [draft(i)], "next_cursor": token}
            for i, token in enumerate(("older", "oldest", "older"))
        ]
    )
    items = Client(transport).iter_workflows()
    assert next(items) == draft(0)
    assert next(items) == draft(1)
    with pytest.raises(StudioRequestError):
        next(items)


@pytest.mark.asyncio
async def test_async_reads_only_the_next_requested_page():
    transport = Fake(
        {"items": [draft(1)], "next_cursor": "second"},
        {"items": [draft(2)], "next_cursor": None},
    )
    async with AsyncClient(Client(transport)) as client:
        items = client.iter_workflows()
        assert await anext(items) == draft(1)
        assert transport.paths[-1] == "/api/workflows?limit=50"
        assert [row async for row in items] == [draft(2)]
        assert transport.paths[-1] == "/api/workflows?limit=50&cursor=second"


def test_loopback_collection_queries_are_narrow(monkeypatch):
    sent = []

    class Connection:
        def __init__(self, *args, **kwargs):
            sent.append(True)
            raise RuntimeError("no network")

    monkeypatch.setattr("workflow_studio_sdk.transports._LoopbackConnection", Connection)
    transport = LoopbackTransport("http://localhost:8765")
    for path in (
        "/api/reviews?limit=50&status=pending&workflow_id=my-flow&needs_attention=true&cursor=x_1",
        "/api/pricing-review/v2/inbox?limit=50&needs_attention=true",
    ):
        with pytest.raises(RuntimeError, match="no network"):
            transport.request("GET", path, json=None, headers={})
    for path in (
        "/api/workflows?limit=51",
        "/api/session?limit=50",
        "/api/workflows?limit=50&cursor=a&cursor=b",
        "/api/runs?limit=50&needs_attention=true",
    ):
        with pytest.raises(ValueError):
            transport.request("GET", path, json=None, headers={})
    assert len(sent) == 2
