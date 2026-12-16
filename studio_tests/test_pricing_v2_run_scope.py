"""Who sees a pricing version 2 run's outline (`06-SPECS.md` section 3.6, lane 9H).

Scope says on which of a type's requests a person acts; rights say what they may do. A person
with a role and no scope for a run's division sees none of it: the run's outline answers as a
run that does not exist, the run history leaves it out, and nothing about it is projected or
expired on their behalf. Within scope, everyone with `read` gets the content-free outline, as
before. The three sign-in modes reach scope differently: local fixture people come with the
fixture scope, header sign-in gives everyone the one fixed division, and token sign-in gives
only what a release owner granted. Synthetic data only.
"""

from datetime import datetime, timedelta

import pytest
from workflow_studio_server import demo_identities, scope_grants
from workflow_studio_server.contracts import Denied
from workflow_studio_server.pricing_v2 import admission, pack
from workflow_studio_server.runtime import Studio
from workflow_studio_synthetic.cases import build_corpus

from studio_tests.pricing_v2_stand_in import WORKFLOW, active_release

CORPUS = build_corpus()
MERCURY = CORPUS.cases[0].request.acr_id  # case 1, SYN-MERCURY
NEPTUNE = CORPUS.cases[36].request.acr_id  # case 37, SYN-NEPTUNE
READERS = ("requester", "reviewer", "developer", "analyst", "release-owner", "rule-owner")
CONTENT_KEYS = {"request", "packet", "comparison", "findings", "draft", "evidence", "inputs"}


@pytest.fixture
def studio(tmp_path, monkeypatch):
    active_release(monkeypatch)
    service = Studio(tmp_path / "run-scope.sqlite")
    demo_identities.seed_demo(service, "lab")
    admission.seed_local_scopes(service, "lab")
    yield service
    service.close()


def _admit(studio, submitter, request_id, key):
    answer = admission.submit(studio, "lab", submitter, request_id, key, WORKFLOW)
    admission.process_pending(studio, "lab", admission.local_admitter(studio))
    status = admission.status(studio, "lab", submitter, answer["reference"])
    assert status["state"] == "admitted", status
    return status["run_id"]


def _scope(studio, subject, values):
    scope_grants.change(studio, "lab", "release-owner", pack.TYPE_ID, subject, values)


def _refusal(call):
    with pytest.raises(Denied) as error:
        call()
    return (error.value.code, error.value.message, error.value.status)


def _history_ids(studio, subject, **kwargs):
    return [run["id"] for run in admission.run_history(studio, "lab", subject, **kwargs)]


@pytest.fixture
def two_divisions(studio):
    """One run in the fixture division and one outside it, sent by a requester given both."""
    mercury = _admit(studio, "requester", MERCURY, "m1")
    _scope(studio, "requester", ["*"])
    neptune = _admit(studio, "requester", NEPTUNE, "n1")
    return mercury, neptune


def test_every_local_fixture_reader_starts_with_the_fixture_scope(studio):
    for subject in READERS:
        values = scope_grants.values_for(studio, "lab", subject, pack.TYPE_ID)
        assert values is not None and "SYN-MERCURY" in values, subject


def test_in_scope_readers_get_the_outline_and_no_content(studio, two_divisions):
    mercury, _neptune = two_divisions
    for subject in READERS:
        view = admission.run_view(studio, "lab", subject, mercury)
        assert view["id"] == mercury and not CONTENT_KEYS & set(view), subject
        assert mercury in _history_ids(studio, subject), subject


def test_a_run_outside_the_scope_answers_as_one_that_does_not_exist(studio, two_divisions):
    _mercury, neptune = two_divisions
    missing = _refusal(lambda: admission.run_view(studio, "lab", "reviewer", "pr2-missing"))
    assert missing == ("unavailable", "This item is not available in your workspace.", 404)
    for subject in ("reviewer", "analyst", "release-owner", "developer", "rule-owner"):
        assert _refusal(lambda s=subject: admission.run_view(studio, "lab", s, neptune)) == missing
        assert neptune not in _history_ids(studio, subject), subject
    # The requester was given every division, so sees both.
    assert neptune in _history_ids(studio, "requester")
    assert admission.run_view(studio, "lab", "requester", neptune)["id"] == neptune


