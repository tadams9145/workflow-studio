"""Check both versions of the installed starter handoff without a listener."""

import hashlib
import json
import runpy
import signal
import sys
import tarfile
from contextlib import asynccontextmanager, contextmanager
from io import BytesIO, StringIO
from pathlib import Path
from types import SimpleNamespace
from zipfile import ZipFile

import pytest
import workflow_studio_sdk as sdk
from workflow_studio_sdk.starter import init_project

from scripts import sdk05_package_check as checker

LEGACY = {"author", "observer", "reviewer"}
CURRENT = {"developer", "release-owner", "requester", "reviewer"}


def package_set(directory, version, *, historical, client_name=None):
    sdk, runtime, client = (
        ("eva_workflow_sdk", "eva_workflow_dev", "eva-workflow-client")
        if historical
        else ("workflow_studio_sdk", "workflow_studio_server", "workflow-studio-client")
    )
    for module in (sdk, runtime):
        with ZipFile(directory / f"{module}-{version}-py3-none-any.whl", "w") as wheel:
            wheel.writestr(
                f"{module}-{version}.dist-info/METADATA",
                f"Name: {module.replace('_', '-')}\nVersion: {version}\n"
                + (f"Requires-Dist: {sdk}=={version}\n" if module == runtime else ""),
            )
    name = client_name or ("@eva/workflow-client" if historical else "@workflow-studio/client")
    with tarfile.open(directory / f"{client}-{version}.tgz", "w:gz") as archive:
        data = json.dumps({"name": name, "version": version}).encode()
        member = tarfile.TarInfo("package/package.json")
        member.size = len(data)
        archive.addfile(member, BytesIO(data))


