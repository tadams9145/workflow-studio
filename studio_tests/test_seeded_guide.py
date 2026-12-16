"""Exercise the installed guide driver in process, with no sockets or child processes."""

import io
import json
import os
import signal
import subprocess
import sys
from contextlib import contextmanager, redirect_stdout
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import cli
from workflow_studio_server import demo_identities
from workflow_studio_server.pricing_v2 import admission, scheduling

from scripts import qualify_seeded_guide as guide
from scripts import release_packages as release
from scripts import seeded_guide_consumer as consumer
from studio_tests.test_sdk_seeded import ORIGIN
from studio_tests.test_sdk_seeded import workspace as workspace


@pytest.fixture
def live_guide(workspace, monkeypatch, tmp_path):
    service, codes = workspace
    demo_identities.seed_demo(service, "lab")
    calls = []

    def command(work, args, *, stdin="", expected=0, **kwargs):
        assert work == tmp_path and args[0] == str(work / ".venv/bin/workflow-studio")
        assert args[-3:] == ["--origin", ORIGIN, "--access-code-stdin"]
        assert set(codes.values()).isdisjoint(args)
        calls.append((args[1], next(k for k in codes if codes[k] + "\n" == stdin)))
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        with redirect_stdout(io.StringIO()) as stdout:
            actual = cli.main(args[1:])
            assert actual == expected, json.loads(stdout.getvalue()).get("code")
        return stdout.getvalue()

    original = TestClient.request

    def request(client, *args, **kwargs):
        response = original(client, *args, **kwargs)
        if response.request.method == "POST":
            path = response.request.url.path
            if path == "/api/pricing-review/v2/requests":
                for team, key in scheduling.due(service):
                    admission.process_job(service, team, key, service.pricing_worker)
            if path == "/api/submissions" or path.endswith("/decisions"):
                service.work_next()
        return response

    monkeypatch.setattr(TestClient, "request", request)
    monkeypatch.setattr(guide, "command", command)
    return codes, calls


def test_guide_runs_both_cli_handoffs_and_reviews_exact_authorized_results(tmp_path, live_guide):
    codes, calls = live_guide
    releases = guide.author(tmp_path, ORIGIN, codes)
    assert calls.count(("doctor", "analyst")) == 2
    assert calls.count(("activate", "analyst")) == 2
    assert calls.count(("release-evidence", "release-owner")) == 2
    assert calls.count(("activate", "release-owner")) == 2
    assert {entry["workflow_id"] for entry in releases.values()} == {
        "pricing-desk",
        "supplier-check",
    }
    assert consumer.exercise(ORIGIN, codes, releases) == {
        "pricing-review": "approved",
        "supplier-onboarding": "completed",
    }


@pytest.mark.parametrize("fault", ["run-cases", "release-evidence"])
def test_mismatched_results_or_release_stop_activation(tmp_path, live_guide, monkeypatch, fault):
    codes, calls = live_guide
    command = guide.command

    def changed(work, args, **kwargs):
        answer = command(work, args, **kwargs)
        if args[1] != fault:
            return answer
        value = json.loads(answer)
        if fault == "run-cases":
            value["run"]["results"][0]["passed"] = False
        else:
            value["release_digest"] = "0" * 64
        return json.dumps(value)

    monkeypatch.setattr(guide, "command", changed)
    with pytest.raises(guide.Failure):
        guide.author(tmp_path, ORIGIN, codes)
    assert ("activate", "release-owner") not in calls


def _build(tmp_path):
    version = release.version()
    for name in release.archive_names(version):
        (tmp_path / name).write_text(name)
    hashes = release.digests(tmp_path, version)
    manifest = {"artifacts": hashes, "version": version, "network": "offline"}
    (tmp_path / "build-manifest.json").write_text(json.dumps(manifest))
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(release.checksums(hashes))
    return version, hashes


def test_checker_binds_archives_to_manifest_and_checksum_file(tmp_path):
    version, hashes = _build(tmp_path)
    assert guide.archive_hashes(tmp_path, version) == hashes
    next(tmp_path.glob("*.whl")).write_text("changed")
    (tmp_path / "SHA256SUMS").write_text(release.checksums(release.digests(tmp_path, version)))
    with pytest.raises(guide.Failure):
        guide.archive_hashes(tmp_path, version)


