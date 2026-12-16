"""What the guides say about the product is checked against the product's own source."""

from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest
from workflow_studio_sdk import AsyncClient, Client, cli
from workflow_studio_server import demo_identities

ROOT = Path(__file__).resolve().parents[1]
GUIDES = {
    "analyst": (ROOT / "docs/guides/analyst-guide.md").read_text(encoding="utf-8"),
    "sdk": (ROOT / "docs/guides/sdk-guide.md").read_text(encoding="utf-8"),
}

# The guides describe lanes 6E and 10B, so every call, command and refusal they name must exist.
LANE_METHODS = {
    "create_from_type",
    "read_cases",
    "run_cases",
    "confirm_cases",
    "submit_for_activation",
    "read_release_evidence",
    "get_request_status",
    "give_up_request",
    "login",
}
LANE_COMMANDS = {
    "create-from-type",
    "cases",
    "run-cases",
    "confirm-cases",
    "submit-for-activation",
    "release-evidence",
    "activate",
    "quarantine",
    "restore",
    "export-bundle",
    "import-bundle",
    "login",
    "request-status",
    "give-up",
}
LANE_STRINGS = {
    "Every example case must pass.": "packages/workflow-studio-server/src/workflow_studio_server/type_cases.py",
    "Another person must activate this release.": (
        "packages/workflow-studio-server/src/workflow_studio_server/governance.py"
    ),
}

# Bold marks an on-screen label. These bold phrases are something else: a lead-in, a status
# marker, or a term the guide defines.
NOT_LABELS = {
    "Not yet",
    "Not yet.",
    "Not yet:",
    "Status of this guide.",
    "The pricing review has a canvas and a list.",
    "The supplier and sales movers reviews show a fixed layout.",
    "New names.",
    "A refusal can be permanent.",
    "The request timeout.",
    "Nothing here was run against a real sign-in or a deployed Studio.",
    "Its graph fits the type.",
    "Its example cases all pass.",
    "A second person activates it.",
    "block",
    "case",
    "certified type",
    "version",
    "pin",
}


def prose(text: str) -> str:
    return re.sub(r"```.*?```", "", text, flags=re.DOTALL)


def blocks(text: str, language: str) -> list[str]:
    return re.findall(rf"```{language}\n(.*?)```", text, flags=re.DOTALL)


def interface_text() -> str:
    sources = [
        *(ROOT / "studio-ui/src").rglob("*.ts*"),
        *(ROOT / "packages/workflow-studio-server/src/workflow_studio_server/packs").glob("*.py"),
    ]
    # JSX may break a label over two lines, so compare with the white space collapsed.
    return " ".join("\n".join(path.read_text(encoding="utf-8") for path in sources).split())


def test_every_on_screen_label_in_the_analyst_guide_is_in_the_interface_source() -> None:
    source = interface_text()
    labels = set(re.findall(r"\*\*(.+?)\*\*", prose(GUIDES["analyst"]))) - NOT_LABELS
    assert labels
    assert sorted(label for label in labels if label not in source) == []


def test_every_on_screen_label_in_the_sdk_guide_is_in_the_interface_source() -> None:
    source = interface_text()
    labels = set(re.findall(r"\*\*(.+?)\*\*", prose(GUIDES["sdk"]))) - NOT_LABELS
    assert sorted(label for label in labels if label not in source) == []


def test_every_on_screen_label_in_the_presenter_script_is_in_the_interface_source() -> None:
    script = (ROOT / "docs/DEMO.md").read_text(encoding="utf-8")
    labels = {
        part.strip()
        for bold in re.findall(r"\*\*(.+?)\*\*", prose(script))
        for part in bold.split("→")
    }
    labels -= {"What this script has and has not been checked against."}
    assert labels
    source = interface_text()
    assert sorted(label for label in labels if label not in source) == []


def test_the_presenter_script_covers_both_types_and_all_six_roles() -> None:
    script = (ROOT / "docs/DEMO.md").read_text(encoding="utf-8")
    for role in demo_identities.PERMISSIONS:
        assert role.replace("-", " ") in script.lower(), role
    for label in ("Pricing change review", "Supplier onboarding review"):
        assert label in script
    # The part for each type and for the rule owner is there, and so is the supplier's
    # second route.
    for heading in ("## Part A.", "## Part B.", "## Part C."):
        assert heading in script
    assert "Return packet" in script and "Approve packet" in script


