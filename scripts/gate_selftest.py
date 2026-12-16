"""The gate's own suite: its entry scripts run for real against fake tools.

    python3 scripts/gate_selftest.py [-v]

These tests start processes, so they are a suite of their own and not part of the pytest
run, whose guard forbids child processes (08-SECURITY-AND-TESTS.md section 2, rule 2). Each
test builds a throwaway git repository holding the real gate scripts and synthetic files,
puts fake docker, curl, uv, node, npm, gitleaks and a browser on PATH, runs an entry script,
and reads what the fakes were asked to do. Nothing here reaches a network, a real service,
a real container or the real inventory; every value is invented.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESTRICTED = "source-of-truth/AZURE_INVENTORY.md"
GUID = "3f1c2d4e-5a6b-4c7d-8e9f-0a1b2c3d4e5f"
INVENTORY = f"""# Synthetic inventory

| Field | Value |
| --- | --- |
| Subscription | {GUID} |
| Registry | fabrikamacr |
"""
SCRIPTS = (
    "scripts/gate.sh",
    "scripts/gate_linux.sh",
    "scripts/gate_image_check.sh",
    "scripts/gate_publishable.sh",
    "scripts/gate_support.py",
    "scripts/gate_sources.py",
)
BROWSER_FILES = (
    "access-keyboard access-token certified-type local-sign-in pricing-canvas pricing-history-reads "
    "pricing-history pricing-hosted-identity pricing-request release-suspension "
    "review-packet-preview review-status rule-approval uncertified-authoring "
    "pricing-rehearsal type-rehearsal demo-walkthrough type-rehearsal-breakage"
).split()

# A fake docker: it records every call, and behaves as FAKE_DOCKER says. For `run` of the
# gate it plays the container: unpacks the archive it is given, and writes the quarantine.
FAKE_DOCKER = r"""#!/usr/bin/env python3
import json, os, subprocess, sys, tarfile, time
from pathlib import Path
log = Path(os.environ["FAKE_LOG"])
with log.open("a") as stream:
    stream.write(json.dumps(sys.argv[1:]) + "\n")
if "SYSTEM_ACCESSTOKEN" in os.environ:
    (log.parent / "token-seen").write_text("docker\n")
mode = set(os.environ.get("FAKE_DOCKER", "").split(","))
args = sys.argv[1:]
command = args[0] if args else ""
state = Path(os.environ["FAKE_STATE"])
state.mkdir(exist_ok=True)

def mounts():
    found = {}
    for index, arg in enumerate(args):
        if arg == "-v":
            host, _, inside = args[index + 1].partition(":")
            found[inside.split(":")[0]] = host
    return found

if command == "build":
    if "--iidfile" in args and "missing-iid" not in mode:
        iid = "studio-gate-toolchain:local" if "mutable-iid" in mode else "sha256:" + "a" * 64
        Path(args[args.index("--iidfile") + 1]).write_text(iid + "\n")
    sys.exit(1 if "build-fails" in mode else 0)
if command == "image":
    print("sha256:fake arm64")
    sys.exit(0)
if command == "ps":
    if "ps-fails" in mode:
        sys.exit(1)
    name = next(a for a in args if a.startswith("name=")).split("=", 1)[1].strip("^/$")
    if "stuck" in mode or (state / name).exists():
        print("f00d")
    sys.exit(0)
if command == "rm":
    if "rm-fails" in mode:
        sys.exit(1)
    for name in args[2:]:
        (state / name).unlink(missing_ok=True)
    sys.exit(0)
if command == "run" and "--name" in args and args[args.index("--name") + 1].startswith("studio-gate-"):
    name = args[args.index("--name") + 1]
    (state / name).touch()
    if "slow" in mode:
        time.sleep(30)
    out = Path(mounts()["/out"])
    repo = state / "repo"
    repo.mkdir(exist_ok=True)
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        archive.extractall(repo)
    names = sorted(str(p.relative_to(repo)) for p in repo.rglob("*") if p.is_file())
    (state / "archive-names.json").write_text(json.dumps(names))
    if "check-export" in mode:
        sys.path.insert(0, str(repo / "scripts"))
        from gate_sources import archive_evidence
        observation = archive_evidence(repo, Path(mounts()["/gate-inputs"]))
        (state / "checked-source.json").write_text(json.dumps(observation))
    if "abnormal" in mode:
        sys.exit(137)
    console = "Gate summary\nPASSED\n"
    if "leak" in mode:
        console += "connected to fabrikamacr\n"
    (out / "console.log").write_text(console)
    (out / "gate").mkdir()
    (out / "gate" / "summary.tsv").write_text("part\texit\n")
    if "value-dir" in mode:
        (out / "gate" / os.environ["FAKE_VALUE"]).mkdir()
    status = 1 if "gate-fails" in mode else 0
    if "copy-fails" in mode:
        sys.exit(71)
    (out / "gate-exit").write_text(f"{status}\n")
    if "no-receipt" not in mode:
        subprocess.run([sys.executable, os.environ["FAKE_SUPPORT"], "receipt", "--directory", str(out)], check=True)
    if "late-dir" in mode:
        (out / "gate" / "late").mkdir()
    if "lie" in mode:
        sys.exit(0 if status else 1)
    sys.exit(status)
if command == "run" and "-d" not in args and "--entrypoint" not in args:
    name = args[args.index("--name") + 1]
    (state / name).touch()
    if "health-fails" in mode:
        sys.exit(1)
    time.sleep(60)
    sys.exit(0)
if command == "create":
    (state / args[args.index("--name") + 1]).touch()
    sys.exit(0)
if command == "exec":
    script = " ".join(args)
    if "workflow_studio_sdk" in script:
        print("/opt/venv/lib/python3.12/site-packages/workflow_studio_sdk")
        sys.exit(0)
    if "find" in script:
        sys.exit(1 if "search-fails" in mode else 0)
    sys.exit(0)
if command == "cp":
    source, target = args[1], Path(args[2])
    fixture = Path(os.environ["FAKE_IMAGE"])
    if source.endswith("/app/studio-ui/dist"):
        shutil = __import__("shutil")
        shutil.copytree(fixture / "dist", target)
    else:
        __import__("shutil").copytree(fixture / "sdk", target)
    sys.exit(0)
sys.exit(0)
"""

FAKE_CURL = r"""#!/usr/bin/env python3
import json, os, sys
from pathlib import Path
with Path(os.environ["FAKE_LOG"]).open("a") as stream:
    stream.write(json.dumps(["curl", *sys.argv[1:]]) + "\n")
