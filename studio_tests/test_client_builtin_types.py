"""The TypeScript client ships the same built-in certified types as the SDK, from one source."""

import json
import re
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from workflow_studio_sdk import certified_types as types
from workflow_studio_sdk.certified_types import CertifiedType
from workflow_studio_sdk.contracts import encoded
from workflow_studio_server.packs import pricing as pricing_pack

from scripts import build_certified_types

CLIENT = build_certified_types.CLIENT
SHIPPED = build_certified_types.SHIPPED


def _literal(text: str) -> str:
    """Read one single-quoted TypeScript string literal as the text it stands for."""
    assert text[0] == text[-1] == "'"
    return re.sub(r"\\(.)", lambda found: found.group(1), text[1:-1])


def _entries(source: str) -> list[dict[str, object]]:
    """The pins and definitions a generated client module holds."""
    found = re.findall(
        r'  Object\.freeze\(\{\n    id: "([^"]+)",\n    version: ([0-9]+),\n'
        r'    digest: "([a-f0-9]{64})",\n'
        r"    definition:\n      ('(?:[^'\\\n]|\\.)*'),\n  \}\),\n",
        source,
    )
    return [
        {"id": name, "version": int(version), "digest": digest, "definition": _literal(text)}
        for name, version, digest, text in found
    ]


def test_the_client_module_holds_exactly_the_definitions_the_sdk_ships():
    source = CLIENT.read_text(encoding="utf-8")
    assert source == build_certified_types.client_text()
    assert CLIENT.parent.name == "src" and CLIENT.parent.parent.name == "workflow-studio-client"
    shipped = types.builtin()
    entries = _entries(source)
    assert [entry["id"] for entry in entries] == [kind.id for kind in shipped] == ["pricing-review"]
    for entry, kind in zip(entries, shipped, strict=True):
        pin = kind.pin()
        assert (entry["id"], entry["version"], entry["digest"]) == (pin.id, pin.version, pin.digest)
        # The text is the canonical JSON the pin's digest is taken over, number forms included.
        assert entry["definition"] == encoded(kind.document())
        assert CertifiedType.model_validate(json.loads(str(entry["definition"]))).pin() == pin
    assert source.isascii() and source.endswith("]);\n")
    assert "}[] = Object.freeze([\n" in source
    assert "Never edit this file by hand" in source


def test_a_definition_with_quotes_and_backslashes_is_written_as_one_exact_literal():
    document = types.builtin()[0].document()
    document["description"] = 'A reviewer\'s "note" \\ café   end'
    kind = CertifiedType.model_validate(document)
    (entry,) = _entries(build_certified_types.client_text([kind]))
    assert entry["definition"] == encoded(kind.document())
    assert entry["digest"] == kind.pin().digest


def _run(capsys: pytest.CaptureFixture[str], *arguments: str) -> tuple[int, dict[str, object]]:
    status = build_certified_types.main(list(arguments))
    said: dict[str, object] = json.loads(capsys.readouterr().out)
    return status, said


