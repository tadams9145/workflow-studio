"""SDK starter and optional runtime paths without starting a listener."""

import json

from workflow_studio_sdk import WorkflowBundle
from workflow_studio_sdk.cli import main
from workflow_studio_server import server

from studio_tests.security_fixtures import enroll_test_principal


def _output(capsys):
    return json.loads(capsys.readouterr().out)


def test_starter_rehearses_real_review_paths(tmp_path, monkeypatch, capsys):
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY", raising=False)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
    project = tmp_path / "project"
    assert main(["init", str(project), "--template", "human-review"]) == 0
    assert _output(capsys)["created"]
    before = {file.name: file.read_bytes() for file in project.iterdir()}
    assert {"consumer.py", "consumer.mts", "README.md", "review-cases.json"} <= before.keys()
    assert main(["init", str(project)]) == 2
    assert _output(capsys)["code"] == "destination_exists"
    assert before == {file.name: file.read_bytes() for file in project.iterdir()}

    monkeypatch.chdir(project)
    assert main(["test"]) == 0
    report = _output(capsys)
    assert report["passed"] and report["forbidden_attempts"] == 0
    assert {case["name"]: case["status"] for case in report["cases"]} == {
        "wait-for-review": "awaiting_review",
        "source-is-stale": "blocked",
    }
    assert {case["exercise"]: case["status"] for case in report["review_cases"]} == {
        "approve": "completed",
        "reject": "rejected",
        "stale_evidence": "blocked",
        "restart": "completed",
        "lost_response": "completed",
    }


def test_core_authoring_and_optional_runtime_diagnostic(tmp_path, monkeypatch, capsys):
    from workflow_studio_sdk import cli

    monkeypatch.setattr(cli, "find_spec", lambda _name: None)
    assert main(["doctor"]) == 0
    report = _output(capsys)
    assert report["authoring"] == "ready" and report["test"] == "unavailable"
    assert "workflow-studio-server" in report["next_steps"][0]

    project = tmp_path / "project"
    assert main(["init", str(project)]) == 0
    _output(capsys)
    bundle = project / "workflow.bundle.json"
    assert main(["validate", str(bundle)]) == 0
    assert _output(capsys)["executed"] is False
    assert main(["test", str(bundle)]) == 2
    assert _output(capsys)["code"] == "runtime_unavailable"


def test_codegen_diff_and_redacted_errors(tmp_path, capsys):
    assert main(["init", str(tmp_path)]) == 0
    _output(capsys)
    bundle = tmp_path / "workflow.bundle.json"
    output = tmp_path / "types.py"
    command = ["generate-types", str(bundle), "--language", "python", "--output", str(output)]
    assert main(command) == 0
    generated = output.read_text()
    compile(generated, str(output), "exec")
    assert main(command) == 2
    assert _output(capsys)["code"] == "output_exists"
    assert output.read_text() == generated
    assert main(["diff", str(bundle), str(bundle), "--json"]) == 0
    assert _output(capsys)["changed"] is False

    payload = tmp_path / "payload.json"
    payload.write_text('{"workflow":"SENSITIVE_CANARY","operations":[]}', encoding="utf-8")
    assert main(["pack", str(payload), str(tmp_path / "packed.json")]) == 2
    text = capsys.readouterr().out
    assert "SENSITIVE_CANARY" not in text
    assert json.loads(text)["code"] == "invalid_document"


def test_dev_rejects_existing_database_without_trying_to_bind(tmp_path, monkeypatch, capsys):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("synthetic")
    database = tmp_path / "existing.sqlite"
    database.write_bytes(b"existing workspace")

    def must_not_bind(*_args, **_kwargs):
        raise AssertionError("Dev tried to bind for an existing workspace")

    monkeypatch.setattr(server, "ThreadingHTTPServer", must_not_bind)
    assert (
        main(["dev", "--port", "8788", "--ui-directory", str(ui), "--database", str(database)]) == 2
    )
    assert _output(capsys)["code"] == "database_exists"
    assert database.read_bytes() == b"existing workspace"


