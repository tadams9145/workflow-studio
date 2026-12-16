"""Offline Q01 assertions. The installed matrix itself runs outside the pytest child guard."""

import json
import sqlite3
from collections import Counter
from contextlib import closing

import pytest

from scripts.q01.checks import Cell, cells, check_effects, check_projection, complete


def test_only_the_full_cartesian_product_and_controls_can_qualify():
    matrix = list(cells())
    assert len(set(matrix)) == 40
    assert Counter(cell.kind for cell in matrix) == {
        "pricing-review": 32,
        "supplier-onboarding": 4,
        "sales-movers-review": 4,
    }
    pricing = [cell for cell in matrix if cell.pricing]
    assert Counter((cell.version, cell.optional) for cell in pricing) == {
        (version, optional): 4
        for version in (2, 3)
        for optional in ((), ("extract",), ("summarise",), ("extract", "summarise"))
    }
    assert len({cell.label for cell in matrix}) == len(matrix)
    rows = []
    for cell in matrix:
        effects = {"approved": 1, "returned": 0}
        if cell.pricing:
            effects["expired"] = 0
        route = "pricing" if cell.pricing else "generic"
        refusals = ["python-edit", "python-import"]
        if cell.pricing:
            refusals += ["canvas-edit", "canvas-import"]
        rows.append(
            {
                "cell": cell.label,
                "passed": True,
                "phase": "complete",
                "effects": effects,
                "cases": 3,
                "authoring_verified": True,
                "cross_surface_refusals": refusals,
                "pending_recovered_by_key": cell.pricing,
                "recovered_by_key": True,
                "second_caller_denied": list(effects),
                "rejected_responses": ["malformed", "wrong-digest"] if cell.pricing else [],
                "release_digest": "a" * 64,
                "project_sha256": "b" * 64,
                "equivalent_digest": "c" * 64,
                "successor_digest": "d" * 64,
                "submissions": [{"route": route, "status": 202}] * len(effects),
            }
        )
    assert complete(rows)
    for bad in (
        {"effects": {}},
        {"authoring_verified": False},
        {"cross_surface_refusals": ["python-edit", "canvas-edit"]},
        {"pending_recovered_by_key": False},
        {"recovered_by_key": False},
        {"second_caller_denied": ["approved"]},
        {"rejected_responses": ["wrong-digest"]},
        {"passed": 1},
        {"submissions": []},
        {"phase": "submit"},
        {"release_digest": "wrong"},
        {"equivalent_digest": "a" * 64},
    ):
        assert not complete([{**rows[0], **bad}, *rows[1:]])
    assert not complete(rows[:-1])
    assert not complete(rows + rows[:1])
    assert not complete([*rows[:-1], rows[0]])
    assert not complete([*rows[:-1], {**rows[-1], "passed": False}])


@pytest.fixture
def result():
    return {
        "request_id": "synthetic",
        "resubmission": 1,
        "approval_level": "standard",
        "route": "standard-review",
        "findings": [{"rule_version": "synthetic-rule", "label": "source"}],
        "packet_digest": "1" * 64,
    }


def test_projection_must_agree_with_reviewed_packet_and_exact_wire_types(result):
    packet = {
        "request": {"request_id": "synthetic", "resubmission": 1},
        "approval_level": "standard",
        "route": {"id": "standard-review"},
        "findings": [{"rule_version": "synthetic-rule", "class": "source"}],
        "digest": "1" * 64,
    }
    check_projection(result, packet)
    for change in (
        {"request_id": "other"},
        {"resubmission": True},
        {"resubmission": 1.0},
        {"packet_digest": "2" * 64},
        {"route": "senior-review"},
        {"draft": "synthetic"},
        {"findings": [dict(result["findings"][0], extra=True)]},
        {"findings": []},
    ):
        with pytest.raises(AssertionError):
            check_projection({**result, **change}, packet)


