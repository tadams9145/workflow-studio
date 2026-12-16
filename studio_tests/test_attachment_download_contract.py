"""The shared contract for a reader's attachment download (06-SPECS 4.1, 4.4, 4.7 and 14).

Synthetic contract doubles only: no source, no broker service and no store. The sequence is
proved here; lanes 9B, 9H and 7D implement its parts.
"""

import base64
from typing import Any

import pytest
from workflow_studio_server.contracts import digest
from workflow_studio_server.interfaces import broker as b

PIN = b.DownloadPin("REQ-SYN-1", "e1", "att-1", "d" * 64, 1024, "application/pdf")
FETCH = b.OperationRef(b.FETCH_ATTACHMENT, "fetch-digest", "read")
LIMITS = b.CallLimits(20, 5 * 1024 * 1024, 0)
OK = b.Observation("d" * 64, "t0", "t1", b.SourceAnswered("pricing", "v1", "synthetic"))
DOWN = b.Observation(None, "t0", "t1", None)


def binding_for(attempt: int) -> b.Binding:
    return b.download_binding("lab", "run_1", "dl_1", attempt, PIN, "real")


class Ledger:
    def __init__(self, events: list[tuple[Any, ...]], *, entitled: bool = True) -> None:
        self.events, self.entitled = events, entitled
        self.intents: list[b.Intent] = []
        self.receipts: list[b.Receipt] = []
        self.access: list[b.Receipt] = []

    def save_intent(self, intent: b.Intent) -> None:
        self.events.append(("intent", intent.binding.attempt))
        self.intents.append(intent)

    def save_receipt(self, receipt: b.Receipt) -> None:
        self.events.append(("receipt", receipt.binding.attempt, receipt.status))
        self.receipts.append(receipt)

    def record_access(self, receipt: b.Receipt) -> None:
        if not self.entitled:  # the reader's second check, after the fetch
            raise PermissionError("no longer entitled")
        self.events.append(("access", receipt.binding.attempt))
        self.access.append(receipt)


class Broker:
    def __init__(self, events: list[tuple[Any, ...]], answers: list[Any]) -> None:
        self.events, self.answers = events, list(answers)
        self.calls: list[b.BrokerCall] = []

    def invoke(self, call: b.BrokerCall) -> b.BrokerAnswer:
        # The intent is already saved when the first attempt is made.
        assert self.events and self.events[0] == ("intent", 1)
        self.events.append(("call", call.binding.attempt))
        self.calls.append(call)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def fetched(answers: list[b.BrokerAnswer], *, verified: bool = True, entitled: bool = True):
    events: list[tuple[Any, ...]] = []
    ledger, broker = Ledger(events, entitled=entitled), Broker(events, answers)
    result = b.fetch_for_reader(
        broker, ledger, FETCH, binding_for, PIN.inputs(), LIMITS, lambda _a: verified
    )
    return result, events, ledger, broker


def ok_answer() -> b.BrokerAnswer:
    data = base64.b64encode(b"%PDF synthetic").decode()
    return b.BrokerAnswer("ok", OK, {"data_b64": data, "size": 14})


def test_the_intent_comes_before_the_first_attempt_and_the_receipt_after_the_call():
    result, events, ledger, _ = fetched([ok_answer()])
    assert result is not None
    assert events == [("intent", 1), ("call", 1), ("receipt", 1, "ok"), ("access", 1)]
    (intent,), (receipt,) = ledger.intents, ledger.receipts
    assert b.receipt_bound(receipt, intent)
    assert ledger.access == [receipt]


def test_attempts_are_one_call_and_the_receipt_names_the_one_that_answered():
    down = b.BrokerAnswer("unavailable", DOWN, reason_code="source_unavailable")
    result, events, ledger, broker = fetched([down, down, ok_answer()])
    assert result is not None
    assert [e for e in events if e[0] == "intent"] == [("intent", 1)]
    assert {c.binding.call_id for c in broker.calls} == {"dl_1"}
    assert [c.binding.attempt for c in broker.calls] == [1, 2, 3]
    assert ledger.receipts[0].binding.attempt == 3


@pytest.mark.parametrize(
    ("answers", "verified", "entitled"),
    [
        ([b.BrokerAnswer("refused", OK, reason_code="source_refused")], True, True),
        ([b.BrokerAnswer("limited", DOWN, reason_code="output_too_large")] * 3, True, True),
        ([ok_answer()], False, True),  # the decoded file does not match its pin
    ],
)
def test_a_failed_or_unverified_fetch_has_a_receipt_and_no_access_record(
    answers, verified, entitled
):
    result, _events, ledger, _ = fetched(answers, verified=verified, entitled=entitled)
    assert result is None
    assert len(ledger.receipts) == 1 and ledger.access == []


def test_a_reader_no_longer_entitled_after_the_fetch_gets_nothing_and_no_access_record():
    with pytest.raises(PermissionError):
        fetched([ok_answer()], entitled=False)


def test_records_hold_metadata_only():
    _result, _events, ledger, _ = fetched([ok_answer()])
    text = repr((ledger.intents, ledger.receipts, ledger.access))
    assert "data_b64" not in text and "%PDF" not in text and "JVBER" not in text


def test_the_binding_is_the_pinned_metadata_and_never_a_step_of_the_workflow():
    binding = binding_for(1)
    assert binding.step_id == "@download" and binding.run_kind == "real"
    assert binding.inputs_digest == digest(PIN.inputs())  # studio's own digest
    changed = b.download_binding(
        "lab", "run_1", "dl_1", 1, b.DownloadPin(**{**vars(PIN), "bytes_digest": "e" * 64}), "real"
    )
    assert not binding.same_call(changed)