url = sys.argv[-1]
mode = set(os.environ.get("FAKE_CURL", "").split(","))
health = url.endswith("/healthz")
counter = Path(os.environ["FAKE_STATE"]) / "curl-health"
counter.parent.mkdir(exist_ok=True)
if health:
    seen = int(counter.read_text()) + 1 if counter.exists() else 1
    counter.write_text(str(seen))
    if "refuse-twice" in mode and seen <= 2:
        print("000", end="")
        sys.exit(7)
out = sys.argv[sys.argv.index("-o") + 1] if "-o" in sys.argv else None
if out and out != "/dev/null":
    Path(out).write_text("{}")
print("200" if health else "401", end="")
if (health and "partial" in mode) or (not health and "anon-partial" in mode):
    sys.exit(18)
"""


def _write(root: Path, name: str, text: str, mode: int | None = None) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if mode is not None:
        path.chmod(mode)


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "gc.auto=0", "-C", str(root), *args],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


class Sandbox:
    """A throwaway repository with the gate's scripts, fake tools and their call log."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="gate-selftest-"))
        test.addCleanup(shutil.rmtree, self.base, True)
        self.root = self.base / "repo"
        self.bin = self.base / "bin"
        self.log = self.base / "calls.jsonl"
        self.state = self.base / "state"
        self.root.mkdir()
        self.bin.mkdir()
        _git(self.root, "init", "-q", "-b", "main")
        _git(self.root, "config", "user.email", "selftest@example.invalid")
        _git(self.root, "config", "user.name", "Selftest")
        for name in SCRIPTS:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            if (ROOT / name).exists():
                shutil.copy2(ROOT / name, self.root / name)
        _write(self.root, RESTRICTED, INVENTORY)
        _write(self.root, ".python-version", "3.12.13\n")
        _write(self.root, ".gitignore", ".demo-tmp/\n.venv/\n")
        _write(self.root, "docs/readme.md", "# Synthetic\n")
        _write(
            self.root,
            "scripts/security/check_local_dependencies.py",
            "import os, sys\n"
            "from pathlib import Path\n"
            "if os.environ.get('FAKE_EVIDENCE'):\n"
            "    out = Path('.demo-tmp/direct')\n"
            "    value = os.environ['FAKE_EVIDENCE']\n"
            "    (out / 'nested' / value / 'deeper').mkdir(parents=True)\n"
            "    (out / 'nested' / value / 'deeper' / 'run.log').write_text('synthetic')\n"
            "    (out / ('empty-' + value)).mkdir()\n"
            "    (out / (value + '.txt')).write_text('synthetic')\n"
            "    (out / 'content.log').write_text('near ' + value)\n"
            "    (out / 'keep.log').write_text('synthetic')\n"
            "print('synthetic dependency check')\n"
            "sys.exit(int(os.environ.get('FAKE_DEPENDENCY', '0')))\n",
        )
        for name in BROWSER_FILES:
            _write(self.root, f"studio-ui/tests/{name}.browser.mjs", "// synthetic\n")
        (self.bin / "docker").write_text(FAKE_DOCKER, encoding="utf-8")
        (self.bin / "curl").write_text(FAKE_CURL, encoding="utf-8")
        for tool in ("docker", "curl"):
            (self.bin / tool).chmod(0o755)
        self.commit("Start")
        inherited = {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("GATE_", "FAKE_")) and key != "SYSTEM_ACCESSTOKEN"
        }
        self.env = {
            **inherited,
            "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            "FAKE_LOG": str(self.log),
            "FAKE_STATE": str(self.state),
            "FAKE_SUPPORT": str(self.root / "scripts/gate_support.py"),
            "FAKE_DOCKER": "",
            "GIT_CONFIG_GLOBAL": os.devnull,
        }

    def commit(self, message: str) -> str:
        _git(self.root, "add", "-A")
        _git(self.root, "commit", "-q", "-m", message, "--allow-empty")
        return _git(self.root, "rev-parse", "HEAD")

    def run(
        self, *command: str, timeout: float = 120, **env: str
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            list(command),
            cwd=self.root,
            env={**self.env, **env},
            capture_output=True,
            text=True,
            timeout=timeout,
        )

    def calls(self) -> list[list[str]]:
        if not self.log.exists():
            return []
        return [json.loads(line) for line in self.log.read_text().splitlines()]

    def docker(self, verb: str) -> list[list[str]]:
        return [call for call in self.calls() if call and call[0] == verb]

    def record(self, commit: str, **changes: str) -> Path:
        record = {
            "repository": "studio",
            "branch": "refs/heads/main",
            "pipeline": "gate",
            "commit": commit,
            "result": "succeeded",
            **changes,
        }
        path = self.base / "accepted.json"
        path.write_text(json.dumps(record))
        return path


def _linux(box: Sandbox, *extra: str, **env: str) -> subprocess.CompletedProcess[str]:
    accepted = box.record(box.accepted)
    return box.run(
        "bash",
        "scripts/gate_linux.sh",
        "--out",
        ".demo-tmp/run",
        "--accepted-record",
        str(accepted),
        *extra,
        **env,
    )


