"""Create a disposable offline environment from this project's packaged artifacts."""

import argparse
import hashlib
import json
import platform
import shutil
import subprocess
import sys
import tarfile
import venv
from pathlib import Path, PurePosixPath


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--environment", type=Path, default=Path(".venv"))
    parser.add_argument("--workspace", type=Path)
    args = parser.parse_args()
    root = Path(__file__).resolve().parent
    manifest = json.loads((root / "project-manifest.json").read_text())
    expected = manifest["platform"]
    actual = {"system": platform.system(), "machine": platform.machine(), "python": "3.12"}
    if sys.version_info[:2] != (3, 12) or actual != expected:
        parser.error("Use Python 3.12 on the platform recorded in project-manifest.json.")
    for name, checksum in manifest["files"].items():
        path = (root / name).resolve()
        if not path.is_relative_to(root) or not path.is_file():
            parser.error("A required project artifact is missing.")
        if hashlib.sha256(path.read_bytes()).hexdigest() != checksum:
            parser.error("A project artifact failed its SHA-256 integrity check.")
    environment = args.environment.resolve()
    if environment.exists() or environment.is_symlink():
        parser.error("Choose a new environment directory; existing environments are preserved.")
    if args.workspace and args.workspace.exists():
        parser.error("Choose a new workspace directory; existing workspaces are preserved.")
    venv.EnvBuilder(with_pip=True).create(environment)
    python = environment / "bin/python"
    destination = environment / "lib/python3.12/site-packages"
    with tarfile.open(root / "dependency-site.tar.gz", "r:gz") as archive:
        for member in archive:
            name = PurePosixPath(member.name)
            if name.is_absolute() or ".." in name.parts or not member.isfile():
                raise ValueError("Invalid offline dependency archive member.")
            payload = archive.extractfile(member)
            assert payload is not None
            target = destination / name
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                shutil.copyfileobj(payload, stream)
    subprocess.run(
        [
            str(python),
            "-I",
            "-m",
            "pip",
            "install",
            "--no-index",
            "--no-deps",
            "--disable-pip-version-check",
            *map(str, sorted((root / "wheelhouse").glob("*.whl"))),
        ],
        check=True,
        stdout=sys.stderr,
        timeout=120,
    )
    if args.workspace:
        args.workspace.mkdir(parents=True)
        for name in ("studio.sqlite", "studio.sqlite.anchors.sqlite"):
            shutil.copyfile(root / "seed" / name, args.workspace / name)
    print(
        json.dumps(
            {
                "python": str(python),
                "offline": True,
                "workspace": str(args.workspace) if args.workspace else None,
            }
        )
    )


if __name__ == "__main__":
    main()
