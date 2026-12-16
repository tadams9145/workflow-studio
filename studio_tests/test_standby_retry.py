"""Lane 7B2: the Python client waits and repeats a write a standby refused."""

import pytest
from workflow_studio_sdk import Client, StudioRequestError
from workflow_studio_sdk import client as client_module

from studio_tests.test_sdk05_python import Response


class Standby:
    """Refuses ``refusals`` times as a standby would, then answers as the writer."""

    def __init__(self, refusals, answer):
        self.refusals, self.answer, self.calls = refusals, answer, []

    def request(self, method, path, **kwargs):
        if path == "/api/session":
            return Response(200, {"csrf": "local-test"})
        self.calls.append((method, path, kwargs.get("json")))
        if len(self.calls) <= self.refusals:
            return Response(
                503,
                {"code": "not_writer", "message": "standby", "retry_after_seconds": 1},
            )
        return self.answer

    def close(self):
        pass


def test_a_refused_write_is_repeated_until_the_writer_takes_it(monkeypatch):
    waits = []
    monkeypatch.setattr(client_module, "_standby_sleep", waits.append)
    transport = Standby(3, Response(200, {"id": "op-1", "status": "draft"}))
    client = Client(transport)
    with pytest.raises(StudioRequestError):
        # The answer's shape is not a publish response; what matters is what was sent.
        client.publish("synthetic-workflow", 1)
    assert waits == [1, 1, 1]
    assert len(transport.calls) == 4 and len(set(map(str, transport.calls))) == 1


def test_the_client_gives_up_after_its_limit(monkeypatch):
    waits = []
    monkeypatch.setattr(client_module, "_standby_sleep", waits.append)
    transport = Standby(1000, Response(200, {}))
    with pytest.raises(StudioRequestError) as refused:
        Client(transport).publish("synthetic-workflow", 1)
    assert refused.value.code == "not_writer" and refused.value.outcome == "rejected"
    assert len(transport.calls) == client_module._STANDBY_ATTEMPTS
