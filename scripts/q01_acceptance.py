#!/usr/bin/env python3
"""Qualify installed Studio applications offline. Run with --artifacts DIR --wheelhouse DIR --output NEW.json.

Supply the build_sdk.py directory and use the locked development environment with uv and
Node 24 on PATH. Use the gate’s offline third-party wheelhouse. No wheel
or tarball is rebuilt. A dirty checkout or a --cell filter produces diagnostics only.
"""

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def packages(artifacts):
    build = json.loads((artifacts / "build-manifest.json").read_bytes())
    version = build["version"]
    if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version):
        raise ValueError("Invalid package version")
    names = [
        f"workflow_studio_{name}-{version}-py3-none-any.whl"
        for name in ("sdk", "server", "synthetic")
    ] + [f"workflow-studio-client-{version}.tgz"]
    sums = (artifacts / "SHA256SUMS").read_text().splitlines()
    actual = {}
    for name in names:
        path = artifacts / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("Missing release package")
        actual[name] = sha(path)
        if build["artifacts"].get(name) != actual[name] or [
            line for line in sums if line.endswith(f"  {name}")
        ] != [f"{actual[name]}  {name}"]:
            raise ValueError("Release package hash mismatch")
    return version, actual


def source_inventory():
    """Independently enumerate the build_sdk inputs, including non-package UI inputs."""
    server = ROOT / "packages/workflow-studio-server"
    client = ROOT / "packages/workflow-studio-client"
    sdk = ROOT / "packages/workflow-studio-sdk"
    synthetic = ROOT / "packages/workflow-studio-synthetic"
    ui = {
        ROOT / name
        for name in (
            "DESIGN.md",
            "UX-CONTRACT.md",
            "studio-ui/index.html",
            "studio-ui/package.json",
            "studio-ui/package-lock.json",
            "studio-ui/tsconfig.json",
            "studio-ui/vite.config.ts",
            "packages/workflow-studio-client/package.json",
            "scripts/build_guides.py",
        )
    }
    ui.update(path for path in (ROOT / "studio-ui/src").rglob("*") if path.is_file())
    ui.update((ROOT / "docs/guides").glob("*.md"))
    ui.update(path for path in (client / "src").rglob("*.ts") if path.is_file())
    paths = ui | {
        ROOT / "scripts/build_sdk.py",
        ROOT / "scripts/build_api_docs.py",
        server / "pyproject.toml",
        server / "README.md",
    }
    for init in (server / "src/workflow_studio_server").rglob("__init__.py"):
        paths.update(init.parent.glob("*.py"))
    paths.update((server / "src/workflow_studio_server/store/migrations").glob("*.sql"))
    paths.update(
        path
        for path in client.rglob("*")
        if path.is_file()
        and "dist" not in path.relative_to(client).parts
        and path.suffix in {".ts", ".js", ".json", ".md"}
    )
    for package in (sdk, synthetic):
        for path in package.rglob("*"):
            parts = path.relative_to(package).parts
            if not path.is_file() or "__pycache__" in parts:
                continue
            if package == sdk and (
                {"build", "dist"}.intersection(parts)
                or any(part.endswith(".egg-info") for part in parts)
            ):
                continue
            paths.add(path)
    if any(not path.is_file() or path.is_symlink() for path in paths):
        raise ValueError("Missing or linked build source")
    return {path.relative_to(ROOT).as_posix(): sha(path) for path in paths}, {
        path.relative_to(ROOT).as_posix() for path in ui
    }


