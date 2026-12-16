"""First-run authoring from an empty folder, without a listener or real identities."""

import asyncio
import json
import sys
from contextlib import contextmanager
from io import StringIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from workflow_studio_sdk import AsyncClient, Client, StudioRequestError, doctor
from workflow_studio_sdk.cli import main
from workflow_studio_server import demo_identities, server, shipped_parts, type_packs
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

ORIGIN = "http://127.0.0.1:8788"
LOCAL = ["--origin", ORIGIN, "--access-code-stdin"]
PRICING = "pricing-review"
SUPPLIER = "supplier-onboarding"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    studio = Studio(tmp_path / "synthetic.sqlite")
    codes = {role: f"local-synthetic-{role}" for role in demo_identities.PERMISSIONS}
    app = create_app(studio, fixture_access={code: ("lab", role) for role, code in codes.items()})

    @contextmanager
    def transport(origin, **_kwargs):
        assert origin == ORIGIN
        with TestClient(app) as http:
            yield http

    @contextmanager
    def loopback(origin, **options):
        with transport(origin, **options) as http, Client(http) as client:
            yield client

    monkeypatch.setattr(Client, "loopback", loopback)
    monkeypatch.setattr(doctor, "LoopbackTransport", transport)
    try:
        yield studio, codes
    finally:
        studio.close()


@pytest.fixture
def command(workspace, monkeypatch, capsys):
    _, codes = workspace

    def run(role, *args, expected=0):
        monkeypatch.setattr(sys, "stdin", StringIO(codes[role] + "\n"))
        status = main([*args, *LOCAL])
        out = capsys.readouterr().out
        assert codes[role] not in out and "csrf" not in out
        assert status == expected, out[:300]
        return json.loads(out)

    return run


def test_seeded_start_selects_the_demo_without_importing_the_current_starter(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "workflow.bundle.json").write_text("not an import")
    (tmp_path / "index.html").write_text("Synthetic")
    calls = []
    monkeypatch.setattr(server, "run_server", lambda *a, **kw: calls.append((a, kw)))
    assert main(["dev", "--seeded", "--port", "8788", "--ui-directory", str(tmp_path)]) == 0
    assert len(calls) == 1
    args, options = calls[0]
    assert args == (8788, tmp_path, None)
    assert options["demo"] and options["new_database"]
    assert not options.get("review_fixtures") and options.get("bundle") is None


