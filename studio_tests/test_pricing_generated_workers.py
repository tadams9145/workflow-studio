"""Synthetic, offline checks on the projects as delivered to application developers."""

import json

import pytest
from workflow_studio_sdk import Client, ReleaseContract, StudioRequestError
from workflow_studio_sdk.contracts import ReleaseMaterial, digest
from workflow_studio_sdk.integration import generate_integration_project
from workflow_studio_server.packs import pricing_review_v2, pricing_review_v3

from studio_tests.test_sdk05_python import Response, Transport

_PACKS = {2: pricing_review_v2.PACK, 3: pricing_review_v3.PACK}


def pricing_release(version, variant=0):
    pack = _PACKS[version]
    kind = pack.descriptor
    spec = kind.templates()[variant].model_copy(
        update={"id": "pricing-desk", "certified_type": kind.pin()}
    )
    used = {node.operation for node in spec.nodes}
    material = ReleaseMaterial(
        spec=spec,
        team="lab",
        operations={op.id: op for op in pack.operations if op.id in used},
        certified_type=kind,
    )
    return ReleaseContract.model_validate(
        {
            "schema_version": 2,
            "release": {
                "id": "rel_" + "a" * 24,
                "workflow_id": spec.id,
                "version": 17,
                "digest": digest(material),
                "material": material,
                "created_at": "2026-11-12T12:00:00Z",
            },
        }
    )


@pytest.mark.parametrize("version", [2, 3])
def test_application_bind_uses_dedicated_pricing_post(version):
    contract = pricing_release(version)
    project = generate_integration_project(contract, "python", application=True)
    generated = {}
    exec(project["workflow.py"], generated)
    transport = Transport(Response(409, {"code": "pricing_v2_admission_only"}))
    with pytest.raises(StudioRequestError):
        generated["bind"](Client(transport)).submit(
            json.loads(project["example-input.json"]), request_key="example-key"
        )
    assert [path for method, path, _ in transport.calls if method == "POST"] == [
        "/api/pricing-review/v2/requests"
    ]


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("variant", range(4))
@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize("application", [False, True])
def test_pricing_project_selects_the_pinned_protocol_and_saved_projection(
    version, variant, language, application
):
    contract = pricing_release(version, variant)
    project = generate_integration_project(contract, language, application=application)
    python = language == "python"
    module = project["workflow.py" if python else "workflow.ts"]
    worker = project["worker.py" if python else "worker.mjs"]
    assert (
        "return PricingWorkflow(client,"
        if python
        else "return bindPricingWorkflow(client, releaseContractJson)"
    ) in module
    assert "BoundWorkflow" not in module and "bindWorkflow(" not in module
    if python:
        assert "-> PricingWorkflow[WorkflowInput, WorkflowOutput]" in module
    assert "._call(" not in worker and "/api/" not in worker
    assert "recover(" in worker and ".result(" in worker
    assert ("check_release(" if python else "checkRelease(") in worker
    caller = "call.py" if python else "call.mjs"
    assert (caller in project) == application
    assert "@ID_FIELD@" not in project["BACKEND.md"]
    if application:
        assert "--id-field request_id" in project["BACKEND.md"]
        assert '"request_id"' in project[caller]
    assert "events.py" not in project and "events.mjs" not in project
    assert project["release-contract.json"] == contract.dumps()
    assert json.loads(project["consumer-lock.json"])["release_version"] == 17
    assert "synthetic" in project["README.md"].lower()
    inputs = json.loads(project["example-input.json"])
    assert inputs == contract.release.material.spec.example_input
    result = json.loads(project["example-result.json"])
    assert result["request_id"] == inputs["request_id"]
    assert set(result) == {
        "request_id",
        "route",
        "resubmission",
        "approval_level",
        "findings",
        "packet_digest",
    }
    declarations = module.split(
        "release_contract_json =" if python else "export const resultSchema ="
    )[0]
    for name in (*result, "rule_version", "label", "AI-assisted", "source"):
        assert name in declarations
    for name in ("agreement_id", "open_changes", "division", "outcome"):
        assert name not in declarations
    assert ("'resubmission': int" if python else '"resubmission": number') in declarations


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("language", ["python", "typescript"])
@pytest.mark.parametrize("application", [False, True])
def test_unreviewed_source_id_blocks_the_entire_export(version, language, application, tmp_path):
    from workflow_studio_sdk import capabilities, generate_client
    from workflow_studio_sdk.integration import write_integration_project

    contract = pricing_release(version)
    material = contract.release.material
    original = material.certified_type.templates()[0].example_input["request_id"]
    project = generate_integration_project(contract, language, application=application)
    assert json.loads(project["example-input.json"]) == {"request_id": original}
    assert json.loads(project["example-result.json"])["request_id"] == original
    marker = "SYN-CUSTOM-REQUEST"
    material.spec.example_input["request_id"] = marker
    contract.release.digest = digest(material)
    # The rehashed release must remain inspectable exactly as frozen. An export would
    # embed the unreviewed source ID in both the contract and the generated module.
    frozen = contract.dumps()
    assert marker in frozen
    assert ReleaseContract.load(frozen).dumps() == frozen
    target = tmp_path / "project"
    for export in (
        lambda: generate_client(contract, language),
        lambda: generate_integration_project(contract, language, application=application),
        lambda: write_integration_project(contract, language, target, application=application),
    ):
        with pytest.raises(ValueError, match="example") as refused:
            export()
        assert marker not in str(refused.value)
    assert not target.exists()
    assert contract.dumps() == frozen
    resolved = capabilities.for_release(contract)
    assert resolved.export_blocker and not resolved.caller_targets


