"""Render the Markdown guides under docs/guides/ as static pages for the Studio to serve.

    python scripts/build_guides.py --output studio-ui/dist/guides [--check]

The pages are plain HTML and one style sheet: no script, no inline style, no remote file, so
the Studio's content policy lets them load. The renderer knows only the Markdown the guides
use (headings, paragraphs, flat lists, tables, fenced code, code spans, bold and links) and
stops with an error on anything else, so a later edit cannot quietly produce a broken page.
Nothing the author writes becomes markup. A link between guides becomes a link between pages.
A link to another document in the repository, which a reader of the Studio cannot open,
becomes its text followed by the path. A link to nothing is an error.

`--check` compares the pages already in the output folder with what the guides produce and
exits 1 on a difference, without writing.
"""

from __future__ import annotations

import argparse
import html
import json
import posixpath
import re
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GUIDES = ROOT / "docs/guides"
INDEX_SOURCE = "README.md"
SUFFIX = " · Workflow Studio guides"


class GuideError(ValueError):
    """The guides hold something the renderer will not turn into a page."""


_CODE = re.compile(r"(`+)(.+?)\1")
_LINK = re.compile(r"\[([^\[\]]+)\]\(([^\s)]*(?:\([^\s)]*\)[^\s)]*)*)\)")
_BOLD = re.compile(r"\*\*(.+?)\*\*")
_FENCE = re.compile(r"^```\s*([A-Za-z0-9_+-]*)\s*$")
_HEADING = re.compile(r"^(#{1,4})\s+(.+?)\s*$")
_BULLET = re.compile(r"^[-*]\s+(.*)$")
_NUMBER = re.compile(r"^\d+\.\s+(.*)$")
_SEPARATOR = re.compile(r"^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$")
_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.-]*):")


def page_name(source: str) -> str:
    """The page a guide becomes: README.md is the index."""
    return "index.html" if source == INDEX_SOURCE else source.removesuffix(".md") + ".html"


def slug(text: str) -> str:
    text = re.sub(r"[`*_]", "", text).strip().lower()
    return re.sub(r"[^\w\- ]", "", text).replace(" ", "-")


def _escape(text: str) -> str:
    return html.escape(text, quote=True)


def _bold(text: str) -> str:
    return _BOLD.sub(lambda match: f"<strong>{match.group(1)}</strong>", _escape(text))


def _target(label: str, target: str, source: str, known: set[str], check_repository: bool) -> str:
    scheme = _SCHEME.match(target)
    if scheme and scheme.group(1).lower() not in {"http", "https"}:
        raise GuideError(f"{source}: the scheme {scheme.group(1)!r} is not allowed in {target}")
    if scheme:
        return f'<a href="{_escape(target)}" rel="noopener noreferrer">{_bold(label)}</a>'
    path, _, fragment = target.partition("#")
    if not path:
        return f'<a href="#{_escape(fragment)}">{_bold(label)}</a>'
    resolved = posixpath.normpath(posixpath.join("docs/guides", path))
    name = posixpath.relpath(resolved, "docs/guides")
    if resolved.startswith("docs/guides/") and "/" not in name:
        if name not in known:
            raise GuideError(f"{source}: {target} is not a guide")
        href = page_name(name) + (f"#{fragment}" if fragment else "")
        return f'<a href="{_escape(href)}">{_bold(label)}</a>'
    if resolved.startswith("..") or (check_repository and not (ROOT / resolved).exists()):
        raise GuideError(f"{source}: {target} names nothing in the repository")
    return f"{_bold(label)} (<code>{_escape(resolved)}</code>)"


def inline(text: str, source: str, known: set[str], check_repository: bool = True) -> str:
    def marks(segment: str) -> str:
        out, position = [], 0
        for match in _LINK.finditer(segment):
            out.append(_bold(segment[position : match.start()]))
            out.append(_target(match.group(1), match.group(2), source, known, check_repository))
            position = match.end()
        out.append(_bold(segment[position:]))
        return "".join(out)

    out, position = [], 0
    for match in _CODE.finditer(text):
        out.append(marks(text[position : match.start()]))
        out.append(f"<code>{_escape(match.group(2))}</code>")
        position = match.end()
    out.append(marks(text[position:]))
    return "".join(out)