def test_count_actual_committed_effects_and_fields_even_if_worker_claims_success(tmp_path, result):
    db = tmp_path / "consumer.sqlite"
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.execute("CREATE TABLE effects(run_id TEXT, fields TEXT)")
        conn.execute("CREATE TABLE consumed(consumer TEXT, run_id TEXT)")
        check_effects(db, None, None)
        with pytest.raises(AssertionError):
            check_effects(db, "expected", result)
        conn.execute("INSERT INTO effects VALUES (?, ?)", ("expected", json.dumps(result)))
        with pytest.raises(AssertionError):
            check_effects(db, "expected", result)
        conn.execute("INSERT INTO consumed VALUES ('fixture', 'expected')")
        check_effects(db, "expected", result)
        with pytest.raises(AssertionError):
            check_effects(db, "expected", result, caller="different")
        for run, fields in ((None, None), ("different", result), ("expected", {})):
            with pytest.raises(AssertionError):
                check_effects(db, run, fields)
        conn.execute("INSERT INTO effects SELECT * FROM effects")
        with pytest.raises(AssertionError):
            check_effects(db, "expected", result)


def test_analyst_and_sdk_publish_matching_synthetic_work_with_separate_owners(tmp_path):
    from scripts.q01.studio import Lab

    cell = Cell("pricing-review", 2, (), "python", "local")
    with Lab(tmp_path, cell) as lab:
        release = lab.author()
        project = lab.export(release, cell)
        assert project["manifest"]["release_digest"] == release["digest"]
        assert release["cases"] >= 3
        assert release["equivalent_digest"] != release["digest"]


def test_a_missing_or_changed_package_cannot_leave_an_earlier_matrix_green(tmp_path):
    import hashlib

    from scripts.q01_acceptance import packages

    files = [
        *(
            f"workflow_studio_{name}-1.0.0-py3-none-any.whl"
            for name in ("sdk", "server", "synthetic")
        ),
        "workflow-studio-client-1.0.0.tgz",
    ]
    for name in files:
        (tmp_path / name).write_text(name)
    hashes = {name: hashlib.sha256(name.encode()).hexdigest() for name in files}
    (tmp_path / "SHA256SUMS").write_text("".join(f"{v}  {k}\n" for k, v in hashes.items()))
    (tmp_path / "build-manifest.json").write_text(
        json.dumps({"artifacts": hashes, "version": "1.0.0"})
    )
    assert packages(tmp_path) == ("1.0.0", hashes)
    (tmp_path / files[0]).write_text("changed")
    with pytest.raises(ValueError):
        packages(tmp_path)
    (tmp_path / files[0]).write_text(files[0])
    (tmp_path / files[-1]).unlink()
    with pytest.raises(ValueError):
        packages(tmp_path)


def test_reviewer_probe_reads_real_synthetic_approval_return_and_expiry(tmp_path):
    from workflow_studio_server.pricing_v2 import admission
    from workflow_studio_synthetic.cases import build_corpus

    from scripts.q01.decisions import pricing_decision
    from scripts.q01.studio import REQUESTS, TEAM, Lab, ok

    cell = Cell("pricing-review", 3, ("extract", "summarise"), "python", "local")
    with Lab(tmp_path, cell) as lab:
        release = lab.analyst_release()
        requester = lab.as_role("requester")
        for outcome, index in (("approved", 8), ("returned", 4), ("expired", 13)):
            source = build_corpus().cases[index - 1].request.acr_id
            body = {
                "workflow_id": release["workflow_id"],
                "request_id": source,
                "key": f"synthetic-{outcome}",
                "release_id": release["id"],
            }
            ref = ok(requester.post(REQUESTS, json=body))["reference"]
            lab.work()
            run_id = lab.service.get(admission.PENDING, ref, TEAM)["run_id"]
            fields = pricing_decision(lab, release, run_id, source, outcome)
            assert (fields is not None) == (outcome == "approved")
        assert len(lab.service.keys(admission.RESULTS, TEAM)) == 1


def test_summary_projection_rejects_omissions_legacy_fields_and_wrong_types():
    from scripts.q01.checks import check_summary

    summary = {
        "saves": [
            "request_id (string), route (string), approval_level (string), findings (array)",
            "rule_version and label",
            "resubmission (integer), packet_digest (string)",
        ]
    }
    check_summary(summary)
    for text in (
        "",
        "resubmission (string), packet_digest (string)",
        "resubmission (integer), packet_digest (string), division (string)",
    ):
        with pytest.raises(AssertionError):
            check_summary({"saves": [*summary["saves"][:-1], text]})


