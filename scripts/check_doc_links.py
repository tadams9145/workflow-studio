"""Check that every relative link in the repository's Markdown documents resolves.

    python scripts/check_doc_links.py [--include PREFIX ...] [--exclude PREFIX ...]

It reads the files git tracks, so a link to an ignored or untracked file is a broken link
on every other checkout. A link is broken when its file or folder is not tracked, or when
its `#fragment` names a heading its Markdown target does not have. Web addresses are not
fetched: the check is offline and makes no call. Fenced code and inline code are skipped.
It prints each broken link as `file:line: target (reason)` and exits 1 if there is one.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]

# Records of build runs: their text is captured tool output, not documents a person follows.
DEFAULT_EXCLUDE = ("docs/security/evidence/", "provenance/")

_FENCE = re.compile(r"^\s*(`{3,}|~{3,})")
_INLINE_CODE = re.compile(r"(`+)(?:(?!\1).)+?\1")
_INLINE_LINK = re.compile(
    r"!?\[(?:[^\[\]]|\[[^\]]*\])*\]\(\s*(<[^>]*>|[^()\s]*(?:\([^()\s]*\)[^()\s]*)*)"
)
_REFERENCE = re.compile(r"^\s{0,3}\[[^\]]+\]:\s*(<[^>]*>|\S+)")
_HEADING = re.compile(r"^\s{0,3}(#{1,6})\s+(.*?)\s*#*\s*$")
_EXPLICIT_ID = re.compile(r'<a\s+(?:id|name)="([^"]+)"')
# A line of a file, as the repository's host links one: `file.py#L12` or `file.py#L12-L20`.
_LINE_ANCHOR = re.compile(r"^L\d+(?:-L\d+)?$")


@dataclass(frozen=True)
class Link:
    source: str
    line: int
    target: str


# Folders that hold tools' output and caches, never documents. `disk_files` skips them.
_NOT_SOURCE = {".git", "node_modules", ".venv", ".demo-tmp", "dist", "build", "__pycache__"}


def git_files(root: Path = ROOT) -> list[str]:
    """The files git tracks. Spawns git, so the command line uses it and the tests do not."""
    listing = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "--cached"],
        check=True,
        capture_output=True,
    ).stdout.decode()
    return sorted(name for name in listing.split("\0") if name and (root / name).is_file())


def disk_files(root: Path = ROOT) -> list[str]:
    """The files on disk outside tool output, for callers that may not start a process."""
    found: list[str] = []
    pending = [root]
    while pending:
        folder = pending.pop()
        for entry in folder.iterdir():
            if entry.name in _NOT_SOURCE or entry.name.endswith("_cache"):
                continue
            if entry.is_symlink():
                continue
            if entry.is_dir():
                pending.append(entry)
            elif entry.is_file():
                found.append(entry.relative_to(root).as_posix())
    return sorted(found)


def markdown(files: Iterable[str]) -> list[str]:
    return sorted(name for name in files if name.endswith(".md"))


def with_folders(files: Iterable[str]) -> set[str]:
    names = set(files)
    folders: set[str] = set()
    for name in names:
        folders.update(str(parent) for parent in PurePosixPath(name).parents if str(parent) != ".")
    return names | folders


def slug(heading: str) -> str:
    """GitHub's anchor for a heading: lower case, punctuation dropped, spaces to hyphens."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", heading)
    text = re.sub(r"[`*_]", "", text).strip().lower()
    text = re.sub(r"[^\w\- ]", "", text)
    return text.replace(" ", "-")


def anchors(text: str) -> set[str]:
    found: set[str] = set()
    counts: dict[str, int] = {}
    fenced: str | None = None
    for line in text.splitlines():
        fence = _FENCE.match(line)
        if fence:
            marker = fence.group(1)[0]
            fenced = None if fenced == marker else (fenced or marker)
            continue
        if fenced:
            continue
        heading = _HEADING.match(line)
        if heading:
            base = slug(heading.group(2))
            seen = counts.get(base, 0)
            counts[base] = seen + 1
            found.add(base if seen == 0 else f"{base}-{seen}")
        found.update(_EXPLICIT_ID.findall(line))
    return found


def links(source: str, text: str) -> Iterable[Link]:
    fenced: str | None = None
    for number, raw in enumerate(text.splitlines(), start=1):
        fence = _FENCE.match(raw)
        if fence:
            marker = fence.group(1)[0]
            fenced = None if fenced == marker else (fenced or marker)
            continue
        if fenced:
            continue
        line = _INLINE_CODE.sub(lambda match: " " * len(match.group(0)), raw)
        targets = [match.group(1) for match in _INLINE_LINK.finditer(line)]
        reference = _REFERENCE.match(line)
        if reference:
            targets.append(reference.group(1))
        for target in targets:
            yield Link(source, number, target.strip("<>"))


def _skip(target: str) -> bool:
    return (
        not target
        or re.match(r"^[a-zA-Z][a-zA-Z0-9+.-]*:", target) is not None
        or target.startswith("//")
    )


def problems(root: Path, files: Sequence[str], known: set[str]) -> list[str]:
    """Each broken link in `files`, which are paths under `root`. `known` holds every file and
    folder a link may name, as `with_folders` returns them."""
    cache: dict[str, set[str]] = {}

    def headings(name: str) -> set[str]:
        if name not in cache:
            cache[name] = anchors((root / name).read_text(encoding="utf-8", errors="replace"))
        return cache[name]

    found: list[str] = []
    for source in files:
        text = (root / source).read_text(encoding="utf-8", errors="replace")
        for link in links(source, text):
            target = link.target
            if _skip(target):
                continue
            path, _, fragment = target.partition("#")
            path = unquote(path.split("?", 1)[0])
            if path.startswith("/"):
                resolved = PurePosixPath(path.lstrip("/"))
            else:
                resolved = PurePosixPath(source).parent / path if path else PurePosixPath(source)
            parts: list[str] = []
            outside = False
            for part in resolved.parts:
                if part == "..":
                    if not parts:
                        outside = True
                        break
                    parts.pop()
                elif part != ".":
                    parts.append(part)
            where = f"{source}:{link.line}: {target}"
            if outside:
                found.append(f"{where} (leaves the repository)")
                continue
            name = "/".join(parts)
            if name and name not in known:
                found.append(f"{where} (no such tracked file or folder)")
                continue
            if _LINE_ANCHOR.match(fragment):
                continue
            if fragment and name.endswith(".md") or (fragment and not path):
                destination = name or source
                if destination.endswith(".md") and unquote(fragment).lower() not in headings(
                    destination
                ):
                    found.append(f"{where} (no heading #{fragment} in {destination})")
    return found


def select(
    files: Iterable[str],
    include: Sequence[str],
    exclude: Sequence[str],
) -> list[str]:
    return [
        name
        for name in files
        if (not include or any(name.startswith(prefix) for prefix in include))
        and not any(name.startswith(prefix) for prefix in exclude)
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--include", action="append", default=[], metavar="PREFIX")
    parser.add_argument(
        "--exclude", action="append", default=list(DEFAULT_EXCLUDE), metavar="PREFIX"
    )
    arguments = parser.parse_args(argv)
    tracked = git_files()
    files = select(markdown(tracked), arguments.include, arguments.exclude)
    broken = problems(ROOT, files, with_folders(tracked))
    for line in broken:
        print(line)
    print(f"{len(files)} documents checked, {len(broken)} broken links", file=sys.stderr)
    return 1 if broken else 0


if __name__ == "__main__":
    raise SystemExit(main())
