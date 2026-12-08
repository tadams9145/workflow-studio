"""A faulty type pack stops every start of the Studio, with a message naming the pack (D7).

Each test ships a made-up set of pack modules, so the real registry is cleared before and
after. A start path must check the packs before it opens or seeds a workspace, so the
database file a start would have created must not exist afterwards.
"""

import importlib.util
import json
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from eva_workflow_sdk.certified_types import CertifiedType

from studio_lab import developer, developer_tools, hosted, server, type_packs
from studio_lab.packs import pricing as pricing_pack
from studio_lab.row_auth import disposable_store_key
from studio_lab.runtime import Studio
from studio_tests import sample_type

ROOT = Path(__file__).resolve().parents[1]
MISSING = "The module packs.broken must define PACK as a type pack."


@pytest.fixture
def ship(monkeypatch) -> Iterator[Any]:
    """Replace the shipped pack modules with the given ones for one test."""

    def shipped(modules: dict[str, Any]) -> None:
        def iterate(_path: Any) -> list[Any]:
            return [SimpleNamespace(name=name) for name in modules]

        def load(name: str) -> Any:
            module = modules[name.rsplit(".", 1)[1]]
            if isinstance(module, BaseException):
                raise module
            return module

        monkeypatch.setattr(type_packs, "iter_modules", iterate)
        monkeypatch.setattr(type_packs, "import_module", load)
        type_packs._registry.cache_clear()

    yield shipped
    type_packs._registry.cache_clear()


@pytest.fixture
def broken(ship) -> None:
    ship({"broken": SimpleNamespace()})


def _named(**fields: Any) -> CertifiedType:
    return CertifiedType.model_validate({**sample_type.TYPE.document(), **fields})


def _fault(message: str) -> None:
    with pytest.raises(type_packs.PackFault) as refused:
        type_packs.validate()
    assert str(refused.value) == message


# Messages -----------------------------------------------------------------------------------


def test_a_pack_module_without_a_pack_is_named(broken):
    _fault(MISSING)


def test_a_pack_module_that_cannot_be_imported_is_named(ship):
    ship({"pricing": pricing_pack, "faulty": ImportError("synthetic import failure")})
    _fault("The module packs.faulty could not be loaded (ImportError).")


def test_a_load_fault_carries_no_traceback_of_its_own(ship):
    ship({"faulty": RuntimeError("synthetic failure inside the module")})
    with pytest.raises(type_packs.PackFault) as refused:
        type_packs.validate()
    assert str(refused.value) == "The module packs.faulty could not be loaded (RuntimeError)."
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_a_pack_whose_own_code_fails_during_its_check_is_named(ship):
    def build_input(form: Any, now: str) -> dict[str, Any]:
        raise RuntimeError("synthetic failure inside the pack")

    pack = replace(sample_type.PACK, build_input=build_input)
    ship({"ticket": SimpleNamespace(PACK=pack)})
    with pytest.raises(type_packs.PackFault) as refused:
        type_packs.validate()
    assert str(refused.value) == (
        "The ticket-review pack in packs.ticket failed its check (RuntimeError)."
    )
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_an_unnamed_value_error_from_a_pack_is_named(ship, monkeypatch):
    def check(pack: Any) -> None:
        raise ValueError("synthetic failure without a name")

    monkeypatch.setattr(type_packs, "check", check)
    ship({"ticket": sample_type})
    _fault("The ticket-review pack in packs.ticket failed its check (ValueError).")


class _RaisingModule:
    @property
    def PACK(self) -> Any:  # noqa: N802 (the attribute every pack module defines)
        raise RuntimeError("synthetic failure reading PACK")


class _PinFails(CertifiedType):
    def pin(self) -> Any:
        raise RuntimeError("synthetic failure building the pin")


def _quiet(message: str) -> None:
    with pytest.raises(type_packs.PackFault) as refused:
        type_packs.validate()
    assert str(refused.value) == message
    assert refused.value.__cause__ is None and refused.value.__suppress_context__


def test_reading_pack_from_a_module_that_raises_is_named(ship):
    ship({"faulty": _RaisingModule()})
    _quiet("The module packs.faulty failed its check (RuntimeError).")


def test_a_pack_with_no_descriptor_is_named_by_its_module(ship):
    ship({"faulty": SimpleNamespace(PACK=replace(sample_type.PACK, descriptor=None))})
    _quiet("The module packs.faulty failed its check (AttributeError).")


