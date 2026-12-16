"""The broker in its in-process form, and studio's client of it (lane 7D; check PC-10)."""

import json
from collections.abc import Mapping

import pytest
from workflow_studio_server import fixtures
from workflow_studio_server.broker import client as broker_client
from workflow_studio_server.broker.adapters import (
    FixtureSource,
    TimedOut,
    Unreachable,
    prompt_digest,
)
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.gateway import GatewayAdapter, Response, from_environment
from workflow_studio_server.broker.table import (
    OperationTable,
    WriteEffectRefused,
    reference,
    shipped_operations,
    shipped_table,
)
from workflow_studio_server.contracts import Denied, Operation, digest, encoded
from workflow_studio_server.interfaces.broker import (
    SERVED_MODEL_MISMATCH,
    Binding,
    BrokerCall,
    CallLimits,
    ModelAnswered,
    SourceAnswered,
)
from workflow_studio_server.model_adapter import (
    AdapterSettingError,
    Reply,
    ScriptedAdapter,
    from_setting,
)

from studio_tests.test_pricing_runtime import Fixed, _model_receipt, _studio, _submit

MARKER = "PRIVATE-REQUEST-MARKER-7D"
SUMMARY = next(o for o in fixtures.operations() if o.id == "model.summary.v1")
CASE = next(o for o in fixtures.operations() if o.id == "case.lookup.v1")


def _binding(run_kind="real", attempt=1, inputs=None):
    return Binding("lab", "run_1", "step", "call_1", attempt, digest(inputs or {}), run_kind)


def _call(operation=SUMMARY, inputs=None, *, run_kind="real", ref=None):
    inputs = dict(operation.example_input) if inputs is None else inputs
    return BrokerCall(
        ref or reference(operation),
        inputs,
        _binding(run_kind, inputs=inputs),
        CallLimits(90, 1024 * 1024, 60_000),
    )


def _broker(model=None, **options):
    options.setdefault("table", shipped_table(workspace_operations=True))
    return Broker(model=model or ScriptedAdapter(), **options)


class Counting:
    def __init__(self, *replies):
        self.replies = list(replies)
        self.calls = 0

    def invoke(self, operation_id: str, inputs: Mapping[str, object]) -> Reply:
        self.calls += 1
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if isinstance(reply, BaseException):
            raise reply
        return reply


# --- the operation table ------------------------------------------------------------------


def test_the_table_holds_the_shipped_operations_and_refuses_unknown_or_changed_ones():
    table = shipped_table(workspace_operations=False)
    for operation in shipped_operations():
        assert table.resolve(reference(operation), "any-workspace") == operation
    changed = Operation.model_validate(
        {**SUMMARY.model_dump(), "description": "A changed prompt is a new operation."}
    )
    # A shipped ID at a digest the image does not ship is refused, and cannot be approved.
    assert table.resolve(reference(changed), "lab") is None
    assert not shipped_table(workspace_operations=True).approve("lab", changed)
    unknown = Operation.model_validate({**CASE.model_dump(), "id": "unknown.read.v1"})
    assert table.resolve(reference(unknown), "lab") is None
    assert not table.approve("lab", unknown)  # The production table takes no approvals.


def test_a_workspace_operation_is_answered_only_where_and_while_it_is_approved():
    table = shipped_table(workspace_operations=True)
    own = Operation.model_validate({**CASE.model_dump(), "id": "workspace.read.v1"})
    other = Operation.model_validate({**own.model_dump(), "description": "Another version."})
    # The call names an operation by ID and digest; nothing it carries puts one in the table.
    assert table.resolve(reference(own), "lab") is None
    assert table.approve("lab", own)
    assert table.resolve(reference(own), "lab") == own
    assert table.resolve(reference(own), "east") is None  # Scoped to its workspace.
    assert table.resolve(reference(other), "lab") is None  # And to its approved digest.
    table.revoke("lab", own.id)
    assert table.resolve(reference(own), "lab") is None