class LauncherSource(unittest.TestCase):
    """1. Source checks stop the launcher before any archive, image or container."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.box.accepted = self.box.commit("Accepted")

    def assert_nothing_ran(self, result: subprocess.CompletedProcess[str]) -> None:
        self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.box.docker("build"), [])
        self.assertEqual(self.box.docker("run"), [])
        self.assertFalse(list(self.box.root.glob(".demo-tmp/gate-linux-work.*/source.tar")))

    def test_a_credential_named_path_stops_before_anything_is_archived(self) -> None:
        _write(self.box.root, "config/credentials.json", "{}\n")
        self.box.commit("Add a credential-named file")

        result = _linux(self.box, "--breakage-since", self.box.accepted)

        self.assert_nothing_ran(result)
        self.assertIn("config/credentials.json", result.stdout + result.stderr)

    def test_an_environment_value_stops_before_anything_is_archived(self) -> None:
        _write(self.box.root, "docs/copied.md", f"Subscription {GUID}\n")
        self.box.commit("Copy a value")

        result = _linux(self.box, "--breakage-since", self.box.accepted)

        self.assert_nothing_ran(result)
        self.assertIn("docs/copied.md", result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)

    def test_a_failed_exclusion_list_stops_the_launcher(self) -> None:
        wrapper = self.box.bin / "python3"
        wrapper.write_text(
            "#!/bin/sh\n"
            'case "$*" in *restricted-pathspecs*) exit 3 ;; esac\n'
            f'exec {sys.executable} "$@"\n'
        )
        wrapper.chmod(0o755)

        result = _linux(self.box, "--breakage-since", self.box.accepted)

        self.assert_nothing_ran(result)

    def test_the_export_is_bound_to_the_committed_files_without_the_host_checkout(self) -> None:
        _write(self.box.root, "docs/readme.md", "uncommitted change\n")
        result = _linux(self.box, "--breakage-since", self.box.accepted, FAKE_DOCKER="check-export")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        arguments = self.box.docker("run")[0]
        self.assertTrue(any(arg.endswith(":/gate-inputs:ro") for arg in arguments))
        self.assertIn("--iidfile", self.box.docker("build")[0])
        self.assertIn("--pull=never", arguments)
        self.assertNotIn("studio-gate-toolchain:local", arguments)
        proof = json.loads((self.box.state / "checked-source.json").read_text())
        self.assertEqual(proof["image"], "sha256:" + "a" * 64)
        self.assertEqual(proof["image_role"], "gate_toolchain")
        self.assertEqual(arguments[arguments.index("bash") - 1], proof["image"])
        self.assertEqual(proof["source_commit"], self.box.accepted)
        self.assertEqual(proof["source_tree"], _git(self.box.root, "rev-parse", "HEAD^{tree}"))
        self.assertEqual(len(proof["source_index_sha256"]), 64)
        self.assertFalse((self.box.root / ".demo-tmp/run/run/source.json").exists())

    def test_an_absent_toolchain_id_stops_before_container_start(self) -> None:
        result = _linux(self.box, FAKE_DOCKER="missing-iid")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.box.docker("build")), 1)
        self.assertEqual(self.box.docker("run"), [])

    def test_a_tag_cannot_stand_in_for_the_built_toolchain_id(self) -> None:
        result = _linux(self.box, FAKE_DOCKER="mutable-iid")
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(len(self.box.docker("build")), 1)
        self.assertEqual(self.box.docker("run"), [])

    def test_a_retargeted_uat_tag_refuses_the_historical_writer(self) -> None:
        _git(self.box.root, "tag", "uat-3", self.box.accepted)
        result = _linux(self.box, "--breakage-since", self.box.accepted)
        self.assert_nothing_ran(result)
        self.assertIn("qualification sources could not be prepared", result.stdout + result.stderr)

    def test_the_archive_holds_no_restricted_path(self) -> None:
        result = _linux(self.box, "--breakage-since", self.box.accepted)

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        names = json.loads((self.box.state / "archive-names.json").read_text())
        self.assertNotIn(RESTRICTED, names)
        self.assertIn("docs/readme.md", names)


class LauncherNames(unittest.TestCase):
    """3. A value in a path name stops the launcher, which names only a safe location."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.box.accepted = self.box.commit("Accepted")

    def test_a_folder_named_with_a_value_stops_before_anything_is_archived(self) -> None:
        _write(self.box.root, f"docs/{GUID}/notes.md", "plain\n")
        self.box.commit("A folder named with a value")

        result = _linux(self.box, "--breakage-since", self.box.accepted)

        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("build"), [])
        self.assertEqual(self.box.docker("run"), [])
        self.assertIn("docs/ (a folder name)", result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)


class TreeNames(unittest.TestCase):
    """1. Both trees are cleared by every name before either is archived."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        # The server's source has one real location (06-SPECS section 12, step 5).
        server = "packages/workflow-studio-server/src/workflow_studio_server"
        os.makedirs(self.box.root / server, exist_ok=True)
        _write(self.box.root, f"{server}/__init__.py", "")

    def stopped(self, result: subprocess.CompletedProcess[str], place: str) -> None:
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("build"), [])
        self.assertEqual(self.box.docker("run"), [])
        self.assertIn(place, result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)

    def test_the_supported_internal_link_passes(self) -> None:
        self.box.accepted = self.box.commit("Accepted")
        result = _linux(self.box, "--breakage-since", self.box.accepted)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_value_named_folder_in_accepted_history_stops_the_run(self) -> None:
        _write(self.box.root, f"notes/{GUID}/old.md", "plain\n")
        self.box.accepted = self.box.commit("Accepted, with a folder named with a value")
        (self.box.root / f"notes/{GUID}/old.md").unlink()
        self.box.commit("Candidate without it")
        self.stopped(
            _linux(self.box, "--breakage-since", self.box.accepted), "notes/ (a folder name)"
        )

    def test_a_link_whose_target_holds_a_value_stops_the_run(self) -> None:
        self.box.accepted = self.box.commit("Accepted")
        os.symlink(f"./{GUID}/../../docs/readme.md", self.box.root / "docs/pointer.md")
        self.box.commit("A link whose written target holds a value")
        self.stopped(
            _linux(self.box, "--breakage-since", self.box.accepted), "docs/ (a link target)"
        )

    def test_a_link_named_with_a_value_stops_the_run(self) -> None:
        self.box.accepted = self.box.commit("Accepted")
        os.symlink("readme.md", self.box.root / f"docs/{GUID}.md")
        self.box.commit("A link named with a value")
        self.stopped(_linux(self.box, "--breakage-since", self.box.accepted), "docs/ (a file name)")


class TreeCheckWithoutReference(unittest.TestCase):
    """1. Without the inventory to redact with, a refusal names no path at all."""

    def test_the_real_command_prints_a_fixed_location(self) -> None:
        box = Sandbox(self)
        _write(box.root, f"config/{GUID}/credentials.json", "{}\n")
        box.commit("A credential name under a folder named with a value")
        (box.root / RESTRICTED).unlink()
        result = box.run(
            sys.executable,
            str(box.root / "scripts/gate_support.py"),
            "tree-check",
            "--tree",
            "HEAD",
        )
        self.assertEqual(result.returncode, 1)
        self.assertIn("Refused: (a path): credential file name", result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)
        self.assertNotIn("config/", result.stdout)


class EvidenceRemoval(unittest.TestCase):
    """2. Rejected evidence is removed by its real path, and a failure fails closed."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.support = str(self.box.root / "scripts/gate_support.py")

    def evidence(self) -> Path:
        evidence = self.box.base / "evidence"
        _write(evidence, f"nested/{GUID}/deeper/run.log", "synthetic\n")
        (evidence / "empty-fabrikamacr").mkdir()
        _write(evidence, f"{GUID}.txt", "synthetic\n")
        _write(evidence, "content.log", f"near {GUID}\n")
        _write(evidence, "keep.log", "synthetic\n")
        return evidence

    def left(self, evidence: Path) -> list[str]:
        return sorted(p.relative_to(evidence).as_posix() for p in evidence.rglob("*"))

    def test_the_real_command_removes_rejected_entries_and_keeps_the_rest(self) -> None:
        evidence = self.evidence()
        result = self.box.run(
            sys.executable, self.support, "evidence-check", "--evidence", str(evidence), "--remove"
        )
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertEqual(self.left(evidence), ["keep.log", "nested"])
        self.assertEqual(result.stdout.count("Removed rejected evidence"), 4)
        self.assertNotIn(GUID, result.stdout + result.stderr)
        self.assertNotIn("fabrikamacr", result.stdout + result.stderr)
        again = self.box.run(
            sys.executable, self.support, "evidence-check", "--evidence", str(evidence)
        )
        self.assertEqual(again.returncode, 0, again.stdout)

    def test_a_removal_that_fails_fails_closed_and_is_not_called_removed(self) -> None:
        evidence = self.box.base / "evidence"
        _write(evidence, f"locked/{GUID}.txt", "synthetic\n")
        (evidence / "locked").chmod(0o500)
        self.addCleanup((evidence / "locked").chmod, 0o700)
        result = self.box.run(
            sys.executable, self.support, "evidence-check", "--evidence", str(evidence), "--remove"
        )
        self.assertEqual(result.returncode, 4, result.stdout + result.stderr)
        self.assertNotIn("Removed rejected evidence", result.stdout)
        self.assertIn("Could not remove", result.stdout)
        self.assertTrue((evidence / "locked" / f"{GUID}.txt").exists())


