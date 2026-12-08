"""Acceptance evidence must fail closed, without sockets or real child processes."""

import errno
import json
import signal
import subprocess
from copy import deepcopy

import pytest

from scripts import pilot_acceptance as acceptance


def successful_report():
    return {
        "sdk": {
            "passed": True,
            "live_http": "passed",
            "consumers": {
                name: {} for name in ("python_service", "typescript_service", "python_supplier")
            },
        },
        "browser": {"passed": True, "portClosed": True},
        "cleanup": "passed",
        "sdk_exit": 0,
        "browser_exit": 0,
    }


@pytest.mark.parametrize(
    "path,value",
    [
        (("sdk", "live_http"), "not_run"),
        (("sdk", "consumers"), {"python_service": {}}),
        (("browser", "passed"), False),
        (("browser", "portClosed"), False),
        (("cleanup",), "failed"),
        (("sdk_exit",), 1),
        (("browser_exit",), -2),
        (("failure",), "interrupted"),
    ],
)
def test_incomplete_or_interrupted_evidence_cannot_pass(path, value):
    report = successful_report()
    assert acceptance.accepted(report)
    incomplete = deepcopy(report)
    target = incomplete
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    assert not acceptance.accepted(incomplete)


def test_redesign_requires_bound_ui_and_browser_coverage():
    report = successful_report()
    report["check_redesign"] = True
    report["ui"] = {"directory": "/synthetic/ui", "indexSha256": "synthetic"}
    report["browser"].update(
        ui=dict(report["ui"]),
        redesignChecks=list(acceptance.REDESIGN_CHECKS),
        checks=["approval coverage"] * 9,
        accessibility=["axe scan"] * 12,
    )
    assert acceptance.accepted(report)
    for field, value in (
        ("ui", {"directory": "/historical/ui", "indexSha256": "synthetic"}),
        ("redesignChecks", None),
        ("redesignChecks", ["navigation"]),
        ("checks", ["approval coverage"] * 8),
        ("accessibility", ["axe scan"] * 11),
    ):
        incomplete = deepcopy(report)
        incomplete["browser"][field] = value
        assert not acceptance.accepted(incomplete)


def test_apple_polish_requires_original_and_extended_evidence():
    report = successful_report()
    report.update(check_redesign=True, check_apple_polish=True)
    report["browser"].update(
        redesignChecks=list(acceptance.REDESIGN_CHECKS),
        applePolishChecks=list(acceptance.APPLE_POLISH_CHECKS),
        applePolishAuditCount=acceptance.APPLE_POLISH_AUDITS,
        applePolishViewports=[{"width": width} for width in (390, 1280, 1440)],
        checks=["approval coverage"] * 9,
        accessibility=["axe scan"] * 18,
    )
    assert acceptance.accepted(report)
    for field, value in (
        ("redesignChecks", ["navigation"]),
        ("applePolishChecks", None),
        ("applePolishChecks", ["builder_viewports"] * 7),
        ("applePolishAuditCount", 5),
        ("applePolishViewports", [{"width": 390}, {"width": 1440}]),
        ("applePolishViewports", None),
        ("applePolishViewports", [None]),
        ("applePolishViewports", [{"width": []}]),
        ("checks", ["approval coverage"] * 8),
        ("accessibility", ["axe scan"] * 17),
    ):
        incomplete = deepcopy(report)
        incomplete["browser"][field] = value
        assert not acceptance.accepted(incomplete)
    report["check_redesign"] = False
    assert not acceptance.accepted(report)


def test_apple_polish_preflight_requires_redesign():
    with pytest.raises(acceptance.AcceptanceFailed, match="apple_polish_requires_redesign"):
        acceptance.preflight(acceptance.CHROME, check_apple_polish=True)


@pytest.fixture
def alternate_ui(tmp_path, monkeypatch):
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    ui = tmp_path / "preview/ui"
    manifest = tmp_path / "preview/build-sha256.json"
    files = (
        "preview/ui/index.html",
        "preview/ui/assets/index.js",
        "studio-ui/src/App.tsx",
        "studio-ui/index.html",
        "studio-ui/package.json",
        "studio-ui/package-lock.json",
        "studio-ui/tsconfig.json",
        "studio-ui/vite.config.ts",
        "DESIGN.md",
    )
    fingerprints = {}
    for relative in files:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(relative)
        fingerprints[relative] = acceptance.digest(target)
    manifest.write_text(json.dumps(fingerprints))
    return ui, manifest, fingerprints