def check_sources(artifacts, build):
    if __package__:
        from .build_guides import documents
    else:
        from build_guides import documents

    sources, ui = source_inventory()
    # A staged build directory may have been removed. Derive its complete file set
    # from the exact server wheel, never by excluding an untrusted path prefix.
    stage = Path(build["ui_directory"])
    if (
        not stage.parts
        or stage.is_absolute()
        or ".." in stage.parts
        or stage.as_posix() != build["ui_directory"]
        or any(Path(name).is_relative_to(stage) for name in sources)
    ):
        raise ValueError("Invalid staged UI directory")
    wheel = artifacts / f"workflow_studio_server-{build['version']}-py3-none-any.whl"
    prefix = "workflow_studio_server/ui/"
    guides = {
        f"guides/{name}": text.encode("utf-8")
        for name, text in documents(ROOT / "docs/guides").items()
    }
    with zipfile.ZipFile(wheel) as archive:
        for item in archive.infolist():
            if item.is_dir() or not item.filename.startswith(prefix):
                continue
            part = item.filename.removeprefix(prefix)
            name = (stage / part).as_posix()
            if (
                not part
                or Path(part).is_absolute()
                or ".." in Path(part).parts
                or part != Path(part).as_posix()
                or name in sources
            ):
                raise ValueError("Invalid staged UI file")
            data = archive.read(item)
            if part.startswith("guides/") and guides.pop(part, None) != data:
                raise ValueError("The packaged guides differ from the current sources")
            sources[name] = hashlib.sha256(data).hexdigest()
            ui.add(name)
    if guides:
        raise ValueError("The packaged guides are incomplete")
    if (stage / "index.html").as_posix() not in ui or build["sources"] != sources:
        raise ValueError("Incomplete or changed build sources")
    fingerprints = json.loads((artifacts / "ui-build-manifest.json").read_bytes())
    if fingerprints != {name: sources[name] for name in ui}:
        raise ValueError("Incomplete or changed UI build sources")


def source_evidence(root):
    if not os.path.lexists(root / ".git") and os.environ.get("GATE_INPUTS"):
        if __package__:
            from .gate_sources import archive_evidence
        else:
            from gate_sources import archive_evidence
        return archive_evidence(root, Path(os.environ["GATE_INPUTS"]))
    # An export under another checkout must never inherit its enclosing Git identity.
    tree = subprocess.check_output(
        ["git", f"--git-dir={root / '.git'}", "rev-parse", "HEAD^{tree}"],
        cwd=root,
        timeout=10,
        text=True,
    ).strip()
    dirty = subprocess.check_output(
        [
            "git",
            f"--git-dir={root / '.git'}",
            "--no-optional-locks",
            "status",
            "--porcelain",
            "--untracked-files=normal",
        ],
        cwd=root,
        timeout=10,
    )
    return {"source_tree": None if dirty else tree, "image": None, "image_role": None}


def inputs(artifacts):
    version, hashes = packages(artifacts)
    manifest = artifacts / "build-manifest.json"
    check_sources(artifacts, json.loads(manifest.read_bytes()))
    harness = [
        Path(__file__),
        SCRIPTS / "offline_packages.py",
        SCRIPTS / "gate_sources.py",
        ROOT / "studio_tests/entra_fixtures.py",
        ROOT / "uv.lock",
        ROOT / "studio-ui/package-lock.json",
        *sorted((SCRIPTS / "q01").glob("*.py")),
        *sorted((SCRIPTS / "q01").glob("*.mjs")),
        SCRIPTS / "q01/projection.mts",
    ]
    return {
        **source_evidence(ROOT),
        "build_manifest_sha256": sha(manifest),
        "input_sha256": {str(path.relative_to(ROOT)): sha(path) for path in harness},
        "version": version,
        "package_sha256": hashes,
        "environment": "synthetic-asgi-sqlite-scripted",
        "package_source": "local-files",
        "python": platform.python_version(),
        "platform": [platform.system(), platform.machine()],
        "node": subprocess.check_output(["node", "--version"], timeout=10, text=True).strip(),
    }


