"""The shared Release 1 interfaces: what they declare, and that they fail closed."""

import ast
from pathlib import Path

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.demo_identities import PERMISSIONS
from workflow_studio_server.interfaces import (
    access,
    admission,
    broker,
    content_access,
    limits,
    storage,
    versions,
)

INTERFACES = Path(access.__file__).resolve().parent
# Prefixes that mark a stand-in for a part not yet built. Each must refuse every request.
STAND_IN = ("Unavailable", "Refusing")


def stand_ins() -> set[str]:
    found = set()
    for path in INTERFACES.glob("*.py"):
        for node in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(node, ast.ClassDef) and node.name.startswith(STAND_IN):
                found.add(f"{path.stem}.{node.name}")
    return found


def every_call() -> list[broker.BrokerCall]:
    calls = []
    for effect in ("read", "generate", "write"):
        for kind in ("real", "case"):
            operation = broker.OperationRef("op", "digest", effect)
            bound = broker.Binding("lab", "run", "step", "call", 1, "d", kind)
            calls.append(broker.BrokerCall(operation, {"x": 1}, bound, broker.CallLimits(1, 1, 1)))
    return calls


def test_every_unimplemented_default_refuses_every_request() -> None:
    """A stand-in never answers with success, whatever it is asked, until it is replaced."""
    checked = {"broker.UnavailableBroker", "admission.RefusingAdmitter"}
    assert stand_ins() == checked, "a new stand-in must be added to this check"
    unavailable = broker.UnavailableBroker(lambda: "t")
    for call in every_call():
        answer = unavailable.invoke(call)
        assert (answer.status, answer.output, answer.observation.answered_by) == (
            "unavailable",
            None,
            None,
        )
    admitter = admission.RefusingAdmitter()
    for source_id in ("src-1", "", "existing-run"):
        pending = admission.PendingAdmission("ref", "lab", "wf", "sub", "key", source_id)
        assert admitter.admit(pending) == admission.Refused("request_not_available")


def test_the_storage_interface_has_every_part_item_8_names() -> None:
    needed = {
        "get",
        "list_page",
        "write",
        "lease",
        "schema_number",
        "queued",
        "claim_next",
        "put_checkpoint",
        "get_checkpoint",
        "checkpoint_ids",
        "delete_checkpoints",
        # Agreed with lanes 7B1, 7B2 and 7E.
        "queued_everywhere",
        "keys",
        "signed",
        "rows",
        "in_transaction",
        "lock",
    }
    assert needed <= set(dir(storage.Store))
    assert {"get", "list_page", "put", "insert", "delete"} <= set(dir(storage.WriteTransaction))
    assert "after_commit" in storage.Store.__annotations__
    assert storage.PAGE_SIZE == 50
    assert set(storage.CLAIMABLE_RUN_STATUSES) <= set(storage.PENDING_RUN_STATUSES)


def test_the_storage_interface_imports_only_the_standard_library() -> None:
    """So the store package, the runtime and the recording code import it without a cycle."""
    tree = ast.parse(Path(storage.__file__).read_text(encoding="utf-8"))
    imported = {
        node.module.split(".")[0] if isinstance(node, ast.ImportFrom) and node.module else ""
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom | ast.Import)
    }
    assert imported <= {"collections", "contextlib", "dataclasses", "typing"}


def test_a_key_ring_is_a_signer() -> None:
    class Ring:
        def sign(
            self,
            kind: str,
            identity: str,
            team: str,
            body: object,
            namespace: str,
            sequence: int = 0,
        ) -> str:
            return f"ring:{sequence}"

        def verify(
            self, kind: str, identity: str, team: str, body: object, namespace: str, signature: str
        ) -> tuple[str, int]:
            return "ring", int(signature.split(":")[1])

    assert isinstance(Ring(), storage.Signer)
    assert not isinstance(b"0" * 32, storage.Signer)


def test_every_right_today_is_a_declared_right() -> None:
    held = {right for rights in PERMISSIONS.values() for right in rights}
    # The Finance desk's supervisor right is checked by its assignment route until lane 9F.
    held.add("finance_assign")
    assert held <= access.RIGHTS
    # The release owner holds read_audit from lanes 7C and 7E; read_evidence is the Auditor's,
    # who has no local fixture person.
    assert access.RIGHTS - held == {"read_evidence"}
    assert not access.RIGHTS & access.ACCESS
    # Checked inside commands, never by a route: the grant command and the extension blocks
    # that lane 7A removes. A route may not declare them.
    for internal in ("manage_grants", "synthetic_ledger_write"):
        assert internal not in access.RIGHTS
        with pytest.raises(ValueError):
            access.route_right(internal)  # type: ignore[arg-type]


def test_a_route_without_a_known_declaration_fails_closed() -> None:
    for declaration in ("review", "finance_assign", "public", "public_asset", "signed_in"):
        assert access.declared_right(access.route_right(declaration)) == declaration
    for extra in (None, {}, {access.ROUTE_RIGHT_KEY: "everything"}, {access.ROUTE_RIGHT_KEY: None}):
        with pytest.raises(LookupError):
            access.declared_right(extra)
    with pytest.raises(ValueError):
        access.route_right("everything")  # type: ignore[arg-type]


