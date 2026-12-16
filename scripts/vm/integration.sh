#!/usr/bin/env bash
# Run from the checkout root. The kit and local Make target share this selection.
set -euo pipefail
umask 077
py=.venv/bin/python
mkdir -p .demo-tmp
"$py" -m pytest -q -rs --tb=short --junitxml=.demo-tmp/vm-checks.xml deploy/tests \
  studio_tests/test_mock_source_image.py studio_tests/test_platform_wiring.py studio_tests/test_hosted_pricing_composition.py \
  studio_tests/test_pricing_review_catalog.py studio_tests/test_pricing_operation_upgrade.py \
  studio_tests/test_historical_pricing_readback.py studio_tests/test_invoice_journey.py
"$py" - <<'PY'
from xml.etree import ElementTree
cases=ElementTree.parse(".demo-tmp/vm-checks.xml").findall(".//testcase")
if len(cases) != 745 or any(c.find("skipped") is not None for c in cases):
    raise SystemExit("Incomplete integration test run")
PY
"$py" scripts/pricing_v2_cases.py