@pytest.mark.parametrize(
    "setting,value",
    [
        ("STUDIO_PROFILE", "production"),
        ("STUDIO_SIGN_IN_MODE", "entra-token"),
        ("STUDIO_DATABASE_URL", "postgresql://synthetic.invalid/workspace"),
    ],
)
def test_seeded_dev_requires_local_development(tmp_path, monkeypatch, capsys, setting, value):
    monkeypatch.setenv(setting, value)
    monkeypatch.setattr(server, "run_server", lambda *a, **kw: pytest.fail("unexpected start"))
    (tmp_path / "index.html").write_text("Synthetic")
    assert main(["dev", "--port", "8788", "--ui-directory", str(tmp_path), "--seeded"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "seeded_local_only"


def test_seeded_mode_rejects_an_explicit_import(monkeypatch, capsys):
    monkeypatch.setattr(server, "run_server", lambda *a, **kw: pytest.fail("unexpected start"))
    assert main(["dev", "--port", "8788", "--seeded", "--bundle", "starter.json"]) == 2
    assert json.loads(capsys.readouterr().out)["code"] == "seeded_bundle_conflict"


def test_typed_discovery_and_old_default_across_clients(workspace, command):
    service, codes = workspace
    demo_identities.seed_demo(service, "lab")
    offered = command("analyst", "types")
    assert {t["version"] for t in offered if t["id"] == PRICING} >= {1, 2, 3}
    with Client.loopback(ORIGIN) as client:
        client.sign_in_fixture(codes["analyst"])
        listings = client.types()
        assert [entry.model_dump() for entry in listings] == offered
        assert client.get_type(PRICING).version == 1
        assert (
            client.get_type(PRICING, version=2).pin() == type_packs.get(PRICING, 2).descriptor.pin()
        )
        reserved = next(t.workflow_id for t in listings if t.id == PRICING and t.version == 1)
        for version in (True, 0, -1, 2**31):
            with pytest.raises(ValueError):
                client.get_type(PRICING, version=version)
            with pytest.raises(ValueError):
                client.create_from_type(PRICING, "bad", "Synthetic", version=version)

        async def exercise():
            async with AsyncClient(client) as author:
                assert await author.types() == listings
                assert (await author.get_type(PRICING, version=3)).version == 3
                draft = await author.create_from_type(
                    PRICING, "pricing-async", "Pricing", version=3
                )
                assert draft["spec"]["certified_type"]["version"] == 3
                return await author.create_from_type(PRICING, reserved, "Legacy pricing")

        assert asyncio.run(exercise())["spec"]["certified_type"]["version"] == 1
    draft = command("analyst", "create-from-type", SUPPLIER, "new-supplier", "Supplier")
    assert draft["spec"]["certified_type"]["version"] == 1


@pytest.mark.parametrize("bad", ["duplicate", "pin", "version", "digest"])
def test_discovery_rejects_ambiguous_or_invalid_pins(workspace, command, bad):
    _seed(workspace)
    offered = command("analyst", "types")
    if bad == "duplicate":
        offered.append(offered[0])
    elif bad == "pin":
        offered[0]["pin"]["id"] = "unexpected"
    elif bad == "version":
        offered[0]["version"] = True
    else:
        offered[0]["pin"]["digest"] = "invalid"

    def request(method, path, **kwargs):
        value = {"csrf": "valid"} if path == "/api/session" else offered
        return SimpleNamespace(status_code=200, json=lambda: value)

    with Client(SimpleNamespace(request=request)) as client, pytest.raises(StudioRequestError):
        client.types()


@pytest.mark.parametrize("bad", ["id", "version", "digest"])
def test_discovery_checks_the_requested_definition_and_digest(bad):
    kind = type_packs.get(PRICING, 2).descriptor
    record = {"definition": kind.document(), "pin": kind.pin().model_dump()}
    if bad == "digest":
        record["pin"]["digest"] = "0" * 64

    def request(method, path, **kwargs):
        value = {"csrf": "valid"} if path == "/api/session" else record
        return SimpleNamespace(status_code=200, json=lambda: value)

    with Client(SimpleNamespace(request=request)) as client, pytest.raises(StudioRequestError):
        client.get_type(SUPPLIER if bad == "id" else PRICING, version=3 if bad == "version" else 2)


def _seed(workspace):
    service, _ = workspace
    demo_identities.seed_demo(service, "lab")


@pytest.mark.parametrize(
    "kind,version,workflow",
    [
        (PRICING, 2, "pricing-desk"),
        (SUPPLIER, 1, "supplier-check"),
    ],
)
def test_guide_handoff_uses_a_new_id_and_independent_owner(
    workspace, command, tmp_path, kind, version, workflow
):
    _seed(workspace)
    check = ["doctor", "--type", kind, "--type-version", str(version), "--workflow-id", workflow]
    before = workspace[0].db.total_changes
    report = command("analyst", *check)["live"]
    assert report["ready"] and report["type"]["usable"]
    assert report["type"]["blockers"] == []
    assert workspace[0].db.total_changes == before
    draft = command(
        "analyst",
        "create-from-type",
        kind,
        workflow,
        "Synthetic",
        "--type-version",
        str(version),
        *(["--optional", "extract"] if kind == PRICING else []),
    )
    assert draft["spec"]["certified_type"]["version"] == version
    assert draft["revision"] == 1
    again = command("analyst", *check, expected=1)["live"]["type"]
    assert {b["code"] for b in again["blockers"]} == {"workflow_exists"}
    cases = command("analyst", "cases", workflow, "1", "--definitions")
    source = tmp_path / "cases.json"
    source.write_text(json.dumps(cases))
    panel = command("analyst", "run-cases", workflow, "1", str(source))
    assert panel["can_confirm"], panel["blockers"]
    assert len(panel["run"]["results"]) >= 3
    assert all(result["passed"] for result in panel["run"]["results"])
    assert {case["expected_outcome"] for case in cases} == {"approved", "returned"}
    source.write_text(json.dumps(panel))
    assert command("analyst", "confirm-cases", workflow, str(source))["ready"]
    release = command("analyst", "submit-for-activation", workflow, "1")
    assert release["version"] == 1
    evidence = command("release-owner", "release-evidence", release["id"])
    assert evidence["confirmation"]["confirmed_by"] == "analyst"
    assert evidence["release_digest"] == release["digest"]
    assert command("analyst", "activate", release["id"], expected=2)["code"] == "permission_denied"
    assert command("release-owner", "activate", release["id"])["status"] == "active"


def test_doctor_distinguishes_offered_installed_approved_and_usable(workspace, command):
    service, _ = workspace
    demo_identities.seed_local_roles(service, "lab")

    def check(role="analyst", kind=SUPPLIER, version="1"):
        report = command(role, "doctor", "--type", kind, "--type-version", version, expected=1)[
            "live"
        ]
        assert not report["ready"]
        state = report["type"]
        assert not state["usable"]
        assert all(b["role"] and b["action"] for b in state["blockers"])
        return state

    assert not check(version="99")["offered"]
    available = check()
    assert available["offered"] and not available["installed"] and not available["approved"]
    assert any("--seeded" in b["action"] for b in available["blockers"])
    shipped_parts.register_pending(service, "lab")
    pending = check()
    assert pending["installed"] and not pending["approved"]
    assert {b["role"] for b in pending["blockers"]} == {"release-owner"}
    assert {b["code"] for b in pending["blockers"]} == {"operation_unapproved", "rule_unapproved"}
    for operation in type_packs.get(SUPPLIER).operations:
        service.approve("lab", operation.id, actor="release-owner")
    assert {b["code"] for b in check()["blockers"]} == {"rule_unapproved"}


@pytest.mark.parametrize("missing", ["runtime", "logic"])
def test_doctor_stops_at_an_incompatible_runtime_or_missing_rule_support(
    workspace, command, monkeypatch, missing
):
    _seed(workspace)
    original = Client._call

    def read(client, method, path, *args, **kwargs):
        if path == "/api/logic/approvals?include_context=true":
            pytest.fail("No rule support was advertised.")
        result = original(client, method, path, *args, **kwargs)
        if path == "/api/capabilities":
            if missing == "runtime":
                result["runtime_version"] = "0.0.1"
            else:
                result["workflow_schema_versions"] = [1, 2, 3]
        return result

    monkeypatch.setattr(Client, "_call", read)
    report = command("analyst", "doctor", "--type", SUPPLIER, expected=1)["live"]
    assert not report["ready"] and not report["type"]["usable"]
    blocker = report["type"]["blockers"][0]
    assert blocker["role"] == "developer" and blocker["action"]
    assert blocker["code"] == (
        "incompatible_runtime" if missing == "runtime" else "logic_unavailable"
    )


def test_doctor_never_counts_an_import_staged_for_another_workflow(workspace, command):
    service, _ = workspace
    demo_identities.seed_local_roles(service, "lab")
    from workflow_studio_sdk.starter import init_project

    bundle = init_project(Path("starter"), SUPPLIER)
    service.import_workflow("lab", bundle.dumps(), logic=True)
    for operation in bundle.content.operations:
        service.approve("lab", operation.id, actor="release-owner")
    state = command(
        "analyst", "doctor", "--type", SUPPLIER, "--workflow-id", "new-intake", expected=1
    )["live"]["type"]
    assert not state["installed"] and not state["usable"]
    assert {b["code"] for b in state["blockers"]} == {"rule_missing"}


def test_doctor_checks_author_rights_and_reserved_ids(workspace, command):
    _seed(workspace)
    state = command("requester", "doctor", "--type", SUPPLIER, expected=1)["live"]["type"]
    assert state["approved"] and not state["usable"]
    assert state["blockers"][0]["role"] == "analyst"
    state = command(
        "analyst", "doctor", "--type", PRICING, "--workflow-id", "another-id", expected=1
    )["live"]["type"]
    assert state["version"] == 1
    assert state["blockers"][0]["code"] == "workflow_mismatch"


def test_pricing_case_mismatch_cannot_be_confirmed(workspace):
    _seed(workspace)
    with Client.loopback(ORIGIN) as author:
        author.sign_in_fixture(workspace[1]["analyst"])
        workflow = "pricing-mismatch"
        author.create_from_type(
            PRICING, workflow, "Synthetic pricing", version=2, optional=["extract"]
        )
        examples = author.read_cases(workflow, 1).cases
        # Add a deliberately inconsistent example without altering the shipped cases.
        approved = next(case for case in examples if case["expected_outcome"] == "approved")
        mismatch = {**approved, "name": "unexpected-rejection", "action": "reject"}
        panel = author.run_cases(workflow, 1, [*examples, mismatch])
        assert not panel.can_confirm and "Every example case must pass." in panel.blockers
        assert any(
            not row["passed"] and row["name"] == "unexpected-rejection" for row in panel.run.results
        )
        with pytest.raises(StudioRequestError) as refused:
            author.confirm_cases(workflow, panel)
        assert refused.value.code == "type_cases_failing"


@pytest.mark.parametrize(("fixtures", "profile"), [(False, "development"), (True, "production")])
def test_the_seed_itself_refuses_nonfixture_or_production_workspaces(tmp_path, fixtures, profile):
    from workflow_studio_server.contracts import Denied

    service = Studio(tmp_path / "unseeded.sqlite", fixtures=fixtures)
    try:
        service.profile = profile
        before = service.db.total_changes
        with pytest.raises(Denied) as refusal:
            demo_identities.seed_demo(service, "lab")
        assert refusal.value.code == "fixtures_refused"
        assert service.db.total_changes == before
    finally:
        service.close()


def test_doctor_explains_missing_sign_in_and_conflicts_across_pricing_versions(
    workspace, command, capsys
):
    _seed(workspace)
    assert main(["doctor", "--origin", ORIGIN, "--type", SUPPLIER]) == 1
    report = json.loads(capsys.readouterr().out)["live"]
    assert not report["ready"]
    assert "--access-code-stdin" in report["blockers"][0]["action"]
    assert report["blockers"][0]["role"] == "analyst"
    reserved = type_packs.get(PRICING, 1).descriptor.workflow_id
    result = command(
        "analyst",
        "doctor",
        "--type",
        PRICING,
        "--type-version",
        "2",
        "--workflow-id",
        reserved,
        expected=1,
    )
    assert result["live"]["type"]["blockers"][0]["code"] == "workflow_mismatch"


def test_offline_doctor_flags_the_missing_local_pricing_source(monkeypatch, capsys):
    from workflow_studio_sdk import cli

    find = cli.find_spec
    monkeypatch.setattr(
        cli, "find_spec", lambda name: None if name == "workflow_studio_synthetic" else find(name)
    )
    assert main(["doctor"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["local_pricing_source"] == "unavailable"
    assert any("workflow-studio-synthetic" in step for step in report["next_steps"])


@pytest.mark.parametrize("bad", ["0", "-1", str(2**31)])
@pytest.mark.parametrize("action", ["doctor", "create-from-type"])
def test_cli_names_a_bad_type_version_before_opening_a_session(monkeypatch, capsys, bad, action):
    from workflow_studio_sdk import cli

    def unexpected(*args, **kwargs):
        pytest.fail("A bad type version reached the transport")

    monkeypatch.setattr(Client, "loopback", unexpected)
    monkeypatch.setattr(cli, "live_readiness", unexpected)
    monkeypatch.setattr(sys, "stdin", StringIO("synthetic-analyst-code\n"))
    options = ["--type", PRICING] if action == "doctor" else [PRICING, "test", "Test"]
    result = main([action, *options, "--type-version", bad, *LOCAL])
    assert result == (1 if action == "doctor" else 2)
    error = json.loads(capsys.readouterr().out)
    assert error["code"] == "invalid_type_version" and "--type-version" in error["message"]
