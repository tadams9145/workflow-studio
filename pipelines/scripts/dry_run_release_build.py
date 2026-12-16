#!/usr/bin/env python3
"""Dry run of the promotable-image path with synthetic artifacts and stand-ins (PC-13, PC-16).

Run by hand, from anywhere:  python3 pipelines/scripts/dry_run_release_build.py [--checker-commit SHA]
It is not a pytest test, because the suite's guard forbids child processes.

With --checker-commit, the scripts that 7H's checker needs (check_production_image.py and the
two it imports) are read from that commit with `git show`, which only reads, and one more check
is made: the REAL checker, behind the stand-in docker that holds no real image, must refuse,
and the build script must then leave no qualified marker. That is a negative proof only. It
shows the pipeline's wiring fails closed on the real checker's own exit status; it does not show
that the real checker accepts a real image.

What it does: builds a synthetic repository in a temporary folder, copies in the REAL
build_release_image.sh, push_release_image.sh and pipeline_support.py, and puts stand-ins for
the three things it cannot have: `docker`, 7H's `scripts/check_production_image.py`, and a
Dockerfile. The stand-in `docker` is a small Python program that writes a synthetic image id,
pretends to tag and push, and records every call it receives. Then it runs the scripts the way
the pipeline does, in the happy order and in the ways that must stop, and compares what the
stand-ins were asked with what the contract says.

Section Q does the same for the mock source's own slot: build_mock_source_image.sh with a stand-in
for the mock's Dockerfile and a stand-in for its checker (which is 9A's and the integrator's and is
not in the repository), the push script, the bindings of both images, and the eligible-images step
that leaves the mock out of production.

No registry, no network, no Azure, no signer and no secret is used; nothing outside the
temporary folder is written, and it is removed at the end.

NOT PROVED by this run (it needs a hosted agent, the real Docker and 7H's real files):
  - that the real Dockerfile has a `production` target and that the real checker accepts the id;
  - what the agents' Docker reports for an image's `.Id` and `.RepoDigests`;
  - that `trivy`, `cosign sign` and `cosign copy` behave as the YAML assumes;
  - anything about the YAML itself: no stage, step or variable of it is executed here.
  - the mock source's real image, its real checker, or the recipe's offline build against real wheels.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
COMMIT = "a" * 40

DOCKER_STAND_IN = r'''#!/usr/bin/env python3
"""Stand-in `docker`. Records calls; answers from files in $STAND_IN_STATE."""
import hashlib, json, os, sys
from pathlib import Path

state = Path(os.environ["STAND_IN_STATE"])
args = sys.argv[1:]
with (state / "calls.log").open("a") as log:
    log.write(json.dumps(args) + "\n")
mode = json.loads((state / "mode.json").read_text())

def sha(text): return "sha256:" + hashlib.sha256(text.encode()).hexdigest()

if args[:1] == ["build"]:
    iid = Path(args[args.index("--iidfile") + 1])
    dockerfile = Path(args[args.index("-f") + 1])
    target = args[args.index("--target") + 1]
    if f"AS {target}" not in dockerfile.read_text():
        print(f"ERROR: target stage {target} could not be found", file=sys.stderr)
        sys.exit(1)
    iid.write_text(mode.get("write_id") or sha("image:" + dockerfile.read_text()))
elif args[:1] == ["tag"]:
    known = json.loads((state / "tags.json").read_text()) if (state / "tags.json").exists() else {}
    known[args[2]] = args[1]
    (state / "tags.json").write_text(json.dumps(known))
elif args[:2] == ["image", "inspect"]:
    fmt, ref = args[3], args[4]
    if fmt == "{{.Os}}/{{.Architecture}}":
        # What the image was built for: its own, whatever the release target is.
        print(mode.get("platform", "linux/amd64") if ref.startswith("sha256:") else mode.get("tag_platform", mode.get("platform", "linux/amd64")))
        sys.exit(0)
    tags = json.loads((state / "tags.json").read_text())
    image_id = mode.get("retarget") or tags[ref]
    if fmt == "{{.Id}}":
        print(image_id)
    else:
        repo = ref.rsplit(":", 1)[0]
        if not (state / "pushed").exists():
            sys.exit(0)
        print(f"{repo}@" + sha("manifest:" + tags[ref]))
        if mode.get("other_repository"):
            print("other.example.invalid/elsewhere@" + sha("elsewhere"))
        if mode.get("second_digest"):
            print(f"{repo}@" + sha("second:" + tags[ref]))
elif args[:1] == ["push"]:
    (state / "pushed").write_text("1")
else:
    print("stand-in docker: unexpected call", file=sys.stderr)
    sys.exit(2)
'''

CHECKER_STAND_IN = r'''#!/usr/bin/env python3
"""Stand-in for 7H's scripts/check_production_image.py: the agreed interface and nothing else."""
import json, os, re, sys
from pathlib import Path