def test_a_descriptor_whose_pin_raises_is_named(ship):
    descriptor = _PinFails.model_validate(sample_type.TYPE.document())
    ship({"ticket": SimpleNamespace(PACK=replace(sample_type.PACK, descriptor=descriptor))})
    _quiet("The ticket-review pack in packs.ticket failed its check (RuntimeError).")


def test_a_type_error_from_the_pack_s_own_code_gives_its_type(ship):
    def build_input(form: Any, now: str) -> dict[str, Any]:
        raise TypeError("synthetic type failure inside the pack")

    ship({"ticket": SimpleNamespace(PACK=replace(sample_type.PACK, build_input=build_input))})
    _quiet("packs.ticket: The ticket-review pack's example cases do not fit its type (TypeError).")


class _HostileWords(str):
    """Text whose own methods fail, as a pack's code could hand to an exception."""

    def startswith(self, *args: Any) -> bool:
        raise RuntimeError("synthetic failure inside the message")


class _HostileMessage:
    def __str__(self) -> str:
        return _HostileWords("The ticket-review pack says something of its own.")


def test_a_refusal_whose_message_cannot_be_read_is_still_named(ship):
    def build_input(form: Any, now: str) -> dict[str, Any]:
        raise ValueError(_HostileMessage())

    ship({"ticket": SimpleNamespace(PACK=replace(sample_type.PACK, build_input=build_input))})
    # check() turns a pack's own ValueError into its own refusal, which names the module too.
    _quiet("packs.ticket: The ticket-review pack's example cases do not fit its type.")


def test_reading_a_refusal_s_message_cannot_itself_fail():
    fault = type_packs._fault("ticket", sample_type.PACK, ValueError(_HostileMessage()))
    assert str(fault) == "The ticket-review pack in packs.ticket failed its check (ValueError)."


def test_a_failure_while_comparing_the_packs_is_a_fault(ship, monkeypatch):
    def builtin() -> Any:
        raise RuntimeError("synthetic failure listing the shipped types")

    monkeypatch.setattr(type_packs, "builtin", builtin)
    ship({"ticket": sample_type})
    _quiet("The shipped certified types could not be compared (RuntimeError).")


def test_a_pack_that_does_not_fit_its_type_is_named(ship):
    pack = replace(sample_type.PACK, cases=sample_type.PACK.cases[:2])
    ship({"ticket": SimpleNamespace(PACK=pack)})
    _fault("packs.ticket: The ticket-review pack needs three to twelve differently named cases.")


def test_an_invalid_part_is_named(ship):
    case = sample_type.PACK.cases[0].model_copy(update={"name": "Not a name"})
    pack = replace(sample_type.PACK, cases=(case, *sample_type.PACK.cases[1:]))
    ship({"ticket": SimpleNamespace(PACK=pack)})
    _fault('packs.ticket: The ticket-review pack ships the case "Not a name", which is not valid.')


def test_two_modules_defining_one_type_are_both_named(ship):
    ship({"first": SimpleNamespace(PACK=sample_type.PACK), "second": sample_type})
    _fault("The modules packs.first and packs.second both define the certified type ticket-review.")


def test_two_types_reserving_one_workflow_id_are_both_named(ship, monkeypatch):
    monkeypatch.setattr(type_packs, "check", lambda pack: None)
    pricing = pricing_pack.PACK
    document = {**pricing.descriptor.document(), "id": "copy-review"}
    copy = replace(pricing, descriptor=CertifiedType.model_validate(document))
    ship({"copy": SimpleNamespace(PACK=copy), "pricing": pricing_pack})
    _fault(
        "The copy-review and pricing-review types both reserve the workflow ID "
        f"{pricing.descriptor.workflow_id}."
    )


def test_two_types_defining_one_operation_differently_are_both_named(ship, monkeypatch):
    monkeypatch.setattr(type_packs, "check", lambda pack: None)
    changed = sample_type.MODEL.model_copy(update={"description": "A different definition."})
    copy = replace(
        sample_type.PACK, descriptor=_named(id="copy-review"), operations=(changed,), rules=()
    )
    ship({"copy": SimpleNamespace(PACK=copy), "ticket": sample_type})
    _fault(
        f"The copy-review and ticket-review types define the operation {sample_type.MODEL.id} "
        "differently."
    )