def test_idle_generic_step_waits_for_the_pricing_writer_and_has_a_deadline():
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts.q01.studio import Lab

    writer = Mock()
    writer.step.return_value = False
    writer.pricing.available.side_effect = [False, True]
    lab = SimpleNamespace(writer=writer)
    Lab.work(lab)
    writer.wake.wait.assert_called_once()
    assert 0 < writer.wake.wait.call_args.args[0] <= 1
    assert writer.step.call_count == 2
    writer.pricing.available.side_effect = None
    writer.pricing.available.return_value = False
    with pytest.raises(AssertionError, match="worker_budget"):
        Lab.work(lab)
    assert writer.step.call_count <= 32


def test_recovery_requires_a_matching_durable_intent_and_admission(tmp_path):
    from scripts.q01.checks import check_recovery

    db = tmp_path / "application.sqlite"
    with closing(sqlite3.connect(db, isolation_level=None)) as conn:
        conn.executescript("""
            CREATE TABLE intents(request_key TEXT, run_id TEXT);
            CREATE TABLE admission_refs(request_key TEXT, reference TEXT);
            INSERT INTO intents VALUES ('original', NULL);
        """)
        with pytest.raises(AssertionError):
            check_recovery(db, "original", "run", "reference")
        conn.execute("UPDATE intents SET run_id='run'")
        check_recovery(db, "original", "run", None)
        with pytest.raises(AssertionError):
            check_recovery(db, "original", "run", "reference")
        conn.execute("INSERT INTO admission_refs VALUES ('original', 'reference')")
        check_recovery(db, "original", "run", "reference")
        with pytest.raises(AssertionError):
            check_recovery(db, "original", "run", None)
        for args in (("other", "run", "reference"), ("original", "run", "wrong")):
            with pytest.raises(AssertionError):
                check_recovery(db, *args)


def test_full_build_inventory_and_packed_ui_must_match_even_without_staging(tmp_path, monkeypatch):
    import hashlib
    import zipfile

    from scripts import build_guides
    from scripts import q01_acceptance as q01

    monkeypatch.setattr(q01, "ROOT", tmp_path)
    ui = [
        "DESIGN.md",
        "UX-CONTRACT.md",
        "studio-ui/index.html",
        "studio-ui/package.json",
        "studio-ui/package-lock.json",
        "studio-ui/tsconfig.json",
        "studio-ui/vite.config.ts",
        "studio-ui/src/view.tsx",
        "scripts/build_guides.py",
        "docs/guides/README.md",
        "docs/guides/first-run.md",
        "packages/workflow-studio-client/package.json",
        "packages/workflow-studio-client/src/index.ts",
    ]
    other = [
        "scripts/build_sdk.py",
        "scripts/build_api_docs.py",
        "packages/workflow-studio-server/README.md",
        "packages/workflow-studio-server/pyproject.toml",
        "packages/workflow-studio-server/src/workflow_studio_server/__init__.py",
        "packages/workflow-studio-server/src/workflow_studio_server/runtime.py",
        "packages/workflow-studio-sdk/pyproject.toml",
        "packages/workflow-studio-sdk/src/templates/example.txt",
        "packages/workflow-studio-synthetic/pyproject.toml",
        "packages/workflow-studio-client/tsconfig.json",
        "packages/workflow-studio-server/src/workflow_studio_server/store/migrations/0001_test.sql",
    ]
    for name in ui + other:
        path = tmp_path / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {name}\n")
    paths = {name: q01.sha(tmp_path / name) for name in ui + other}
    stage = ".demo-tmp/staged-ui"
    wheel = tmp_path / "workflow_studio_server-1.0.0-py3-none-any.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("workflow_studio_server/ui/index.html", "synthetic")
        for name, page in build_guides.documents(tmp_path / "docs/guides").items():
            archive.writestr("workflow_studio_server/ui/guides/" + name, page)
            paths[f"{stage}/guides/{name}"] = hashlib.sha256(page.encode()).hexdigest()
    output = f"{stage}/index.html"
    paths[output] = hashlib.sha256(b"synthetic").hexdigest()
    ui_manifest = {name: value for name, value in paths.items() if name not in other}
    (tmp_path / "ui-build-manifest.json").write_text(json.dumps(ui_manifest))
    manifest = {"version": "1.0.0", "ui_directory": stage, "sources": paths}
    q01.check_sources(tmp_path, manifest)
    for name in [*ui, other[5], other[7], other[-1], output]:
        missing = dict(paths)
        del missing[name]
        for broken in (missing, {**paths, name: "0" * 64}):
            with pytest.raises(ValueError):
                q01.check_sources(tmp_path, {**manifest, "sources": broken})
    with pytest.raises(ValueError):
        q01.check_sources(tmp_path, {**manifest, "sources": {**paths, "extra": "1" * 64}})
    with pytest.raises(ValueError):
        q01.check_sources(tmp_path, {**manifest, "ui_directory": "studio-ui/src"})
    # A newer source fingerprint alongside a stale wheel is still a mismatch.
    guide = "docs/guides/first-run.md"
    old = (tmp_path / guide).read_bytes()
    (tmp_path / guide).write_text("# Changed lesson\n")
    current = q01.sha(tmp_path / guide)
    fingerprints = tmp_path / "ui-build-manifest.json"
    fingerprints.write_text(json.dumps({**ui_manifest, guide: current}))
    with pytest.raises(ValueError, match="guides"):
        q01.check_sources(tmp_path, {**manifest, "sources": {**paths, guide: current}})
    (tmp_path / guide).write_bytes(old)
    fingerprints.write_text(json.dumps(ui_manifest))
    # Omitting a changed UI source from both manifests still cannot qualify.
    name = "studio-ui/vite.config.ts"
    del paths[name], ui_manifest[name]
    (tmp_path / "ui-build-manifest.json").write_text(json.dumps(ui_manifest))
    with pytest.raises(ValueError):
        q01.check_sources(tmp_path, manifest)


