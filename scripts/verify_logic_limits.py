"""Exercise custom logic capacity through the real loopback HTTP listener."""

import argparse
import hashlib
import json
import signal
import socket
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

import httpx
from workflow_studio_sdk import ReleaseContract, Workflow, WorkflowBundle
from workflow_studio_sdk.contracts import digest, encoded

ROOT = Path(__file__).resolve().parents[1]
KIB = 1024
MIB = 1024 * KIB


def logic_definition(size=256 * KIB, *, identifier="capacity-rule", fill="é"):
    rule = {
        "id": identifier,
        "label": "Capacity rule",
        "description": "Synthetic capacity fixture.",
        "language": "workflow-studio.logic/1",
        "evaluator": "workflow-studio.eval/1",
        "profile": "bounded/1",
        "inputs": [
            {"name": "notes", "type": "array", "items": {"type": "string"}, "required": False}
        ],
        "output_fields": [{"name": "answer", "type": "integer"}],
        "constraints": {},
        "table": None,
        "derived": [],
        "outputs": {"answer": {"id": "answer", "op": "literal", "type": "integer", "value": 3}},
        "cases": [
            {
                "id": "example",
                "inputs": {},
                "expect": {"kind": "output", "outputs": {"answer": 3}},
            }
        ],
        "provenance": {"source": "", "source_digest": "0" * 64},
    }
    available = size - len(encoded(rule))
    repeat, extra = divmod(available, len(encoded(fill)) - 2)
    source = fill * repeat + "a" * extra
    rule["provenance"] = {
        "source": source,
        "source_digest": hashlib.sha256(source.encode()).hexdigest(),
    }
    assert len(encoded(rule)) == size
    return rule


def workflow_spec(identifier, frozen):
    pins = [{key: item[key] for key in ("id", "version", "digest")} for item in frozen]
    nodes = [
        {"id": f"calc-{i}", "kind": "logic", "label": "Calculate", "logic": pin}
        for i, pin in enumerate(pins)
    ]
    nodes.append(
        {
            "id": "end",
            "kind": "publish",
            "label": "Publish",
            "bindings": {"answer": {"source": nodes[-1]["id"], "field": "answer"}},
        }
    )
    return {
        "id": identifier,
        "name": "Capacity workflow",
        "schema_version": 4,
        "inputs": [],
        "example_input": {},
        "nodes": nodes,
        "edges": [
            {"source": left["id"], "target": right["id"]}
            for left, right in zip(nodes, nodes[1:], strict=False)
        ],
        "logic_definitions": {item["digest"]: item for item in frozen},
    }


def case_batch(size=MIB):
    cases = [
        {
            "id": f"case-{i}",
            "inputs": {"notes": [""] * 8},
            "expect": {"kind": "output", "outputs": {"answer": 3}},
        }
        for i in range(70)
    ]
    base = len(encoded(cases))
    chunk, tail = divmod(size - base, 70 * 8)
    assert chunk < 2000
    for i, case in enumerate(cases):
        case["inputs"]["notes"] = ["x" * (chunk + (i * 8 + j < tail)) for j in range(8)]
    assert len(encoded(cases)) == size
    return cases


def raw_json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def chunks(raw, size):
    assert len(raw) <= size
    yield raw
    whole, extra = divmod(size - len(raw), 64 * KIB)
    block = b" " * (64 * KIB)
    for _ in range(whole):
        yield block
    if extra:
        yield block[:extra]


@contextmanager
def local_runtime(port):
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", port))
    with tempfile.TemporaryDirectory(prefix="workflow-studio-limit-check-") as path:
        workspace = Path(path)
        (workspace / "index.html").write_text("<title>Capacity verification</title>")
        command = [
            sys.executable,
            "-m",
            "workflow_studio_server.server",
            "--port",
            str(port),
            "--ui-directory",
            path,
            "--database",
            str(workspace / "studio.sqlite"),
            "--no-worker",
        ]
        print(
            f"Owned foreground listener on 127.0.0.1:{port} from {ROOT}: {command}", file=sys.stderr
        )
        with subprocess.Popen(command, cwd=ROOT, stdout=subprocess.DEVNULL) as server:
            origin = f"http://127.0.0.1:{port}"
            try:
                with httpx.Client(base_url=origin, timeout=30, trust_env=False) as client:
                    for _ in range(100):
                        try:
                            session = client.get("/api/session")
                            session.raise_for_status()
                            break
                        except httpx.ConnectError:
                            if server.poll() is not None:
                                raise RuntimeError(
                                    f"Runtime exited with {server.returncode}."
                                ) from None
                            time.sleep(0.05)
                    else:
                        raise RuntimeError("The loopback runtime did not start.")
                    client.headers.update(
                        {
                            "content-type": "application/json",
                            "origin": origin,
                            "x-studio-csrf": session.json()["csrf"],
                        }
                    )
                    yield client
            finally:
                if server.poll() is None:
                    server.send_signal(signal.SIGINT)
                    try:
                        server.wait(timeout=10)
                    except subprocess.TimeoutExpired:
                        server.kill()
                        server.wait(timeout=10)
    with socket.socket() as probe:
        assert probe.connect_ex(("127.0.0.1", port)) != 0, "Owned listener is still reachable."