def test_the_check_fails_when_either_output_is_stale_and_names_it(tmp_path, capsys):
    assert _run(capsys, "--check") == (0, {"schema_version": 1, "drift": []})
    package, client = tmp_path / "certified_types.json", tmp_path / "types.generated.ts"
    both = ("--output", str(package), "--client-output", str(client))
    # A missing file is a difference, and the check writes nothing.
    assert _run(capsys, "--check", *both) == (
        1,
        {"schema_version": 1, "drift": [package.name, client.name]},
    )
    assert not package.exists() and not client.exists()
    status, said = _run(capsys, *both)
    assert status == 0 and said["types"] == 1
    assert said["outputs"] == [str(package), str(client)]
    assert package.read_bytes() == SHIPPED.read_bytes()
    assert client.read_bytes() == CLIENT.read_bytes()
    assert _run(capsys, "--check", *both)[0] == 0

    by_hand = client.read_text(encoding="utf-8").replace("pricing-review", "price-review", 1)
    client.write_text(by_hand, encoding="utf-8")
    assert _run(capsys, "--check", *both) == (1, {"schema_version": 1, "drift": [client.name]})
    assert client.read_text(encoding="utf-8") == by_hand
    client.write_bytes(CLIENT.read_bytes())
    package.write_text(package.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    assert _run(capsys, "--check", *both) == (1, {"schema_version": 1, "drift": [package.name]})


def test_a_file_that_differs_only_in_its_line_endings_is_stale(tmp_path, capsys):
    package, client = tmp_path / "certified_types.json", tmp_path / "types.generated.ts"
    both = ("--output", str(package), "--client-output", str(client))
    for path, shipped in ((package, SHIPPED), (client, CLIENT)):
        assert b"\r" not in shipped.read_bytes()
        path.write_bytes(shipped.read_bytes().replace(b"\n", b"\r\n"))
    assert _run(capsys, "--check", *both) == (
        1,
        {"schema_version": 1, "drift": [package.name, client.name]},
    )
    client.write_bytes(CLIENT.read_bytes())
    assert _run(capsys, "--check", *both) == (1, {"schema_version": 1, "drift": [package.name]})
    package.write_bytes(SHIPPED.read_bytes())
    assert _run(capsys, "--check", *both)[0] == 0


def test_the_generator_reads_this_checkout_s_own_sdk_and_studio():
    root = str(build_certified_types.ROOT)
    source = (build_certified_types.ROOT / "scripts/build_certified_types.py").read_text(
        encoding="utf-8"
    )
    # The path is set before the first import of the SDK or the Studio.
    assert source.index("sys.path[:0] = ") < source.index("from workflow_studio_sdk")
    assert f"{root}/packages/workflow-studio-sdk/src" in sys.path and root in sys.path
    for module in (types, pricing_pack):
        # Resolved, because a checkout may be reached through a linked directory.
        assert Path(module.__file__).resolve().is_relative_to(build_certified_types.ROOT)


def test_naming_one_output_writes_and_checks_that_one_alone(tmp_path, capsys):
    package, client = tmp_path / "certified_types.json", tmp_path / "types.generated.ts"
    before = (SHIPPED.read_bytes(), CLIENT.read_bytes())
    assert _run(capsys, "--client-output", str(client))[0] == 0
    assert client.read_bytes() == CLIENT.read_bytes() and not package.exists()
    assert _run(capsys, "--check", "--client-output", str(client))[0] == 0
    assert _run(capsys, "--output", str(package))[0] == 0
    assert package.read_bytes() == SHIPPED.read_bytes()
    assert _run(capsys, "--check", "--output", str(package))[0] == 0
    assert (SHIPPED.read_bytes(), CLIENT.read_bytes()) == before


def test_a_pack_that_moves_on_makes_both_shipped_files_stale(tmp_path, monkeypatch, capsys):
    document = pricing_pack.PACK.descriptor.document()
    document["noun"] = "price review"
    moved = replace(pricing_pack.PACK, descriptor=CertifiedType.model_validate(document))
    monkeypatch.setattr(pricing_pack, "PACK", moved)
    assert _run(capsys, "--check") == (
        1,
        {"schema_version": 1, "drift": [SHIPPED.name, CLIENT.name]},
    )
    client = tmp_path / "types.generated.ts"
    assert _run(capsys, "--client-output", str(client))[0] == 0
    (entry,) = _entries(client.read_text(encoding="utf-8"))
    assert entry["digest"] == moved.descriptor.pin().digest != types.builtin()[0].pin().digest
    assert json.loads(str(entry["definition"]))["noun"] == "price review"


def test_the_generated_module_is_the_only_copy_of_a_definition_in_the_client_source():
    source = Path(CLIENT).parent
    holders = [
        path.name
        for path in sorted(source.glob("*.ts"))
        if types.builtin()[0].pin().digest in path.read_text(encoding="utf-8")
    ]
    assert holders == [CLIENT.name]
