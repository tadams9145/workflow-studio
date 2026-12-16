"""Verify SDK 0.5 wheels and the TypeScript tarball in disposable offline consumers."""

import argparse
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
from collections import deque
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from email.parser import BytesParser
from importlib.metadata import distribution
from pathlib import Path
from zipfile import ZipFile

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

ROOT = Path(__file__).resolve().parents[1]
VERSION = "0.5.0"


@dataclass(frozen=True)
class PackageLayout:
    sdk: str
    runtime: str
    cli: str
    client: str

    def archives(self, directory: Path, version: str) -> tuple[Path, Path, Path]:
        client = self.client.removeprefix("@").replace("/", "-")
        return (
            directory / f"{self.sdk}-{version}-py3-none-any.whl",
            directory / f"{self.runtime}-{version}-py3-none-any.whl",
            directory / f"{client}-{version}.tgz",
        )


CURRENT = PackageLayout(
    "workflow_studio_sdk", "workflow_studio_server", "workflow-studio", "@workflow-studio/client"
)
ARCHIVED = PackageLayout(
    "eva_workflow_sdk", "eva_workflow_dev", "eva-workflow", "@eva/workflow-client"
)


def consumer_source(source: str, layout: PackageLayout) -> str:
    if layout == CURRENT:
        return source
    return (
        source.replace(CURRENT.sdk, ARCHIVED.sdk)
        .replace("'workflow_studio_server'", "'studio_lab', 'eva_force'")
        .replace(CURRENT.client, ARCHIVED.client)
    )


def examples_checker(directory: Path, layout: PackageLayout) -> Path:
    """Restore the 0.5 snippet imports and fixture names only in the disposable consumer."""
    script = Path("scripts/sdk_examples_check.mjs")
    if layout == CURRENT:
        return ROOT / script
    for relative in (script, Path("studio-ui/src/sdk-examples.ts")):
        source = consumer_source((ROOT / relative).read_text(), layout)
        for old, new in (
            ('"@workflow-studio"', '"@eva"'),
            ('join(org, "client")', 'join(org, "workflow-client")'),
            ("workflow-studio-sdk-examples-", "eva-sdk-examples-"),
            ("workflow-studio ", "eva-workflow "),
            ("STUDIO_URL", "EVA_STUDIO_URL"),
            ("STUDIO_FIXTURE_ACCESS_CODE", "EVA_FIXTURE_ACCESS_CODE"),
            ("STUDIO_REQUEST_KEY", "EVA_REQUEST_KEY"),
        ):
            source = source.replace(old, new)
        target = directory / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(source)
    (directory / "studio-ui/node_modules").symlink_to(ROOT / "studio-ui/node_modules")
    (directory / "examples").symlink_to(ROOT / "examples")
    return directory / script


def stop(process: subprocess.Popen[str], initial_signal: int) -> None:
    process.send_signal(initial_signal)
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def command(
    name: str,
    arguments: list[str],
    directory: Path,
    environment: dict[str, str],
    *,
    stdin: str | None = None,
    expected: int = 0,
) -> str:
    with subprocess.Popen(
        arguments,
        cwd=directory,
        env=environment,
        text=True,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    ) as process:
        try:
            stdout, _ = process.communicate(stdin, timeout=90)
        except BaseException:
            stop(process, signal.SIGKILL)
            raise
        if process.returncode != expected:
            checkpoint = stdout.strip()
            if name == "review and trace from TypeScript" and checkpoint in {
                "sign-in",
                "read review",
                "approve review",
                "observe completion",
                "trace evidence",
            }:
                name += f" ({checkpoint})"
            raise RuntimeError(
                f"{name} failed with exit {process.returncode}; child output withheld."
            )
        return stdout


def wheel_requirements(wheel: Path, *, expected: tuple[str, str] | None = None) -> list[str]:
    with ZipFile(wheel) as archive:
        (path,) = (name for name in archive.namelist() if name.endswith(".dist-info/METADATA"))
        metadata = BytesParser().parsebytes(archive.read(path))
    if expected is not None:
        name, version = expected
        if (
            canonicalize_name(metadata.get("Name", "")) != canonicalize_name(name)
            or metadata.get("Version") != version
        ):
            raise ValueError("Unexpected wheel name or version.")
    return metadata.get_all("Requires-Dist", [])