def test_only_fetch_attachment_is_a_readers_download():
    for wrong in (
        b.OperationRef("source:attachment", "x", "read"),
        b.OperationRef(b.FETCH_ATTACHMENT, "x", "generate"),
    ):
        with pytest.raises(ValueError):
            fetched_with(wrong)


def fetched_with(operation: b.OperationRef) -> Any:
    events: list[tuple[Any, ...]] = []
    return b.fetch_for_reader(
        Broker(events, []), Ledger(events), operation, binding_for, {}, LIMITS, lambda _a: True
    )


class Unreachable(Exception):
    """As the remote broker raises when the connection fails (``BrokerUnreachable``)."""


def times(*values: float):
    pending = list(values)
    return lambda: pending.pop(0) if len(pending) > 1 else pending[0]


def run(answers: list[Any], *, verified: Any = lambda _a: True, timer: Any = None):
    events: list[tuple[Any, ...]] = []
    ledger, broker = Ledger(events), Broker(events, answers)
    options = {"clock": lambda: "studio-time"}
    if timer is not None:
        options["timer"] = timer
    result = b.fetch_for_reader(
        broker, ledger, FETCH, binding_for, PIN.inputs(), LIMITS, verified, **options
    )
    return result, ledger, broker


def test_a_broker_that_raises_is_unavailable_and_claims_no_broker_observation():
    result, ledger, broker = run([Unreachable(), Unreachable(), Unreachable()])
    assert result is None and ledger.access == []
    assert [c.binding.attempt for c in broker.calls] == [1, 2, 3]
    (receipt,) = ledger.receipts
    assert receipt.status == "unavailable" and receipt.binding.attempt == 3
    seen = receipt.observation
    assert (seen.answered_by, seen.output_digest) == (None, None)
    assert (seen.started_at, seen.ended_at) == ("studio-time", "studio-time")


def test_a_raised_attempt_is_tried_again_and_a_later_ok_is_recorded_as_the_brokers():
    result, ledger, _ = run([Unreachable(), ok_answer()])
    assert result is not None
    (receipt,) = ledger.receipts
    assert receipt.binding.attempt == 2 and receipt.observation == OK
    assert ledger.access == [receipt]


def test_an_answer_after_the_budget_is_a_timeout_and_never_used():
    # Deadline at 0 + 20 s; the first attempt starts at 0 and its answer arrives at 25 s.
    result, ledger, broker = run([ok_answer()], timer=times(0.0, 0.0, 25.0))
    assert result is None and ledger.access == []
    assert len(broker.calls) == 1  # no attempt is started after the budget
    (receipt,) = ledger.receipts
    assert receipt.status == "timeout" and receipt.observation.answered_by is None


def test_attempts_stop_when_the_shared_budget_is_spent():
    down = b.BrokerAnswer("unavailable", DOWN, reason_code="source_unavailable")
    # Deadline 20. Attempt 1 starts at 5 and ends at 21; nothing is left for attempt 2.
    result, ledger, broker = run([down, down, down], timer=times(0.0, 5.0, 21.0, 21.0))
    assert result is None and len(broker.calls) == 1
    (receipt,) = ledger.receipts
    assert receipt.binding.attempt == 1  # never an attempt that was not made
    assert receipt.status == "timeout" and ledger.access == []


def test_a_retry_waits_only_for_what_is_left_of_the_budget():
    down = b.BrokerAnswer("unavailable", DOWN, reason_code="source_unavailable")
    # Deadline 20. Attempt 1 starts at 0 and fails at 18; attempt 2 has at most 2 s.
    result, ledger, broker = run([down, ok_answer()], timer=times(0.0, 0.0, 18.0, 18.0, 19.0))
    assert result is not None
    assert [c.limits.seconds for c in broker.calls] == [20, 2]
    assert all(c.limits.seconds <= LIMITS.seconds for c in broker.calls)
    # Only the wait changes: the call, its bindings and its other limits do not.
    first, second = broker.calls
    assert first.binding.same_call(second.binding)
    assert (second.limits.max_output_bytes, second.limits.max_model_tokens) == (
        LIMITS.max_output_bytes,
        LIMITS.max_model_tokens,
    )
    assert ledger.receipts[0].binding.attempt == 2


def test_a_budget_spent_before_the_first_attempt_asks_the_broker_nothing():
    events: list[tuple[Any, ...]] = []
    ledger, broker = Ledger(events), Broker(events, [ok_answer()])
    spent = b.CallLimits(0, LIMITS.max_output_bytes, 0)
    result = b.fetch_for_reader(
        broker, ledger, FETCH, binding_for, PIN.inputs(), spent, lambda _a: True
    )
    assert result is None and broker.calls == []
    assert events == [("intent", 1), ("receipt", 1, "timeout")]
    assert ledger.receipts[0].observation.answered_by is None and ledger.access == []


@pytest.mark.parametrize(
    "check",
    [lambda _a: False, lambda _a: (_ for _ in ()).throw(ValueError("digest mismatch"))],
)
def test_an_ok_payload_that_fails_studios_own_check_is_rejected(check):
    result, ledger, _ = run([ok_answer()], verified=check)
    assert result is None and ledger.access == []
    (receipt,) = ledger.receipts
    assert receipt.status == "ok"  # what the broker said, recorded as it said it