def install(work, env, artifacts, wheelhouse, evidence):
    from offline_packages import install_typescript_tarball

    def command(*arguments):
        subprocess.run(
            ["uv", *arguments], cwd=work, env=env, capture_output=True, check=True, timeout=120
        )

    locked = {
        item["url"].rsplit("/", 1)[1]: item["hash"]
        for package in tomllib.loads((ROOT / "uv.lock").read_text())["package"]
        for item in package.get("wheels", [])
    }
    third_party = work / "dependencies"
    third_party.mkdir()
    verified = {}
    for wheel in sorted(wheelhouse.glob("*.whl")):
        if wheel.name in locked and not wheel.is_symlink():
            staged = third_party / wheel.name
            shutil.copyfile(wheel, staged)
            verified[wheel.name] = sha(staged)
            if "sha256:" + verified[wheel.name] != locked[wheel.name]:
                raise ValueError("Third-party wheel hash mismatch")
    evidence["wheelhouse_sha256"] = verified

    version = evidence["version"]
    archives = {}
    for name, checksum in evidence["package_sha256"].items():
        archive = work / name
        shutil.copyfile(artifacts / name, archive)
        if sha(archive) != checksum:
            raise ValueError("Staged package hash mismatch")
        archives[name] = archive
    for target, names in (("runtime", ("sdk", "server", "synthetic")), ("consumer", ("sdk",))):
        venv = work / target
        python = venv / "bin/python"
        wheels = [archives[f"workflow_studio_{name}-{version}-py3-none-any.whl"] for name in names]
        command("venv", "--python", sys.executable, str(venv))
        command(
            "pip",
            "install",
            "--no-index",
            "--only-binary",
            ":all:",
            "--find-links",
            str(third_party),
            "--python",
            str(python),
            *(str(path) for path in wheels),
        )
    tarball = archives[f"workflow-studio-client-{version}.tgz"]
    install_typescript_tarball(tarball, work, version)
    kit = work / "testkit"
    shutil.copytree(SCRIPTS / "q01", kit / "q01", ignore=shutil.ignore_patterns("__pycache__"))
    (kit / "studio_tests").mkdir()
    shutil.copyfile(ROOT / "studio_tests/entra_fixtures.py", kit / "studio_tests/entra_fixtures.py")
    return archives


def run(work, env, args):
    evidence = inputs(args.artifacts)
    archives = install(work, env, args.artifacts, args.wheelhouse, evidence)
    python = work / "runtime/bin/python"
    launch = [
        str(python),
        "-I",
        "-c",
        "import sys;sys.path.insert(0,'testkit');from q01.journey import run;run()",
        args.cell or "",
    ]
    # Give the whole rehearsal a deadline as well as the per-application watchdog. The
    # process group contains only this attempt and its bounded consumer processes.
    with subprocess.Popen(
        launch, cwd=work, env=env, start_new_session=True, stderr=subprocess.DEVNULL
    ) as process:
        try:
            if process.wait(timeout=1800):
                raise RuntimeError("Installed rehearsal failed before producing a matrix")
        finally:
            if process.poll() is None:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait(timeout=10)
    if any(sha(path) != evidence["package_sha256"][name] for name, path in archives.items()):
        raise ValueError("Package changed during rehearsal")
    if any(evidence[name] != value for name, value in inputs(args.artifacts).items()):
        raise ValueError("Qualification inputs changed during rehearsal")
    from q01.checks import complete

    rows = json.loads((work / "rows.json").read_bytes())
    passed = complete(rows) and not args.cell and evidence["source_tree"] is not None
    return {"inputs": evidence, "rows": rows, "passed": passed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--artifacts", required=True, type=Path)
    parser.add_argument("--wheelhouse", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--cell", help="Only cells whose label contains this substring")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Qualification requires assertions")
    if args.output.exists() or args.output.is_symlink():
        parser.error("Choose a new result file")
    scratch = ROOT / ".demo-tmp"
    scratch.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch, prefix="q01-") as directory:
        env = {
            "PATH": os.environ["PATH"],
            "HOME": directory,
            "Q01_TSC": str(ROOT / "studio-ui/node_modules/.bin/tsc"),
            "TMPDIR": directory,
            "UV_OFFLINE": "1",
            "UV_NO_CONFIG": "1",
            "UV_CACHE_DIR": f"{directory}/uv",
            "UV_LINK_MODE": "copy",
            "UV_PYTHON_DOWNLOADS": "never",
            "LANGSMITH_TRACING": "false",
            "LANGCHAIN_TRACING_V2": "false",
        }
        report = run(Path(directory), env, args)
        with args.output.open("x") as output:
            json.dump(report, output, indent=2, sort_keys=True)
            output.write("\n")
        count = sum(row["passed"] for row in report["rows"])
        print(
            f"Q01 {count}/{len(report['rows'])} cells passed. Full matrix passed {report['passed']}"
        )
        return 0 if report["passed"] else 1


def interrupt(*_):
    raise KeyboardInterrupt


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupt)
    raise SystemExit(main())
