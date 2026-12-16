"""PC-33 checks through the analyst and release-owner API routes."""

import ast
from pathlib import Path
from time import sleep

from workflow_studio_server import case_execution, type_cases

from studio_tests.test_type_cases_api import (
    CASES,
    TEAM,
    create,
    panel,
    rehearse,
    release,
)
from studio_tests.test_type_cases_api import (
    lab as lab,
)
from studio_tests.test_type_cases_api import (
    open_lab as open_lab,
)


def test_runner_uses_only_transient_actors_and_stores(lab, monkeypatch):
    create(lab)
    snapshots = []
    real = case_execution.evaluate_case

    def inspect(runtime, *args, **kwargs):
        snapshots.append((runtime, set(runtime.keys("principal", case_execution.CASE_TEAM))))
        return real(runtime, *args, **kwargs)

    monkeypatch.setattr(case_execution, "evaluate_case", inspect)
    response = rehearse(lab)
    assert len({id(store) for store, _ in snapshots}) == len(response["cases"])
    for store, actors in snapshots:
        assert actors == {case_execution.REQUESTER, case_execution.REVIEWER}
        assert store.closed
    assert all(line["steps"] for line in response["run"]["results"])
    for kind in ("run", "review", "receipt", "request", "checkpoint"):
        assert lab.studio.keys(kind, TEAM) == []
    assert not set(lab.studio.keys("principal", TEAM)) & snapshots[0][1]


def test_case_budget_refuses_through_the_api(lab, monkeypatch):
    create(lab)
    cases = panel(lab)["cases"]
    monkeypatch.setattr(case_execution, "CASE_SECONDS", 0.02)
    with monkeypatch.context() as change:
        change.setattr(case_execution, "evaluate_case", lambda *a, **kw: sleep(0.06))
        refusal = lab["analyst"].post(f"{CASES}/test", json={"revision": 1, "cases": cases})
        assert refusal.status_code == 409
        assert refusal.json()["code"] == "case_time_limit"
    assert panel(lab)["run"] is None


def test_activation_reruns_the_frozen_cases_and_refuses_failure(lab, monkeypatch):
    published = release(lab)
    confirm_result = lab.studio.get(type_cases.EVIDENCE, published["id"], TEAM)
    original = case_execution.evaluate_case
    calls = []

    def changed(runtime, *args, **kwargs):
        run, _ = original(runtime, *args, **kwargs)
        calls.append(run.id)
        return run.model_copy(update={"status": "blocked"}), None

    monkeypatch.setattr(case_execution, "evaluate_case", changed)
    refusal = lab["release-owner"].post(f"/api/releases/{published['id']}/activate")
    assert refusal.status_code == 409
    assert refusal.json()["code"] == "type_cases_failing"
    assert len(calls) == len(confirm_result["cases"])
    assert lab.studio.get("release_governance", published["id"], TEAM)["status"] == "published"


def test_runner_module_imports_no_http_client_or_fixture_identity():
    forbidden = {
        "api",
        "server",
        "hosted",
        "demo_identities",
        "developer",
        "developer_tools",
        "fastapi",
        "starlette",
        "httpx",
        "tempfile",
        "testclient",
    }
    for name in ("case_execution", "type_case_runner", "pricing_case_runner", "store/memory"):
        tree = ast.parse(
            Path(
                f"packages/workflow-studio-server/src/workflow_studio_server/{name}.py"
            ).read_text()
        )
        for node in ast.walk(tree):
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                names = {part for alias in node.names for part in alias.name.split(".")}
                if isinstance(node, ast.ImportFrom):
                    names.update((node.module or "").split("."))
                assert not names & forbidden, (name, node.lineno)


def test_set_budget_bounds_multiple_otherwise_successful_cases(monkeypatch):
    import pytest
    from workflow_studio_server.contracts import Denied

    times = iter((0.0, 0.0, 0.0, 0.0, 1.5, 1.5, 1.5, 1.5, 3.1))
    monkeypatch.setattr(case_execution, "monotonic", lambda: next(times))
    monkeypatch.setattr(case_execution, "SET_SECONDS", 3)
    with pytest.raises(Denied) as refusal:
        case_execution.run_set([1, 2], lambda case: case)
    assert refusal.value.code == "case_time_limit"


def _offer_newer_ticket_type(monkeypatch):
    from dataclasses import replace

    from workflow_studio_sdk.certified_types import CertifiedType
    from workflow_studio_server import type_packs

    from studio_tests.sample_type import PACK

    definition = PACK.descriptor.document()
    definition["version"] += 1

    def newer_form(*_):
        raise AssertionError("Newer form was used")

    newer = replace(
        PACK,
        descriptor=CertifiedType.model_validate(definition),
        observed=(),
        build_input=newer_form,
    )
    original = type_packs.packs
    monkeypatch.setattr(
        type_packs,
        "packs",
        lambda: tuple(
            newer if pack.descriptor.id == newer.descriptor.id else pack for pack in original()
        ),
    )
    exact = type_packs.pinned
    monkeypatch.setattr(
        type_packs,
        "pinned",
        lambda pin: (
            newer
            if pin == newer.descriptor.pin()
            else None
            if pin.id == newer.descriptor.id
            else exact(pin)
        ),
    )


