"""A faulty type pack stops every start of the Studio, with a message naming the pack (D7).

Each test ships a made-up set of pack modules, so the real registry is cleared before and
after. A start path must check the packs before it opens or seeds a workspace, so the
database file a start would have created must not exist afterwards.
"""

import importlib.util
import json
import os
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_server import developer, developer_tools, hosted, server, type_packs
from workflow_studio_server.packs import pricing as pricing_pack
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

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
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY", raising=False)
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert str(stopped.value.code) == f"type_pack_invalid: {MISSING}"
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", disposable_store_key()().hex())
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
    from workflow_studio_server import case_execution

    from examples.supplier_approval.build_bundle import make_bundle

    calls: list[str] = []
    monkeypatch.setattr(developer_tools, "Studio", _never("rehearsal Studio", calls))
    monkeypatch.setattr(developer_tools, "run_bundle_tests", _never("run_bundle_tests", calls))
    monkeypatch.setattr(case_execution, "CaseRuntime", _never("case runtime", calls))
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
    from workflow_studio_server import offline

    from examples.supplier_approval.build_bundle import make_bundle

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
    from workflow_studio_sdk.cli import main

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
#
# Two of them supervise children whose output they withhold. Each runs a pack check of its
# own first, as a child that is given no store key and writes one line to a report file.

SUPERVISORS = ["approval_demo", "recovery_demo"]
DEMOS = SUPERVISORS[:2]
# What else a command line might hold beside the hidden mode and its report file.
OTHER_ARGUMENTS = [["--help"], ["-h"], ["--port", "1"], ["--child", "work"], ["--preflight-only"]]


def _line(message: Any, code: str = "type_pack_invalid") -> bytes:
    return (json.dumps({"code": code, "message": message}) + "\n").encode()


REPORT = _line(MISSING)
# What a report file may hold that is never repeated, whatever the check's exit status.
UNRECOGNISED = {
    "empty": b"",
    "not JSON": b"not JSON",
    "not text": b"\xc3\x28",
    "an empty list": b"[]",
    "a list of the two keys": b'["code", "message"]\n',
    "a string": b'"type_pack_invalid"\n',
    "a number": b"5\n",
    "nothing": b"null\n",
    # As deep as the read bound allows, which is deeper than this interpreter reads.
    "nested too deeply to read": b"[" * 16000,
    "no message": b'{"code": "type_pack_invalid"}\n',
    "another code": _line(MISSING, code="another_code"),
    "a third key": b'{"code": "type_pack_invalid", "message": "m", "detail": "more"}\n',
    "an empty message": _line(""),
    "a list as the message": _line(["a list"]),
    "a number as the message": _line(5),
    "two lines in the message": _line("first line\nsecond line"),
    "a control character in the message": _line("plain \x1b[31m red"),
    "a message over the limit": _line("m" * 1001),
    "no line end": REPORT[:-1],
    "a second line end": REPORT + b"\n",
    "padded": REPORT + b" " * (1 << 20),
    "padded in front": b" " + REPORT,
    "a second report": REPORT + REPORT,
    "the message given twice": b'{"code": "type_pack_invalid", "message": "a", "message": "b"}\n',
    "the keys in the other order": b'{"message": "m", "code": "type_pack_invalid"}\n',
    "spread over lines": json.dumps(
        {"code": "type_pack_invalid", "message": "m"}, indent=1
    ).encode(),
    "packed tightly": b'{"code":"type_pack_invalid","message":"m"}\n',
    "a byte order mark": b"\xef\xbb\xbf" + REPORT,
    "unescaped text": '{"code": "type_pack_invalid", "message": "café"}\n'.encode(),
}


def _supervisor(name: str) -> Any:
    return _script(f"{name}_under_test", ROOT / f"scripts/{name}.py")


def _in_process(monkeypatch) -> None:
    """Run a script's child mode here: its guard would stay installed for the session."""
    from workflow_studio_server import offline

    monkeypatch.setattr(offline, "install_guard", lambda: [])
    monkeypatch.setattr(sys, "path", list(sys.path))


def _ended(script: Any) -> Any:
    try:
        return script.main()
    except SystemExit as stopped:
        return stopped.code