@pytest.mark.parametrize(
    "fault, code", [("malformed", "invalid_response"), ("wrong-digest", "packet_digest_mismatch")]
)
def test_injected_fault_requires_explicit_validation_not_consumer_crash(
    monkeypatch, tmp_path, fault, code
):
    import io
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from scripts.q01 import bridge

    lab = SimpleNamespace(
        directory=tmp_path,
        cell=Cell("pricing-review", 2, (), "python", "local"),
        codes={"requester": "synthetic"},
        origin="https://studio.example.test",
        application=False,
    )
    consumer = bridge.Consumer(lab, {"files": {"worker.py": ""}}, {})
    process = MagicMock()
    process.__enter__.return_value = process
    monkeypatch.setattr(bridge.subprocess, "Popen", lambda *args, **kwargs: process)

    def exchange(event):
        consumer.injected = True
        return {}

    monkeypatch.setattr(consumer, "exchange", exchange)

    def consume(exit_code, answer):
        process.wait.return_value = exit_code
        result = "" if answer is None else json.dumps({"result": answer}) + "\n"
        process.stdout = io.StringIO("{}\n" + result)
        return consumer.invoke("consume", "synthetic", {}, fault=fault)

    for exit_code, answer in (
        (1, None),
        (0, {"state": "unknown", "effect_recorded": False}),
        (0, {"error": "transport_error", "outcome": "read_only"}),
        (0, {"error": code, "outcome": "unknown"}),
        (1, {"error": code, "outcome": "read_only"}),
    ):
        with pytest.raises(AssertionError):
            consume(exit_code, answer)
    expected = {"error": code, "outcome": "read_only"}
    assert consume(0, expected) == expected