def test_a_removed_scope_hides_the_run_and_a_new_grant_shows_it_again(studio, two_divisions):
    mercury, _neptune = two_divisions
    assert admission.run_view(studio, "lab", "analyst", mercury)["id"] == mercury
    _scope(studio, "analyst", [])
    refused = _refusal(lambda: admission.run_view(studio, "lab", "analyst", mercury))
    assert refused[0] == "unavailable" and refused[2] == 404
    assert _history_ids(studio, "analyst") == []
    # The local seed keeps an explicit removal: it does not grant the scope back.
    admission.seed_local_scopes(studio, "lab")
    assert _history_ids(studio, "analyst") == []
    _scope(studio, "analyst", ["SYN-MERCURY"])
    assert mercury in _history_ids(studio, "analyst")


def test_nothing_is_expired_on_behalf_of_a_reader_outside_the_scope(studio, two_divisions):
    _mercury, neptune = two_divisions
    late = datetime.fromisoformat(studio.clock()) + timedelta(days=30)
    studio.clock = lambda: late.isoformat()
    assert studio.get(admission.RUNS, neptune, "lab")["status"] == "in_review"
    _refusal(lambda: admission.run_view(studio, "lab", "reviewer", neptune))
    admission.run_history(studio, "lab", "reviewer")
    assert studio.get(admission.RUNS, neptune, "lab")["status"] == "in_review"
    # A reader in scope still sees, and so closes, the expired review, as before.
    assert admission.run_view(studio, "lab", "requester", neptune)["status"] == "expired"
    assert studio.get(admission.RUNS, neptune, "lab")["status"] == "expired"


def test_the_history_keeps_its_order_and_limit_for_the_runs_in_scope(studio, two_divisions):
    mercury, neptune = two_divisions
    template = studio.get(admission.RUNS, mercury, "lab")
    other = studio.get(admission.RUNS, neptune, "lab")
    made = []
    for index in range(55):
        run_id = f"pr2-scope-mercury-{index:02d}"
        studio.put(admission.RUNS, run_id, "lab", {**template, "id": run_id})
        made.append(run_id)
    for index in range(60):
        run_id = f"pr2-scope-neptune-{index:02d}"
        studio.put(admission.RUNS, run_id, "lab", {**other, "id": run_id})
    shown = _history_ids(studio, "reviewer")
    # Fifty runs, all in scope, newest first, although sixty newer ones are out of scope.
    assert len(shown) == 50
    assert shown == list(reversed(made))[:50]
    assert _history_ids(studio, "reviewer", limit=3) == list(reversed(made))[:3]
    everything = _history_ids(studio, "requester")
    assert len(everything) == 50 and everything[0] == "pr2-scope-neptune-59"


def test_a_run_record_without_a_division_is_shown_to_nobody(studio, two_divisions):
    mercury, _neptune = two_divisions
    damaged = {
        k: v for k, v in studio.get(admission.RUNS, mercury, "lab").items() if k != "division"
    }
    studio.put(admission.RUNS, "pr2-scope-undivided", "lab", damaged)
    for subject in ("requester", "reviewer"):
        refused = _refusal(
            lambda s=subject: admission.run_view(studio, "lab", s, "pr2-scope-undivided")
        )
        assert refused[0] == "unavailable"
        assert "pr2-scope-undivided" not in _history_ids(studio, subject)


def test_header_sign_in_keeps_the_one_fixed_division_for_everyone(studio, two_divisions):
    mercury, neptune = two_divisions
    studio.pricing_v2_header_mode = True
    # Even a reader whose local grant was removed holds the fixed division in header mode.
    _scope(studio, "analyst", [])
    for subject in READERS:
        assert admission.run_view(studio, "lab", subject, mercury)["id"] == mercury
        ids = _history_ids(studio, subject)
        assert mercury in ids and neptune not in ids, subject
        refused = _refusal(lambda s=subject: admission.run_view(studio, "lab", s, neptune))
        assert refused[0] == "unavailable"


def test_a_person_without_read_is_refused_before_scope_is_considered(studio, two_divisions):
    mercury, _neptune = two_divisions
    studio.put("principal", "nobody-synthetic", "lab", {"enabled": True, "permissions": []})
    for call in (
        lambda: admission.run_view(studio, "lab", "nobody-synthetic", mercury),
        lambda: admission.run_history(studio, "lab", "nobody-synthetic"),
    ):
        assert _refusal(call)[0] == "permission_denied"