def test_activation_executes_frozen_inputs_and_parts_after_type_upgrade(lab, monkeypatch):
    from studio_tests.sample_type import PACK
    from studio_tests.test_type_cases_api import confirm

    create(lab)
    cases = panel(lab)["cases"]
    inputs = PACK.build_input(
        {"age_minutes": "50", "severity": "normal", "contract_tier": "standard"},
        lab.studio.clock(),
    )
    cases[1].update(form=None, inputs=inputs)
    confirm(lab, rehearse(lab, cases))
    published = lab.publish("analyst-ticket", 1).json()
    _offer_newer_ticket_type(monkeypatch)

    seen = []
    real = case_execution.evaluate_case

    def evaluate(runtime, bundle, materialized, **options):
        seen.append((bundle.content, materialized.copy()))
        return real(runtime, bundle, materialized, **options)

    monkeypatch.setattr(case_execution, "evaluate_case", evaluate)
    activated = lab.activate(published["id"])
    assert activated.status_code == 200, activated.text
    assert len(seen) == len(cases)
    for content, _ in seen:
        assert content.certified_type.pin() == PACK.descriptor.pin()
        assert content.workflow.model_dump() == published["material"]["spec"]
        assert {op.id: op.model_dump() for op in content.operations} == published["material"][
            "operations"
        ]
    assert seen[1][1] == inputs


def _hide_replay_record(lab, monkeypatch):
    read = lab.studio.get

    def get(kind, key, team, required=True):
        if kind == type_cases.CASE_REPLAY and not required:
            return None
        return read(kind, key, team, required)

    monkeypatch.setattr(lab.studio, "get", get)


def test_missing_historical_case_artifacts_refuse_without_reusing_old_results(lab, monkeypatch):
    published = release(lab)
    release_id = published["id"]
    _hide_replay_record(lab, monkeypatch)
    _offer_newer_ticket_type(monkeypatch)
    refused = lab.activate(release_id)
    assert refused.status_code == 409, refused.text
    assert refused.json()["code"] == "case_artifacts_unavailable"
    assert lab.studio.get("release_governance", release_id, TEAM)["status"] == "published"
    assert lab.studio.get("activation_cases", release_id, TEAM, required=False) is None


def test_release_without_a_replay_record_still_uses_its_available_exact_pack(lab, monkeypatch):
    published = release(lab)
    _hide_replay_record(lab, monkeypatch)
    assert lab.activate(published["id"]).status_code == 200


def test_installed_case_dispatch_is_shared_by_draft_and_activation(lab, monkeypatch):
    from dataclasses import replace

    from workflow_studio_server import type_packs
    from workflow_studio_server.type_case_runner import Observation, StepStatus

    from studio_tests.sample_type import PACK

    prepared = []
    evaluations = []

    def bind(service, team, actor, spec, operations):
        assert service is lab.studio and team == TEAM
        assert actor in ("analyst", "release-owner")
        prepared.append((spec, operations))

        def evaluate(runtime, inputs, action):
            assert runtime is not service
            evaluations.append((inputs, action))
            approved = action == "approve"
            return Observation(
                "completed" if approved else "rejected",
                {"queue": "standard"},
                approved,
                steps=(StepStatus(node_id="calculate", status="completed"),),
            )

        return evaluate

    packs, known = type_packs._registry()
    installed = replace(PACK, case_runner=bind)
    monkeypatch.setattr(
        type_packs,
        "_registry",
        lambda: (
            tuple(installed if pack is PACK else pack for pack in packs),
            {**known, installed.descriptor.pin(): installed},
        ),
    )
    published = release(lab)
    assert lab.activate(published["id"]).status_code == 200
    assert len(prepared) == 2 and len(evaluations) == 6
    assert prepared[0] == prepared[1]
    assert evaluations[:3] == evaluations[3:]


def test_a_missing_or_mismatched_pricing_v2_runner_cannot_use_the_graph(lab, monkeypatch):
    from dataclasses import replace

    import pytest
    from workflow_studio_sdk.certified_types import CertifiedType
    from workflow_studio_server import type_packs
    from workflow_studio_server.contracts import Denied, Workflow

    from studio_tests.sample_type import PACK

    definition = {**PACK.descriptor.document(), "id": "pricing-review", "version": 2}
    kind = CertifiedType.model_validate(definition)
    pack = replace(PACK, descriptor=kind)
    spec = Workflow.model_validate(
        {**kind.templates()[0].model_dump(), "certified_type": kind.pin().model_dump()}
    )
    for registered in (pack, replace(pack, case_runner=lambda *_: None), None):
        monkeypatch.setattr(type_packs, "pinned", lambda _pin, value=registered: value)
        with pytest.raises(Denied) as refusal:
            type_cases.run_installed_cases(
                lab.studio, TEAM, spec, [], list(pack.cases), pack, actor="analyst"
            )
        assert refusal.value.code == "case_artifacts_unavailable"

    broken = replace(pack, case_runner=lambda *_: None)
    monkeypatch.setattr(type_packs, "pinned", lambda _pin: broken)
    with pytest.raises(Denied) as refusal:
        type_cases.run_installed_cases(
            lab.studio, TEAM, spec, [], list(pack.cases), broken, actor="analyst"
        )
    assert refusal.value.code == "case_artifacts_unavailable"
