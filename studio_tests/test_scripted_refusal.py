"""The scripted model refuses one marked synthetic request, so a rehearsal can show a refusal."""

from workflow_studio_server.model_adapter import SCRIPTED_REFUSAL_ACR_ID, ScriptedAdapter

from studio_tests.test_pricing_runtime import _model_receipt, _packet, _studio, _submit


def test_the_marked_request_goes_to_review_without_a_draft_and_says_the_model_refused(tmp_path):
    service, release = _studio(tmp_path, ScriptedAdapter())
    try:
        run = _submit(service, release, acr_id=SCRIPTED_REFUSAL_ACR_ID)
        packet = _packet(service, run)["packet"]
        assert "ai_summary" not in packet["fields"]
        receipt = _model_receipt(service, run)
        assert receipt["payload"] == {}
        assert receipt["model"] == {
            "status": "refused",
            "requested_model": "scripted",
            "served_model": "scripted",
        }
        # Every other request is summarised as before.
        other = _submit(service, release, acr_id="ACR-7002")
        assert _model_receipt(service, other)["model"]["status"] == "candidate"
    finally:
        service.close()


def test_only_the_marked_value_is_refused():
    adapter = ScriptedAdapter()
    refused = adapter.invoke(
        "model.summary.v1", {"description": SCRIPTED_REFUSAL_ACR_ID, "customer_name": "AGR-1"}
    )
    assert refused.status == "refused" and refused.output is None
    near = adapter.invoke(
        "model.summary.v1",
        {"description": SCRIPTED_REFUSAL_ACR_ID[:-1] + "8", "customer_name": "AGR-1"},
    )
    assert near.status == "candidate"