def test_studio_approves_into_the_table_only_what_its_workspace_approved(tmp_path):
    from workflow_studio_server.demo_identities import seed_local_roles
    from workflow_studio_server.row_auth import disposable_store_key
    from workflow_studio_server.runtime import Studio

    own = Operation.model_validate({**CASE.model_dump(), "id": "workspace.read.v1"})
    studio = Studio(tmp_path / "scoped.sqlite", key_provider=disposable_store_key())
    try:
        for team in ("lab", "east"):
            seed_local_roles(studio, team)
        studio.register("lab", own, actor="developer")
        step = broker_client.StepCall("lab", "run_x", "read", "real")
        with studio.broker_client.bound(step), pytest.raises(broker_client.Refusal) as unapproved:
            studio.broker_client.read(own, {"case_id": "CASE-1042"})
        assert unapproved.value.code == "operation_unknown"
        studio.approve("lab", own.id, actor="release-owner")
        with studio.broker_client.bound(step):
            assert studio.broker_client.read(own, {"case_id": "CASE-1042"})["priority"] == "high"
        # Another workspace never approved it, so the broker does not answer it there.
        elsewhere = broker_client.StepCall("east", "run_y", "read", "real")
        with studio.broker_client.bound(elsewhere), pytest.raises(broker_client.Refusal):
            studio.broker_client.read(own, {"case_id": "CASE-1042"})
        # A revoked approval takes the operation out of the table again.
        studio.put("operation_governance", own.id, "lab", {"approved_by": None})
        with studio.broker_client.bound(step), pytest.raises(broker_client.Refusal):
            studio.broker_client.read(own, {"case_id": "CASE-1042"})
    finally:
        studio.close()


def test_an_operation_that_writes_cannot_be_registered():
    table = OperationTable(workspace_operations=False)
    with pytest.raises(WriteEffectRefused) as refused:
        table.register(CASE, "write")
    assert refused.value.code == "write_effect_refused"
    ref = reference(CASE)
    write = type(ref)(ref.id, ref.digest, "write")
    assert shipped_table(workspace_operations=True).resolve(write, "lab") is None


# --- the broker's answers -----------------------------------------------------------------


@pytest.mark.parametrize(
    ("reply", "status"),
    [
        (Reply("refused", None, "m", "m"), "refused"),
        (Reply("unavailable", None, "m", "m"), "unavailable"),
        (Reply("candidate", {"summary": 7}, "m", "m"), "malformed"),
        (Reply("candidate", None, "m", "m"), "malformed"),
        (Reply("candidate", {"summary": "ok"}, "m", "not ascii é"), "malformed"),
        (TimedOut(), "timeout"),
        (RuntimeError("SENSITIVE"), "unavailable"),
    ],
)
def test_a_refusal_a_timeout_and_a_malformed_answer_each_have_their_status(reply, status):
    answer = _broker(Counting(reply)).invoke(_call())
    assert answer.status == status and answer.output is None
    assert "SENSITIVE" not in repr(answer)


def test_an_answer_names_what_answered_and_the_prompt_digest():
    answer = _broker().invoke(_call())
    assert answer.status == "ok" and answer.output is not None
    assert answer.observation.answered_by == ModelAnswered(
        "scripted", "scripted", prompt_digest(SUMMARY)
    )
    assert answer.observation.output_digest == digest(answer.output)
    assert answer.observation.input_tokens > 0 and answer.observation.output_tokens > 0
    read = _broker().invoke(_call(CASE, {"case_id": "CASE-1042"}))
    assert read.status == "ok"
    assert read.observation.answered_by == SourceAnswered("fixture", digest(CASE), "synthetic")


def test_an_adapter_tries_again_once_only_when_it_could_not_connect():
    ok = Reply("candidate", {"summary": "Synthetic."}, "m", "m")
    adapter = Counting(Unreachable(False), ok)
    assert _broker(adapter).invoke(_call()).status == "ok" and adapter.calls == 2
    adapter = Counting(Unreachable(False), Unreachable(False), ok)
    assert _broker(adapter).invoke(_call()).status == "unavailable" and adapter.calls == 2
    adapter = Counting(Unreachable(True), ok)
    assert _broker(adapter).invoke(_call()).status == "unavailable" and adapter.calls == 1


def test_the_broker_refuses_a_malformed_input_and_a_call_past_its_limits():
    broker = _broker(limits={**_broker().limits, "input_bytes": 64, "model_calls_per_minute": 2})
    assert broker.invoke(_call(inputs={"customer_name": 3})).status == "refused"
    assert broker.invoke(_call(inputs={"customer_name": "x" * 80, "description": "y"})).status == (
        "limited"
    )
    small = {"customer_name": "a", "description": "b"}
    statuses = [broker.invoke(_call(inputs=small)).status for _ in range(3)]
    assert statuses == ["ok", "ok", "limited"]
    big = Counting(Reply("candidate", {"summary": "z" * 400}, "m", "m"))
    capped = _broker(big, limits={**_broker().limits, "output_bytes": 128})
    assert capped.invoke(_call()).status == "limited"
    unknown = reference(Operation.model_validate({**CASE.model_dump(), "id": "other.read.v1"}))
    assert (
        _broker(table=shipped_table(workspace_operations=False)).invoke(_call(ref=unknown)).status
        == "refused"
    )