def _check_child(script: Any, status: int, written: bytes | None, ran: list[Any]) -> Any:
    """Stand in for the children: the pack check ends as given, and nothing else passes."""

    def run(command: list[str], **options: Any) -> Any:
        ran.append((command, options))
        if "--pack-check" not in command:
            return SimpleNamespace(returncode=1, stdout="a line a child printed", stderr="")
        if written is not None:
            Path(command[-1]).write_bytes(written)
        return SimpleNamespace(returncode=status, stdout=None, stderr=None)

    return run


# The check, as the child runs it.


@pytest.mark.parametrize("name", SUPERVISORS)
def test_the_pack_check_writes_the_fault_to_its_report_and_prints_nothing(
    broken, tmp_path, monkeypatch, capsys, name
):
    script = _supervisor(name)
    _in_process(monkeypatch)
    report = tmp_path / "pack-fault.json"
    capsys.readouterr()
    assert script.pack_check(report) == script.PACK_FAULT
    assert report.read_bytes() == REPORT
    assert capsys.readouterr() == ("", "")
    assert list(tmp_path.iterdir()) == [report]


@pytest.mark.parametrize("name", SUPERVISORS)
def test_the_pack_check_of_sound_packs_writes_and_prints_nothing(
    tmp_path, monkeypatch, capsys, name
):
    script = _supervisor(name)
    _in_process(monkeypatch)
    type_packs._registry.cache_clear()
    capsys.readouterr()
    assert script.pack_check(tmp_path / "pack-fault.json") == 0
    assert capsys.readouterr() == ("", "")
    _untouched(tmp_path)


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_s_check_is_guarded_before_the_packs_are_loaded(tmp_path, monkeypatch, name):
    from workflow_studio_server import offline

    script = _supervisor(name)
    monkeypatch.setattr(sys, "path", list(sys.path))
    order: list[str] = []
    monkeypatch.setattr(offline, "install_guard", lambda: order.append("guard"))
    monkeypatch.setattr(type_packs, "validate", lambda: order.append("packs"))
    assert script.pack_check(tmp_path / "pack-fault.json") == 0
    assert order == ["guard", "packs"]


class _NoisyModule:
    @property
    def PACK(self) -> Any:  # noqa: N802 (the attribute every pack module defines)
        print("a line a pack printed")
        return None


@pytest.mark.parametrize("name", SUPERVISORS)
def test_what_a_faulty_pack_prints_does_not_reach_the_report(
    ship, tmp_path, monkeypatch, capsys, name
):
    script = _supervisor(name)
    _in_process(monkeypatch)
    ship({"noisy": _NoisyModule()})
    report = tmp_path / "pack-fault.json"
    capsys.readouterr()
    assert script.pack_check(report) == script.PACK_FAULT
    assert capsys.readouterr().out == "a line a pack printed\n"
    assert report.read_bytes() == _line("The module packs.noisy must define PACK as a type pack.")
    assert script.reported_fault(script.PACK_FAULT, report) == (
        "The module packs.noisy must define PACK as a type pack."
    )


@pytest.mark.parametrize("name", SUPERVISORS)
def test_a_long_fault_naming_two_modules_is_reported_whole(ship, tmp_path, monkeypatch, name):
    script = _supervisor(name)
    _in_process(monkeypatch)
    first, second = "a" * 210, "b" * 210
    ship({first: SimpleNamespace(PACK=sample_type.PACK), second: sample_type})
    wanted = (
        f"The modules packs.{first} and packs.{second} both define the certified type "
        "ticket-review."
    )
    assert 400 < len(wanted) < script.FAULT_LIMIT
    report = tmp_path / "pack-fault.json"
    assert script.pack_check(report) == script.PACK_FAULT
    assert script.reported_fault(script.PACK_FAULT, report) == wanted


@pytest.mark.parametrize("name", SUPERVISORS)
@pytest.mark.parametrize(
    ("message", "written"),
    [
        ("first line\nsecond line", "first line?second line"),
        ("plain \x1b[31m red", "plain ?[31m red"),
        ("half a pair \ud800", "half a pair ?"),
        ("m" * 1000, "m" * 1000),
        ("m" * 1001, "m" * 999 + "…"),
        ("é" * 5000, "é" * 999 + "…"),
    ],
)
def test_a_fault_is_always_reported_as_one_plain_bounded_line(
    tmp_path, monkeypatch, name, message, written
):
    script = _supervisor(name)
    _in_process(monkeypatch)

    def validate() -> None:
        raise type_packs.PackFault(message)

    monkeypatch.setattr(type_packs, "validate", validate)
    report = tmp_path / "pack-fault.json"
    assert script.pack_check(report) == script.PACK_FAULT
    assert report.read_bytes() == _line(written)
    assert report.read_bytes().count(b"\n") == 1 and report.read_bytes().isascii()
    assert script.reported_fault(script.PACK_FAULT, report) == written


