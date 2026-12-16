# ACR Finance Review Desk

A realistic, synthetic consumer of a published Workflow Studio workflow. An analyst confirms an ACR revision and agreement, submits an assessment, and returns to the saved run. A separate COE reviewer approves or rejects the exact proposed packet with a reason. The analyst saves an approved packet as a repeat-safe local handoff. A `return` recommendation may be approved; rejecting the assessment publishes nothing.

All names, agreement facts and guideline decisions are fictional fixtures. This is not validated Finance policy. Springboard and SAP are **not connected**. A COE disposition is not final Springboard approval or an SAP posting. DSR, cloud connectors, enterprise identity and production hosting are outside this application.

## Run the packaged project outside this repository

The delivered `project/` directory contains local wheels, the installed dependency closure, compiled frontend assets, a fresh Studio seed database, the immutable release contract and generated Python/TypeScript clients. It needs Python 3.12 on the platform recorded in `project-manifest.json`. No npm build, registry access or repository imports are needed to run it.

Copy the entire project to a new directory. From that directory, prepare a fresh environment and workspace:

The signed seed includes its audit journal. The launcher must use the same external store key provider as the build. Configure it through your approved local environment before starting Studio. Never bundle the key or copy a database without its matching journal.

```sh
python3.12 bootstrap.py --environment .venv --workspace workspace
```

Inspect port ownership before starting anything (`lsof -nP -iTCP -sTCP:LISTEN`). The foreground launcher checks the selected ports, starts both owned children and waits for their readiness:

```sh
.venv/bin/python launch.py --workspace workspace --studio-port 8843 --desk-port 8844
```

Open the printed Studio and Finance Desk URLs. The Studio host prints process-scoped synthetic author/reviewer/observer codes. Enter the author's code in the Desk to assess a request; sign in separately with the reviewer code to decide, then return as author to save the local handoff. Credentials remain in memory. Ctrl-C stops both owned processes; verify their ports close. The launcher does not overwrite an existing workspace or initialize it from a seed. See `LAUNCHER.md` for lifecycle, timeout and troubleshooting details. The local host is a development adapter, not production hosting.


## Author the workflow in Studio

The seed includes the visually editable `finance-acr-review` workflow and three approved synthetic catalog operations. Open it in Studio to inspect every mapping, fixture, review policy and publication. Alternatively use **New workflow**, declare the typed inputs `acr_id` (string), `revision` (integer), `agreement_id` (string), and add lookup → agreement facts → guideline assessment → independent review → Save result. Map all eight assessment output fields identically into the review and Save result steps. Save, validate, test and explicitly publish. The supplied `workflow.bundle.json` is an importable starting point for another workspace; imported operations require explicit approval.

Studio's typed input editor supports deliberate schema/example changes and reports conflicts. Published releases remain immutable. Changing the draft cannot change an existing consumer's execution contract.

To adopt a new release, copy its exact release ID from Studio's integration workbench and generate into a new directory:

```sh
.venv/bin/python prepare.py --origin http://127.0.0.1:8843 --release rel_REPLACE_WITH_ACTUAL_ID --baseline-contract generated/release.contract.json --output adopted-release --acknowledge-behavior-change
```

Supply a current fixture code on standard input (the command reads one line without putting the code in its arguments). Breaking consumer schemas are always refused. Changed behavior requires explicit acknowledgement after review and rehearsal. Generation does not adopt a release.

Stop the launcher, then explicitly adopt into the **same** Desk database:

```sh
.venv/bin/python launch.py --workspace workspace --generated adopted-release --adopt-release --acknowledge-behavior-change
```

Existing assessments, pending reviews, event cursors and uncertain writes retain their original release and replay keys. New requests use the adopted release. Future restarts use `--generated adopted-release`; no repeat adoption flag is needed. Future upgrades must pass that active directory's `release.contract.json` as `--baseline-contract`. A process still configured for an older active release refuses new intents until restarted; original-key recovery remains available.

