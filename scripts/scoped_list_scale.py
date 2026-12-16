"""Synthetic F15 proof through the real signed SQLite store, ASGI routes and Python SDK.

Run from the checkout with the workspace packages on PYTHONPATH. No HTTP listener, source
or model work. Fixture rows are minimal signed documents for *listing*, not a claim that
these requests ran or passed activation. The one ephemeral key and database die here.
"""

import json
import secrets
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier
from time import monotonic

from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server import demo_identities, scope_grants
from workflow_studio_server.api import create_app
from workflow_studio_server.api_limits import ApiLimits
from workflow_studio_server.contracts import digest
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import enroll_test_principal

ROOT = "/api/pricing-review/v2"
FLOW = "synthetic-old"
TEAM = "scale"


def _flow(n):
    return FLOW if n == 0 else f"flow-{n}"


def _run(n, now, old):
    return {
        "id": f"pr2-{n:032x}",
        "request_id": f"SYN-{n}",
        "resubmission": 0,
        "workflow_id": FLOW if n % 7 != 4 else "unrelated",
        "division": "SYN-NEPTUNE" if n % 7 == 5 else "SYN-MERCURY",
        "status": "closed" if n % 7 == 6 else "in_review",
        "created_at": now,
        "type_id": pack.TYPE_ID,
        "version": 2,
        "submitter": "requester",
        "packet": {
            "route": {"id": "standard-review", "label": "Standard review"},
            "comparison": [],
            "draft": None,
        },
        "release": {
            "release_id": "rel_" + "0" * 24,
            "release_digest": "0" * 64,
            "guideline": {"version": 1},
            "nodes": [],
        },
        "source_evidence": {"as_of": old if n == 0 else now, "latest": now},
    }


def _seed(s, size, now, old):
    for start in range(0, size + 1, 250):
        with s.store.write() as tx:
            for n in range(start, min(size + 1, start + 250)):
                run = _run(n, now, old)
                tx.insert(admission.RUNS, run["id"], TEAM, run)
                name = _flow(n)
                spec = {
                    "id": name,
                    "name": "Synthetic",
                    "inputs": [],
                    "example_input": {},
                    "nodes": [{"id": "end", "kind": "publish", "label": "End"}],
                    "edges": [],
                }
                tx.insert("draft", name, TEAM, {"revision": 1, "spec": spec, "saved_at": now})
                material = {"team": TEAM, "spec": spec, "operations": {}}
                release = {
                    "id": f"rel_{n:024x}",
                    "workflow_id": name,
                    "version": 1,
                    "created_at": now,
                    "material": material,
                    "digest": digest(material),
                }
                tx.insert("release", release["id"], TEAM, release)
                tx.insert(
                    "release_governance",
                    release["id"],
                    TEAM,
                    {
                        "release_digest": release["digest"],
                        "authors": ["analyst"],
                        "publisher": "analyst",
                        "published_at": now,
                        "status": "active" if n == 0 else "published",
                    },
                )
                ref = f"request-{n}"
                tx.insert(
                    admission.PENDING,
                    ref,
                    TEAM,
                    {
                        "submitter": "requester" if n % 2 == 0 else "developer",
                        "source_request_id": f"SYN-{n}",
                        "state": "being_admitted",
                        "reference": ref,
                        "workflow_id": FLOW,
                    },
                )


def _check(actual, expected):
    assert len(actual) == len(set(actual)), "duplicate"
    assert actual == expected, (len(actual), len(expected), "missing or out of order")
    return len(actual)