def test_dev_reports_occupied_port_before_creating_database(tmp_path, monkeypatch, capsys):
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("synthetic")
    database = tmp_path / "new.sqlite"

    class Occupied:
        def __init__(self, address, _handler, *, bind_and_activate):
            assert address == ("127.0.0.1", 8788) and not bind_and_activate

        def server_bind(self):
            raise OSError("Occupied")

        def server_close(self):
            pass

    monkeypatch.setattr(server, "ThreadingHTTPServer", Occupied)
    assert (
        main(["dev", "--port", "8788", "--ui-directory", str(ui), "--database", str(database)]) == 2
    )
    assert _output(capsys)["code"] == "port_unavailable"
    assert not database.exists()


def test_dev_passes_current_bundle_to_foreground_server(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    assert main(["init", str(project)]) == 0
    _output(capsys)
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("synthetic")

    def foreground(port, ui_directory, database, **options):
        assert (port, ui_directory, database) == (8788, ui, None)
        assert options["new_database"] and options["review_fixtures"]
        bundle = WorkflowBundle.load((project / "workflow.bundle.json").read_bytes())
        assert options["bundle"] == bundle

    monkeypatch.chdir(project)
    monkeypatch.setattr(server, "run_server", foreground)
    assert main(["dev", "--port", "8788", "--ui-directory", str(ui)]) == 0


def test_dev_preloads_draft_and_removes_temporary_workspace(tmp_path, monkeypatch, capsys):
    from fastapi.testclient import TestClient
    from workflow_studio_sdk import Client

    project = tmp_path / "project"
    assert main(["init", str(project)]) == 0
    _output(capsys)
    bundle = WorkflowBundle.load((project / "workflow.bundle.json").read_bytes())
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text("synthetic")

    paths = []
    app = None
    create_app = server.create_app
    studio = server.Studio

    def track_app(service, *, fixture_access, **options):
        nonlocal app
        expected = {
            "developer": {
                "read",
                "submit",
                "author",
                "author_uncertified",
                "author_rule",
                "publish",
            },
            "analyst": {"read", "author", "publish"},
            "release-owner": {"read", "approve_tool", "activate", "manage_releases", "read_audit"},
            "requester": {"read", "submit"},
            "reviewer": {"read", "review"},
        }
        assert {
            subject for team, subject in fixture_access.values() if team == "lab"
        } >= expected.keys()
        for subject, permissions in expected.items():
            assert set(service.get("principal", subject, "lab")["permissions"]) == permissions
            grant = service.get("finance_grant", subject, "lab")
            assert grant["divisions"] == ["DEMO"]
            assert grant["approval_levels"] == (["DEMO-ZCAF-1"] if subject == "reviewer" else [])
        app = create_app(service, fixture_access=fixture_access, **options)
        return app

    def track_database(store, **kwargs):
        # The server hands the Studio its store; record the file the store opened.
        paths.append(store.path)
        return studio(store, **kwargs)

    class Foreground:
        def __init__(self, address, _handler, *, bind_and_activate):
            assert address == ("127.0.0.1", 8788) and not bind_and_activate

        def server_bind(self):
            pass

        def server_activate(self):
            pass

        def server_close(self):
            pass

        def serve_forever(self):
            assert len(paths) == 1 and paths[0].exists()
            with TestClient(app) as transport:
                enroll_test_principal(transport)
                client = Client(transport)
                assert bundle.content.workflow.id in {
                    draft["spec"]["id"] for draft in client.workflows()
                }
                op = next(
                    row for row in client.catalog() if row["operation"]["id"] == "starter.quote.v1"
                )
                assert op["status"] == "draft"

    monkeypatch.setattr(server, "ThreadingHTTPServer", Foreground)
    monkeypatch.setattr(server, "Studio", track_database)
    monkeypatch.setattr(server, "create_app", track_app)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY", raising=False)
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
    server.run_server(
        8788, ui, None, review_fixtures=True, no_worker=True, new_database=True, bundle=bundle
    )
    assert len(paths) == 1 and not paths[0].parent.exists()