@pytest.mark.parametrize("version", [2, 4])
def test_refuse_unrecognized_pricing_definition_even_with_a_valid_material_digest(version):
    contract = pricing_release(2)
    material = contract.release.material
    kind = material.certified_type
    other = type(kind).model_validate({**kind.document(), "version": version, "label": "Other"})
    material.certified_type = other
    material.spec.certified_type = other.pin()
    contract.release.digest = digest(material)
    rebuilt = ReleaseContract.load(contract.dumps())
    with pytest.raises(ValueError):
        generate_integration_project(rebuilt, "typescript", application=True)


def test_consumer_lock_rejects_a_different_embedded_contract():
    from workflow_studio_sdk import __version__, check_consumer_lock

    contract = pricing_release(2)
    manifest = contract.manifest(__version__)
    assert check_consumer_lock(manifest, contract, embedded_contract=contract.dumps()) == manifest
    with pytest.raises(ValueError):
        check_consumer_lock(manifest, contract, embedded_contract=pricing_release(3).dumps())


@pytest.fixture
def generated_worker(tmp_path, monkeypatch):
    """Load generated modules by path without leaving them in the test process."""
    import importlib
    import sys

    from workflow_studio_sdk.integration import write_integration_project

    def load(contract, directory):
        destination = tmp_path / directory
        files = write_integration_project(contract, "python", destination, application=True)
        monkeypatch.syspath_prepend(str(destination))
        for module in ("workflow", "store", "events", "worker", "call"):
            monkeypatch.setitem(sys.modules, module, None)
            del sys.modules[module]
        worker = importlib.import_module("worker")
        return worker, json.loads(files["example-input.json"])

    return load


def test_namespace_and_legacy_key_survive_application_restart(generated_worker, tmp_path):
    import hashlib
    from contextlib import closing

    contract = pricing_release(2)
    worker, inputs = generated_worker(contract, "first")
    event = json.dumps(["request_id", inputs["request_id"]], separators=(",", ":"))
    db = tmp_path / "worker.sqlite"
    with closing(worker.Store(db, environment="synthetic", caller="sample")) as store:
        key = store.request_key(event)
        _, first = store.claim(key, inputs, event)
        assert first
        context = store.db.execute("SELECT * FROM intent_context").fetchone()
        assert (context["environment"], context["caller"], context["workflow_id"]) == (
            "synthetic",
            "sample",
            contract.release.workflow_id,
        )
        assert context["upstream_event"] == event
        assert context["input_digest"] == digest(inputs)
        assert store.request_key("next-event") != key
        with pytest.raises(ValueError):
            store.claim(key, inputs, "next-event")
        with pytest.raises(ValueError):
            store.claim(key, {"request_id": "other"}, event)
    with closing(worker.Store(db, environment="synthetic", caller="sample")) as store:
        assert store.request_key(event) == key
        assert not store.claim(key, inputs, event)[1]
    for origin, caller in [("other", "sample"), ("synthetic", "another")]:
        with closing(worker.Store(db, environment=origin, caller=caller)) as store:
            assert store.request_key(event) != key
            with pytest.raises(ValueError):
                store.read(key)
    replacement = pricing_release(3)
    replacement.release.id = "rel_" + "b" * 24
    later, _ = generated_worker(replacement, "next")
    with closing(later.Store(db, environment="synthetic", caller="sample")) as store:
        assert store.request_key(event) != key
        with pytest.raises(ValueError):
            store.read(key)
    legacy = "request-" + hashlib.sha256(event.encode()).hexdigest()
    with closing(worker.Store(db, environment="synthetic", caller="sample")) as store:
        store.db.execute(
            "INSERT INTO intents VALUES (?, ?, ?, ?, NULL)",
            (
                legacy,
                contract.release.id,
                contract.release.digest,
                json.dumps(inputs, separators=(",", ":")),
            ),
        )
        assert store.request_key(event) == legacy
        assert not store.claim(legacy, inputs, event)[1]


