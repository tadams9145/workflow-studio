"""Version 2's in-process broker keeps each source result as its own status (``06-SPECS.md``
4.1 and 4.4): a passed limit is tried again, a malformed answer is not. The source is a
synthetic stand-in, called in-process.
"""

import pytest
from workflow_studio_server.broker.pricing_source import SourceError as ContractSourceError
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits
from workflow_studio_server.pricing_v2 import pipeline
from workflow_studio_server.pricing_v2.broker import InProcessPricingBroker, source_operation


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


@pytest.mark.parametrize(
    ("raised", "status", "reason"),
    [
        ("limited", "limited", "rate_limited"),
        ("malformed", "malformed", "output_malformed"),
        ("unavailable", "unavailable", "source_unavailable"),
        ("timeout", "timeout", "adapter_timeout"),
        ("refused", "refused", "source_refused"),
        ("unknown_read", "refused", "source_refused"),
    ],
)
def test_version_2_keeps_each_source_result_as_its_own_status(raised, status, reason):
    source = _Source(ContractSourceError(raised))
    answer = InProcessPricingBroker(source).invoke(_v2_call({"request_id": "REQ-1"}))
    assert (answer.status, answer.reason_code, answer.output) == (status, reason, None)


def test_version_2_tries_a_passed_limit_again_and_then_holds():
    source = _Source(ContractSourceError("limited"))
    calls = pipeline.Calls(InProcessPricingBroker(source), "lab", "run", "real")
    with pytest.raises(pipeline.SourceHeld) as held:
        pipeline.admission_reads(calls, "REQ-1")
    assert (held.value.status, source.reads) == ("limited", 3)
    refused = _Source(ContractSourceError("refused"))
    calls = pipeline.Calls(InProcessPricingBroker(refused), "lab", "run", "real")
    with pytest.raises(pipeline.SourceHeld):
        pipeline.admission_reads(calls, "REQ-1")
    assert refused.reads == 1
