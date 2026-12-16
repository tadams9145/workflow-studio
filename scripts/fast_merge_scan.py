"""Compare every first-parent candidate tree using the pinned 6B scanner."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path, PurePosixPath
from tempfile import TemporaryDirectory

if __package__:
    from .fast_merge_reference import CLASSES, gate_module
else:
    from fast_merge_reference import CLASSES, gate_module

TRUSTED_6B = "1b21bf7573a94706419b85eeec50c97eadfa1841"
GIT_ENV = {
    "PATH": os.defpath,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_NO_LAZY_FETCH": "1",
    "GIT_NO_REPLACE_OBJECTS": "1",
}
SANDBOX = "/usr/bin/sandbox-exec"


def git(*args: str, cwd: Path) -> bytes:
    return subprocess.check_output(
        ["git", "--no-replace-objects", *args],
        cwd=cwd,
        env=GIT_ENV,
        stderr=subprocess.DEVNULL,
        timeout=60,
    )


def trusted_source(root: Path) -> bytes:
    return git("show", f"{TRUSTED_6B}:scripts/gate_support.py", cwd=root)


def git_common_dir(root: Path) -> Path:
    return Path(
        os.fsdecode(
            git("rev-parse", "--path-format=absolute", "--git-common-dir", cwd=root)
        ).strip()
    ).resolve()


def candidate_sandbox(root: Path, restricted: tuple[str, ...]) -> list[str]:
    """Deny reference-file and Git-store reads in candidate processes and their children."""
    if not os.access(SANDBOX, os.X_OK):
        raise ValueError("The candidate reference-read sandbox is unavailable.")
    common = git_common_dir(root)
    listing = git("worktree", "list", "--porcelain", "-z", cwd=root)
    checkouts = {root.resolve(), common.parent}
    checkouts.update(
        Path(os.fsdecode(field.removeprefix(b"worktree "))).resolve()
        for field in listing.split(b"\0")
        if field.startswith(b"worktree ")
    )
    paths = sorted(str(checkout / name) for checkout in checkouts for name in restricted)
    profile = (
        "(version 1)(allow default)(deny file-read* file-write* "
        f"(subpath {json.dumps(str(common))}) "
        + " ".join(f"(literal {json.dumps(path, ensure_ascii=False)})" for path in paths)
        + ")"
    )
    return [SANDBOX, "-p", profile]


def compare_reference(root: Path, revision: str, reference: Path, source: bytes) -> dict:
    error = {"result": "error", "classes": []}
    try:
        done = subprocess.run(
            [
                str(Path(sys.executable).resolve()),
                "-I",
                "-S",
                str(Path(__file__).with_name("fast_merge_reference.py").resolve()),
                str(root),
                revision,
                str(reference),
            ],
            input=source,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env=GIT_ENV,
            timeout=180,
        )
        result = json.loads(done.stdout)
        if (
            done.returncode == 0
            and isinstance(result, dict)
            and result.keys() == error.keys()
            and isinstance(result["classes"], list)
            and all(name in CLASSES for name in result["classes"])
            and (
                (result["result"] == "match" and result["classes"])
                or (result["result"] in ("clear", "error") and not result["classes"])
            )
        ):
            return result
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return error


def check_tree(gate, entries: list[str]) -> dict[str, tuple[str, str, str]]:
    parsed = {name: (mode, kind, sha) for mode, kind, sha, name in gate._tree_entries(entries)}
    if gate.tree_problems(entries) or any(gate.credential_name(path) for path in parsed):
        raise ValueError("A tree has a refused path, mode or credential name; no blobs read.")
    return parsed


def entry_map(gate, root: Path, revision: str) -> dict[str, tuple[str, str, str]]:
    raw = git("ls-tree", "-rtz", "--full-tree", revision, cwd=root)
    return check_tree(gate, raw.decode().rstrip("\0").split("\0") if raw else [])


def blob(reader, sha: str) -> bytes:
    data = reader.object(sha)
    if data is None:
        raise ValueError("Git did not return an expected blob.")
    return data


def check_links(gate, reader, tree: dict[str, tuple[str, str, str]]) -> None:
    for path, (mode, _, sha) in tree.items():
        if mode != "120000":
            continue
        target = blob(reader, sha).decode()
        resolved = gate.posixpath_join(PurePosixPath(path).parent, target)
        if (
            not target
            or target.startswith("/")
            or resolved == ".."
            or resolved.startswith("../")
            or resolved not in tree
            or tree[resolved][0] == "120000"
            or not gate.release_files([resolved])
            or gate.credential_name(resolved)
        ):
            raise ValueError("A tree link has an unsafe target.")


def secret_scan(gate, reader, tree, revision, out, env, run_secret) -> dict:
    with TemporaryDirectory(prefix="scan-", dir=out) as scratch:
        directory = Path(scratch)
        staged = directory / "release"
        for path in gate.release_files(tree):
            _, kind, sha = tree[path]
            if kind == "blob":
                target = staged / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(blob(reader, sha))
        config = staged / ".gitleaks.toml"
        code = run_secret(
            f"secret-{revision[:12]}",
            [
                "gitleaks",
                "dir",
                str(staged),
                "--redact=100",
                "--no-banner",
                "--exit-code",
                "23",
                *(["--config", str(config)] if config.is_file() else []),
            ],
            cwd=directory,
            env=env,
            quiet=True,
        )
    if code == 23:
        return {"result": "match", "classes": ["secret"]}
    return {"result": "error" if code else "clear", "classes": []}


def first_parent_trees(history: str, base: str) -> list[tuple[str, str]]:
    chain = [line.split() for line in reversed(history.splitlines())]
    parent = base
    result = []
    for revision, *parents in chain:
        if not parents or parents[0] != parent:
            raise ValueError("Use a base on HEAD's first-parent history before HEAD.")
        result.append((revision, parent))
        parent = revision
    if not result:
        raise ValueError("Use a base on HEAD's first-parent history before HEAD.")
    return result


def scan(root: Path, base: str, head: str, out: Path, env: dict[str, str], run_secret) -> int:
    source = trusted_source(root)
    gate = gate_module(source, root)
    # The protected file is held by the main checkout of this same repository.
    # The reference path is passed exclusively to the isolated comparison process.
    reference = git_common_dir(root).parent
    history = git("rev-list", "--first-parent", "--parents", head, f"^{base}", cwd=root)
    candidates = first_parent_trees(history.decode(), base)
    accepted = entry_map(gate, root, base)
    reports = []

    for revision, parent in candidates:
        identifier = {"result": "error", "classes": []}
        secret = {"result": "blocked", "classes": []}
        try:
            current = entry_map(gate, root, revision)
            if any(accepted.get(p) != current.get(p) for p in gate.RESTRICTED_PATHS):
                raise ValueError("A restricted path changed.")
            reader = gate.GitReader(root, revision)
            try:
                check_links(gate, reader, current)
                identifier = compare_reference(root, revision, reference, source)
                if identifier["result"] == "clear":
                    secret = {"result": "error", "classes": []}
                    secret = secret_scan(gate, reader, current, revision, out, env, run_secret)
            finally:
                reader.close()
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
        # Neither the original scanner's stdout nor any gitleaks diagnostics enter the receipt.
        reports.append(
            {"commit": revision, "parent": parent, "identifier": identifier, "secret": secret}
        )
        (out / "scans.json").write_text(json.dumps(reports, indent=2) + "\n")
    return int(
        any(row[key]["result"] != "clear" for row in reports for key in ("identifier", "secret"))
    )