def test_the_roles_the_analyst_guide_lists_are_the_roles_the_server_has() -> None:
    table = re.search(
        r"\| Role \| What it can do \|\n\|---\|---\|\n((?:\|.*\n)+)", GUIDES["analyst"]
    )
    assert table
    listed = {
        row.split("|")[1].strip().lower().replace(" ", "-") for row in table.group(1).splitlines()
    }
    assert listed == set(demo_identities.PERMISSIONS)


def test_the_analyst_role_has_the_rights_the_guide_gives_it_and_no_more() -> None:
    rights = set(demo_identities.PERMISSIONS["analyst"])
    assert rights == {"read", "author", "publish"}
    releasing = set(demo_identities.PERMISSIONS["release-owner"])
    assert {"activate", "manage_releases"} <= releasing
    assert not releasing & {"author", "publish", "submit"}


def sdk_calls() -> set[str]:
    """Every method the SDK guide calls on the client, in code and in its prose."""
    called: set[str] = set()
    for block in blocks(GUIDES["sdk"], "python"):
        for node in ast.walk(ast.parse(block)):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                if node.value.id == "studio":
                    called.add(node.attr)
    section = (
        GUIDES["sdk"]
        .split("## Call a Studio from Python", 1)[1]
        .split("## Call a Studio from TypeScript", 1)[0]
    )
    called.update(re.findall(r"`(\w+)\(", section))
    return called


def test_every_client_method_the_sdk_guide_calls_exists() -> None:
    called = sdk_calls()
    assert {"submit_run", "wait_for_run", "trace_evidence", "sign_in_fixture"} <= called
    assert {"activate", "quarantine", "restore", "reviews", "decide_review"} <= called
    text = GUIDES["sdk"]
    named = {name for name in LANE_METHODS if f"`{name}" in text or f".{name}(" in text}
    assert named == LANE_METHODS - {"login"} | ({"login"} if "Client.login(" in text else set())
    wanted = called | named
    assert sorted(name for name in wanted if not hasattr(Client, name)) == []
    assert hasattr(AsyncClient, "loopback")


def commands() -> dict[str, set[str]]:
    parser = cli._parser()
    subparsers = next(
        action.choices for action in parser._actions if getattr(action, "choices", None)
    )
    return {name: set(sub._option_string_actions) for name, sub in subparsers.items()}


def test_every_command_and_option_the_sdk_guide_shows_exists() -> None:
    available = commands()
    text = GUIDES["sdk"]
    used = set(re.findall(r"workflow-studio ([a-z][a-z-]*)", text))
    assert {"init", "validate", "test", "dev", "pack", "doctor", "check-lock"} <= used
    assert LANE_COMMANDS <= used
    assert sorted(used - set(available)) == []
    for option in ("--port", "--ui-directory", "--database", "--bundle"):
        assert option in available["dev"]
    assert "--template" in available["init"]
    for template in ("human-review", "pricing-review", "supplier-onboarding"):
        assert template in text
    for option in ("--origin", "--access-code-stdin"):
        for command in ("run-cases", "request-status", "give-up", "activate"):
            assert option in available[command], (command, option)
    for option in ("--origin", "--authority", "--client-id", "--scope", "--redirect-port"):
        assert option in available["login"], option
        assert option in text
    assert "--optional" in available["create-from-type"]
    assert "--definitions" in available["cases"]


def test_the_typescript_client_has_what_the_sdk_guide_gives_it() -> None:
    text = GUIDES["sdk"].split("## Call a Studio from TypeScript", 1)[1].split("\n## ", 1)[0]
    names = ("getRequestStatus", "giveUpRequest", "activate", "quarantine", "restore")
    assert all(f"`{name}" in text for name in names)
    source = (ROOT / "packages/workflow-studio-client/src/index.ts").read_text(encoding="utf-8")
    for name in ("submitRun", "waitForRun", "traceEvidence", "signInFixture", "decideReview"):
        assert f"{name}(" in source, name
    for name in names:
        assert f"{name}(" in source, name


