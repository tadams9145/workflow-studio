"""`--set NAME=JSON` and `--set NAME=@file`: the values only a run knows (the phase, the images)."""

from __future__ import annotations

import importlib.util
import json

import pytest

from deploy.tests.paper_lane_support import PIPELINES


@pytest.fixture(scope="module")
def support():
    spec = importlib.util.spec_from_file_location(
        "pipeline_support_settings", PIPELINES / "scripts" / "pipeline_support.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_an_inline_json_value_and_a_file_value_are_both_read(support, tmp_path):
    images = tmp_path / "images.json"
    images.write_text(json.dumps({"studio": "studio@sha256:" + "a" * 64}))
    values = support.parse_settings(['phase="jobs"', f"images=@{images}", "count=2"])
    assert values == {
        "phase": "jobs",
        "images": {"studio": "studio@sha256:" + "a" * 64},
        "count": 2,
    }


@pytest.mark.parametrize("item", ["phase", "=1", ""])
def test_a_malformed_pair_is_refused(support, item):
    with pytest.raises(support.ParameterError):
        support.parse_settings([item])


def test_the_command_writes_a_parameter_file_and_a_missing_answer_stops_it_without_printing_a_value(
    support, tmp_path, capsys
):
    env_file = tmp_path / "env.json"
    env_file.write_text(
        json.dumps({"environment": "test", "shared": {}, "applications": {"profile": "production"}})
    )
    template = tmp_path / "t.bicep"
    template.write_text(
        "param environment string\nparam profile string\nparam phase string\nparam names object\n"
    )
    identifiers = tmp_path / "ids.json"
    identifiers.write_text(json.dumps({"names": {"studio": "never-printed-name"}}))
    out = tmp_path / "out.json"

    stopped = support.main(
        [
            "parameters",
            "--environment-file",
            str(env_file),
            "--section",
            "applications",
            "--template",
            str(template),
            "--identifiers",
            str(identifiers),
            "--out",
            str(out),
        ]
    )
    assert stopped == 1 and not out.exists()
    printed = capsys.readouterr().out
    assert "phase" in printed and "never-printed-name" not in printed

    done = support.main(
        [
            "parameters",
            "--environment-file",
            str(env_file),
            "--section",
            "applications",
            "--template",
            str(template),
            "--identifiers",
            str(identifiers),
            "--set",
            'phase="jobs"',
            "--out",
            str(out),
        ]
    )
    assert done == 0
    written = json.loads(out.read_text())
    assert written["parameters"]["phase"] == {"value": "jobs"}
    assert written["parameters"]["environment"] == {"value": "test"}
