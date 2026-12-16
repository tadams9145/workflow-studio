"""What the broker accepts: the operation a call names, at its own effect, and the inputs its
binding names by digest (``06-SPECS.md`` 4.1 and 4.2; lane 7D).

Every model and source here is a synthetic stand-in, called in-process. Nothing is called
outside the process, and no token or credential is real.
"""

from dataclasses import replace

from fastapi.testclient import TestClient
from workflow_studio_server.broker.adapters import Unreachable
from workflow_studio_server.broker.core import Broker
from workflow_studio_server.broker.pricing_source import SourceError as ContractSourceError
from workflow_studio_server.broker.table import OperationTable, reference, shipped_table
from workflow_studio_server.contracts import Operation, digest
from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits
from workflow_studio_server.model_adapter import Reply, ScriptedAdapter
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker, source_operation

from studio_tests.test_broker import CASE, SUMMARY, Counting, _call
from studio_tests.test_broker_service import _app, _remote

LIMITS = {
    "input_bytes": 256 * 1024,
    "output_bytes": 1024 * 1024,
    "source_reads_per_minute": 1,
    "model_calls_per_minute": 30,
}


def _broker(model=None, **options):
    options.setdefault("table", shipped_table(workspace_operations=True))
    options.setdefault("limits", dict(LIMITS))
    return Broker(model=model or ScriptedAdapter(), **options)


def _claimed(call: BrokerCall, effect: str) -> BrokerCall:
    return replace(call, operation=replace(call.operation, effect=effect))


def _with_digest(call: BrokerCall, inputs_digest: str) -> BrokerCall:
    return replace(call, binding=replace(call.binding, inputs_digest=inputs_digest))


# --- the operation a call names is resolved from the table, effect included ----------------


def test_a_shipped_operation_is_performed_only_under_the_effect_its_connection_gives():
    table = shipped_table(workspace_operations=False)
    assert table.resolve(reference(CASE), "lab") == CASE
    assert table.resolve(reference(SUMMARY), "lab") == SUMMARY
    for operation, wrong in ((CASE, "generate"), (SUMMARY, "read"), (CASE, "write")):
        assert table.resolve(replace(reference(operation), effect=wrong), "lab") is None


def test_a_source_read_named_as_a_model_call_is_refused_and_asks_no_model():
    model = Counting(Reply("candidate", dict(SUMMARY.fixture_response), "m", "m"))
    broker = _broker(model)
    answer = broker.invoke(_claimed(_call(CASE), "generate"))
    assert (answer.status, answer.reason_code, answer.output) == (
        "refused",
        "operation_unknown",
        None,
    )
    assert model.calls == 0
    # The refused call spent no ceiling: the shipped read still has its one read this minute.
    assert broker.invoke(_call(CASE)).status == "ok"


def test_a_model_call_named_as_a_source_read_is_refused():
    model = Counting(Reply("candidate", dict(SUMMARY.fixture_response), "m", "m"))
    answer = _broker(model).invoke(_claimed(_call(SUMMARY), "read"))
    assert (answer.status, answer.reason_code) == ("refused", "operation_unknown")
    assert model.calls == 0


def test_the_rate_a_call_counts_against_is_its_operations_own():
    """Past the source-read ceiling a read is limited, however the call names its effect; a
    model call still has its own ceiling."""
    broker = _broker()
    assert broker.invoke(_call(CASE)).status == "ok"
    limited = broker.invoke(_call(CASE))
    assert (limited.status, limited.reason_code) == ("limited", "rate_limited")
    renamed = broker.invoke(_claimed(_call(CASE), "generate"))
    assert (renamed.status, renamed.reason_code) == ("refused", "operation_unknown")
    assert broker.invoke(_call(SUMMARY)).status == "ok"


def test_a_case_run_is_answered_from_examples_and_spends_no_real_ceiling():
    model = Counting(Unreachable())
    broker = _broker(model)
    for _ in range(3):
        assert broker.invoke(_call(CASE, run_kind="case")).status == "ok"
        assert broker.invoke(_call(SUMMARY, run_kind="case")).status == "ok"
    assert model.calls == 0
    assert broker.invoke(_call(CASE)).status == "ok"


def test_a_workspace_operation_is_answered_only_where_and_as_approved():
    authored = Operation.model_validate(
        {**CASE.model_dump(), "id": "lab.case.lookup.v1", "label": "Lab case lookup"}
    )
    table = OperationTable(workspace_operations=True)
    assert table.approve("lab", authored)
    broker = _broker(table=table)
    call = _call(authored)
    assert broker.invoke(call).status == "ok"
    assert broker.invoke(_claimed(call, "generate")).reason_code == "operation_unknown"
    elsewhere = replace(call, binding=replace(call.binding, workspace="other"))
    assert broker.invoke(elsewhere).reason_code == "operation_unknown"


# --- the binding names the inputs by their digest ------------------------------------------


def test_inputs_other_than_the_bindings_are_refused_before_anything_is_asked():
    model = Counting(Reply("candidate", dict(SUMMARY.fixture_response), "m", "m"))
    broker = _broker(model)
    call = _call(SUMMARY)
    for wrong in ("0" * 64, "", digest({"other": "inputs"})):
        answer = broker.invoke(_with_digest(call, wrong))
        assert (answer.status, answer.reason_code, answer.output) == (
            "refused",
            "input_invalid",
            None,
        )
    assert model.calls == 0
    assert broker.log.lines[-1]["code"] == "input_invalid"
    assert broker.invoke(call).status == "ok"
    assert model.calls == 1


def test_inputs_that_are_not_json_are_refused_not_raised():
    broker = _broker()
    call = replace(_call(CASE), inputs={"case_id": float("nan")})
    answer = broker.invoke(call)
    assert (answer.status, answer.reason_code) == ("refused", "input_invalid")
    assert broker.log.lines[-1]["input_bytes"] == 0


def test_the_service_form_checks_the_same_things():
    _, app = _app()
    with TestClient(app) as client:
        remote = _remote(client)
        assert remote.invoke(_call(CASE)).status == "ok"
        renamed = remote.invoke(_claimed(_call(CASE), "generate"))
        assert (renamed.status, renamed.reason_code) == ("refused", "operation_unknown")
        unbound = remote.invoke(_with_digest(_call(SUMMARY), "0" * 64))
        assert (unbound.status, unbound.reason_code) == ("refused", "input_invalid")


# --- version 2's in-process broker ---------------------------------------------------------


class _Source:
    """A pricing source stand-in that answers each read with what it is told to."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.reads = 0

    def read(self, operation, *, time_limit=None, **params):
        self.reads += 1
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


def _v2_call(inputs, inputs_digest=None):
    binding = Binding("lab", "run", "admission", "call", 1, inputs_digest or digest(inputs), "real")
    return BrokerCall(source_operation("request"), inputs, binding, CallLimits(20, 1 << 20, 0))


def test_version_2_refuses_inputs_other_than_the_bindings():
    source = _Source(ContractSourceError("refused"))
    broker = InProcessPricingBroker(source)
    answer = broker.invoke(_v2_call({"request_id": "REQ-1"}, digest({"request_id": "REQ-2"})))
    assert (answer.status, answer.reason_code, source.reads) == ("refused", "input_invalid", 0)