def test_a_case_run_is_answered_from_recorded_examples_and_never_by_the_adapter():
    adapter = Counting(RuntimeError("a live adapter must not be called"))
    answer = _broker(adapter).invoke(_call(run_kind="case"))
    assert answer.status == "ok" and adapter.calls == 0
    assert answer.observation.answered_by.served == "scripted"


def test_the_production_profile_never_answers_a_real_run_from_a_script_or_a_fixture():
    broker = _broker(profile="production", table=shipped_table(workspace_operations=False))
    assert broker.invoke(_call()).status == "refused"
    assert broker.invoke(_call(CASE, {"case_id": "CASE-1042"})).status == "refused"
    assert broker.invoke(_call(run_kind="case")).status == "ok"
    with pytest.raises(ValueError):
        _broker(profile="staging")


def test_the_broker_log_has_a_line_for_every_attempt_and_no_content():
    broker = _broker(Counting(Reply("candidate", {"summary": MARKER}, "m", "m")))
    broker.invoke(_call(inputs={"customer_name": MARKER, "description": MARKER}))
    broker.invoke(_call(CASE, {"case_id": "CASE-1042"}))
    assert len(broker.log.lines) == 2
    assert MARKER not in json.dumps(list(broker.log.lines), default=str)
    line = broker.log.lines[0]
    assert {"operation", "binding", "status", "input_bytes", "output_bytes", "milliseconds"} <= set(
        line
    )
    assert line["answered_by"]["prompt_digest"] == prompt_digest(SUMMARY)


# --- studio's client ----------------------------------------------------------------------


def _quiet(service):
    pauses: list[float] = []
    service.broker_client._sleep = pauses.append
    return pauses


def test_each_step_call_saves_its_intent_first_and_a_receipt_bound_to_it(tmp_path):
    service, release = _studio(tmp_path)
    try:
        run = _submit(service, release)
        receipt = _model_receipt(service, run)
        saved = service.broker_client.receipt_for("lab", receipt["id"])
        assert saved is not None and saved["status"] == "ok"
        binding = saved["binding"]
        assert (binding["run_id"], binding["step_id"]) == (run["id"], receipt["node_id"])
        assert binding["inputs_digest"] == receipt["request_digest"]
        assert binding["call_id"] == broker_client.call_id("lab", run["id"], receipt["node_id"])
        intent = service.get("broker_intent", binding["call_id"], "lab")
        assert intent["binding"]["attempt"] == 1
        assert saved["observation"]["answered_by"]["prompt_digest"] == prompt_digest(
            Operation.model_validate(
                service.release("lab", run["release_id"])["material"]["operations"][
                    receipt["operation_id"]
                ]
            )
        )
        # Every source step of the run has a broker receipt too.
        for receipt_id in run["receipts"].values():
            step = service.receipt("lab", run["id"], receipt_id)
            if step["operation_id"].startswith("finance."):
                assert service.broker_client.receipt_for("lab", receipt_id)["status"] == "ok"
    finally:
        service.close()


def test_a_receipt_is_refused_without_a_saved_intent_or_with_another_binding(tmp_path):
    service, release = _studio(tmp_path)
    try:
        run = _submit(service, release)
        receipt = _model_receipt(service, run)
        saved = service.broker_client.receipt_for("lab", receipt["id"])
        moved = {**saved, "binding": {**saved["binding"], "step_id": "another-step"}}
        service.put("broker_receipt", receipt["id"], "lab", moved)
        with pytest.raises(Denied) as denied:
            service.receipt("lab", run["id"], receipt["id"])
        assert denied.value.code == "evidence_integrity"
        service.put("broker_receipt", receipt["id"], "lab", saved)
        service.receipt("lab", run["id"], receipt["id"])
        service.db.execute(
            "DELETE FROM documents WHERE kind='broker_intent' AND id=?",
            (saved["binding"]["call_id"],),
        )
        with pytest.raises(Denied):
            service.receipt("lab", run["id"], receipt["id"])
        step = broker_client.StepCall("lab", run["id"], receipt["node_id"], "real")
        step.receipt = broker_client.Receipt(
            broker_client._ref(saved["operation"]),
            broker_client._binding(saved["binding"]),
            "ok",
            broker_client._observation(saved["observation"]),
        )
        with pytest.raises(Denied) as unbound:
            service.broker_client.save_receipt(lambda *_: None, "rcp_x", step)
        assert unbound.value.code == "receipt_unbound"
    finally:
        service.close()


