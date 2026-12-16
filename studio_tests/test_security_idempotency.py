"""ST-18: workspace/caller keys cannot disclose another member's run."""

import pytest
from workflow_studio_server.contracts import Denied
from workflow_studio_server.runtime import Studio

from studio_tests.security_fixtures import publish_active


def test_st18_second_caller_cannot_reuse_first_callers_key(tmp_path):
    s = Studio(tmp_path / "keys.sqlite")
    try:
        rel = publish_active(s, "lab", "service-brief", 1)
        args = ("lab", rel["id"], {"case_id": "CASE-1042"}, "shared-key")
        first = s.submit(*args, actor="author")
        with pytest.raises(Denied) as error:
            s.submit(*args, actor="supervisor")
        assert error.value.code == "idempotency_conflict"
        assert s.submit(*args, actor="author")["id"] == first["id"]
        second = s.submit("lab", rel["id"], args[2], "other-key", actor="supervisor")
        assert second["id"] != first["id"]
        assert len(s.items("request", "lab")) == 2
    finally:
        s.close()
