"""The guides render to static pages that the Studio can serve, with every link resolving."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from scripts import build_guides

ROOT = Path(__file__).resolve().parents[1]


def render(text: str, source: str = "analyst-guide.md") -> str:
    known = {"analyst-guide.md", "sdk-guide.md", "README.md"}
    return build_guides.render(text, source, known=known)[1]


def test_headings_get_stable_ids_and_the_first_is_the_title() -> None:
    title, body = build_guides.render(
        "# A guide\n\n## First steps\n\n## First steps\n", "x.md", known={"x.md"}
    )
    assert title == "A guide"
    assert '<h1 id="a-guide">A guide</h1>' in body
    assert '<h2 id="first-steps">First steps</h2>' in body
    assert '<h2 id="first-steps-1">First steps</h2>' in body


def test_paragraphs_lists_and_inline_marks() -> None:
    body = render("One **bold** and `code <b>` line\ncontinues.\n\n- a\n- b\n\n1. x\n2. y\n")
    assert (
        "<p>One <strong>bold</strong> and <code>code &lt;b&gt;</code> line continues.</p>" in body
    )
    assert "<ul><li>a</li><li>b</li></ul>" in body
    assert "<ol><li>x</li><li>y</li></ol>" in body


def test_tables_have_header_cells_with_scope() -> None:
    body = render("| Role | Can |\n|---|---|\n| Analyst | **build** it |\n")
    assert '<th scope="col">Role</th>' in body
    assert "<td>Analyst</td><td><strong>build</strong> it</td>" in body


def test_fenced_code_is_escaped_and_keyboard_scrollable() -> None:
    body = render("```sh\necho '<x>' && ls\n```\n")
    assert '<pre tabindex="0"><code class="language-sh">' in body
    assert "&lt;x&gt;" in body
    assert "&amp;&amp;" in body


def test_nothing_the_author_writes_becomes_markup() -> None:
    body = render('Text <script>alert(1)</script> and <img src=x onerror="y">.\n')
    assert "<script" not in body
    assert "<img" not in body
    assert "&lt;script&gt;" in body


def test_a_link_between_guides_points_at_the_page_and_keeps_its_fragment() -> None:
    body = render("See [the SDK guide](sdk-guide.md#install) and [the list](README.md).")
    assert '<a href="sdk-guide.html#install">the SDK guide</a>' in body
    assert '<a href="index.html">the list</a>' in body


def test_a_link_to_a_file_outside_the_guides_shows_its_path_as_text() -> None:
    body = render("Read [the tester guide](../reference/tester-guide.md) first.")
    assert "<a " not in body
    assert "the tester guide (<code>docs/reference/tester-guide.md</code>)" in body


def test_a_link_to_nothing_is_an_error() -> None:
    with pytest.raises(build_guides.GuideError, match="no-such-file.md"):
        render("[gone](../no-such-file.md)")
    with pytest.raises(build_guides.GuideError, match="other-guide.md"):
        render("[gone](other-guide.md)")


@pytest.mark.parametrize("target", ["javascript:alert(1)", "data:text/html,x", "file:///etc/x"])
def test_a_link_with_a_script_or_file_scheme_is_an_error(target: str) -> None:
    with pytest.raises(build_guides.GuideError, match="scheme"):
        render(f"[x]({target})")


@pytest.mark.parametrize(
    "text",
    ["- one\n  - nested\n", "![shot](a.png)\n", "> quoted\n", "<div>raw</div>\n"],
)
def test_markdown_the_renderer_does_not_support_is_an_error(text: str) -> None:
    with pytest.raises(build_guides.GuideError):
        render(text)


def test_the_real_guides_render_to_the_pages_the_studio_links_to() -> None:
    pages = build_guides.documents()
    assert sorted(pages) == [
        "analyst-guide.html",
        "guides.css",
        "index.html",
        "sdk-guide.html",
    ]
    assert pages == build_guides.documents()


def test_every_link_and_fragment_in_the_rendered_pages_resolves() -> None:
    pages = build_guides.documents()
    ids = {
        name: set(re.findall(r'\bid="([^"]+)"', text))
        for name, text in pages.items()
        if name.endswith(".html")
    }
    for name, text in pages.items():
        for href in re.findall(r'href="([^"]+)"', text):
            if href.startswith(("../", "guides.css")):
                continue
            target, _, fragment = href.partition("#")
            page = target or name
            assert page in ids, f"{name} links to {href}"
            assert not fragment or fragment in ids[page], f"{name} links to {href}"


def test_the_pages_load_nothing_the_studios_content_policy_refuses() -> None:
    for name, text in build_guides.documents().items():
        assert "<script" not in text, name
        assert not re.search(r"\son[a-z]+=", text), name
        assert not re.search(r'(?:src|href)="(?:https?:)?//', text), name
        assert "<style" not in text, name


def test_each_page_has_a_language_a_title_one_h1_and_a_way_back_to_the_studio() -> None:
    for name, text in build_guides.documents().items():
        if not name.endswith(".html"):
            continue
        assert text.startswith("<!doctype html>"), name
        assert '<html lang="en">' in text, name
        assert re.search(r"<title>[^<]+ · Workflow Studio guides</title>", text), name
        assert text.count("<h1 ") == 1, name
        assert '<a href="../index.html">Open Studio</a>' in text, name
        assert '<a class="skip" href="#content">' in text, name


def test_the_check_reports_drift_and_writes_nothing(tmp_path: Path) -> None:
    output = tmp_path / "guides"
    assert build_guides.main(["--output", str(output)]) == 0
    assert build_guides.main(["--output", str(output), "--check"]) == 0
    stale = output / "retired-lesson.html"
    stale.write_text("old", encoding="utf-8")
    assert build_guides.main(["--output", str(output), "--check"]) == 1
    assert stale.read_text(encoding="utf-8") == "old"
    stale.unlink()
    (output / "index.html").write_text("changed", encoding="utf-8")
    assert build_guides.main(["--output", str(output), "--check"]) == 1
    assert (output / "index.html").read_text(encoding="utf-8") == "changed"


def test_an_existing_output_folder_is_not_overwritten(tmp_path: Path) -> None:
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    with pytest.raises(SystemExit):
        build_guides.main(["--output", str(tmp_path)])
    assert (tmp_path / "keep.txt").read_text(encoding="utf-8") == "x"


def test_skipping_the_repository_check_keeps_the_text_and_still_checks_the_guides() -> None:
    known = {"analyst-guide.md", "README.md"}
    _, body = build_guides.render(
        "[a page](../not-in-the-image.md)", "analyst-guide.md", known, check_repository=False
    )
    assert "a page (<code>docs/not-in-the-image.md</code>)" in body
    with pytest.raises(build_guides.GuideError, match="other-guide.md"):
        build_guides.render(
            "[x](other-guide.md)", "analyst-guide.md", known, check_repository=False
        )


def test_the_images_flag_builds_the_same_pages(tmp_path: Path) -> None:
    output = tmp_path / "guides"
    assert build_guides.main(["--output", str(output), "--skip-repository-links"]) == 0
    assert {path.name: path.read_text(encoding="utf-8") for path in output.iterdir()} == (
        build_guides.documents()
    )
