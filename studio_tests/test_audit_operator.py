"""Operator verification runs against a stable revision without blocking other callers."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from workflow_studio_server import audit_routes, callers, recording
from workflow_studio_server.store.testing import connection

from studio_tests import entra_fixtures as fx
from studio_tests.test_audit_access_restore import workspace
from studio_tests.test_audit_index import append
from studio_tests.test_entra_token_mode import studio as studio

VERIFY = "/api/audit/verify"


def test_operator_checks_full_history_outside_the_lock_and_retries_a_racing_commit(
    tmp_path, monkeypatch
):
    with workspace(tmp_path / "operator.sqlite", seed=True) as (service, sign_in):
        auditor = sign_in("auditor")
        chain = service.audit_chain
        with service.joined():
            for n in range(105):
                append(service, n)
        chain.tick()
        start = chain.tail("lab")["sequence"]
        phases, links = [], []

        def observe(phase, original):
            def observed(*args):
                assert not service.lock._is_owned(), phase
                if phase == "_check_entry":
                    links.append(args[2])
                if phase not in phases:
                    with ThreadPoolExecutor(max_workers=1) as pool:
                        assert pool.submit(service.store_health).result(timeout=3).writer
                        if phase == "_authority_rows":
                            pool.submit(append, service, 106).result(timeout=3)
                    phases.append(phase)
                return original(*args)

            return observed

        with monkeypatch.context() as patch:
            for obj, method in (
                (chain.anchors, "head"),
                (chain, "_check_entry"),
                (chain, "_authority_rows"),
            ):
                patch.setattr(obj, method, observe(method, getattr(obj, method)))
            response = auditor.post(VERIFY)
        assert response.status_code == 200, response.text
        assert response.json() == {"status": "ok", "sequence": start + 1}
        assert phases == ["head", "_check_entry", "_authority_rows"]
        assert links == list(range(1, start + 2))
        assert chain.reports["lab"] == response.json()


@pytest.mark.parametrize("revoke", ["read_audit", "read", "session"])
def test_operator_must_still_be_entitled_after_anchor_read(tmp_path, monkeypatch, revoke):
    with workspace(tmp_path / "changed.sqlite", seed=True) as (service, sign_in):
        auditor = sign_in("auditor")
        chain = service.audit_chain
        read = chain.anchors.head
        before = chain.reports.get("lab")

        def change(*args):
            if revoke == "session":
                auditor.app.state.sessions.revoke(auditor.cookies.get("studio_session"))
            else:
                role = service.get("principal", "auditor", "lab")
                role["permissions"].remove(revoke)
                service.put("principal", "auditor", "lab", role)
            return read(*args)

        with monkeypatch.context() as patch:
            patch.setattr(chain.anchors, "head", change)
            response = auditor.post(VERIFY)
        assert response.status_code == (401 if revoke == "session" else 403), response.text
        assert "sequence" not in response.json()
        assert chain.reports.get("lab") == before


def test_operator_cannot_return_an_answer_that_keeps_changing(tmp_path, monkeypatch):
    with workspace(tmp_path / "contention.sqlite", seed=True) as (service, sign_in):
        auditor = sign_in("auditor")
        chain = service.audit_chain
        prior = chain.reports.get("lab")
        inspect = chain._authority_rows
        calls = []

        def race(*args):
            inspect(*args)
            calls.append(True)
            append(service, len(calls))

        with monkeypatch.context() as patch:
            patch.setattr(chain, "_authority_rows", race)
            response = auditor.post(VERIFY)
        assert response.status_code == 409, response.text
        assert response.json()["code"] == "audit_unverified" and len(calls) == 3
        assert chain.reports.get("lab") == prior
        assert auditor.post(VERIFY).json()["status"] == "ok"


def test_operator_still_receives_the_signed_journal_failure(tmp_path):
    with workspace(tmp_path / "gap.sqlite", seed=True) as (service, sign_in):
        auditor = sign_in("auditor")
        assert auditor.post(VERIFY).json()["status"] == "ok"
        connection(service).execute(
            "UPDATE documents SET body='{}' WHERE team='lab' AND id=?",
            (recording.entry_id(1),),
        )
        response = auditor.post(VERIFY)
        assert response.status_code == 200
        assert response.json() == {
            "status": "integrity_failed",
            "sequence": 1,
            "reason": "audit_record",
        }


@pytest.mark.parametrize("reason", ["expired", "blocked"])
def test_operator_token_is_checked_again_after_the_external_wait(studio, monkeypatch, reason):
    service, _, caller = studio
    auditor = caller(fx.person(fx.AUDITOR, "Auditor"))
    owner = caller(fx.person(fx.OWNER, "ReleaseOwner"))
    assert owner.get("/api/session").is_success
    assert auditor.post(VERIFY).json()["status"] == "ok"
    chain = service.audit_chain
    read = chain.anchors.head

    def change(*args):
        if reason == "expired":
            monkeypatch.setattr(audit_routes, "time", lambda: float("inf"), raising=False)
        else:
            callers.change_block(service, "lab", fx.OWNER, fx.AUDITOR, True)
        return read(*args)

    with monkeypatch.context() as patch:
        patch.setattr(chain.anchors, "head", change)
        response = auditor.post(VERIFY)
    assert response.status_code == (401 if reason == "expired" else 403), response.text
    assert response.json()["code"] == ("token_invalid" if reason == "expired" else "caller_blocked")