# The report, as the supervisor reads it.


@pytest.mark.parametrize("name", SUPERVISORS)
@pytest.mark.parametrize("written", UNRECOGNISED.values(), ids=UNRECOGNISED)
def test_nothing_but_the_exact_report_line_is_repeated(tmp_path, name, written):
    script = _supervisor(name)
    report = tmp_path / "pack-fault.json"
    report.write_bytes(written)
    assert script.reported_fault(script.PACK_FAULT, report) is None


@pytest.mark.parametrize("name", SUPERVISORS)
def test_a_report_counts_only_with_the_check_s_own_exit_status(tmp_path, name):
    script = _supervisor(name)
    report = tmp_path / "pack-fault.json"
    report.write_bytes(REPORT)
    assert script.reported_fault(script.PACK_FAULT, report) == MISSING
    for status in (0, 1, 2, 73, -9):
        assert script.reported_fault(status, report) is None


@pytest.mark.parametrize("name", SUPERVISORS)
def test_the_check_s_exit_status_alone_reports_nothing(tmp_path, name):
    script = _supervisor(name)
    assert script.reported_fault(script.PACK_FAULT, tmp_path / "pack-fault.json") is None
    assert script.reported_fault(script.PACK_FAULT, tmp_path) is None


class _Endless:
    """A report file with no end: each read gives as many bytes as it is asked for."""

    def __init__(self) -> None:
        self.asked: list[int] = []

    def open(self, mode: str) -> Any:
        assert mode == "rb"
        return self

    def __enter__(self) -> Any:
        return self

    def __exit__(self, *_: Any) -> None:
        pass

    def read(self, size: int = -1) -> bytes:
        self.asked.append(size)
        assert 0 < size <= 1 << 16, "The report was read without a bound."
        return b" " * size


@pytest.mark.parametrize("name", SUPERVISORS)
def test_a_report_is_never_read_whole(name):
    script = _supervisor(name)
    report = _Endless()
    assert script.reported_fault(script.PACK_FAULT, report) is None
    assert len(report.asked) == 1
    # The longest report still fits: every character of the longest message written as two
    # escapes of six bytes.
    assert report.asked[0] >= 12 * script.FAULT_LIMIT + 64


# The check, as the supervisor runs it.


@pytest.mark.parametrize("name", SUPERVISORS)
def test_the_check_runs_first_as_a_child_of_its_own_without_the_store_key(
    tmp_path, monkeypatch, name
):
    script = _supervisor(name)
    ran: list[Any] = []
    monkeypatch.setattr(
        script.subprocess, "run", _check_child(script, script.PACK_FAULT, REPORT, ran)
    )
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", "0" * 64)
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY_FILE", str(tmp_path / "never-read"))
    monkeypatch.setenv("SYNTHETIC_OTHER_SETTING", "kept")
    monkeypatch.setattr(sys, "executable", "/synthetic/python")
    assert script.pack_fault(tmp_path) == MISSING
    [(command, options)] = ran
    interpreter = ["/synthetic/python"]
    report = tmp_path / "pack-fault.json"
    assert command == [*interpreter, str(ROOT / f"scripts/{name}.py"), "--pack-check", str(report)]
    assert options["cwd"] == ROOT and 0 < options["timeout"] <= 60
    kept = dict(os.environ)
    del kept["STUDIO_STORE_MAC_KEY"], kept["STUDIO_STORE_MAC_KEY_FILE"]
    assert options["env"] == kept and kept["SYNTHETIC_OTHER_SETTING"] == "kept"
    # Nothing the check prints is read or kept.
    assert {options[stream] for stream in ("stdin", "stdout", "stderr")} == {subprocess.DEVNULL}


@pytest.mark.parametrize("name", SUPERVISORS)
@pytest.mark.parametrize(
    ("status", "written"), [(0, None), (0, REPORT), (1, REPORT), (78, None), (78, b"not JSON")]
)
def test_a_check_that_reports_no_fault_gives_none(tmp_path, monkeypatch, name, status, written):
    script = _supervisor(name)
    monkeypatch.setattr(script.subprocess, "run", _check_child(script, status, written, []))
    assert script.pack_fault(tmp_path) is None


