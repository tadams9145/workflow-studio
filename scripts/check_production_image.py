"""Check the exact local image built with Dockerfile's production target."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import subprocess
import tarfile
import tempfile
import zipfile
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

if __package__:
    from .gate_support import RESTRICTED_PATHS
    from .prepare_hosted_dependencies import PRODUCTION_EXCLUSIONS, production_excluded
else:
    from gate_support import RESTRICTED_PATHS
    from prepare_hosted_dependencies import PRODUCTION_EXCLUSIONS, production_excluded

ROOT = Path(__file__).resolve().parents[1]
LOCAL_ID = re.compile(r"sha256:[a-f0-9]{64}")
RESTRICTED_NAMES = {Path(name).name for name in RESTRICTED_PATHS}
Fingerprint = tuple[int, bytes]

RUNTIME_PROBE = """
import importlib.util
import json
import platform
import shutil
import sys
import sysconfig
from email.parser import Parser
from importlib.metadata import distributions, entry_points
from pathlib import Path

import fastapi, httpx, langgraph, pg8000, pypdf, uvicorn
from fastapi.testclient import TestClient
from packaging.tags import parse_tag, sys_tags
from workflow_studio_server.broker.service import build as build_broker
from workflow_studio_server.hosted import validate


def file_header(path):
    with path.open("rb") as stream:
        return stream.read(20)


validate()
assert not shutil.which("workflow-studio")
assert not entry_points(group="console_scripts", name="workflow-studio")
assert all(importlib.util.find_spec(name) is None for name in json.loads(sys.argv[1]))

_, broker_app = build_broker({
    "BROKER_PROFILE": "production",
    "BROKER_MODEL_ADAPTER": "none",
    "BROKER_ENTRA_TENANT_ID": "00000000-0000-4000-8000-000000000001",
    "BROKER_AUDIENCE": "api://pc13-broker",
    "BROKER_ALLOWED_CALLER": "00000000-0000-4000-8000-000000000002",
})
with TestClient(broker_app) as client:
    assert client.get("/healthz").status_code == 200
    assert client.post("/invoke", json={}).status_code == 401

site = Path(sysconfig.get_path("purelib"))
supported_tags = set(sys_tags())
wheels = list(distributions(path=[str(site)]))
for wheel in wheels:
    metadata = Parser().parsestr(wheel.read_text("WHEEL"))
    tags = set().union(*(parse_tag(tag) for tag in metadata.get_all("Tag", [])))
    assert tags & supported_tags, "Incompatible installed wheel"

interpreter = file_header(Path(sys.executable))
assert interpreter[:4] == b"\\x7fELF"
native = list(site.rglob("*.so"))
for library in native:
    header = file_header(library)
    assert header[:6] == interpreter[:6] and header[18:20] == interpreter[18:20]

