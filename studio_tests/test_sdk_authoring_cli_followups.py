"""Offline CLI diagnostics and case-run transport budgets."""

import json
import sys
from io import StringIO

import pytest
from workflow_studio_sdk import WorkflowBundle, transports
from workflow_studio_sdk.cli import main

from studio_tests.test_supplier_onboarding import lab as lab


@pytest.mark.parametrize(("override", "expected"), [(None, 60), (8, 8)])
def test_case_run_timeout_keeps_write_outcome_unknown(
    tmp_path, monkeypatch, capsys, override, expected
):
    class Reply:
        status = 200

        def __init__(self, value):
            self.value = value

        def read(self, _size):
            return json.dumps(self.value).encode()

        def getheaders(self):
            return []

        def close(self):
            pass

    seen = {}

    class Connection:
        def __init__(self, host, port, *, deadline):
            assert (host, port) == ("127.0.0.1", 8809)
            self.deadline = deadline

        def request(self, _method, path, *, body, headers):
            seen[path] = self.deadline.remaining()
            self.path = path
            if path.endswith("/cases/test"):
                raise TimeoutError("Synthetic loss of the case response.")

        def getresponse(self):
            return Reply({"csrf": "synthetic-csrf", "team": "lab", "subject": "analyst"})

        def close(self):
            pass

    monkeypatch.setattr(transports, "_LoopbackConnection", Connection)
    monkeypatch.setattr(sys, "stdin", StringIO("synthetic-analyst-code\n"))
    cases = tmp_path / "cases.json"
    cases.write_text(
        json.dumps(
            [
                {
                    "name": f"example-{i}",
                    "form": {},
                    "action": "approve",
                    "expected_outcome": "approved",
                }
                for i in range(3)
            ]
        )
    )
    args = [
        "run-cases",
        "suppliers",
        "1",
        str(cases),
        "--origin",
        "http://127.0.0.1:8809",
        "--access-code-stdin",
    ]
    if override is not None:
        args += ["--timeout", str(override)]
    assert main(args) == 2
    result = json.loads(capsys.readouterr().out)
    assert (result["code"], result["outcome"]) == ("transport_error", "unknown")
    duration = seen["/api/workflows/suppliers/cases/test"]
    assert expected - 1 < duration <= expected
    assert 0 < seen["/api/session"] <= (override or 5)


def _starter(tmp_path, capsys):
    assert main(["init", str(tmp_path)]) == 0
    capsys.readouterr()
    return json.loads((tmp_path / "workflow.bundle.json").read_text())


@pytest.mark.parametrize("command", ["validate", "pack"])
def test_offline_workflow_schema_errors_locate_the_block_and_field(tmp_path, capsys, command):
    bundle = _starter(tmp_path, capsys)
    content = bundle["content"]
    node = content["workflow"]["nodes"][0]
    node["label"] = ["private-payload-canary"]
    supplied = tmp_path / "broken.json"
    supplied.write_text(json.dumps(bundle if command == "validate" else content))
    output = tmp_path / "packed.json"
    arguments = [command, str(supplied)]
    if command == "pack":
        arguments.append(str(output))
    assert main(arguments) == 2
    text = capsys.readouterr().out
    error = json.loads(text)
    assert error["code"] == "invalid_document"
    assert error["node_id"] == node["id"]
    assert error["field"].endswith("workflow.nodes.0.label")
    assert "private-payload-canary" not in text
    assert not output.exists()


def test_pack_reports_the_field_from_graph_validation(tmp_path, capsys):
    bundle = _starter(tmp_path, capsys)
    content = bundle["content"]
    node = next(node for node in content["workflow"]["nodes"] if node["bindings"])
    name = next(iter(node["bindings"]))
    node["bindings"][name]["field"] = "missing_source"
    supplied = tmp_path / "broken-graph.json"
    supplied.write_text(json.dumps(content))

    assert main(["pack", str(supplied), str(tmp_path / "packed.json")]) == 2
    error = json.loads(capsys.readouterr().out)
    assert (error["code"], error["node_id"], error["field"]) == (
        "invalid_document",
        node["id"],
        name,
    )


def test_validate_locates_a_schema_error_even_when_the_v2_digest_is_stale(tmp_path, capsys):
    from workflow_studio_sdk import Workflow
    from workflow_studio_sdk.contracts import Operation

    draft = _starter(tmp_path, capsys)["content"]
    workflow = Workflow.model_validate(
        {**draft["workflow"], "schema_version": 4, "logic_definitions": {}}
    )
    operations = [Operation.model_validate(item) for item in draft["operations"]]
    packed = json.loads(WorkflowBundle.build(workflow, operations).dumps())
    node = packed["content"]["workflow"]["nodes"][0]
    node["label"] = False
    source = tmp_path / "v2-broken.json"
    source.write_text(json.dumps(packed))

    assert main(["validate", str(source)]) == 2
    error = json.loads(capsys.readouterr().out)
    assert error["code"] == "invalid_document"
    assert error["node_id"] == node["id"]
    assert error["field"] == "content.workflow.nodes.0.label"


def test_login_timeout_is_forwarded_for_studio_requests(monkeypatch, capsys):
    from contextlib import nullcontext
    from types import SimpleNamespace

    from workflow_studio_sdk import Client

    def login(origin, config, *, request_timeout):
        assert origin == "https://studio.invalid" and config.redirect_port == 8809
        assert request_timeout == 30
        return nullcontext(SimpleNamespace())

    monkeypatch.setattr(Client, "login", login)
    assert (
        main(
            [
                "login",
                "--origin",
                "https://studio.invalid",
                "--authority",
                "https://issuer.invalid/oauth2",
                "--client-id",
                "synthetic-client",
                "--scope",
                "api://studio/edit",
                "--redirect-port",
                "8809",
                "--timeout",
                "30",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == {"signed_in": True}


def test_cli_runs_cases_and_reads_the_saved_results_in_process(lab, tmp_path, monkeypatch, capsys):
    from workflow_studio_sdk import Client

    with Client(lab["analyst"]) as analyst:
        analyst.create_from_type(
            "supplier-onboarding", "suppliers", "Synthetic intake", optional=["draft"]
        )
        definitions = analyst.read_cases("suppliers", 1).cases
    source = tmp_path / "cases.json"
    source.write_text(json.dumps(definitions))
    monkeypatch.setattr(Client, "loopback", lambda _origin: Client(lab["analyst"]))
    session_arguments = ["--origin", "http://127.0.0.1:8809", "--access-code-stdin"]
    for command in (
        ["run-cases", "suppliers", "1", str(source)],
        ["cases", "suppliers", "1"],
    ):
        monkeypatch.setattr(sys, "stdin", StringIO("synthetic-analyst-onboarding\n"))
        assert main([*command, *session_arguments]) == 0
        panel = json.loads(capsys.readouterr().out)
        assert panel["can_confirm"] and all(result["passed"] for result in panel["run"]["results"])
