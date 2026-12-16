"""The generated API reference and guides wear the Studio's palette without the Studio's switch.

Neither page follows the Studio's own Dark, Light or Match system choice, so each opens dark,
the Studio's default, and turns light only when the operating system asks for light. Every
colour, type size and font is DESIGN.md's, the same source as studio-ui/src/tokens.css. Each
builder carries them as a literal copy, so the image builds the pages without DESIGN.md or the
token generator; these tests hold each copy equal to what page_tokens() derives from DESIGN.md,
so a change to DESIGN.md that the pages miss fails the suite.
"""

from __future__ import annotations

import ast
import re
from collections.abc import Callable
from pathlib import Path
from types import ModuleType

import pytest

from scripts import build_api_docs, build_guides, design_tokens
from studio_tests.test_design_tokens import contrast

ROOT = Path(__file__).resolve().parents[1]
DESIGN = design_tokens.load(ROOT / "DESIGN.md")
SCHEMES = {"dark": DESIGN["colors-dark"], "light": DESIGN["colors"]}
LIFTS = {"dark": DESIGN["colors-dark-contrast"], "light": DESIGN["colors-contrast"]}
ROLES = ("title", "section", "body", "meta")
PAGES: dict[str, Callable[[], str]] = {
    "api-reference": lambda: build_api_docs.documents()["reference.css"],
    "guides": lambda: build_guides.documents()["guides.css"],
}
BUILDERS: dict[str, ModuleType] = {"api-reference": build_api_docs, "guides": build_guides}
_PROPERTY = re.compile(r"--([a-z0-9-]+)\s*:\s*([^;]+);")
_DECLARATION = re.compile(r"(?<![-\w])([a-z-]+)\s*:\s*([^;{}]+)")


def _rules(css: str) -> list[tuple[str, str]]:
    """Top-level (prelude, body) pairs; a prelude loses its spaces, so `@media(a:b)`."""
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    rules, depth, start, prelude = [], 0, 0, ""
    for index, char in enumerate(css):
        if char == "{":
            if depth == 0:
                prelude, start = re.sub(r"\s+", "", css[start:index]), index + 1
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                rules.append((prelude, css[start:index]))
                start = index + 1
    return rules


def _root(rules: list[tuple[str, str]]) -> tuple[dict[str, str], str]:
    bodies = [body for prelude, body in rules if prelude == ":root"]
    body = "\n".join(bodies)
    return {name: " ".join(value.split()) for name, value in _PROPERTY.findall(body)}, body


def _media(css: str, query: str) -> list[tuple[str, str]]:
    return [rule for prelude, body in _rules(css) if prelude == query for rule in _rules(body)]


def _declarations(css: str) -> list[tuple[str, str]]:
    """Every ordinary declaration outside forced colours, which replaces the palette."""
    found = []
    for prelude, body in _rules(css):
        if prelude == "@media(forced-colors:active)":
            continue
        if prelude.startswith("@media"):
            found.extend(_declarations(body))
        else:
            found.extend(
                (name, " ".join(value.split()))
                for name, value in _DECLARATION.findall(_PROPERTY.sub("", body))
            )
    return found


def _colours(properties: dict[str, str]) -> dict[str, str]:
    return {name: value for name, value in properties.items() if name in DESIGN["colors"]}


@pytest.fixture(params=sorted(PAGES))
def page(request: pytest.FixtureRequest) -> str:
    return request.param


def test_each_page_is_dark_by_default_and_light_when_the_system_asks(page: str) -> None:
    css = PAGES[page]()
    dark, dark_body = _root(_rules(css))
    light, light_body = _root(_media(css, "@media(prefers-color-scheme:light)"))
    assert re.search(r"color-scheme\s*:\s*dark\s*;", dark_body), page
    assert re.search(r"color-scheme\s*:\s*light\s*;", light_body), page
    used = set(_colours(dark))
    assert {"foreground", "background"} <= used, page
    assert _colours(dark) == {name: SCHEMES["dark"][name] for name in used}, page
    assert _colours(light) == {name: SCHEMES["light"][name] for name in used}, page
    assert "@media(prefers-color-scheme:dark)" not in [prelude for prelude, _ in _rules(css)]


def test_more_contrast_lifts_the_page_edges_in_both_schemes(page: str) -> None:
    css = PAGES[page]()
    used = set(_colours(_root(_rules(css))[0]))
    light = "@media(prefers-contrast:more)and(prefers-color-scheme:light)"
    lifted = {
        "dark": _root(_media(css, "@media(prefers-contrast:more)"))[0],
        "light": _root(_media(css, light))[0],
    }
    for scheme, lifts in LIFTS.items():
        wanted = {name: value for name, value in lifts.items() if name in used}
        assert wanted, page
        assert lifted[scheme] == wanted, (page, scheme)


