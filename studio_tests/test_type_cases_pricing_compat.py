"""The generic endpoints serve retained pricing evidence and submit a Finance request."""

from hashlib import sha256

import pytest
from workflow_studio_server import pricing_demo, pricing_summary

from studio_tests.pricing_fixtures import qualify_pricing_draft
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab


@pytest.mark.parametrize(
    ("with_ai", "expected"),
    [
        (True, "a94c4ff54d04df4542b078693cc2323c3da3cb7e2a36195036f714aacb41116c"),
        (False, "fafd81f588e7123524ee528ea680b4f2d2211cb819e1ec9a77ba4801bf30a0c8"),
    ],
)
def test_pricing_summary_text_keeps_its_exact_bytes(with_ai, expected):
    spec = pricing_demo.workflow(include_summary=with_ai)
    summary = pricing_summary.summarize(spec, {op.id: op for op in pricing_demo.operations()})
    assert sha256("\n".join(summary.text()).encode()).hexdigest() == expected


def test_generic_pricing_routes_read_the_same_cases_and_release_evidence(lab):
    spec = pricing_demo.workflow()
    saved = lab.save(spec.model_dump())
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    qualify_pricing_draft(lab.studio, revision)
    path = f"/api/workflows/{spec.id}"
    analyst = lab["analyst"]
    old = analyst.get(f"{path}/pricing-cases", params={"revision": revision})
    new = analyst.get(f"{path}/cases", params={"revision": revision})
    assert old.status_code == new.status_code == 200, (old.text, new.text)
    assert new.json() == old.json()
    state = new.json()
    tested = analyst.post(
        f"{path}/cases/test", json={"revision": revision, "cases": state["cases"]}
    )
    assert tested.status_code == 200, tested.text
    state = tested.json()
    confirmed = analyst.post(
        f"{path}/cases/confirm",
        json={
            "revision": revision,
            "results_digest": state["run"]["results_digest"],
            "summary_digest": state["summary"]["digest"],
        },
    )
    assert confirmed.status_code == 200, confirmed.text
    assert (
        confirmed.json()
        == analyst.get(f"{path}/pricing-cases", params={"revision": revision}).json()
    )
    published = lab.publish(spec.id, revision)
    assert published.status_code == 200, published.text
    rel = f"/api/releases/{published.json()['id']}"
    legacy = analyst.get(f"{rel}/pricing-cases")
    evidence = analyst.get(f"{rel}/evidence")
    assert legacy.status_code == evidence.status_code == 200, (legacy.text, evidence.text)
    assert legacy.json() == evidence.json()


def test_pricing_request_form_registers_the_source_and_reaches_review(lab):
    spec = pricing_demo.workflow()
    saved = lab.save(spec.model_dump())
    assert saved.status_code == 200, saved.text
    revision = saved.json()["revision"]
    qualify_pricing_draft(lab.studio, revision)
    published = lab.publish(spec.id, revision)
    assert published.status_code == 200, published.text
    rid = published.json()["id"]
    assert lab.activate(rid).status_code == 200
    body = {"form": {"requested": "120.00"}, "idempotency_key": "pricing-form-request"}
    requester = lab["requester"]
    submitted = requester.post(f"/api/releases/{rid}/requests", json=body)
    assert submitted.status_code == 202, submitted.text
    lab.work()
    run = lab.run(submitted.json()["id"])
    assert run["status"] == "awaiting_review", run
    assert len(lab.studio.items("finance_case", "lab")) == 1
    review = lab["reviewer"].get(f"/api/reviews/{run['approval']['review_id']}")
    assert review.status_code == 200, review.text
    assert review.json()["packet"]["fields"]["route"]["action"] == "route"
    assert review.json()["packet"]["origins"]["ai_summary"] == "ai_draft"
    retry = requester.post(f"/api/releases/{rid}/requests", json=body)
    assert retry.status_code == 202, retry.text
    assert retry.json()["id"] == run["id"]
    assert len(lab.studio.items("finance_case", "lab")) == 1
