"""Build a self-contained offline Finance Desk project into a new isolated directory."""

import argparse
import hashlib
import json
import platform
import secrets
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from contextlib import ExitStack
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sdk-artifacts", type=Path, required=True)
    parser.add_argument("--frontend-directory", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--business", action="store_true", help="Build separate expanded ACR workspace"
    )
    args = parser.parse_args()
    sys.path.insert(0, str(ROOT))
    from workflow_studio_server.type_packs import check_or_exit

    check_or_exit()
    from sdk05_package_check import copy_dependencies, wheel_requirements

    sdk = args.sdk_artifacts.resolve()
    frontend = args.frontend_directory.resolve()
    output = args.output.resolve()
    if output.exists() or output.is_symlink():
        parser.error("Choose a new output directory; previous artifacts are preserved.")
    if not (frontend / "index.html").is_file() or any(p.is_symlink() for p in frontend.rglob("*")):
        parser.error("Supply a completed isolated frontend build without symlinks.")
    sdk_version = tomllib.loads((ROOT / "packages/workflow-studio-sdk/pyproject.toml").read_text())[
        "project"
    ]["version"]
    wheels = [
        sdk / f"{name}-{sdk_version}-py3-none-any.whl"
        for name in ("workflow_studio_sdk", "workflow_studio_server")
    ]
    if not all(p.is_file() for p in wheels):
        parser.error("Supply matching SDK and developer runtime local wheels.")
    output.mkdir(parents=True)
    project = output / "project"
    project.mkdir()
    app = ROOT / "apps/finance-review-desk"
    application_version = tomllib.loads((app / "backend/pyproject.toml").read_text())["project"][
        "version"
    ]
    if json.loads((app / "frontend/package.json").read_text())["version"] != application_version:
        parser.error("Backend and frontend application versions must match.")
    for path in (app / "project").glob("*"):
        if path.is_file() and not (args.business and path.name == "evolve.py"):
            shutil.copyfile(path, project / path.name)
    shutil.copyfile(
        app / ("BUSINESS_PROJECT.md" if args.business else "README.md"), project / "README.md"
    )
    if not args.business:
        shutil.copyfile(app / "LAUNCHER.md", project / "LAUNCHER.md")
    shutil.copytree(app / "rehearsal", project / "rehearsal")
    for name in (
        ()
        if args.business
        else ("workflow.v2.bundle.json", "workflow.breaking.bundle.json", "EVOLUTION.md")
    ):
        shutil.copyfile(ROOT / "examples/finance_review" / name, project / name)
    shutil.copytree(frontend, project / "frontend")
    shutil.copytree(
        app / "backend",
        project / "source/backend",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", "build", "dist"),
    )
    shutil.copytree(
        app / "frontend",
        project / "source/frontend",
        ignore=shutil.ignore_patterns("node_modules", "dist", "*.tsbuildinfo"),
    )
    wheelhouse = project / "wheelhouse"
    wheelhouse.mkdir()
    for path in wheels:
        shutil.copyfile(path, wheelhouse / path.name)
    typescript_archive = sdk / f"workflow-studio-client-{sdk_version}.tgz"
    if not typescript_archive.is_file():
        parser.error("Supply the matching local TypeScript SDK tarball.")
    shutil.copyfile(typescript_archive, project / typescript_archive.name)
    subprocess.run(
        ["uv", "build", "--offline", "--no-cache", "--wheel", "--out-dir", str(wheelhouse)],
        cwd=app / "backend",
        check=True,
        timeout=120,
    )
    wheels = sorted(wheelhouse.glob("*.whl"))
    provided = {
        "workflow-studio-sdk": sdk_version,
        "workflow-studio-server": sdk_version,
        "eva-finance-desk": application_version,
    }
    with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-dependencies-") as directory:
        staging = Path(directory)
        site = staging / "lib/python3.12/site-packages"
        site.mkdir(parents=True)
        dependencies = copy_dependencies(
            staging, [item for wheel in wheels for item in wheel_requirements(wheel)], provided
        )
        with tarfile.open(project / "dependency-site.tar.gz", "w:gz") as archive:
            for path in sorted(site.rglob("*")):
                if path.is_file():
                    archive.add(path, arcname=path.relative_to(site), recursive=False)

    # Host harness only: the delivered consumer imports no runtime internals.
    sys.path.insert(0, str(ROOT))
    from fastapi.testclient import TestClient
    from workflow_studio_sdk import Client, generate_client
    from workflow_studio_server.api import create_app
    from workflow_studio_server.runtime import Studio
    from workflow_studio_server.store.sqlite_anchors import anchor_path

    from examples.finance_review.catalog import install, make_bundle, queue_records

    if args.business:
        from examples.finance_review.business import install as business_install
        from examples.finance_review.business import make_bundle as business_bundle

        install = business_install
        make_bundle = business_bundle
        reference = (ROOT / "examples/finance_review/BUSINESS.md").read_text()
        marker = "\n## Regenerate and check\n"
        if marker not in reference:
            raise ValueError("Review the packaged business reference after its structure changes.")
        reference = reference.split(marker, 1)[0]
        reference = reference.replace(
            "Import and publish [workflow.business.bundle.json](workflow.business.bundle.json) "
            "in a disposable\nStudio workspace.",
            "The included [workflow.bundle.json](workflow.bundle.json) defines this project's\n"
            "published seed release.",
        ).replace(
            "`example_dossier(now_iso)` creates a starting dossier using an injected UTC clock.\n"
            "With no argument it returns the reproducible sample used in the bundle.",
            "Use Desk's explicit Load synthetic example action for a starting dossier.\n"
            "That action sets its source watermark once; later reads never refresh source facts.",
        )
        (project / "BUSINESS.md").write_text(
            reference + "\n## Packaged workflow\n\n"
            "Start this project's already-published release using README.md. The generated/\n"
            "directory contains its exact immutable release contract and Python/TypeScript\n"
            "bindings. project-manifest.json records file hashes. Repository-only evaluator\n"
            "regeneration and test commands are not part of this standalone project.\n"
        )

    seed = project / "seed"
    seed.mkdir()
    database = seed / "studio.sqlite"
    with ExitStack() as stack:
        service = Studio(database)
        stack.callback(service.close)
        # These local fixture identities have separate author, approval and release rights.
        codes = {role: secrets.token_urlsafe(24) for role in ("author", "approver", "publisher")}
        access = {code: ("lab", role) for role, code in codes.items()}
        api = create_app(service, fixture_access=access)
        clients = {}
        for role, code in codes.items():
            client = stack.enter_context(Client(stack.enter_context(TestClient(api))))
            client.sign_in_fixture(code)
            clients[role] = client
        release = install(
            clients["author"], approver=clients["approver"], activator=clients["publisher"]
        )
        contract = clients["author"].get_release_contract(release["id"])
    # Ship the closed SQLite database and its matching audit journal together.
    anchors = anchor_path(database)
    if not anchors.is_file():
        raise RuntimeError("Missing audit journal for the synthetic seed.")
    for path in seed.iterdir():
        if path not in (database, anchors):
            if not path.name.endswith(".lock"):
                raise RuntimeError("Close and checkpoint the synthetic seed before packaging.")
            path.unlink()
    generated = project / "generated"
    generated.mkdir()
    (generated / "workflow.py").write_text(generate_client(contract, "python"))
    (generated / "workflow.ts").write_text(generate_client(contract, "typescript"))
    (generated / "release.contract.json").write_text(contract.dumps())
    (project / "workflow.bundle.json").write_bytes(make_bundle().dumps().encode("utf-8"))
    (project / "queue.json").write_text(
        json.dumps([] if args.business else queue_records(), indent=2) + "\n"
    )
    files = {
        str(p.relative_to(project)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(project.rglob("*"))
        if p.is_file()
    }
    manifest = {
        "schema_version": 1,
        "application_version": application_version,
        "workspace_mode": "business" if args.business else "legacy",
        "sdk_version": sdk_version,
        "release_id": contract.release.id,
        "release_digest": contract.release.digest,
        "platform": {"system": platform.system(), "machine": platform.machine(), "python": "3.12"},
        "offline_dependencies": dependencies,
        "files": files,
        "network": "offline",
        "http_browser_qualification": "deferred",
    }
    (project / "project-manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    sources = {}
    for source_directory in (
        app,
        ROOT / "examples/finance_review",
    ):
        for path in sorted(source_directory.rglob("*")):
            if (
                path.is_file()
                and not {
                    "node_modules",
                    "__pycache__",
                    "dist",
                    "build",
                    ".pytest_cache",
                }.intersection(path.parts)
                and not path.name.endswith(".tsbuildinfo")
            ):
                sources[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    for path in (
        Path(__file__),
        ROOT / "DESIGN.md",
        ROOT / "UX-CONTRACT.md",
        ROOT / "scripts/sdk05_package_check.py",
        ROOT / "scripts/finance_evolution_check.py",
        ROOT / "scripts/finance_launcher_check.py",
        ROOT / "tests/test_finance_evolution_journey.py",
        ROOT / "tests/test_finance_consumer_journey.py",
        ROOT / "scripts/finance_consumer_check.py",
        ROOT / "scripts/finance_schema_check.py",
        ROOT / "tests/test_finance_host_startup.py",
        ROOT / "tests/test_finance_release_evolution.py",
        ROOT / "tests/test_finance_launcher.py",
        ROOT / "scripts/finance_business_check.py",
        ROOT / "scripts/finance_business_live_check.py",
        ROOT / "tests/test_finance_business_consumer.py",
    ):
        sources[str(path.relative_to(ROOT))] = hashlib.sha256(path.read_bytes()).hexdigest()
    archive_path = output / f"eva-finance-desk-{application_version}-project.tar.gz"
    with tarfile.open(archive_path, "w:gz") as archive:
        archive.add(project, arcname="finance-review-desk")
    (output / "build-manifest.json").write_text(
        json.dumps(
            {
                "sources": sources,
                "project": manifest,
                "artifacts": {
                    archive_path.name: hashlib.sha256(archive_path.read_bytes()).hexdigest()
                },
            },
            indent=2,
        )
        + "\n"
    )
    print(
        json.dumps(
            {
                "project": str(project),
                "archive": str(archive_path),
                "release_id": contract.release.id,
                "files": len(files),
                "offline_dependencies": len(dependencies),
            }
        )
    )


if __name__ == "__main__":
    main()