@pytest.mark.parametrize("name", SUPERVISORS)
def test_the_hidden_mode_takes_its_report_file_and_nothing_else(
    tmp_path, monkeypatch, capsys, name
):
    script = _supervisor(name)
    checked: list[Path] = []

    def pack_check(report: Path) -> int:
        checked.append(report)
        return 7

    monkeypatch.setattr(script, "pack_check", pack_check)
    report = tmp_path / "pack-fault.json"
    monkeypatch.setattr(sys, "argv", [f"{name}.py", "--pack-check", str(report)])
    assert _ended(script) == 7
    assert checked == [report]
    refused = [
        ["--pack-check"],
        ["--pack-check", "--help"],
        ["--pack-check", "-h"],
        ["--pack-check", "relative.json"],
        [str(report), "--pack-check"],
        ["--pack-check", str(report), str(report)],
        *(["--pack-check", str(report), *extra] for extra in OTHER_ARGUMENTS),
        *([*extra, "--pack-check", str(report)] for extra in OTHER_ARGUMENTS),
    ]
    for arguments in refused:
        monkeypatch.setattr(sys, "argv", [f"{name}.py", *arguments])
        capsys.readouterr()
        # Refused as a command line, whatever else it asks for; asking for help is no exception.
        assert _ended(script) == 2, arguments
        assert (
            capsys.readouterr()
            .err.splitlines()[-1]
            .endswith(
                "error: --pack-check takes its report file and nothing else. Give an absolute path."
            )
        )
    assert checked == [report]
    _untouched(tmp_path)


# The scripts, from their command lines.


@pytest.mark.parametrize("name", DEMOS)
def test_a_demo_stops_on_the_pack_its_check_reports(monkeypatch, name):
    script = _supervisor(name)
    ran: list[Any] = []
    monkeypatch.setattr(
        script.subprocess, "run", _check_child(script, script.PACK_FAULT, REPORT, ran)
    )
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    assert _ended(script) == f"type_pack_invalid: {MISSING}"
    [(command, _options)] = ran
    assert "--pack-check" in command and not Path(command[-1]).parent.exists()


@pytest.mark.parametrize("name", DEMOS)
@pytest.mark.parametrize(
    ("status", "written"),
    [(0, None), (0, REPORT), (1, REPORT), (78, None), (78, UNRECOGNISED["padded"])],
)
def test_a_demo_goes_on_as_before_when_its_check_reports_no_fault(
    monkeypatch, name, status, written
):
    script = _supervisor(name)
    ran: list[Any] = []
    monkeypatch.setattr(script.subprocess, "run", _check_child(script, status, written, ran))
    monkeypatch.setattr(sys, "argv", [f"{name}.py"])
    with pytest.raises(RuntimeError) as failed:
        script.main()
    # The first child of the rehearsal itself ran, failed, and its output stayed withheld.
    assert "child failed" in str(failed.value) and "printed" not in str(failed.value)
    assert MISSING not in str(failed.value)
    assert [("--pack-check" in command, "--child" in command) for command, _ in ran] == [
        (True, False),
        (False, True),
    ]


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


@pytest.mark.parametrize("name", SUPERVISORS)
def test_pack_check_never_overwrites_report(tmp_path, monkeypatch, name):
    _in_process(monkeypatch)
    script = _supervisor(name)

    def broken():
        raise type_packs.PackFault(MISSING)

    monkeypatch.setattr(type_packs, "validate", broken)
    report = tmp_path / "pack-fault.json"
    report.write_bytes(b"existing report")
    with pytest.raises(FileExistsError):
        script.pack_check(report)
    assert report.read_bytes() == b"existing report"


