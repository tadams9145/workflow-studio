# Plan to address the Workflow Studio review findings

3 December 2026 · Approved by the owner on 3 December; decision D6 approved the same day · written against `main` at `c2a51e7` · status kept current in the paragraph below

**Status.** The owner approved decisions D1 to D6 on 3 December. Waves 0 and 1 are merged. In wave 2, lanes 2A (Python and TypeScript halves, and the refusal-code audit), 2B, 2C and 2E are reviewed and merged, with the demo seed and walk-through scripts. Lane 2D (screens for any type) was merged after its eleventh review, the first to come back clean: ten earlier reviews each found a way to submit a request twice, lose work or carry one person's work into another's session. By the owner's decisions the pricing request form stays as it is on `main` (5 December) and the page reloads whenever the fixture identity is switched (7 December). Three rules came out of those reviews and now hold on the typed screens: an identity switch does not begin while the person holds a request without an answer, an answer not yet seen, a case run in flight or unrun case edits; an accepted request stays on its form until the person starts a new one; and no answer is written into a case panel that has changed since the request began. The limits that remain are listed under this paragraph. Keeping an unknown pricing request across views is a follow-up outside wave 2. Wave 2 is complete. Lane 3A, started in parallel at the owner's request on 6 December, was merged on 7 December: supplier onboarding is a second certified type built from twelve added files with no existing file changed by the lane. That held only after four places that assumed one type were made general on `main`: demo seeding installs every offered type, the SDK offers every starter folder, seeding skips a type the seeded roles may not install, and one test file no longer assumes pricing ships the only rules. In several lanes the last round of fixes was checked by the lead and the gate and not read again by a second model. `main`, with wave 2 and lane 3A, was pushed after lane 2D merged. Lane 3B, the proof, was merged on 7 December and wave 3 is complete. Three reviews showed its rehearsal passing against deliberately broken screens; the owner then chose a narrow confirmation of a bounded fix list, then merge, then a push of `main`. The confirmation found two small faults and six report sentences that claimed too much; the lead fixed those without a further review. The rehearsal now passes 16 steps for supplier onboarding, and a committed breakage check requires it to fail at a named step for each of 35 deliberately broken screens. The full gate passed on `main` at `66b4c0d`; its numbers, and the limits of what the rehearsal proves, are in `docs/demo-build-report.md`. On the same day the owner approved decisions D7 and D8 and their lanes 5A and 5B (wave 5), which were written, reviewed and merged that day, and held two further proposals: keeping an unresolved pricing request across views (with the "Returned" wording and the requester's version label), and a version check on case runs. Both are to be decided again before the outside-user sessions in section 7. Lane 5B was clean at its second review. Lane 5A was not clean after two reviews, each of which found narrower cases built by writing damaged records into the store; its third round was checked by a narrow confirmation of a fixed list, which found one item partly done, and the lead fixed that item without a further review. The gate passed on `main` at `9b2badc` with both lanes: 3,579 Python tests, 1,151 client tests, 213 Studio JavaScript tests, 13 browser checks, both rehearsals and the walk-through. The breakage check was not rerun, because neither lane changes the screens or the rehearsal. Wave 5 is merged, and `main` was pushed with it on 8 December. On the same day the owner decided two of the questions wave 5 left open: the recovery flag stays where lane 5B put it, and the four scripts that hid or misreported a faulty type pack were to be fixed. That fix (lane 5C) was written by the lead, reviewed once by Sol, redesigned to answer the review's five findings, and checked by a narrow confirmation, which found one item partly done; the lead fixed that item without a further review. On its last commit, `c10c45a`, 3,746 Python tests passed with mypy and Ruff unchanged and no generator drift, and the type rehearsal passed its 16 steps; the browser checks, the pricing rehearsal, the walk-through and the breakage check were not rerun, because the lane changes four scripts and their tests and nothing those run. Lane 5C is merged, and `main` was pushed with it on 8 December. Wave 5's limits are listed under the typed screens' limits below.

**Known limits of the typed screens (lane 2D), recorded at merge.** None blocked the merge; each is a follow-up.

- A pricing request in flight is not checked before an identity switch, because the pricing form is unchanged.
- Everything the page holds is in memory: a browser reload forgets it, and after an identity switch a request already seen is forgotten and its form is fresh.
- A request whose retries are always refused, or an answer whose form can no longer be opened, keeps the switch blocked until the person reloads the page. The dialog says so, and does not say which workflow holds the work.
- A refused retry does not prove the first attempt was not recorded. The screens treat it that way. Since lane 5B both SDKs report a refused resend as unknown when the caller marks it as a recovery; an unmarked resend is still reported as rejected, and the server is unchanged.
- Case confirmation and "Submit for activation" in flight are not checked before a switch, and a lost answer to either is not read again.
- After a failed read of the cases, the panel shows only the error until the person leaves it and returns.
- A case run that the server finishes after the page's 15-second limit and after the page has read the cases again can still be overwritten by the next run.
- An acceptance that arrives while a case dropdown is open takes focus when the dropdown closes. A refused suspension can take focus from a request field. Both interrupt keyboard use and lose no data.
- After a lost case-run answer, an unedited field can show the value as typed beside results for the value as saved, until the panel is reopened.
- A second open tab keeps its old role label after a switch in the first, as on `main`. Changes made from another tab or by another person are not noticed until the next read.
- A choice value a type declares with surrounding spaces is trimmed by the form and then refused.

**Limits recorded for wave 5 (lanes 5A and 5B).** None blocked the merge.

- By the owner's decision of 7 December the Finance desk launcher, which is protected code, was left unchanged: when a type pack is faulty it opens the existing Studio database read-only during its preflight, and the operator then sees `studio.py: error: <pack message>` from the Studio it starts, followed by `launch.py: Studio exited with status 2.`, without the `type_pack_invalid` code. This was read from the code and not run.
- Three scripts that start a Studio for themselves still report a faulty pack as their own failure: the walk-through, the pricing rehearsal and the Finance desk build script end in a traceback that carries the pack's message, and each creates its own output folder before the check. The other four were fixed in lane 5C, below.
- When a version's stored evidence is damaged, nobody can be identified as its confirmer. Activation is then refused for everyone but its editors and first submitter with the evidence refusal (`integrity_failed`, or `pricing_evidence_unavailable` or `type_evidence_unavailable`); the editors and the first submitter are still told that another person must activate. Other reads of a damaged evidence record can still answer with a server error.
- A person who holds the activate right and only confirmed a version still sees the Activate control, and its refusal says "because you wrote or submitted it", which does not describe a confirmer.
- The SDK's `test` command recognises exactly the pack-fault error; a subclass of it would be reported as `rehearsal_failed`. Repairing a faulty pack on disk needs a restart.
- The recovery flag was also added to review decisions and to the Finance client's four writes, which is more than D8's "submit call". It is off unless a caller sets it. For those calls the READMEs tell the caller to act on the refusal's code and read the review or the case. The owner decided on 8 December to keep it as it is.
- An exported worker whose request is refused for a reason that never clears reports unknown on every replay and has no command to give up its key. The human-review consumer starters resend a kept key without the recovery flag. There is no call that looks up what happened to a key.
- The quickstarts advise retrying a run recovery later and do not say that a refusal such as an inactive version may never clear; their recovery paragraphs name SDK variables those quickstarts do not introduce.
- The last fix in each lane (one sentence in the activation route's description and the pack-fault messages in lane 5A) was made by the lead after the confirmation and has had no second reader.

**Limits recorded for lane 5C (a faulty type pack named by four scripts).** By the owner's instruction of 8 December, pilot acceptance, the approval demo, the recovery demo and the type rehearsal with its breakage check now end with the fault's own message under `type_pack_invalid` before they open a workspace or start anything. The first three run a pack check of their own as a child that is given no store key and writes one line to a report file; the type rehearsal checks in its own process. None of these blocked the merge.

- With sound packs the approval demo and the recovery demo still stop at a permissions refusal, because they call the API without signing in. That is as it was before the lane and is listed in `handoff/REPO-AND-ENV.md`; the lane only makes them name a faulty pack first.
- Pilot acceptance's whole command was not run to the new line. Its preflight does not pass in this checkout, before the lane or after it: two recorded screen fingerprints differ and the SDK archive it expects is absent. Its check, and the function that runs it, were run for real against four kinds of faulty pack and against sound packs. Its `--preflight-only` mode does not check the packs.
- The type rehearsal and the breakage check load the packs in their own foreground process, so anything a faulty pack prints reaches the terminal beside the fault.
- A pack fault's message can repeat text a pack supplies, such as a name or the text of a fault that a pack's own code raises, on every start path. A pack is shipped code. The three supervising scripts withhold the store key from their check and nothing else.
- A fault longer than 1,000 characters is cut, and a line break or control character in it is shown as a question mark, in the three supervising scripts only.
- The three supervising scripts carry identical copies of the check, because `scripts/` is not a package and their supervisors import no application code.
- `scripts/durable_browser_check.mjs` runs the recovery demo's child directly and makes no pack check of its own.
- Records under `provenance/` hold the hashes these scripts had when earlier evidence was made. Nothing compares them with the tree.
- The last fix, which refuses the hidden check mode when a request for help stands beside it, was made by the lead after the confirmation and has had no second reader.

The review this plan answers was delivered in the lead session and is not a file in this repository; section 9 lists each finding in one line and the lane that addresses it.

## 1. What "done" looks like

1. An analyst builds, rehearses and submits a second certified workflow type (a synthetic supplier onboarding review) in the Studio. A different person activates it. A requester and reviewer run it. A developer's code receives the approved result. All of it uses the same screens and server checks as the pricing review.
2. Adding that type took new files only. No shared module was edited to name it. This is the test of the platform claim.
3. The safety rules hold for every workflow an analyst can build: a person decides every case, AI text is never saved, and every rule and operation was approved by someone other than its author.
4. A release owner can stop a bad version, and reviewers and requesters can see when a request can no longer be decided.
5. The pricing demo still passes every existing check, unchanged.

## 2. Decisions needed before work starts

| # | Decision | Recommendation | Blocks |
|---|---|---|---|
| D1 | This work goes beyond the brief and needs changes the brief forbade (list below). Approve, or strike items. | Approve all six | Everything except lane 1A |
| D2 | How a workflow carries its type: (a) an optional, digest-pinned type inside the workflow definition, or (b) a server-side record keyed by workflow ID | (a). With (b) the SDK cannot apply type rules offline and the type does not travel with an exported bundle | Wave 2 |
| D3 | Where a new type's rules live | The Studio's existing rule editor, with a new second-person approval. Pricing rules stay in Python until Ecolab names a rule owner | Lanes 2E, 3A |
| D4 | Roles: add a sixth role, Rule owner, who writes rules; let Developer author uncertified workflows; limit Analyst to certified types | As stated. The operator adds the sixth app role to the sign-in registration before any hosted use | Lanes 1B, 2E |
| D5 | The proving workflow | Supplier onboarding, because working examples exist. The PRD's own second use case (the daily sales report question) is a different shape and needs Ecolab's input | Wave 3 |
| D6 | New, found while reviewing lane 1A. When a request arrives, the server checks that the version is active before it looks up whether that request key was already accepted. So a retry of an accepted request against a version that has since been suspended is refused, although its run exists. Change the order so the retry returns the saved run. This is protected code from the security commits | Approve. Until then the Python SDK must keep reporting this refusal as "outcome unknown", and the TypeScript client, which already reports it as rejected, is wrong in that one case. Lane 1B makes suspension reachable, so the two should land together | The inactive-version part of lane 1B |
| D7 | New, from the lead's and Astra's deliberation on 7 December. The server bars only people who edited the draft from activating a version; the person who submitted it is recorded and not checked. Separately, a faulty type pack makes every certified type unavailable, and the failure can surface as a database-key error or a plain "service unavailable" page | **Approved 7 December.** Refuse activation by anyone who edited the draft, the person who first submitted the version and, for a certified type, the person who confirmed its cases and summary, on every activation including after a restore. Do not isolate a faulty pack: check the shipped types at startup and refuse to start with a message naming the pack or the conflicting pair | Lane 5A |
| D8 | New, from the same deliberation. A refusal of a retry does not prove the first attempt was not recorded, yet the server's refusal is presented by both SDKs as "rejected". The server can never settle a retry refused for an expired session, so the rule belongs in the clients | **Approved 7 December.** A first submission that is refused, `release_inactive` included, is still reported as rejected (D6 stands). A submission the caller marks as a recovery of an uncertain send reports "outcome unknown" when refused. One optional flag on the existing submit call in the Python SDK, sync and async, and the TypeScript client. The server is not changed | Lane 5B |

**What D1 overrides.** The brief says to build nothing outside the seven demo steps, to add no fields to the workflow format, and to make two protected changes and no others. This plan needs:

1. An optional certified-type entry in the workflow definition, omitted when unset so no existing digest changes (Python and TypeScript).
2. The "AI text stays out of the saved result" rule and the "a model refusal still reaches the reviewer" behaviour moved from the pricing workflow ID to the type's policy. Untyped workflows and `finance-acr-business-v1` keep today's behaviour.
3. A reviewer's decision refused when the version is no longer active.
4. The release owner given the right to suspend and restore a version, with routes for both.
5. In a certified workflow, a rule version usable only after a second person approves it. Existing custom-logic examples and tests keep today's behaviour.
6. More than one scripted model operation allowed by the contract.

The original Finance workflow, its thirteen original test files (`tests/test_finance_*.py` and the two pricing-rule comparison tests), the Finance desk and the nine-step compiled review stay untouched. `handoff/`, `reference/` and `PRD.md` are not edited; section 8 lists the PRD statements that will need the owner's update.

## 3. Lanes

No two lanes in the same wave own the same file. Each lane is reviewed by a different model from the one that wrote it. Model choices follow who built the neighbouring code in the demo build; I have no measurement showing one is better at a given lane.

| Lane | Goal | Owns | Model · reviewer | Proved by |
|---|---|---|---|---|
| **0** Freeze | Record the baseline; write the shared interfaces as code with failing tests | New: SDK `certified_types.py`, `studio_lab/type_packs.py`, contract tests | Fable · Astra | Interfaces import; contract tests fail for the right reason |
| **1A** SDK and example fixes. **Done** | Supplier example entry point runs with the four demo roles; an invalid-workflow refusal is reported as rejected; an inactive-version refusal now names the problem but stays "outcome unknown" until D6 | `examples/supplier_approval/consumer.py`; SDK `errors.py`; `SUPPLIER_APPROVAL_HANDOFF.md` | Sol · Opus | T8, first half |
| **1B** Version control and deadlines | Suspend and restore; with D6, a retried request returns its saved run and the inactive-version refusal becomes "rejected" in the Python SDK; decision refused on an inactive version; version status in the list; "decide by" time and stale state on a review; audit read route; Analyst limited to certified types | `studio_lab/governance.py`, `api.py`, `api_models.py`, `reviews.py`, `runtime.py`, `demo_identities.py`, `entra.py`; SDK `client.py`, `async_client.py` | Opus · Sol | T5, T6 |
| **1C** Screens for wave 1 | Suspend control and status; deadline and stale state shown to reviewer and requester; export tab labelled local-only when hosted; in-app SDK examples include activation; "Blank workflow" hidden from analysts | `studio-ui/src/` (all) | Fable · Astra | T5, T6 in the browser |
| **2A** Type in the format | Certified-type entry and policy in the SDK contract; the SDK's own check applies type rules; second model operation; TypeScript parity | SDK `contracts.py`, `validation.py`, `release_contract.py`, `integration.py`; client `src/` | Fable · Astra | T3, T7 parity table; every checked-in bundle digest unchanged |
| **2B** Type registry and engine | Pricing becomes the first type pack; server checks, run behaviour and model adapter read the type's policy, not an ID | `studio_lab/type_packs.py`, new `packs/pricing.py`, `validation.py`, `pricing_validation.py`, `pricing_demo.py`, `runtime.py`, `reviews.py`, `model_adapter.py`, `developer.py`. `finance.py` is not edited | Opus · Sol | T3; all pricing tests unchanged |
| **2C** Cases, summary, gate | Example cases, plain-language summary, submission gate and activation evidence for any certified type | New `type_cases.py`, `type_summary.py`, `type_case_runner.py`; `pricing_cases.py`, `pricing_summary.py`, `pricing_case_runner.py`; `api.py`, `api_models.py`, `governance.py` | Sol · Fable | T2 through the API |
| **2D** Screens for any type | Canvas, cases, activation, requester and run-history screens driven by the type; type list in the new-workflow dialog | `studio-ui/src/` except rule-editor files | Opus · Sol | T2 in the browser; pricing browser tests unchanged |
| **2E** Rule approval | A rule version is approved by a second person; a certified workflow refuses an unapproved one | `studio_lab/custom_logic.py`, new `logic_approval_api.py`; SDK `logic_contract.py`, `logic_records.py`; rule-editor files in `studio-ui/src/` | Astra · Fable | T4 |
| **3A** Supplier onboarding type | The second type, as new files only: type pack, synthetic operations and rule, starter template, quickstart | New files under `studio_lab/packs/`, SDK `templates/`, `examples/`, `docs/` | Sol · Opus | T1, T2, T7 |
| **3B** Proof | Rehearsal script for any type; both rehearsals run and kept; reports updated | `scripts/`, `docs/` | Fable (lead) · Astra | T1 to T8; S1 to S7; D1 to D3; full gate |
| **5A** Independent activation and startup check | Per D7 | `studio_lab/governance.py`, `type_packs.py`, `server.py`, `hosted.py`, `api_audit.py`; new tests | Opus · Sol | A submitter and a confirmer are refused activation, first time and after a restore; a second person who only repeated a submission is not barred; a faulty pack stops startup with a message naming it; both rehearsals and the walk-through pass unchanged |
| **5B** Recovery reporting in the SDKs | Per D8 | SDK `client.py`, `async_client.py`, `errors.py`; client `src/`; a new shared fixture; SDK documentation | Sol · Opus | The same table of first sends and recovery sends gives the same outcomes in Python sync, Python async and TypeScript; a first send's outcomes are unchanged for every code in the refusal table |
| **5C** A faulty type pack named by four scripts. **Done** | By the owner's instruction of 8 December | `scripts/pilot_acceptance.py`, `approval_demo.py`, `recovery_demo.py`, `type_demo_rehearsal.py`; tests in `studio_tests/test_pack_startup_check.py` | Fable · Sol | With a faulty pack each script, and the breakage check, ends with the fault's own message under `type_pack_invalid` before it opens a workspace or starts anything; nothing else a child prints is repeated; with sound packs each script goes on as before |

## 4. Order and timing

- **Wave 0** (lead): baseline gate, your decisions, interface freeze. Waits on D1 and D2.
- **Wave 1** (1A, 1B, 1C together): small fixes and the version controls. 1A can start before any decision.
- **Wave 2** (2A to 2E): the type work, in three steps because the later lanes build on the format change. Waits on wave 0 and on wave 1 being merged, because 1B and 2B both edit `runtime.py` and `reviews.py`.
  1. The Python half of 2A (the format, the SDK check, carried definitions, the second model operation) and 2E. They share no file.
  2. When 2A's Python half is merged: 2B, the TypeScript half of 2A (client parity), and a separate small lane for the audit of refusal codes the two clients classify differently.
  3. When 2B reports: 2C, starting from 2B's branch, because a second type cannot be published or run on the server until 2B's changes exist. 2B's review runs alongside.
  4. When 2C reports and the TypeScript half is merged: 2D.

  Lane 2A was split by language so the server lanes do not wait on the TypeScript client. The owner, reviewer and files of each half are as in the table.
- **Wave 3** (3A, then 3B): the second type and the proof.
- **Wave 4** (people, not sessions): section 7.
- **Wave 5** (5A and 5B, in parallel; approved 7 December; 5C added by the owner's instruction of 8 December): independent activation with the startup check, recovery reporting in the SDKs, and a faulty type pack named by four scripts. The same must-fix bar is stated in each brief before work starts, and a lane that is not clean after three reviews comes back to the owner with what remains.

Critical path: D1 and D2 → lane 0 → 2A → 2B and 2C → 2D → 3A → 3B.

Timing is an estimate from one data point: the demo build's eighteen commits landed in under two hours of parallel sessions. This work is about half that size but includes a format change and protected code, which are slower. I expect six to nine hours of session time, so one to two working days including your approvals. Wave 2 is the least certain.

## 5. How lanes stay out of each other's way

- Each lane works in its own git worktree on a short-lived branch from `main`. The lead merges and resolves conflicts.
- One owner per hot file per wave: `runtime.py`, `api.py`, `reviews.py` and `App.tsx`. A lane that needs a line in someone else's file hands the lead a one-line change to apply at merge.
- Lanes never commit generated files. The lead regenerates the client `dist/`, API docs and example bundles after each merge.
- One shared virtual environment, read-only to lanes. New dependencies go through the lead.
- No background or detached processes. Servers run in the foreground on `127.0.0.1`, one port per lane (8787 lead, 8788 to 8792 lanes), and are stopped before a lane reports.
- The handoff's stop-and-ask rules apply to every lane. A lane that hits one reports to the lead, who brings it to you.
- Tests first: each lane writes its check, sees it fail, then makes it pass.

## 6. Verification

The lead runs the full gate on `main` after every merge: pytest, mypy, ruff with no new diagnostics, the UI build, the Studio JavaScript tests and the client tests. Baseline to reconfirm in wave 0: 1,506 passed and 2 skipped; 36 Studio and 68 client tests; ruff 17 lint and 7 format.

Standing rule: S1 to S7 and D1 to D3 pass unchanged after every merge, and `git diff` shows no change to the thirteen original Finance test files.

| Check | What it proves |
|---|---|
| T1 | Supplier onboarding was added with new files only: lane 3A's merge adds files and changes none |
| T2 | An analyst builds a separately named supplier workflow, rehearses an approval and a return before activation, and submits. The analyst has no way to activate; a different person activates that exact version in the Studio |
| T3 | For any certified type: AI text wired to the saved result is refused; a missing review is refused; a model refusal still reaches the reviewer. An analyst cannot save an uncertified workflow, in the browser or through the API |
| T4 | A rule's author cannot approve it. A certified workflow using an unapproved rule version is refused at submission |
| T5 | A release owner suspends an active version. A new request is refused cleanly. A reviewer is refused before deciding and told why. Past runs stay readable |
| T6 | A reviewer and a requester see the time by which a request must be decided. Once evidence is stale, the inbox says so and says what the requester must do |
| T7 | The SDK check and the server check return the same refusals for a table of invalid typed workflows. The supplier starter runs from a clean folder, and the exported worker receives the approved result once |
| T8 | The supplier example's entry point reaches approve, reject and stale outcomes, and `invalid_workflow` is reported as rejected (both done in lane 1A). After D6: a retry of an accepted request against a suspended version returns the saved run, and `release_inactive` is reported as rejected by both clients |

The lead runs the end-to-end rehearsal for both workflows and keeps the output. `docs/demo-build-report.md` and `docs/demo-simulated.md` are updated to say what is now true.

## 6a. Interface decisions frozen in wave 0

The code is in `eva_workflow_sdk/certified_types.py`, `studio_lab/type_packs.py`, `studio_lab/packs/pricing.py` and the shared second type in `studio_tests/sample_type.py`. These decisions are the part that code cannot say. Each wave 2 lane brief repeats the ones it needs.

1. **Which type governs a workflow.** Its pin (`Workflow.certified_type`, a `TypePin`), or a type that reserves its workflow ID. `certified_types.applicable` resolves it against a set of known definitions, which differs by entry point. Offline in the SDK: the definition carried with the workflow plus the SDK's built-in definitions (the same definition given twice counts once). In the Studio on save, import and publish: the types it offers now, so a carried definition must be one of them. For a frozen release, on read-back, admission, run and review: the definition the release carries; a type that reserves a workflow ID is always read from the current offer. An unknown, stale or mismatched pin is refused with `certified_type_unavailable`; it is never treated as uncertified.
2. **One validation entry point.** `eva_workflow_sdk.validation.validate(spec, catalog, *, types=(), approved_rules=None)` owns the combination of ordinary and type refusals. `studio_lab.validation.validate` becomes a thin call. The untyped check stays available as `validation.validate_graph`. Oracle: for the pricing review the new `validate` returns exactly what the server check returns today.
3. **Carried definitions.** Bundles and release material carry the full type definition when, and only when, the workflow is pinned, and its pin must match. Unpinned workflows, including the pricing review, carry nothing, so no existing digest changes.
4. **A pin cannot be dropped or swapped by an edit.** Once a workflow ID has a draft of a certified type, a later save or import under that ID must carry a pin of the same type ID; otherwise `certified_type_changed`. The pin itself must be the currently offered version of that type, so a draft follows its type forward when it is next saved.
5. **AI draft.** An AI draft operation returns exactly one text field, shown to the reviewer as the packet field `ai_summary`. In any certified workflow a refused, unavailable or malformed reply lets the run continue to review with no draft, and the receipt records why. Any operation on the `scripted-model` connection goes to the model adapter; the scripted adapter answers an operation it has no script for with that operation's own example response.
6. **Rule approval.** A record keyed by rule ID and version holds the digest, the approver and the time. The approver holds `approve_tool` and is not the rule's author. Writing a rule needs `author_rule`. A certified workflow whose rule block pins an unapproved version is refused with `rule_unapproved` at validation, submission, activation and admission. The SDK takes `approved_rules` as a mapping from (rule ID, version) to digest for one workspace: `None` means approval is not checked here (offline); an empty mapping means nothing is approved. A pack ships exactly the rule versions its accepted graphs pin.
7. **Example cases keep form values**, or a complete request when one was written as such (every existing pricing case is one, and none is reduced to a form). The server builds or re-stamps each request at rehearsal time. Generic routes: `GET /api/workflow-types`, `GET /api/workflow-types/{type}`, `GET` and `POST /api/workflows/{id}/cases` (`/test`, `/confirm`), `GET /api/releases/{id}/evidence`. Refusal codes use the type's prefix, so pricing keeps its present codes. The pricing routes stay as aliases with their present shapes.
8. **The gate is the same for every certified type:** no refusals, three passing cases with one approved and one returned, and a confirmed summary. Activation needs the stored evidence.
9. **Requests.** `POST /api/releases/{release}/requests` names the version that receives the request. The server builds the inputs once and stores them, with the release and a fingerprint of the form, under the caller and key before it does anything else. It then prepares the type's own domain, which must be safe to repeat, and submits. A retry resumes from the stored request and returns the same run; a different form or release under the same key is refused.
10. **Installing a pack.** One function registers and approves a pack's operations and rule versions with two different identities. The demo seeding and the disposable rehearsal both use it.
11. **Screens** show a block by its label and add "(draft)" when it is the AI draft.
12. **The shared second type** gets its own model operation and output name once more than one model operation is allowed, so a runtime that still dispatches on the pricing review's model operation is caught.
13. **Recorded pricing refusals.** `studio_tests/fixtures/pricing_refusals.json` holds what the server check answers today for every refused change. The server check must keep matching it, and the SDK check must come to match it.

## 7. Not scheduled: waits on people or on Ecolab

| Item | Waits on | Meanwhile |
|---|---|---|
| Hand check of the canvas step | A presenter | Scripted browser check stands |
| Image build, template compile, sandbox run, and the case rehearsal inside the container | The VM operator and the go-ahead | No Azure claim is made |
| Sessions with an analyst and a developer from outside the team | Named people | Ease of use stays "not measured" |
| How long a request may wait, and refreshing evidence on a waiting request | Ecolab: approver count and timing | Lanes 1B and 1C make the limit visible |
| Retiring versions and which version is "current"; whether an approved result of a suspended version may still be claimed by the calling application | Ecolab: must old callers keep working | Suspend and restore only; a result approved before suspension can still be claimed |
| Plug-in point for live record reads | Ecolab: sources and integration layer | Synthetic operations |
| Calling a deployed Studio from code | Ecolab: how non-person callers sign in | Export stays local and says so |
| Moving the pricing rules into the rule editor | Ecolab: who owns the guideline rules | Two fictional rules stay in Python |
| The daily sales report question as a workflow type | Ecolab: is it a review at all | Not designed |
| Durable hosted storage, TypeScript parity for the fresh-request helper | After the sandbox go-ahead | Stated limits stand |

Each row's "Waits on" column names the question to put to Ecolab.

## 8. Risks, cuts, and the PRD

**Most likely to cost time**

1. The format change ripples into digests, checked-in bundles and the TypeScript client. Guard: the entry is omitted when unset, and a test compares every checked-in bundle digest before and after.
2. Moving the safety rules from an ID to a policy breaks pricing. Guard: the pricing tests are the oracle and are not edited; the lead reads every protected diff.
3. `App.tsx` is 4,366 lines and five lanes want it. Guard: one owner per wave; other lanes deliver components and a mount point.

**What I would cut first**, in order: the audit read route; the second model operation (the supplier type would reuse the built-in summary or have no AI step); TypeScript client methods for suspend and restore (Python only, marked not done). I would not cut T1, T3 or T5.

**PRD statements that will need the owner's update:** the terms table entry "Workflow type: no single concept"; BLD-7 and BLD-8, which move from Release 1 to done for certified types; PUB-9, partly met by suspend; SDK-4, met by lane 2A; the users table, which gains a rule owner.

## 9. Where each finding goes

| Review finding or recommendation | Lane |
|---|---|
| 1. Governed journey exists for one workflow ID only | 0, 2A, 2B, 2C, 2D, 3A |
| 2. Nobody owns the rules | 2E, 3A; pricing rules wait on Ecolab |
| 3. Safety principles switched on by the pricing ID; "Blank workflow" beside it | 1B, 1C, 2A, 2B |
| 4. No one can stop a bad version | 1B, 1C |
| 5. A request not decided quickly dies | 1B, 1C for visibility; policy waits on Ecolab |
| Supplier example entry point crashes | 1A, done |
| SDK reports clean refusals as "unknown" | 1A for invalid workflows, done; 1B with D6 for inactive versions |
| The two clients classify about two dozen other refusal codes differently (listed in lane 1A's report) | 2A: audit each code's write order, then add a parity test |
| `scripts/pilot_http_sdk_check.py` still feeds the supplier example two access codes; it predates the sign-in rules, runs outside the gate and was not updated | Not scheduled; fix or retire when the pilot scripts are next used |
| Export tab not labelled local-only when hosted; in-app examples skip activation | 1C |
| Exactly one model operation allowed | 2A, 2B |
| SDK check and server check disagree on a pricing workflow | 2A |
| Audit rows written but never readable | 1B |
| Analyst cannot rehearse a non-pricing draft | 2C, 2D |
| Unverified: hand check, Azure, outside users | Section 7 |
