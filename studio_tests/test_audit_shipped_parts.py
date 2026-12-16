"""Shipped registration uses the deployment system identity in the Auditor's journal."""

from studio_tests import entra_fixtures as fx
from studio_tests.test_pricing_v2_token_mode import _ok
from studio_tests.test_pricing_v2_token_mode import studio as studio


def test_shipped_operations_and_rules_record_a_system_actor(studio):
    _, caller = studio
    auditor = caller(fx.person(fx.OWNER, "Auditor"))
    for action in ("register_operation", "register_rule"):
        found = _ok(auditor.get("/api/audit", params={"actor": "deployment", "action": action}))
        assert found
        assert {entry["actor_kind"] for entry in found} == {"system"}
    assert _ok(auditor.post("/api/audit/verify"))["status"] == "ok"
