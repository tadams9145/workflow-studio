# Synthetic invoice discrepancy review

This proof uses ten fictional, single-line USD invoices. Each has a purchase
order and either a goods receipt or a confirmed absence. The three operations
only read [synthetic fixtures](../../packages/workflow-studio-server/src/workflow_studio_server/invoice/fixtures.py).
The reviewer can approve the recorded comparison or return it. Studio makes no
payment, purchase order change, accounting entry or external call.

## What the reviewer sees

Enter only an invoice ID. The invoice supplies the department and order ID. The
order and receipt reads use that order ID. The [rule](../../packages/workflow-studio-server/src/workflow_studio_server/invoice/rule.py)
checks for a missing receipt first, then a quantity above either document, then a
unit price outside the inclusive five-cent tolerance in either direction. Zero
price difference with no earlier finding counts as an exact match. A smaller
billed quantity is allowed. These are illustrative choices for this proof.

| Invoice | Difference or exception | Finding | Example decision |
| --- | --- | --- | --- |
| INV-100 | Same prices and quantities | `exact_match` | Approve |
| INV-101, INV-102 | +5 and −5 cents per unit | `within_tolerance` | Approve |
| INV-103, INV-104 | +6 and −6 cents per unit | `price_variance` | Return |
| INV-105 | 11 billed, 10 ordered, 11 received | `excess_quantity` | Return |
| INV-106 | 10 billed, 10 ordered, 9 received | `excess_quantity` | Return |
| INV-107 | Confirmed missing receipt and +20 cents | `missing_receipt` | Return |
| INV-108 | Same prices and quantities in LAB | `exact_match` | Approve |
| INV-109 | +4 cents per unit | `within_tolerance` | Approve |

The recommendation is `standard_review` for exact and within-tolerance cases and
`return_to_preparer` for the other findings. Every route stops for an independent
person. Approval saves the twelve reviewed fields, including the document IDs,
department, quantities, unit prices, receipt presence, finding and route. A return
has no saved result. A confirmed absence has `receipt_present=false`,
`receipt_id="MISSING"` and zero units. A failed read cannot supply that evidence.

## Scope and duplicate submissions

The local demo grants OPS to the requester, reviewer and developer. Only INV-108
belongs to LAB. As a release owner, open **Access** and choose **Synthetic invoice
discrepancy review** under **Scope grants**. In a local demo, enter the role ID
in **Object ID**. Leave **All values** clear and enter `LAB`, or `OPS, LAB` to
keep both departments. **Grant scope** replaces the named person's current
department list. Use **Change** to edit an existing grant. Removing a grant
leaves an explicit empty grant, which survives demo startup. Access labels a
stored department **unavailable** when no offered version includes it. That
department grants no access. You can still remove the grant.

A grant for another type gives no invoice access. Scope and role rights
are both required. Missing invoices and inaccessible invoices give the same 404.
The synthetic fixtures themselves are shipped in the SDK starter. Use fictional
examples only. Department checks protect workspace requests, decisions and
results. The fixtures contain no source employee identity for a separate raiser
check.

One workspace can admit an invoice ID once for this type across all workflows
and releases. Studio inserts a claim with the new run in one transaction. An
exact retry by the same caller reopens that run. A new key for the same caller
conflicts, and a different caller cannot learn the original run ID. The claim
survives restart and return. There is no correction or resubmission cycle in this
proof. Use a fresh synthetic workspace for another rehearsal.

