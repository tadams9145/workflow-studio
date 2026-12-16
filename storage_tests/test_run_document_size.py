"""06-SPECS section 2.2 item 12: measure a run document over a 20-step run.

If it passes 256 KiB, the run's events move to their own documents. The measured size is
printed for the lane's record.
"""

from workflow_studio_sdk import DecisionRequest
from workflow_studio_sdk.contracts import Edge, Node
from workflow_studio_server import reviews
from workflow_studio_server.contracts import encoded
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active
from studio_tests.test_reviews import workflow

LIMIT = 256 * 1024


def twenty_steps():
    spec = workflow()
    case = next(n for n in spec.nodes if n.id == "case")
    extra = [
        Node(
            id=f"lookup{n:02}",
            kind="operation",
            label=f"Read the case again ({n})",
            operation=case.operation,
            bindings=case.bindings,
            position={"x": 50.0 + 20 * n, "y": 400.0},
        )
        for n in range(15)
    ]
    order = ["case", *(node.id for node in extra), "customer", "draft", "review", "publish"]
    spec.id = "service-review-long"
    spec.nodes = [*spec.nodes[:1], *extra, *spec.nodes[1:]]
    spec.edges = [
        Edge(source=a, target=b, port="approved" if a == "review" else "next")
        for a, b in zip(order, order[1:], strict=False)
    ]
    assert len(order) == 20
    return spec


def test_a_run_document_over_20_steps_stays_under_256_kib(tmp_path, capsys):
    studio = Studio(tmp_path / "size.sqlite")
    try:
        spec = twenty_steps()
        studio.save("lab", spec, 0)
        release = publish_active(studio, "lab", spec.id, 1)["id"]
        run = studio.submit("lab", release, {"case_id": "CASE-1042"}, "size-run")
        assert studio.work_next()
        saved = reviews.ReviewRecord.model_validate(studio.items("review", "lab")[0])
        reviews.decide(
            studio,
            "lab",
            "reviewer",
            saved.packet.id,
            DecisionRequest(
                packet_digest=saved.packet_digest,
                decision="approve",
                reason="Checked the synthetic proposal and source evidence.",
                idempotency_key="size-decision",
            ),
        )
        assert studio.work_next()
        body = studio.get("run", run["id"], "lab")
        assert body["status"] == "completed"
        assert len({step["node_id"] for step in body["steps"]}) == 20
        size = len(encoded(body).encode())
        with capsys.disabled():
            print(f"\n7B2 run document over 20 steps: {size} bytes ({size / 1024:.1f} KiB)")
        assert size < LIMIT
    finally:
        studio.close()
