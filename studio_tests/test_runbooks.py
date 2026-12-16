"""The runbooks of `docs/runbooks/` keep to the design (lane 8D, PC-18).

OP-01 names eight runbooks: deploy, roll back, restore from backup, rotate the key, suspend
or retire a version, respond to an incident, review access, and tear down. These checks
hold what can be held offline:

* all eight exist, in the index, in one shape, with a stop and a record;
* none holds a command the design forbids: a shell against the database (`AR-28`), a read
  of a secret's value, a purge, a resource-group deletion, or a destructive git command;
* none holds a subscription, tenant, resource-group, network or address value, or a secret;
* each says what only it can say: the deploy runbook deploys by digest and previews first,
  the roll-back runbook never goes back by tag, the restore runbook restores to a new server
  and ends in the reconciliation, the tear-down runbook removes only what the sandbox made;
* the record of who followed which runbook claims nothing that has not been done.

They do not show that a runbook works. `PC-18` asks that each has been followed once by a
person or a session that did not write it, in development or test, and that is a record in
`docs/runbooks/followed-record.md`, not a test.
"""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNBOOKS = ROOT / "docs" / "runbooks"
INDEX = RUNBOOKS / "README.md"
RECORD = RUNBOOKS / "followed-record.md"
EIGHT = [
    ("R-01", "deploy"),
    ("R-02", "roll-back"),
    ("R-03", "restore-from-backup"),
    ("R-04", "rotate-key"),
    ("R-05", "suspend-or-retire-version"),
    ("R-06", "respond-to-incident"),
    ("R-07", "review-access"),
    ("R-08", "tear-down"),
]
FILES = [RUNBOOKS / f"{name}.md" for _, name in EIGHT]
ALL = [INDEX, RECORD, *FILES]
SECTIONS = [
    "When to use this",
    "Who does it",
    "Before you start",
    "Steps",
    "Check it worked",
    "Stop conditions",
    "What to record",
]


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def sections(path: Path) -> dict[str, str]:
    parts = re.split(r"^## (.+)$", read(path), flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def table(text: str) -> list[dict[str, str]]:
    lines = [line.strip() for line in text.splitlines() if line.strip().startswith("|")]
    header = [cell.strip() for cell in lines[0].strip("|").split("|")]
    return [
        dict(zip(header, [cell.strip() for cell in line.strip("|").split("|")], strict=True))
        for line in lines[2:]
    ]


def test_the_eight_runbooks_exist_and_the_index_lists_them_in_order():
    for path in FILES:
        assert path.is_file(), path
    rows = table(read(INDEX).split("## The eight runbooks", 1)[1].split("\n## ", 1)[0])
    assert [row["Runbook"] for row in rows] == [rid for rid, _ in EIGHT]
    for row, (_, name) in zip(rows, EIGHT, strict=True):
        assert f"({name}.md)" in row["Title"], row


@pytest.mark.parametrize(("rid", "name"), EIGHT)
def test_each_runbook_has_the_one_shape(rid, name):
    path = RUNBOOKS / f"{name}.md"
    text = read(path)
    assert re.match(r"# .+\n", text)
    assert re.search(
        rf"^Runbook {rid} · Independent validation pending \(PC-18\)$", text, re.MULTILINE
    ), path
    found = sections(path)
    assert list(found)[: len(SECTIONS)] == SECTIONS, list(found)
    assert len(re.findall(r"^\d+\. ", found["Steps"], re.MULTILINE)) >= 5
    assert len(re.findall(r"^- ", found["Stop conditions"], re.MULTILINE)) >= 3
    assert len(re.findall(r"^- ", found["What to record"], re.MULTILINE)) >= 3
    # Who may do it, and who may not: no runbook leaves a single person with everything.
    assert re.search(r"\bmust not\b|\bnever\b", found["Who does it"]), path
    assert len(re.findall(r"\b(?:AR|ID|SE|IN|OP|DM|DA|WK)-\d\d\b", text)) >= 2, path


@pytest.mark.parametrize("path", FILES, ids=lambda p: p.name)
def test_a_runbook_names_people_by_role_and_asks_for_no_secret(path):
    text = read(path)
    assert re.search(r"\b(?:release owner|operator|delivery lead|owner)\b", text, re.I)
    # A person is never asked to type, paste or read out a key, a token or a password.
    for line in text.splitlines():
        if re.search(
            r"\b(?:paste|type in|read out|copy)\b.*\b(?:key|token|password|secret)\b", line, re.I
        ):
            assert re.search(r"\b(?:never|not|no)\b", line, re.I), line


FORBIDDEN = {
    "a shell against the database (AR-28)": re.compile(
        r"\b(?:psql|pg_dump|pg_restore|sqlcmd|mysql)\b|\b(?:delete from|drop (?:table|database|schema)"
        r"|truncate table|alter table|insert into)\b|\bupdate \w+ set\b",
        re.I,
    ),
    "a read of a secret's value": re.compile(
        r"secret (?:show|download)|get-azkeyvaultsecret|--query\s+['\"]?value|"
        r"--include-value|\bcat\b.*\.(?:key|pem)\b",
        re.I,
    ),
    "deleting a resource group": re.compile(r"\bgroup delete\b|remove-azresourcegroup", re.I),
    "a destructive git command": re.compile(
        r"git (?:stash|reset --hard|clean|push (?:--force|-f))|--force\b", re.I
    ),
    "a privileged or piped command": re.compile(
        r"\bsudo\b|rm -rf|chmod 777|curl [^|\n]*\|\s*(?:ba)?sh", re.I
    ),
    "a token or key pasted in": re.compile(r"Bearer [A-Za-z0-9._-]{20,}|eyJ[A-Za-z0-9_-]{10,}"),
}


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_no_runbook_holds_a_command_the_design_forbids(path):
    text = read(path)
    for label, pattern in FORBIDDEN.items():
        assert not pattern.search(text), (path.name, label, pattern.search(text).group())
    # A purge is only ever mentioned to say it is not done.
    for line in text.splitlines():
        if re.search(r"\bpurge\b", line, re.I):
            assert re.search(
                r"\b(?:not|never|nothing|no|cannot|without|unless|protection)\b", line, re.I
            ), line


def test_the_forbidden_patterns_find_what_they_should():
    samples = [
        "run psql against the server",
        "DELETE FROM runs",
        "az keyvault secret show --name x",
        "az group delete --name x",
        "git reset --hard",
        "sudo systemctl stop x",
        "Authorization: Bearer " + "A" * 30,
    ]
    for sample in samples:
        assert any(pattern.search(sample) for pattern in FORBIDDEN.values()), sample
    assert not any(
        p.search("The reconciliation lists every lost grant.") for p in FORBIDDEN.values()
    )


GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?![\w.])")
HOST = re.compile(
    r"[a-z0-9-]+\.(?:azurecontainerapps\.io|azurecr\.io|vault\.azure\.net|"
    r"postgres\.database\.azure\.com|database\.windows\.net|azure-api\.net|azurewebsites\.net|"
    r"blob\.core\.windows\.net|visualstudio\.com|onmicrosoft\.com)",
    re.I,
)
OTHER = re.compile(
    r"/(?:subscriptions|resourceGroups|providers)/|\b[\w.+-]+@[\w-]+\.[\w.-]+\b|dev\.azure\.com/\S+"
    r"|-----BEGIN [A-Z ]*KEY-----",
    re.I,
)
DOCUMENTATION = ("127.0.0.1", "192.0.2.", "198.51.100.", "203.0.113.")


