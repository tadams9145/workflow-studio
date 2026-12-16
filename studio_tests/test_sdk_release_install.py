"""Verify clean installs against the built archives, even if a checksum is rewritten."""

import json
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_installed_python_files_have_to_match_the_wheel(tmp_path):
    from scripts.check_sdk_packages import check_installed_wheel

    path = "workflow_studio_server/ui/index.html"
    wheel = tmp_path / "example.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr(path, b"page")
    installed = tmp_path / "site" / path
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"page")
    check_installed_wheel(wheel, tmp_path / "site", "workflow_studio_server")
    installed.write_bytes(b"other")
    with pytest.raises(ValueError):
        check_installed_wheel(wheel, tmp_path / "site", "workflow_studio_server")


def test_bundled_synthetic_module_fails_even_if_its_bytes_match(tmp_path):
    from scripts.check_sdk_packages import check_installed_wheel

    wheel = tmp_path / "example.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name in ("workflow_studio_server", "workflow_studio_synthetic"):
            archive.writestr(name + "/__init__.py", b"")
            (tmp_path / name).mkdir()
            (tmp_path / name / "__init__.py").touch()
    with pytest.raises(ValueError):
        check_installed_wheel(wheel, tmp_path, "workflow_studio_server")


def test_offline_tool_environment_does_not_inherit_import_or_registry_overrides(
    tmp_path, monkeypatch
):
    from scripts.check_sdk_packages import offline_environment

    for name in ("NODE_PATH", "NODE_OPTIONS", "PYTHONPATH", "UV_INDEX_URL", "npm_config_registry"):
        monkeypatch.setenv(name, "fixture")
    env = offline_environment(tmp_path)
    assert "fixture" not in env.values()
    assert env["UV_OFFLINE"] == "1" and env["UV_PYTHON_DOWNLOADS"] == "never"
    assert env["HOME"] == str(tmp_path)


def test_changed_archive_and_checksum_after_install_cannot_get_a_receipt(tmp_path, monkeypatch):
    from scripts import check_sdk_packages as check
    from scripts import release_packages as release

    version = json.loads((ROOT / "packages/workflow-studio-client/package.json").read_text())[
        "version"
    ]
    for name in release.archive_names(version):
        (tmp_path / name).write_text(name)

    def rewrite_checksums():
        hashes = release.digests(tmp_path, version)
        (tmp_path / "SHA256SUMS").write_text(release.checksums(hashes))
        (tmp_path / "build-manifest.json").write_text(json.dumps({"artifacts": hashes}))

    def changed(*args):
        next(tmp_path.glob("*.whl")).write_bytes(b"changed during install")
        rewrite_checksums()

    rewrite_checksums()
    monkeypatch.setattr(check, "install_and_check", changed)
    with pytest.raises(ValueError, match="changed"):
        check.qualify(tmp_path, tmp_path / "wheels")
    assert not (tmp_path / "qualification.json").exists()


def test_packaged_ui_must_match_the_ui_that_was_built(tmp_path):
    from scripts.check_sdk_packages import check_ui

    ui = tmp_path / "installed"
    ui.mkdir()
    (ui / "index.html").write_text("stale")
    (tmp_path / "build-manifest.json").write_text(json.dumps({"ui_directory": "studio-ui/dist"}))
    (tmp_path / "ui-build-manifest.json").write_text(
        json.dumps({"studio-ui/dist/index.html": "0" * 64})
    )
    with pytest.raises(ValueError, match="UI build"):
        check_ui(tmp_path, ui)


def _server_wheel(directory):
    wheel = directory / "workflow_studio_server-1.0.0-py3-none-any.whl"
    index = b'<!doctype html><script type="module" src="/assets/index-A.js"></script>'
    asset = b"console.log('synthetic package')"
    with zipfile.ZipFile(wheel, "w") as package:
        package.writestr("workflow_studio_server/ui/index.html", index)
        package.writestr("workflow_studio_server/ui/assets/index-A.js", asset)
    return wheel, {"/": index, "/assets/index-A.js": asset}


@pytest.mark.parametrize("fault", ["index", "asset", "redirect", "missing", None])
def test_installed_loopback_service_must_serve_exact_wheel_bytes(tmp_path, monkeypatch, fault):
    from scripts import check_sdk_packages as check

    wheel, expected = _server_wheel(tmp_path)
    calls, closed = [], []

    class Connection:
        def __init__(self, host, port, *, timeout):
            assert host == "127.0.0.1" and port == 51231 and 0 < timeout <= 10

        def request(self, method, target):
            assert method == "GET"
            calls.append(target)

        def getresponse(self):
            self.status = {"redirect": 302, "missing": 404}.get(fault, 200)
            return self

        def read(self, size):
            data = expected[calls[-1]]
            assert size == len(data) + 1
            if (fault == "index" and len(calls) == 1) or (fault == "asset" and len(calls) == 2):
                return data + b"!"
            return data

        def close(self):
            closed.append(True)

    monkeypatch.setattr(check, "HTTPConnection", Connection)
    if fault:
        with pytest.raises(ValueError):
            check.check_served_ui(wheel, 51231)
    else:
        check.check_served_ui(wheel, 51231)
        assert calls == list(expected)
    assert len(closed) == len(calls)


