"""The no-socket guard reaches the Finance desk's tests whatever the order of collection."""

import socket
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DESK_TESTS = ROOT / "apps/finance-review-desk/backend/tests"
GUARD_FIXTURES = ("forbid_network", "_assert_session_network_silence")


def _guarded_items(pytester: pytest.Pytester, *paths: Path) -> list[pytest.Item]:
    items, _ = pytester.inline_genitems(
        *(str(path) for path in paths),
        "-p",
        "no:cacheprovider",
        "--rootdir",
        str(ROOT),
        "-c",
        str(ROOT / "pyproject.toml"),
    )
    return items


def _assert_root_guard(items: list[pytest.Item]) -> None:
    desk = [item for item in items if Path(item.path).is_relative_to(DESK_TESTS)]
    assert desk, "No Finance desk test was collected"
    for item in desk:
        for name in GUARD_FIXTURES:
            assert name in item.fixturenames, (item.nodeid, name)
            definitions = item._fixtureinfo.name2fixturedefs[name]
            # The guard comes from the repository's root conftest, which pytest loads
            # before any test under it, and not from a sibling tree's conftest.
            assert definitions[-1].baseid == "", (item.nodeid, definitions[-1].baseid)


def test_the_guard_is_installed_by_the_root_conftest(request):
    plugins = request.config.pluginmanager.get_plugins()
    roots = [
        plugin
        for plugin in plugins
        if Path(getattr(plugin, "__file__", "") or "/") == ROOT / "conftest.py"
    ]
    assert len(roots) == 1
    assert socket.socket is getattr(roots[0], "_LocalSocket", None)
    assert socket.getaddrinfo is getattr(roots[0], "_denied", None)
    # No sibling tree installs a second copy that could mask a gap in the first.
    for tree in ("studio_tests", "tests", "apps"):
        for conftest in (ROOT / tree).rglob("conftest.py"):
            assert "_LocalSocket" not in conftest.read_text(encoding="utf-8"), conftest


def test_the_desk_tests_alone_are_collected_under_the_guard(pytester):
    _assert_root_guard(_guarded_items(pytester, DESK_TESTS))


def test_the_desk_tests_first_are_collected_under_the_guard(pytester):
    _assert_root_guard(
        _guarded_items(pytester, DESK_TESTS, ROOT / "studio_tests/test_gate_script.py")
    )