ui = Path("/app/studio-ui/dist")
assert (ui / "index.html").is_file()
assets = [path for path in ui.rglob("*") if path.is_file()]
assert all(path.suffix != ".node" and file_header(path)[:4] != b"\\x7fELF" for path in assets)
print(json.dumps({
    "os": sys.platform,
    "machine": platform.machine(),
    "wheels": len(wheels),
    "native_extensions": len(native),
    "ui_files": len(assets),
}))
"""


class ImageCheckError(Exception):
    pass


@dataclass(frozen=True)
class ImageLayout:
    layers: int
    config: str
    manifest: str | None


def _named_payload(name: str) -> bool:
    return production_excluded(name) or Path(name).name in RESTRICTED_NAMES


def _fingerprints() -> set[Fingerprint]:
    sdk = ROOT / "packages/workflow-studio-sdk/src"
    files = []
    for name in PRODUCTION_EXCLUSIONS:
        server = ROOT / "packages/workflow-studio-server/src"
        source = (server if name.startswith("workflow_studio_server/") else sdk) / name
        files.extend(source.rglob("*.py") if source.is_dir() else [source])
    fingerprints = set()
    for path in files:
        if path.is_file():
            content = path.read_bytes()
            if content:
                fingerprints.add((len(content), hashlib.sha256(content).digest()))
    return fingerprints


def _matches(stream: BinaryIO, size: int, fingerprints: set[Fingerprint]) -> bool:
    return (size, _digest_stream(stream)) in fingerprints


def _digest_stream(stream: BinaryIO) -> bytes:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.digest()


def _zip_findings(
    stream: BinaryIO, fingerprints: set[Fingerprint], sizes: set[int]
) -> Iterable[str]:
    with zipfile.ZipFile(stream) as archive:
        for member in archive.infolist():
            if _named_payload(member.filename):
                yield member.filename
            elif member.file_size in sizes:
                with archive.open(member) as content:
                    if _matches(content, member.file_size, fingerprints):
                        yield member.filename


def image_findings(stream: BinaryIO, fingerprints: set[Fingerprint]) -> list[str]:
    """Check filesystem names and bytes, even when project files have been renamed."""
    return _tar_findings(stream, fingerprints, {size for size, _ in fingerprints})


def _tar_findings(stream: BinaryIO, fingerprints: set[Fingerprint], sizes: set[int]) -> list[str]:
    findings = []
    with tarfile.open(fileobj=stream, mode="r:*") as image:
        for member in image:
            if _named_payload(member.name) or _named_payload(member.linkname):
                findings.append(member.name)
                continue
            if not member.isfile():
                continue
            file = image.extractfile(member)
            if file is None:
                raise ImageCheckError("Could not read an image file.")
            with file:
                if member.size in sizes and _matches(file, member.size, fingerprints):
                    findings.append(member.name)
                    continue
                file.seek(0)
                lower = member.name.lower()
                header = file.read(512)
                file.seek(0)
                if header.startswith(b"PK\x03\x04") or lower.endswith(
                    (".zip", ".whl", ".pyz", ".egg")
                ):
                    nested = _zip_findings(file, fingerprints, sizes)
                    findings.extend(f"{member.name}!{name}" for name in nested)
                elif header[257:262] == b"ustar" or lower.endswith(
                    (".tar", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2")
                ):
                    nested = _tar_findings(file, fingerprints, sizes)
                    findings.extend(f"{member.name}!{name}" for name in nested)
    return findings


def _archive_bytes(archive: tarfile.TarFile, path: str) -> bytes:
    member = archive.extractfile(path)
    if member is None:
        raise ImageCheckError("An expected saved image entry is missing.")
    with member:
        return member.read()


def _hash(content: bytes) -> str:
    return "sha256:" + hashlib.sha256(content).hexdigest()


def _verify_oci_identity(
    archive: tarfile.TarFile, image_id: str, config: bytes, layers: list[str]
) -> str:
    """With containerd, Docker can report a manifest or index ID instead of a config ID."""
    root = json.loads(_archive_bytes(archive, "index.json"))
    if not any(item["digest"] == image_id for item in root["manifests"]):
        raise ImageCheckError("The saved index does not name the supplied image ID.")
    digest = image_id
    blob = json.loads(_oci_blob(archive, digest))
    if "manifests" in blob:
        candidates = [
            entry
            for entry in blob["manifests"]
            if entry.get("annotations", {}).get("vnd.docker.reference.type")
            != "attestation-manifest"
        ]
        if len(candidates) != 1:
            raise ImageCheckError("Expected one runnable production image in the index.")
        digest = candidates[0]["digest"]
        blob = json.loads(_oci_blob(archive, digest))
    if blob["config"]["digest"] != _hash(config) or layers != [
        "blobs/sha256/" + layer["digest"].removeprefix("sha256:") for layer in blob["layers"]
    ]:
        raise ImageCheckError("The saved config and layers do not match the production manifest.")
    return digest


def _oci_blob(archive: tarfile.TarFile, digest: str) -> bytes:
    if not LOCAL_ID.fullmatch(digest):
        raise ImageCheckError("A saved descriptor does not use SHA-256.")
    payload = _archive_bytes(archive, "blobs/sha256/" + digest.removeprefix("sha256:"))
    if _hash(payload) != digest:
        raise ImageCheckError("A saved OCI descriptor does not match its content.")
    return payload


def _layer_id(layer: BinaryIO) -> str:
    magic = layer.read(2)
    layer.seek(0)
    if magic == b"\x1f\x8b":
        with gzip.GzipFile(fileobj=layer) as decoded:
            checksum = _digest_stream(decoded)
    else:
        checksum = _digest_stream(layer)
    layer.seek(0)
    return "sha256:" + checksum.hex()


def check_layers(saved: Path, image_id: str, fingerprints: set[Fingerprint]) -> ImageLayout:
    with tarfile.open(saved, "r:*") as archive:
        manifest = json.loads(_archive_bytes(archive, "manifest.json"))
        if len(manifest) != 1:
            raise ImageCheckError("Expected exactly one image in the archive.")
        config_bytes = _archive_bytes(archive, manifest[0]["Config"])
        layers = manifest[0]["Layers"]
        config = _hash(config_bytes)
        selected = None
        if config != image_id:
            selected = _verify_oci_identity(archive, image_id, config_bytes, layers)
        diff_ids = json.loads(config_bytes)["rootfs"]["diff_ids"]
        if not layers or len(layers) != len(diff_ids):
            raise ImageCheckError("The saved image has an incomplete layer list.")
        for index, (path, diff_id) in enumerate(zip(layers, diff_ids), start=1):  # noqa: B905
            layer = archive.extractfile(path)
            if layer is None:
                raise ImageCheckError(f"Could not read shipped layer {index}.")
            with layer:
                if _layer_id(layer) != diff_id:
                    raise ImageCheckError(f"Shipped layer {index} does not match the image config.")
                findings = image_findings(layer, fingerprints)
            if findings:
                raise ImageCheckError(
                    f"Shipped layer {index} contains {len(findings)} prohibited payload entries."
                )
    return ImageLayout(len(layers), config, selected)


def docker(*args: str, timeout: int = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def checked(*args: str, timeout: int = 60) -> str:
    result = docker(*args, timeout=timeout)
    if result.returncode:
        raise ImageCheckError(f"Docker {args[0]} failed with exit {result.returncode}.")
    return result.stdout


def _remove_container(name: str) -> None:
    docker("rm", "-f", name)
    if checked("container", "ls", "-aq", "--filter", f"name=^/{name}$").strip():
        raise ImageCheckError("An owned check container is still present.")


def _runtime_probe(
    image_id: str, *command: str, options: tuple[str, ...] = ()
) -> subprocess.CompletedProcess[str]:
    name = f"studio-pc13-{uuid4().hex}"
    try:
        return docker(
            "run",
            "--rm",
            "--name",
            name,
            "--network",
            "none",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,nosuid,nodev",
            *options,
            image_id,
            *command,
            timeout=180,
        )
    finally:
        _remove_container(name)


def check_image(image_id: str) -> None:
    fingerprints = _fingerprints()
    with tempfile.TemporaryDirectory(prefix="studio-pc13-") as scratch:
        saved = Path(scratch, "image.tar")
        checked("image", "save", "--output", str(saved), image_id, timeout=240)
        layout = check_layers(saved, image_id, fingerprints)
        print(f"Shipped layers passed ({layout.layers})", flush=True)
        print(f"Image config {layout.config}", flush=True)
        if layout.manifest:
            print(f"Selected OCI manifest {layout.manifest}", flush=True)
        saved.unlink()

        exported = Path(scratch, "filesystem.tar")
        name = f"studio-pc13-{uuid4().hex}"
        try:
            checked("create", "--name", name, "--network", "none", image_id)
            checked("export", "--output", str(exported), name, timeout=240)
            with exported.open("rb") as stream:
                findings = image_findings(stream, fingerprints)
            if findings:
                raise ImageCheckError(
                    f"Final filesystem contains {len(findings)} prohibited entries."
                )
        finally:
            _remove_container(name)
        print("Final filesystem passed", flush=True)

    config = json.loads(checked("image", "inspect", "--format", "{{json .Config}}", image_id))
    if (
        "STUDIO_PROFILE=production" not in config.get("Env", [])
        or config.get("Cmd") != ["python", "-m", "workflow_studio_server.hosted"]
        or config.get("User") != "10001:10001"
    ):
        raise ImageCheckError("Expected the non-root production Studio target.")
    image_platform = checked(
        "image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", image_id
    ).strip()
    modules = [name.removesuffix(".py").replace("/", ".") for name in PRODUCTION_EXCLUSIONS]
    startup = _runtime_probe(
        image_id,
        "python",
        "-I",
        "-c",
        RUNTIME_PROBE,
        json.dumps(modules),
    )
    if startup.returncode:
        raise ImageCheckError("Hosted imports, pack validation or installed runtime checks failed.")
    runtime = json.loads(startup.stdout)
    machine = runtime["machine"]
    architecture = {"aarch64": "arm64", "x86_64": "amd64"}.get(machine, machine)
    if f"{runtime['os']}/{architecture}" != image_platform:
        raise ImageCheckError("The runtime platform did not match the image metadata.")
    print(
        f"{image_platform}: {runtime['wheels']} compatible wheels, "
        f"{runtime['native_extensions']} native extensions, {runtime['ui_files']} static UI files",
        flush=True,
    )
    refusal = _runtime_probe(
        image_id,
        "python",
        "-m",
        "workflow_studio_server.hosted",
        options=("--env", "STUDIO_SIGN_IN_MODE=local"),
    )
    if (
        refusal.returncode != 1
        or "invalid_profile_setting:" not in refusal.stderr
        or "STUDIO_SIGN_IN_MODE" not in refusal.stderr
    ):
        raise ImageCheckError("The production entry point did not refuse local sign-in.")
    print("Hosted imports, pack validation and named startup refusal passed", flush=True)

    broker_refusal = _runtime_probe(
        image_id,
        "python",
        "-m",
        "workflow_studio_server.broker.service",
        options=("--env", "BROKER_PROFILE=production", "--env", "BROKER_MODEL_ADAPTER=scripted"),
    )
    if (
        broker_refusal.returncode != 2
        or "broker_setting_invalid:" not in broker_refusal.stderr
        or "BROKER_MODEL_ADAPTER" not in broker_refusal.stderr
    ):
        raise ImageCheckError("The shared broker entry point did not refuse the scripted model.")
    print("Shared broker image passed health, anonymous refusal and startup refusal", flush=True)

    harness = ROOT / "scripts/production_pricing_case_smoke.py"
    if not harness.is_file():
        raise ImageCheckError("The production Pricing v2 case smoke harness is missing.")
    target = "/app/production_pricing_case_smoke.py"
    cases = _runtime_probe(
        image_id,
        "python",
        "-I",
        target,
        options=("--mount", f"type=bind,source={harness},target={target},readonly"),
    )
    if cases.returncode:
        raise ImageCheckError("The installed Pricing v2 analyst and activation case smoke failed.")
    try:
        report = json.loads(cases.stdout)
        steps = {step["step"]: step for step in report["steps"]}
        certified = steps["activated"]["certification"] == "required"
        passed = report["passed"] is True and all(
            steps[name]["ok"] is True
            for name in (
                "packs-validated",
                "shipped-parts-approved",
                "analyst-cases-pass",
                "changed-expectation-fails",
                "unrecorded-request-fails",
                "activated",
            )
        )
    except (ValueError, TypeError, KeyError):
        raise ImageCheckError("The installed Pricing v2 case smoke report is incomplete.") from None
    if not (certified and passed):
        raise ImageCheckError("The case smoke did not prove production-profile activation.")
    print("Pricing v2 analyst cases and activation passed with required certification", flush=True)
    print(f"Production image qualification passed for {image_platform}, local image ID {image_id}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--image-id", required=True, help="Immutable Docker image ID from --iidfile"
    )
    args = parser.parse_args()
    if not LOCAL_ID.fullmatch(args.image_id):
        parser.error("Use the full sha256 Docker image ID.")
    try:
        check_image(args.image_id)
    except (ImageCheckError, subprocess.TimeoutExpired) as error:
        parser.exit(
            1,
            f"Production image check failed: {error if isinstance(error, ImageCheckError) else 'command timed out'}\n",
        )


if __name__ == "__main__":
    main()