@pytest.mark.parametrize("quoted", sorted(LANE_STRINGS))
def test_every_refusal_the_guides_quote_is_the_servers_own_words(quoted: str) -> None:
    assert quoted in " ".join((GUIDES["sdk"] + GUIDES["analyst"]).split())
    source = (ROOT / LANE_STRINGS[quoted]).read_text(encoding="utf-8")
    assert quoted in source


def test_the_activation_paragraph_keeps_the_generic_refusal() -> None:
    paragraph = next(
        line
        for line in GUIDES["sdk"].splitlines()
        if line.startswith("3. **A second person activates it.**")
    )
    assert "Another person must activate this release." in paragraph
    assert "does not say which of those a person was" in paragraph
    assert "You confirmed the cases and summary" not in paragraph


def test_the_blockers_the_analyst_guide_lists_are_the_ones_the_screens_and_server_give() -> None:
    section = GUIDES["analyst"].split("It can say:", 1)[1].split("\n\n", 2)
    listed = [line[2:] for line in section[1].splitlines() if line.startswith("- ")]
    assert len(listed) == 7
    source = "\n".join(
        (ROOT / name).read_text(encoding="utf-8")
        for name in (
            "packages/workflow-studio-server/src/workflow_studio_server/type_cases.py",
            "studio-ui/src/type-cases.ts",
        )
    )
    absent = {line for line in listed if line not in source}
    assert absent == set()


@pytest.mark.parametrize("name", sorted(GUIDES))
def test_guides_stand_alone_without_internal_plans(name: str) -> None:
    text = GUIDES[name]
    assert "source-of-truth/" not in text
    assert not re.search(r"(?i)\blanes? \d+[A-Z]", text)
    assert "synthetic" in text.lower()


@pytest.mark.parametrize("name", sorted(GUIDES))
def test_every_guide_says_what_was_checked_and_what_was_not(name: str) -> None:
    text = " ".join(GUIDES[name].split())
    assert "**Status of this guide.**" in text
    assert "independent" in text.lower() and "pending" in text.lower()
    assert "**Not yet" in text


@pytest.mark.parametrize("name", sorted(GUIDES))
def test_a_guide_names_no_machine_path_and_no_secret(name: str) -> None:
    text = GUIDES[name]
    assert "/Users/" not in text
    assert not re.search(r"(?i)(password|secret|token)\s*[:=]\s*\S", text)


def test_the_type_kit_the_guides_and_the_front_page_link_is_the_one_in_the_tree() -> None:
    for name in ("README.md", "checklist.md", "example_record.py"):
        assert (ROOT / "docs/type-kit" / name).is_file()
    assert "(../type-kit/README.md)" in GUIDES["sdk"]
    assert "not yet written" not in GUIDES["sdk"]
    assert "lane 10C" not in GUIDES["sdk"]
    front = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "(docs/type-kit/README.md)" in front


def test_application_sign_in_is_documented_as_written_offline_and_not_yet_run_for_real() -> None:
    assert hasattr(Client, "application")
    text = " ".join(GUIDES["sdk"].split())
    assert "Client.application(origin, token_provider)" in text
    template = ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/integration"
    assert (template / "python/APPLICATION.md").is_file()
    assert (template / "python/call.py.txt").is_file()
    # Local support and hosted validation are two claims, each made on its own.
    assert "written and tested offline with synthetic identities" in text
    assert "**Nothing here was run against a real sign-in or a deployed Studio.**" in text
    assert "the operator's hosted check" in text
    assert "Neither result stands in for the other." in text
    assert "The tests for `entra-token` mode" in text


def test_the_token_mode_the_guide_describes_is_the_one_the_server_has() -> None:
    from workflow_studio_server import entra_token, hosted

    assert hosted.MODES == ("local", "entra", "entra-token")
    text = " ".join(GUIDES["sdk"].split())
    for mode in hosted.MODES:
        assert f"`{mode}`" in text
    source = (
        ROOT / "packages/workflow-studio-server/src/workflow_studio_server/entra_token.py"
    ).read_text(encoding="utf-8")
    assert entra_token.CLOCK_SKEW == 60 and "60 seconds of clock difference" in text
    assert "RS256" in source and "RS256" in text
    assert "An ID token is refused" in text
    assert "refused like any other token that is not an access token" in source


