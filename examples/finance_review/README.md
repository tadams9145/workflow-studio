# Synthetic ACR Finance Review

Import `workflow.bundle.json` into Workflow Studio to open the ACR Finance Review draft. Inspect or edit the three fixture operations, their bindings, the review policy, and the publication mapping. An author explicitly approves the catalog operations and publishes the draft. Consumer code generation uses the published release contract.

The workflow looks up an explicitly confirmed ACR ID, revision, and agreement, reads the fictional agreement facts, and proposes a versioned recommendation. An independent reviewer supplies a reason and approves or rejects the exact proposed fields. Approval publishes those fields for a local COE handoff. Approving a `return` recommendation records a request for changes. Rejecting the assessment ends the run without a result.

These fictional cases demonstrate the review mechanics. Springboard and SAP are disconnected, and the recommendation has no Finance policy authority.

| ACR | Revision | Agreement | Outcome |
| --- | ---: | --- | --- |
| `ACR-4101` | 3 | `AGR-7101` | Proposes `continue` |
| `ACR-4102` | 2 | `AGR-7102` | Proposes `return` |
| `ACR-4103` | 4 | `AGR-7103` | Blocks at ACR lookup with `stale_source` |
| `ACR-4104` | 1 | `AGR-7104` | Blocks at agreement lookup with `fixture_unavailable` |

An unknown ACR or a mismatched revision or agreement blocks with `fixture_unavailable`. The source timestamp is fictional business data. Review expiry and evidence age use the runtime clock.

From the repository root, use an environment with the local Workflow Studio SDK and runtime installed.

```sh
python -m examples.finance_review.build_bundle /tmp/finance-review.bundle.json
workflow-studio validate /tmp/finance-review.bundle.json
python -m pytest -q tests/test_finance_workflow.py
```

The bundle generator requires a new output path. The offline tests exercise the bundled scenarios plus exact publication, rejection, reviewer independence, and stale or expired review evidence. For host automation, `catalog.install(author_client)` imports, approves, and publishes in a fresh synthetic Studio workspace using public SDK calls.