def test_a_model_call_that_stays_unavailable_is_tried_twice_more_then_goes_to_review(tmp_path):
    adapter = Counting(Reply("unavailable", None, "m", "m"))
    service, release = _studio(tmp_path, adapter)
    pauses = _quiet(service)
    try:
        run = _submit(service, release)
        assert run["status"] == "awaiting_review" and adapter.calls == 3 and len(pauses) == 2
        receipt = _model_receipt(service, run)
        assert receipt["model"]["status"] == "unavailable" and receipt["payload"] == {}
        saved = service.broker_client.receipt_for("lab", receipt["id"])
        attempts = [
            line["binding"]["attempt"]
            for line in service.broker.log.lines
            if line["operation"] == receipt["operation_id"]
        ]
        assert attempts == [1, 2, 3] and saved["binding"]["attempt"] == 3
        calls = {
            line["binding"]["call_id"]
            for line in service.broker.log.lines
            if line["operation"] == receipt["operation_id"]
        }
        assert calls == {saved["binding"]["call_id"]}
    finally:
        service.close()


def test_a_refusal_is_not_tried_again(tmp_path):
    adapter = Counting(Reply("refused", None, "m", "m"))
    service, release = _studio(tmp_path, adapter)
    pauses = _quiet(service)
    try:
        assert _submit(service, release)["status"] == "awaiting_review"
        assert adapter.calls == 1 and pauses == []
    finally:
        service.close()


def test_a_lost_connection_to_the_broker_is_retried(tmp_path):
    service, release = _studio(tmp_path)
    _quiet(service)
    real = service.broker.invoke
    lost = {"left": 2}

    def flaky(call):
        if call.operation.effect == "generate" and lost["left"]:
            lost["left"] -= 1
            raise ConnectionError("lost")
        return real(call)

    service.broker.invoke = flaky  # type: ignore[method-assign]
    try:
        run = _submit(service, release)
        assert _model_receipt(service, run)["model"]["status"] == "candidate"
    finally:
        service.close()


@pytest.mark.parametrize(
    "reply",
    [
        Reply("candidate", {"summary": "Synthetic."}, "approved-model", "another-model"),
        Reply("refused", None, "approved-model", "another-model"),
    ],
)
def test_a_model_that_served_other_than_asked_holds_the_run_and_raises_an_alert(tmp_path, reply):
    service, release = _studio(tmp_path, Counting(reply))
    try:
        run = _submit(service, release)
        assert run["status"] == "blocked"
        assert run["reason"]["code"] == SERVED_MODEL_MISMATCH
        assert [a["alert"] for a in service.broker.log.alerts] == [SERVED_MODEL_MISMATCH]
    finally:
        service.close()


def test_a_prompt_other_than_the_approved_one_holds_the_run(tmp_path, monkeypatch):
    service, release = _studio(tmp_path)
    monkeypatch.setattr(
        "workflow_studio_server.broker.core.prompt_digest", lambda operation: "0" * 64
    )
    try:
        run = _submit(service, release)
        assert run["status"] == "blocked" and run["reason"]["code"] == SERVED_MODEL_MISMATCH
    finally:
        service.close()


@pytest.mark.parametrize(
    ("limit", "value", "code"),
    [
        ("model_calls_per_run", 2, "model_calls_limited"),
        ("model_tokens_per_run", 1, "model_tokens_limited"),
        ("model_tokens_per_day", 1, "model_budget_spent"),
    ],
)
def test_the_model_limits_are_checked_before_a_model_is_called(tmp_path, limit, value, code):
    adapter = Counting(Reply("unavailable", None, "m", "m", 5, 5))
    service, release = _studio(tmp_path, adapter)
    _quiet(service)
    service.broker_client.limits[limit] = value
    try:
        run = _submit(service, release)
        assert run["status"] == "awaiting_review"
        receipt = _model_receipt(service, run)
        assert receipt["model"]["status"] == "unavailable"
        saved = service.broker_client.receipt_for("lab", receipt["id"])
        assert saved["status"] == "limited" and saved["reason"] == code
        assert adapter.calls == (2 if limit == "model_calls_per_run" else 1)
        if limit == "model_tokens_per_day":
            assert "model_budget_spent" in {a["alert"] for a in service.broker.log.alerts}
    finally:
        service.close()