def test_only_the_health_check_and_interface_files_are_open_without_sign_in() -> None:
    open_ = access.admits_without_sign_in
    assert open_("public", "GET", "/healthz")
    assert open_("public", "HEAD", "/healthz")
    assert not open_("public", "GET", "/api/session")
    assert not open_("public", "POST", "/healthz")
    for path in ("/", "/index.html", "/assets/app.js", "/runs/run_1"):
        assert open_("public_asset", "GET", path), path
    for method, path in [
        ("POST", "/"),
        ("PUT", "/assets/app.js"),
        ("GET", "/api"),
        ("GET", "/api/runs"),
        ("GET", "//api/runs"),
        ("GET", "/API/runs"),
        ("GET", "/assets/../api/runs"),
    ]:
        assert not open_("public_asset", method, path), (method, path)
    for declaration in sorted(access.RIGHTS) + ["signed_in"]:
        assert not open_(declaration, "GET", "/healthz"), declaration
        assert not open_(declaration, "GET", "/"), declaration


def test_signed_in_admits_people_and_rights_admit_their_holders() -> None:
    person = access.Caller("p", "person", frozenset())
    rehearsal = access.Caller("r", "rehearsal_application", frozenset({"read", "review"}))
    application = access.Caller("a", "application", frozenset({"submit"}))
    system = access.Caller("s", "system", frozenset())
    assert access.allows("signed_in", person) and access.allows("signed_in", rehearsal)
    assert not access.allows("signed_in", application)
    assert not access.allows("signed_in", system)
    assert access.allows("submit", application)
    assert not access.allows("read", application)
    assert not access.allows("finance_assign", rehearsal)
    assert not access.allows("anything", access.Caller("x", "person", frozenset({"anything"})))


def test_no_grant_covers_nothing() -> None:
    grants = [access.ScopeGrant("p1", "pricing-review", frozenset({"north"}))]
    assert access.scope_covers(grants, "p1", "pricing-review", "north")
    assert not access.scope_covers(grants, "p1", "pricing-review", "south")
    assert not access.scope_covers(grants, "p1", "other-type", "north")
    assert not access.scope_covers(grants, "p2", "pricing-review", "north")
    assert not access.scope_covers([], "p1", "pricing-review", "north")
    every = [access.ScopeGrant("p1", "pricing-review", frozenset({access.ALL}))]
    assert access.scope_covers(every, "p1", "pricing-review", "south")


def caller(object_id: str, *rights: str) -> access.Caller:
    return access.Caller(object_id, "person", frozenset(rights))


def test_content_goes_to_the_entitled_within_scope() -> None:
    request = content_access.RequestOwnership("pricing-review", "sub", "north")
    north = [
        access.ScopeGrant(who, "pricing-review", frozenset({"north"}))
        for who in ("sub", "rev", "aud", "rel")
    ]
    assert content_access.may_read_content(caller("sub", "read", "submit"), request, north)
    assert content_access.may_read_content(caller("rev", "read", "review"), request, north)
    assert content_access.may_read_content(caller("aud", "read", "read_evidence"), request, north)
    assert not content_access.may_read_content(
        caller("rel", "read", "activate", "manage_releases"), request, north
    )
    assert not content_access.may_read_content(caller("rev", "read", "review"), request, [])
    unscoped = content_access.RequestOwnership("sales-movers-review", "sub", None)
    assert content_access.may_read_content(caller("rev", "review"), unscoped, [])


def binding(attempt: int = 1, **change: str) -> broker.Binding:
    values = dict(workspace="lab", run_id="run", step_id="step", call_id="call", inputs_digest="d")
    values.update(change)
    return broker.Binding(**values, attempt=attempt, run_kind="real")


OPERATION = broker.OperationRef("model.summary.v1", "digest", "generate")
SEEN = broker.Observation(None, "t0", "t1", None)


def test_a_receipt_needs_its_intent() -> None:
    intent = broker.Intent(OPERATION, binding(1))
    assert broker.receipt_bound(broker.Receipt(OPERATION, binding(3), "ok", SEEN), intent)
    assert not broker.receipt_bound(broker.Receipt(OPERATION, binding(1), "ok", SEEN), None)
    assert not broker.receipt_bound(
        broker.Receipt(OPERATION, binding(1, step_id="x"), "ok", SEEN), intent
    )
    other = broker.OperationRef("model.summary.v1", "other", "generate")
    assert not broker.receipt_bound(broker.Receipt(other, binding(1), "ok", SEEN), intent)


def test_a_served_model_mismatch_is_caught() -> None:
    approved = broker.ModelAnswered("m", "m", "p")
    seen = broker.Observation("o", "t0", "t1", broker.ModelAnswered("m", "other", "p"))
    assert not broker.served_as_approved(broker.Receipt(OPERATION, binding(), "ok", seen), approved)
    assert not broker.served_as_approved(broker.Receipt(OPERATION, binding(), "ok", SEEN), approved)
    same = broker.Observation("o", "t0", "t1", approved)
    assert broker.served_as_approved(broker.Receipt(OPERATION, binding(), "ok", same), approved)


