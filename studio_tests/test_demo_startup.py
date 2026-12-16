"""The demo starts with independently approved synthetic parts and an empty pricing canvas."""

import sys

from workflow_studio_sdk.contracts import digest
from workflow_studio_server import demo_identities, pricing_demo, server
from workflow_studio_server.runtime import Studio


def test_demo_flag_seeds_parts_only(tmp_path, monkeypatch):
    args = {}
    monkeypatch.setattr(sys, "argv", ["studio", "--demo", "--no-worker"])
    monkeypatch.setattr(server, "run_server", lambda *pos, **kwargs: args.update(kwargs))
    server.main()
    assert args["demo"] and args["no_worker"]

    studio = Studio(tmp_path / "start.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        for part in pricing_demo.operations():
            assert digest(studio.catalog("lab")[part.id]) == digest(part)
            ownership = studio.get("operation_governance", part.id, "lab")
            assert ownership["approved_by"] == "release-owner"
            assert ownership["registered_by"] != ownership["approved_by"]
        assert studio.get("draft", pricing_demo.WORKFLOW_ID, "lab", required=False) is None
        assert not studio.items("release", "lab")
        before = studio.db.total_changes
        demo_identities.seed_demo(studio, "lab")
        assert studio.db.total_changes == before
    finally:
        studio.close()


def test_unknown_adapter_is_refused_before_the_listener_starts(tmp_path, monkeypatch):
    import pytest

    (tmp_path / "index.html").write_text("Workflow Studio")
    monkeypatch.setenv("BROKER_MODEL_ADAPTER", "unknown-setting")
    monkeypatch.setattr(server, "ThreadingHTTPServer", lambda *a, **kw: pytest.fail("listener"))
    with pytest.raises(server.DevServerError, match="BROKER_MODEL_ADAPTER"):
        server.run_server(8787, tmp_path, None)


def test_the_reserved_adapter_is_refused_before_the_listener_starts(tmp_path, monkeypatch):
    import pytest

    (tmp_path / "index.html").write_text("Workflow Studio")
    monkeypatch.setenv("BROKER_MODEL_ADAPTER", "azure")
    monkeypatch.setattr(server, "ThreadingHTTPServer", lambda *a, **kw: pytest.fail("listener"))
    with pytest.raises(server.DevServerError, match="reserved"):
        server.run_server(8787, tmp_path, None)


def test_the_local_server_accepts_a_burst_of_page_requests(tmp_path, monkeypatch):
    """A page reads several records at once; the default backlog of five refused some."""
    import pytest

    (tmp_path / "index.html").write_text("Workflow Studio")
    seen = {}

    class Listener:
        """Stands in for the listener, so the test opens no socket."""

        request_queue_size = 5

        def __init__(self, address, _handler, bind_and_activate=True):
            seen["address"], seen["activated_at_once"] = address, bind_and_activate

        def server_bind(self):
            seen["backlog"] = self.request_queue_size
            raise OSError("stop before binding")

        def server_close(self):
            pass

    monkeypatch.setattr(server, "ThreadingHTTPServer", Listener)
    with pytest.raises(server.DevServerError):
        server.run_server(8799, tmp_path, None, new_database=True)
    assert seen == {"backlog": 128, "address": ("127.0.0.1", 8799), "activated_at_once": False}


def test_a_seed_that_fails_part_way_leaves_no_workspace_behind(tmp_path, monkeypatch):
    import pytest

    from scripts import seed_demo_workspace as seed

    database = tmp_path / "demo.sqlite"
    monkeypatch.setattr(sys, "argv", ["seed", "--database", str(database)])

    def refuse(*_args, **_kwargs):
        raise SystemExit("A route refused the seed.")

    monkeypatch.setattr(seed, "create_app", refuse)
    with pytest.raises(SystemExit, match="refused the seed"):
        seed.main()
    assert list(tmp_path.iterdir()) == []


def test_the_demo_installs_every_offered_type_with_two_different_people(tmp_path, monkeypatch):
    from workflow_studio_server import custom_logic

    from studio_tests import sample_type
    from studio_tests.certified_support import offer

    # The pricing review and this one type, whatever else the Studio offers.
    offer(monkeypatch, sample_type.PACK)
    studio = Studio(tmp_path / "types.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        for pack in (sample_type.PACK, *pricing_packs()):
            for part in pack.operations:
                ownership = studio.get("operation_governance", part.id, "lab")
                assert studio.get("operation", part.id, "lab")["status"] == "approved"
                assert ownership["approved_by"] == "release-owner"
                assert ownership["registered_by"] != ownership["approved_by"]
        rule = sample_type.rule(1)
        assert custom_logic.approved_rules(studio, "lab") == {(rule.id, 1): rule.digest}
        before = studio.db.total_changes
        demo_identities.seed_demo(studio, "lab")
        assert studio.db.total_changes == before
    finally:
        studio.close()


def pricing_packs():
    from workflow_studio_server import type_packs

    return [pack for pack in type_packs.packs() if pack.descriptor.id == "pricing-review"]


def test_the_sdk_offers_every_starter_folder_that_holds_a_bundle():
    from importlib.resources import files

    from workflow_studio_sdk import starter

    root = files("workflow_studio_sdk").joinpath("templates")
    with_bundle = sorted(
        folder.name
        for folder in root.iterdir()
        if folder.is_dir() and folder.joinpath(starter.STARTER_BUNDLE).is_file()
    )
    assert list(starter.TEMPLATES) == with_bundle
    assert {"human-review", "pricing-review"} <= set(starter.TEMPLATES)
    assert "integration" not in starter.TEMPLATES


def test_a_type_the_seeded_roles_may_not_install_is_left_uninstalled_and_the_rest_installed(
    tmp_path, monkeypatch
):
    from workflow_studio_server import custom_logic

    from studio_tests import sample_type
    from studio_tests.certified_support import offer

    offer(monkeypatch, sample_type.PACK)
    studio = Studio(tmp_path / "reduced.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        studio.revoke("lab", "developer", "author_rule", actor="grant_admin")
        # A second workspace in the same store, whose developer may not write rules.
        demo_identities.seed_local_roles(studio, "other")
        studio.revoke("other", "developer", "author_rule", actor="grant_admin")
        demo_identities.seed_demo(studio, "other")
        assert studio.get("operation", sample_type.MODEL.id, "other", required=False) is None
        assert custom_logic.approved_rules(studio, "other") == {}
        for part in pricing_packs()[0].operations:
            assert studio.get("operation", part.id, "other")["status"] == "approved"
        # Seeding again after the right was withdrawn changes nothing in the first workspace.
        before = studio.db.total_changes
        demo_identities.seed_demo(studio, "lab")
        assert studio.db.total_changes == before
    finally:
        studio.close()