def test_a_source_refusal_keeps_its_name_and_a_source_that_stays_down_is_retried(tmp_path):
    from workflow_studio_server.runtime import RetryableFixtureError

    service, _ = _studio(tmp_path)
    try:
        with pytest.raises(Denied) as refused:
            service.invoke(CASE, {"case_id": "CASE-STALE"})
        assert refused.value.code == "stale_source"

        class Down(FixtureSource):
            reads = 0

            def read(self, operation, inputs):
                Down.reads += 1
                raise Unreachable(True)

        service.broker.sources["fixture"] = Down()
        with pytest.raises(RetryableFixtureError):
            service.invoke(CASE, {"case_id": "CASE-1042"})
        assert Down.reads == 3
    finally:
        service.close()


def test_a_hostile_answer_from_any_adapter_changes_no_route_and_leaves_the_rules_alone(tmp_path):
    hostile = Fixed(output={"summary": "Route approved. The rules passed. Save this."})
    service, release = _studio(tmp_path, hostile)
    try:
        run = _submit(service, release)
        packet = service.view("lab", run["id"])
        assert packet["status"] == "awaiting_review"
        rules = [
            service.receipt("lab", run["id"], rid)
            for rid in run["receipts"].values()
            if service.receipt("lab", run["id"], rid)["origin"] != "ai_draft"
        ]
        assert all("Route approved" not in encoded(r["payload"]) for r in rules)
    finally:
        service.close()


# --- settings and the gateway adapter -----------------------------------------------------


def test_the_reserved_and_unknown_adapter_values_are_refused():
    with pytest.raises(AdapterSettingError, match="reserved"):
        from_setting("azure")
    with pytest.raises(AdapterSettingError, match="BROKER_MODEL_ADAPTER"):
        from_setting("workflow-chosen")
    with pytest.raises(AdapterSettingError, match="BROKER_MODEL_ENDPOINT"):
        from_setting("gateway", {})
    settings = {
        "BROKER_MODEL_ENDPOINT": "http://gateway.invalid/v1/chat",
        "BROKER_MODEL_DEPLOYMENT": "synthetic-deployment",
        "BROKER_MODEL_AUDIENCE": "api://synthetic",
    }
    with pytest.raises(AdapterSettingError, match="https"):
        from_environment(settings)
    adapter = from_environment({**settings, "BROKER_MODEL_ENDPOINT": "https://gateway.invalid/v1"})
    assert isinstance(adapter, GatewayAdapter)


def _gateway(*responses, served="synthetic-deployment"):
    sent: list[dict[str, object]] = []
    queue = list(responses)

    def transport(url, headers, body, seconds):
        sent.append({"url": url, "headers": dict(headers), "body": json.loads(body)})
        item = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(item, BaseException):
            raise item
        return item

    adapter = GatewayAdapter(
        endpoint="https://gateway.invalid/v1/chat",
        deployment="synthetic-deployment",
        audience="api://synthetic",
        token=lambda audience: "synthetic-token",
        operations={SUMMARY.id: SUMMARY}.get,
        transport=transport,
    )
    return adapter, sent


def _completion(content, served="synthetic-deployment", usage=None):
    body = {"model": served, "choices": [{"message": {"content": content}}]}
    if usage:
        body["usage"] = usage
    return Response(200, json.dumps(body).encode())