def values_in(text: str) -> list[str]:
    found = [m.group() for m in GUID.finditer(text)]
    found += [m.group() for m in IPV4.finditer(text) if not m.group().startswith(DOCUMENTATION)]
    found += [m.group() for m in HOST.finditer(text)]
    found += [m.group() for m in OTHER.finditer(text)]
    found += [
        m.group()
        for m in re.finditer(r"(?<![\w+/=-])[A-Za-z0-9+/_-]{40,}={0,2}(?![\w+/=-])", text)
        if re.fullmatch(r"[0-9a-fA-F]{40,}", m.group())
        or (
            re.search(r"[A-Z]", m.group())
            and re.search(r"[a-z]", m.group())
            and re.search(r"\d", m.group())
        )
    ]
    return found


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_no_runbook_holds_an_environment_value_or_a_secret(path):
    assert values_in(read(path)) == []


def test_the_value_scan_finds_what_it_should():
    synthetic = (
        "0c4f1a52-7d3e-4b8a-9f21-5e6d7c8b9a01 10.20.30.40 app.azurecontainerapps.io "
        "/subscriptions/x person@example.test " + "aB3" * 15
    )
    assert len(values_in(synthetic)) == 6
    assert values_in("127.0.0.1 and 192.0.2.4 and a_long_name_" * 3) == []