def test_approval_effect_rolls_back_on_marker_failure(generated_worker, tmp_path):
    from contextlib import closing

    worker, inputs = generated_worker(pricing_release(3), "rollback")
    run = "pr2-" + "1" * 32
    key = "price-key"
    with closing(worker.Store(tmp_path / "example.sqlite")) as store:
        store.claim(key, inputs)
        store.accept(key, run)
        store.db.execute(
            "CREATE TRIGGER crash BEFORE INSERT ON consumed BEGIN SELECT RAISE(ABORT, 'stop'); END"
        )
        with pytest.raises(worker.sqlite3.IntegrityError):
            store.record_effect(run, inputs)
        assert not store.db.execute("SELECT 1 FROM effects").fetchall()
        store.db.execute("DROP TRIGGER crash")
        assert store.record_effect(run, inputs)
        assert not store.record_effect(run, inputs)
        assert len(store.db.execute("SELECT * FROM consumed").fetchall()) == 1


def test_generic_recovery_reads_the_accepted_key_without_reposting(generated_worker, tmp_path):
    from contextlib import closing
    from types import SimpleNamespace
    from unittest.mock import Mock

    from studio_tests.test_dx_python_m2 import one_result, release

    worker, inputs = generated_worker(release(one_result()), "generic")
    key = "generic-key"
    workflow = Mock()
    workflow.validate_inputs.return_value = inputs
    workflow.submit.side_effect = StudioRequestError("Lost reply", outcome="unknown")
    handle = workflow.reopen.return_value
    run = SimpleNamespace(id="run_" + "1" * 24, inputs=inputs, approval=None)
    handle.inspect.return_value = run
    handle.observe.return_value = SimpleNamespace(
        run=run, state="awaiting_review", approved=False, fields=None
    )
    db = tmp_path / "generic.sqlite"
    with closing(worker.Store(db)) as store:
        assert worker.execute(workflow, store, "submit", key, inputs)["state"] == "unknown"
    with closing(worker.Store(db)) as store:
        lookup = Mock(side_effect=StudioRequestError("Denied", outcome="rejected"))
        assert worker.execute(workflow, store, "replay", key, lookup=lookup)["state"] == "unknown"
        lookup.side_effect = None
        lookup.return_value = SimpleNamespace(state="accepted", run_id=run.id)
        handle.inspect.return_value = SimpleNamespace(id=run.id, inputs={"answer": "other"})
        with pytest.raises(ValueError):
            worker.execute(workflow, store, "recover", key, lookup=lookup)
        assert store.read(key)["run_id"] is None
        handle.inspect.return_value = run
        assert worker.execute(workflow, store, "replay", key, lookup=lookup)["run_id"] == run.id
        assert store.read(key)["run_id"] == run.id
    workflow.submit.assert_called_once()


def test_offline_checks_do_not_claim_online_eligibility(generated_worker, monkeypatch):
    import io
    from pathlib import Path
    from unittest.mock import MagicMock

    contract = pricing_release(2)
    worker, _ = generated_worker(contract, "eligibility")
    assert worker.main(["check-lock"]) == {"state": "verified", "release_id": contract.release.id}
    for successor in [None, "rel_" + "b" * 24]:
        report = {
            "release_id": contract.release.id,
            "workflow_id": contract.release.workflow_id,
            "release_digest": contract.release.digest,
            "eligible": False,
            "reason": "retired",
            "replacement_id": successor,
            "replacement_version": 18 if successor else None,
        }
        workflow = MagicMock()
        workflow.check_release.return_value = report
        monkeypatch.setattr(worker, "bind", lambda client, bound=workflow: bound)
        monkeypatch.setattr(worker.Client, "application", MagicMock())
        result = worker.main(
            ["--origin", "https://studio.example.invalid", "check-release"],
            identity=io.StringIO("synthetic"),
        )
        assert result == report
        workflow.submit.assert_not_called()
    root = Path(worker.__file__).parent
    (root / "release-contract.json").write_text(contract.dumps() + "\n")
    with pytest.raises(ValueError):
        worker.main(["check-lock"])


