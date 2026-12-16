# SDK guide for Workflow Studio

Use the Python SDK or the command line to create a certified workflow, rehearse its examples and submit a frozen release to a different person. The first exercise uses synthetic data on your own computer. It needs no cloud account.

**Status of this guide.** The local examples target SDK 1.0.0. The revised pricing and supplier exercises have been checked using installed wheels in an empty folder, with the Studio API running in process and no listener. **Nothing here was run against a real sign-in or a deployed Studio.** An independent developer trial from an empty machine is still pending.

## What you can do today, and what you cannot

| Task | Today |
|---|---|
| Create a starter project, check it offline, rehearse it | Yes |
| Run a local Studio and import a bundle into it as a draft | Yes |
| Create a workflow of a certified type from its accepted graph, write and run its cases, confirm and submit it, from the command line or Python | Yes, against a local Studio. See "From a type to a submission" |
| Activate, suspend and restore a version, from Python, the command line and TypeScript, with the right role | Yes |
| Submit a request, wait for it, read its evidence, decide a review, from Python | Yes |
| Read what happened to a request key, and give up a key that no run was accepted for | Yes, from Python, the command line and TypeScript |
| Move a workflow and its example cases between Studios as a bundle | Yes. The target Studio runs the cases itself |
| Sign in as yourself to a development Studio | Written and tested offline. **Not yet** run against a real sign-in |
| An error that names where a refusal is | Yes. A refused case file, and an offline `validate` or `pack` refusal, give a field path and, when it can be named, the block (`node_id`) |
| Call a Studio as an application, with a token from your identity library | The client, `Client.application(origin, token_provider)` and an exported project's `call.py`, and a Studio that checks the token, `entra-token` mode, are both written and tested offline with synthetic identities. **Not yet** run against a real sign-in registration or a deployed Studio |
| Install from the customer's private package feed | **Not yet.** Packages are local files today |

Writing a new certified type is not an SDK job. A type is added with a type pack by a developer who follows [the type kit](../type-kit/README.md), which says how to add, certify and rehearse one.

## Install

Start in an empty folder with Python 3.12, uv and a `vendor/` directory from one verified build. It should contain the matching SDK, server with UI, synthetic data and locked dependencies for your platform. The synthetic wheel supplies the local pricing source and belongs only in development.

```sh
uv venv --offline --python 3.12 .venv
uv pip install --offline --no-index --find-links vendor --python .venv/bin/python vendor/workflow_studio_sdk-1.0.0-*.whl vendor/workflow_studio_server-1.0.0-*.whl vendor/workflow_studio_synthetic-1.0.0-*.whl
source .venv/bin/activate
workflow-studio --version
workflow-studio doctor
```

Expect `1.0.0`, `"dev": "ready"` and `"local_pricing_source": "available"`. If a dependency or UI build is missing, follow `next_steps`. The offline doctor checks this Python environment. To check the roles and parts in a specific workspace, use the commands below.

## Run a local Studio

In the first terminal, start a new synthetic workspace.

```sh
workflow-studio dev --seeded --port 8788
```

This foreground process listens only on `127.0.0.1`. It installs the offered operations and shared rule versions using separate synthetic authors and a release owner. It leaves the example IDs free, ignores a starter in the current directory and refuses an explicit `--bundle`. The profile must be development with local sign-in and `STUDIO_DATABASE_URL` unset. These approvals exist only in the local workspace. Hosted development uses its own release owner.

Each synthetic role has its own access code for this process. Keep codes out of files, recordings and command arguments. Leave the process running until the exercise is complete. Ctrl-C stops it and removes the temporary workspace.

| Option | Meaning |
|---|---|
| `--port` | Required. Use a free loopback port from 1024 through 65535 |
| `--ui-directory` | Supply a compatible UI build if the runtime lacks one |
| `--database` | Keep a new local database. An existing file is refused and a persistent signing key is required |
| `--bundle` | Use plain `dev` to import this bundle as a draft |

## From a type to a submission

