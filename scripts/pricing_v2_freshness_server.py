"""Run the normal loopback demo server with a file-controlled synthetic review clock."""

import argparse
import json
from pathlib import Path

from workflow_studio_server import freshness, server
from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import admission, real, scheduling
from workflow_studio_server.runtime import Studio


def observing_retries(marker: Path) -> type[admission.PricingAdmitter]:
    """Signal the clock drivers only after the first stale reread has committed."""

    class ObservedAdmitter(admission.PricingAdmitter):
        def refresh(self, team: str, run_id: str) -> None:
            super().refresh(team, run_id)
            key = f"refresh:{run_id}"
            with self.s.lock:
                job = self.s.get(scheduling.JOBS, key, team, required=False)
                if not (
                    job
                    and job.get("run_id") == run_id
                    and job.get("waiting") == "source"
                    and job.get("retries") == 1
                    and job["until"] is None
                    and self.s.get(scheduling.DUE, job["ticket"], team)["job"] == key
                ):
                    return
            retry = {"run_id": run_id, "not_before": job["not_before"]}
            pending = marker.with_suffix(".retry.next")
            pending.write_text(json.dumps(retry), encoding="utf-8")
            pending.replace(marker)

    return ObservedAdmitter


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("port", type=int)
    parser.add_argument("ui", type=Path)
    parser.add_argument("control", type=Path)
    args = parser.parse_args()
    fixture_source = real.mock_source

    def control():
        return json.loads(args.control.read_text(encoding="utf-8"))

    def time_for(field: str) -> str:
        return str(control()[field])

    class ClockSource(SyntheticPricingSource):
        def _data(self, name, query):
            data = super()._data(name, query)
            if name == "lines" and data:
                change = control().get("price_change")
                if change and query.get("request_id") == change["request_id"]:
                    data[0]["requested_price"] = change["price"]
            return data

    class ClockStudio(Studio):
        def __init__(self, *args, **kwargs):  # type: ignore[no-untyped-def]
            super().__init__(*args, **kwargs)
            self.review_policy = freshness.Policy(
                expires_after_seconds=600, evidence_max_age_seconds=60
            )
            # Extraction and summary consume the two calls on first review.
            # A changed price must still be checked without reusing the old draft.
            self.broker_client.limits["model_calls_per_run"] = 2

        def clock(self) -> str:
            return time_for("clock")

    def controlled_source(clock=None):  # type: ignore[no-untyped-def]
        return fixture_source(clock=lambda: time_for("source"))

    admission.PricingAdmitter = observing_retries(Path(f"{args.control}.retry"))
    server.Studio = ClockStudio
    real.SyntheticPricingSource = ClockSource
    real.mock_source = controlled_source
    server.run_server(args.port, args.ui, None, demo=True, review_fixtures=True)


if __name__ == "__main__":
    main()
