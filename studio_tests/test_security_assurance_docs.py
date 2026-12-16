"""The security assurance documents stay true (lane 8C, PC-17).

`docs/security/` holds a register of the security tests (ST-01 to ST-43 and what this folder
adds), the written procedures for the ones that need a deployed environment, a threat model
and the deck for the customer's security session. These checks hold the documents to the
rules in `05-PLAN.md` and `08-SECURITY-AND-TESTS.md`, offline:

* every test is in the register once, with a status from a closed list;
* every claim that a test is built points at a test that exists, and every result claimed
  has a date and a run record;
* every procedure is used, every use exists, and every procedure keeps to ordinary access
  checks and read-backs of configuration;
* the threat model covers each threat that `08-SECURITY-AND-TESTS.md` section 6 requires;
* the deck covers every connection with a baseline;
* none of them holds a subscription, tenant, resource-group, network or address value.

They read only files in this repository and make no network call. They do not read
`source-of-truth/`, which only the planning session changes.
"""

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SECURITY = ROOT / "docs" / "security"
REGISTER = SECURITY / "test-register.md"
PROCEDURES = SECURITY / "procedures.md"
THREATS = SECURITY / "threat-model.md"
DECK = SECURITY / "security-session-deck.md"
INDEX = SECURITY / "README.md"
OWNED = (INDEX, REGISTER, PROCEDURES, THREATS, DECK)

LANES = {
    *(f"6{c}" for c in "ABCDEFG"),
    "7A", "7B1", "7B2", "7C", "7D", "7E", "7F", "7G", "7H", "7I", "7J", "7K",
    *(f"8{c}" for c in "ABCDE"),
    *(f"9{c}" for c in "ABCDEFGHI"),
    "10A", "10B", "10C", "10D", "11A", "11B", "11C", "12A", "12B", "12C",
}  # fmt: skip
STATUSES = {"built", "partial", "planned", "not-applicable", "ends-with-removal"}
SECURITY_TESTS = [f"ST-{n:02d}" for n in range(1, 37)]
ADDED_TESTS = [f"NEW-{n:02d}" for n in range(1, 9)] + ["A-01", "A-02"]
RANGE_ROW = "ST-37 to ST-43"
THREAT_IDS = [f"TM-{n:02d}" for n in range(1, 25)]
CONNECTIONS = [f"C-{n:02d}" for n in range(1, 23)]
PROCEDURE_LABELS = ["Purpose", "Who", "Before", "Steps", "Expected", "Refused", "Record", "Stop"]
NOT_DONE = [
    "No forged or altered tokens",
    "No scanning or probing of addresses",
    "No load or fuzzing",
    "No attempt to bypass a control",
    "No reading of secret values",
    "No use of another person's sign-in",
]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def section(text: str, heading: str) -> str:
    match = re.search(rf"^## {re.escape(heading)}\s*$", text, re.MULTILINE)
    assert match, f"missing section: {heading}"
    rest = text[match.end() :]
    end = re.search(r"^## ", rest, re.MULTILINE)
    return rest[: end.start()] if end else rest