In a second Bash terminal, start in the same folder. Use the analyst code printed by the running Studio. The commands pipe it over standard input.

```sh
source .venv/bin/activate
STUDIO=(--origin http://127.0.0.1:8788 --access-code-stdin)
read -rs -p 'Analyst code: ' ANALYST_CODE
printf '\n'
printf '%s\n' "$ANALYST_CODE" | workflow-studio types "${STUDIO[@]}"
printf '%s\n' "$ANALYST_CODE" | workflow-studio doctor --type pricing-review --type-version 2 --workflow-id pricing-desk "${STUDIO[@]}"
printf '%s\n' "$ANALYST_CODE" | workflow-studio doctor --type supplier-onboarding --type-version 1 --workflow-id supplier-check "${STUDIO[@]}"
```

`types` lists each offered version, its pin and any reserved workflow ID. When `--type-version` is omitted the earliest offered version remains the default. For pricing that is v1, with a reserved ID. The type version, the workflow release number and the package version can all differ.

Read `live.type` from each doctor report. `offered` means Studio advertises the version. `installed` checks the pack's operations and shared rules at the expected rule digests. `approved` checks their approval status. `usable` also checks the selected identity's authoring rights, compatible parts and the proposed ID. Read each blocker's `role` and `action` before proceeding. A rule staged for a different imported draft does not qualify a new ID. These checks cover prerequisites for authoring. Cases, submission and activation have their own checks.

### Create and rehearse

Use two new IDs. Pricing v2 uses the scripted extraction step because one shipped case checks a price difference in an attachment. Leave summary off. Without extraction the `document-price-differs` case can fail. Stop on a mismatch and examine the evidence.

```sh
printf '%s\n' "$ANALYST_CODE" | workflow-studio create-from-type pricing-review pricing-desk "Pricing desk" --type-version 2 --optional extract "${STUDIO[@]}"
printf '%s\n' "$ANALYST_CODE" | workflow-studio create-from-type supplier-onboarding supplier-check "Supplier check" --type-version 1 "${STUDIO[@]}"
```

Both drafts start at revision 1. Run all the examples with the same identity. The saved panels contain the results and summaries you will confirm.

```sh
for ID in pricing-desk supplier-check
do
  printf '%s\n' "$ANALYST_CODE" | workflow-studio cases "$ID" 1 --definitions "${STUDIO[@]}" > "$ID-cases.json" || break
  printf '%s\n' "$ANALYST_CODE" | workflow-studio run-cases "$ID" 1 "$ID-cases.json" "${STUDIO[@]}" > "$ID-panel.json" || break
  python -m json.tool "$ID-panel.json"
done
```

Read `run.results`, comparing the expected and observed values for each case, including approvals and returns. Review the summary of reads, checks, reviewer decisions and saved fields. Expect six passing cases per draft and `can_confirm` true. At this point the reminder to read and confirm the summary is expected. If a result is missing, a case fails or the summary is wrong, stop and resolve it before confirming.

### Confirm the reviewed revision and submit

Run the next commands for one reviewed draft. Record the returned release `id` and `digest`. Repeat for the other draft by changing `ID` to `supplier-check`.

```sh
ID=pricing-desk
printf '%s\n' "$ANALYST_CODE" | workflow-studio confirm-cases "$ID" "$ID-panel.json" "${STUDIO[@]}"
```

Once the panel says `ready`, submit it.

```sh
printf '%s\n' "$ANALYST_CODE" | workflow-studio submit-for-activation "$ID" 1 "${STUDIO[@]}"
```

After both submissions, run `unset ANALYST_CODE`. Give the release IDs and digests to the independent release owner. Each release starts at version 1, including the one based on pricing type v2.

### Review as the release owner

In a separate Bash terminal, run these commands once for each release. Use the release owner's own code and the release ID beginning with `rel_`.