def test_the_rules_use_only_design_md_colours_type_sizes_and_fonts(page: str) -> None:
    css = PAGES[page]()
    tokens, _ = _root(_rules(css))
    rules = _PROPERTY.sub("", css)
    assert not re.findall(r"#[0-9a-fA-F]{3,8}\b|\b(?:rgba?|hsla?)\(", rules), page
    assert not re.findall(r":\s*(?:white|black)\b", rules), page
    assert set(re.findall(r"var\(--([a-z0-9-]+)", rules)) <= set(tokens), page
    for role in ROLES:
        scale = DESIGN["typography"][role]
        assert tokens[f"type-{role}-size"] == scale["fontSize"], (page, role)
        assert tokens[f"type-{role}-leading"] == str(scale["lineHeight"]), (page, role)
    for family in ("sans", "mono"):
        wanted = " ".join(DESIGN["typography"][family]["fontFamily"].split())
        assert tokens[f"studio-font-{family}"] == wanted, page
    sizes = {f"var(--type-{role}-size)" for role in ROLES} | {"inherit"}
    families = {"var(--studio-font-sans)", "var(--studio-font-mono)", "inherit"}
    declarations = _declarations(css)
    assert {value for name, value in declarations if name == "font-size"} <= sizes, page
    assert {value for name, value in declarations if name == "font-family"} <= families, page
    assert {value for name, value in declarations if name == "font"} <= {"inherit"}, page
    assert ("font-family", "var(--studio-font-sans)") in declarations, page


@pytest.mark.parametrize("scheme", sorted(SCHEMES))
def test_text_on_every_ground_the_page_paints_is_legible(page: str, scheme: str) -> None:
    css = PAGES[page]()
    declarations = _declarations(css)

    def tokens(*names: str) -> set[str]:
        return {
            token
            for name, value in declarations
            if name in names
            for token in re.findall(r"var\(--([a-z0-9-]+)\)", value)
        }

    inks = tokens("color")
    grounds = tokens("background", "background-color")
    outlines = tokens("outline", "outline-color") | (tokens("border") & {"input-border"})
    assert inks and grounds and outlines, page
    palette = SCHEMES[scheme]
    assert inks | grounds | outlines <= set(palette), page
    short = [
        f"{ink} on {ground}: {contrast(palette[ink], palette[ground]):.2f}"
        for ink in sorted(inks)
        for ground in sorted(grounds)
        if contrast(palette[ink], palette[ground]) < 4.5
    ]
    short += [
        f"{edge} against {ground}: {contrast(palette[edge], palette[ground]):.2f}"
        for edge in sorted(outlines)
        for ground in sorted(grounds)
        if contrast(palette[edge], palette[ground]) < 3.0
    ]
    assert short == [], page


def _carried(builder: ModuleType) -> list[str]:
    """The colours a builder's copy names, in its order."""
    return list(_colours(_root(_rules(builder.PAGE_PALETTE))[0]))


def test_each_builders_copy_is_what_page_tokens_derives_from_design_md(page: str) -> None:
    builder = BUILDERS[page]
    assert builder.PAGE_PALETTE == design_tokens.page_tokens(DESIGN, _carried(builder)), page
    assert PAGES[page]().startswith(builder.PAGE_PALETTE), page


def test_a_change_to_design_md_that_a_copy_misses_is_caught(page: str) -> None:
    builder = BUILDERS[page]
    edited = {
        **DESIGN,
        "colors-dark": {**DESIGN["colors-dark"], "foreground": "#fafaf0"},
        "colors": {**DESIGN["colors"], "foreground": "#0a0a10"},
        "typography": {
            **DESIGN["typography"],
            "meta": {**DESIGN["typography"]["meta"], "fontSize": "0.7rem"},
        },
    }
    assert builder.PAGE_PALETTE != design_tokens.page_tokens(edited, _carried(builder)), page


def test_the_builders_need_neither_design_md_nor_the_token_generator(page: str) -> None:
    # The image copies only the two builders, so neither may import the generator or YAML or
    # name DESIGN.md as a file to read.
    source = Path(BUILDERS[page].__file__).read_text(encoding="utf-8")
    imported = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(f"{node.module}.{alias.name}" for alias in node.names)
    assert not [name for name in imported if "design_tokens" in name or "yaml" in name], page
    assert not [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.endswith("DESIGN.md")
    ], page