For a Desk 0.1.0 database, first start Desk 0.2.0 with its **original generated contract** to register historical bindings atomically, then stop and adopt. Opening an unmigrated legacy database directly with a different candidate is refused. Preserve the old project and database backups; a database migrated to 0.2.0 is not supported by the 0.1.0 application. No startup operation silently rebinds history.

`EVOLUTION.md` walks through the synthetic v1→v2 scenario. The packaged `evolve.py --origin http://127.0.0.1:8843 --register-only` command stages versioned operations for visual authoring; without `--register-only` it explicitly publishes the checked candidate using the public SDK. It reads a fixture code from standard input and never adopts into the Desk. New guideline operations use versioned IDs so v1 remains executable. Included v2/breaking bundles are inspection/fresh-workspace examples; updating an existing workflow uses explicit draft edits and publication. The `rehearsal/` packet provides facilitator steps and a blank feedback sheet; Finance approval and usability measurements remain unmeasured.

## Recovery and approval semantics

- Opening or refreshing saved work only reads; it never resubmits or invokes source operations.
- The app stores request intent before dispatch and the accepted run ID after acknowledgement. An uncertain acknowledgement retains the original payload and key. **Replay original request** is explicit and restricted to the original submitter.
- Decisions retain their own original key and exact packet digest/reason. Unknown decision acknowledgements require explicit recovery with the same request; they do not authorize a conflicting decision.
- Reassessment creates a new intent linked to its predecessor. It preserves history.
- An observation timeout or closing a view does not cancel execution.
- Stale sources, stale evidence, expired reviews, permission failures and mismatched packets block completion. Reviewer permissions and independent review are enforced by Studio.
- Saving a local handoff verifies the approved, completed, exact published packet, then atomically inserts one handoff per run. This local uniqueness rule is separate from submission idempotency; neither promises exactly-once external side effects.
- Event pulling is explicit, bounded and ordered. Durable event IDs deduplicate delivery; cursor and recorded events commit together. Cursor expiry requires explicit snapshot reconciliation. Operational traces are distinct from evidence receipts.

## Development

Source is included under `source/` in the delivered project. The backend depends on the packaged public SDK, FastAPI and HTTPX; it imports no Studio runtime internals. The generated module is checked against the immutable contract before loading. Browser assets are bundled from locally available React, Radix and Lucide dependencies. No remote fonts, CDN dependencies or automatic telemetry are used.

In the source repository, lead-owned scripts build new isolated Studio/Desk UI directories, `scripts/build_sdk.py` packages SDK/runtime artifacts, and `scripts/build_finance_desk.py` creates the independent project with source/build/package SHA-256 manifests. Existing artifacts and user databases are preserved.

## Expanded synthetic ACR business workspace (0.3)

Use the separately packaged business project and a new workspace. Its immutable
workflow is `finance-acr-business-v1`; the earlier `finance-acr-review` and Desk
history remain separate. Do not adopt the richer contract into a legacy database.

```sh
python3.12 bootstrap.py --environment .venv --workspace workspace
.venv/bin/python launch.py --workspace workspace --workspace-mode business --studio-port 8853 --desk-port 8854
```

Verify those ports are unused first. Keep the launcher in its foreground session;
Ctrl-C stops its children. No background service is installed. Fixture identity
codes are printed only in the process console. Do not store them in documents.

In the business Desk, explicitly load/edit a synthetic dossier, register its
source generation, then request an assessment. Refreshing source time is a source
change, never an automatic freshness repair. Inspect cited change lines and
calculated comparisons, switch to an independent eligible fixture reviewer, and
approve the exact route/return proposal or reject the assessment. Only a completed
approved eligible result can be claimed as a local disposition. A later material
source update retires its current eligibility while preserving the historical
record. Publication of another software release alone does not update source facts.

The bounded pipe-delimited document grammar and all DEMO policy/routing values
are fictional. The local downstream simulator records external-status examples;
it never calls Springboard or SAP. Draft write-back remains unresolved; final SAP
posting remains Springboard-owned. Finance acceptance and human usability require
separate measured rehearsals.