```sh
source .venv/bin/activate
STUDIO=(--origin http://127.0.0.1:8788 --access-code-stdin)
read -rs -p 'Release owner code: ' OWNER_CODE
printf '\n'
read -r -p 'Release ID: ' REL_ID
printf '%s\n' "$OWNER_CODE" | workflow-studio release-evidence "$REL_ID" "${STUDIO[@]}" | python -m json.tool
```

Compare the release digest with the handoff and examine the frozen cases, results and summary. Only if you accept this release, activate it. Activation replays its examples.

```sh
printf '%s\n' "$OWNER_CODE" | workflow-studio activate "$REL_ID" "${STUDIO[@]}"
unset OWNER_CODE
```

A requester and reviewer sign in separately for actual requests. Pricing v2 and v3 use source request IDs through the pricing admission route. Use the generic submission example later in this guide only for workflows that accept direct inputs.

### Using Python instead of the authoring commands

Use an unused ID in a seeded Studio. The terminal pauses for an explicit decision after displaying the checked panel. Keep release review and activation in the independent owner's session.

```python
from getpass import getpass
from workflow_studio_sdk import Client

workflow_id = "pricing-python"
with Client.loopback("http://127.0.0.1:8788") as studio:
    studio.sign_in_fixture(getpass("Analyst code: "), expected_subject="analyst")
    print([(item.id, item.version) for item in studio.types()])
    kind = studio.get_type("pricing-review", version=2)
    draft = studio.create_from_type(
        kind.id, workflow_id, "Pricing from Python", version=kind.version, optional=["extract"]
    )
    revision = draft["revision"]
    examples = studio.read_cases(workflow_id, revision).cases
    panel = studio.run_cases(workflow_id, revision, examples)
    print(panel.model_dump_json(indent=2))
    if panel.can_confirm and input("Confirm the results and summary? [yes/no] ") == "yes":
        confirmed = studio.confirm_cases(workflow_id, panel)
        if confirmed.ready and input("Submit this revision? [yes/no] ") == "yes":
            release = studio.submit_for_activation(workflow_id, revision)
            print(release["id"], release["digest"])
```

`AsyncClient` has the same `types`, `get_type` and `create_from_type` methods, including the keyword `version=`. Await each call. `read_release_evidence` lets a release owner inspect the frozen submission.

### Command reference

| Command | What it does |
|---|---|
| `create-from-type TYPE ID NAME` | Creates a draft from the type's accepted graph. Choose `--type-version NUMBER` and add `--optional ROLE` for each optional block you want. It prints the saved draft, at revision 1 |
| `cases ID REVISION` | Reads the draft's cases, their results and what still blocks submission. With `--definitions` it prints only the case definitions, which start as the type's own examples, ready to edit |
| `run-cases ID REVISION FILE` | Runs the case definitions in the file against that revision, on made-up data, and prints the panel with the results |
| `confirm-cases ID FILE` | Confirms the results and summary that you read, as saved by `cases`. It refuses if the cases were not run for this revision |
| `submit-for-activation ID REVISION` | Freezes the version and prints the release, whose `id` begins `rel_` |
| `release-evidence REL_ID` | Reads the case evidence of a submitted release. A release owner reads it before activating |
| `activate`, `quarantine`, `restore REL_ID` | Activate a version, suspend it, or return a suspended version to submitted. These need the release owner. If the analyst tries `activate`, the Studio answers `permission_denied` |

Use `workflow-studio quarantine REL_ID` to suspend a release, shown as **Suspend** in Studio. Use `workflow-studio restore REL_ID` to return it to submitted. An owner must then activate it again.

A case file with a bad value is refused with the place of the fault. A file whose second case has an `action` of `unsupported`, for example, gives exit code 2 and `{"code": "invalid_request", "field": "cases.1.action", ...}`, and nothing is saved.

**The request timeout.** Local authoring commands take `--timeout SECONDS`, from 0.01 to 300. In this group, `run-cases` waits 60 seconds by default and every other command waits 5. The live doctor uses a total budget of 5 seconds, adjustable from 0.01 to 30. On `workflow-studio login` the option goes before the `--`, the default for a case run is 60 seconds and for anything else 15, and it does not change how long the browser sign-in may take. If a case run's outcome is unknown, for example `"code": "transport_error"`, read the draft's cases with `cases` before you run them again. The same limit is available as `Client.loopback(origin, timeout=60)`.