def checked(response, status):
    if response.status_code != status:
        raise AssertionError(
            f"{response.request.method} {response.request.url.path}: "
            f"expected {status}, got {response.status_code}. {response.text[:200]}"
        )
    return (
        response.json() if response.headers["content-type"].startswith("application/json") else None
    )


def verify_http(client):
    evidence = {"raw_limits": {}, "canonical_limits": {}}

    def boundary(label, method, path, body, limit, *, at=200):
        raw = raw_json(body)
        accepted = client.request(method, path, content=chunks(raw, limit))
        checked(accepted, at)
        rejected = client.request(method, path, content=chunks(raw, limit + 1))
        checked(rejected, 413)
        assert "content-length" not in accepted.request.headers
        assert accepted.request.headers["transfer-encoding"] == "chunked"
        evidence["raw_limits"][label] = {"bytes": limit, "at": at, "over": 413, "chunked": True}
        return accepted

    legacy = {
        "schema_version": 1,
        "id": "legacy-capacity",
        "name": "Legacy capacity",
        "inputs": [{"name": "value", "type": "integer"}],
        "example_input": {"value": 3},
        "nodes": [
            {
                "id": "end",
                "kind": "publish",
                "label": "Publish",
                "bindings": {"value": {"source": "input", "field": "value"}},
            }
        ],
        "edges": [],
    }
    assert boundary("legacy", "POST", "/api/validate", legacy, 64 * KIB).json()["valid"]

    rule = logic_definition()
    draft_body = {
        "revision": 0,
        "visibility": "shared",
        "workflow_id": None,
        "definition": rule,
        "case_reasons": {},
    }
    path = f"/api/logic/definitions/{rule['id']}"
    saved = boundary("definition", "PUT", path, draft_body, 512 * KIB).json()
    assert saved["digest"] == digest(rule) and saved["definition"] == rule
    too_large = logic_definition(256 * KIB + 1, identifier="over-capacity")
    over_body = raw_json({**draft_body, "definition": too_large})
    assert len(over_body) < 512 * KIB
    checked(client.put("/api/logic/definitions/over-capacity", content=over_body), 413)
    evidence["canonical_limits"]["definition"] = {"bytes": 256 * KIB, "at": 200, "over": 413}

    revision = {"revision": saved["revision"], "digest": saved["digest"]}
    batch = case_batch()
    report = boundary(
        "test",
        "POST",
        f"{path}/test",
        {**revision, "cases": batch},
        2 * MIB,
    ).json()
    assert report["passed"] and len(report["cases"]) == 70
    checked(client.post(f"{path}/test", json={**revision, "cases": case_batch(MIB + 1)}), 413)
    evidence["canonical_limits"]["case_batch"] = {"bytes": MIB, "at": 200, "over": 413}
    frozen = checked(client.post(f"{path}/publish", json=revision), 200)

    spec = workflow_spec("capacity-workflow", [frozen])
    save = {"revision": 0, "spec": spec}
    large = raw_json(save)
    assert len(large) > 65536
    checked(client.put("/api/logic/workflows/capacity-workflow", content=large), 200)
    release = checked(
        client.post("/api/workflows/capacity-workflow/publish", json={"revision": 1}), 200
    )
    contract_response = client.get(f"/api/releases/{release['id']}/contract")
    checked(contract_response, 200)
    contract = ReleaseContract.load(contract_response.content)
    bundle_response = client.get("/api/workflows/capacity-workflow/bundle")
    checked(bundle_response, 200)
    bundle = WorkflowBundle.load(bundle_response.content)
    assert bundle.content.workflow == contract.release.material.spec
    assert bundle.content.workflow.logic_definitions[frozen["digest"]].definition == rule
    assert set(contract.manifest("0.10.0")["logic_digests"]) == {frozen["digest"]}

    clone = bundle.content.workflow.model_dump()
    clone["id"] = "capacity-roundtrip"
    clone_bundle = WorkflowBundle.build(Workflow.model_validate(clone), [])
    imported = boundary(
        "workflow_import",
        "POST",
        "/api/logic/import",
        {"document": clone_bundle.model_dump()},
        16 * MIB,
        at=201,
    ).json()
    assert imported["spec"] == clone_bundle.content.workflow.model_dump()
    imported_bundle = WorkflowBundle.load(
        client.get("/api/workflows/capacity-roundtrip/bundle").content
    )
    assert imported_bundle.dumps() == clone_bundle.dumps()

    for depth in (64, 65):
        body = b'{"source":"1","ignored":' + b"[" * (depth - 1)
        body += b"0" + b"]" * (depth - 1) + b"}"
        response = client.post("/api/logic/parse", content=body)
        checked(response, 422)
        if depth == 64:
            assert response.json()["code"] == "invalid_request"
        else:
            assert response.json() == {"detail": "invalid_request"}
    evidence["json_depth"] = {
        "ceiling": 64,
        "at": "schema_validation",
        "over": "predecode_rejection",
    }

    evidence["round_trip"] = {
        "definition_sha256": frozen["digest"],
        "workflow_raw_bytes": len(large),
        "release_contract_canonical_bytes": len(contract.dumps()),
        "bundle_canonical_bytes": len(bundle.dumps()),
        "import_export_exact_bundle": True,
    }
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", required=True, type=int)
    args = parser.parse_args()
    with local_runtime(args.port) as client:
        report = verify_http(client)
    report["listener"] = {"port": args.port, "bound_to_loopback": True, "closed_after_check": True}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