class LauncherIdentity(unittest.TestCase):
    """1. The pipeline's job token reaches neither the container nor any helper."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.box.accepted = self.box.commit("Accepted")
        wrapper = self.box.bin / "python3"
        wrapper.write_text(
            "#!/bin/sh\n"
            f'[ -n "${{SYSTEM_ACCESSTOKEN:-}}" ] && echo python3 >> "{self.box.base}/token-seen"\n'
            f'exec {sys.executable} "$@"\n'
        )
        wrapper.chmod(0o755)

    def test_the_launcher_drops_the_job_token_before_running_anything(self) -> None:
        result = _linux(
            self.box, "--breakage-since", self.box.accepted, SYSTEM_ACCESSTOKEN="synthetic-job"
        )

        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(self.box.docker("run"))
        self.assertFalse((self.box.base / "token-seen").exists())

    def test_only_the_lookup_step_of_the_pipeline_holds_the_token(self) -> None:
        text = (ROOT / "azure-pipelines.yml").read_text()
        steps = text.split("\n          - ")
        holders = [step for step in steps if "SYSTEM_ACCESSTOKEN" in step]
        self.assertEqual(len(holders), 1)
        self.assertIn("fetch-accepted", holders[0])
        self.assertNotIn("gate_linux.sh", holders[0])
        launcher = [step for step in steps if "scripts/gate_linux.sh --out" in step]
        self.assertEqual(len(launcher), 1)
        self.assertNotIn("AccessToken", launcher[0])


class LauncherPublication(unittest.TestCase):
    """2. Only a normal inner exit with a matching receipt and verified cleanup publishes."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.box.accepted = self.box.commit("Accepted")

    def run_mode(self, mode: str, **env: str) -> subprocess.CompletedProcess[str]:
        return _linux(self.box, "--breakage-since", self.box.accepted, FAKE_DOCKER=mode, **env)

    def assert_unpublished(self, result: subprocess.CompletedProcess[str]) -> None:
        # The run got as far as the container, so it is the failure under test that stops it.
        self.assertTrue(
            [c for c in self.box.docker("run") if "--name" in c], result.stdout + result.stderr
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse((self.box.root / ".demo-tmp/run/run").exists())
        self.assertNotIn("Gate summary", result.stdout)
        self.assertNotIn("fabrikamacr", result.stdout + result.stderr)
        self.assertFalse(list(self.box.root.glob(".demo-tmp/gate-linux-work.*")))

    def test_a_passing_run_is_published_and_shown(self) -> None:
        result = self.run_mode("")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("Gate summary", result.stdout)
        self.assertTrue((self.box.root / ".demo-tmp/run/run/gate-certified.json").is_file())

    def test_a_failing_gate_is_published_with_its_failure(self) -> None:
        result = self.run_mode("gate-fails")
        self.assertEqual(result.returncode, 1)
        self.assertTrue((self.box.root / ".demo-tmp/run/run/gate-certified.json").is_file())

    def test_an_abnormal_exit_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("abnormal"))

    def test_a_failed_copy_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("copy-fails"))

    def test_a_missing_receipt_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("no-receipt"))

    def test_an_exit_that_disagrees_with_the_gate_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("lie"))

    def test_a_timeout_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("slow", GATE_RUN_SECONDS="2"))

    def test_an_uncleared_console_is_not_shown(self) -> None:
        self.assert_unpublished(self.run_mode("leak"))

    def test_a_folder_added_after_the_receipt_is_not_published(self) -> None:
        self.assert_unpublished(self.run_mode("late-dir"))

    def test_a_folder_named_with_a_value_is_not_published_or_named(self) -> None:
        result = self.run_mode("value-dir", FAKE_VALUE=GUID)
        self.assert_unpublished(result)
        self.assertNotIn(GUID, result.stdout + result.stderr)

    def test_a_cleanup_that_cannot_be_verified_is_not_published(self) -> None:
        for mode in ("ps-fails", "stuck"):
            with self.subTest(mode=mode):
                shutil.rmtree(self.box.root / ".demo-tmp", ignore_errors=True)
                self.assert_unpublished(self.run_mode(mode))


