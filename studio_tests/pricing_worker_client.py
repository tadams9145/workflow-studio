"""Deterministic worker turns for synthetic API fixtures with the supervisor switched off.

Exercise the real HTTP boundary first. Only after the client receives the response
do we give the worker a bounded turn. Crash and concurrency tests use an ordinary
TestClient and start the actual supervisor independently.
"""

from fastapi.testclient import TestClient
from workflow_studio_server.pricing_v2 import admission, scheduling
from workflow_studio_server.pricing_v2.api import PREFIX


class PricingClient(TestClient):
    def __init__(self, app, studio, **options):
        super().__init__(app, **options)
        self.studio = studio

    def request(self, *args, **options):
        response = super().request(*args, **options)
        path = response.request.url.path
        submitted = path == f"{PREFIX}/requests" and response.status_code == 202
        stale = (
            path.startswith(f"{PREFIX}/runs/")
            and path.endswith("/packet")
            and response.status_code == 200
            and response.json()["freshness"]["state"] == "reading_again"
        )
        if submitted or stale:
            for team, key in scheduling.due(self.studio):
                admission.process_job(self.studio, team, key, self.studio.pricing_worker)
        return response
