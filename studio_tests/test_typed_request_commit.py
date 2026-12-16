"""The prepared key may survive a business refusal, but never half an admission."""

from dataclasses import replace
from datetime import timedelta

import pytest
from workflow_studio_server import content_access, type_packs
from workflow_studio_server.contracts import Denied
from workflow_studio_server.worker import Writer

from studio_tests import sample_type
from studio_tests.test_certified_journey import TEAM
from studio_tests.test_certified_journey import lab as lab
from studio_tests.test_certified_journey import open_lab as open_lab
from studio_tests.test_retention_batches import NOW, _run


def _active(lab):
    release = lab.active(sample_type.pinned_document())
    return f"/api/releases/{release['id']}/requests"


BODY = {"form": {}, "idempotency_key": "typed-reservation"}


def _sweep(service):
    policy = content_access.RetentionPolicy(requests=timedelta(days=1))
    return content_access.run_retention(service, TEAM, policy, now=NOW)


@pytest.mark.parametrize("stage", ["before", "after"])
def test_crash_rolls_back_the_whole_typed_admission(lab, monkeypatch, stage):
    path = _active(lab)
    service = lab.studio
    submit = service.submit
    interrupted = []

    def interrupt(*args, **kwargs):
        assert service.store.in_transaction
        if stage == "after":
            submit(*args, **kwargs)
        interrupted.append(stage)
        raise RuntimeError("interrupted synthetic admission")

    with monkeypatch.context() as patch:
        patch.setattr(service, "submit", interrupt)
        service.work_wake.clear()
        response = lab["requester"].post(path, json=BODY)
        assert response.status_code == 500
        assert interrupted == [stage]
        assert not service.work_wake.is_set()
    for kind in ("type_request", "request", "request_owner", "run"):
        assert not service.keys(kind, TEAM)
    replay = lab["requester"].post(path, json=BODY)
    assert replay.status_code == 202
    assert service.items("type_request", TEAM)[0]["run_id"] == replay.json()["id"]


@pytest.mark.parametrize("legacy", [False, True])
def test_prepared_intent_does_not_block_retention_and_is_still_retryable(lab, monkeypatch, legacy):
    path = _active(lab)
    service = lab.studio
    key = service.request_key("requester", BODY["idempotency_key"])
    original = sample_type.PACK

    def unavailable(*args):
        raise Denied("source_pending", "Synthetic temporary refusal.", 409)

    offered, pinned = type_packs._registry()
    held = replace(original, before_submit=unavailable)
    with monkeypatch.context() as patch:
        patch.setattr(
            type_packs,
            "_registry",
            lambda: (
                tuple(held if item is original else item for item in offered),
                {**pinned, original.descriptor.pin(): held},
            ),
        )
        assert lab["requester"].post(path, json=BODY).json()["code"] == "source_pending"
    form = service.get("type_request", key, TEAM)
    if legacy:
        # This is the exact unadmitted UAT-3 shape.
        form = {k: form[k] for k in ("form_digest", "inputs", "release_id")}
        service.put("type_request", key, TEAM, form)
    _run(service, 1)
    assert _sweep(service).deleted["requests"] == ["r1"]
    assert service.get("type_request", key, TEAM) == form
    accepted = lab["requester"].post(path, json=BODY)
    assert accepted.status_code == 202
    assert service.get("type_request", key, TEAM)["run_id"] == accepted.json()["id"]
    assert accepted.json()["inputs"] == form["inputs"]


def test_raw_admission_respects_and_settles_a_prepared_key(lab):
    from workflow_studio_server.contracts import digest

    path = _active(lab)
    release = path.split("/")[3]
    service = lab.studio
    key = BODY["idempotency_key"]
    scoped = service.request_key("requester", key)
    pack = sample_type.PACK
    form = type_packs.form_values(pack, {})
    inputs = pack.build_input(form, service.clock())
    prepared = {
        "release_id": release,
        "form_digest": digest(form),
        "inputs": inputs,
        "run_id": None,
    }
    service.put("type_request", scoped, TEAM, prepared)
    changed = pack.build_input({**form, "age_minutes": "11"}, service.clock())
    with pytest.raises(Denied, match="idempotency_conflict"):
        service.submit(TEAM, release, changed, key, actor="requester")
    assert service.get("type_request", scoped, TEAM) == prepared
    assert not service.keys("run", TEAM)
    saved = service.submit(TEAM, release, inputs, key, actor="requester")
    assert service.get("type_request", scoped, TEAM)["run_id"] == saved["id"]
    assert lab["requester"].post(path, json=BODY).json()["id"] == saved["id"]


@pytest.mark.parametrize("typed", [True, False], ids=["typed", "raw"])
def test_only_a_committed_request_wakes_the_worker(lab, monkeypatch, typed):
    path = _active(lab)
    service = lab.studio
    signals = []

    if not typed:
        pack = sample_type.PACK
        inputs = pack.build_input(type_packs.form_values(pack, {}), service.clock())

    def submit():
        if typed:
            response = lab["requester"].post(path, json=BODY)
            assert response.status_code == 202
            return response.json()["id"]
        return service.submit(
            TEAM, path.split("/")[3], inputs, BODY["idempotency_key"], actor="requester"
        )["id"]

    writer = Writer(service)
    try:
        assert writer.wake is service.work_wake
        wake = writer.wake.set

        def record():
            signals.append((service.store.in_transaction, len(service.keys("request", TEAM))))
            wake()

        with monkeypatch.context() as patch:
            patch.setattr(writer.wake, "set", record)
            run_id = submit()
            assert signals == [(False, 1)]
            assert submit() == run_id
            assert signals == [(False, 1)]
    finally:
        writer.release()


def test_legacy_pending_form_and_real_freshness_continuation_can_coexist(tmp_path):
    from studio_tests.test_remote_freshness import aged

    with aged(tmp_path) as (service, _, _, source, _, run, _, _):
        form = {"release_id": run.release_id, "form_digest": "a" * 64, "inputs": {}}
        service.put("type_request", "b" * 64, TEAM, form)
        source.version_tag = "-moved"
        assert service.work_next()
        replacement = service.get("run", run.id, TEAM)["_superseded_by"]
        assert service.get("run", replacement, TEAM)["_continues"]["run_id"] == run.id
        (original,) = service.store.related_keys("request", TEAM, run.id)
        _run(service, 1)
        assert _sweep(service).deleted["requests"] == ["r1"]
        assert service.get("type_request", "b" * 64, TEAM) == form
        with service.store.write() as tx:
            tx.delete("request", original, TEAM)
        with pytest.raises(Denied, match="integrity_failed"):
            service.store.verify_retention_bindings(TEAM)


@pytest.mark.parametrize("legacy", [False, True])
def test_lost_accepted_binding_is_never_classified_as_an_unsubmitted_form(lab, legacy):
    path = _active(lab)
    service = lab.studio
    assert lab["requester"].post(path, json=BODY).status_code == 202
    key = service.request_key("requester", BODY["idempotency_key"])
    form = service.get("type_request", key, TEAM)
    if legacy:
        form = {k: form[k] for k in ("form_digest", "inputs", "release_id")}
        service.put("type_request", key, TEAM, form)
    with service.store.write() as tx:
        tx.delete("request", key, TEAM)
    assert lab["requester"].post(path, json=BODY).json()["code"] == "request_integrity"
    _run(service, 1)
    with pytest.raises(Denied, match="integrity_failed|retention_ineligible"):
        _sweep(service)
    assert service.get("run", "r1", TEAM)
    assert service.get("type_request", key, TEAM) == form