class LauncherRange(unittest.TestCase):
    """3. Breakage runs on an omitted, unknown or screen-touching range."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        _write(
            self.box.root,
            "scripts/pricing_demo_rehearsal.py",
            "from workflow_studio_server.server import run\n",
        )
        _write(
            self.box.root,
            "packages/workflow-studio-server/src/workflow_studio_server/__init__.py",
            "",
        )
        _write(
            self.box.root,
            "packages/workflow-studio-server/src/workflow_studio_server/server.py",
            "from . import helpers\n",
        )
        _write(
            self.box.root,
            "packages/workflow-studio-server/src/workflow_studio_server/helpers.py",
            "X = 1\n",
        )
        _write(self.box.root, "studio-ui/src/view.ts", "export const a = 1;\n")
        self.box.accepted = self.box.commit("Accepted")

    def gate_args(self) -> list[str]:
        run = next(c for c in self.box.docker("run") if "--name" in c)
        return run[run.index("gate") + 1 :]

    def test_an_omitted_range_runs_breakage(self) -> None:
        result = _linux(self.box)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--breakage", self.gate_args())

    def test_an_unknown_range_runs_breakage(self) -> None:
        result = _linux(self.box, "--breakage-since", "unknown")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--breakage", self.gate_args())

    def test_a_documentation_only_range_stays_fast(self) -> None:
        _write(self.box.root, "docs/readme.md", "# Changed\n")
        self.box.commit("Docs")
        result = _linux(self.box, "--breakage-since", self.box.accepted)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertNotIn("--breakage", self.gate_args())

    def test_a_screen_changed_and_reverted_within_the_range_runs_breakage(self) -> None:
        _write(self.box.root, "studio-ui/src/view.ts", "export const a = 2;\n")
        self.box.commit("Change a screen")
        _write(self.box.root, "studio-ui/src/view.ts", "export const a = 1;\n")
        self.box.commit("Revert it")
        result = _linux(self.box, "--breakage-since", self.box.accepted)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--breakage", self.gate_args())

    def test_an_import_and_its_dependency_removed_runs_breakage(self) -> None:
        _write(
            self.box.root,
            "packages/workflow-studio-server/src/workflow_studio_server/server.py",
            "X = 2\n",
        )
        (
            self.box.root / "packages/workflow-studio-server/src/workflow_studio_server/helpers.py"
        ).unlink()
        self.box.commit("Drop a dependency")
        result = _linux(self.box, "--breakage-since", self.box.accepted)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertIn("--breakage", self.gate_args())

    def test_an_unreadable_range_stops_the_launcher(self) -> None:
        result = _linux(self.box, "--breakage-since", "0" * 40)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("run"), [])


class LauncherHistory(unittest.TestCase):
    """4. Accepted history is a verified successful run, or the pinned bootstrap."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.box.accepted = self.box.commit("Accepted")

    def test_a_record_for_another_branch_is_refused(self) -> None:
        record = self.box.record(self.box.accepted, branch="refs/heads/topic")
        result = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(record),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("run"), [])

    def test_a_record_that_is_not_an_ancestor_is_refused(self) -> None:
        _git(self.box.root, "checkout", "-q", "-b", "side", "HEAD~1")
        side = self.box.commit("Side")
        _git(self.box.root, "checkout", "-q", "main")
        result = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(self.box.record(side)),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("run"), [])

    def test_without_a_record_the_missing_bootstrap_is_refused(self) -> None:
        result = self.box.run("bash", "scripts/gate_linux.sh", "--out", ".demo-tmp/run")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("accepted history", result.stdout + result.stderr)
        self.assertEqual(self.box.docker("run"), [])

    def baseline(self, count: int) -> None:
        rows = [{"file": "a.py", "rule": "E402", "count": count}]
        _write(
            self.box.root,
            "scripts/gate_baseline.json",
            json.dumps({"ruff-lint": rows, "ruff-format": [], "mypy": []}),
        )

    def test_a_regrowth_after_an_in_flight_shrink_stops_the_run(self) -> None:
        self.baseline(2)
        accepted = self.box.commit("Accepted at two")
        self.baseline(1)
        self.box.commit("Shrunk to one; its own run has not finished")
        self.baseline(2)
        self.box.commit("A newer candidate that regrows")
        result = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(self.box.record(accepted)),
            "--breakage-since",
            accepted,
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("grew from 1 to 2", result.stdout)
        self.assertIn("kept findings grew along history", result.stderr)
        self.assertEqual(self.box.docker("run"), [])

    def labelled(self, count: int) -> None:
        rows = [{"file": "label-zq9-secretish.py", "rule": "ZQ901", "count": count}]
        _write(
            self.box.root,
            "scripts/gate_baseline.json",
            json.dumps({"ruff-lint": rows, "ruff-format": [], "mypy": []}),
        )

    def launch(self, accepted: str) -> subprocess.CompletedProcess[str]:
        return self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(self.box.record(accepted)),
            "--breakage-since",
            accepted,
        )

    def test_the_history_check_names_no_file_or_rule(self) -> None:
        self.labelled(1)
        accepted = self.box.commit("Accepted")
        self.labelled(2)
        self.box.commit("Regrown")
        result = self.launch(accepted)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("a kept finding grew from 1 to 2", result.stdout)
        for label in ("label-zq9", "ZQ901", "zq9"):
            self.assertNotIn(label, result.stdout + result.stderr)

    def test_a_malformed_baseline_between_is_refused_without_its_text(self) -> None:
        self.labelled(1)
        accepted = self.box.commit("Accepted")
        _write(self.box.root, "scripts/gate_baseline.json", '{"ruff-lint": [{"file": "zq9-raw')
        self.box.commit("A malformed baseline")
        self.labelled(1)
        self.box.commit("Repaired")
        result = self.launch(accepted)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("could not be read", result.stdout)
        self.assertNotIn("zq9", result.stdout + result.stderr)

    def test_the_history_check_runs_only_after_the_source_checks_pass(self) -> None:
        self.labelled(1)
        accepted = self.box.commit("Accepted")
        self.labelled(2)
        _write(self.box.root, "config/credentials.json", "{}\n")
        self.box.commit("Regrown, with a credential name")
        result = self.launch(accepted)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("credential file name", result.stdout)
        self.assertNotIn("kept finding grew", result.stdout)

    def test_a_steady_shrink_along_history_passes(self) -> None:
        self.baseline(2)
        accepted = self.box.commit("Accepted at two")
        self.baseline(1)
        self.box.commit("Shrunk to one")
        result = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(self.box.record(accepted)),
            "--breakage-since",
            accepted,
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_a_reported_commit_missing_here_is_unverifiable(self) -> None:
        record = self.box.base / "accepted.json"
        record.write_text(
            json.dumps(
                {
                    "repository": "studio",
                    "branch": "refs/heads/main",
                    "pipeline": "gate",
                    "result": "succeeded",
                    "commits": [self.box.accepted, "e" * 40],
                }
            )
        )
        result = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(record),
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("cannot be verified here", result.stderr)
        self.assertNotIn("no accepted history could be proved", result.stderr)
        self.assertEqual(self.box.docker("run"), [])

    def test_no_free_choice_of_accepted_history_remains(self) -> None:
        result = self.box.run(
            "bash", "scripts/gate_linux.sh", "--out", ".demo-tmp/run", "--trusted-ref", "HEAD"
        )
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(self.box.docker("run"), [])


