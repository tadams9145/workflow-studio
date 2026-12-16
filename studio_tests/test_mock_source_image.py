import json
import subprocess
import sys

import httpx
import pytest
from workflow_studio_server.mock_source import SyntheticPricingSource

from scripts import check_mock_source_image as checker

IMAGE_ID = "sha256:" + "a" * 64
EVIDENCE = f"14 reads; 43 edition digests ({'b' * 64}); 24 attachment digests ({'c' * 64})"


@pytest.mark.parametrize("image", ["mock:latest", "mock@" + IMAGE_ID, "a" * 12, IMAGE_ID.upper()])
def test_cli_rejects_mutable_and_noncanonical_refs(image, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["check_mock_source_image.py", "--image-id", image])
    with pytest.raises(SystemExit) as exit_info:
        checker.main()
    assert exit_info.value.code == 2
    assert "immutable local image ID" in capsys.readouterr().err


@pytest.mark.parametrize("failure", ["different image", "different user", "different cmd", None])
def test_uses_installed_command_and_removes_its_own_container(monkeypatch, failure):
    config = {
        "id": IMAGE_ID,
        "platform": "linux/arm64",
        "user": "10001:10001",
        "entrypoint": None,
        "cmd": [
            "python",
            "-m",
            "workflow_studio_server.mock_source",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
        ],
        "healthcheck": ["CMD", "python", "-c", "healthcheck"],
    }
    if failure == "different image":
        config["id"] = "sha256:" + "f" * 64
    if failure == "different user":
        config["user"] = "root"
    if failure == "different cmd":
        config["cmd"] = ["python", "-m", "workflow_studio_server.run"]

    commands = []
    owned = set()

    def docker(*args, **kwargs):
        commands.append(args)
        output, code = "", 0
        if args[:2] == ("image", "inspect"):
            output = json.dumps(config)
        elif args[0] == "create":
            assert args[-1] == IMAGE_ID
            assert "--read-only" in args
            assert args[args.index("--tmpfs") + 1] == "/tmp:rw,nosuid,nodev,size=32m"
            assert args[args.index("--network") + 1] == "none"
            assert args[args.index("--pull") + 1] == "never"
            owned.add(args[args.index("--name") + 1])
        elif args[0] == "exec":
            assert args[2] in owned
            output = EVIDENCE
        elif args[:2] == ("rm", "-f"):
            owned.remove(args[2])
        elif args[:2] == ("container", "ls"):
            output = "\n".join(owned)
        return subprocess.CompletedProcess(args, code, output, "")

    monkeypatch.setattr(checker, "docker", docker)
    if failure:
        with pytest.raises(checker.CheckError):
            checker.check_image(IMAGE_ID)
        assert len(commands) == 1
    else:
        assert checker.check_image(IMAGE_ID) == f"linux/arm64; {EVIDENCE}"
        assert [command[0] for command in commands] == [
            "image",
            "create",
            "start",
            "exec",
            "rm",
            "container",
        ]
        assert not owned


def test_failed_runtime_probe_still_removes_container(monkeypatch):
    commands = []

    def docker(*args, **kwargs):
        commands.append(args)
        if args[:2] == ("image", "inspect"):
            config = {
                "id": IMAGE_ID,
                "platform": "linux/amd64",
                "user": "10001:10001",
                "entrypoint": None,
                "cmd": [
                    "python",
                    "-m",
                    "workflow_studio_server.mock_source",
                    "--host",
                    "0.0.0.0",
                    "--port",
                    "8080",
                ],
                "healthcheck": ["CMD", "python", "-c", "healthcheck"],
            }
            return subprocess.CompletedProcess(args, 0, json.dumps(config), "")
        if args[0] == "exec":
            raise subprocess.TimeoutExpired(args, 120)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(checker, "docker", docker)
    with pytest.raises(checker.CheckError, match="timed out"):
        checker.check_image(IMAGE_ID)
    assert commands[-2] == ("rm", "-f", commands[1][commands[1].index("--name") + 1])
    assert commands[-1][:2] == ("container", "ls")


@pytest.mark.parametrize(
    "failure",
    [None, "health", "marker", "edition", "line digest", "attachment digest", "write"],
)
def test_wire_contract_checks_the_served_data(failure):
    source = SyntheticPricingSource()

    def respond(request):
        response = source(request)
        path = request.url.path
        if failure == "health" and path == "/healthz":
            return httpx.Response(503, headers=response.headers)
        if failure == "marker" and path == "/v1/approval-levels":
            response.headers["X-Source-Data"] = "live"
        if failure == "edition" and path == "/v1/request" and request.method == "GET":
            return httpx.Response(
                200,
                headers=response.headers,
                json={**response.json(), "edition": "another-edition"},
            )
        if failure == "line digest" and path == "/v1/lines":
            lines = response.json()
            lines[0]["requested_price"] = "101.23"
            return httpx.Response(200, headers=response.headers, json=lines)
        if failure == "attachment digest" and path == "/v1/attachment":
            return httpx.Response(200, headers=response.headers, content=b"fictional other bytes")
        if failure == "write" and request.method == "POST":
            return httpx.Response(200, headers=response.headers)
        return response

    with httpx.Client(
        base_url="http://localhost", transport=httpx.MockTransport(respond)
    ) as client:
        if failure:
            with pytest.raises(checker.CheckError):
                checker.check_contract(client)
        else:
            evidence = checker.check_contract(client)
            assert evidence.startswith("14 reads; 43 edition digests (")
            assert "); 24 attachment digests (" in evidence