def test_legacy_unicode_intent_keeps_its_digest_through_generic_recovery(
    generated_worker, tmp_path
):
    from contextlib import closing
    from types import SimpleNamespace
    from unittest.mock import Mock

    from studio_tests.test_dx_python_m2 import one_result, release

    worker, _ = generated_worker(release(one_result()), "unicode")
    key = "generic-key"
    inputs = {"answer": "yes", "note": "Café"}
    db = tmp_path / "generic.sqlite"
    # A TypeScript caller persists literal UTF-8. Keep the exact bytes in the digest.
    serialized = json.dumps(inputs, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    with closing(worker.Store(db)) as store:
        store.db.execute(
            "INSERT INTO intents VALUES (?, ?, ?, ?, NULL)",
            (key, worker.manifest["release_id"], worker.manifest["release_digest"], serialized),
        )
    with closing(worker.Store(db, environment="synthetic", caller="worker")) as store:
        assert not store.claim(key, inputs)[1]
        assert store.read(key)["inputs"] == serialized
        workflow = Mock()
        handle = workflow.reopen.return_value
        run = SimpleNamespace(id="run_" + "1" * 24, inputs=inputs, approval=None)
        handle.inspect.return_value = run
        handle.observe.return_value = SimpleNamespace(
            run=run, state="awaiting_review", approved=False, fields=None
        )
        lookup = Mock(return_value=SimpleNamespace(state="accepted", run_id=run.id))
        assert worker.execute(workflow, store, "recover", key, lookup=lookup)["run_id"] == run.id
        workflow.submit.assert_not_called()
        store.db.execute("INSERT INTO effects VALUES (?, ?)", (run.id, serialized))
        assert not store.record_effect(run.id, inputs)
        with pytest.raises(ValueError):
            store.record_effect(run.id, {**inputs, "note": "Cafe"})
        with pytest.raises(ValueError):
            store.claim(key, {**inputs, "note": "Cafe"})
        # Literal and escaped forms compare equal, but a byte edit breaks the saved digest.
        store.db.execute("UPDATE intents SET inputs = ?", (json.dumps(inputs),))
        with pytest.raises(ValueError):
            store.read(key)


def test_authoritative_lookup_and_run_binding_survive_wrong_ack_and_local_crash(
    generated_worker, tmp_path
):
    from contextlib import closing

    contract = pricing_release(3)
    worker, inputs = generated_worker(contract, "binding")
    key = ".."
    base = "/api/pricing-review/v2/requests"
    earlier = "adm-" + "1" * 32
    current = "adm-" + "2" * 32
    run_id = "pr2-" + "3" * 32
    approved = {
        **inputs,
        "state": "admitted",
        "reference": current,
        "workflow_id": contract.release.workflow_id,
        "release_id": contract.release.id,
        "release_digest": contract.release.digest,
        "existing": False,
        "resubmission": 2,
        "packet_digest": "a" * 64,
        "run_id": run_id,
        "run_status": "approved",
    }
    result = {
        **inputs,
        "route": "standard-review",
        "approval_level": "standard",
        "resubmission": approved["resubmission"],
        "packet_digest": approved["packet_digest"],
        "findings": [],
    }
    transport = Transport(
        Response(202, {"state": "being_admitted", "reference": earlier}),
        Response(200, approved),  # authoritative by-key, mismatched POST reply
        Response(200, approved),  # first recovery
        Response(200, approved),
        Response(200, approved),  # after a failed local transaction
        Response(200, approved),
        Response(200, approved),
        Response(200, result),
    )
    database = tmp_path / "binding.sqlite"
    with Client(transport) as client:
        workflow = worker.bind(client)
        with closing(worker.Store(database)) as store:
            with pytest.raises(StudioRequestError) as failure:
                worker.execute(workflow, store, "submit", key, inputs)
            assert failure.value.code == "pricing_request_mismatch"
            assert failure.value.outcome == "unknown"
            assert store.reference(key) is None
            store.db.execute(
                "CREATE TRIGGER crash BEFORE INSERT ON admission_evidence "
                "BEGIN SELECT RAISE(ABORT, 'stop'); END"
            )
            with pytest.raises(worker.sqlite3.IntegrityError):
                worker.execute(workflow, store, "recover", key)
            assert store.reference(key) is None
            assert store.verified_reference(key) is None
            assert store.read(key)["run_id"] is None
            store.db.execute("DROP TRIGGER crash")
        with closing(worker.Store(database)) as store:
            assert worker.execute(workflow, store, "consume", key)["effect_recorded"]
            assert store.verified_reference(key) == current
            row = store.db.execute("SELECT run_id, fields FROM effects").fetchone()
            assert (row["run_id"], json.loads(row["fields"])) == (run_id, result)
    assert [kwargs["json"]["key"] for method, _, kwargs in transport.calls if method == "POST"] == [
        key
    ]
    lookups = [path for _, path, _ in transport.calls if "/by-key/" in path]
    assert lookups == [base + "/by-key/~2"] * 3
    assert all(earlier not in path for _, path, _ in transport.calls)