@pytest.mark.parametrize(
    ("requested", "historical"), [(None, True), ("0.5.0", True), ("0.5.0", False), ("1.0.0", False)]
)
def test_checker_uses_one_package_layout_from_install_through_review(
    tmp_path, monkeypatch, capsys, requested, historical
):
    version = requested or "0.5.0"
    package_set(tmp_path, version, historical=historical)
    args = ["checker", "--artifacts", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", args + (["--version", requested] if requested else []))
    cli = "eva-workflow" if historical else "workflow-studio"
    sdk = "eva_workflow_sdk" if historical else "workflow_studio_sdk"
    server = "studio_lab" if historical else "workflow_studio_server"
    client = "@eva/workflow-client" if historical else "@workflow-studio/client"
    cases = ["approve", "reject", "stale_evidence", "restart", "lost_response"]
    run = {"id": "run_" + "a" * 24, "status": "awaiting_review"}

    @contextmanager
    def studio(path, port, directory, env, *, version):
        assert path.name == cli
        assert version == (requested or "0.5.0")
        roles = LEGACY if version == "0.5.0" else CURRENT
        yield "http://127.0.0.1:8822", dict.fromkeys(roles, "synthetic")

    def command(label, arguments, directory, environment, **options):
        if label == "scaffold starter":
            (directory / "project").mkdir()
        if label in {"core doctor", "runtime doctor"}:
            assert Path(arguments[0]).name == cli
            state = "ready" if label == "runtime doctor" else "unavailable"
            return json.dumps(
                {"authoring": "ready", "dev": state, "test": state, "ui_available": True}
            )
        if label == "verify isolated Python imports and generated types":
            assert f"import {sdk}" in arguments[-1] and repr(server) in arguments[-1]
        if label == "check Studio SDK examples":
            script = Path(arguments[1])
            assert Path(arguments[-1]).as_posix().endswith(f"/node_modules/{client}")
            snippets = (script.parents[1] / "studio-ui/src/sdk-examples.ts").read_text()
            assert f"from {sdk} import" in snippets and f'from "{client}"' in snippets
            assert all(f'"{part}"' in script.read_text() for part in client.split("/"))
        if label == "observe installed Studio from Python":
            assert f"from {sdk} import" in arguments[-2]
            return json.dumps({"release_id": "release", "run_id": "first"})
        if label == "review and trace from TypeScript":
            assert f'from "{client}"' in (directory / "loopback.mjs").read_text()
        return json.dumps(
            {
                "validate starter": {"valid": True},
                "test without runtime": {"code": "runtime_unavailable"},
                "compare starter": {"changed": False, "changes": []},
                "compare changed starter": {
                    "changed": True,
                    "changes": [{"path": "/workflow/name"}],
                },
                "rehearse starter": {
                    "passed": True,
                    "forbidden_attempts": 0,
                    "review_cases": [{"exercise": case, "passed": True} for case in cases],
                },
            }.get(label, run)
        )

    monkeypatch.setattr(checker, "command", command)
    monkeypatch.setattr(checker, "studio", studio)
    checker.main()
    assert json.loads(capsys.readouterr().out)["version"] == version


@pytest.mark.parametrize("version", ["0.5.0", "1.0.0"])
def test_checker_rejects_mixed_or_out_of_version_archives(tmp_path, monkeypatch, version):
    package_set(tmp_path, version, historical=True)
    if version == "0.5.0":
        (tmp_path / "eva-workflow-client-0.5.0.tgz").rename(
            tmp_path / "workflow-studio-client-0.5.0.tgz"
        )
    monkeypatch.setattr(
        sys, "argv", ["checker", "--artifacts", str(tmp_path), "--version", version]
    )
    monkeypatch.setattr(checker, "command", lambda *_a, **_kw: pytest.fail("started install"))
    with pytest.raises(SystemExit) as error:
        checker.main()
    assert error.value.code == 2


@pytest.mark.parametrize("historical", [True, False])
def test_checker_rejects_another_clients_metadata(tmp_path, monkeypatch, historical):
    version = "0.5.0" if historical else "1.0.0"
    wrong_name = "@workflow-studio/client" if historical else "@eva/workflow-client"
    package_set(tmp_path, version, historical=historical, client_name=wrong_name)
    monkeypatch.setattr(
        sys, "argv", ["checker", "--artifacts", str(tmp_path), "--version", version]
    )
    monkeypatch.setattr(checker, "command", lambda *_a, **_kw: "")
    with pytest.raises(ValueError, match="TypeScript package"):
        checker.main()


@pytest.mark.parametrize("wrong", ["workflow-studio-sdk", "eva-workflow-sdk"])
def test_checker_rejects_renamed_or_wrong_version_wheels_before_install(
    tmp_path, monkeypatch, wrong
):
    package_set(tmp_path, "0.5.0", historical=True)
    with ZipFile(tmp_path / "eva_workflow_sdk-0.5.0-py3-none-any.whl", "w") as wheel:
        version = "0.5.0" if wrong == "workflow-studio-sdk" else "1.0.0"
        wheel.writestr(
            "eva_workflow_sdk-0.5.0.dist-info/METADATA", f"Name: {wrong}\nVersion: {version}\n"
        )
    monkeypatch.setattr(sys, "argv", ["checker", "--artifacts", str(tmp_path)])
    monkeypatch.setattr(checker, "command", lambda *_a, **_kw: pytest.fail("started install"))
    with pytest.raises(ValueError, match="wheel"):
        checker.main()


@pytest.mark.parametrize("script", ["dx_consumer_package_check", "custom_logic_package_check"])
def test_current_journeys_launch_disposable_studio_and_receive_their_fixture_roles(
    tmp_path, monkeypatch, script
):
    version = "1.0.0"
    package_set(tmp_path, version, historical=False)
    (tmp_path / "SHA256SUMS").write_text(
        "".join(
            f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.name}\n"
            for path in tmp_path.iterdir()
        )
    )
    args = [script, "--artifacts", str(tmp_path), "--port", "8822"]
    if script == "dx_consumer_package_check":
        args += ["--version", version]
    received = []

    @contextmanager
    def launch(args, *, stdout, **_options):
        assert args[1:] == ["dev", "--port", "8822"]
        for role in LEGACY | CURRENT:
            print(f"Synthetic {role} access code (this process only): demo-{role}", file=stdout)
        stdout.flush()
        yield SimpleNamespace(poll=lambda: None, send_signal=lambda _: None, wait=lambda **_: 0)

    def command(label, arguments, *_args, **kwargs):
        if arguments[1] == "init":
            Path(arguments[2]).mkdir()
        if label == "verify packaged generated projects":
            received.append(json.loads(kwargs["stdin"]))
        return "{}"

    def journey(_args, **kwargs):
        received.append(json.loads(kwargs["input"]))
        return SimpleNamespace(stdout="{}", stderr="", returncode=0)

    monkeypatch.setitem(sys.modules, "sdk05_package_check", checker)
    monkeypatch.setattr(sys, "argv", args)
    monkeypatch.setattr(checker, "command", command)
    monkeypatch.setattr(checker, "copy_dependencies", lambda *_args: {})
    monkeypatch.setattr(checker, "port_free", lambda _: None)
    monkeypatch.setattr(checker.subprocess, "Popen", launch)
    monkeypatch.setattr(checker.subprocess, "run", journey)
    monkeypatch.setattr(checker.time, "sleep", lambda _: pytest.fail("waiting for missing roles"))
    runpy.run_path(str(checker.ROOT / "scripts" / f"{script}.py"), run_name="__main__")
    (codes,) = received
    assert codes == {role: f"demo-{role}" for role in CURRENT}


