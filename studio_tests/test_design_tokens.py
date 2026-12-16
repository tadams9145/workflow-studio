"""The design tokens: generated from DESIGN.md, two themes with the same names, legible pairs."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from scripts import design_tokens

ROOT = Path(__file__).resolve().parents[1]
DESIGN = design_tokens.load(ROOT / "DESIGN.md")
THEMES = {"light": DESIGN["colors"], "dark": DESIGN["colors-dark"]}
LIFTS = {"light": DESIGN["colors-contrast"], "dark": DESIGN["colors-dark-contrast"]}

# Text and the marks people read: at least 4.5:1 (WCAG 2.1 1.4.3).
TEXT_PAIRS = [
    *(
        (ink, ground)
        for ink in ("foreground", "muted")
        for ground in (
            "background",
            "surface",
            "chrome",
            "subtle",
            "hover",
            "canvas",
            "surface-raised",
        )
    ),
    ("foreground", "selected"),
    ("muted", "selected"),
    ("selected-ink", "selected"),
    ("on-primary", "primary"),
    ("on-primary", "primary-hover"),
    ("on-primary", "primary-press"),
    ("on-action", "action"),
    ("on-action", "action-hover"),
    ("on-action", "action-press"),
    ("on-danger", "danger"),
    ("focus", "surface"),
    ("focus", "background"),
    *(
        (tone, ground)
        for tone in ("success", "danger", "warning")
        for ground in (
            f"{tone}-surface",
            "surface",
            "background",
        )
    ),
    *(
        (f"category-{name}", ground)
        for name in (
            "api",
            "data",
            "model",
            "condition",
            "review",
            "publish",
        )
        for ground in (f"category-{name}-surface", "surface", "surface-raised")
    ),
]

# Boundaries people need to find a control or see its state: at least 3:1 (WCAG 2.1 1.4.11).
# Hairline borders, node outlines, the selection outline, canvas dots and scrollbars are
# decorative in the default modes (each control they edge is found by its fill, text or
# focus ring); under more contrast they become boundaries and are checked below.
UI_PAIRS = [
    *(("input-border", ground) for ground in ("surface", "background", "chrome", "hover")),
    ("graph-line", "canvas"),
    *(("focus", ground) for ground in ("surface", "background", "canvas", "surface-raised")),
    ("action", "background"),
    ("action", "surface"),
]
MORE_CONTRAST_PAIRS = [
    ("border", "surface"),
    ("border", "background"),
    ("node-border", "canvas"),
    ("node-border", "surface-raised"),
    ("selected-border", "surface"),
    ("selected-border", "canvas"),
    ("input-border", "surface"),
    ("graph-line", "canvas"),
]


def luminance(colour: str) -> float:
    def channel(value: int) -> float:
        scaled = value / 255
        return scaled / 12.92 if scaled <= 0.03928 else ((scaled + 0.055) / 1.055) ** 2.4

    red, green, blue = (int(colour[index : index + 2], 16) for index in (1, 3, 5))
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)


def contrast(first: str, second: str) -> float:
    lighter, darker = sorted((luminance(first), luminance(second)), reverse=True)
    return (lighter + 0.05) / (darker + 0.05)


def shortfalls(palette: dict[str, str], pairs: list[tuple[str, str]], need: float) -> list[str]:
    return [
        f"{ink} on {ground}: {contrast(palette[ink], palette[ground]):.2f}"
        for ink, ground in pairs
        if contrast(palette[ink], palette[ground]) < need
    ]


def test_tokens_css_is_what_the_generator_makes_from_design_md() -> None:
    written = (ROOT / "studio-ui/src/tokens.css").read_text()
    assert written == design_tokens.render(DESIGN)


def test_the_check_mode_reports_a_stale_tokens_file(tmp_path: Path) -> None:
    shutil.copy(ROOT / "DESIGN.md", tmp_path / "DESIGN.md")
    (tmp_path / "studio-ui/src").mkdir(parents=True)
    stale = tmp_path / "studio-ui/src/tokens.css"
    stale.write_text(":root {}\n")
    assert design_tokens.main(["--check"], root=tmp_path) == 1
    assert stale.read_text() == ":root {}\n"
    assert design_tokens.main([], root=tmp_path) == 0
    assert design_tokens.main(["--check"], root=tmp_path) == 0


def test_both_themes_name_the_same_colours_and_effects() -> None:
    assert set(DESIGN["colors-dark"]) == set(DESIGN["colors"])
    assert set(DESIGN["effects-dark"]) == set(DESIGN["effects"])
    assert set(DESIGN["colors-dark-contrast"]) == set(DESIGN["colors-contrast"])
    assert set(DESIGN["colors-contrast"]) <= set(DESIGN["colors"])


def test_a_theme_that_misses_a_colour_is_refused() -> None:
    broken = {**DESIGN, "colors-dark": dict(list(DESIGN["colors-dark"].items())[1:])}
    with pytest.raises(ValueError, match="same colour names"):
        design_tokens.render(broken)


def test_the_default_theme_sits_on_root_and_the_other_follows_the_choice_or_the_system() -> None:
    css = design_tokens.render(DESIGN)
    default = DESIGN["theme-default"]
    other = {"light": "dark", "dark": "light"}[default]
    first = css.index(":root {")
    assert f"color-scheme: {default};" in css[first : css.index("}", first)]
    assert f':root[data-theme="{other}"] {{' in css
    assert f"@media (prefers-color-scheme: {other}) {{" in css
    assert ':root[data-theme="system"]' in css
    assert "@media (prefers-contrast: more) {" in css


def test_four_type_roles_carry_size_weight_leading_and_tracking() -> None:
    css = design_tokens.render(DESIGN)
    sizes = {}
    for name in ("title", "section", "body", "meta"):
        for part in ("size", "weight", "leading", "tracking"):
            assert f"--type-{name}-{part}:" in css
        sizes[name] = float(DESIGN["typography"][name]["fontSize"].removesuffix("rem"))
    assert sizes["title"] > sizes["section"] > sizes["body"] > sizes["meta"] >= 0.75


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_text_is_legible_on_every_ground_it_sits_on(theme: str) -> None:
    assert shortfalls(THEMES[theme], TEXT_PAIRS, 4.5) == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_control_boundaries_and_focus_stand_out(theme: str) -> None:
    assert shortfalls(THEMES[theme], UI_PAIRS, 3.0) == []


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_more_contrast_turns_decorative_edges_into_boundaries(theme: str) -> None:
    palette = THEMES[theme] | LIFTS[theme]
    assert shortfalls(palette, MORE_CONTRAST_PAIRS, 3.0) == []