state = Path(os.environ["STAND_IN_STATE"])
with (state / "checker.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if len(sys.argv) != 3 or sys.argv[1] != "--image-id" or not re.fullmatch(r"sha256:[0-9a-f]{64}", sys.argv[2]):
    print("usage: check_production_image.py --image-id sha256:<64 hex>", file=sys.stderr)
    sys.exit(2)
if json.loads((state / "mode.json").read_text()).get("checker_fails"):
    print("not a production image", file=sys.stderr)
    sys.exit(1)
'''

MOCK_CHECKER_STAND_IN = r'''#!/usr/bin/env python3
"""Stand-in for the mock source's checker, which is 9A's and the integrator's: the interface this
pipeline calls, `--image-id <id>`, exit 0 only when the image is qualified. Nothing else."""
import json, os, re, sys
from pathlib import Path

state = Path(os.environ["STAND_IN_STATE"])
with (state / "mock-checker.log").open("a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\n")
if len(sys.argv) != 3 or sys.argv[1] != "--image-id" or not re.fullmatch(r"sha256:[0-9a-f]{64}", sys.argv[2]):
    sys.exit(2)
if json.loads((state / "mode.json").read_text()).get("mock_checker_fails"):
    sys.exit(1)
'''

MOCK_DOCKERFILE = "FROM scratch AS mock_source_wheels\nFROM scratch AS dependencies\nFROM scratch AS mock-source\n"
PRODUCTION_DOCKERFILE = "FROM scratch AS ui\nFROM scratch AS runtime\nFROM runtime AS production\n"
DEFAULT_ONLY_DOCKERFILE = "FROM scratch AS ui\nFROM scratch AS runtime\n"


class Run:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="dry-run-release-"))
        self.repo = self.root / "repo"
        self.state = self.root / "state"
        self.bin = self.root / "bin"
        self.ids = self.root / "ids"
        for folder in (
            self.repo / "pipelines" / "scripts",
            self.repo / "scripts",
            self.state,
            self.bin,
        ):
            folder.mkdir(parents=True)
        for name in ("build_release_image.sh", "push_release_image.sh", "pipeline_support.py"):
            shutil.copy(HERE / name, self.repo / "pipelines" / "scripts" / name)
        shutil.copy(
            HERE.parent / "base-image-pins.json", self.repo / "pipelines" / "base-image-pins.json"
        )
        (self.repo / "scripts" / "check_production_image.py").write_text(CHECKER_STAND_IN)
        (self.bin / "docker").write_text(DOCKER_STAND_IN)
        (self.bin / "docker").chmod(0o755)
        (self.repo / "Dockerfile").write_text(PRODUCTION_DOCKERFILE)
        shutil.copy(
            HERE / "build_mock_source_image.sh",
            self.repo / "pipelines" / "scripts" / "build_mock_source_image.sh",
        )
        (self.repo / "Dockerfile.mock-source").write_text(MOCK_DOCKERFILE)
        self.mode()

    def mode(self, **values: object) -> None:
        (self.state / "mode.json").write_text(json.dumps(values))
        for stale in ("pushed", "tags.json"):
            (self.state / stale).unlink(missing_ok=True)

    def sh(self, *command: str) -> subprocess.CompletedProcess[str]:
        environment = dict(
            os.environ,
            PATH=f"{self.bin}{os.pathsep}{os.environ['PATH']}",
            STAND_IN_STATE=str(self.state),
        )
        environment.pop("STUDIO_STORE_MAC_KEY", None)
        return subprocess.run(
            command,
            cwd=self.repo,
            env=environment,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    def build(self, target: str = "linux/amd64", *extra: str) -> subprocess.CompletedProcess[str]:
        return self.sh(
            "bash",
            "pipelines/scripts/build_release_image.sh",
            "--name",
            "studio",
            "--dockerfile",
            "Dockerfile",
            "--context",
            ".",
            "--ids-dir",
            str(self.ids),
            "--platform",
            target,
            *extra,
        )

    def with_mock_checker(self, present: bool = True) -> None:
        path = self.repo / "scripts" / "check_mock_source_image.py"
        if present:
            path.write_text(MOCK_CHECKER_STAND_IN)
        else:
            path.unlink(missing_ok=True)

    def build_mock(
        self, target: str = "linux/amd64", *extra: str
    ) -> subprocess.CompletedProcess[str]:
        return self.sh(
            "bash",
            "pipelines/scripts/build_mock_source_image.sh",
            "--ids-dir",
            str(self.ids),
            "--platform",
            target,
            *extra,
        )

    def push_mock(self, target: str = "linux/amd64") -> subprocess.CompletedProcess[str]:
        return self.sh(
            "bash",
            "pipelines/scripts/push_release_image.sh",
            "--name",
            "mockSource",
            "--repository",
            "workflow-studio-mock-source",
            "--registry-server",
            "registry.example.invalid",
            "--build-id",
            "42",
            "--ids-dir",
            str(self.ids),
            "--bindings",
            str(self.root / "bindings.json"),
            "--commit",
            COMMIT,
            "--platform",
            target,
        )

    def docker_builds(self) -> list[list[str]]:
        return [c for c in self.calls() if c[:1] == ["build"]]

    def make_cache(self, name: str = "cache", wheels: bool = True, npm: bool = True) -> Path:
        # Resolved, because a temporary folder may itself sit behind a link on some systems.
        path = (self.root / name).resolve()
        path.mkdir(exist_ok=True)
        if wheels:
            (path / "wheels").mkdir(exist_ok=True)
        if npm:
            (path / "npm" / "_cacache").mkdir(parents=True, exist_ok=True)
        return path

    def push(self, target: str = "linux/amd64") -> subprocess.CompletedProcess[str]:
        return self.sh(
            "bash",
            "pipelines/scripts/push_release_image.sh",
            "--name",
            "studio",
            "--repository",
            "studio",
            "--registry-server",
            "registry.example.invalid",
            "--build-id",
            "42",
            "--ids-dir",
            str(self.ids),
            "--bindings",
            str(self.root / "bindings.json"),
            "--commit",
            COMMIT,
            "--platform",
            target,
        )

    def gate(self, target: str = "linux/amd64") -> subprocess.CompletedProcess[str]:
        return self.sh(
            "python3",
            "pipelines/scripts/pipeline_support.py",
            "check-bindings",
            "--bindings",
            str(self.root / "bindings.json"),
            "--images",
            str(self.root / "images.json"),
            "--commit-file",
            str(self.root / "commit.txt"),
            "--platform",
            target,
        )

    def calls(self, log: str = "calls.log") -> list[list[str]]:
        path = self.state / log
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def reset(self, **values: object) -> None:
        self.mode(**values)
        for log in ("calls.log", "checker.log", "mock-checker.log"):
            (self.state / log).unlink(missing_ok=True)
        (self.root / "bindings.json").unlink(missing_ok=True)
        shutil.rmtree(self.ids, ignore_errors=True)


results: list[tuple[bool, str]] = []


def check(ok: bool, what: str) -> None:
    results.append((ok, what))
    print(("ok   " if ok else "FAIL ") + what)


def real_checker_files(commit: str) -> dict[str, str]:
    """The three files of 7H's checker, read from the named commit and written nowhere."""
    files = {}
    for name in ("check_production_image.py", "gate_support.py", "prepare_hosted_dependencies.py"):
        shown = subprocess.run(
            ["git", "-C", str(REPO), "show", f"{commit}:scripts/{name}"],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        if shown.returncode != 0:
            raise SystemExit(f"cannot read scripts/{name} at the commit named by --checker-commit")
        files[name] = shown.stdout
    return files


def main() -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--checker-commit", help="read 7H's real checker from this commit, for a negative proof"
    )
    options = parser.parse_args()
    run = Run()
    try:
        print("== The real tree (information only)")
        dockerfile = (REPO / "Dockerfile").read_text()
        print(
            f"   Dockerfile has a `production` target here: {'yes' if 'AS production' in dockerfile else 'NO'}"
        )
        print(
            f"   scripts/check_production_image.py exists here: {'yes' if (REPO / 'scripts' / 'check_production_image.py').exists() else 'NO'}"
        )

        print("== A. The agreed path, with synthetic artifacts")
        run.reset()
        built = run.build()
        check(built.returncode == 0, "build and qualify succeed")
        builds = [c for c in run.calls() if c[:1] == ["build"]]
        check(len(builds) == 1, "exactly one docker build")
        check(
            builds[0][:5] == ["build", "--pull=false", "--target", "production", "--iidfile"]
            and builds[0][-3:] == ["-f", "Dockerfile", "."],
            "it is `build --pull=false --target production --iidfile <file> -f Dockerfile .`",
        )
        iid = (run.ids / "studio.iid").read_text()
        check(
            run.calls("checker.log") == [["--image-id", iid]],
            "the checker was called once, with --image-id and the local id, and nothing else",
        )
        check(
            (run.ids / "studio.qualified").read_text() == iid, "the qualified marker holds that id"
        )
        pushed = run.push()
        check(pushed.returncode == 0, "push and bind succeed")
        calls = run.calls()
        check(
            [c[:1] for c in calls if c[:1] in (["build"], ["push"])] == [["build"], ["push"]],
            "one build then one push, nothing rebuilt",
        )
        tag_call = next(c for c in calls if c[:1] == ["tag"])
        check(
            tag_call[1] == iid and tag_call[2] == "registry.example.invalid/studio:build-42",
            "the registry tag is made from the qualified local id",
        )
        binding = json.loads((run.root / "bindings.json").read_text())["images"]["studio"]
        reference = (run.ids / "studio.pushed").read_text().strip()
        check(
            reference.startswith("registry.example.invalid/studio@sha256:"),
            "the reference to sign is the registry manifest digest",
        )
        check(
            binding["imageId"] == iid and binding["reference"] == reference.split("/", 1)[1],
            "the binding holds the id and the digest reference",
        )
        check(
            iid.split(":")[1] != reference.split("@sha256:")[1],
            "the id and the digest are different values, as in a registry, and no step compares them",
        )
        (run.root / "images.json").write_text(json.dumps({"studio": binding["reference"]}))
        (run.root / "commit.txt").write_text(COMMIT + "\n")
        before = run.calls()
        gate = run.gate()
        check(gate.returncode == 0, "a later stage's bindings check passes on the promoted digest")
        check(
            binding["platform"] == "linux/amd64"
            and (run.ids / "studio.platform").read_text().strip() == "linux/amd64",
            "the binding carries the platform Docker reported for the image",
        )
        check(
            run.calls() == before and run.calls("checker.log") == [["--image-id", iid]],
            "promotion builds nothing and qualifies nothing again",
        )

        print("== B. A promoted digest that is not the bound one")
        (run.root / "images.json").write_text(json.dumps({"studio": "studio@sha256:" + "f" * 64}))
        gate = run.gate()
        check(
            gate.returncode == 1 and "f" * 64 not in gate.stdout + gate.stderr,
            "a deployment refuses it, and prints no digest",
        )
        (run.root / "commit.txt").write_text("b" * 40 + "\n")
        (run.root / "images.json").write_text(json.dumps({"studio": binding["reference"]}))
        gate = run.gate()
        check(gate.returncode == 1, "and so does a binding made for another commit")

        print("== B2. An image for another platform than the release target")
        run.reset(platform="linux/arm64")
        built = run.build("linux/amd64")
        check(
            built.returncode != 0 and "another platform" in built.stderr,
            "an arm64 build is refused for an amd64 release, with no cross-build",
        )
        check(
            run.calls("checker.log") == [] and not (run.ids / "studio.qualified").exists(),
            "the checker is not spent on it and no marker is written",
        )
        check(
            not any("--platform" in c for c in run.calls() if c[:1] == ["build"]),
            "the agreed build command was not given a platform",
        )
        check(run.push("linux/amd64").returncode != 0, "and it cannot be pushed")

        print("== B3. The same arm64 image, for a target that really is arm64")
        run.reset(platform="linux/arm64")
        check(
            run.build("linux/arm64").returncode == 0 and run.push("linux/arm64").returncode == 0,
            "builds, qualifies and binds",
        )
        bound = json.loads((run.root / "bindings.json").read_text())["images"]["studio"]
        (run.root / "images.json").write_text(json.dumps({"studio": bound["reference"]}))
        (run.root / "commit.txt").write_text(COMMIT + "\n")
        check(bound["platform"] == "linux/arm64", "its binding says arm64")
        check(run.gate("linux/arm64").returncode == 0, "an arm64 target accepts it")
        refused = run.gate("linux/amd64")
        check(
            refused.returncode == 1 and "arm64" not in refused.stdout + refused.stderr,
            "an amd64 target refuses it, and names no platform",
        )

        print("== C. The Dockerfile has no production target (today's real tree)")
        run.reset()
        (run.repo / "Dockerfile").write_text(DEFAULT_ONLY_DOCKERFILE)
        built = run.build()
        check(
            built.returncode != 0 and not (run.ids / "studio.qualified").exists(),
            "the build stops with Docker's message and no marker",
        )
        check(run.calls("checker.log") == [], "the checker is never reached")
        check(
            run.push().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push refuses and pushes nothing",
        )
        (run.repo / "Dockerfile").write_text(PRODUCTION_DOCKERFILE)

        print("== D. The checker rejects the image")
        run.reset(checker_fails=True)
        built = run.build()
        check(
            built.returncode != 0 and not (run.ids / "studio.qualified").exists(),
            "no marker is written",
        )
        check(
            run.push().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push refuses and pushes nothing",
        )

        print("== E. A stale marker from an earlier run never stands for this build")
        run.reset()
        run.build()
        run.mode(checker_fails=True)
        run.build()
        check(
            not (run.ids / "studio.qualified").exists(),
            "a failed rebuild leaves no qualified marker behind",
        )

        print("== F. An id that is not in its one form never reaches the checker")
        run.reset(write_id="studio:latest")
        built = run.build()
        check(
            built.returncode != 0 and run.calls("checker.log") == [], "refused before the checker"
        )

        print("== G. The tag is moved between the check and the push")
        run.reset()
        run.build()
        run.mode(retarget="sha256:" + "9" * 64)
        moved = run.push()
        check(
            moved.returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push stops: the tag no longer resolves to the qualified id",
        )

        print("== G2. The tagged image is not for the platform that was qualified")
        run.reset()
        run.build()
        run.mode(tag_platform="linux/arm64")
        other = run.push()
        check(
            other.returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push stops before pushing",
        )

        print("== H. The registry leaves two digests of the repository")
        run.reset(second_digest=True)
        run.build()
        two = run.push()
        check(
            two.returncode != 0 and not (run.root / "bindings.json").exists(),
            "refused, and nothing is bound",
        )

        print("== I. A digest of another repository on the image is ignored")
        run.reset(other_repository=True)
        run.build()
        other = run.push()
        check(
            other.returncode == 0
            and (run.ids / "studio.pushed")
            .read_text()
            .startswith("registry.example.invalid/studio@"),
            "selected by repository, not by position",
        )

        print(
            "== M. The trusted offline build: exactly 7H's verified mode, from the repository's pins"
        )
        pins = json.loads((REPO / "pipelines" / "base-image-pins.json").read_text())
        run.reset(platform="linux/arm64")
        cache = run.make_cache()
        built = run.build(
            "linux/arm64", "--offline-cache", str(cache), "--ui-platform", "linux/amd64"
        )
        check(built.returncode == 0, "builds and qualifies with a local cache and the UI platform")
        iid = (run.ids / "studio.iid").read_text()
        expected = [
            "build",
            "--pull=false",
            "--network",
            "none",
            "--platform",
            "linux/arm64",
            "--build-context",
            f"offline-cache={cache}",
            "--build-arg",
            f"STUDIO_PYTHON_BASE={pins['pythonBase']}",
            "--build-arg",
            f"STUDIO_UV_BASE={pins['uvBase']}",
            "--build-arg",
            "STUDIO_UI_PLATFORM=linux/amd64",
            "--target",
            "production",
            "--iidfile",
            str(run.ids / "studio.iid"),
            "-f",
            "Dockerfile",
            ".",
        ]
        check(
            run.docker_builds() == [expected],
            "the one docker build is exactly: pull=false, network none, the target platform, the named cache context, the two pinned bases, the UI platform, then the production target",
        )
        check(
            run.calls("checker.log") == [["--image-id", iid]]
            and (run.ids / "studio.qualified").read_text() == iid,
            "the checker ran once on the built id, and the marker follows it",
        )
        check(
            (run.ids / "studio.platform").read_text().strip() == "linux/arm64",
            "the platform recorded is what Docker reported",
        )
        check(
            run.push("linux/arm64").returncode == 0
            and json.loads((run.root / "bindings.json").read_text())["images"]["studio"]["platform"]
            == "linux/arm64",
            "push and bind carry on unchanged",
        )
        run.reset()
        run.build()
        check(
            not any(
                arg in run.docker_builds()[0]
                for arg in ("--network", "--platform", "--build-context", "--build-arg")
            ),
            "with no cache, the default command is still just the agreed one",
        )

        print("== N. What a caller cannot add or alter in the offline build")
        remote_http = "ht" + "tps:" + "//cache.example.invalid/x"
        good = run.make_cache("good")
        link = run.root / "link"
        link.symlink_to(good)
        (run.root / "afile").write_text("x")
        refused: list[tuple[str, tuple[str, ...]]] = [
            ("a cache with no UI platform", ("--offline-cache", str(good))),
            ("a UI platform with no cache", ("--ui-platform", "linux/amd64")),
            ("a relative cache path", ("--offline-cache", "cache", "--ui-platform", "linux/amd64")),
            (
                "a cache that does not exist",
                ("--offline-cache", str(run.root / "missing"), "--ui-platform", "linux/amd64"),
            ),
            (
                "a file as the cache",
                ("--offline-cache", str(run.root / "afile"), "--ui-platform", "linux/amd64"),
            ),
            ("a link as the cache", ("--offline-cache", str(link), "--ui-platform", "linux/amd64")),
            (
                "a cache with no wheels",
                (
                    "--offline-cache",
                    str(run.make_cache("nowheels", wheels=False)),
                    "--ui-platform",
                    "linux/amd64",
                ),
            ),
            (
                "a cache with no npm content",
                (
                    "--offline-cache",
                    str(run.make_cache("nonpm", npm=False)),
                    "--ui-platform",
                    "linux/amd64",
                ),
            ),
            (
                "a context option smuggled in the path",
                ("--offline-cache", f"{good},src=/etc", "--ui-platform", "linux/amd64"),
            ),
            (
                "a second context in the path",
                ("--offline-cache", f"{good}=x", "--ui-platform", "linux/amd64"),
            ),
            (
                "a base image as the cache",
                ("--offline-cache", "docker-image" + "://python:3", "--ui-platform", "linux/amd64"),
            ),
            (
                "a remote address as the cache",
                ("--offline-cache", remote_http, "--ui-platform", "linux/amd64"),
            ),
            (
                "a real, complete folder whose name holds a context separator",
                (
                    "--offline-cache",
                    str(run.make_cache("odd=name")),
                    "--ui-platform",
                    "linux/amd64",
                ),
            ),
            (
                "a path that climbs",
                ("--offline-cache", f"{good}/../good", "--ui-platform", "linux/amd64"),
            ),
            (
                "a UI platform that is not one",
                ("--offline-cache", str(good), "--ui-platform", "windows/amd64"),
            ),
            (
                "a network option",
                ("--offline-cache", str(good), "--ui-platform", "linux/amd64", "--network", "host"),
            ),
            (
                "a build argument",
                (
                    "--offline-cache",
                    str(good),
                    "--ui-platform",
                    "linux/amd64",
                    "--build-arg",
                    "X=Y",
                ),
            ),
            ("another target", ("--target", "runtime")),
            (
                "a pin passed in",
                (
                    "--offline-cache",
                    str(good),
                    "--ui-platform",
                    "linux/amd64",
                    "--python-base",
                    "python:3@sha256:" + "a" * 64,
                ),
            ),
        ]
        for label, extra in refused:
            run.reset(platform="linux/arm64")
            outcome = run.build("linux/arm64", *extra)
            check(
                outcome.returncode != 0
                and not run.docker_builds()
                and not (run.ids / "studio.qualified").exists(),
                f"refused before Docker runs: {label}",
            )
        run.reset(platform="linux/arm64")
        other = run.sh(
            "bash",
            "pipelines/scripts/build_release_image.sh",
            "--name",
            "broker",
            "--dockerfile",
            "Dockerfile",
            "--context",
            ".",
            "--ids-dir",
            str(run.ids),
            "--platform",
            "linux/arm64",
        )
        check(
            other.returncode != 0 and not run.docker_builds(),
            "refused before Docker runs: a second image for the broker, which is the studio image",
        )

        print("== O. Pins are the repository's, and the platform still has to match")
        run.reset(platform="linux/amd64")
        mismatch = run.build(
            "linux/arm64", "--offline-cache", str(good), "--ui-platform", "linux/amd64"
        )
        check(
            mismatch.returncode != 0
            and len(run.docker_builds()) == 1
            and run.calls("checker.log") == []
            and not (run.ids / "studio.qualified").exists(),
            "an offline build for arm64 that Docker reports as amd64 stops before the checker",
        )
        run.reset(platform="linux/arm64")
        (run.repo / "pipelines" / "base-image-pins.json").write_text(
            json.dumps(
                {
                    "format": "studio.base-image-pins/1",
                    "pythonBase": "python:3.12-slim-bookworm",
                    "uvBase": pins["uvBase"],
                }
            )
        )
        unpinned = run.build(
            "linux/arm64", "--offline-cache", str(good), "--ui-platform", "linux/amd64"
        )
        check(
            unpinned.returncode != 0 and not run.docker_builds(),
            "a pins file with a base that is not pinned by digest is refused before Docker runs",
        )
        shutil.copy(
            HERE.parent / "base-image-pins.json", run.repo / "pipelines" / "base-image-pins.json"
        )

        print("== P. Studio and the broker are one image; the mock source is not promoted")
        images = run.root / "release-images.json"
        out = run.root / "deploy-images.json"
        studio_ref = "studio@sha256:" + "a" * 64
        images.write_text(json.dumps({"studio": studio_ref}))

        def step(env, source):
            return run.sh(
                "python3",
                "pipelines/scripts/pipeline_support.py",
                "expand-images",
                "--images",
                str(source),
                "--environment",
                env,
                "--out",
                str(out),
            )

        check(
            step("test", images).returncode == 0
            and json.loads(out.read_text()) == {"studio": studio_ref, "broker": studio_ref},
            "a deployment gives the broker the studio digest, and nothing is built or copied for it",
        )
        images.write_text(json.dumps({"studio": studio_ref, "broker": "other@sha256:" + "b" * 64}))
        check(
            step("test", images).returncode != 0,
            "a separate broker image in a release's record is refused",
        )
        images.write_text(
            json.dumps({"studio": studio_ref, "mockSource": "mock@sha256:" + "c" * 64})
        )
        out.unlink(missing_ok=True)
        check(
            step("production", images).returncode != 0 and not out.exists(),
            "the mock source is refused for production and nothing is written",
        )
        check(
            step("development", images).returncode == 0,
            "and is still allowed where it is deployed on purpose",
        )

        print(
            "== Q. The mock source's own slot: its recipe, its checker, development and test only"
        )
        wheels = run.make_cache("mock-wheels", wheels=False, npm=False)
        (wheels / "pkg-1.0-py3-none-any.whl").write_text("x")
        run.reset()
        run.with_mock_checker(False)
        stopped = run.build_mock()
        check(
            stopped.returncode != 0
            and not run.docker_builds()
            and not (run.ids / "mockSource.qualified").exists(),
            "with no checker for the mock image in the repository, nothing is built and no marker is written",
        )
        check(
            run.push_mock().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "and nothing can be pushed",
        )
        run.with_mock_checker()
        run.reset()
        check(run.build().returncode == 0, "studio builds and qualifies first, as in the release")
        studio_marker = (run.ids / "studio.qualified").read_text()
        built = run.build_mock()
        check(built.returncode == 0, "the mock builds and qualifies from its own recipe")
        mock_builds = run.docker_builds()
        check(len(mock_builds) == 2, "one build each for the two images, and no third")
        check(
            mock_builds[1]
            == [
                "build",
                "--pull=false",
                "--target",
                "mock-source",
                "--iidfile",
                str(run.ids / "mockSource.iid"),
                "-f",
                "Dockerfile.mock-source",
                ".",
            ],
            "the mock's one build is exactly `build --pull=false --target mock-source --iidfile <file> -f Dockerfile.mock-source .`",
        )
        mock_iid = (run.ids / "mockSource.iid").read_text()
        check(
            run.calls("mock-checker.log") == [["--image-id", mock_iid]]
            and (run.ids / "mockSource.qualified").read_text() == mock_iid,
            "the mock's checker ran once on the built id, and its marker follows it",
        )
        check(
            run.calls("checker.log") == [["--image-id", (run.ids / "studio.iid").read_text()]],
            "studio's checker was not run on the mock, nor the mock's on studio",
        )
        check(
            (run.ids / "studio.qualified").read_text() == studio_marker
            and mock_iid != studio_marker,
            "studio's marker is untouched, and the two images have two ids",
        )
        check(run.push().returncode == 0 and run.push_mock().returncode == 0, "both push and bind")
        bound = json.loads((run.root / "bindings.json").read_text())["images"]
        check(
            bound["mockSource"]["target"] == "mock-source"
            and bound["studio"]["target"] == "production",
            "the bindings record each image's own target",
        )
        check(
            bound["mockSource"]["imageId"] == mock_iid
            and bound["mockSource"]["reference"].startswith("workflow-studio-mock-source@sha256:"),
            "the mock's binding holds its id and its digest reference",
        )
        record = {name: entry["reference"] for name, entry in bound.items()}
        (run.root / "images.json").write_text(json.dumps(record))
        (run.root / "commit.txt").write_text(COMMIT + "\n")
        check(run.gate().returncode == 0, "the release's bindings check passes for both")
        for label, change in (
            (
                "an image with no binding",
                lambda: (run.root / "images.json").write_text(
                    json.dumps({**record, "other": "x@sha256:" + "d" * 64})
                ),
            ),
            (
                "a mock digest that was not the bound one",
                lambda: (run.root / "images.json").write_text(
                    json.dumps(
                        {**record, "mockSource": "workflow-studio-mock-source@sha256:" + "e" * 64}
                    )
                ),
            ),
        ):
            change()
            refused = run.gate()
            check(
                refused.returncode == 1 and "e" * 64 not in refused.stdout + refused.stderr,
                f"refused, with no digest printed: {label}",
            )
        (run.root / "images.json").write_text(json.dumps(record))
        eligible = run.root / "eligible.json"

        def sh_eligible(env):
            return run.sh(
                "python3",
                "pipelines/scripts/pipeline_support.py",
                "eligible-images",
                "--images",
                str(run.root / "images.json"),
                "--environment",
                env,
                "--out",
                str(eligible),
            )

        for env in ("development", "test"):
            eligible.unlink(missing_ok=True)
            check(
                sh_eligible(env).returncode == 0 and json.loads(eligible.read_text()) == record,
                f"{env} may copy, verify and deploy both images",
            )
        eligible.unlink(missing_ok=True)
        check(
            sh_eligible("production").returncode == 0
            and json.loads(eligible.read_text()) == {"studio": record["studio"]},
            "production's eligible record leaves the mock out, and keeps studio",
        )

        def production_gate(source):
            return run.sh(
                "python3",
                "pipelines/scripts/pipeline_support.py",
                "check-bindings",
                "--bindings",
                str(run.root / "bindings.json"),
                "--images",
                str(source),
                "--commit-file",
                str(run.root / "commit.txt"),
                "--platform",
                "linux/amd64",
                "--environment",
                "production",
            )

        check(
            production_gate(eligible).returncode == 0,
            "production's bindings check passes on the eligible record, with the mock's binding in the file",
        )
        check(
            production_gate(run.root / "images.json").returncode == 1,
            "and refuses the whole record",
        )
        out = run.root / "deploy-images.json"

        def expand(env, source):
            return run.sh(
                "python3",
                "pipelines/scripts/pipeline_support.py",
                "expand-images",
                "--images",
                str(source),
                "--environment",
                env,
                "--out",
                str(out),
            )

        check(
            expand("production", eligible).returncode == 0
            and json.loads(out.read_text())
            == {"studio": record["studio"], "broker": record["studio"]},
            "production's templates are given studio and the broker at the studio digest, and no mock",
        )
        check(
            expand("test", run.root / "images.json").returncode == 0
            and json.loads(out.read_text())["broker"] == record["studio"]
            and "mockSource" in json.loads(out.read_text()),
            "test is given the mock too, and the broker is still the studio digest",
        )
        out.unlink(missing_ok=True)
        check(
            expand("production", run.root / "images.json").returncode != 0 and not out.exists(),
            "production handed the whole record refuses it and writes nothing",
        )

        run.reset()
        offline = run.build_mock("linux/amd64", "--wheels", str(wheels))
        check(offline.returncode == 0, "the offline build with an approved wheel folder succeeds")
        check(
            run.docker_builds()
            == [
                [
                    "build",
                    "--pull=false",
                    "--network",
                    "none",
                    "--platform",
                    "linux/amd64",
                    "--build-context",
                    f"mock_source_wheels={wheels}",
                    "--build-arg",
                    "MOCK_SOURCE_OFFLINE=1",
                    "--target",
                    "mock-source",
                    "--iidfile",
                    str(run.ids / "mockSource.iid"),
                    "-f",
                    "Dockerfile.mock-source",
                    ".",
                ]
            ],
            "it is exactly the recipe's offline mode: network none, the target platform, the named wheel context, the offline switch, the mock target",
        )
        check(
            run.calls("mock-checker.log")
            == [["--image-id", (run.ids / "mockSource.iid").read_text()]],
            "and the checker still runs on its id",
        )
        link = run.root / "wheels-link"
        link.symlink_to(wheels)
        empty = run.root / "empty-wheels"
        empty.mkdir()
        remote_http = "ht" + "tps:" + "//cache.example.invalid/x"
        for label, extra in (
            ("a wheel folder that is relative", ("--wheels", "mock-wheels")),
            ("a wheel folder that does not exist", ("--wheels", str(run.root / "missing"))),
            ("a wheel folder with no wheel", ("--wheels", str(empty))),
            ("a link as the wheel folder", ("--wheels", str(link))),
            ("a context option smuggled in the path", ("--wheels", f"{wheels},src=/etc")),
            ("a remote address", ("--wheels", remote_http)),
            ("a base image", ("--wheels", "docker-image" + "://python:3")),
            ("a path that climbs", ("--wheels", f"{wheels}/../mock-wheels")),
            ("another target", ("--target", "production")),
            ("another recipe", ("--dockerfile", "Dockerfile")),
            ("a build argument", ("--build-arg", "X=Y")),
            ("a name", ("--name", "studio")),
        ):
            run.reset()
            outcome = run.build_mock("linux/amd64", *extra)
            check(
                outcome.returncode != 0
                and not run.docker_builds()
                and not (run.ids / "mockSource.qualified").exists(),
                f"refused before Docker runs: {label}",
            )
        run.reset(platform="linux/arm64")
        wrong = run.build_mock("linux/amd64")
        check(
            wrong.returncode != 0
            and "another platform" in wrong.stderr
            and run.calls("mock-checker.log") == []
            and not (run.ids / "mockSource.qualified").exists(),
            "an image for another platform than the target is refused before the checker, with no marker",
        )
        run.reset(mock_checker_fails=True)
        failed_check = run.build_mock()
        check(
            failed_check.returncode != 0 and not (run.ids / "mockSource.qualified").exists(),
            "a checker that rejects the image leaves no marker",
        )
        check(
            run.push_mock().returncode != 0
            and not any(c[:1] == ["push"] for c in run.calls())
            and not (run.root / "bindings.json").exists(),
            "and nothing is pushed or bound",
        )
        run.reset()
        run.build_mock()
        run.mode(mock_checker_fails=True)
        run.build_mock()
        check(
            not (run.ids / "mockSource.qualified").exists(),
            "a failed rebuild leaves no stale marker behind",
        )
        run.reset()
        run.build_mock()
        (run.ids / "mockSource.qualified").write_text("sha256:" + "8" * 64)
        check(
            run.push_mock().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "a marker that does not hold the built id is refused at the push",
        )
        run.reset()
        refused_name = run.sh(
            "bash",
            "pipelines/scripts/push_release_image.sh",
            "--name",
            "broker",
            "--repository",
            "x",
            "--registry-server",
            "registry.example.invalid",
            "--build-id",
            "1",
            "--ids-dir",
            str(run.ids),
            "--bindings",
            str(run.root / "b.json"),
            "--commit",
            COMMIT,
            "--platform",
            "linux/amd64",
        )
        check(
            refused_name.returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push script pushes nothing under the broker's name",
        )

        print("== K. A marker that does not hold the id that was built")
        run.reset()
        run.build()
        (run.ids / "studio.qualified").write_text("sha256:" + "8" * 64)
        check(
            run.push().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
            "the push refuses: what was qualified is not what was built",
        )

        print("== J. An unqualified image cannot be pushed")
        run.reset()
        run.build()
        (run.ids / "studio.qualified").unlink()
        check(run.push().returncode != 0, "no marker, no push")

        if options.checker_commit:
            print(
                f"== L. The real checker from {options.checker_commit[:12]}, behind the stand-in docker (negative proof only)"
            )
            run.reset()
            for name, text in real_checker_files(options.checker_commit).items():
                (run.repo / "scripts" / name).write_text(text)
            (run.repo / "packages").mkdir(exist_ok=True)
            refused = run.sh("python3", "scripts/check_production_image.py", "--image-id", "latest")
            check(
                refused.returncode != 0 and "full sha256" in refused.stderr,
                "the real checker refuses an id that is not a full sha256 id, before it asks Docker anything",
            )
            check(not run.calls(), "and the stand-in docker was never called")
            built = run.build()
            check(
                built.returncode != 0 and "Production image check failed" in built.stderr,
                "with a well-formed id and no real image behind it, the real checker fails for its own stated reason, and so does the build step",
            )
            check(not (run.ids / "studio.qualified").exists(), "no qualified marker is left")
            check(
                run.push().returncode != 0 and not any(c[:1] == ["push"] for c in run.calls()),
                "the push refuses and pushes nothing",
            )
            print(
                "   (not shown: that the real checker ACCEPTS a real production image. That needs the real Docker and a real build.)"
            )
    finally:
        shutil.rmtree(run.root, ignore_errors=True)

    failed = [what for ok, what in results if not ok]
    for script in (
        "build_release_image.sh",
        "build_mock_source_image.sh",
        "push_release_image.sh",
        "pipeline_support.py",
    ):
        print(f"pin {hashlib.sha256((HERE / script).read_bytes()).hexdigest()}  {script}")
    print(f"\n{len(results) - len(failed)} of {len(results)} checks as expected")
    print("synthetic artifacts and stand-ins only. NOT PROVED: see the head of this file")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
