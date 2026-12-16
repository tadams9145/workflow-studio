"""Installing a type pack is all or nothing."""

from contextlib import closing

import pytest
from workflow_studio_server import custom_logic, type_packs
from workflow_studio_server.contracts import Denied
from workflow_studio_server.demo_identities import seed_demo
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio

from studio_tests import sample_type
from studio_tests.certified_support import documents
from studio_tests.test_certified_journey import (
    TEAM,
)


def test_a_refused_install_leaves_the_workspace_exactly_as_it_was(tmp_path):
    from workflow_studio_sdk.logic_contract import FrozenLogic

    with closing(Studio(tmp_path / "packs.sqlite", key_provider=disposable_store_key())) as studio:
        seed_demo(studio, TEAM)
        clash = FrozenLogic.model_validate({**sample_type.rule(2).model_dump(), "version": 1})
        custom_logic.install_version(
            studio, TEAM, clash, author="developer", approver="release-owner"
        )
        before = documents(studio)
        with pytest.raises(Denied) as refused:
            type_packs.install(
                studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
            )
        assert refused.value.code == "logic_conflict"
        assert documents(studio) == before
        assert studio.get("operation", sample_type.MODEL.id, TEAM, required=False) is None


def test_no_reader_sees_a_part_installed_pack_and_a_fault_at_any_step_leaves_nothing(
    tmp_path, monkeypatch
):
    import sqlite3

    path = tmp_path / "packs.sqlite"
    with closing(Studio(path, key_provider=disposable_store_key())) as studio:
        seed_demo(studio, TEAM)
        before = documents(studio)
        seen = []
        install_rule = custom_logic.install_version

        def fail_after_looking(*args, **kwargs):
            # By now the pack's operation is registered and approved inside the install.
            assert studio.get("operation", sample_type.MODEL.id, TEAM)["status"] == "approved"
            with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as other:
                query = "SELECT count(*) FROM documents WHERE kind='operation' AND id=?"
                seen.append(other.execute(query, (sample_type.MODEL.id,)).fetchone()[0])
            install_rule(*args, **kwargs)
            raise sqlite3.OperationalError("synthetic fault after the last part was written")

        monkeypatch.setattr(custom_logic, "install_version", fail_after_looking)
        with pytest.raises(sqlite3.OperationalError):
            type_packs.install(
                studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
            )
        assert seen == [0]  # a second connection never saw the operation
        assert documents(studio) == before
        assert not studio.db.in_transaction

        monkeypatch.setattr(custom_logic, "install_version", install_rule)
        type_packs.install(
            studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
        )
        installed = documents(studio)
        type_packs.install(
            studio, TEAM, sample_type.PACK, author="developer", approver="release-owner"
        )
        assert documents(studio) == installed != before
