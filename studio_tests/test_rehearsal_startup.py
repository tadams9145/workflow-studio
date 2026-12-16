"""The rehearsal starts once the roles it signs in as are offered, however many others there are."""

from workflow_studio_server.demo_identities import PERMISSIONS

from scripts import pricing_demo_rehearsal as rehearsal

NEEDED = ("developer", "analyst", "release-owner", "requester", "reviewer")


def _line(role: str) -> str:
    return f"Synthetic {role} access code (this process only): synthetic-code-for-{role}\n"


def test_the_rehearsal_waits_for_its_five_roles_and_accepts_every_role_the_studio_offers():
    assert set(NEEDED) <= set(PERMISSIONS)
    startup = rehearsal.FixtureStartup()
    for role in PERMISSIONS:
        startup.write(_line(role))
    assert startup.ready.is_set()
    assert set(startup.codes) == set(PERMISSIONS)


def test_the_rehearsal_does_not_start_while_one_of_its_roles_is_missing():
    startup = rehearsal.FixtureStartup()
    for role in (*NEEDED[:-1], "rule-owner"):
        startup.write(_line(role))
    assert not startup.ready.is_set()
    startup.write(_line(NEEDED[-1]))
    assert startup.ready.is_set()