@pytest.mark.parametrize("changed", [False, True])
def test_qualification_installs_exact_wheels_and_rechecks_after_teardown(
    tmp_path, monkeypatch, changed
):
    version, hashes = _build(tmp_path)
    wheels = [tmp_path / name for name in release.archive_names(version)[:3]]
    wheelhouse = tmp_path / "vendor"
    roles = {name: f"private-synthetic-{name}" for name in guide.ROLES}
    calls, verified, workdirs = [], [], []

    def command(work, args, *, stdin="", expected=0):
        assert not work.is_relative_to(release.ROOT)
        assert all("private-synthetic" not in item for item in args)
        calls.append(args)
        if args[1] == "--version":
            return version
        if args[1] == "doctor":
            return json.dumps(
                {
                    "sdk_version": version,
                    "runtime_version": version,
                    "dev": "ready",
                    "local_pricing_source": "available",
                }
            )
        if args[1] == "-I":
            assert args == [
                str(work / guide.PYTHON),
                "-I",
                str(work / "seeded_guide_consumer.py"),
                ORIGIN,
            ]
            assert (work / "seeded_guide_consumer.py").is_file()
            assert set(json.loads(stdin)["codes"]) == {"developer", "requester", "reviewer"}
            return json.dumps({"pricing-review": "approved", "supplier-onboarding": "completed"})
        assert args[0] == "uv" and not stdin
        return ""

    @contextmanager
    def seeded(work, port):
        workdirs.append(work)
        yield roles
        if changed:
            # A replaced archive must fail even with a matching manifest and checksums.
            wheels[0].write_text("different")
            updated = release.digests(tmp_path, version)
            (tmp_path / "SHA256SUMS").write_text(release.checksums(updated))
            (tmp_path / "build-manifest.json").write_text(
                json.dumps(
                    {
                        "version": version,
                        "network": "offline",
                        "artifacts": updated,
                    }
                )
            )

    monkeypatch.setattr(guide, "port_free", lambda _: None)
    monkeypatch.setattr(guide, "seeded", seeded)
    monkeypatch.setattr(guide, "author", lambda *_: {"private-synthetic-handoff": {}})
    monkeypatch.setattr(guide, "command", command)
    monkeypatch.setattr(guide.check, "_check_wheelhouse", verified.append)
    monkeypatch.setattr(
        guide.check, "check_installed_wheel", lambda wheel, *_: verified.append(wheel)
    )
    monkeypatch.setattr(guide.check, "check_ui", lambda *_: verified.append("ui"))
    monkeypatch.setattr(guide.check, "check_served_ui", lambda wheel, _: verified.append(wheel))
    if changed:
        with pytest.raises(guide.Failure, match="changed during"):
            guide.qualify(tmp_path, wheelhouse, 8788)
    else:
        report = guide.qualify(tmp_path, wheelhouse, 8788)
        assert "private-synthetic" not in json.dumps(report)
        assert report["loopback_released"] is True
        assert report["installed_wheels"] == {p.name: hashes[p.name] for p in wheels}
    assert verified == [wheelhouse, *wheels, "ui", wheels[1]]
    assert calls[1][:5] == ["uv", "pip", "install", "--offline", "--no-index"]
    assert calls[1][-3:] == list(map(str, wheels))
    assert len(workdirs) == 1 and not workdirs[0].exists()


@pytest.mark.parametrize("fault", [None, "wrong-port", "duplicate", "absent", "stop-timeout"])
def test_only_a_complete_owned_startup_can_proceed_and_every_port_is_released(
    tmp_path, monkeypatch, fault
):
    end = []
    port = 8788
    host = 8789 if fault == "wrong-port" else port
    reader, writer = os.pipe()
    with os.fdopen(writer, "w") as output:
        print(f"Workflow Studio: http://127.0.0.1:{host} · synthetic data only", file=output)
        for role in guide.ROLES:
            if role == "reviewer" and fault == "absent":
                continue
            value = "developer" if role == "reviewer" and fault == "duplicate" else role
            print(
                f"Synthetic {role} access code (this process only): synthetic-fixture-{value}",
                file=output,
            )

    def start(args, **kwargs):
        assert args[1:] == ["dev", "--seeded", "--port", str(port)]
        assert kwargs["env"]["UV_OFFLINE"] == "1"
        assert "PYTHONPATH" not in kwargs["env"]
        return server

    def wait(timeout):
        assert 0 < timeout <= 15
        if fault == "stop-timeout" and "kill" not in end:
            raise subprocess.TimeoutExpired("dev", timeout)
        return 0

    server = SimpleNamespace(
        stdout=os.fdopen(reader, "rb"),
        poll=lambda: None,
        send_signal=end.append,
        wait=wait,
        kill=lambda: end.append("kill"),
    )
    monkeypatch.setattr(guide.subprocess, "Popen", start)
    monkeypatch.setattr(guide.check, "_port_released", lambda p: end.append(p) is None)
    try:
        if fault:
            with pytest.raises(guide.Failure, match="start|stop"):
                with guide.seeded(tmp_path, port):
                    assert fault == "stop-timeout"
        else:
            with guide.seeded(tmp_path, port) as codes:
                assert set(codes) == set(guide.ROLES)
        assert server.stdout.closed
        assert end == [signal.SIGINT, *(["kill"] if fault == "stop-timeout" else []), port]
    finally:
        server.stdout.close()


def test_failed_command_never_reports_the_child_output_or_access_code(tmp_path, monkeypatch):
    secret = "private-synthetic-marker"

    def fail(args, **kwargs):
        assert secret not in str(args) and kwargs["input"] == secret
        return subprocess.CompletedProcess(args, 2, secret, secret)

    monkeypatch.setattr(guide.subprocess, "run", fail)
    with pytest.raises(guide.Failure) as error:
        guide.command(tmp_path, ["workflow-studio", "doctor"], stdin=secret)
    assert secret not in str(error.value)