### Take a workflow and its cases to another Studio

```sh
read -rs -p 'Source analyst code: ' SOURCE_CODE
printf '%s\n' "$SOURCE_CODE" | workflow-studio export-bundle supplier-check bundle.json --origin http://127.0.0.1:8788 --access-code-stdin
unset SOURCE_CODE
# Use a different seeded Studio on port 8789, where supplier-check is unused.
read -rs -p 'Target analyst code: ' TARGET_CODE
printf '%s\n' "$TARGET_CODE" | workflow-studio import-bundle bundle.json --origin http://127.0.0.1:8789 --access-code-stdin
unset TARGET_CODE
```

`export-bundle` writes the draft together with its case definitions: the bundle's content holds `cases`, `certified_type`, `operations`, `tests` and `workflow`. `import-bundle` brings it into a Studio as a draft. The cases travel and their results do not: the Studio you import into runs the cases itself, and the workflow is confirmed, submitted and activated again there. An imported result or approval is refused.

### Sign in as yourself to a development Studio

Use a development Studio configured for `entra-token` and a registered redirect. Start with type discovery. For a new draft, run `create-from-type` with the same options as above after the separator. Each command opens a fresh sign-in.

```sh
workflow-studio login --origin https://DEVELOPMENT_ORIGIN --authority AUTHORITY --client-id CLIENT_ID --scope SCOPE --redirect-port REDIRECT_PORT --timeout 60 -- types
```

`login` uses the authorization code flow with a proof key, through your system browser and a redirect to a port on `127.0.0.1`. It runs the command that follows `--` in that one session, and keeps the session only for that command. With nothing after `--` it signs in and prints `{"signed_in": true}`. From Python, use `Client.login(origin, PersonSignIn(authority, client_id, scope, redirect_port))`. The origin and authority must be HTTPS. The authority, client ID, scope and redirect port come from the customer's identity team, who register the redirect on the non-production registration only; this repository holds none of them. In test and production a person works through the screens, and a workflow arrives as a bundle that a person imports.

This is **Not yet** verified against a real sign-in. The offline tests use synthetic signed identities and the in-process Studio API. See "How a Studio checks who you are" below.

## Try a separate starter project

```sh
workflow-studio init supplier-onboarding --template supplier-onboarding
cd supplier-onboarding
```

`init` writes a starter into a new or empty folder and refuses anything else. The templates are `human-review`, `pricing-review` and `supplier-onboarding`. Each project holds a workflow bundle, `workflow.bundle.json`, and a suite of review cases, `review-cases.json`. The supplier and `human-review` projects also hold a README. The `human-review` project adds a Python consumer, a TypeScript consumer, a `package.json`, a second bundle with a branch, and `fault-cases.json`.

The bundle is one file with a format, a version, a digest and its content: the workflow, the operations it calls, and its tests. Do not edit the digest by hand. `workflow-studio pack CONTENT NEW_BUNDLE` takes a JSON object with the workflow, the operations and the tests, checks it, and writes a new bundle with its digest.

## Check it offline

```sh
workflow-studio validate workflow.bundle.json
workflow-studio test
```

`validate` reads the bundle and prints one line of JSON. For the supplier starter it reports `"valid": true`, `"executed": false`, two operations and six tests. It runs nothing.

`test` rehearses the bundle in a disposable Studio inside the process, with no listener. It sends each case's request, then exercises the reviewer's decision, and reports a line for each. For the supplier starter, four cases are approved and end `completed`, two are returned and end `rejected`, and the report ends with `"passed": true` and `"forbidden_attempts": 0`. A `forbidden_attempts` above zero means the rehearsal tried to reach the network or start a process, and the guard stopped it.