@pytest.mark.parametrize("name", SUPERVISORS)
def test_pack_check_timeout_does_not_echo_command(tmp_path, monkeypatch, name):
    script = _supervisor(name)

    def timeout(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(script.subprocess, "run", timeout)
    assert script.pack_fault(tmp_path) == "The certified type pack check timed out."


def test_a_fault_raised_by_pack_code_is_replaced_with_its_module_name(ship):
    ship({"rogue": type_packs.PackFault("raw message from pack code")})
    _fault("The module packs.rogue could not be loaded (PackFault).")


@pytest.mark.parametrize("name", ["demo_walkthrough", "pricing_demo_rehearsal"])
def test_the_demo_entry_names_a_faulty_pack_before_evidence_preflight(
    name, broken, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "path", list(sys.path))
    script = _script(f"{name}_under_test", ROOT / f"scripts/{name}.py")
    # The evidence path would fail its own preflight. The faulty pack takes priority.
    evidence = tmp_path / "never-created"
    arguments = (
        ["--database", str(tmp_path / "never-opened.sqlite")]
        if name == "demo_walkthrough"
        else ["--artifacts", str(tmp_path), "--wheelhouse", str(tmp_path)]
    )
    monkeypatch.setattr(sys, "argv", [f"{name}.py", "--evidence", str(evidence), *arguments])
    with pytest.raises(SystemExit) as stopped:
        script.main()
    assert stopped.value.code == f"type_pack_invalid: {MISSING}"
    _untouched(tmp_path)


def test_the_type_rehearsal_bounds_the_named_fault_on_normal_entry(tmp_path, monkeypatch):
    from scripts import type_demo_rehearsal as rehearsal

    prefix = "The module packs.synthetic failed."
    unsafe = prefix + "\n\t" + "x" * 1500

    def fail():
        raise type_packs.PackFault(unsafe)

    monkeypatch.setattr(type_packs, "validate", fail)
    monkeypatch.setattr(sys, "argv", ["type_demo_rehearsal.py", *_rehearsal_arguments(tmp_path)])
    with pytest.raises(SystemExit) as stopped:
        rehearsal.main()

    message = stopped.value.code.removeprefix("type_pack_invalid: ")
    assert message == prefix + "??" + "x" * (999 - len(prefix) - 2) + "…"


class ReachedRehearsalBoundary(Exception):
    pass


@pytest.mark.parametrize("name", ["demo_walkthrough", "pricing_demo_rehearsal"])
def test_a_healthy_demo_entry_reaches_the_port_probe_after_checking_packs(
    name, tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "path", list(sys.path))
    script = _script(f"{name}_under_test", ROOT / f"scripts/{name}.py")
    monkeypatch.setattr(script, "ROOT", tmp_path)
    evidence = tmp_path / ".demo-tmp" / "evidence"
    if name == "demo_walkthrough":
        database = tmp_path / "seeded.sqlite"
        database.touch()
        ui = tmp_path / "studio-ui/dist/index.html"
        ui.parent.mkdir(parents=True)
        ui.touch()
        arguments = ["--database", str(database)]
    else:
        arguments = ["--artifacts", str(tmp_path), "--wheelhouse", str(tmp_path)]
    monkeypatch.setattr(sys, "argv", [f"{name}.py", "--evidence", str(evidence), *arguments])

    checked = []
    validate = type_packs.validate

    def checked_packs():
        validate()
        checked.append(True)

    def port_probe():
        assert checked == [True]
        raise ReachedRehearsalBoundary()

    monkeypatch.setattr(type_packs, "validate", checked_packs)
    monkeypatch.setattr(script, "socket", SimpleNamespace(socket=port_probe))
    with pytest.raises(ReachedRehearsalBoundary):
        script.main()
    assert not evidence.exists()


def test_a_healthy_type_rehearsal_entry_passes_the_selected_pack_to_the_driver(
    tmp_path, monkeypatch
):
    from scripts import type_demo_rehearsal as rehearsal

    arguments = _rehearsal_arguments(tmp_path)
    evidence = Path(arguments[1])
    ui = ROOT / "studio-ui/dist/index.html"
    is_file = Path.is_file

    def driver(pack, port, evidence_path, artifacts, wheelhouse):
        assert pack.descriptor.id == "supplier-onboarding"
        assert (port, evidence_path, artifacts, wheelhouse) == (8809, evidence, tmp_path, tmp_path)
        raise ReachedRehearsalBoundary()

    monkeypatch.setattr(Path, "is_file", lambda path: path == ui or is_file(path))
    monkeypatch.setattr(rehearsal, "run_once", driver)
    monkeypatch.setattr(
        sys,
        "argv",
        ["type_demo_rehearsal.py", "--type", "supplier-onboarding", "--port", "8809", *arguments],
    )
    with pytest.raises(ReachedRehearsalBoundary):
        rehearsal.main()
    assert not evidence.exists()