def test_pending_recovery_requires_actual_lookup_exact_reference_and_no_effect(monkeypatch):
    from types import SimpleNamespace

    from scripts.q01 import bridge, checks

    key, reference = "q01-approved", "adm-" + "a" * 32
    inputs = {"request_id": "synthetic"}
    release = {"id": "release", "workflow_id": "review", "digest": "d" * 64}
    status = {
        "state": "being_admitted",
        "reference": reference,
        "workflow_id": release["workflow_id"],
        "request_id": inputs["request_id"],
        "release_id": release["id"],
        "release_digest": release["digest"],
    }
    consumer = SimpleNamespace(
        calls=[],
        posts=[(bridge.REQUESTS, 202)],
        submission=bridge.REQUESTS,
        db=None,
        ack={"reference": reference},
        release=release,
    )
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
            CREATE TABLE intents(request_key TEXT, run_id TEXT);
            CREATE TABLE admission_refs(request_key TEXT, reference TEXT);
            CREATE TABLE effects(run_id TEXT, fields TEXT);
            CREATE TABLE consumed(consumer TEXT, run_id TEXT);
            INSERT INTO intents VALUES ('q01-approved', NULL);
        """)
        monkeypatch.setattr(
            checks, "query", lambda _, sql, args=(): db.execute(sql, args).fetchall()
        )

        def recover(answer=status, *, lookup=True, posted=False):
            def invoke(action, request_key, original):
                assert (action, request_key, original) == ("recover", key, inputs)
                if lookup:
                    consumer.calls.append(("GET", f"{bridge.REQUESTS}/by-key/{key}", 200))
                if posted:
                    consumer.posts.append((bridge.REQUESTS, 202))
                consumer.lookup = answer
                return {
                    "state": "being_admitted",
                    "request_key": key,
                    "reference": reference,
                    "effect_recorded": False,
                }

            consumer.invoke = invoke
            bridge.Consumer.recover_pending(consumer, key, inputs)

        with pytest.raises(AssertionError):
            recover()
        db.execute("INSERT INTO admission_refs VALUES (?, ?)", (key, reference))
        recover()
        with pytest.raises(AssertionError):
            recover(lookup=False)
        for change in (
            {"state": "unrecorded"},
            {"reference": "other"},
            {"request_id": "other"},
            {"run_id": "late"},
        ):
            with pytest.raises(AssertionError):
                recover({**status, **change})
        db.execute("INSERT INTO effects VALUES ('run', '{}')")
        with pytest.raises(AssertionError):
            recover()
        db.execute("DELETE FROM effects")
        with pytest.raises(AssertionError):
            recover(posted=True)


@pytest.mark.parametrize("kind", ["pricing-review", "supplier-onboarding", "sales-movers-review"])
@pytest.mark.parametrize("profile", ["local", "application"])
def test_other_editor_can_read_but_cannot_save_or_import_over_the_same_id(
    kind, profile, monkeypatch, tmp_path
):
    from unittest.mock import Mock

    from scripts.q01 import studio

    cell = Cell(kind, 2 if kind == "pricing-review" else 1, (), "python", profile)
    if profile == "application":
        ui = tmp_path / "ui"
        ui.mkdir()
        (ui / "index.html").write_text("<!doctype html><title>Studio</title>")
        monkeypatch.setattr(
            studio.workflow_studio_server, "__file__", str(tmp_path / "__init__.py")
        )
    with studio.Lab(tmp_path, cell) as lab:
        expected = ["python-edit", "python-import"]
        for role in ("analyst", "developer") if cell.pricing else ("analyst",):
            studio.ok(
                lab.as_role(role).post(
                    f"/api/workflow-types/{kind}/workflows",
                    params={"version": cell.version},
                    json={"id": f"q01-{role}", "name": "Synthetic review", "optional": []},
                )
            )
        if cell.pricing:
            expected += ["canvas-edit", "canvas-import"]
        assert lab.verified_authors()
        assert lab.cross_surface_refusals() == expected
        target = lab.as_role("developer")
        # A blanket permission denial does not establish ownership enforcement.
        with monkeypatch.context() as bypass:
            bypass.setattr(target, "put", Mock(return_value=Mock(status_code=403)))
            with pytest.raises(AssertionError):
                lab.cross_surface_refusals()
        with monkeypatch.context() as bypass:
            bypass.setattr(target, "post", Mock(return_value=Mock(status_code=201)))
            with pytest.raises(AssertionError):
                lab.cross_surface_refusals()


def test_dirty_diagnostics_do_not_claim_head_as_their_qualified_source(tmp_path, monkeypatch):
    from scripts import q01_acceptance as q01

    (tmp_path / "build-manifest.json").write_text("{}")
    monkeypatch.setattr(q01, "packages", lambda _: ("1.0.0", {}))
    monkeypatch.setattr(q01, "check_sources", lambda *_: None)
    dirty = b" M studio-ui/vite.config.ts"

    def output(command, **options):
        if command[0] == "node":
            return "v24.0.0"
        if "rev-parse" in command:
            return "a" * 40
        assert "status" in command and "--untracked-files=normal" in command
        return dirty

    monkeypatch.setattr(q01.subprocess, "check_output", output)
    assert q01.inputs(tmp_path)["source_tree"] is None
    dirty = b""
    assert q01.inputs(tmp_path)["source_tree"] == "a" * 40