`workflow-studio doctor` reports whether the core, the runtime and the Studio screens are ready. If it says `"dev": "unavailable"` with the step `Pass --ui-directory with a compatible Studio UI build.`, `dev` cannot serve the screens until you build or pass them.

## Certified types

A **certified type** is a pattern of blocks that a workflow must fit: which blocks are required, which are optional, how they may be joined, which rules and operations they may use. A type ships as a type pack. Use `workflow-studio types` against your workspace to see the current list.

A workflow of a type carries a **pin** that names it: the type's ID, its version and its digest. Look at `workflow.certified_type` inside the bundle's content. A workflow with no pin is a workflow of no type. Only the developer role may save one. The production profile refuses to activate uncertified workflows.

The SDK checks a workflow's graph against the type it pins, offline, before anything reaches a Studio. The same graph is accepted from code as from the canvas. As an example, a supplier bundle that adds a second review block is refused by `workflow-studio pack` with:

```json
{"code": "invalid_document", "error_count": 1, "field": "workflow", "message": "Check the reported fields and block, then validate the workflow again.", "node_id": "review2", "valid": false}
```

It names the block, `review2`, and the part of the document the fault is in, here the whole `workflow`. A fault in a schema field reports its path instead, such as `tests.1.name`. When a document has more than one fault, `error_count` says how many and the location is the first one. A refusal from the server on the canvas names the block and the rule in words as well. A type refuses a model's output connected to a condition, a route, an approver, a read or a saved result; a second review or none; a loop; a required block missing; and a part that is not approved.

For a separate quote example, run `workflow-studio init quote --template human-review` in a clean location. Follow its README. Plain `workflow-studio dev --port 8788` imports the current starter bundle. Stop the previous Studio first or choose a different port.

## How a Studio checks who you are

A Studio checks who is calling in one of three ways, chosen by its `STUDIO_SIGN_IN_MODE` setting.

| Mode | Who uses it |
|---|---|
| `local` | Fixture access codes for the local exercises |
| `entra` | The hosted dev app and UAT app, for people in a browser. The platform signs a person in and the Studio reads the principal it passes on. [The tester guide](../reference/tester-guide.md) describes that sign-in. An SDK or an exported client cannot use it |
| `entra-token` | A Studio that checks a bearer token itself, on every API request: it is well formed, signed with RS256 by one of the tenant's published keys, from the tenant's issuer, for the API's audience, and within its validity period, allowing 60 seconds of clock difference. A person's token carries the API's delegated scope. An application's token is marked as issued to an application. An ID token is refused |

Local support and hosted validation are separate things. The tests for `entra-token` mode sign every token with a synthetic key served inside the test and use only synthetic identities, so no tenant, key set or sign-in service is reached. Whether a real registration, a real key set and a deployed Studio work together is the operator's hosted check, and it is **Not yet** done. Neither result stands in for the other. The hosted dev and UAT apps keep the `entra` mode and the browser sign-in that the tester guide describes, until that check is made.

## Call a Studio from Python

For the activated `supplier-check` release, use a separate requester session. Replace `rel_...` with the exact active supplier release ID.

```python
from getpass import getpass
from workflow_studio_sdk import Client, StudioRequestError

access_code = getpass("Synthetic requester code: ")
release_id = "rel_..."  # the active version's ID, shown on its page in Studio
inputs = {"supplier_id": "SUP-DEMO-01", "annual_spend": 1000}  # supplier-check
request_key = "supplier-review-0001"  # your own key, saved before you call

with Client.loopback("http://127.0.0.1:8788") as studio:
    studio.sign_in_fixture(access_code, expected_subject="requester")
    try:
        admitted = studio.submit_run(release_id, inputs, key=request_key)
    except StudioRequestError as error:
        print(error.code, error.outcome)
        raise
    run = studio.wait_for_run(admitted.id, timeout=30)
    print(run.id, run.status)
    if run.result:
        trace = studio.trace_evidence(run.id, run.result.receipt_id)
```

