"""The link checker finds a broken document link, and the maintained documents have none.

The tests walk the tree on disk: the suite forbids child processes, so they cannot ask git.
The command line asks git instead, and so also finds a link to a file that was never added.
"""

from __future__ import annotations

from pathlib import Path

from scripts import check_doc_links

ROOT = Path(__file__).resolve().parents[1]


def repository(tmp_path: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return tmp_path


def broken(root: Path) -> list[str]:
    files = check_doc_links.disk_files(root)
    return check_doc_links.problems(
        root, check_doc_links.markdown(files), check_doc_links.with_folders(files)
    )


def test_a_link_to_a_file_or_folder_resolves(tmp_path: Path) -> None:
    root = repository(
        tmp_path,
        {
            "README.md": "See [guide](docs/guide.md), [the folder](docs/) and [code](src/app.py).",
            "docs/guide.md": "Back to the [front page](../README.md).",
            "src/app.py": "",
        },
    )
    assert broken(root) == []


def test_a_missing_target_is_reported_with_its_file_and_line(tmp_path: Path) -> None:
    root = repository(tmp_path, {"README.md": "first\n[gone](docs/gone.md)\n"})
    assert broken(root) == ["README.md:2: docs/gone.md (no such tracked file or folder)"]


def test_a_link_that_leaves_the_repository_is_reported(tmp_path: Path) -> None:
    root = repository(tmp_path, {"docs/a.md": "[up](../../outside.md)"})
    assert broken(root) == ["docs/a.md:1: ../../outside.md (leaves the repository)"]


def test_a_machine_absolute_path_is_a_broken_link(tmp_path: Path) -> None:
    root = repository(tmp_path, {"README.md": "[here](/Users/someone/work/code.py:12)"})
    assert len(broken(root)) == 1


def test_a_fragment_must_name_a_heading_in_its_target(tmp_path: Path) -> None:
    root = repository(
        tmp_path,
        {
            "README.md": "[ok](docs/g.md#first-steps) [bad](docs/g.md#nothing) [self](#top)",
            "docs/g.md": "# Guide\n\n## First steps\n",
        },
    )
    assert broken(root) == [
        "README.md:1: docs/g.md#nothing (no heading #nothing in docs/g.md)",
        "README.md:1: #top (no heading #top in README.md)",
    ]


def test_a_line_anchor_is_accepted_for_any_file(tmp_path: Path) -> None:
    root = repository(
        tmp_path,
        {
            "README.md": "[a](docs/g.md#L3) [b](src/app.py#L9-L12)",
            "docs/g.md": "",
            "src/app.py": "",
        },
    )
    assert broken(root) == []


def test_repeated_headings_get_numbered_anchors(tmp_path: Path) -> None:
    root = repository(tmp_path, {"README.md": "[second](#notes-1)\n\n## Notes\n\n## Notes\n"})
    assert broken(root) == []


def test_web_addresses_mail_and_code_are_not_followed(tmp_path: Path) -> None:
    root = repository(
        tmp_path,
        {
            "README.md": (
                "[web](https://example.com/x) [mail](mailto:a@example.com)\n"
                "`[inline](nowhere.md)`\n"
                "```\n[fenced](nowhere.md)\n```\n"
            )
        },
    )
    assert broken(root) == []


def test_reference_style_and_image_links_are_checked(tmp_path: Path) -> None:
    root = repository(tmp_path, {"README.md": "![shot](img/a.png)\n\n[ref]: docs/missing.md\n"})
    assert [line.split(" ")[1] for line in broken(root)] == ["img/a.png", "docs/missing.md"]


def test_tool_output_folders_are_not_documents(tmp_path: Path) -> None:
    root = repository(
        tmp_path,
        {"README.md": "", "node_modules/x/README.md": "[x](gone.md)", "dist/a.md": "[x](gone.md)"},
    )
    assert check_doc_links.disk_files(root) == ["README.md"]


def test_prefixes_select_what_is_checked() -> None:
    files = ["README.md", "docs/a.md", "docs/security/evidence/x.md", "source-of-truth/01.md"]
    assert check_doc_links.select(files, ["README.md", "docs/"], ["docs/security/evidence/"]) == [
        "README.md",
        "docs/a.md",
    ]
    assert check_doc_links.select(files, [], ["source-of-truth/"]) == files[:3]


# The documents this build keeps current: every document at the root and under `docs/`. The
# folder `source-of-truth/` is the owner's, and `qualification/`, `packages/`, `examples/` and
# `apps/` belong to lanes that remove or rewrite them, so their links are not asserted here.
def maintained_documents(files: list[str]) -> list[str]:
    return [
        name
        for name in check_doc_links.markdown(files)
        if ("/" not in name or name.startswith("docs/"))
        and not name.startswith("docs/security/evidence/")
    ]


def test_no_maintained_document_has_a_broken_link() -> None:
    files = check_doc_links.disk_files(ROOT)
    found = check_doc_links.problems(
        ROOT, maintained_documents(files), check_doc_links.with_folders(files)
    )
    assert found == []