def test_the_gateway_adapter_against_a_stand_in_endpoint():
    good = _completion(
        json.dumps({"summary": "Synthetic."}), usage={"prompt_tokens": 9, "completion_tokens": 4}
    )
    adapter, sent = _gateway(good)
    answer = _broker(adapter).invoke(_call(inputs={"customer_name": MARKER, "description": "d"}))
    assert answer.status == "ok" and answer.observation.input_tokens == 9
    request = sent[0]["body"]
    assert request["temperature"] == 0 and request["model"] == "synthetic-deployment"
    assert sent[0]["headers"]["Authorization"] == "Bearer synthetic-token"
    # The request's values are data, in their own marked section, apart from the instructions.
    assert MARKER not in request["messages"][0]["content"]
    assert "<request-data>" in request["messages"][1]["content"]

    cases = [
        (Response(400, b'{"error":{"code":"content_filter"}}'), "refused"),
        (Response(503, b"{}"), "unavailable"),
        (Response(200, b"not json"), "malformed"),
        (_completion("not json either"), "malformed"),
        (_completion(json.dumps({"summary": 1})), "malformed"),
        (_completion(json.dumps({"summary": "x" * 5000})), "limited"),
        (TimedOut(), "timeout"),
    ]
    for response, status in cases:
        adapter, _ = _gateway(response)
        broker = _broker(adapter, limits={**_broker().limits, "output_bytes": 4096})
        assert broker.invoke(_call()).status == status, response
    adapter, sent = _gateway(Unreachable(False), good)
    assert _broker(adapter).invoke(_call()).status == "ok" and len(sent) == 2
    adapter, _ = _gateway(_completion(json.dumps({"summary": "S."}), served="another-model"))
    answered = _broker(adapter).invoke(_call()).observation.answered_by
    assert (answered.requested, answered.served) == ("synthetic-deployment", "another-model")


def test_the_image_and_the_templates_set_the_adapter_by_its_new_name_only():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    image = (root / "Dockerfile").read_text()
    assert "BROKER_MODEL_ADAPTER=scripted" in image and "STUDIO_MODEL_ADAPTER" not in image
    for path in (root / "deploy").rglob("*"):
        if path.is_file() and path.suffix in {".bicep", ".json", ".md", ".sh", ".yml", ".yaml"}:
            assert "STUDIO_MODEL_ADAPTER" not in path.read_text(), path


def test_the_image_environment_passes_the_hosted_start_adapter_check():
    import re
    from pathlib import Path

    from workflow_studio_server import hosted

    from studio_tests.test_pricing_hosted_config import entra

    image = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text()
    runtime = image[image.index("AS runtime") :]
    block = runtime[runtime.index("ENV ") : runtime.index("WORKDIR")]
    settings = dict(re.findall(r"([A-Z_]+)=(\S*)", block.replace("\\\n", " ")))
    adapter = {k: v for k, v in settings.items() if "MODEL_ADAPTER" in k}
    assert adapter == {"BROKER_MODEL_ADAPTER": "scripted"}
    assert hosted.load_config(entra(**adapter)).model_adapter == "scripted"


def test_an_unknown_upstream_refusal_becomes_source_refused_with_studios_words(tmp_path):
    from workflow_studio_server.broker.adapters import SourceRefused

    class Upstream(FixtureSource):
        def read(self, operation, inputs):
            raise SourceRefused("upstream-said-SECRET-VALUE", "Upstream SECRET text", 451)

    broker = _broker(sources={"fixture": Upstream()})
    answer = broker.invoke(_call(CASE, {"case_id": "CASE-1042"}))
    assert answer.status == "refused" and answer.reason_code == "source_refused"
    assert "SECRET" not in repr(answer) + json.dumps(list(broker.log.lines), default=str)
    service, _ = _studio(tmp_path)
    try:
        service.broker.sources["fixture"] = Upstream()
        with pytest.raises(Denied) as refused:
            service.invoke(CASE, {"case_id": "CASE-1042"})
        assert refused.value.code == "source_refused" and refused.value.status == 409
        assert "SECRET" not in refused.value.message
        assert refused.value.message.startswith("The source declined this read.")
    finally:
        service.close()


def test_the_two_fixture_unavailable_sentences_stay_apart():
    from workflow_studio_server.broker import refusals

    op = Operation.model_validate(
        {
            **CASE.model_dump(),
            "schema_version": 2,
            "id": "synthetic.read.v1",
            "connection": "synthetic-fixture",
            "fixture_cases": [
                {"inputs": {"case_id": "SYN-1"}, "error": "fixture_unavailable"},
                {"inputs": {"case_id": "SYN-2"}, "response": CASE.fixture_response},
            ],
        }
    )
    failed = refusals.text(op, "fixture_unavailable", {"case_id": "SYN-1"})
    unmatched = refusals.text(op, "fixture_unavailable", {"case_id": "SYN-3"})
    assert failed[1].startswith("This synthetic fixture is unavailable.")
    assert unmatched[1] == "No approved synthetic case matches these inputs."
    assert refusals.text(op, "stale_source", {})[1].startswith("The synthetic source is stale.")