@pytest.mark.parametrize("path", ALL, ids=lambda p: p.name)
def test_every_relative_link_resolves(path):
    for target in re.findall(r"\]\(([^)\s]+)\)", read(path)):
        if re.match(r"[a-z]+:", target) or target.startswith("#"):
            continue
        assert (path.parent / target.split("#")[0]).exists(), (path.name, target)


# --- what each runbook must say ---------------------------------------------------------------


def body(name: str) -> str:
    return read(RUNBOOKS / f"{name}.md")


@pytest.mark.parametrize(
    ("name", "phrases"),
    [
        (
            "deploy",
            [
                "by digest",
                "preview",
                "smoke check",
                "migration",
                "standby",
                "named approval",
                "second pass",
                "nobody sees a key",
                "approves each new",
            ],
        ),
        (
            "roll-back",
            [
                "previous digests",
                "never by tag",
                "split across two deployments",
                "row-upgrade",
                "smoke check",
                "signature",
            ],
        ),
        (
            "restore-from-backup",
            [
                "new server",
                "just-in-time",
                "roles script",
                "reconciliation",
                "refuses",
                "lost decisions",
                "14 days",
                "never over the live server",
            ],
        ),
        (
            "rotate-key",
            [
                "rotate-key",
                "no person",
                "prints nothing",
                "restart",
                "batches",
                "14 days",
                "named approval",
                "purge protection",
            ],
        ),
        (
            "suspend-or-retire-version",
            [
                "disposable release",
                "state transitions",
                "suspend",
                "restore",
                "decline",
                "retire",
                "14 days",
                "activated again",
            ],
        ),
        (
            "respond-to-incident",
            [
                "block",
                "audit chain",
                "anchor",
                "key ring",
                "origin",
                "security contact",
                "do not delete",
                "evidence",
            ],
        ),
        (
            "review-access",
            [
                "ReleaseOwner",
                "Developer",
                "standing access",
                "contributor",
                "scope grants",
                "calling applications",
                "blocks",
                "break-glass",
                "just-in-time",
            ],
        ),
        (
            "tear-down",
            [
                "only what the sandbox created",
                "reverse order",
                "never removed by this runbook",
                "pull identity",
                "role assignment",
                "container environment",
                "registry",
                "network",
                "purge",
            ],
        ),
    ],
)
def test_each_runbook_says_what_only_it_can_say(name, phrases):
    text = body(name).lower()
    for phrase in phrases:
        assert phrase.lower() in text, (name, phrase)


def test_the_incident_runbook_covers_each_alert_and_a_general_order():
    text = body("respond-to-incident")
    assert len(re.findall(r"^### ", text, re.MULTILINE)) >= 8
    for alert in (
        "Audit chain",
        "Anchor stream",
        "Image or revision origin",
        "Sign-in refusals",
        "Model failing",
        "Data marker",
    ):
        assert alert in text, alert


def test_the_tear_down_runbook_never_removes_the_shared_things_or_the_group():
    text = body("tear-down")
    never = text.split("## Never removed by this runbook", 1)[1].split("\n## ", 1)[0]
    for item in ("pull identity", "role assignment", "container environment", "registry", "image"):
        assert item in never, item
    assert "resource group" in never and "network" in never


# --- the record of who followed what ----------------------------------------------------------


def test_the_record_claims_nothing_that_has_not_been_done():
    rows = table(read(RECORD).split("## Record", 1)[1].split("\n## ", 1)[0])
    assert [row["Runbook"] for row in rows] == [rid for rid, _ in EIGHT]
    for row in rows:
        if row["Followed by"] == "not yet followed":
            assert row["Date"] == row["Result"] == row["Environment"] == "-", row
        else:
            assert re.fullmatch(r"20\d\d-\d\d-\d\d", row["Date"]), row
            assert row["Environment"] in {"development", "test"}, row
            assert row["Result"] in {"followed without a stop", "stopped and reported"}, row
            assert "8D" not in row["Followed by"] and row["Followed by"] != row["Written by"], row
    assert "PC-18 is not met" in read(INDEX) or all(
        row["Followed by"] != "not yet followed" for row in rows
    )