def test_only_ok_carries_output_and_the_stand_in_never_answers_ok() -> None:
    with pytest.raises(ValueError):
        broker.BrokerAnswer("refused", SEEN, {"x": 1})
    with pytest.raises(ValueError):
        broker.BrokerAnswer("ok", SEEN, None)
    call = broker.BrokerCall(OPERATION, {}, binding(), broker.CallLimits(90, 1, 1))
    answer = broker.UnavailableBroker(lambda: "t").invoke(call)
    assert (answer.status, answer.output) == ("unavailable", None)


def test_version_moves_match_the_table_and_todays_governance() -> None:
    assert versions.next_state("published", "activate") == "active"
    assert versions.next_state("active", "activate") == "active"
    assert versions.next_state("active", "quarantine") == "quarantined"
    assert versions.next_state("quarantined", "restore") == "published"
    assert versions.next_state("published", "decline") == "declined"
    assert versions.next_state("quarantined", "retire") == "retired"
    for state, action in [
        ("quarantined", "quarantine"),
        ("quarantined", "activate"),
        ("active", "decline"),
        ("declined", "restore"),
        ("retired", "activate"),
        ("published", "retire"),
        ("draft", "nope"),
    ]:
        with pytest.raises(Denied) as refused:
            versions.next_state(state, action)
        assert refused.value.code == "release_state"
    for terminal in versions.TERMINAL:
        assert all(terminal not in starts for starts, _, _ in versions.TRANSITIONS.values())
    assert versions.required_right("activate") == "activate"


def test_a_provisional_record_counts_only_where_provisional_is_set() -> None:
    signed = versions.CertificationRecord("t", 1, "d", "o1", "o2", "2027-01-01", "ref")
    provisional = versions.CertificationRecord("t", 1, "d", None, None, None, None, "waiting")
    assert versions.certification_counts(signed, "required")
    assert not versions.certification_counts(provisional, "required")
    assert versions.certification_counts(provisional, "provisional")
    assert not versions.certification_counts(None, "provisional")
    unsigned = versions.CertificationRecord("t", 1, "d", "o1", None, "2027-01-01", "ref")
    assert not versions.certification_counts(unsigned, "required")


def test_limits_default_and_a_malformed_setting_names_itself_not_its_value() -> None:
    assert limits.read_limits({}, "api")["queued_runs"] == 100
    assert limits.read_limits({"STUDIO_LIMIT_QUEUED_RUNS": "7"}, "api")["queued_runs"] == 7
    assert "model_calls_per_run" not in limits.read_limits({}, "api")
    for bad in ("0", "-1", "ten", "１"):
        with pytest.raises(limits.LimitSettingError) as error:
            limits.read_limits({"STUDIO_LIMIT_QUEUED_RUNS": bad}, "api")
        assert "STUDIO_LIMIT_QUEUED_RUNS" in str(error.value) and bad not in str(error.value)
    settings = [limit.setting for limit in limits.LIMITS.values()]
    assert len(set(settings)) == len(settings)
    assert all(s.startswith(("STUDIO_LIMIT_", "BROKER_LIMIT_")) for s in settings)


def test_shape_one_is_stored_exactly_and_an_absent_shape_is_one() -> None:
    body = {"status": "queued", "_finance": True}
    assert storage.stored_body(body, 1) == body
    assert storage.split_stored(body) == (1, body)
    assert storage.FirstShapes().of("any-kind") == storage.KindShape(1, 1)


def test_a_later_shape_is_carried_in_the_stored_body_and_stripped_on_read() -> None:
    stored = storage.stored_body({"a": 1}, 3)
    assert stored == {"a": 1, "$shape": 3}
    assert storage.split_stored(stored) == (3, {"a": 1})


def test_the_shape_key_is_reserved_and_a_malformed_shape_is_refused() -> None:
    with pytest.raises(ValueError):
        storage.stored_body({"$shape": 2}, 2)
    for bad in (0, True, "2", 2.0):
        with pytest.raises(ValueError):
            storage.stored_body({}, bad)  # type: ignore[arg-type]
    # Shape 1 has one stored form only: without the key.
    for stored_shape in (1, 0, -1, True, "3", 3.0, None):
        with pytest.raises(ValueError):
            storage.split_stored({"a": 1, "$shape": stored_shape})


def test_a_kind_is_never_written_at_a_shape_it_cannot_read() -> None:
    assert storage.KindShape(1, 2).readable == 2  # first release: read the new shape
    assert storage.KindShape(2, 2).current == 2  # next release: write it
    for current, readable in ((2, 1), (0, 1), (0, 0)):
        with pytest.raises(ValueError):
            storage.KindShape(current, readable)
    with pytest.raises(ValueError):
        storage.FirstShapes().upgrade("run", 1, {})
    assert "shape" in dir(storage.Store)
