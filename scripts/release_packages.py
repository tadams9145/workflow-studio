"""Carry the successful gate's exact packages through signing and distribution (SD-10).

Run as python3 -m scripts.release_packages from the tagged checkout. The package
job stages and verifies with the standard library and the agent's signer. Only
private-feed publication requires Twine and npm. No command builds packages.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from pipelines.scripts.pipeline_support import provenance
from scripts import gate_support
from scripts.release_feed import Feed, Publisher

ROOT = Path(__file__).resolve().parents[1]
RECORD = "provenance.json"
BUNDLE = "provenance.sigstore.json"
EVIDENCE = ("SHA256SUMS", "qualification.json")


def version() -> str:
    value = json.loads((ROOT / "packages/workflow-studio-client/package.json").read_text())[
        "version"
    ]
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", value):
        raise ValueError("Expected a Studio release version.")
    return value


def archive_names(v: str) -> tuple[str, ...]:
    return (
        f"workflow_studio_sdk-{v}-py3-none-any.whl",
        f"workflow_studio_server-{v}-py3-none-any.whl",
        f"workflow_studio_synthetic-{v}-py3-none-any.whl",
        f"workflow-studio-client-{v}.tgz",
    )


def digests(directory: Path, v: str) -> dict[str, str]:
    hashes = {}
    for name in sorted(archive_names(v)):
        path = directory / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("A release archive is missing or is not a regular file.")
        hashes[name] = hashlib.sha256(path.read_bytes()).hexdigest()
    return hashes


def checksums(hashes: dict[str, str]) -> str:
    return "".join(f"{hashes[name]}  {name}\n" for name in sorted(hashes))


def qualification(hashes: dict[str, str]) -> dict[str, object]:
    return {
        "format": "studio.package-qualification/1",
        "sha256": hashes,
        "development_only": [
            name for name in hashes if name.startswith("workflow_studio_synthetic-")
        ],
        "offline_checks": ["sdk", "server-ui", "synthetic-source", "npm-import", "typescript"],
    }


def check_feed(collection: str, feed: str, registry: str) -> None:
    """Bind npm and Twine to one organization or project feed, before authentication."""
    Feed.checked(collection, feed, registry)


def _check_files(directory: Path, v: str, *extra: str) -> None:
    names = {*archive_names(v), *EVIDENCE, *extra}
    if (
        directory.is_symlink()
        or {item.name for item in directory.iterdir()} != names
        or any(path.is_symlink() or not path.is_file() for path in directory.iterdir())
    ):
        raise ValueError("Unexpected release files or links.")
    hashes = digests(directory, v)
    if (directory / "SHA256SUMS").read_bytes() != checksums(hashes).encode() or json.loads(
        (directory / "qualification.json").read_bytes()
    ) != qualification(hashes):
        raise ValueError("Packages differ from the clean offline installs.")


def provenance_bytes(directory: Path, v: str) -> bytes:
    commit = os.environ["BUILD_SOURCEVERSION"]
    if (
        not re.fullmatch("[0-9a-f]{40}", commit)
        or os.environ["BUILD_SOURCEBRANCH"] != f"refs/tags/v{v}"
    ):
        raise ValueError("A matching release tag and full source commit are required.")
    record = provenance(
        [directory / name for name in (*archive_names(v), *EVIDENCE)],
        commit,
        os.environ["BUILD_BUILDID"],
        os.environ["BUILD_DEFINITIONNAME"],
    )
    # This is the destination the signer authorized. Only a successful upload
    # step can report a feed pass, even when the destination is configured.
    record["intended_distribution"] = (
        "private-feed" if os.environ.get("STUDIO_PACKAGE_FEED") else "file-fallback"
    )
    if record["intended_distribution"] == "private-feed":
        record["feed_sha256"] = Feed.configured().fingerprint()
    return (json.dumps(record, indent=2) + "\n").encode()


def stage(gate: Path, dist: Path) -> None:
    """Only current, certified gate output is eligible. No glob can add another package."""
    if (
        not gate_support.certified(gate)
        or (gate / "gate-exit").read_text().strip() != "0"
        or (gate / "commit.txt").read_text().strip() != os.environ["BUILD_SOURCEVERSION"]
    ):
        raise ValueError("Expected the certified successful gate for this commit.")
    packages = gate / "packages"
    v = version()
    _check_files(packages, v)
    record = provenance_bytes(packages, v)
    dist.mkdir()
    for name in (*archive_names(v), *EVIDENCE):
        shutil.copyfile(packages / name, dist / name)
    if record != provenance_bytes(dist, v):
        raise ValueError("Release files changed during staging.")
    (dist / RECORD).write_bytes(record)


def verify(dist: Path, keys: Path) -> bytes:
    """Verify the signature AND recompute every subject, including the qualification receipt."""
    v = version()
    _check_files(dist, v, RECORD, BUNDLE)
    record = (dist / RECORD).read_bytes()
    for key in sorted(keys.glob("*.pub")):
        if key.is_symlink() or not key.is_file():
            raise ValueError("Expected a committed public key.")
        result = subprocess.run(
            [
                "cosign",
                "verify-blob",
                "--key",
                str(key),
                "--bundle",
                str(dist / BUNDLE),
                str(dist / RECORD),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=120,
        )
        if result.returncode == 0:
            break
    else:
        raise ValueError("No committed public key verified the package signature.")
    if record != (dist / RECORD).read_bytes() or record != provenance_bytes(dist, v):
        raise ValueError("Signed package subjects or build identity do not match.")
    return record


def publish(dist: Path, keys: Path) -> dict[str, object]:
    """Read and publish only SDK, server and client, including on a job retry."""
    feed = Feed.configured()
    dist = dist.absolute()
    record = verify(dist, keys)
    provenance = json.loads(record)
    signed = {subject["name"]: subject["sha256"] for subject in provenance["subjects"]}
    v = version()
    sdk, server, _development_only, client = archive_names(v)

    def recheck() -> None:
        if record != verify(dist, keys):
            raise ValueError("The signed package set changed during publication.")

    with tempfile.TemporaryDirectory(dir=os.environ["FEED_DIR"]) as tmp:
        Publisher(feed, Path(tmp)).run(
            (dist / sdk, dist / server, dist / client), v, signed, recheck
        )
    return {
        "format": "studio.feed-verification/1",
        "status": "verified",
        "build": provenance["build"],
        "feed_sha256": provenance["feed_sha256"],
        "sha256": {name: signed[name] for name in (sdk, server, client)},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("stage").add_argument("gate", type=Path)
    commands.add_parser("verify").add_argument("--feed", action="store_true")
    commands.add_parser("publish")
    args = parser.parse_args()
    dist = Path("dist")
    if args.command == "stage":
        stage(args.gate, dist)
    elif args.command == "publish":
        print(json.dumps(publish(dist, ROOT / "pipelines/signing"), sort_keys=True))
    else:
        if args.feed:
            check_feed(
                os.environ["SYSTEM_COLLECTIONURI"],
                os.environ["STUDIO_PACKAGE_FEED"],
                os.environ["NPM_FEED_URL"],
            )
        verify(dist, ROOT / "pipelines/signing")


if __name__ == "__main__":
    main()
