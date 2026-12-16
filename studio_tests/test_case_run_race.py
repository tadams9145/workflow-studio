"""A late case run cannot replace results already saved for the same draft."""

from copy import deepcopy

import pytest
from workflow_studio_server import type_cases
from workflow_studio_server.contracts import Denied

from studio_tests.test_certified_journey import TEAM
from studio_tests.test_type_cases_api import WORKFLOW, create, panel
from studio_tests.test_type_cases_api import lab as lab
from studio_tests.test_type_cases_api import open_lab as open_lab


def test_late_cases_keep_the_already_saved_results(lab):
    create(lab)
    cases = panel(lab)["cases"]
    latest_cases = deepcopy(cases)
    latest_cases[0]["name"] = "latest-case"
    first = [type_cases.ExampleCase.model_validate(case) for case in cases]
    latest = [type_cases.ExampleCase.model_validate(case) for case in latest_cases]

    def finish_newer_run_first(spec, operations, examples, pack):
        type_cases.RECORDS.run_tests(
            lab.studio, TEAM, "analyst", WORKFLOW, 1, latest, type_cases.run_cases
        )
        return type_cases.run_cases(spec, operations, examples, pack)

    with pytest.raises(Denied, match="^type_results_changed$") as refused:
        type_cases.RECORDS.run_tests(
            lab.studio, TEAM, "analyst", WORKFLOW, 1, first, finish_newer_run_first
        )
    assert refused.value.status == 409
    current = panel(lab)
    assert current["cases"] == latest_cases
    assert current["run"]["results"][0]["name"] == "latest-case"