class AcceptedLookup(unittest.TestCase):
    """4. The pipeline asks the service for its last successful protected build itself."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        self.support = str(self.box.root / "scripts/gate_support.py")

    def answer(self, builds: object) -> str:
        path = self.box.base / "builds.json"
        path.write_text(json.dumps(builds))
        return path.as_uri()

    def fetch(self, api: str, out: Path) -> subprocess.CompletedProcess[str]:
        return self.box.run(
            sys.executable,
            self.support,
            "fetch-accepted",
            "--api",
            api,
            "--definition",
            "7",
            "--repository",
            "studio",
            "--branch",
            "refs/heads/main",
            "--pipeline",
            "gate",
            "--out",
            str(out),
        )

    def build(self, commit: str) -> dict[str, object]:
        return {
            "sourceVersion": commit,
            "sourceBranch": "refs/heads/main",
            "result": "succeeded",
            "repository": {"name": "studio"},
            "definition": {"name": "gate"},
        }

    def test_a_verified_empty_history_leads_to_the_pinned_bootstrap(self) -> None:
        out = self.box.base / "accepted.json"
        result = self.fetch(self.answer({"count": 0, "value": []}), out)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(out.read_text())["history"], "empty")

        launched = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(out),
            GATE_REQUIRE_RECORD="1",
        )
        self.assertNotEqual(launched.returncode, 0)
        self.assertIn("pinned bootstrap", launched.stdout + launched.stderr)
        self.assertEqual(self.box.docker("run"), [])

    def test_an_unavailable_lookup_writes_nothing_and_stops_the_pipeline_run(self) -> None:
        for api in (self.box.base.joinpath("absent.json").as_uri(), self.answer({"value": "?"})):
            with self.subTest(api=api):
                out = self.box.base / "accepted.json"
                out.unlink(missing_ok=True)
                result = self.fetch(api, out)
                self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
                self.assertIn("lookup is unavailable", result.stdout)
                self.assertFalse(out.exists())
        launched = self.box.run(
            "bash", "scripts/gate_linux.sh", "--out", ".demo-tmp/run", GATE_REQUIRE_RECORD="1"
        )
        self.assertNotEqual(launched.returncode, 0)
        self.assertIn("record of the last successful run is required", launched.stderr)
        self.assertEqual(self.box.docker("run"), [])

    def test_a_file_already_in_place_is_not_taken_as_the_answer(self) -> None:
        out = self.box.base / "accepted.json"
        out.write_text(json.dumps({"history": "empty"}))
        result = self.fetch(self.answer({"count": 0, "value": []}), out)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already exists", result.stdout)

    def test_two_successive_accepted_histories_hold_the_shrink(self) -> None:
        def baseline(count: int) -> None:
            rows = [{"file": "a.py", "rule": "E402", "count": count}] if count else []
            _write(
                self.box.root,
                "scripts/gate_baseline.json",
                json.dumps({"ruff-lint": rows, "ruff-format": [], "mypy": []}),
            )

        baseline(2)
        first = self.box.commit("First accepted, at two")
        baseline(1)
        second = self.box.commit("Second accepted, shrunk to one")
        baseline(2)
        self.box.commit("A candidate that regrows")

        out = self.box.base / "accepted.json"
        api = self.answer({"count": 1, "value": [self.build(second)]})
        self.assertEqual(self.fetch(api, out).returncode, 0)
        chosen = self.box.run(
            sys.executable,
            self.support,
            "accepted",
            "--head",
            "HEAD",
            "--record",
            str(out),
            "--repository",
            "studio",
            "--branch",
            "refs/heads/main",
            "--pipeline",
            "gate",
        )
        self.assertEqual(chosen.stdout.split(), [second, "record"])

        trusted = self.box.base / "trusted"
        trusted.mkdir()
        archive = subprocess.run(
            ["git", "-C", str(self.box.root), "archive", second], check=True, capture_output=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", str(trusted)], input=archive, check=True)
        regrown = self.box.run(
            sys.executable,
            self.support,
            "baseline-trust",
            "--trusted",
            str(trusted),
            "--candidate",
            str(self.box.root / "scripts/gate_baseline.json"),
        )
        self.assertEqual(regrown.returncode, 1)
        self.assertIn("is 2 against 1 in accepted history", regrown.stdout)
        self.assertNotEqual(first, second)

    def pages(self, *pages: list[dict[str, object]]) -> str:
        """Pages of successful builds, newest finish first, linked by continuation tokens."""
        first = self.box.base / "builds.json"
        for index, builds in enumerate(pages):
            body: dict[str, object] = {"count": len(builds), "value": builds}
            if index + 1 < len(pages):
                body["continuationToken"] = f"p{index + 2}"
            name = first if index == 0 else Path(f"{first}.p{index + 1}")
            name.write_text(json.dumps(body))
        return first.as_uri()

    def test_an_older_build_finishing_later_cannot_restore_a_shrunk_baseline(self) -> None:
        def baseline(count: int) -> None:
            rows = [{"file": "a.py", "rule": "E402", "count": count}]
            _write(
                self.box.root,
                "scripts/gate_baseline.json",
                json.dumps({"ruff-lint": rows, "ruff-format": [], "mypy": []}),
            )

        baseline(2)
        older = self.box.commit("Older, at two")
        baseline(1)
        newer = self.box.commit("Newer, shrunk to one")
        baseline(2)
        self.box.commit("A candidate that regrows")

        # The older build finished last, so it heads the service's list; pages are two.
        api = self.pages([self.build(older)], [self.build(newer)])
        out = self.box.base / "accepted.json"
        fetched = self.fetch(api, out)
        self.assertEqual(fetched.returncode, 0, fetched.stdout + fetched.stderr)

        launched = self.box.run(
            "bash",
            "scripts/gate_linux.sh",
            "--out",
            ".demo-tmp/run",
            "--accepted-record",
            str(out),
            "--breakage-since",
            newer,
            GATE_REQUIRE_RECORD="1",
        )
        self.assertIn(f"Accepted history: {newer} (record)", launched.stdout)
        # The candidate regrows past the newer shrink, so the history check stops it too.
        self.assertNotEqual(launched.returncode, 0)
        self.assertIn("grew from 1 to 2", launched.stdout)

        trusted = self.box.base / "trusted"
        trusted.mkdir()
        archive = subprocess.run(
            ["git", "-C", str(self.box.root), "archive", newer], check=True, capture_output=True
        ).stdout
        subprocess.run(["tar", "-x", "-C", str(trusted)], input=archive, check=True)
        regrown = self.box.run(
            sys.executable,
            self.support,
            "baseline-trust",
            "--trusted",
            str(trusted),
            "--candidate",
            str(self.box.root / "scripts/gate_baseline.json"),
        )
        self.assertEqual(regrown.returncode, 1)
        self.assertIn("is 2 against 1 in accepted history", regrown.stdout)

    def test_a_missing_later_page_is_an_unavailable_lookup(self) -> None:
        api = self.pages([self.build("a" * 40)], [self.build("b" * 40)])
        Path(f"{self.box.base / 'builds.json'}.p2").unlink()
        out = self.box.base / "accepted.json"
        result = self.fetch(api, out)
        self.assertEqual(result.returncode, 2)
        self.assertIn("lookup is unavailable", result.stdout)
        self.assertFalse(out.exists())

    def test_every_page_empty_is_a_verified_empty_history(self) -> None:
        out = self.box.base / "accepted.json"
        result = self.fetch(self.pages([], []), out)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(json.loads(out.read_text())["history"], "empty")

    def test_the_pipeline_fetches_the_record_itself_and_requires_it(self) -> None:
        text = (ROOT / "azure-pipelines.yml").read_text()
        self.assertIn("gate_support.py fetch-accepted", text)
        self.assertIn("SYSTEM_ACCESSTOKEN: $(System.AccessToken)", text)
        self.assertIn("GATE_REQUIRE_RECORD: '1'", text)
        self.assertIn('rm -f "$record"', text)


class DirectGate(unittest.TestCase):
    """1 and 2. Run in place, the gate stops at a failed scan and shows nothing uncleared."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        tools = {
            "uv": (
                "#!/bin/sh\n"
                'echo "uv $*" >> "$FAKE_TOOLS"\n'
                'if [ "$1" = sync ]; then mkdir -p .venv/bin; '
                f"ln -sf {sys.executable} .venv/bin/python; fi\n"
                'if [ "$1" = --version ]; then echo "uv 0.11.16"; fi\n'
            ),
            "node": '#!/bin/sh\necho "$0 $*" >> "$FAKE_TOOLS"\nif [ "$1" = -p ]; then echo 24; else echo v24.0.0; fi\n',
            "npm": '#!/bin/sh\necho "npm $*" >> "$FAKE_TOOLS"\n',
            "chromium": "#!/bin/sh\necho Chromium 1\n",
            "gitleaks": (
                "#!/bin/sh\n"
                'if [ "$1" = version ]; then echo 8.30.1; exit 0; fi\n'
                'echo "gitleaks $*" >> "$FAKE_TOOLS"\n'
                'exit "${FAKE_GITLEAKS:-0}"\n'
            ),
        }
        for name, text in tools.items():
            (self.box.bin / name).write_text(text)
            (self.box.bin / name).chmod(0o755)
        self.tools = self.box.base / "tools.log"
        self.box.commit("Tools")

    def gate(self, **env: str) -> subprocess.CompletedProcess[str]:
        return self.box.run(
            "bash",
            "scripts/gate.sh",
            "--out",
            ".demo-tmp/direct",
            "--trusted",
            str(self.box.root),
            FAKE_TOOLS=str(self.tools),
            STUDIO_BROWSER_EXECUTABLE=str(self.box.bin / "chromium"),
            **env,
        )

    def tool_calls(self) -> str:
        return self.tools.read_text() if self.tools.exists() else ""

    def test_the_source_is_checked_before_anything_is_synced_or_staged(self) -> None:
        _write(self.box.root, "docs/copied.md", f"Subscription {GUID}\n")
        self.box.commit("Copy a value")
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("uv sync", self.tool_calls())
        self.assertFalse((self.box.root / ".venv").exists())
        self.assertNotIn("-- sync", result.stdout)

    def test_a_failed_dependency_check_stops_all_dependent_work(self) -> None:
        result = self.gate(FAKE_DEPENDENCY="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("-- dependency-check", result.stdout)
        self.assertNotIn("-- secret-scan", result.stdout)
        self.assertNotIn("gitleaks dir", self.tool_calls())
        self.assertNotIn("npm ci", self.tool_calls())

    def test_rejected_evidence_in_the_output_is_removed_and_the_rest_kept(self) -> None:
        result = self.gate(FAKE_DEPENDENCY="1", FAKE_EVIDENCE=GUID)
        self.assertNotEqual(result.returncode, 0)
        out = self.box.root / ".demo-tmp/direct"
        names = sorted(p.relative_to(out).as_posix() for p in out.rglob("*"))
        self.assertFalse([name for name in names if GUID in name])
        self.assertNotIn("content.log", names)
        self.assertIn("keep.log", names)
        self.assertIn("nested", names)
        self.assertNotIn(GUID, result.stdout + result.stderr)
        self.assertIn("withheld", result.stdout)

    def test_a_link_whose_written_target_holds_a_value_stops_the_direct_gate(self) -> None:
        os.symlink(f"./{GUID}/../readme.md", self.box.root / "docs/pointer.md")
        self.box.commit("A link whose written target holds a value")
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("-- sync", result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)
        self.assertIn(
            "docs/ (a link target)",
            (self.box.root / ".demo-tmp/direct/environment-values.log").read_text(),
        )

    def test_under_the_launcher_the_console_is_left_for_the_launcher_to_clear(self) -> None:
        # The wrapper mode: the launcher holds this console in quarantine and clears it.
        fake = self.box.bin / "gitleaks"
        fake.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = version ]; then echo 8.30.1; exit 0; fi\n'
            "echo 'found near fabrikamacr'\nexit 1\n"
        )
        result = self.gate(GATE_QUARANTINED="1", GATE_VALUES_CHECKED="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("The end of secret-scan.log:", result.stdout)
        self.assertIn("Gate summary", result.stdout)

    def test_a_failed_secret_scan_stops_all_dependent_work(self) -> None:
        result = self.gate(FAKE_GITLEAKS="1")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("secret-scan", result.stdout)
        self.assertNotIn("npm ci", self.tool_calls())
        self.assertNotIn("-- npm-ci", result.stdout)

    def test_a_failed_value_check_stops_before_the_secret_scan(self) -> None:
        _write(self.box.root, "docs/copied.md", f"Subscription {GUID}\n")
        self.box.commit("Copy a value")
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("gitleaks dir", self.tool_calls())
        self.assertNotIn("-- npm-ci", result.stdout)
        self.assertNotIn(GUID, result.stdout + result.stderr)

    def test_a_log_holding_a_value_is_withheld_and_the_summary_too(self) -> None:
        fake = self.box.bin / "gitleaks"
        fake.write_text(
            "#!/bin/sh\n"
            'if [ "$1" = version ]; then echo 8.30.1; exit 0; fi\n'
            "echo 'found near fabrikamacr'\nexit 1\n"
        )
        result = self.gate()
        self.assertNotEqual(result.returncode, 0)
        self.assertNotIn("fabrikamacr", result.stdout + result.stderr)
        self.assertIn("withheld", result.stdout)
        self.assertNotIn("Gate summary", result.stdout)


class ImageCheck(unittest.TestCase):
    """6. Every container is named, removed and proved gone; probes are bounded."""

    def setUp(self) -> None:
        self.box = Sandbox(self)
        image = self.box.base / "image"
        dist = image / "dist"
        _write(
            dist,
            "index.html",
            '<script src="/assets/index-a1.js"></script><link href="/assets/index-b2.css">',
        )
        _write(dist, "assets/index-a1.js", "1;")
        _write(dist, "assets/index-b2.css", "body{}")
        for name, text in {
            "index.html": '<link href="reference.css"><script src="reference.js"></script>',
            "reference.css": "a{}",
            "reference.js": "1;",
            "openapi.json": json.dumps({"openapi": "3.1.0", "paths": {}}),
            "audit.json": "{}",
        }.items():
            _write(dist, f"api-docs/{name}", text)
        _write(
            self.box.root,
            "packages/workflow-studio-sdk/src/workflow_studio_sdk/__init__.py",
            "V = 1\n",
        )
        _write(image, "sdk/__init__.py", "V = 1\n")
        _write(self.box.root, "Dockerfile", "FROM scratch\n")
        self.box.commit("Image sources")
        self.box.env["FAKE_IMAGE"] = str(image)

    def check(self, mode: str = "") -> subprocess.CompletedProcess[str]:
        return self.box.run(
            "bash",
            "scripts/gate_image_check.sh",
            "--port",
            "8789",
            "--out",
            ".demo-tmp/image",
            FAKE_DOCKER=mode,
        )

    def test_a_good_image_passes_with_only_named_containers(self) -> None:
        result = self.check()
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        for call in self.box.docker("run") + self.box.docker("create"):
            self.assertIn("--name", call)
        self.assertEqual([c for c in self.box.calls() if c[0] == "run" and "--entrypoint" in c], [])
        self.assertTrue(any(c[0] == "exec" for c in self.box.calls()))
        curls = [c for c in self.box.calls() if c[0] == "curl"]
        self.assertTrue(curls)
        for call in curls:
            self.assertIn("--max-time", call)
        self.assertTrue((self.box.root / ".demo-tmp/image/gate-certified.json").is_file())

    def test_a_slow_start_is_retried_until_it_answers(self) -> None:
        result = self.box.run(
            "bash",
            "scripts/gate_image_check.sh",
            "--port",
            "8789",
            "--out",
            ".demo-tmp/image",
            FAKE_CURL="refuse-twice",
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual((self.box.state / "curl-health").read_text(), "3")

    def test_an_incomplete_answer_is_not_a_pass(self) -> None:
        for mode, failure in (("partial", "health"), ("anon-partial", "anonymous")):
            with self.subTest(mode=mode):
                shutil.rmtree(self.box.root / ".demo-tmp", ignore_errors=True)
                (self.box.state / "curl-health").unlink(missing_ok=True)
                result = self.box.run(
                    "bash",
                    "scripts/gate_image_check.sh",
                    "--port",
                    "8789",
                    "--out",
                    ".demo-tmp/image",
                    FAKE_CURL=mode,
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(failure, result.stdout)

    def test_a_failed_search_fails_the_check(self) -> None:
        result = self.check("search-fails")
        self.assertNotEqual(result.returncode, 0)
        self.assertTrue(any(c[0] == "exec" and "find" in " ".join(c) for c in self.box.calls()))
        self.assertIn("could not run", result.stdout)

    def test_cleanup_that_cannot_be_verified_fails_and_publishes_nothing(self) -> None:
        for mode in ("ps-fails", "rm-fails,stuck"):
            with self.subTest(mode=mode):
                shutil.rmtree(self.box.root / ".demo-tmp", ignore_errors=True)
                result = self.check(mode)
                self.assertNotEqual(result.returncode, 0)
                self.assertFalse((self.box.root / ".demo-tmp/image").exists())

    def test_only_its_own_containers_are_removed(self) -> None:
        self.check()
        for call in self.box.docker("rm"):
            for name in call[2:]:
                self.assertTrue(name.startswith("studio-image-check-"), name)


class PipelinePublication(unittest.TestCase):
    """2. The pipeline publishes a folder only when it is certified."""

    def setUp(self) -> None:
        self.box = Sandbox(self)

    def publishable(self, folder: Path) -> subprocess.CompletedProcess[str]:
        return self.box.run("bash", "scripts/gate_publishable.sh", "gateCertified", str(folder))

    def test_certified_output_sets_the_variable_and_nothing_else_does(self) -> None:
        quarantine = self.box.base / "q"
        _write(quarantine, "console.log", "synthetic\n")
        _write(quarantine, "gate-exit", "0\n")
        subprocess.run(
            [
                sys.executable,
                str(self.box.root / "scripts/gate_support.py"),
                "receipt",
                "--directory",
                str(quarantine),
            ],
            check=True,
        )
        out = self.box.base / "out"
        subprocess.run(
            [
                sys.executable,
                str(self.box.root / "scripts/gate_support.py"),
                "publish-cleared",
                "--quarantine",
                str(quarantine),
                "--out",
                str(out),
                "--root",
                str(self.box.root),
                "--expect-exit",
                "0",
            ],
            check=True,
            capture_output=True,
        )
        certified = self.publishable(out)
        self.assertIn("##vso[task.setvariable variable=gateCertified]true", certified.stdout)

        _write(out, "console.log", "changed\n")
        self.assertIn("gateCertified]false", self.publishable(out).stdout)
        self.assertIn("gateCertified]false", self.publishable(self.box.base / "absent").stdout)

    def test_the_pipeline_publishes_only_behind_the_variable(self) -> None:
        text = (ROOT / "azure-pipelines.yml").read_text()
        publishes = text.count("PublishPipelineArtifact@1")
        self.assertEqual(text.count("scripts/gate_publishable.sh"), publishes)
        self.assertEqual(text.count("eq(variables['gateCertified'], 'true')"), 1)
        self.assertEqual(text.count("eq(variables['imageCertified'], 'true')"), 1)


if __name__ == "__main__":
    unittest.main()