def _cells(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def render(
    text: str, source: str, known: set[str], check_repository: bool = True
) -> tuple[str, str]:
    """The page title and body HTML of one guide."""

    def text_of(value: str) -> str:
        return inline(value, source, known, check_repository)

    lines = text.splitlines()
    blocks: list[str] = []
    seen: dict[str, int] = {}
    title = ""
    paragraph: list[str] = []
    items: list[str] = []
    kind = ""
    index = 0

    def flush_paragraph() -> None:
        if paragraph:
            blocks.append(f"<p>{text_of(' '.join(paragraph))}</p>")
            paragraph.clear()

    def flush_list() -> None:
        nonlocal kind
        if items:
            blocks.append(f"<{kind}>{''.join(f'<li>{item}</li>' for item in items)}</{kind}>")
            items.clear()
            kind = ""

    def fail(message: str) -> GuideError:
        return GuideError(f"{source}:{index + 1}: {message}")

    while index < len(lines):
        line = lines[index]
        fence = _FENCE.match(line)
        if fence:
            flush_paragraph()
            flush_list()
            code: list[str] = []
            index += 1
            while index < len(lines) and lines[index].strip() != "```":
                code.append(lines[index])
                index += 1
            if index >= len(lines):
                raise fail("a code block is never closed")
            language = f' class="language-{fence.group(1)}"' if fence.group(1) else ""
            body = _escape("\n".join(code))
            blocks.append(f'<pre tabindex="0"><code{language}>{body}</code></pre>')
        elif not line.strip():
            flush_paragraph()
            flush_list()
        elif line.startswith(("<", ">", "![")) or line.startswith(("  -", "  *", "  1")):
            raise fail("raw HTML, quotes, images and nested lists are not supported")
        elif heading := _HEADING.match(line):
            flush_paragraph()
            flush_list()
            level, label = len(heading.group(1)), heading.group(2)
            if level == 1 and title:
                raise fail("a guide has one top-level heading")
            title = title or re.sub(r"[`*]", "", label)
            base = slug(label)
            count = seen.get(base, 0)
            seen[base] = count + 1
            identifier = base if count == 0 else f"{base}-{count}"
            blocks.append(f'<h{level} id="{_escape(identifier)}">{text_of(label)}</h{level}>')
        elif line.startswith("|") and index + 1 < len(lines) and _SEPARATOR.match(lines[index + 1]):
            flush_paragraph()
            flush_list()
            header = _cells(line)
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and lines[index].startswith("|"):
                row = _cells(lines[index])
                if len(row) != len(header):
                    raise fail("a table row has a different number of cells from its header")
                rows.append(row)
                index += 1
            index -= 1
            head = "".join(f'<th scope="col">{text_of(cell)}</th>' for cell in header)
            body = "".join(
                "<tr>" + "".join(f"<td>{text_of(cell)}</td>" for cell in row) + "</tr>"
                for row in rows
            )
            blocks.append(f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")
        elif (bullet := _BULLET.match(line)) or (number := _NUMBER.match(line)):
            flush_paragraph()
            wanted = "ul" if bullet else "ol"
            if kind and kind != wanted:
                flush_list()
            kind = wanted
            match = bullet or number
            assert match is not None
            items.append(text_of(match.group(1)))
        elif items and line.startswith("   "):
            items[-1] += " " + text_of(line.strip())
        else:
            flush_list()
            paragraph.append(line.strip())
        index += 1
    flush_paragraph()
    flush_list()
    return title, "\n".join(blocks)


# The pages wear the Studio's colours, fonts and four type sizes. They hold no script, so they
# cannot follow the Studio's theme choice: they are dark unless the operating system asks for
# light. The values are a copy of DESIGN.md's, so the image builds the pages without it; the
# palette test keeps them equal.
PAGE_PALETTE = """/* DESIGN.md's palette and type as scripts/design_tokens.py page_tokens() renders them;
   studio_tests/test_generated_page_palette.py keeps this copy equal to it. */
:root {
  color-scheme: dark;
  --foreground: #f5f5f5;
  --muted: #b8b8b8;
  --focus: #6aa5ff;
  --background: #171717;
  --surface: #262626;
  --chrome: #262626;
  --subtle: #2b2b2b;
  --border: #2e2e2e;
  --studio-font-sans:
    system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif;
  --studio-font-mono: "SFMono-Regular", Consolas, "Liberation Mono", monospace;
  --type-title-size: 1.25rem;
  --type-title-weight: 500;
  --type-title-leading: 1.2;
  --type-title-tracking: -0.01em;
  --type-section-size: 1rem;
  --type-section-weight: 500;
  --type-section-leading: 1.3;
  --type-section-tracking: 0em;
  --type-body-size: 0.875rem;
  --type-body-weight: 400;
  --type-body-leading: 1.45;
  --type-body-tracking: 0em;
  --type-meta-size: 0.75rem;
  --type-meta-weight: 400;
  --type-meta-leading: 1.35;
  --type-meta-tracking: 0em;
  --radius-control: 0.5rem;
}
@media (prefers-color-scheme: light) {
  :root {
    color-scheme: light;
    --foreground: #1f1f1f;
    --muted: #5e5e5e;
    --focus: #2a60bc;
    --background: #f5f5f5;
    --surface: #ffffff;
    --chrome: #fafafa;
    --subtle: #efefef;
    --border: #e3e3e3;
  }
}
@media (prefers-contrast: more) {
  :root {
    --border: #8a8a8a;
  }
}
@media (prefers-contrast: more) and (prefers-color-scheme: light) {
  :root {
    --border: #757575;
  }
}
"""
RULES = """*{box-sizing:border-box}
body{margin:0;color:var(--foreground);background:var(--background);
font-family:var(--studio-font-sans);font-size:var(--type-body-size);
line-height:var(--type-body-leading);font-optical-sizing:auto}
header,main{max-width:860px;margin:auto;padding:16px 24px}header{padding-bottom:0}
header p{margin:0;color:var(--muted);font-size:var(--type-meta-size);
line-height:var(--type-meta-leading)}nav{margin-top:4px}
main{padding-bottom:48px}
h1{margin:24px 0 12px;font-size:var(--type-title-size);font-weight:var(--type-title-weight);
line-height:var(--type-title-leading);letter-spacing:var(--type-title-tracking)}
h2{margin:2em 0 8px;font-size:var(--type-section-size);font-weight:var(--type-section-weight);
line-height:var(--type-section-leading);letter-spacing:var(--type-section-tracking)}
h3,h4{margin:1.5em 0 4px;font-size:var(--type-body-size);font-weight:500;
line-height:var(--type-body-leading)}
p,li{max-width:78ch}a{color:var(--focus)}
a:focus-visible,pre:focus-visible,.skip:focus-visible{outline:2px solid var(--focus);
outline-offset:2px}
.skip{position:absolute;left:-999px;top:0;padding:8px 12px;border-radius:var(--radius-control);
background:var(--surface)}
.skip:focus{left:8px;top:8px;z-index:1}
code{padding:1px 4px;border-radius:4px;background:var(--subtle);
font-family:var(--studio-font-mono);font-size:var(--type-meta-size);overflow-wrap:anywhere}
:is(h1,h2,h3,h4) code{font-size:inherit}
pre{padding:12px 16px;overflow-x:auto;border:1px solid var(--border);
border-radius:var(--radius-control);background:var(--chrome);font-size:var(--type-meta-size);
line-height:var(--type-meta-leading)}pre code{padding:0;background:none;overflow-wrap:normal}
table{width:100%;margin:16px 0;border-collapse:collapse;background:var(--surface)}
th,td{padding:8px 12px;border:1px solid var(--border);text-align:left;vertical-align:top;
overflow-wrap:anywhere}th{background:var(--subtle);font-weight:500}
@media(max-width:480px){header,main{padding-left:16px;padding-right:16px}}
@media(prefers-contrast:more){a:focus-visible,pre:focus-visible,.skip:focus-visible{
outline-width:3px}}
@media(forced-colors:active){pre,table,th,td,code{border-color:CanvasText}}
"""
CSS = PAGE_PALETTE + RULES


def _shell(source: str, title: str, body: str, guides: dict[str, str]) -> str:
    here = page_name(source)
    current = ' aria-current="page"'
    links = " · ".join(
        f'<a href="{page_name(name)}"{current if page_name(name) == here else ""}>'
        f"{_escape(label)}</a>"
        for name, label in guides.items()
    )
    named = "All guides" if source == INDEX_SOURCE else title
    return (
        "<!doctype html>\n"
        '<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        f"<title>{_escape(named)}{SUFFIX}</title>"
        '<link rel="stylesheet" href="guides.css"></head>\n'
        '<body><a class="skip" href="#content">Skip to the guide</a>\n'
        "<header><p>Workflow Studio · synthetic data only</p>"
        f'<nav aria-label="Guides"><a href="../index.html">Open Studio</a> · {links}</nav></header>\n'
        f'<main id="content">\n{body}\n</main></body></html>\n'
    )


def documents(directory: Path = GUIDES, check_repository: bool = True) -> dict[str, str]:
    """Every file of the output folder, by name."""
    sources = sorted(path.name for path in directory.glob("*.md"))
    if INDEX_SOURCE not in sources:
        raise GuideError(f"{directory} has no {INDEX_SOURCE}")
    known = set(sources)
    rendered = {
        name: render((directory / name).read_text(encoding="utf-8"), name, known, check_repository)
        for name in sources
    }
    for name, (title, _) in rendered.items():
        if not title:
            raise GuideError(f"{name}: the guide has no top-level heading")
    navigation = {
        name: ("All guides" if name == INDEX_SOURCE else rendered[name][0].split(":")[0])
        for name in sources
    }
    pages = {"guides.css": CSS}
    for name, (title, body) in rendered.items():
        pages[page_name(name)] = _shell(name, title, body, navigation)
    problems = _unresolved(pages)
    if problems:
        raise GuideError("; ".join(problems))
    return pages


def _unresolved(pages: dict[str, str]) -> list[str]:
    ids = {
        name: set(re.findall(r'\bid="([^"]+)"', text))
        for name, text in pages.items()
        if name.endswith(".html")
    }
    problems = []
    for name, text in pages.items():
        for href in re.findall(r'href="([^"#][^"]*|#[^"]*)"', text):
            if href.startswith(("../", "guides.css", "http")):
                continue
            target, _, fragment = href.partition("#")
            page = target or name
            if page not in ids or (fragment and fragment not in ids[page]):
                problems.append(f"{name} links to {href}")
    return problems


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--check", action="store_true", help="Read-only drift check")
    parser.add_argument(
        "--skip-repository-links",
        action="store_true",
        help="Do not look for the other documents the guides link to; for the image build, "
        "which holds none of them",
    )
    args = parser.parse_args(argv)
    try:
        generated = documents(check_repository=not args.skip_repository_links)
    except GuideError as error:
        print(f"The guides cannot be built: {error}", file=sys.stderr)
        return 2
    if args.check:
        drift = [
            name
            for name, text in generated.items()
            if not (args.output / name).is_file()
            or (args.output / name).read_text(encoding="utf-8") != text
        ]
        drift.extend(
            sorted(
                str(path.relative_to(args.output))
                for path in args.output.rglob("*")
                if path.is_file() and path.relative_to(args.output).as_posix() not in generated
            )
        )
        print(json.dumps({"schema_version": 1, "drift": drift, "files": len(generated)}))
        return 1 if drift else 0
    if args.output.exists() and (args.output.is_symlink() or any(args.output.iterdir())):
        parser.error("Choose a new or empty directory; existing pages are preserved.")
    args.output.mkdir(parents=True, exist_ok=True)
    for name, text in generated.items():
        (args.output / name).write_text(text, encoding="utf-8")
    print(json.dumps({"files": sorted(generated), "output": str(args.output)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
