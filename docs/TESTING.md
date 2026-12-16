# Verify a clean checkout

Run from the repository root after the [build](../README.md). Use synthetic inputs and a private working directory. These commands need no cloud account.

```bash
.venv/bin/python -m pipelines.scripts.platform_plan --target sandbox
.venv/bin/python -m pipelines.scripts.platform_plan --target vm
.venv/bin/python -m pytest -q -rs --tb=short deploy/tests \
  studio_tests/test_mock_source_image.py studio_tests/test_platform_wiring.py \
  studio_tests/test_hosted_pricing_composition.py studio_tests/test_pricing_review_catalog.py \
  studio_tests/test_pricing_operation_upgrade.py studio_tests/test_historical_pricing_readback.py \
  studio_tests/test_invoice_journey.py
.venv/bin/python scripts/pricing_v2_cases.py
.venv/bin/python scripts/check_doc_links.py
```

Expect 745 passing checks with no skips, both pricing paths at 43/43 and no broken document links. Investigate differences before using the results.

Set `STUDIO_BROWSER_EXECUTABLE` to the absolute path of a native Chrome or Chromium executable in the Linux environment. Run `.venv/bin/python scripts/vm/keyboard.py`. Require the headless journey and port closure. If a browser is unavailable, record the check as pending. With standalone Bicep CLI 0.49.2 available, run the template check below before infrastructure work.

```bash
.venv/bin/python scripts/vm/check_templates.py
```

Expect 23 clean compilations and matching parameters for both targets. For wider coverage use `.venv/bin/python -m pytest -q` and `node --test studio-ui/tests/*.test.mjs`. The [release gate](reference/running-the-gate.md) separately needs trusted history, archived upgrade inputs, build tools and browser dependencies. A shallow clone alone cannot supply that evidence.

## Acceptance

Follow the [demo](DEMO.md) with separate role profiles. Verify an approval produces one result and a return produces none. Record the commit, tool versions, test totals, any missing prerequisites and closed listeners. Leave reports outside Git.

For an authorized tenant exercise, independently verify named-user sign-in, role separation, access refusal, private network paths, signed images, job replay, an approved and returned request, telemetry delivery, audit reconciliation, restore and rollback. Record untested items explicitly. The local suite cannot establish company access or production approval.