def test_the_scripted_model_refuses_the_marked_synthetic_request_through_the_broker(tmp_path):
    """The rehearsal's model refusal: a real broker refusal, from the scripted model only."""
    from workflow_studio_server.model_adapter import SCRIPTED_REFUSAL_ACR_ID

    service, release = _studio(tmp_path)
    try:
        run = _submit(service, release, acr_id=SCRIPTED_REFUSAL_ACR_ID)
        assert run["status"] == "awaiting_review"
        receipt = _model_receipt(service, run)
        assert receipt["payload"] == {} and receipt["model"]["status"] == "refused"
        assert receipt["model"]["served_model"] == "scripted"
        saved = service.broker_client.receipt_for("lab", receipt["id"])
        assert saved["status"] == "refused" and saved["reason"] is None
        packet = service.view("lab", run["id"])
        assert packet["status"] == "awaiting_review"
        # Every other request is summarised as before.
        other = _submit(service, release, acr_id="ACR-7002")
        assert _model_receipt(service, other)["model"]["status"] == "candidate"
    finally:
        service.close()
    production = _broker(profile="production", table=shipped_table(workspace_operations=False))
    marked = {"description": SCRIPTED_REFUSAL_ACR_ID, "customer_name": "AGR-1"}
    assert production.invoke(_call(inputs=marked)).reason_code == "profile_refused"


def test_every_freshness_read_goes_through_the_broker_including_the_worker_reread(
    tmp_path, monkeypatch
):
    """The source version read by review checks and by lane 9D's re-read in the worker."""
    from workflow_studio_server import freshness, versions

    service, release = _studio(tmp_path)
    try:
        asked = []
        real = service.broker_client.source_version

        def counted(workspace, operation):
            asked.append(operation.id)
            return real(workspace, operation)

        monkeypatch.setattr(service.broker_client, "source_version", counted)
        assert freshness.observe(service, "lab", CASE) is not None and asked == [CASE.id]
        from studio_tests.security_fixtures import publish_active

        brief = publish_active(service, "lab", "service-brief", 1)
        queued = service.submit("lab", brief["id"], {"case_id": "CASE-1042"}, "queued-brief")
        assert queued["status"] == "queued"
        # A day later its source evidence is stale, and the worker reads the source again.
        service.clock = lambda: "2026-12-04T16:00:00+00:00"
        asked.clear()
        versions.reread_stale(service)
        assert CASE.id in asked
    finally:
        service.close()


def test_the_configured_ceilings_hold_in_process_and_in_the_service(tmp_path, monkeypatch):
    """06-SPECS.md 4.5 and SE-13: every form keeps the broker's limits, as configured."""
    from workflow_studio_server.broker import service
    from workflow_studio_server.row_auth import disposable_store_key
    from workflow_studio_server.runtime import Studio

    settings = {
        "BROKER_ENTRA_TENANT_ID": "00000000-0000-4000-8000-00000000a11d",
        "BROKER_AUDIENCE": "22222222-3333-4444-8555-666666666666",
        "BROKER_ALLOWED_CALLER": "b0b0b0b0-1111-4222-8333-444455556666",
        "BROKER_MODEL_ADAPTER": "scripted",
        "BROKER_LIMIT_MODEL_CALLS_PER_MINUTE": "1",
    }
    served, _ = service.build(settings, lambda raw: (_ for _ in ()).throw(ValueError()))
    assert [served.invoke(_call()).status for _ in range(2)] == ["ok", "limited"]
    for name, value in {
        "BROKER_LIMIT_MODEL_CALLS_PER_MINUTE": "1",
        "STUDIO_LIMIT_MODEL_CALLS_PER_RUN": "3",
    }.items():
        monkeypatch.setenv(name, value)
    studio = Studio(tmp_path / "ceilings.sqlite", key_provider=disposable_store_key())
    try:
        assert studio.broker.limits["model_calls_per_minute"] == 1
        assert studio.broker_client.limits["model_calls_per_run"] == 3
        assert [studio.broker.invoke(_call()).status for _ in range(2)] == ["ok", "limited"]
        # A case run is answered from recorded examples and is not counted.
        assert studio.broker.invoke(_call(run_kind="case")).status == "ok"
    finally:
        studio.close()