def test_the_hosted_apps_and_their_testers_stay_on_header_mode() -> None:
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    tester_image = dockerfile.rsplit("\nFROM ", maxsplit=1)[-1]
    assert tester_image.splitlines()[0].endswith(" AS runtime")
    assert "STUDIO_SIGN_IN_MODE=entra " in tester_image
    assert "entra-token" not in tester_image
    tester = (ROOT / "docs/reference/tester-guide.md").read_text(encoding="utf-8")
    assert "entra-token" not in tester
    assert "browser sign-in" in tester
    # What the testers are told the sandbox does not prove is unchanged.
    assert "client token sign-in" in " ".join(tester.split())
    text = " ".join(GUIDES["sdk"].split())
    assert "keep the `entra` mode and the browser sign-in that the tester guide describes" in text


def test_every_studio_command_takes_the_timeout_the_guide_describes() -> None:
    from workflow_studio_sdk.transports import _check_request_timeout

    available = commands()
    for command in LANE_COMMANDS - {"login"}:
        assert "--timeout" in available[command], command
    for command in ("inspect", "request-status", "give-up", "login"):
        assert "--timeout" in available[command], command
    parser = cli._parser()
    raw_help = parser.format_help() + "".join(
        sub.format_help()
        for sub in next(a.choices for a in parser._actions if getattr(a, "choices", None)).values()
    )
    help_text = " ".join(raw_help.split())
    assert "default 60 for case runs, 5 otherwise" in help_text
    assert "default 60 for case runs, 15 otherwise" in help_text
    text = " ".join(GUIDES["sdk"].split())
    assert "`--timeout SECONDS`, from 0.01 to 300" in text
    assert "waits 60 seconds" in text and "every other command waits 5" in text
    assert "the default for a case run is 60 seconds and for anything else 15" in text
    assert _check_request_timeout(0.01) == 0.01 and _check_request_timeout(300) == 300
    for refused in (0.001, 301):
        with pytest.raises(ValueError):
            _check_request_timeout(refused)


def test_offline_refusals_name_the_block_and_the_field_as_the_guide_shows(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import json

    template = (
        ROOT / "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/supplier-onboarding"
    )
    content = json.loads((template / "workflow.bundle.json").read_text(encoding="utf-8"))["content"]
    text = GUIDES["sdk"]

    second = json.loads(json.dumps(content))
    review = next(node for node in second["workflow"]["nodes"] if node["id"] == "review")
    second["workflow"]["nodes"].append({**review, "id": "review2"})
    for edge in second["workflow"]["edges"]:
        if edge["source"] == "review" and edge["target"] == "save":
            edge["target"] = "review2"
            second["workflow"]["edges"].append({**edge, "source": "review2", "target": "save"})
            break
    wrong_type = json.loads(json.dumps(content))
    wrong_type["tests"][1]["name"] = 12345
    for name, document, expected in (
        ("second", second, {"field": "workflow", "node_id": "review2"}),
        ("typed", wrong_type, {"field": "tests.1.name"}),
    ):
        source = tmp_path / f"{name}.json"
        source.write_text(json.dumps(document), encoding="utf-8")
        assert cli.main(["pack", str(source), str(tmp_path / f"{name}.bundle.json")]) == 2
        reported = json.loads(capsys.readouterr().out)
        assert {key: reported.get(key) for key in expected} == expected
        assert reported["code"] == "invalid_document" and reported["error_count"] == 1
        assert "tests.1.name" in text and "review2" in text
        assert not (tmp_path / f"{name}.bundle.json").exists()


def test_the_guides_do_not_say_which_forbidden_person_an_activation_refusal_names() -> None:
    # The endpoint gives an editor, a submitter and a confirmer one and the same refusal, so a
    # guide may not quote words that tell them apart or imply it reveals who confirmed. Nor do
    # the guides promise how that refusal is ordered against a missing or damaged case record.
    for name, text in GUIDES.items():
        flat = " ".join(text.split())
        assert "You confirmed the cases and summary" not in flat, name
        assert "A person who only confirmed" not in flat, name
        assert "no case evidence" not in flat, name
        assert "case evidence damaged" not in flat, name
    flat = " ".join(GUIDES["sdk"].split())
    assert "does not say which of those a person was" in flat
