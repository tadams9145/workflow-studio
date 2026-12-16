"""Pricing review version 2's case runs without the synthetic data package (lane 9B).

06-SPECS section 16, item 3, and section 12: a case run reads the type's recorded examples and
the case's own inputs; the evaluation corpus, its fixture source and the scripted fixtures are
in no production image. These tests run where that package is present, as the independent
oracle: they check the recorded examples against it, and check that nothing the production
server loads needs it.
"""

import ast
import importlib.abc
import sys
from pathlib import Path

import pytest
from workflow_studio_server import type_packs
from workflow_studio_server.case_execution import CaseRuntime
from workflow_studio_server.packs import pricing_review_v2 as v2_pack
from workflow_studio_server.pricing_v2 import case_examples, case_runner, case_source, pack, real
from workflow_studio_synthetic.cases import build_corpus

ROOT = Path(__file__).resolve().parents[1]
# Module names are paths under the server package's source folder.
SOURCE = ROOT / "packages/workflow-studio-server/src"
sys.path.insert(0, str(ROOT / "scripts"))

import production_pricing_case_smoke as smoke  # noqa: E402
import record_pricing_v2_examples as recorder  # noqa: E402

EXCLUDED = smoke.EXCLUDED
# The only places a production module may name the synthetic data package, each inside a
# function that a production server never calls.
LAZY = {
    (
        "packages/workflow-studio-server/src/workflow_studio_server/hosted.py",
        "create_hosted_app",
    ),  # legacy tester sign-in only
    (
        "packages/workflow-studio-server/src/workflow_studio_server/runtime.py",
        "_initialize",
    ),  # only when fixtures are enabled
    (
        "packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/real.py",
        "mock_source",
    ),
    ("packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/real.py", "run_corpus"),
    (
        "packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/admission.py",
        "local_admitter",
    ),
}


def _installed():
    return type_packs.get(pack.TYPE_ID, pack.VERSION)


def test_the_recorded_examples_are_a_fresh_recording_from_the_synthetic_source():
    assert recorder.render(recorder.record()) == (
        ROOT
        / "packages/workflow-studio-server/src/workflow_studio_server/pricing_v2/case_examples.py"
    ).read_text(encoding="utf-8")


def test_only_the_packs_own_example_requests_are_recorded():
    corpus = build_corpus().cases
    assert v2_pack._EXAMPLES == {n: corpus[n - 1].request.acr_id for n in v2_pack._EXAMPLES}
    asked = {case.form["request_id"] for case in _installed().cases}
    assert set(case_source.recorded_requests()) == asked == set(v2_pack._EXAMPLES.values())
    # Not a copy of the corpus: six of its forty-three requests, as answered for these reads.
    assert len(asked) == 6 < len(corpus)
    assert case_examples.DIGEST


def test_each_example_case_gives_the_synthetic_sources_answer_from_its_record():
    installed = _installed()
    spec = v2_pack._workflow(extract=True, summarise=True)

    def observe(case, **source):
        runtime = CaseRuntime(installed)
        try:
            seen = case_runner._evaluate(
                runtime,
                v2_pack.TABLE,
                spec.id,
                dict(case.form),
                case.action,
                extract=True,
                summarise=True,
                **source,
            )
        finally:
            runtime.close()
        fields = dict(seen.fields)
        packet = {k: v for k, v in fields.items() if k not in ("evidence", "freshness", "digest")}
        return seen.status, seen.saved, seen.code, seen.steps, packet

    for case in installed.cases:
        recorded = observe(case)
        synthetic = observe(case, source=real.mock_source(), recorded_only=False)
        assert recorded == synthetic, case.name
        assert recorded[4]["route"]["id"] == case.expected["route"], case.name


def test_a_case_naming_another_edition_is_not_run():
    request_id = next(iter(case_source.recorded_requests()))
    assert case_source.supports(request_id, None)
    assert not case_source.supports(request_id, "edition-z")
    assert not case_source.supports("SYN-ACR-000000000000000000ff", None)


def test_a_read_with_no_recorded_answer_is_refused_like_an_unknown_record():
    with pytest.raises(case_source.SourceError) as refused:
        case_source.RecordedPricingSource().read(
            "request", request_id="SYN-ACR-000000000000000000ff"
        )
    assert refused.value.status == "refused"


def _module_level_imports(tree: ast.Module) -> list[str]:
    found = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            found += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            found.append(("." * node.level) + (node.module or ""))
    return found


def _names_excluded(path: Path, name: str) -> bool:
    if name.startswith("."):
        package = ".".join(path.relative_to(SOURCE).with_suffix("").parts[:-1])
        parts = package.split(".")
        up = len(name) - len(name.lstrip("."))
        name = ".".join(parts[: len(parts) - up + 1]) + "." + name.lstrip(".")
    return any(name == module or name.startswith(module + ".") for module in EXCLUDED)


def test_no_production_module_imports_the_synthetic_data_package():
    excluded_files = {
        SOURCE / (module.replace(".", "/") + suffix)
        for module in EXCLUDED
        for suffix in (".py", "")
    }
    offenders = []
    for path in sorted(
        (ROOT / "packages/workflow-studio-server/src/workflow_studio_server").rglob("*.py")
    ):
        if any(path == f or f in path.parents for f in excluded_files):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        offenders += [
            f"{path.relative_to(ROOT)}: {name}"
            for name in _module_level_imports(tree)
            if _names_excluded(path, name)
        ]
        for function in ast.walk(tree):
            if not isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            for node in ast.walk(function):
                if isinstance(node, ast.ImportFrom) and _names_excluded(
                    path, ("." * node.level) + (node.module or "")
                ):
                    where = (str(path.relative_to(ROOT)), function.name)
                    if where not in LAZY:
                        offenders.append(f"{where[0]}: inside {where[1]}")
    assert offenders == []


class _Refused(importlib.abc.MetaPathFinder):
    def find_spec(self, name, path=None, target=None):
        if any(name == module or name.startswith(module + ".") for module in EXCLUDED):
            raise ModuleNotFoundError(name, name=name)
        return None


def test_the_production_smoke_runs_analyst_cases_and_activation_without_the_package(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(sys, "meta_path", [_Refused(), *sys.meta_path])
    # Earlier tests may have loaded the package; while this runs, it is as if never installed.
    for name in list(sys.modules):
        if any(name == module or name.startswith(module + ".") for module in EXCLUDED):
            monkeypatch.delitem(sys.modules, name)
    steps = []
    smoke.run(tmp_path, steps)
    assert [step["step"] for step in steps] == [
        "packs-validated",
        "shipped-parts-approved",
        "analyst-cases-pass",
        "changed-expectation-fails",
        "unrecorded-request-fails",
        "activated",
    ]
    assert steps[0]["type_pin"] == _installed().descriptor.pin().digest
