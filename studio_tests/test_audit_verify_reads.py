"""The full audit verifies its anchor using the journal it has already read."""

from contextlib import closing

import pytest
from workflow_studio_server.runtime import Studio


@pytest.mark.parametrize("anchor_is_current", [True, False])
def test_full_verify_does_not_read_the_journal_again_for_its_anchor(
    tmp_path, monkeypatch, anchor_is_current
):
    team = "lab"
    with closing(Studio(tmp_path / "verify.sqlite")) as service:
        chain = service.audit_chain
        service.publish(team, "service-brief", 1)
        if anchor_is_current:
            chain.flush()
        tail = chain.tail(team)
        anchor = chain.anchors.head(service._store_id, team)
        assert (anchor["sequence"] == tail["sequence"]) == anchor_is_current
        reads = []
        entries = chain.entries

        def read(team, after=0, limit=-1):
            reads.append((after, limit))
            return entries(team, after, limit)

        monkeypatch.setattr(chain, "entries", read)
        assert chain.verify(team) == {"status": "ok", "sequence": tail["sequence"]}
        assert reads == [(0, -1)]