def test_two_types_defining_one_rule_version_differently_are_both_named(ship, monkeypatch):
    monkeypatch.setattr(type_packs, "check", lambda pack: None)
    rule = sample_type.PACK.rules[0]
    changed = rule.model_copy(update={"digest": "0" * 64})
    copy = replace(
        sample_type.PACK, descriptor=_named(id="copy-review"), operations=(), rules=(changed,)
    )
    ship({"copy": SimpleNamespace(PACK=copy), "ticket": sample_type})
    _fault(
        f"The copy-review and ticket-review types define version {rule.version} of the rule "
        f"{rule.id} differently."
    )


@pytest.mark.parametrize("value", [" critical", "critical ", "critical\t"])
def test_a_form_choice_with_surrounding_whitespace_is_refused(value):
    severity = sample_type.PACK.form[1]
    choices = [severity.choices[0], severity.choices[1].model_copy(update={"value": value})]
    form = (sample_type.PACK.form[0], severity.model_copy(update={"choices": choices}))
    pack = replace(sample_type.PACK, form=(*form, sample_type.PACK.form[2]))
    with pytest.raises(ValueError) as refused:
        type_packs.check(pack)
    assert str(refused.value) == (
        f"The ticket-review pack's form field severity offers the choice {json.dumps(value)}, "
        "which has leading or trailing whitespace."
    )


def test_the_shipped_packs_pass():
    type_packs._registry.cache_clear()
    type_packs.validate()
    assert "pricing-review" in [pack.descriptor.id for pack in type_packs.packs()]


# Start paths --------------------------------------------------------------------------------


def _untouched(directory: Path) -> None:
    assert list(directory.iterdir()) == []


def test_a_studio_is_not_opened_with_a_faulty_pack(broken, tmp_path):
    with pytest.raises(type_packs.PackFault, match="packs.broken"):
        Studio(tmp_path / "studio.sqlite", key_provider=disposable_store_key())
    _untouched(tmp_path)


def test_the_local_server_does_not_start(broken, tmp_path):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html>", encoding="utf-8")
    data = tmp_path / "data"
    data.mkdir()
    for demo in (False, True):
        with pytest.raises(server.DevServerError) as refused:
            server.run_server(
                8788, ui, data / "studio.sqlite", demo=demo, review_fixtures=True, new_database=True
            )
        assert (refused.value.code, refused.value.message) == ("type_pack_invalid", MISSING)
        _untouched(data)