`submit_run` returns once Studio has durably accepted the request. `wait_for_run` waits up to its timeout for the run to reach review, completion, a block or a rejection. `trace_evidence` follows the verified receipts of the run. An `AsyncClient` offers the same calls with `await`.

In a separate session, a reviewer signs in with the reviewer code and uses `reviews()`, `get_review(review_id)` and `decide_review(review_id, request)`. A decision names the exact packet digest, a reason and an idempotency key, and the reviewer must be a different person from the one who submitted. Release tooling uses `activate(release_id)`, `quarantine(release_id)` to suspend and `restore(release_id)`, each with the right role.

**A refusal can be permanent.** When a submission loses its answer, send the same key again with the recovery flag. A refusal such as `release_inactive` may never clear, and the quickstarts say what to do then. To see where a key stands, use `get_request_status(key)`. It returns `{"state": "accepted", ...}` with the run's ID and status when Studio accepted the request, and `{"state": "unrecorded"}` when it holds nothing for that key. `give_up_request(key)` gives up a key that no run was accepted for and returns `{"state": "abandoned"}`. A key is scoped to the caller that sent it, so you cannot read or give up another caller's. From the command line, use `workflow-studio request-status KEY` and `workflow-studio give-up KEY`, with the same `--origin` and `--access-code-stdin`.

## Call a Studio from TypeScript

`@workflow-studio/client` is a dependency-free client for a Studio you can reach. It offers `submitRun`, `waitForRun`, `traceEvidence`, `signInFixture`, `reviews` and `decideReview`, a loopback transport, and a bound client generated for one published workflow. For recovery it has `getRequestStatus(key)` and `giveUpRequest(key)`, and for release tooling `activate`, `quarantine` and `restore`. See the package's README. It writes no workflows: writing a workflow from TypeScript is not in Release 1.

## Hand a workflow to an engineer

In Studio, open **API & SDK**, choose **Integrate this workflow**, select an activated version and a language, and choose **Download project**. The project holds typed inputs and outputs, the frozen definition as data, a lock to that version, a worker and its tests. It holds no runtime and no credential. `workflow-studio check-lock LOCK CONTRACT` verifies that a lock matches its exact release.

Run the tests in `BACKEND.md` before connecting to Studio. For a generic workflow, `example-result.json` shows synthetic result fields for each publish step. The tests check each shape and reject an undeclared field. For pricing types 2 and 3, the example shows the six fields Studio saves on approval. A return saves no approved result.

The original `finance-acr-demo-v1` demo offers a **local Python project**. Its `pricing_request.py` helper prepares and registers a fresh dossier. Static types and client code remain available in both languages. For application workers or a TypeScript worker, start from an active pricing type 2 or 3 release.

For supported application projects, follow `BACKEND.md` and use `call.py` or `call.mjs`. The application's identity library supplies a token for the Studio API over HTTPS. The identity team assigns the `WorkflowCaller` role. The application examples have been exercised locally with synthetic identities. Hosted operation still needs verification.

## The checks a workflow passes

Before a workflow of a certified type can run, three things must hold:

1. **Its graph fits the type.** The SDK checks it offline; the server checks it again on every save.
2. **Its example cases all pass.** There are at least three, at least one ends in an approval and one in a return, and every one passes. The screens hold you back until they do, and the server refuses a submission otherwise, with `Every example case must pass.`
3. **A second person activates it.** Never an editor, the first submitter or the person who confirmed its cases. Each of them is refused with the same words, `Another person must activate this release.`, and the refusal does not say which of those a person was.

The checks on the source tree itself are a separate matter, called the gate. It is everything that must pass before a change is merged, and [the page on running it](../reference/running-the-gate.md) says how.

## What this guide has not covered yet

| What | Where it is planned |
|---|---|
| Signing in as yourself, and an application calling a deployed Studio, run against a real sign-in registration | The operator's hosted check, when the identity team finishes the registration (SD-14) |
| Packages from the private feed, versioned 1.0.0 | Private feed administrator |

See [the analyst guide](analyst-guide.md) for the same journey on the screens.