@pytest.mark.parametrize("version", [None, "0.5.0", "1.0.0"])
def test_installed_checker_waits_for_roles_the_package_provides(monkeypatch, tmp_path, version):
    roles = CURRENT if version == "1.0.0" else LEGACY
    stopped = []
    probes = []

    @contextmanager
    def launch(args, *, stdout, **_options):
        expected = ["workflow-studio", "dev", "--port", "8822"]
        if roles == LEGACY:
            expected += ["--database", "studio.sqlite"]
        assert args == expected
        for role in roles | {"supervisor"}:
            print(f"Synthetic {role} access code (this process only): demo-{role}", file=stdout)
        stdout.flush()
        yield SimpleNamespace(poll=lambda: None, send_signal=stopped.append, wait=lambda **_: 0)

    monkeypatch.setattr(checker, "port_free", probes.append)
    monkeypatch.setattr(checker.subprocess, "Popen", launch)
    monkeypatch.setattr(checker.time, "sleep", lambda _: pytest.fail("waiting for missing roles"))
    options = {} if version is None else {"version": version}
    with checker.studio(Path("workflow-studio"), 8822, tmp_path, {}, **options) as (origin, codes):
        assert origin == "http://127.0.0.1:8822"
        assert codes == {role: f"demo-{role}" for role in roles}
    assert stopped == [signal.SIGINT]
    assert probes == [8822, 8822]


@pytest.mark.parametrize("legacy", [False, True])
def test_installed_probe_respects_the_starters_release_and_observation_roles(
    tmp_path, monkeypatch, capsys, legacy
):
    monkeypatch.chdir(tmp_path)
    bundle = init_project(tmp_path, "human-review")
    calls = []
    pending = SimpleNamespace(
        status="awaiting_review",
        approval=SimpleNamespace(review_id="review", packet_digest="packet"),
    )

    class Session:
        def sign_in_fixture(self, role):
            self.role = role

        def workflows(self):
            return [{"spec": {"id": bundle.content.workflow.id}, "revision": 1}]

        def approve(self, operation):
            calls.append(("approve", self.role))

        def publish(self, workflow, revision):
            calls.append(("publish", self.role))
            return {"id": "release"}

        def activate(self, release):
            calls.append(("activate", self.role))
            return {"status": "active"}

        def submit_run(self, release, inputs, key):
            calls.append(("submit", self.role))
            return SimpleNamespace(id="run")

        def wait_for_run(self, run, *, timeout):
            return pending

    class AsyncSession:
        async def sign_in_fixture(self, role):
            self.role = role

        async def watch_run(self, run, *, timeout):
            calls.append(("watch", self.role))
            yield pending

    @contextmanager
    def connect(_origin):
        yield Session()

    @asynccontextmanager
    async def session():
        yield AsyncSession()

    async def connect_async(_origin):
        return session()

    roles = ["author"] if legacy else ["developer", "release-owner", "requester"]
    monkeypatch.setattr(sdk.Client, "loopback", connect)
    monkeypatch.setattr(sdk.AsyncClient, "loopback", connect_async)
    monkeypatch.setattr(sys, "argv", ["probe", "http://127.0.0.1:8822"])
    monkeypatch.setattr(sys, "stdin", StringIO(json.dumps({role: role for role in roles})))
    exec(checker.PYTHON_LOOPBACK, {})
    assert json.loads(capsys.readouterr().out)["review_id"] == "review"
    assert calls == (
        [("approve", "author"), ("publish", "author"), ("submit", "author"), ("watch", "author")]
        if legacy
        else [
            ("approve", "release-owner"),
            ("publish", "developer"),
            ("activate", "release-owner"),
            ("submit", "requester"),
            ("watch", "requester"),
        ]
    )