The [pack](../../packages/workflow-studio-server/src/workflow_studio_server/packs/invoice_discrepancy.py)
uses the existing [graph executor](../../packages/workflow-studio-server/src/workflow_studio_server/graph.py).
Keep the business claim separate from graph checkpoint replay. See the official
LangGraph [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api.md)
and [checkpointers](https://docs.langchain.com/oss/python/langgraph/checkpointers.md).

## Reproduce the local checks

From the repository root use the matching Python development environment with
the checkout's SDK, server, synthetic package and repository root on the import
path. Use a new starter destination. The command refuses an existing directory.

```sh
python -m workflow_studio_server.pack_conformance invoice-discrepancy --version 1 \
  --starter .demo-tmp/invoice-starter
python -m workflow_studio_sdk.cli test .demo-tmp/invoice-starter/workflow.bundle.json
python -m pytest -q studio_tests/test_invoice_discrepancy.py studio_tests/test_invoice_journey.py
```

The starter checks `expected_packet_fields` in `review-cases.json` for both
decisions. For example, returning INV-107 must still show `missing_receipt`
in the packet. Only approvals have saved result expectations in `expected_fields`.
A return must save no result.

For initial SDK packaging use
`packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/invoice-discrepancy`
as the new starter destination. The SDK discovers that directory. Run
`python scripts/gate_support.py generated` and
`python scripts/build_certified_types.py --check` after regeneration. This
pack reserves no workflow ID, so the reserved-type list stays unchanged.
Rebuild the TypeScript client from source before packaging.

The [API tests](../../studio_tests/test_invoice_journey.py) use disposable local
stores and synthetic signers. The analyst sends Builder's create request and the
developer uses Python's `create_from_type`, then saves a separate definition
with new block IDs and matching bindings and edges. Both run and confirm the
examples, publish and receive separate releases. Their canonical definitions,
operation content, rules and type pins agree. Their workflow IDs differ, so the release comparison refuses substituting
one for the other. The generated Python module submits and observes through the
in-process API. Both languages check approval, a return without fields and a
malformed quantity.

To run the [TypeScript consumer](../../studio_tests/invoice_consumer.ts) with
Node 24 and the repository's installed TypeScript compiler, start with a fresh
`.demo-tmp/invoice-client` directory name. The script creates it. The injected
transport accepts only the recorded synthetic GET requests.

```sh
python studio_tests/test_invoice_journey.py
project="$PWD/.demo-tmp/invoice-client"
client="$project/node_modules/@workflow-studio/client"
tsc="$PWD/studio-ui/node_modules/.bin/tsc"
mkdir -p "$client"
cp packages/workflow-studio-client/package.json "$client/"
"$tsc" -p packages/workflow-studio-client --outDir "$client/dist"
cp studio_tests/invoice_consumer.ts "$project/"
(
  cd "$project"
  "$tsc" --strict --skipLibCheck --resolveJsonModule --module NodeNext \
    --target ES2022 invoice_consumer.ts
  node invoice_consumer.js
)
```

This checks the Builder API and offline TypeScript observation. Browser
interaction, installed worker processes, hosted storage, application identities,
real signers and live source integrations require separate evidence.

## Shared changes for this proof

The kit adds `type_policy.py` and `pack_conformance.py`. The first integration
at `0e466602` changed **16 existing source and test files**. The Access screen
and its coverage added **six more existing files** to this count. These counts
exclude new modules, new tests, documentation and generated files.

| Files | Purpose |
| --- | --- |
| `type_packs.py`, `scope_grants.py`, `packs/pricing.py`, `packs/pricing_review_v2.py` | Register declarations and preserve the existing Finance and source-based scope rules. Version 3 inherits version 2's declaration. |
| `runtime.py`, `api.py`, `reviews.py`, `versions.py`, `server.py` | Apply scope on submission and reads, protect execution and review, and seed local demo grants. |
| `type_case_runner.py` | Evaluate partial expectations consistently with starter generation. |
| SDK `certified_types.py`, TypeScript `types.ts` and `release-contract.ts` | Read the optional policy digest while preserving legacy pins. |
| `scripts/gate_support.py`, `studio_tests/test_gate_support.py`, `studio_tests/test_gate_round2.py` | Derive the rehearsal and generated starter inventories from offered packs. |
| `access-view.ts`, `AccessView.tsx`, `test_scope_grants.py`, `access-keyboard.browser.mjs`, `access-token.browser.mjs`, `uncertified-authoring.browser.mjs` | List grantable types, select departments and exercise the shared form. |

The business policy lives entirely in the new pack and fixture modules. Builder
and both client generators have no invoice-specific condition. The release
owner's `GET /api/access/scope-types` catalog combines the declared values across
versions of each offered type. The generic rehearsal includes types whose
default version leaves the workflow ID to the author. For those types, the
starter check discovers both generated files when the default pack declares a
record policy (`policy.record`).