@pytest.mark.parametrize("failure", ["startup", "response", "timeout", None])
def test_probe_stops_only_its_installed_server_on_every_exit(tmp_path, monkeypatch, failure):
    import signal
    import subprocess
    from unittest.mock import Mock

    from scripts import check_sdk_packages as check

    wheel, _ = _server_wheel(tmp_path)
    work = tmp_path / "env"
    env = check.offline_environment(work)
    server = Mock()
    server.poll.return_value = None
    server.wait.side_effect = (
        [subprocess.TimeoutExpired("synthetic", 10), -9] if failure == "timeout" else [0]
    )
    start = Mock(return_value=server)
    monkeypatch.setattr(check.subprocess, "Popen", start)
    monkeypatch.setattr(check, "_unused_port", lambda: 51231)
    released = Mock(return_value=True)
    monkeypatch.setattr(check, "_port_released", released)
    ready = Mock(side_effect=ValueError if failure == "startup" else None)
    monkeypatch.setattr(check, "_wait_until_listening", ready)
    compare = Mock(side_effect=ValueError if failure == "response" else None)
    monkeypatch.setattr(check, "check_served_ui", compare)
    if failure:
        with pytest.raises((ValueError, RuntimeError)):
            check.probe_server("/installed/python", work / "probe.py", wheel, env)
    else:
        check.probe_server("/installed/python", work / "probe.py", wheel, env)
    args, kwargs = start.call_args
    assert args[0] == ["/installed/python", "-I", str(work / "probe.py"), "development", "51231"]
    assert kwargs["cwd"] == "/" and kwargs["env"] == env
    assert kwargs["stdout"] == subprocess.PIPE
    assert kwargs["stderr"] == subprocess.DEVNULL
    ready.assert_called_once_with(server, 51231)
    if failure != "startup":
        compare.assert_called_once_with(wheel, 51231)
    else:
        compare.assert_not_called()
    server.send_signal.assert_called_once_with(signal.SIGINT)
    assert server.kill.call_count == int(failure == "timeout")
    assert all(c.kwargs["timeout"] <= 10 for c in server.wait.call_args_list)
    server.stdout.close.assert_called_once()
    released.assert_called_once_with(51231)


@pytest.mark.parametrize("scene", ["timeout", "different_port", "split_marker", "stopped"])
def test_only_the_owned_listener_can_signal_readiness(monkeypatch, scene, capsys):
    from contextlib import nullcontext
    from unittest.mock import Mock

    from scripts import check_sdk_packages as check

    server = Mock()
    server.poll.return_value = 1 if scene == "stopped" else None
    selector = Mock()
    selector.select.return_value = [] if scene == "timeout" else [True]
    monkeypatch.setattr(check.selectors, "DefaultSelector", lambda: nullcontext(selector))
    port = 51232 if scene == "different_port" else 51231
    blocks = iter(
        [b"Workflow Studio: http:", f"//127.0.0.1:{port} ready\nfixture-output\n".encode(), b""]
    )
    monkeypatch.setattr(check.os, "read", lambda *_: next(blocks))
    if scene == "split_marker":
        check._wait_until_listening(server, 51231)
    else:
        with pytest.raises(RuntimeError) as error:
            check._wait_until_listening(server, 51231)
        assert "fixture-output" not in str(error.value)
    assert capsys.readouterr() == ("", "")


def test_installed_development_cli_discovers_its_ui(monkeypatch, tmp_path):
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts import installed_sdk_probe as check

    api = Mock(return_value=0)
    cli = SimpleNamespace(main=api, _require_runtime=lambda: tmp_path / "ui")
    observation = SimpleNamespace(synthetic=True)
    source = SimpleNamespace(read=Mock(return_value=SimpleNamespace(observation=observation)))
    real = SimpleNamespace(mock_source=lambda: source)
    monkeypatch.setattr(check.sys, "prefix", str(tmp_path))
    for module, values in (
        ("workflow_studio_sdk", {"Client": True, "WorkflowBundle": True, "cli": cli}),
        ("workflow_studio_server", {}),
        ("workflow_studio_server.pricing_v2", {"real": real}),
        ("workflow_studio_synthetic", {}),
    ):
        fake = SimpleNamespace(__file__=str(tmp_path / "__init__.py"), **values)
        monkeypatch.setitem(sys.modules, module, fake)
    check.main("development", "51231")
    api.assert_called_once_with(["dev", "--port", "51231"])
