"""The quickstarts install what they use, name every variable they use, and say a refusal may not clear."""

from __future__ import annotations

import ast
import builtins
import inspect
import re
from pathlib import Path

import pytest
from workflow_studio_sdk import Client, StudioRequestError, cli

from scripts import pricing_quickstart_check, type_demo_rehearsal

ROOT = Path(__file__).resolve().parents[1]
PAGES = (
    "docs/reference/quickstart-pricing-review.md",
    "docs/reference/quickstart-supplier-onboarding.md",
)
INSTALL = (
    "uv venv --offline --python 3.12 .venv",
    "uv pip install --offline --no-index --find-links vendor --python .venv/bin/python "
    "vendor/workflow_studio_sdk-*.whl vendor/workflow_studio_server-*.whl",
)


def page(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


def recovery_snippet(name: str) -> ast.Module:
    blocks = re.findall(r"```python\n(.*?)```", page(name), flags=re.DOTALL)
    snippets = [block for block in blocks if "submit_run" in block]
    assert len(snippets) == 1
    return ast.parse(snippets[0])


def names(tree: ast.Module) -> tuple[set[str], set[str]]:
    """The names a snippet binds, and the names it reads."""
    bound: set[str] = set()
    read: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name):
            (read if isinstance(node.ctx, ast.Load) else bound).add(node.id)
        elif isinstance(node, ast.ExceptHandler) and node.name:
            bound.add(node.name)
        elif isinstance(node, ast.arg | ast.FunctionDef):
            bound.add(node.arg if isinstance(node, ast.arg) else node.name)
        elif isinstance(node, ast.ImportFrom | ast.Import):
            bound.update((alias.asname or alias.name).split(".")[0] for alias in node.names)
    return bound, read


@pytest.mark.parametrize("name", PAGES)
def test_the_recovery_snippet_defines_every_name_it_uses(name: str) -> None:
    bound, read = names(recovery_snippet(name))
    assert read - bound - set(dir(builtins)) == set()
    assert {"release_id", "inputs", "request_key", "studio"} <= bound


@pytest.mark.parametrize("name", PAGES)
def test_the_recovery_snippet_calls_the_sdk_as_it_is_written(name: str) -> None:
    parameters = set(inspect.signature(Client.submit_run).parameters)
    calls = [
        node
        for node in ast.walk(recovery_snippet(name))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "submit_run"
    ]
    assert calls
    for call in calls:
        assert {keyword.arg for keyword in call.keywords} <= parameters
    assert "recovery=True" in page(name)
    error = StudioRequestError("a refusal")
    for attribute in ("code", "outcome", "request_key"):
        assert hasattr(error, attribute)


@pytest.mark.parametrize("name", PAGES)
def test_a_quickstart_says_a_refusal_may_never_clear(name: str) -> None:
    text = " ".join(page(name).split())
    assert "A refusal may never clear." in text
    assert "release_inactive" in text
    assert "do not retry in a loop" in text.lower()
    # Lane 6E built the way to read a key and to give one up, and the quickstarts name it.
    for method in ("get_request_status", "give_up_request"):
        assert f"studio.{method}(request_key)" in text
    assert "workflow-studio request-status KEY" in text
    assert "workflow-studio give-up KEY" in text
    assert "lane 6E" not in text


def test_the_supplier_quickstart_installs_before_it_runs_the_starter() -> None:
    text = page("docs/reference/quickstart-supplier-onboarding.md")
    lines = [line.strip() for line in text.splitlines()]
    first = lines.index("workflow-studio init supplier-onboarding --template supplier-onboarding")
    for command in INSTALL:
        assert lines.index(command) < first
    commands = type_demo_rehearsal.starter_commands("supplier-onboarding")
    assert type_demo_rehearsal.missing_from_quickstart(text, commands) == []


def test_the_pricing_quickstart_still_holds_the_commands_its_check_runs() -> None:
    quickstart = pricing_quickstart_check.QUICKSTART
    assert f"```sh\n{quickstart}```" in page("docs/reference/quickstart-pricing-review.md")
    for command in INSTALL:
        assert command in quickstart


def test_the_calls_the_quickstarts_name_for_a_key_exist() -> None:
    assert hasattr(Client, "get_request_status")
    assert hasattr(Client, "give_up_request")
    commands = cli._parser()._subparsers._group_actions[0].choices  # type: ignore[union-attr]
    assert {"request-status", "give-up"} <= set(commands)
