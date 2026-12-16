"""Read-only fixture mechanics for the two M1 ACR data products."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import FrozenInstanceError, asdict, replace
from datetime import timedelta
from threading import Event

import pytest
from workflow_studio_synthetic.cases import Request, SourceChange, build_corpus, request_wire
from workflow_studio_synthetic.read_broker import (
    FIXTURE_ADAPTER,
    FIXTURE_NOW,
    GET_ACR,
    OPEN_PRICE_CHANGE,
    PRODUCT_DIGESTS,
    AdmissionRequest,
    CorpusFixtureSource,
    FixtureCaseBinding,
    FixtureQuery,
    FixtureReadBroker,
    FixtureWorker,
    Observation,
    ReadCounts,
    ReadDenial,
    SourceHandle,
    SourceResponse,
    VerifiedSourceObservation,
    fixture_release,
)

RELEASE = "sha256:" + "a" * 64
REGISTRY = fixture_release(RELEASE, "fixture-team", "fixture-submitter")
WORKER = "fixture-worker"
OPERATOR = "fixture-reconciler"
SCOPE = "fixture-case-scope"
MISSING = FixtureCaseBinding("SYN-MISSING", SCOPE, "edition-a")


class RecordingSource:
    pin = FIXTURE_ADAPTER

    def __init__(self, delegate: CorpusFixtureSource) -> None:
        self.delegate = delegate
        self.calls: list[FixtureQuery] = []
        self.denied: set[str] = set()
        self.answer: Callable[[FixtureQuery], SourceResponse] = delegate.read

    def authorize(self, query: FixtureQuery) -> bool:
        assert query.intent_ref is None
        return query.product not in self.denied and self.delegate.authorize(query)

    def read(self, query: FixtureQuery) -> SourceResponse:
        assert query.intent_ref is not None
        self.calls.append(query)
        return self.answer(query)


@pytest.fixture
def harness():
    corpus = build_corpus()
    bindings = [
        FixtureCaseBinding(case.request.acr_id, SCOPE, case.request.edition)
        for case in corpus.cases
    ]
    source = RecordingSource(CorpusFixtureSource(corpus, [*bindings, MISSING]))
    broker = new_broker(source, [*bindings, MISSING])
    return broker, source, corpus, bindings


def new_broker(source, bindings, release=REGISTRY, clock=lambda: FIXTURE_NOW):
    return FixtureReadBroker(
        source,
        releases=[release],
        admitted_cases=bindings,
        workers=[WORKER, "other-fixture-worker"],
        reconcilers=[OPERATOR, WORKER],
        clock=clock,
    )


def admission(binding, run="fixture-run"):
    return AdmissionRequest(
        run,
        REGISTRY.team,
        REGISTRY.application,
        RELEASE,
        binding.acr_id,
        binding.scope,
        binding.edition,
        WORKER,
    )


def worker_for(broker, binding, run="fixture-run"):
    worker = broker.admit(admission(binding, run))
    assert isinstance(worker, FixtureWorker)
    return worker


def source_handle(value):
    assert isinstance(value, SourceHandle)
    return value


def denial(value, code, effect="not_sent"):
    assert isinstance(value, ReadDenial)
    assert value.code == code
    assert value.effect == effect


def observation(broker, handle):
    value = broker.observation(handle)
    assert isinstance(value, Observation)
    return value


def test_two_bound_products_commit_one_observation_per_read_and_return_opaque_handles(harness):
    broker, source, corpus, bindings = harness
    index = next(
        index
        for index, case in enumerate(corpus.cases)
        if not corpus.open_change_ids(case.request.agreement_id, case.request.edition)
    )
    binding, request = bindings[index], corpus.cases[index].request
    worker = worker_for(broker, binding)

    def committed_before_dispatch(query):
        committed = broker.intents("fixture-run")
        assert query.intent_ref == committed[-1].ref
        assert query.edition == binding.edition
        return source.delegate.read(query)

    source.answer = committed_before_dispatch
    acr = source_handle(worker.read(GET_ACR))
    changes = source_handle(worker.read(OPEN_PRICE_CHANGE, acr))
    assert (acr.step_id, changes.step_id) == ("read_acr", "read_open")
    assert set(asdict(acr)) == {"run", "ref", "release_digest", "step_id", "kind"}
    assert [(call.product, dict(call.parameters)) for call in source.calls] == [
        (GET_ACR, {"acr_id": binding.acr_id}),
        (OPEN_PRICE_CHANGE, {"agreement_id": request.agreement_id}),
    ]
    assert broker.counts("fixture-run") == ReadCounts(2, 2, 2)
    first = observation(broker, acr)
    assert request_wire(request) == first.projection
    assert first.intent.scope == binding.scope
    assert first.intent.release_digest == RELEASE
    assert first.product_digest == dict(PRODUCT_DIGESTS)[GET_ACR]
    assert first.intent.parameter_digest.startswith("sha256:")
    assert first.content_digest.startswith("sha256:")
    assert first.captured_at == FIXTURE_NOW == first.source_as_of
    assert observation(broker, changes).projection == {
        "agreement_id": request.agreement_id,
        "open_changes": [],
    }

    copy = first.projection
    copy["agreement_id"] = "SYN-UNRELATED"
    copy["lines"].clear()
    assert first.projection == request_wire(request)
    with pytest.raises(FrozenInstanceError):
        first.source_version = "changed"
    assert worker.read(GET_ACR) == acr
    assert worker.read(OPEN_PRICE_CHANGE, acr) == changes
    assert worker_for(broker, binding).read(GET_ACR) == acr
    assert broker.counts("fixture-run") == ReadCounts(2, 2, 2)
    assert len(source.calls) == 2


def test_registered_open_changes_uses_the_admitted_source_edition(harness):
    _, _, corpus, bindings = harness
    editions = {}
    for occurrence in corpus.cases:
        request = occurrence.request
        editions.setdefault(request.acr_id, set()).add(request.edition)
    repeated = next(acr_id for acr_id, values in editions.items() if len(values) > 1)
    repeated_bindings = [case for case in bindings if case.acr_id == repeated]
    later = repeated_bindings[1]
    later_request = corpus.request_at(later.acr_id, later.edition)
    corpus = replace(
        corpus,
        changes=(
            *corpus.changes,
            SourceChange(later_request.agreement_id, later.edition, "SYN-NEW-CHANGE", "open"),
        ),
    )
    source = CorpusFixtureSource(corpus, bindings)
    broker = new_broker(source, bindings)
    results = []
    for sequence, binding in enumerate(repeated_bindings):
        worker = worker_for(broker, binding, f"run-{sequence}")
        acr = source_handle(worker.read(GET_ACR))
        changes = source_handle(worker.read(OPEN_PRICE_CHANGE, acr))
        request = corpus.request_at(binding.acr_id, binding.edition)
        recorded = observation(broker, changes)
        assert recorded.intent.edition == binding.edition
        assert recorded.projection["open_changes"] == corpus.open_change_ids(
            request.agreement_id,
            binding.edition,
        )
        results.append(recorded.projection)
    assert results[0] != results[1]


@pytest.mark.parametrize("changed", [0, 1])
def test_one_changed_product_pin_denies_admission_before_dispatch(harness, changed):
    _, source, _, bindings = harness
    pins = list(PRODUCT_DIGESTS)
    _, digest = pins[changed]
    pins[changed] = ("sap.different_product@1", digest)
    broker = new_broker(source, bindings, replace(REGISTRY, product_digests=tuple(pins)))
    denial(broker.admit(admission(bindings[0])), "release_denied")
    assert source.calls == []
    assert broker.counts("fixture-run") == ReadCounts(0, 0, 0)
    assert len(broker.audit_events()) == 1


@pytest.mark.parametrize(
    ("acr_id", "allowed"),
    [
        ("A", True),
        ("-", True),
        ("_", True),
        ("_-SYN", True),
        ("A" * 80, True),
        ("", False),
        ("A" * 81, False),
        ("SYN.1", False),
        ("SYN:1", False),
        ("SYN A", False),
        ("SYN-Æ", False),
        ("SYN-1\n", False),
    ],
)
def test_admission_and_request_projection_share_the_declared_case_id(harness, acr_id, allowed):
    _, source, corpus, _ = harness
    request = corpus.cases[0].request
    binding = FixtureCaseBinding(acr_id, SCOPE, request.edition)
    # Register the exact binding independently so a denial demonstrates format enforcement.
    broker = new_broker(source, [binding])
    worker = broker.admit(admission(binding))
    wire = {**request_wire(request), "acr_id": acr_id}
    if allowed:
        assert isinstance(worker, FixtureWorker)
        assert Request.from_wire(wire).acr_id == acr_id
    else:
        denial(worker, "admission_denied")
        with pytest.raises(ValueError, match="fixture_field_format"):
            Request.from_wire(wire)
    assert source.calls == []
    assert broker.counts("fixture-run") == ReadCounts(0, 0, 0)


@pytest.mark.parametrize(
    "change",
    [
        {"team": "other-team"},
        {"application": "other-app"},
        {"scope": "other-scope"},
        {"acr_id": "SYN-UNBOUND"},
        {"edition": "wrong-edition"},
        {"worker_id": "stranger"},
        {"release_digest": "sha256:" + "b" * 64},
    ],
)
def test_admission_denies_wrong_bound_fields(harness, change):
    broker, source, _, bindings = harness
    denial(broker.admit(replace(admission(bindings[0]), **change)), "admission_denied")
    assert source.calls == []
    assert broker.counts("fixture-run") == ReadCounts(0, 0, 0)


def test_read_denies_undeclared_product_extra_parameters_and_cross_run_receipt(harness):
    broker, source, _, bindings = harness
    primary = worker_for(broker, bindings[0])
    secondary = worker_for(broker, bindings[1], "fixture-other-run")
    denial(primary.read("sap.get_price@1"), "undeclared_product")
    denial(primary.read(GET_ACR, "SYN-OVERRIDE"), "unbound_parameter")
    denial(primary.read(OPEN_PRICE_CHANGE, "SYN-AGREEMENT"), "unbound_parameter")
    acr = source_handle(secondary.read(GET_ACR))
    denial(primary.read(OPEN_PRICE_CHANGE, acr), "unbound_parameter")
    denial(
        primary.read(OPEN_PRICE_CHANGE, replace(acr, run="fixture-run")),
        "unbound_parameter",
    )
    denial(broker.admit(admission(bindings[1])), "admission_denied")
    assert broker.counts("fixture-run") == ReadCounts(0, 0, 0)
    assert len(source.calls) == 1
    assert [item.code for item in broker.audit_events()] == [
        "undeclared_product",
        "unbound_parameter",
        "unbound_parameter",
        "unbound_parameter",
        "unbound_parameter",
        "admission_denied",
    ]
    assert "SYN-OVERRIDE" not in str(broker.audit_events())
    assert "sap.get_price@1" not in str(broker.audit_events())


@pytest.mark.parametrize(
    ("revoke", "code"),
    [
        ("worker", "worker_denied"),
        ("run", "worker_denied"),
        ("release", "release_denied"),
        ("registration", "product_unapproved"),
        ("consumer", "consumer_denied"),
        ("source", "source_scope_denied"),
    ],
)
def test_current_permissions_deny_before_dispatch_and_hide_stored_receipts(harness, revoke, code):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    acr = source_handle(worker.read(GET_ACR))
    if revoke == "worker":
        broker.revoke_actor(WORKER)
    elif revoke == "run":
        broker.revoke_run("fixture-run")
    elif revoke == "release":
        broker.quarantine_release(RELEASE)
    elif revoke == "registration":
        broker.set_registration(replace(broker.registration(GET_ACR), status="revoked"))
    elif revoke == "consumer":
        broker.set_consumer_grant(replace(broker.consumer_grant(GET_ACR), status="suspended"))
    else:
        source.denied.add(GET_ACR)

    denial(worker.read(GET_ACR), code)
    denial(worker.read(OPEN_PRICE_CHANGE, acr), code)
    denial(broker.observation(acr), code)
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 1)
    assert len(source.calls) == 1


@pytest.mark.parametrize(
    ("response", "code"),
    [
        (SourceResponse("source_unavailable"), "source_unavailable"),
        (SourceResponse("masked_required_field"), "masked_required_field"),
    ],
)
def test_post_dispatch_failures_keep_the_intent_and_do_not_create_receipts(harness, response, code):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    source.answer = lambda _: response
    denial(worker.read(GET_ACR), code, "rejected")
    denial(worker.read(GET_ACR), code, "rejected")
    denial(worker.read(OPEN_PRICE_CHANGE), "unbound_parameter")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
    assert len(source.calls) == 1


def test_missing_admitted_case_is_not_a_complete_empty_population(harness):
    broker, source, _, _ = harness
    worker = worker_for(broker, MISSING)
    denial(worker.read(GET_ACR), "source_missing", "rejected")
    denial(worker.read(OPEN_PRICE_CHANGE), "unbound_parameter")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
    assert len(source.calls) == 1


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"complete": False}, "population_incomplete"),
        ({"watermark_quality": "partial"}, "population_incomplete"),
        ({"source_version": None}, "source_invalid"),
        ({"edition": "wrong-edition"}, "source_invalid"),
        ({"population": "wrong-population@1"}, "source_invalid"),
        ({"source_as_of": FIXTURE_NOW - timedelta(hours=1, microseconds=1)}, "source_stale"),
        ({"source_as_of": FIXTURE_NOW + timedelta(microseconds=1)}, "source_stale"),
        ({"source_as_of": FIXTURE_NOW.replace(tzinfo=None)}, "source_stale"),
    ],
)
def test_unusable_source_metadata_holds_after_the_original_dispatch(harness, changes, code):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    source.answer = lambda query: replace(source.delegate.read(query), **changes)
    denial(worker.read(GET_ACR), code, "rejected")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
    assert len(source.calls) == 1


def test_exact_one_hour_is_eligible_and_current_tightening_applies_to_replay(harness):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    source.answer = lambda query: replace(
        source.delegate.read(query),
        source_as_of=FIXTURE_NOW - timedelta(hours=1),
    )
    acr = source_handle(worker.read(GET_ACR))
    assert observation(broker, acr).source_as_of == FIXTURE_NOW - timedelta(hours=1)
    broker.tighten_freshness(timedelta(minutes=59))
    denial(worker.read(GET_ACR), "source_stale")
    denial(worker.read(OPEN_PRICE_CHANGE, acr), "source_stale")
    with pytest.raises(ValueError, match="invalid_fixture_freshness"):
        broker.tighten_freshness(timedelta(hours=1))
    assert len(source.calls) == 1


@pytest.mark.parametrize(
    ("mode", "code"),
    [
        ("incomplete", "population_incomplete"),
        ("wrong_agreement", "source_invalid"),
    ],
)
def test_incomplete_empty_and_wrong_agreement_create_no_second_receipt(harness, mode, code):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    acr = source_handle(worker.read(GET_ACR))

    def bad_open(query):
        response = source.delegate.read(query)
        if mode == "incomplete":
            return replace(
                response,
                complete=False,
                projection={"agreement_id": query.parameters["agreement_id"], "open_changes": []},
            )
        return replace(response, projection={"agreement_id": "SYN-OTHER", "open_changes": []})

    source.answer = bad_open
    denial(worker.read(OPEN_PRICE_CHANGE, acr), code, "rejected")
    assert broker.counts("fixture-run") == ReadCounts(2, 2, 1)


@pytest.mark.parametrize(
    "change",
    [
        {"undeclared": "private-row"},
        {"acr_id": "SYN-OTHER"},
        {"edition": "other-edition"},
        {"lines": [{"line_id": "SYN-LINE"}]},
        {"attachments": [{"artifact_ref": "doc-1", "kind": "text", "source_version": "v1"}] * 2},
    ],
)
def test_closed_request_projection_rejects_undeclared_missing_and_wrong_fields(harness, change):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])

    def answer(query):
        response = source.delegate.read(query)
        return replace(response, projection={**response.projection, **change})

    source.answer = answer
    denial(worker.read(GET_ACR), "source_invalid", "rejected")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)


def test_unknown_replays_do_not_dispatch_and_only_verified_exact_intent_can_reconcile(harness):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])

    acknowledgements = []

    def failed(query):
        acknowledgements.append(source.delegate.read(query))
        raise TimeoutError("synthetic lost acknowledgement")

    source.answer = failed
    denial(worker.read(GET_ACR), "outcome_unknown", "unknown")
    denial(worker.read(GET_ACR), "outcome_unknown", "unknown")
    denial(worker.read(OPEN_PRICE_CHANGE), "unbound_parameter")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
    assert len(source.calls) == 1
    (intent,) = broker.intents("fixture-run")
    (acknowledged,) = acknowledgements
    verified = VerifiedSourceObservation(intent, acknowledged)
    denial(broker.reconcile(WORKER, intent.ref, verified), "reconciliation_denied")
    wrong = replace(verified, intent=replace(intent, edition="other-edition"))
    denial(broker.reconcile(OPERATOR, intent.ref, wrong), "reconciliation_denied")
    acr = source_handle(broker.reconcile(OPERATOR, intent.ref, verified))
    assert broker.observation(acr).intent == intent
    assert worker.read(GET_ACR) == acr
    denial(broker.reconcile(OPERATOR, intent.ref, verified), "reconciliation_denied")
    assert len(source.calls) == 1
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 1)


def test_unknown_can_be_closed_as_a_hold_without_redispatch(harness):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    source.answer = lambda _: SourceResponse("outcome_unknown")
    denial(worker.read(GET_ACR), "outcome_unknown", "unknown")
    (intent,) = broker.intents("fixture-run")
    denial(broker.reconcile(OPERATOR, intent.ref), "reconciled_hold", "rejected")
    denial(worker.read(GET_ACR), "reconciled_hold", "rejected")
    assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)


@pytest.mark.parametrize("revoke_during_read", [False, True])
def test_concurrent_matching_reads_share_one_intent_and_one_dispatch(harness, revoke_during_read):
    broker, source, _, bindings = harness
    worker = worker_for(broker, bindings[0])
    dispatch_started, release_dispatch = Event(), Event()

    def answer(query):
        dispatch_started.set()
        assert release_dispatch.wait(5), "test dispatch was never released"
        return source.delegate.read(query)

    source.answer = answer
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = executor.submit(worker.read, GET_ACR)
        try:
            assert dispatch_started.wait(5)
            denial(worker.read(GET_ACR), "outcome_unknown", "unknown")
            assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
            if revoke_during_read:
                broker.set_consumer_grant(replace(broker.consumer_grant(GET_ACR), status="revoked"))
        finally:
            release_dispatch.set()
        result = pending.result(timeout=5)
    if revoke_during_read:
        denial(result, "consumer_denied", "rejected")
        assert broker.counts("fixture-run") == ReadCounts(1, 1, 0)
    else:
        assert worker.read(GET_ACR) == source_handle(result)
        assert broker.counts("fixture-run") == ReadCounts(1, 1, 1)
    assert len(source.calls) == 1