def test_redesign_manifest_checks_all_artifacts_and_source(alternate_ui):
    ui, manifest, fingerprints = alternate_ui
    assert acceptance.alternate_build_fingerprints(ui, manifest, True) == fingerprints
    assert acceptance.alternate_build_fingerprints(ui, None, False) == {
        relative: checksum
        for relative, checksum in fingerprints.items()
        if relative.startswith("preview/ui/")
    }
    with pytest.raises(acceptance.AcceptanceFailed, match="redesign_build_manifest_required"):
        acceptance.alternate_build_fingerprints(ui, None, True)


@pytest.mark.parametrize(
    "change,reason",
    [
        ("new asset", "ui_build_fingerprint_mismatch"),
        ("missing asset", "ui_build_fingerprint_mismatch"),
        ("edited source", "ui_source_fingerprint_mismatch"),
        ("omitted source", "redesign_source_fingerprints_missing"),
        ("escaping path", "invalid_ui_build_manifest"),
    ],
)
def test_redesign_manifest_rejects_incomplete_or_mismatched_build(alternate_ui, change, reason):
    ui, manifest, fingerprints = alternate_ui
    if change == "new asset":
        (ui / "assets/extra.js").write_text("unrecorded")
    elif change == "missing asset":
        (ui / "assets/index.js").unlink()
    elif change == "edited source":
        (ui.parents[1] / "studio-ui/src/App.tsx").write_text("changed")
    elif change == "omitted source":
        del fingerprints["studio-ui/src/App.tsx"]
    elif change == "escaping path":
        fingerprints["../outside.js"] = "0" * 64
    manifest.write_text(json.dumps(fingerprints))
    with pytest.raises(acceptance.AcceptanceFailed, match=reason):
        acceptance.alternate_build_fingerprints(ui, manifest, True)


def test_code_bearing_or_invalid_child_output_is_withheld():
    secret = "synthetic-test-only-secret"
    for output in (json.dumps({"code": secret}), "not JSON", "[]"):
        with pytest.raises(acceptance.AcceptanceFailed) as error:
            acceptance.safe_json(output, {"author": secret})
        assert secret not in str(error.value)
        assert output not in str(error.value)


@pytest.mark.parametrize("forced", [False, True])
def test_cleanup_signals_only_owned_handle_and_reports_forcing(forced):
    class Owned:
        def __init__(self):
            self.calls = []

        def poll(self):
            return None

        def send_signal(self, sig):
            self.calls.append(("signal", sig))

        def wait(self, timeout):
            self.calls.append(("wait", timeout))
            if forced and timeout == 60:
                raise subprocess.TimeoutExpired("synthetic", timeout)

        def kill(self):
            self.calls.append(("kill",))

    owned = Owned()
    assert acceptance.stop_owned(owned) is not forced
    assert owned.calls[0] == ("signal", signal.SIGINT)
    assert (("kill",) in owned.calls) is forced


@pytest.mark.parametrize("result", [0, errno.EPERM, errno.ECONNREFUSED])
def test_occupied_and_blocked_ports_are_not_treated_as_free(monkeypatch, result):
    class Connection:
        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def settimeout(self, timeout):
            pass

        def connect_ex(self, address):
            assert address == ("127.0.0.1", 8810)
            return result

    monkeypatch.setattr(acceptance.socket, "socket", lambda *_: Connection())
    if result == errno.ECONNREFUSED:
        acceptance.port_closed(8810)
    else:
        with pytest.raises(acceptance.AcceptanceFailed):
            acceptance.port_closed(8810)


def test_child_cleanup_failure_still_stops_server(monkeypatch, tmp_path):
    server = object()
    stopped = []

    class Child:
        def communicate(self, *args, **kwargs):
            raise acceptance.AcceptanceFailed("synthetic_child_failure")

    child = Child()

    def stop(process):
        stopped.append(process)
        if process is child:
            raise OSError("synthetic_cleanup_failure")
        return True

    monkeypatch.setattr(acceptance, "pack_fault", lambda _: None)
    monkeypatch.setattr(acceptance, "port_closed", lambda _: None)
    monkeypatch.setattr(acceptance, "start_server", lambda *_: server)
    monkeypatch.setattr(acceptance, "await_codes", lambda _: {"author": "a", "reviewer": "r"})
    monkeypatch.setattr(acceptance.subprocess, "Popen", lambda *_, **__: child)
    monkeypatch.setattr(acceptance, "stop_owned", stop)
    report = {"cleanup": "no_process_started"}
    with pytest.raises(acceptance.AcceptanceFailed, match="synthetic_child_failure"):
        acceptance.execute(report, tmp_path, 8810, acceptance.CHROME)
    assert stopped == [child, server]
    assert report["cleanup"] == "failed"
