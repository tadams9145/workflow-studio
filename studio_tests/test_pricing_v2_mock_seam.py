"""The synthetic source's seam for local test servers (lane 9B).

``real.mock_source`` loads lane 9A's mock only when first called, so a production server never
imports it. A local test server, such as the freshness journey's, may set its own subclass on
``real.SyntheticPricingSource`` first, and every source made afterwards must use it.
"""

from workflow_studio_server.mock_source import SyntheticPricingSource
from workflow_studio_server.pricing_v2 import real


def test_a_subclass_set_on_the_seam_answers_every_source_made_afterwards(monkeypatch):
    made = []

    class Marked(SyntheticPricingSource):
        def __init__(self, clock=None):
            made.append(clock)
            super().__init__(clock)

    monkeypatch.setattr(real, "SyntheticPricingSource", Marked)
    source = real.mock_source(clock=lambda: "2026-12-01T12:00:00+00:00")
    answer = source.read("approval-levels")
    assert answer.observation.synthetic and len(made) == 1


def test_without_a_subclass_the_mock_is_loaded_each_time_and_never_kept(monkeypatch):
    monkeypatch.setattr(real, "SyntheticPricingSource", None)
    assert real.mock_source().read("approval-levels").observation.synthetic
    # Nothing is kept, so a Studio whose package is later gone has no mock left either.
    assert real.SyntheticPricingSource is None
