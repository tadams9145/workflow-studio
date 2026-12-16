"""Bind the Linux gate's filtered export to Git and provide the pinned upgrade sources.

The launcher writes only a summary of Git metadata and the verified UAT package subset.
Its read-only input mount stays outside both the repository and the evidence directory.
The host side requires only Python 3.9 and local Git objects.
"""

from __future__ import annotations

import hashlib
import io
import json
import os
import re
import stat
import subprocess
import sys
import tarfile
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING or __package__:
    from scripts import gate_support as gate
else:
    import gate_support as gate

UAT = "8fd9cc2e4a316301e0eb1dabf011248db887860d"
SOURCES = tuple(f"packages/workflow-studio-{p}/src" for p in ("sdk", "server", "synthetic"))
# Sorted paths and file bytes, independent of the Git version, tar headers and creation time.
UAT_FILES_SHA256 = "d414c7ceed06e36e3bb70196fcfb2ecec8bf2fadb8ff327f65145e40cf00089c"


def receipt(commit: str, tree: str, entries: list[str]) -> dict[str, str]:
    if not all(isinstance(v, str) and re.fullmatch("[0-9a-f]{40}", v) for v in (commit, tree)):
        raise ValueError("Invalid gate revision")
    rows = [
        (name, mode, oid)
        for mode, kind, oid, name in gate._tree_entries(entries)
        if kind == "blob" and not gate._restricted(name)
    ]
    if not rows:
        raise ValueError("Empty gate source index")
    payload = json.dumps([commit, tree, sorted(rows)], separators=(",", ":")).encode()
    return {
        "source_commit": commit,
        "source_tree": tree,
        "source_index_sha256": hashlib.sha256(payload).hexdigest(),
    }


def _files(root: Path, directory: Path) -> list[str]:
    """Recreate Git blob IDs from the export without following links or reading build outputs."""
    entries = []
    for path in directory.iterdir():
        name = path.relative_to(root).as_posix()
        if gate._restricted(name) or gate.credential_name(name):
            raise ValueError("Unexpected protected path in gate export")
        mode = path.lstat().st_mode
        if stat.S_ISLNK(mode):
            kind, data = "120000", os.fsencode(os.readlink(path))
        elif stat.S_ISDIR(mode):
            if name not in {".demo-tmp", ".venv", "studio-ui/dist", "studio-ui/node_modules"} and (
                path.name != "__pycache__" and not re.fullmatch(r"\.[^/]+_cache", name)
            ):
                entries.extend(_files(root, path))
            continue
        elif stat.S_ISREG(mode):
            if name == "studio-ui/tsconfig.tsbuildinfo":
                continue
            kind = "100755" if mode & stat.S_IXUSR else "100644"
            data = path.read_bytes()
        else:
            raise ValueError("Unexpected file type in gate export")
        # Git's object identity is SHA-1. The independent aggregate above is SHA-256.
        blob = hashlib.sha1(b"blob %d\0" % len(data) + data, usedforsecurity=False)
        entries.append(f"{kind} blob {blob.hexdigest()}\t{name}")
    return entries


def toolchain_image(inputs: Path) -> str:
    """Use the ID written by this build, independently of any local image tag."""
    iid = inputs / "toolchain.iid"
    if iid.is_file() and not iid.is_symlink():
        match = re.fullmatch(rb"(sha256:[0-9a-f]{64})\n?", iid.read_bytes())
        if match:
            return match[1].decode("ascii")
    raise ValueError("Missing or invalid gate toolchain image ID")


def archive_evidence(root: Path, inputs: Path) -> dict[str, str]:
    expected = json.loads((inputs / "source.json").read_bytes())
    if (
        os.path.lexists(root / ".git")
        or not isinstance(expected, dict)
        or set(expected) != {"source_commit", "source_tree", "source_index_sha256"}
    ):
        raise ValueError("Expected an isolated gate export")
    observed = receipt(expected["source_commit"], expected["source_tree"], _files(root, root))
    if observed != expected:
        raise ValueError("The exported files differ from the launcher's checked Git tree")
    return {**observed, "image": toolchain_image(inputs), "image_role": "gate_toolchain"}


def historical_files(data: bytes) -> dict[str, bytes]:
    """Validate every member and the complete content pin before writing any baseline file."""
    files = {}
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as archive:
        for item in archive:
            if gate._member_problem(item):
                raise ValueError("Unexpected UAT-3 archive member")
            if item.isdir():
                continue
            if (
                not item.isfile()
                or item.name in files
                or ".." in Path(item.name).parts
                or Path(item.name).as_posix() != item.name
                or not any(item.name.startswith(prefix + "/") for prefix in SOURCES)
            ):
                raise ValueError("Expected ordinary UAT-3 package sources")
            stream = archive.extractfile(item)
            if stream is None:
                raise ValueError("Unreadable UAT-3 package source")
            files[item.name] = stream.read()
    digest = hashlib.sha256()
    for name in sorted(files):
        digest.update(name.encode() + b"\0" + hashlib.sha256(files[name]).digest())
    if digest.hexdigest() != UAT_FILES_SHA256:
        raise ValueError("The upgrade sources differ from the pinned UAT-3 package files")
    return files


def baseline(root: Path, cache: Path) -> dict[str, bytes] | None:
    """Use the approved local object, or a checked offline copy in shallow checkouts."""

    def git(*args: str) -> bytes:
        return subprocess.run(
            ["git", "--no-replace-objects", f"--git-dir={root / '.git'}", *args],
            cwd=root,
            check=True,
            timeout=30,
            env={**os.environ, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1"},
            capture_output=True,
        ).stdout

    try:
        tag = git("rev-parse", "--verify", "--quiet", "refs/tags/uat-3^{commit}")
    except subprocess.CalledProcessError as error:
        if error.returncode != 1:
            raise
    else:
        if tag.decode().strip() != UAT:
            raise RuntimeError("UAT-3 no longer matches the approved baseline")
    try:
        git("cat-file", "-e", UAT + "^{commit}")
    except subprocess.CalledProcessError:
        source = cache / "uat-3.tar"
        if not source.is_file() or source.is_symlink():
            return None
        data = source.read_bytes()
    else:
        data = git("archive", "--format=tar", UAT, "--", *SOURCES)
    return historical_files(data)


def prepare(root: Path, commit: str, inputs: Path, cache: Path) -> None:
    tree = gate._git(root, "rev-parse", "--verify", commit + "^{tree}").decode().strip()
    source = receipt(commit, tree, gate._listing(root, commit))
    inputs.mkdir()
    (inputs / "source.json").write_text(json.dumps(source))
    files = baseline(root, cache)
    if files is not None:
        # Only attested file bodies cross the boundary, never cached tar metadata or padding.
        with tarfile.open(inputs / "uat-3.tar", mode="w:") as archive:
            for name, body in sorted(files.items()):
                member = tarfile.TarInfo(name)
                member.size = len(body)
                archive.addfile(member, io.BytesIO(body))


if __name__ == "__main__":
    if len(sys.argv) == 3 and sys.argv[1] == "--image-id":
        print(toolchain_image(Path(sys.argv[2])))
    else:
        prepare(Path.cwd(), sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]))