def table(text: str) -> list[dict[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    assert len(lines) >= 3, "no table"
    split = lambda line: [cell.strip() for cell in line.strip("|").split("|")]  # noqa: E731
    header = split(lines[0])
    assert set(lines[1].replace("|", "").replace(":", "").strip()) <= {"-", " "}
    rows = []
    for line in lines[2:]:
        cells = split(line)
        assert len(cells) == len(header), line
        rows.append(dict(zip(header, cells, strict=True)))
    return rows


@pytest.fixture(scope="module")
def register() -> list[dict[str, str]]:
    return table(section(read(REGISTER), "Register"))


@pytest.fixture(scope="module")
def procedure_ids() -> list[str]:
    return re.findall(r"^### (P-\d\d)\b", read(PROCEDURES), re.MULTILINE)


def tokens(cell: str) -> list[str]:
    return [] if cell in ("", "-") else [part.strip() for part in re.split(r"[;,]", cell)]


def test_the_documents_exist():
    for path in OWNED:
        assert path.is_file(), path


def test_the_register_lists_every_security_test_once(register):
    ids = [row["Test"] for row in register]
    assert sorted(ids) == sorted([*SECURITY_TESTS, RANGE_ROW, *ADDED_TESTS])
    assert len(ids) == len(set(ids))
    assert all(row["Proves"] for row in register)


def test_every_row_uses_a_known_status_lane_and_check(register):
    for row in register:
        assert row["Status"] in STATUSES, row["Test"]
        for lane in tokens(row["Lane"]):
            assert lane in LANES, (row["Test"], lane)
        for check in tokens(row["Check"]):
            assert re.fullmatch(r"PC-(0[1-9]|[12]\d|3[0-5])", check), (row["Test"], check)
        if row["Status"] in ("planned", "partial", "ends-with-removal"):
            assert tokens(row["Lane"]), f"{row['Test']} names no lane that builds the rest"
        if row["Status"] != "not-applicable":
            assert tokens(row["Check"]), f"{row['Test']} names no check"


def test_a_not_applicable_row_says_which_decision_excludes_it(register):
    rows = [row for row in register if row["Status"] == "not-applicable"]
    assert {row["Test"] for row in rows} == {"ST-21", "ST-24", "ST-27", RANGE_ROW}
    for row in rows:
        assert re.search(r"\b(AR|DA|PR)-\d\d\b", row["Proves"] + row["Held by"]), row["Test"]


def functions_in(path: Path) -> set[str]:
    tree = ast.parse(read(path))
    return {n.name for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)}


def test_every_built_claim_points_at_tests_that_exist(register):
    for row in register:
        held = re.findall(r"`([^`]+)`", row["Held by"])
        if row["Status"] in ("built", "partial"):
            assert held, f"{row['Test']} is {row['Status']} and cites nothing"
        else:
            assert not held, f"{row['Test']} is {row['Status']} yet cites tests"
        for entry in held:
            path, _, name = entry.partition("::")
            assert (ROOT / path).is_file(), (row["Test"], entry)
            if name:
                assert name in functions_in(ROOT / path), (row["Test"], entry)


def test_a_result_is_claimed_only_for_what_was_run(register):
    for row in register:
        result = row["Result"]
        if row["Status"] in ("built", "partial"):
            assert re.fullmatch(r"passed 20\d\d-\d\d-\d\d", result), (row["Test"], result)
        elif row["Status"] == "not-applicable":
            assert result == "not applicable", row["Test"]
        else:
            assert result == "not run", (row["Test"], result)
    record = section(read(REGISTER), "Run record")
    assert re.search(r"^- Date: 20\d\d-\d\d-\d\d$", record, re.MULTILINE)
    assert re.search(r"^- Based on: [0-9a-f]{7,12}$", record, re.MULTILINE)
    assert re.search(r"^- Command: `.+`$", record, re.MULTILINE)
    assert re.search(r"^- Result: \d+ passed, 0 failed$", record, re.MULTILINE)


def test_every_procedure_is_used_and_every_use_exists(register, procedure_ids):
    assert procedure_ids == sorted(set(procedure_ids)) and len(procedure_ids) >= 9
    used = {p for row in register for p in tokens(row["Procedure"])}
    assert used <= set(procedure_ids), used - set(procedure_ids)
    assert set(procedure_ids) <= used, set(procedure_ids) - used
    needs_one = {"ST-12", "ST-13", "ST-22", "ST-23", "ST-25", "ST-26", "ST-28", "ST-34"}
    for row in register:
        if row["Test"] in needs_one:
            assert tokens(row["Procedure"]), f"{row['Test']} needs a deployed environment"


def test_a_procedure_is_an_ordinary_check_with_a_stop_and_a_record():
    text = read(PROCEDURES)
    limits = section(text, "What these procedures do not do")
    for phrase in NOT_DONE:
        assert phrase in limits, phrase
    for block in re.split(r"^(?=### P-\d\d)", text, flags=re.MULTILINE)[1:]:
        title = block.splitlines()[0]
        labels = re.findall(r"^\*\*([A-Za-z ]+)\.\*\*", block, re.MULTILINE)
        assert labels == PROCEDURE_LABELS, (title, labels)
        # Every procedure names a place where an operator stops and reports.
        stop = block.split("**Stop.**", 1)[1]
        assert stop.strip(), title


def test_the_threat_model_covers_every_required_threat(register, procedure_ids):
    rows = table(section(read(THREATS), "Threats"))
    assert [row["ID"] for row in rows] == THREAT_IDS
    register_ids = {row["Test"] for row in register}
    for row in rows:
        for column in ("Threat", "Stops it", "Detects it", "Tests", "Today", "Left over"):
            assert row[column] and row[column] != "-", (row["ID"], column)
        for ref in tokens(row["Tests"]):
            if re.fullmatch(r"ST-\d\d", ref):
                assert ref in register_ids or 37 <= int(ref[3:]) <= 43, (row["ID"], ref)
            elif ref.startswith("P-"):
                assert ref in procedure_ids, (row["ID"], ref)
            elif ref.startswith("PC-"):
                assert re.fullmatch(r"PC-(0[1-9]|[12]\d|3[0-5])", ref), (row["ID"], ref)
            else:
                assert ref in register_ids or ref.startswith("runbook:"), (row["ID"], ref)


def test_the_threat_model_names_each_gap_the_plan_says_it_must_record():
    text = read(THREATS).lower()
    for phrase in (
        "cannot tell whether",  # the broker (SE-13)
        "signing key and can write to the database",  # 06-SPECS section 5, item 10
        "purge",  # the monitoring workspace and the anchors
        "same outbound address",  # development reaching test, and the rest of the network
        "one subnet",  # private endpoints shared by development and test
        "contributor role",  # who can push an image in the sandbox and development
        "whoever can administer",  # the vault that holds the image-signing key
        "keeps of a prompt",  # the model gateway (DA-13)
        "the owner",  # decisions that stay with the owner
    ):
        assert phrase in text, phrase


def test_the_deck_covers_the_architecture_and_every_connection():
    text = read(DECK)
    titles = re.findall(r"^## (.+)$", text, re.MULTILINE)
    for needed in (
        "System context",
        "Production",
        "Development and test",
        "Inside `studio`",
        "Connections",
        "Identity",
        "A request",
        "Telemetry",
        "Tamper",
        "Supply chain",
        "Threats",
        "Test results",
        "What we ask",
    ):
        assert any(needed in title for title in titles), needed
    assert text.count("```mermaid") >= 5
    connections = section(text, "Connections")
    rows = table(connections.split("**Legend.**")[0])
    assert [row["ID"] for row in rows] == CONNECTIONS
    assert all(row["Baseline"] and row["Baseline"] != "-" for row in rows)
    assert "**Legend.**" in connections


def test_the_decks_test_counts_are_the_registers(register):
    shown = {row["Status"]: int(row["Rows"]) for row in table(section(read(DECK), "Test results"))}
    counted = {status: 0 for status in sorted(STATUSES)}
    for row in register:
        counted[row["Status"]] += 1
    assert shown == counted
    claimed = int(re.search(r"^- (\d+) rows cite tests", read(DECK), re.MULTILINE).group(1))
    assert claimed == sum(row["Result"].startswith("passed") for row in register)


def test_every_test_named_anywhere_in_the_register_exists():
    for entry in re.findall(r"`([^`\s]+\.py::[^`\s]+)`", read(REGISTER)):
        path, _, name = entry.partition("::")
        assert (ROOT / path).is_file(), entry
        assert name in functions_in(ROOT / path), entry


# --- no environment values, no secrets ------------------------------------------------------

GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
DOCUMENTATION_ADDRESSES = ("127.0.0.1", "192.0.2.", "198.51.100.", "203.0.113.")
HOST = re.compile(
    r"[a-z0-9-]+\.(?:azurecontainerapps\.io|azurecr\.io|vault\.azure\.net|"
    r"postgres\.database\.azure\.com|database\.windows\.net|azure-api\.net|azurewebsites\.net|"
    r"blob\.core\.windows\.net|visualstudio\.com|onmicrosoft\.com)",
    re.IGNORECASE,
)
OTHER = {
    "an Azure resource path": re.compile(r"/(?:subscriptions|resourceGroups|providers)/", re.I),
    "an email address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    "an Azure DevOps address": re.compile(r"dev\.azure\.com/\S+", re.I),
    "a private-key block": re.compile(r"-----BEGIN [A-Z ]*KEY-----"),
}
LONG_STRING = re.compile(r"(?<![\w+/=-])[A-Za-z0-9+/_-]{40,}={0,2}(?![\w+/=-])")


def key_like(text: str) -> bool:
    """A long hex string, or a long mixed-case string with a digit. Test names are neither."""
    if re.fullmatch(r"[0-9a-fA-F]{40,}", text):
        return True
    body = text.rstrip("=")
    return bool(re.search(r"[A-Z]", body) and re.search(r"[a-z]", body) and re.search(r"\d", body))


def environment_values(text: str) -> list[str]:
    found = [f"a GUID: {m.group()[:8]}..." for m in GUID.finditer(text)]
    found += [
        f"an address: {m.group()}"
        for m in IPV4.finditer(text)
        if not m.group().startswith(DOCUMENTATION_ADDRESSES)
    ]
    found += [f"a host name: {m.group()}" for m in HOST.finditer(text)]
    for label, pattern in OTHER.items():
        found += [f"{label}: {m.group()[:12]}..." for m in pattern.finditer(text)]
    found += [
        f"a long key-like string: {m.group()[:8]}..."
        for m in LONG_STRING.finditer(text)
        if key_like(m.group())
    ]
    return found


@pytest.mark.parametrize("path", OWNED, ids=lambda p: p.name)
def test_no_document_holds_an_environment_value_or_a_secret(path):
    assert environment_values(read(path)) == []


def test_the_value_scan_itself_finds_what_it_should():
    synthetic = "\n".join(
        [
            "id 0c4f1a52-7d3e-4b8a-9f21-5e6d7c8b9a01",
            "address 10.20.30.40",
            "host example-app.azurecontainerapps.io",
            "path /subscriptions/abc",
            "mail person@example.test",
            "key " + "aB3" * 15,
            "hex " + "0123456789abcdef" * 4,
        ]
    )
    assert len(environment_values(synthetic)) == 7
    assert environment_values("local 127.0.0.1, documentation 192.0.2.7, version 1.2.3") == []
    # A long test name is not a key.
    assert environment_values("`studio_tests/test_x.py::test_" + "a_long_name_" * 5 + "`") == []


# --- links ---------------------------------------------------------------------------------


@pytest.mark.parametrize("path", OWNED, ids=lambda p: p.name)
def test_every_relative_link_resolves(path):
    for target in re.findall(r"\]\(([^)\s]+)\)", read(path)):
        if re.match(r"[a-z]+:", target) or target.startswith("#"):
            continue
        assert (path.parent / target.split("#")[0]).exists(), (path.name, target)
