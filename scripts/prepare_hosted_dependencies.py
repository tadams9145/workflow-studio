"""Omit non-runtime material from two hash-locked hosted dependencies."""

import argparse
import ast
import base64
import csv
import hashlib
import io
import re
import shutil
import sysconfig
import tokenize
from email.parser import BytesParser
from pathlib import Path, PurePosixPath

# Relative to site-packages. Only the production copy of the hosted environment
# uses this list. Developer wheels and the default tester image keep their tools.
PRODUCTION_EXCLUSIONS = (
    "workflow_studio_server/server.py",
    "workflow_studio_server/demo_identities.py",
    "workflow_studio_server/developer.py",
    "workflow_studio_server/developer_tools.py",
    "workflow_studio_server/offline.py",
    # The synthetic data package (06-SPECS section 12): its distribution is uninstalled from the
    # production copy, and nothing of it may be left.
    "workflow_studio_synthetic",
    "workflow_studio_server/mock_source",
    "workflow_studio_server/pricing_v2/cases.py",
    "workflow_studio_server/pricing_v2/fixture_source.py",
    "workflow_studio_sdk/cli.py",
)


def production_excluded(name: str) -> bool:
    """Recognize package payloads whether installed, compiled or in an archive."""
    parts = PurePosixPath(name).parts
    if not parts:
        return False
    if parts[-1] == "workflow-studio":
        return True
    for index, part in enumerate(parts):
        if part in {"workflow_studio_server", "workflow_studio_sdk", "workflow_studio_synthetic"}:
            relative = [piece for piece in parts[index:] if piece != "__pycache__"]
            if relative[-1].endswith((".pyc", ".pyo", ".so")):
                relative[-1] = relative[-1].split(".", 1)[0] + ".py"
            path = "/".join(relative)
            return any(
                path == excluded
                or path.startswith(excluded + "/")
                or (
                    excluded.endswith(".py") and path.startswith(excluded.removesuffix(".py") + "/")
                )
                for excluded in PRODUCTION_EXCLUSIONS
            )
    return False


def record_fields(content: bytes) -> list[str]:
    digest = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).decode().rstrip("=")
    return [f"sha256={digest}", str(len(content))]


def installed_file(
    site: Path, distribution: str, relative: str, expected_sha256: str
) -> tuple[Path, bytes, Path, list[list[str]], int]:
    path = site / relative
    content = path.read_bytes()
    if hashlib.sha256(content).hexdigest() != expected_sha256:
        raise ValueError(f"Unexpected installed payload for {distribution}")

    record = site / f"{distribution}.dist-info/RECORD"
    with record.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle))
    indices = [index for index, row in enumerate(rows) if row and row[0] == relative]
    if len(indices) != 1 or rows[indices[0]][1:] != record_fields(content):
        raise ValueError(f"Installed RECORD did not verify for {distribution}")
    return path, content, record, rows, indices[0]


def store(path: Path, record: Path, rows: list[list[str]], index: int, content: bytes) -> None:
    rows[index][1:] = record_fields(content)
    path.write_bytes(content)
    with record.open("w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(rows)


def without_comments(content: bytes) -> bytes:
    original = content.decode("utf-8")
    lines = original.splitlines(keepends=True)
    comments = [
        token
        for token in tokenize.tokenize(io.BytesIO(content).readline)
        if token.type == tokenize.COMMENT
    ]
    for token in reversed(comments):
        line, start = token.start
        _, end = token.end
        if token.string.startswith(("#!", "# type:")) or re.search(
            r"coding[:=]|copyright|licen[cs]e|spdx|attribution|all rights reserved",
            token.string,
            re.IGNORECASE,
        ):
            continue
        lines[line - 1] = lines[line - 1][:start] + lines[line - 1][end:]
    revised = "".join(lines)
    if ast.dump(ast.parse(original, type_comments=True)) != ast.dump(
        ast.parse(revised, type_comments=True)
    ):
        raise ValueError("Removing comments changed the uvicorn AST")
    return revised.encode("utf-8")


def prepare(site: Path) -> None:
    uvicorn = installed_file(
        site,
        "uvicorn-0.55.0",
        "uvicorn/supervisors/multiprocess.py",
        "53541976227fec0b9ace2c7a5ce8f592ed0d8ff37f3c93c2a18baae9236365c2",
    )
    uvicorn_path, source, uvicorn_record, uvicorn_rows, uvicorn_index = uvicorn
    revised_source = without_comments(source)

    scramp = installed_file(
        site,
        "scramp-1.5.0",
        "scramp-1.5.0.dist-info/METADATA",
        "a20f0a5e80c958191f2a1448fe744344346c06380cedf9623240d76f35212e14",
    )
    metadata_path, metadata, scramp_record, scramp_rows, scramp_index = scramp
    headers, separator, description = metadata.partition(b"\n\n")
    if (
        not separator
        or not description
        or not (metadata_path.parent / "licenses/LICENSE").is_file()
    ):
        raise ValueError("Expected package description and standalone scramp license")
    revised_metadata = headers + separator
    parser = BytesParser()
    if list(parser.parsebytes(metadata).raw_items()) != list(
        parser.parsebytes(revised_metadata).raw_items()
    ):
        raise ValueError("Removing the description changed scramp metadata headers")

    store(uvicorn_path, uvicorn_record, uvicorn_rows, uvicorn_index, revised_source)
    store(metadata_path, scramp_record, scramp_rows, scramp_index, revised_metadata)
    for cached in (uvicorn_path.parent / "__pycache__").glob("multiprocess.*.pyc"):
        cached.unlink()


def prepare_production(site: Path) -> None:
    """Remove development payloads before the venv is copied into a fresh image."""
    for name in PRODUCTION_EXCLUSIONS:
        path = site / name
        if path.is_dir():
            shutil.rmtree(path)
        else:
            path.unlink(missing_ok=True)
    for package in (
        site / "workflow_studio_server",
        site / "workflow_studio_sdk",
    ):
        for cache in package.rglob("__pycache__"):
            shutil.rmtree(cache)

    # The tester has already removed the launcher. Remove its entry-point
    # declaration as well and keep the installed manifests truthful.
    for distribution in ("workflow_studio_server", "workflow_studio_sdk"):
        (metadata,) = site.glob(f"{distribution}-*.dist-info")
        entry_points = metadata / "entry_points.txt"
        if distribution == "workflow_studio_sdk":
            entry_points.unlink(missing_ok=True)
        record = metadata / "RECORD"
        with record.open(newline="", encoding="utf-8") as handle:
            rows = list(csv.reader(handle))
        with record.open("w", newline="", encoding="utf-8") as handle:
            csv.writer(handle).writerows(
                row for row in rows if not production_excluded(row[0]) and (site / row[0]).is_file()
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--production", action="store_true")
    args = parser.parse_args()
    site = Path(sysconfig.get_path("purelib"))
    if args.production:
        prepare_production(site)
    else:
        prepare(site)
