"""PC-06: no extension block, nested workflow or extension runner is left, and the product
can start no child process (06-SPECS section 12, step 3; BU-06)."""

import ast
import importlib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from workflow_studio_sdk.contracts import Workflow
from workflow_studio_server.api import create_app
from workflow_studio_server.offline import offline_guard
from workflow_studio_server.runtime import Studio

from studio_tests.test_custom_logic_runtime import (
    checked,
    create_workflow,
    identity,
    publish_rule,
    publish_workflow,
    read,
    save_rule,
    save_workflow,
    submit,
    support,
)

ROOT = Path(__file__).resolve().parents[1]
# What ships: the server, the SDK, the synthetic data package and the Finance desk's backend.
PRODUCT = (
    ROOT / "packages/workflow-studio-server/src/workflow_studio_server",
    ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk",
    ROOT / "packages/workflow-studio-synthetic/src/workflow_studio_synthetic",
    ROOT / "apps/finance-review-desk/backend/finance_desk",
)
PROCESS_MODULES = {"subprocess", "multiprocessing", "pty", "concurrent.futures.process"}
PROCESS_NAMES = {
    "system",
    "popen",
    "fork",
    "forkpty",
    "create_subprocess_exec",
    "create_subprocess_shell",
    "ProcessPoolExecutor",
}
PROCESS_PREFIXES = ("exec", "spawn", "posix_spawn")


def _starts_a_process(name: str) -> bool:
    return name in PROCESS_NAMES or name.startswith(PROCESS_PREFIXES)


def _findings(path: Path, root: Path = ROOT) -> list[str]:
    """Each import of a process module, and each use of a function that starts a process."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            names = [module, *(f"{module}.{alias.name}" for alias in node.names)]
        elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            # os.fork, os.execv, os.posix_spawn, asyncio.create_subprocess_exec and the like.
            names = [f"{node.value.id}.{node.attr}"]
        else:
            continue
        for name in names:
            module, _, leaf = name.rpartition(".")
            if name.split(".")[0] in PROCESS_MODULES or name in PROCESS_MODULES:
                found.append(f"{path.relative_to(root)}:{node.lineno} {name}")
            elif module in ("os", "asyncio", "concurrent.futures") and _starts_a_process(leaf):
                found.append(f"{path.relative_to(root)}:{node.lineno} {name}")
    return found


def test_no_product_module_can_start_a_child_process():
    files = [
        path
        for root in PRODUCT
        for path in sorted(root.rglob("*.py"))
        if "tests" not in path.relative_to(root).parts
    ]
    assert len(files) > 100
    assert [finding for path in files for finding in _findings(path)] == []


def test_the_scan_sees_each_way_of_starting_a_process(tmp_path):
    probe = tmp_path / "probe.py"
    probe.write_text(
        "import subprocess\n"
        "from multiprocessing import Pool\n"
        "from os import posix_spawn\n"
        "import os, asyncio\n"
        "os.execv('x', [])\n"
        "os.system('x')\n"
        "asyncio.create_subprocess_exec('x')\n"
        "from concurrent.futures import ProcessPoolExecutor\n"
        "service.execute()\n",
        encoding="utf-8",
    )
    lines = sorted({int(item.split(":")[1].split()[0]) for item in _findings(probe, tmp_path)})
    assert lines == [1, 2, 3, 5, 6, 7, 8]


def test_a_rule_workflow_runs_end_to_end_without_starting_a_process(tmp_path):
    service = Studio(tmp_path / "no-process.sqlite")
    try:
        app = create_app(service)
        with offline_guard() as attempts, TestClient(app) as client:
            identity(app, client)
            saved = checked(save_rule(client, support(), workflow=None))
            frozen = checked(publish_rule(client, saved))
            checked(save_workflow(client, create_workflow(frozen)))
            release = checked(publish_workflow(client, "intake"))
            run = submit(client, release, {"backlog": 11}, "no-child-process")
            while service.work_next():
                pass
            assert read(client, run)["status"] == "completed"
        assert attempts == []
    finally:
        service.close()


@pytest.mark.parametrize(
    "module",
    [
        "workflow_studio_server.child_calls",
        "workflow_studio_server.extension_calls",
        "workflow_studio_server.logic_extensions",
    ],
)
def test_the_extension_runner_and_child_calls_are_gone(module):
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module(module)


def test_no_route_lists_extensions_child_runs_or_proposes_a_rule(tmp_path):
    service = Studio(tmp_path / "routes.sqlite")
    try:
        paths = {getattr(route, "path", "") for route in create_app(service).routes}
    finally:
        service.close()
    assert "/api/logic/assistance/import" in paths
    assert (
        not {
            "/api/logic/extensions",
            "/api/runs/{run_id}/children",
            "/api/logic/runs/{run_id}/reconcile",
            "/api/logic/assistance/propose",
        }
        & paths
    )


def _graph(**extra):
    return {
        "schema_version": 4,
        "id": "nested",
        "name": "Nested",
        "inputs": [{"name": "value"}],
        "example_input": {"value": "x"},
        "logic_definitions": {},
        "edges": [],
        **extra,
    }


@pytest.mark.parametrize(
    "spec",
    [
        _graph(
            nodes=[
                {
                    "id": "call",
                    "kind": "subworkflow",
                    "label": "Call",
                    "child": {"release_id": "rel_" + "0" * 24, "release_digest": "0" * 64},
                }
            ]
        ),
        _graph(
            nodes=[
                {
                    "id": "call",
                    "kind": "extension",
                    "label": "Call",
                    "extension": {"id": "signed-add", "version": 1, "digest": "0" * 64},
                }
            ]
        ),
        _graph(
            nodes=[{"id": "save", "kind": "publish", "label": "Save"}],
            child_releases={},
        ),
        _graph(
            nodes=[{"id": "save", "kind": "publish", "label": "Save"}],
            extensions={},
        ),
    ],
    ids=["subworkflow", "extension", "child_releases", "extensions"],
)
def test_a_workflow_cannot_embed_another_or_carry_an_extension(spec):
    with pytest.raises(ValidationError):
        Workflow.model_validate(spec)
    plain = _graph(nodes=[{"id": "save", "kind": "publish", "label": "Save"}])
    assert Workflow.model_validate(plain).id == "nested"