def _never(name: str, calls: list[str]) -> Any:
    def called(*args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        raise AssertionError(f"{name} ran before the packs were checked.")

    return called


def test_hosted_startup_reports_the_pack_and_not_the_database(broken, monkeypatch):
    calls: list[str] = []
    monkeypatch.setattr(hosted, "load_config", _never("load_config", calls))
    monkeypatch.setattr(hosted.tempfile, "TemporaryDirectory", _never("temporary", calls))
    with pytest.raises(SystemExit) as stopped:
        hosted.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    assert calls == []


def _script(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_seeding_script_checks_the_packs_first(broken, tmp_path, monkeypatch):
    script = _script("seed_demo_workspace_under_test", ROOT / "scripts/seed_demo_workspace.py")
    database = tmp_path / "seeded.sqlite"
    monkeypatch.setattr(sys, "argv", ["seed_demo_workspace.py", "--database", str(database)])
    # Without a key the operator would otherwise be told to set one; the pack comes first.
    monkeypatch.delenv("EVA_STORE_MAC_KEY", raising=False)
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    monkeypatch.setenv("EVA_STORE_MAC_KEY", disposable_store_key()().hex())
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    _untouched(tmp_path)


def test_the_custom_logic_preview_checks_the_packs_first(broken, tmp_path, monkeypatch):
    monkeypatch.syspath_prepend(str(ROOT / "examples/custom_logic"))
    preview = _script("custom_logic_preview_under_test", ROOT / "examples/custom_logic/preview.py")
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html>", encoding="utf-8")
    database = tmp_path / "data" / "preview.sqlite"
    database.parent.mkdir()
    argv = ["preview.py", "--ui-directory", str(ui), "--port", "8788", "--database", str(database)]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit) as stopped:
        preview.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    _untouched(database.parent)


def test_the_sdk_in_process_studio_does_not_start(broken, monkeypatch):
    from examples.supplier_approval.build_bundle import make_bundle
    from studio_lab import runtime

    calls: list[str] = []
    monkeypatch.setattr(developer_tools, "Studio", _never("rehearsal Studio", calls))
    monkeypatch.setattr(developer_tools, "run_bundle_tests", _never("run_bundle_tests", calls))
    monkeypatch.setattr(developer, "TemporaryDirectory", _never("bundle directory", calls))
    monkeypatch.setattr(runtime, "Studio", _never("bundle Studio", calls))
    bundle = make_bundle()
    with pytest.raises(type_packs.PackFault, match="packs.broken"):
        developer_tools.run_rehearsal(bundle, None)
    with pytest.raises(type_packs.PackFault, match="packs.broken"):
        developer.run_bundle_tests(bundle)
    with pytest.raises(type_packs.PackFault, match="packs.broken"):
        with developer_tools._workspace(Path("unused.sqlite"), disposable_store_key()):
            pass
    assert calls == []


def test_the_developer_command_reports_the_pack(broken, tmp_path, monkeypatch, capsys):
    from examples.supplier_approval.build_bundle import make_bundle
    from studio_lab import offline

    monkeypatch.setattr(offline, "install_guard", lambda: [])
    bundle = tmp_path / "bundle.json"
    bundle.write_text(make_bundle().dumps(), encoding="utf-8")
    assert developer.main([str(bundle)]) == 1
    report = json.loads(capsys.readouterr().out)
    assert report == {
        "passed": False,
        "code": "type_pack_invalid",
        "message": MISSING,
        "forbidden_attempts": 0,
    }


def test_the_sdk_commands_report_the_pack(broken, tmp_path, monkeypatch, capsys):
    from eva_workflow_sdk.cli import main

    from examples.supplier_approval.build_bundle import make_bundle

    bundle = tmp_path / "bundle.json"
    bundle.write_text(make_bundle().dumps(), encoding="utf-8")
    capsys.readouterr()
    assert main(["test", str(bundle)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report == {"valid": False, "code": "type_pack_invalid", "message": MISSING}

    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("<!doctype html>", encoding="utf-8")
    assert main(["dev", "--port", "8788", "--ui-directory", str(ui), "--bundle", str(bundle)]) == 2
    report = json.loads(capsys.readouterr().out)
    assert report == {"valid": False, "code": "type_pack_invalid", "message": MISSING}
    assert sorted(path.name for path in tmp_path.iterdir()) == ["bundle.json", "ui"]


# Scripts that start a Studio for themselves ---------------------------------------------------

REPORT = json.dumps({"code": "type_pack_invalid", "message": MISSING})
DEMOS = ["approval_demo", "recovery_demo"]
# What a child may print that is never repeated, whatever status it exits with.
UNRECOGNISED = [
    "",
    "not JSON",
    "[]",
    json.dumps({"code": "type_pack_invalid"}),
    json.dumps({"code": "another_code", "message": MISSING}),
    json.dumps({"code": "type_pack_invalid", "message": MISSING, "detail": "more"}),
    json.dumps({"code": "type_pack_invalid", "message": ""}),
    json.dumps({"code": "type_pack_invalid", "message": ["a list"]}),
    json.dumps({"code": "type_pack_invalid", "message": "first line\nsecond line"}),
    json.dumps({"code": "type_pack_invalid", "message": "m" * 401}),
]


def _demo(name: str) -> Any:
    return _script(f"{name}_under_test", ROOT / f"scripts/{name}.py")


def _unguarded(monkeypatch) -> None:
    """Run a script's child in this process: its guard would stay installed for the session."""
    from studio_lab import offline

    monkeypatch.setattr(offline, "install_guard", lambda: [])
    monkeypatch.setattr(sys, "path", list(sys.path))


def _finished(returncode: int, output: str) -> Any:
    return SimpleNamespace(returncode=returncode, stdout=output, stderr="")


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_s_child_reports_the_pack_and_opens_no_workspace(
    broken, tmp_path, monkeypatch, capsys, name
):
    script = _demo(name)
    _unguarded(monkeypatch)
    database = tmp_path / "demo.sqlite"
    argv = [f"{name}.py", "--child", "prepare", "--database", str(database)]
    monkeypatch.setattr(sys, "argv", argv)
    capsys.readouterr()
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert stopped.value.code == script.PACK_FAULT
    assert json.loads(capsys.readouterr().out) == {"code": "type_pack_invalid", "message": MISSING}
    _untouched(tmp_path)


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_stops_on_the_pack_its_first_child_reports(monkeypatch, name):
    script = _demo(name)
    launched: list[list[str]] = []

    def run(command: list[str], **options: Any) -> Any:
        launched.append(command)
        return _finished(script.PACK_FAULT, REPORT + "\n")

    monkeypatch.setattr(script.subprocess, "run", run)
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    assert len(launched) == 1


@pytest.mark.parametrize("name", DEMOS)
@pytest.mark.parametrize("output", UNRECOGNISED)
def test_a_demo_repeats_nothing_else_a_child_prints(monkeypatch, name, output):
    script = _demo(name)
    monkeypatch.setattr(
        script.subprocess, "run", lambda *_, **__: _finished(script.PACK_FAULT, output)
    )
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    with pytest.raises(RuntimeError) as failed:
        script.main()
    assert "child" in str(failed.value) and (not output or output not in str(failed.value))


@pytest.mark.parametrize("name", DEMOS)
@pytest.mark.parametrize("status", [1, 2])
def test_a_demo_takes_a_pack_report_only_with_its_own_exit_status(monkeypatch, name, status):
    script = _demo(name)
    monkeypatch.setattr(script.subprocess, "run", lambda *_, **__: _finished(status, REPORT))
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    with pytest.raises(RuntimeError) as failed:
        script.main()
    assert MISSING not in str(failed.value)


def test_the_acceptance_script_s_check_reports_the_pack(broken, monkeypatch, capsys):
    from scripts import pilot_acceptance as acceptance

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(acceptance, "preflight", _never("preflight", []))
    kept = ROOT / "provenance/automated-acceptance"
    before = sorted(kept.iterdir()) if kept.is_dir() else None
    monkeypatch.setattr(sys, "argv", ["pilot_acceptance.py", "--pack-check"])
    capsys.readouterr()
    assert acceptance.main() == acceptance.PACK_FAULT
    assert json.loads(capsys.readouterr().out) == {"code": "type_pack_invalid", "message": MISSING}
    assert (sorted(kept.iterdir()) if kept.is_dir() else None) == before


def test_the_acceptance_script_s_check_says_nothing_about_sound_packs(monkeypatch, capsys):
    from scripts import pilot_acceptance as acceptance

    monkeypatch.setattr(sys, "path", list(sys.path))
    type_packs._registry.cache_clear()
    capsys.readouterr()
    assert acceptance.pack_check() == 0
    assert capsys.readouterr().out == ""


def test_the_acceptance_script_runs_its_check_with_the_project_s_interpreter(monkeypatch):
    from scripts import pilot_acceptance as acceptance

    ran: list[tuple[list[str], dict[str, Any]]] = []

    def run(command: list[str], **options: Any) -> Any:
        ran.append((command, options))
        return _finished(acceptance.PACK_FAULT, REPORT + "\n")

    monkeypatch.setattr(acceptance.subprocess, "run", run)
    assert acceptance.pack_fault() == MISSING
    [(command, options)] = ran
    assert command == [
        str(ROOT / ".venv/bin/python"),
        "-B",
        str(ROOT / "scripts/pilot_acceptance.py"),
        "--pack-check",
    ]
    assert options["cwd"] == ROOT and options["timeout"] == 60
    assert options["stderr"] == subprocess.DEVNULL and options["stdin"] == subprocess.DEVNULL


@pytest.mark.parametrize("output", UNRECOGNISED)
def test_the_acceptance_script_repeats_nothing_else_its_check_prints(monkeypatch, output):
    from scripts import pilot_acceptance as acceptance

    monkeypatch.setattr(
        acceptance.subprocess, "run", lambda *_, **__: _finished(acceptance.PACK_FAULT, output)
    )
    assert acceptance.pack_fault() is None


@pytest.mark.parametrize("status", [0, 1, 2])
def test_the_acceptance_script_takes_a_pack_report_only_with_its_own_exit_status(
    monkeypatch, status
):
    from scripts import pilot_acceptance as acceptance

    monkeypatch.setattr(acceptance.subprocess, "run", lambda *_, **__: _finished(status, REPORT))
    assert acceptance.pack_fault() is None


def test_acceptance_names_the_pack_and_starts_nothing(monkeypatch, tmp_path):
    from scripts import pilot_acceptance as acceptance

    calls: list[str] = []
    monkeypatch.setattr(acceptance, "pack_fault", lambda: MISSING)
    monkeypatch.setattr(acceptance, "port_closed", _never("port_closed", calls))
    monkeypatch.setattr(acceptance, "start_server", _never("start_server", calls))
    monkeypatch.setattr(acceptance.subprocess, "Popen", _never("Popen", calls))
    report: dict[str, Any] = {"cleanup": "no_process_started"}
    with pytest.raises(acceptance.AcceptanceFailed) as failed:
        acceptance.execute(report, tmp_path, 8810, acceptance.CHROME)
    assert str(failed.value) == f"type_pack_invalid: {MISSING}"
    assert calls == [] and report["cleanup"] == "no_process_started"
    _untouched(tmp_path)


def test_acceptance_ends_with_the_pack_s_message_and_keeps_it_in_its_report(
    monkeypatch, tmp_path, capsys
):
    from scripts import pilot_acceptance as acceptance

    calls: list[str] = []
    index = str(acceptance.UI / "index.html")
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    monkeypatch.setattr(acceptance, "preflight", lambda *_: {index: "0" * 64})
    monkeypatch.setattr(acceptance, "pack_fault", lambda: MISSING)
    monkeypatch.setattr(acceptance, "start_server", _never("start_server", calls))
    monkeypatch.setattr(sys, "argv", ["pilot_acceptance.py"])
    capsys.readouterr()
    assert acceptance.main() == 1
    first, second = capsys.readouterr().out.splitlines()
    assert first == f"NOT PASSED: type_pack_invalid: {MISSING}"
    [kept] = (tmp_path / "provenance/automated-acceptance").iterdir()
    assert second == f"Evidence: {kept / 'report.json'}"
    report = json.loads((kept / "report.json").read_text(encoding="utf-8"))
    assert report["failure"] == f"type_pack_invalid: {MISSING}"
    assert (report["passed"], report["cleanup"]) == (False, "no_process_started")
    assert calls == [] and [path.name for path in kept.iterdir()] == ["report.json"]


def test_acceptance_goes_on_when_its_check_finds_no_fault(monkeypatch, tmp_path):
    from scripts import pilot_acceptance as acceptance

    def start(*_: Any) -> Any:
        raise acceptance.AcceptanceFailed("synthetic_start")

    monkeypatch.setattr(acceptance, "pack_fault", lambda: None)
    monkeypatch.setattr(acceptance, "port_closed", lambda _: None)
    monkeypatch.setattr(acceptance, "start_server", start)
    with pytest.raises(acceptance.AcceptanceFailed, match="synthetic_start"):
        acceptance.execute({"cleanup": "no_process_started"}, tmp_path, 8810, acceptance.CHROME)


def _rehearsal_arguments(tmp_path: Path) -> list[str]:
    folder = ROOT / ".demo-tmp" / f"never-made-{tmp_path.name}"
    return ["--evidence", str(folder), "--artifacts", str(tmp_path), "--wheelhouse", str(tmp_path)]


def test_the_type_rehearsal_names_the_pack_before_anything_else(broken, tmp_path):
    from scripts import type_demo_rehearsal as rehearsal

    parser = rehearsal.build_parser()
    arguments = _rehearsal_arguments(tmp_path)
    with pytest.raises(SystemExit) as stopped:
        rehearsal.checked_arguments(parser.parse_args(arguments), parser)
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    assert not Path(arguments[1]).exists()


def test_the_type_rehearsal_names_the_pack_before_it_judges_its_arguments(broken):
    from scripts import type_demo_rehearsal as rehearsal

    parser = rehearsal.build_parser()
    with pytest.raises(SystemExit) as stopped:
        rehearsal.checked_arguments(parser.parse_args(["--type", "no-such-type"]), parser)
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"


def test_the_breakage_check_names_the_pack_and_runs_nothing(broken, tmp_path, monkeypatch):
    from scripts import type_demo_rehearsal as rehearsal
    from scripts import type_rehearsal_breakage_check as breakage_check

    calls: list[str] = []
    monkeypatch.setattr(rehearsal, "run_once", _never("run_once", calls))
    arguments = _rehearsal_arguments(tmp_path)
    monkeypatch.setattr(sys, "argv", ["type_rehearsal_breakage_check.py", *arguments])
    with pytest.raises(SystemExit) as stopped:
        breakage_check.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    assert calls == [] and not Path(arguments[1]).exists()