def exercise(size, directory):
    start = monotonic()
    with ExitStack() as stack:
        key = secrets.token_bytes(32)
        s = Studio(Path(directory) / "scale.sqlite", key_provider=lambda: key)
        stack.callback(s.close)
        demo_identities.seed_local_roles(s, TEAM)
        admission.seed_local_scopes(s, TEAM)
        now = s.clock()
        old = (datetime.fromisoformat(now) - timedelta(days=2)).isoformat()
        _seed(s, size, now, old)
        app = create_app(s, limits=ApiLimits({"STUDIO_LIMIT_API_CALLS_PER_MINUTE": "10000"}))
        writer = None
        rendezvous = Barrier(2, timeout=15)

        @app.middleware("http")
        async def race_continuation(request, call_next):
            # Both operations are in flight before either can take the store lock.
            if writer is not None and request.url.path == ROOT + "/inbox":
                rendezvous.wait()
            return await call_next(request)

        def connect(subject):
            http = stack.enter_context(TestClient(app))
            enroll_test_principal(http, subject, TEAM)
            return Client(http)

        reviewer, sender = connect("reviewer"), connect("requester")
        expected = [f"pr2-{i:032x}" for i in range(size, -1, -1) if i % 7 < 4]
        release = reviewer.current_release(FLOW)
        assert release and release["id"] == "rel_" + "0" * 24
        assert reviewer.get_workflow(FLOW)["spec"]["id"] == FLOW
        assert [r["id"] for r in reviewer.iter_releases(workflow_id=FLOW, status="active")] == [
            release["id"]
        ]
        assert [
            r["id"] for r in reviewer.iter_pricing_inbox(workflow_id=FLOW, needs_attention=True)
        ] == [expected[-1]]
        counts = {
            "newer_per_kind": size,
            "drafts": _check(
                [r["spec"]["id"] for r in reviewer.iter_workflows()],
                [_flow(n) for n in range(size, -1, -1)],
            ),
            "releases": _check(
                [r["id"] for r in reviewer.iter_releases()],
                [f"rel_{n:024x}" for n in range(size, -1, -1)],
            ),
            "own_requests": _check(
                [r["reference"] for r in sender.iter_pricing_requests()],
                [f"request-{n}" for n in range(size, -1, -1) if not n % 2],
            ),
            "waiting_runs": _check(
                [r["id"] for r in reviewer.iter_pricing_runs(workflow_id=FLOW, status="in_review")],
                expected,
            ),
        }
        path = ROOT + "/inbox"
        http = reviewer.transport
        calls = 0
        seen, cursors = [], set()
        query = {"limit": 50, "workflow_id": FLOW}

        def mutate(after, returned):
            run = _run((size + after) * 7, now, old)
            rendezvous.wait()
            with s.store.write() as tx:
                tx.insert(admission.RUNS, run["id"], TEAM, run)
                tx.delete(admission.RUNS, returned, TEAM)
            return run["id"]

        pool = stack.enter_context(ThreadPoolExecutor(max_workers=1))
        concurrent = 0
        while True:
            response = http.get(path, params=query)
            if writer is not None:
                newest = writer.result(timeout=15)
                writer = None
                concurrent += 1
            assert response.status_code == 200
            answer = response.json()
            calls += 1
            assert 0 < len(answer["items"]) <= 50
            seen.extend(item["id"] for item in answer["items"])
            cursor = answer["next_cursor"]
            if cursor is None:
                break
            assert cursor not in cursors and calls <= size
            cursors.add(cursor)
            query["cursor"] = cursor
            if calls == 1:
                # Remove one unseen record before the race so survivors are deterministic.
                with s.store.write() as tx:
                    tx.delete(admission.RUNS, expected[50], TEAM)
            writer = pool.submit(mutate, calls, seen[-1])
        assert concurrent == calls - 1 and concurrent > 0
        assert http.get(path, params={"limit": 1}).json()["items"][0]["id"] == newest
        counts["inbox_survivors"] = _check(seen, expected[:50] + expected[51:])
        counts.update(
            pages=calls,
            inserts=calls - 1,
            removals=calls,
            duplicates=0,
            omissions=0,
            concurrent_requests=concurrent,
        )
        scope_grants.change(s, TEAM, "release-owner", pack.TYPE_ID, "reviewer", [])
        revoked = http.get(path, params=query)
        assert revoked.status_code == 422 and revoked.json()["code"] == "invalid_cursor"
        assert not list(reviewer.iter_pricing_inbox())
        counts.update(after_revocation=0, seconds=round(monotonic() - start, 3))
        return counts


if __name__ == "__main__":
    scratch = Path(".demo-tmp")
    scratch.mkdir(exist_ok=True)
    for total in (101, 1_000, 25_000):
        with TemporaryDirectory(dir=scratch) as work:
            print(json.dumps(exercise(total, work), sort_keys=True), flush=True)