def copy_dependencies(
    environment: Path, requirements: list[str], provided: dict[str, str]
) -> dict[str, str]:
    """Install the declared dependency closure from already installed distribution files."""
    destination = (
        environment / f"lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    )
    versions: dict[str, str] = {}
    seen: set[tuple[str, str]] = set()
    pending = deque((requirement, "") for requirement in requirements)
    while pending:
        requirement_text, extra = pending.popleft()
        requirement = Requirement(requirement_text)
        if requirement.marker and not requirement.marker.evaluate({"extra": extra}):
            continue
        name = canonicalize_name(requirement.name)
        if name in provided:
            if not requirement.specifier.contains(provided[name]):
                raise RuntimeError(f"Local wheel version does not satisfy {name}.")
            continue
        installed = distribution(name)
        if requirement.url or not requirement.specifier.contains(installed.version):
            raise RuntimeError(f"Installed dependency does not satisfy {name}.")
        if name not in versions:
            for relative in installed.files or []:
                if (
                    relative.is_absolute()
                    or ".." in relative.parts
                    or "__pycache__" in relative.parts
                ):
                    continue
                source = Path(str(installed.locate_file(relative)))
                if source.is_file():
                    target = destination / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(source, target)
            versions[name] = installed.version
        for selected in {"", *requirement.extras}:
            if (name, selected) not in seen:
                seen.add((name, selected))
                pending.extend((dependency, selected) for dependency in installed.requires or [])
    return versions


def install_client(
    tarball: Path, directory: Path, version: str = VERSION, *, layout: PackageLayout = CURRENT
) -> Path:
    scope, name = layout.client.split("/")
    organization = directory / "node_modules" / scope
    organization.mkdir(parents=True)
    with tarfile.open(tarball, "r:gz") as archive:
        members = archive.getmembers()
        if any(
            not member.name.startswith("package/") or not (member.isfile() or member.isdir())
            for member in members
        ):
            raise ValueError("Unexpected TypeScript tarball layout.")
        archive.extractall(organization, members, filter="data")
    package = organization / name
    (organization / "package").rename(package)
    metadata = json.loads((package / "package.json").read_text())
    if metadata.get("name") != layout.client or metadata.get("version") != version:
        raise ValueError("Unexpected TypeScript package name or version.")
    return package


def port_free(port: int) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", port))
        except OSError:
            raise RuntimeError("Choose a free loopback port.") from None


@contextmanager
def studio(
    cli: Path, port: int, directory: Path, environment: dict[str, str], *, version: str = VERSION
) -> Iterator[tuple[str, dict[str, str]]]:
    port_free(port)
    if version == VERSION:
        roles = {"author", "observer", "reviewer"}
        database = ["--database", "studio.sqlite"]
    else:
        roles = {"developer", "release-owner", "requester", "reviewer"}
        # Plain dev imports the starter. A disposable workspace needs no persistent signing key.
        database = []
    log = directory / "studio.log"
    with (
        log.open("w") as stream,
        subprocess.Popen(
            [str(cli), "dev", "--port", str(port), *database],
            cwd=directory,
            env=environment,
            text=True,
            stdout=stream,
            stderr=stream,
            stdin=subprocess.DEVNULL,
        ) as process,
    ):
        try:
            deadline = time.monotonic() + 20
            while process.poll() is None and time.monotonic() < deadline:
                output = log.read_text()
                codes = {
                    role: code
                    for role, code in re.findall(
                        r"Synthetic ([\w-]+) access code \(this process only\): ([\w-]+)", output
                    )
                    if role in roles
                }
                if codes.keys() == roles:
                    break
                time.sleep(0.1)
            else:
                raise RuntimeError("Installed Studio did not start; child output withheld.")
            yield f"http://127.0.0.1:{port}", codes
        finally:
            stop(process, signal.SIGINT)
            port_free(port)


PYTHON_CORE = """
from importlib.util import find_spec
from pathlib import Path
import workflow_studio_sdk

assert Path(workflow_studio_sdk.__file__).is_relative_to(Path(__import__('sys').prefix))
for name in ('workflow_studio_server', 'langgraph', 'fastapi'):
    assert find_spec(name) is None
import runpy
types = runpy.run_path('workflow_types.py')
assert types['WorkflowInput'].__required_keys__ == {'request_id'}
assert types['WorkflowOutput'].__required_keys__

from workflow_studio_sdk import WorkflowBundle
before = WorkflowBundle.load(Path('workflow.bundle.json').read_bytes())
workflow = before.content.workflow
workflow.name = 'Installed verifier revision'
after = WorkflowBundle.build(workflow, before.content.operations, before.content.tests)
Path('revised.bundle.json').write_bytes(after.dumps().encode("utf-8"))
"""

PYTHON_LOOPBACK = """
import asyncio, json, sys
from contextlib import ExitStack
from pathlib import Path
from workflow_studio_sdk import AsyncClient, Client, WorkflowBundle

origin = sys.argv[1]
codes = json.load(sys.stdin)
bundle = WorkflowBundle.load(Path('workflow.bundle.json').read_bytes())
workflow = bundle.content.workflow
legacy = "author" in codes
requester = "author" if legacy else "requester"
with ExitStack() as clients:
    def signed_in(role):
        client = clients.enter_context(Client.loopback(origin))
        client.sign_in_fixture(codes[role])
        return client

    owner = signed_in("author" if legacy else "release-owner")
    for operation in bundle.content.operations:
        owner.approve(operation.id)
    author = owner if legacy else signed_in("developer")
    draft = next(item for item in author.workflows() if item['spec']['id'] == workflow.id)
    release = author.publish(workflow.id, draft['revision'])
    if not legacy:
        assert owner.activate(release['id'])["status"] == "active"
    client = author if legacy else signed_in(requester)
    run = client.submit_run(release['id'], workflow.example_input, 'sdk05-installed')
    pending = client.wait_for_run(run.id, timeout=10)
    assert pending.status == 'awaiting_review' and pending.approval is not None

async def observe():
    async with await AsyncClient.loopback(origin) as client:
        await client.sign_in_fixture(codes[requester])
        observations = [
            item async for item in client.watch_run(run.id, timeout=10)
        ]
        assert observations[-1].status == 'awaiting_review'
        assert observations[-1].approval is not None
        assert observations[-1].approval.review_id == pending.approval.review_id

asyncio.run(observe())
print(json.dumps({'release_id': release['id'], 'run_id': run.id,
                  'review_id': pending.approval.review_id,
                  'packet_digest': pending.approval.packet_digest}))
"""

TYPESCRIPT_LOOPBACK = """
import assert from "node:assert/strict";
import { Client, createLoopbackTransport } from "@workflow-studio/client";

let input = "";
for await (const chunk of process.stdin) input += chunk;
const {run_id, review_id, packet_digest, reviewer} = JSON.parse(input);
const transport = createLoopbackTransport(process.argv[2]);
let checkpoint = "sign-in";
try {
  const client = new Client(transport);
  await client.connect();
  await client.signInFixture(reviewer);
  checkpoint = "read review";
  const review = await client.getReview(review_id);
  assert.equal(review.packet_digest, packet_digest);
  assert.equal(review.status, "pending");
  checkpoint = "approve review";
  const decision = await client.decideReview(review_id, {
    packet_digest, decision: "approve", reason: "Installed fixture review",
    idempotency_key: "sdk05-installed-decision",
  });
  assert.equal(decision.status, "approved");
  checkpoint = "observe completion";
  const statuses = [];
  let result;
  for await (const run of client.watchRun(run_id, {timeoutMs: 10000})) {
    statuses.push(run.status);
    result = run.result;
  }
  assert.equal(statuses.at(-1), "completed");
  assert.equal(result?.review, "approved");
  checkpoint = "trace evidence";
  const trace = await client.traceEvidence(run_id, result.receipt_id);
  assert.ok(trace.receipts.length >= 2);
} catch {
  process.stdout.write(checkpoint);
  process.exitCode = 1;
} finally {
  transport.close();
}
"""


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--port", default=8822, type=int)
    parser.add_argument(
        "--offline-only",
        action="store_true",
        help="Run independent installed checks; explicitly skip listener-dependent checks",
    )
    parser.add_argument(
        "--version",
        default=VERSION,
        help="Explicit local package version; default preserves the SDK 0.5 rehearsal",
    )
    args = parser.parse_args()
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", args.version):
        parser.error("Use a numeric local package version.")
    version = args.version
    if not 1024 <= args.port <= 65535:
        parser.error("Use a loopback port from 1024 through 65535.")
    artifacts = args.artifacts.resolve()
    layout = CURRENT
    if version == VERSION and any(path.is_file() for path in ARCHIVED.archives(artifacts, version)):
        if any(path.is_file() for path in CURRENT.archives(artifacts, version)):
            parser.error("Supply a single complete package layout for SDK 0.5.0.")
        layout = ARCHIVED
    core, dev, ts = layout.archives(artifacts, version)
    if not all(path.is_file() for path in (core, dev, ts)):
        parser.error(
            "Supply a directory containing the SDK wheel, runtime wheel and client tarball."
        )
    core_requirements = wheel_requirements(core, expected=(layout.sdk, version))
    dev_requirements = wheel_requirements(dev, expected=(layout.runtime, version))
    with tempfile.TemporaryDirectory(prefix="workflow-studio-sdk05-installed-") as name:
        directory = Path(name)
        environment = {
            "PATH": os.environ["PATH"],
            "TMPDIR": name,
            "UV_NO_CONFIG": "1",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        }
        python_env = directory / "python-env"
        python = python_env / "bin/python"
        cli = python_env / "bin" / layout.cli
        uv = ["uv", "--cache-dir", str(directory / "uv-cache")]

        def run(
            label: str, arguments: list[str], *, stdin: str | None = None, expected: int = 0
        ) -> str:
            return command(label, arguments, project, environment, stdin=stdin, expected=expected)

        project = directory
        run(
            "create consumer environment",
            uv + ["venv", "--offline", "--python", sys.executable, str(python_env)],
        )
        install = uv + ["pip", "install", "--offline", "--no-deps", "--python", str(python)]
        run("install SDK wheel", install + [str(core)])
        provided: dict[str, str] = {
            canonicalize_name(name): version for name in (layout.sdk, layout.runtime)
        }
        core_dependencies = copy_dependencies(python_env, core_requirements, provided)
        package = install_client(ts, directory, version, layout=layout)
        core_doctor = json.loads(run("core doctor", [str(cli), "doctor"]))
        assert core_doctor["authoring"] == "ready"
        assert core_doctor["test"] == core_doctor["dev"] == "unavailable"
        run("scaffold starter", [str(cli), "init", "project"])
        project = directory / "project"
        bundle = "workflow.bundle.json"
        assert json.loads(run("validate starter", [str(cli), "validate", bundle]))["valid"]
        unavailable = json.loads(run("test without runtime", [str(cli), "test"], expected=2))
        assert unavailable["code"] == "runtime_unavailable"
        assert json.loads(run("compare starter", [str(cli), "diff", bundle, bundle, "--json"])) == {
            "changed": False,
            "changes": [],
        }
        for language, extension in (("python", "py"), ("typescript", "ts")):
            run(
                "generate starter types",
                [
                    str(cli),
                    "generate-types",
                    bundle,
                    "--language",
                    language,
                    "--output",
                    f"workflow_types.{extension}",
                ],
            )
        run(
            "verify isolated Python imports and generated types",
            [str(python), "-I", "-c", consumer_source(PYTHON_CORE, layout)],
        )
        revised = json.loads(
            run(
                "compare changed starter",
                [str(cli), "diff", bundle, "revised.bundle.json", "--json"],
            )
        )
        assert revised["changed"] and revised["changes"][0]["path"] == "/workflow/name"
        run(
            "type-check generated Python declarations",
            [str(Path(sys.executable).parent / "mypy"), "--strict", "workflow_types.py"],
        )
        run(
            "type-check generated declarations",
            [
                str(ROOT / "studio-ui/node_modules/.bin/tsc"),
                "--strict",
                "--noEmit",
                "workflow_types.ts",
            ],
        )
        if not args.offline_only:
            run(
                "check Studio SDK examples",
                [
                    "node",
                    str(examples_checker(directory, layout)),
                    "--python",
                    str(python),
                    "--client-package",
                    str(package),
                ],
            )

        run("install optional runtime wheel", install + [str(dev)])
        dev_dependencies = copy_dependencies(python_env, dev_requirements, provided)
        doctor = json.loads(run("runtime doctor", [str(cli), "doctor"]))
        assert doctor["dev"] == doctor["test"] == "ready" and doctor["ui_available"]
        rehearsal = json.loads(run("rehearse starter", [str(cli), "test"]))
        assert rehearsal["passed"] and rehearsal["forbidden_attempts"] == 0
        exercises = {item["exercise"] for item in rehearsal["review_cases"] if item["passed"]}
        assert exercises == {"approve", "reject", "stale_evidence", "restart", "lost_response"}

        if args.offline_only:
            print(
                json.dumps(
                    {
                        "version": version,
                        "isolated_core": True,
                        "dependency_counts": {
                            "core": len(core_dependencies),
                            "runtime": len(dev_dependencies),
                        },
                        "generated_types": ["python", "typescript"],
                        "review_exercises": sorted(exercises),
                        "skipped": [
                            "exact Studio snippets requiring a listener",
                            "live loopback clients and UI",
                        ],
                        "loopback_released": None,
                    },
                    indent=2,
                )
            )
            return

        with studio(cli, args.port, project, environment, version=version) as (origin, codes):
            run(
                "read installed Studio UI",
                [
                    str(python),
                    "-I",
                    "-c",
                    "import sys, urllib.request; assert b'<html' in urllib.request.urlopen(sys.argv[1], timeout=5).read().lower()",
                    origin,
                ],
            )
            roles: tuple[str, ...]
            if version == VERSION:
                roles = ("author",)
                consumer_input = None
            else:
                roles = ("developer", "release-owner", "requester")
                consumer_input = codes["requester"] + "\n"
            pending = json.loads(
                run(
                    "observe installed Studio from Python",
                    [str(python), "-I", "-c", consumer_source(PYTHON_LOOPBACK, layout), origin],
                    stdin=json.dumps({role: codes[role] for role in roles}),
                )
            )
            for language, consumer in (
                ("Python", [str(python), "-I", "consumer.py"]),
                ("TypeScript", ["node", "consumer.mts"]),
            ):
                submitted = json.loads(
                    run(
                        f"submit with scaffolded {language} consumer",
                        consumer
                        + [
                            origin,
                            "submit",
                            pending["release_id"],
                            "sdk05-scaffold-" + language.lower(),
                        ],
                        stdin=consumer_input,
                    )
                )
                assert submitted["status"] == "awaiting_review"
                assert submitted["id"] != pending["run_id"]
                assert re.fullmatch(r"run_[a-f0-9]{24}", submitted["id"])
                inspected = json.loads(
                    run(
                        f"inspect with scaffolded {language} consumer",
                        consumer + [origin, "inspect", submitted["id"]],
                        stdin=consumer_input,
                    )
                )
                assert inspected == submitted

            (project / "loopback.mjs").write_text(consumer_source(TYPESCRIPT_LOOPBACK, layout))
            run(
                "review and trace from TypeScript",
                ["node", "loopback.mjs", origin],
                stdin=json.dumps({**pending, "reviewer": codes["reviewer"]}),
            )
        print(
            json.dumps(
                {
                    "version": version,
                    "dependency_counts": {
                        "core": len(core_dependencies),
                        "runtime": len(dev_dependencies),
                    },
                    "isolated_core": True,
                    "generated_types": ["python", "typescript"],
                    "studio_examples": 10,
                    "review_exercises": sorted(exercises),
                    "installed_loopback_clients": ["python", "async_python", "typescript"],
                    "scaffolded_consumers": ["python", "typescript"],
                    "loopback_released": True,
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
