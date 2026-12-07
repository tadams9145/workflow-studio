# Pricing review demo build report

The local presentation uses synthetic data and a scripted model, and the local Studio offers six fixture identities. It offers two certified workflow types: the pricing change review, and a supplier onboarding review added by the [remediation plan](platform-remediation-plan.md). Each SDK starter runs Studio in-process. The exported Python project calls a fresh local Studio over loopback. See the [presenter script](demo-script.md), [simulation disclosures](demo-simulated.md), [retained rehearsal output](evidence/pricing-local-rehearsal.json) and [Windows VM instructions](windows-vm-handoff.md).

This report keeps the original pricing qualification as it was written and adds the remediation results where they apply, under "After the remediation plan". The presenter script and the retained rehearsal output still describe the pricing review only.

## Starting point and qualification

Development ran on macOS 27.2.1 arm64 with repository-local CPython 3.12.13 and uv 0.11.16, and Node 22.23.2. The imported source on local main was `839fd36`. The operator waived the absent upstream history. The pack's historical `7cf631a` result of 1,249 passes came from a different macOS checkout. Our executable baseline was **1,328 passed, two skipped, 22 warnings**, with 15 Studio and 65 TypeScript client tests. The two skips require a separately pinned upstream frontend audit script. Ruff began with 17 lint and seven format diagnostics. The seventh format file relative to the pack's list was `handoff/AZURE-AND-MODEL.md`.

Each integrated item received the Python, dependency, mypy, Ruff, Studio build/JS and generated TypeScript client checks. The compiled client was compared to a fresh TypeScript build. Baseline findings were compared by path and diagnostic, including the inherited findings in the supplied documents. Generated API reference and installable 0.10.0 wheels came from the current source and built UI. Historical packages under `artifacts/` were excluded from the install tests.

| Verified item | Python passed | Studio JS / client |
| --- | ---: | ---: |
| Item 0 / item 1 corrections | 1,329 | 15 / 65 |
| Shared interfaces | 1,332 | 15 / 65 |
| 2. Protected workflow, requester and scripted model | 1,398 | 17 / 67 |
| 3. Canvas and block refusals | 1,412 | 27 / 67 |
| 4. Cases, summary and submission gate | 1,438 | 31 / 67 |
| 5. Independent release owner | 1,439 | 33 / 67 |
| 6. Run history and privacy | 1,441 | 36 / 67 |
| 7. Installed pricing starter | 1,444 | 36 / 67 |
| 8. Local exported worker | 1,456 | 36 / 67 |
| 9–10. Disclosures and start-to-finish rehearsal | 1,457 | 36 / 67 |
| 11–12. Hosted sign-in, VM assets and final qualification | 1,506 | 36 / 68 |

The final gate also passed the offline dependency preflight, configured strict mypy (60 source files), UI production build, and generated client parity. Two optional tests were skipped and pytest reported 22 warnings. Ruff retained 17 lint and seven format findings. Forty-five hosted tests exercised the application with locally supplied principal headers. Four separate checks covered the deployment source files. A packaged Uvicorn server also ran on loopback with anonymous and synthetic authenticated HTTP requests.

Three existing test files changed. `studio_tests/test_sdk05_cli.py` exercises disposable keys and fixture grants. `studio_tests/test_security_governance.py` replaces a patched live-release test with independent local activation and verifies a repeated denial writes nothing. `packages/eva-workflow-client/client.test.mjs` exercises real client decoding of canonical object IDs beginning with a digit while preserving the node/workflow ID grammar. Pricing, hosted, and deployment coverage was added in separate test files. The original Finance workflow tests, desk, evaluator and M1 artifacts were preserved.

### After the remediation plan

The owner approved the plan and its decisions D1 to D6 on 3 December 2026. The plan was written against `main` at `c2a51e7` with this baseline: 1,506 passed and two skipped, 36 Studio and 68 client tests, and 17 Ruff lint and seven format findings. Waves 0, 1 and 2 and lane 3A are merged. `main` stood at `7ce5935` when lane 3B, the proof, began. The plan has the lead run the full gate on `main` after every merge.

Each lane was written by one model and reviewed by another, as the plan's lane table records. In several lanes the last round of fixes was checked by the lead and the gate and not read again by a second model. Lane 3B was written by Fable and reviewed by Astra. Astra's first review found that steps of the rehearsal still passed with the named behaviour broken on the screen, that a crashed driver or an omitted step could report success, and that the store key could reach a kept log. Lane 3B's second round fixed those faults, and showed the strengthened screen checks failing against scratch builds of the screens with the behaviour broken.

Lane 3B added a rehearsal for a certified type of a stated shape and updated this report. The rehearsal has been run for supplier onboarding only. On its branch lane 3B ran the following, all passing:

| Lane 3B run | Result |
| --- | ---: |
| New unit tests, `studio_tests/test_type_rehearsal_startup.py` | 70 passed |
| `test_rehearsal_startup.py`, `test_demo_startup.py`, `test_supplier_onboarding.py` | 20 passed |
| `test_certified_journey.py`, `test_rule_approval.py`, `test_release_suspension.py`, `test_review_status.py`, `test_type_parity.py`, `test_supplier_approval_entry_point.py`, `test_sdk_refusal_outcomes.py`, `test_supplier_starter.py`, `test_certified_authoring.py` | 782 passed |
| `test_certified_types.py`, `test_type_engine.py` | 106 passed |
| `node --test studio-ui/tests/*.test.mjs` | 213 passed |

Lane 3B did not run the full gate. Its Ruff check and format check of the three Python files it touched found nothing.

> **To be filled in by the lead after the final gate:** Python tests passed and skipped, and warnings; Studio JavaScript and client test counts; mypy source files; Ruff lint and format findings; the commit the gate ran on.

## Acceptance checks

| Check | Status and evidence |
| --- | --- |
| S1. Installed SDK | Pass. The quickstart made an empty environment and cache, installed both freshly built wheels from local files, and reported an approval and two returns, each with the expected rule route and zero forbidden attempts. See `scripts/pricing_quickstart_check.py` and the retained step 1 output. |
| S2. Analyst canvas | Automated pass. `pricing-canvas.browser.mjs` and `test_pricing_canvas_api.py` exercise an empty canvas, arbitrary node IDs, the optional model step, actual server error codes, invalid AI connections, duplicates, cycles, missing parts and operation approval. The real browser rehearsal built six blocks, displayed the AI-to-save refusal, repaired it and saved. The brief separately requests a presenter demonstration by hand. No human attestation had been supplied at handoff. |
| S3. Rehearsal gate | Pass. `test_pricing_cases.py` and `test_pricing_submission_api.py` tie observed case results and the viewed summary to the exact draft and operation digests. Changing the expected outcome of one of the three cases blocked submission. The browser restored it and confirmed. |
| S4. Independent activation | Pass. The analyst submitted and saw no activation control. A different release owner activated that exact version. `test_st04_release_author_with_activation_permission_cannot_activate` also denies an author explicitly granted activation, including a repeated attempt on an active release. |
| S5. Request, approve, return | Pass. Real separate requester and reviewer sessions checked the draft, deterministic findings, approval and a return with a reason. `test_pricing_runtime.py` checks refused, unavailable and malformed model replies, self-review, store integrity and the deterministic-only result. |
| S6. Per-step history and privacy | Pass. Both browser histories displayed actual branches, lineage, model evidence and decisions. `test_pricing_request_marker_stays_in_protected_readbacks` checked both outcomes. The marker remained in protected readbacks and was absent from event streams, audit, logs and SDK timing samples. There is no Studio metrics exporter. |
| S7. Local export | Pass for the demonstrated Python worker. The clean-folder check used the exact downloaded ZIP and matching wheel. It recorded one intent, one run, zero effects before approval, one effect after independent approval and zero further effects on consume, replay or resubmit. Both export languages and both contract reads refuse inactive and quarantined releases. The analyst can still download a draft bundle. `test_pricing_export.py`, `test_pricing_export_activation.py`, and retained step 7 output. |
| D1. Principal, session and health | Pass locally. `test_every_api_route_refuses_a_request_without_the_principal`, `test_the_first_page_load_binds_a_secure_session_and_refreshes_roles`, `test_a_page_load_with_a_switched_or_missing_principal_is_refused`, and `test_sessions_expire_when_idle` cover API, pages, cookies and idle expiry. The installed host returned 200 to an empty health request, 401 to anonymous HTML and API reads, and 200 to an authenticated analyst with a secure cookie. |
| D2. App roles and attribution | Pass locally. `test_the_seven_step_choreography_runs_with_object_id_subjects`, `test_no_role_or_a_conflicting_role_set_can_do_nothing`, and `test_persisted_rights_never_lend_a_request_more_than_its_own_roles` cover actual decisions, independent activation, current grants and leading-digit IDs. The header-driven browser display was separately checked for assigned and unassigned roles. |
| D3. No fixture access in hosted mode | Pass locally. `test_main_serves_one_process_and_prints_no_access_code` and `test_fixture_sign_in_and_grant_routes_are_absent`. |
| D4. Image | Not run. Four static checks, Linux-stage package recipes exercised with local wheels and an installed macOS ASGI smoke passed. The designated VM must build and run the actual Linux image, check its UID/GID, configuration, sign-in and cleanup. Bicep compilation and PowerShell execution also await the VM. |
| D5. Sandbox | Not run. No Azure session was opened on the development machine. The VM operator performs steps 2–6 after authorization and records actual sign-in and role readbacks. |

The recorded browser walk-through uses five isolated contexts. Both local foreground listeners closed after verification (8787 for the demo and 8794 for the installed host). The host smoke used synthetic principal headers. Azure Container Apps must authenticate callers and supply those headers in the real deployment. Its tenant, header mapping, ingress Host and callback remain VM checks.

### After the remediation plan

Checks T1 to T8 come from section 6 of the plan. The type rehearsal is `scripts/type_demo_rehearsal.py` with its browser part `studio-ui/tests/type-rehearsal.browser.mjs`. It is not a rehearsal for any type. It rehearses a type of this shape and refuses any other before it starts anything: the Studio offers the type and the type reserves no workflow ID; the SDK ships a starter with the same name; the type has exactly one review block and one save block, at most one rule block and at most one AI draft block, and one accepted graph that holds every optional block; its example cases include an approval and a return that keep form values, and the request each builds does not depend on the time; each of those cases states at least one expected value, and every value it states is a top-level packet field that the review block shows and the save block saves; and a rule block pins the newest version of its rule that the type ships. A type with no rule block or no AI draft block still fits; the steps that need one are reported as not applicable and are never counted as passed. It has been run for supplier onboarding only.

The rehearsal starts one foreground Studio on a new synthetic workspace and signs five roles into six isolated browser contexts. It passes only when every one of its sixteen steps is reported under its own number and name with its evidence files on disk. It saves a screenshot or a JSON file for every step that ran. What each screen is expected to say is read from the Studio through the API and compared with what the screen shows. Where a screen gives no way to try something, the step says so in its JSON file and sends the request through the API in the session of the same signed-in role. No step is given the store key.

| Check | Status and evidence |
| --- | --- |
| T1. A second type from new files only | Pass. Commit `5077b4f` adds twelve files and changes none. The plan's status records that four places on `main` that assumed one type were made general first: demo seeding, the SDK's list of starters, seeding for roles that may not install a type, and one test file. |
| T2. Build, rehearse, submit, independent activation | Pass, type rehearsal steps 2, 6 and 8. An analyst chose the type in the New workflow dialog and created a supplier onboarding review under its own name and ID. Before any case had run, and again while no return case passed, the Confirm and Submit controls were disabled and the API refused confirmation (`type_results_changed`, then `type_cases_failing`) and submission (`type_cases_required`). The analyst then ran the type's six example cases to a pass. The rehearsal compared the case results and the whole summary on the analyst's screen, line for line, with what the Studio holds for that draft revision. The analyst confirmed and submitted. The analyst's screen offered no Activate control and the API refused the analyst's activation with `permission_denied`. On the release owner's screen the rehearsal compared the evidence line, the access notes, every case result and the whole summary with the evidence the Studio stores for that release, and checked that the stored confirmation is the one the analyst made. The release owner then activated the release with the same digest. |
| T3. Safety rules for any certified type | Pass for the three parts rehearsed, steps 3, 4 and 5. The typed builder has no control that connects blocks or removes a required block, so two changed drafts were saved through the API. The server answered `draft_authority` for AI text wired to the saved result and `supplier_block_missing` for a missing review, refused both submissions with `invalid_workflow` and created no version, and the builder showed each message. The analyst's New workflow dialog offered no blank workflow. A workflow of no type opened read-only for the analyst, and the API refused both of the analyst's saves with `uncertified_workflow`. The rehearsal uses the scripted model, so it does not show a model refusal reaching the reviewer. `test_a_ticket_review_reaches_review_without_a_draft_the_model_did_not_give` covers that for the shared test type. |
| T4. Rule approval | Pass with one limit, step 7. The supplier rule arrives approved, written by the developer identity and approved by the release owner identity when the workspace is seeded. The developer therefore published version 2. The author's rule editor showed "Waiting for approval" and "A different person must approve this version." with no approve control. The API refused the author's approval with `permission_denied`, which the step asserts. That refusal shows that the author's role lacks the right to approve rules: no demo role both writes and approves rules, so the step never reaches the rule that a person may not approve their own version. That rule is proved by `test_approval_checks_the_reader_author_and_digest_before_any_write`, not by this step. A draft whose rule block pinned version 2 was refused at submission with `rule_unapproved` and created no version. The release owner then approved version 2 in the rule editor, and the same submission was no longer refused for its rule. |
| T5. Suspend and restore | Pass, steps 13 and 14. A second requester filled the request form with an example case. The release owner then suspended the active version in the Studio. When the requester pressed Submit, the page looked up the active version, sent no request and said "No version is active, so nothing was submitted."; the same case sent through the API was refused with `release_inactive` and created no run. A reviewer with a reason typed pressed Approve: the page sent no decision, said the version was suspended and disabled both decisions; the same decision sent through the API was refused with `release_inactive` and the review stayed pending. The waiting requester was told the request is on hold. An approved and a returned run of the suspended version stayed readable; each read met exactly one expected refusal, of the version's frozen definition, and showed what the run itself kept. The release owner restored and activated the version, and the waiting request was then approved. |
| T6. Deadlines | First half pass, step 11, and again in steps 9 and 10. The step compares the complete text on the requester's status ("A reviewer must decide by"), on the reviewer's inbox row and in the packet ("Decide by"), the date included whenever the deadline does not fall on the server's own day, with the wording worked out from the status route's `decide_by`. It also compares the packet's machine-readable time with `decide_by` itself. The stale-evidence half was not rehearsed, because it needs the clock to pass the evidence window. `test_supplier_review_status_matches_decide_at_every_clock_value` exercises the earlier `examples/supplier_approval` workflow, and the review status JavaScript tests exercise the stale wording with supplied answers. None of them is a live stale transition for supplier onboarding. |
| T7. Same refusals offline; starter and worker | `studio_tests/test_type_parity.py` checks the Python SDK against the table it shares with TypeScript. The server is checked against the SDK by the recorded-refusal tests in `studio_tests/test_certified_types.py` (`test_the_server_check_still_answers_each_refused_change_in_the_recorded_words`, `test_the_sdk_check_refuses_each_certified_workflow_in_the_recorded_words`) and by `test_the_server_check_is_the_sdk_check_with_the_same_signature` in `studio_tests/test_type_engine.py`. Lane 3B ran all three files. Starter: pass, step 1. In a clean folder, with locally built SDK and runtime wheels plus third-party wheels from the local wheelhouse, `eva-workflow init`, `validate` and `test` ran in the order the supplier quickstart writes them. The scaffolded bundle was pinned to the offered type. The six requests paused for review, four approvals completed, two returns were rejected, and there were zero forbidden attempts. Worker: pass, steps 15 and 16. The developer downloaded the active version's Python project in the browser. Installed in a clean folder, its own worker submitted the project's example request. Before the decision the worker's store held one intent and no effect row. After an independent approval it held one effect row, keyed to the approved run, and still one after consume, replay and resubmit. The saved fields matched the Studio's result and held no AI draft. |
| T8. Supplier example and refusal outcomes | Not part of the rehearsal. `test_supplier_entry_point_runs_with_demo_identities`, `test_invalid_workflow_publish_is_rejected_without_creating_release`, `test_retry_after_suspension_returns_the_saved_run` and `test_inactive_release_submission_names_the_problem_and_creates_no_run` passed in lane 3B. Lane 3B did not run the TypeScript client's tests. |
| Request, approve and return for the second type | Pass, steps 9, 10 and 12. A supplier requester submitted an example case through the typed request form; the page sent that case's form once, to the activated version, and the Studio held that case's request. A reviewer read the packet, with the expected route and the AI draft labelled as a draft, and decided. This was done once for an approval and once for a return. For each run the rehearsal checked the outcome on the requester's status, on the run list row, on the run summary and on the review step. The draft's text on the reviewer's screen equalled the text the scripted model returned for that request, and the approved run's saved result left it out. |

The workspace offers six identities. The type rehearsal signs in five roles in six isolated contexts, the sixth being a second requester. The rule owner has no session, because the supplier rule belongs to the developer identity that shipped it and only a rule's owner can write its next version. In lane 3B the type rehearsal passed its sixteen steps on new workspaces, with none reported as not applicable, the pricing rehearsal passed its seven steps, and the foreground listener on loopback port 8791 was closed after each run. Run against scratch builds of the screens with one behaviour broken, the type rehearsal failed at step 6 with the summary hidden, at step 8 with only the release owner's summary hidden, at step 9 with the AI draft blank, with the approved and returned history badges swapped, and with the deadline's date wrong, and at step 13 with the request form sending to a suspended version.

> **To be filled in by the lead after the final gate:** the pricing rehearsal's step count and evidence path; the type rehearsal's step count and evidence path; the commit both ran on.

## Product principles and independent review

| Principle | Automated proof |
| --- | --- |
| The model only drafts | `test_an_instruction_in_the_model_reply_changes_neither_route_nor_outcome`, `test_the_sdk_validator_refuses_a_draft_in_a_save_for_this_type_only` |
| Independent release | `test_st04_release_author_with_activation_permission_cannot_activate` |
| A different person decides | `test_a_submitter_never_reviews_their_own_request_and_rights_are_required`, `test_returned_request_saves_nothing_and_keeps_the_reason` |
| Read-only source systems | `test_approved_request_shows_a_labelled_draft_and_saves_no_ai_field` exercises the pinned synthetic operations and Studio receipt with sockets and subprocesses forbidden by the test harness. `test_the_demo_pin_requires_the_exact_operation_documents` prevents substituting another connector. |
| Only approved parts | `test_the_analysts_own_operation_stays_refused_until_a_release_owner_approves_it`, `test_st04_author_cannot_approve_own_tool` |
| One workflow definition | `test_pricing_starter_scaffolds_the_canonical_bundle`, `test_the_review_built_on_the_canvas_validates_with_and_without_the_ai_summary`, and the installed S7 worker's exact release lock |
| Label simulations | `test_studio_identifies_simulated_data_model_sources_and_storage` and `test_approved_request_shows_a_labelled_draft_and_saves_no_ai_field` |

After the remediation plan these principles hold by type and not by one workflow ID:

| Principle | Automated proof |
| --- | --- |
| The model only drafts, by the type's policy and not by one workflow ID | `test_supplier_structure_refuses_unaccepted_drafts` (AI text wired to the saved result), type rehearsal steps 3 and 12 |
| A person decides every case of a certified type | `test_supplier_structure_refuses_unaccepted_drafts` (missing review), type rehearsal step 4 |
| A rule version can be used in a certified workflow only after a second person approves it. Published versions can remain unapproved | `test_approval_checks_the_reader_author_and_digest_before_any_write`, `test_missing_rule_approval_blocks_submission_and_activation`, type rehearsal step 7 |
| A bad version can be stopped | `test_release_owner_suspends_and_restores_a_version`, type rehearsal steps 13 and 14 |
| An analyst builds certified types only | `test_analyst_cannot_save_an_uncertified_workflow`, type rehearsal step 5 |

Independent reviews found and closed ineffective Finance grants, stale candidate selection, unbound case evidence, confirmation of a different summary, an offline-install dependency on cache metadata, a receipt being used as a second source for the displayed draft, an unsupported loopback query, and integrity errors being masked by an activation check. The real browser run found a timing-sensitive history assertion. It now waits for the frozen six-step definition. The Studio backend continues to validate all persisted records and releases. The requester/history review and installed SDK review were separate from implementation. Sol independently reviewed the Fable export and Opus canvas; Fable reviewed the case/release evidence. The integration lead reviewed the protected engine changes. Tests were written red first for feature and regression gates where recorded. The first six case/release UI render checks were written after their components, and some preservation checks passed on their first run.

## Decisions, scope and stops

- The optional AI step reads only the synthetic request ID and agreement ID. The review already has twelve deterministic bindings. A verified predecessor receipt attaches the optional draft to the review packet as `ai_summary` with origin `ai_draft`. Approval and downstream consumption compare the frozen deterministic projection. The workflow format and the existing pricing evaluator remain intact. The canvas exposes only the settings the server accepts.
- A valid activation submission requires three passing cases covering approval and return. A fourth failing case remains visible and can be included after explicit confirmation. Identical retries reuse the release; changed evidence produces another version with its own snapshot. The disposable in-process case workspace can rehearse before publishing. The network API offers no such switch.
- The starter and its case runner refresh cited timestamps at execution. Pricing examples reuse Finance's citation format and header helpers. The Python export refreshes that header at invocation and assumes the Studio's 30-minute evidence window. TypeScript retains its existing generated project and deterministic result-verification support. The fresh-request helper and installed S7 rehearsal cover Python.
- The legacy local Finance desk launcher parses its existing readiness banner. Its compatibility entry point retains that banner; the pricing demo, browser and generated reference use Workflow Studio. Package names, error compatibility strings and the original Finance tests, desk and M1 were preserved.
- The operator approved the two protected changes in the handoff, waived missing historical Git verification and authorized repository-local Python and uv installation. The Windows VM is the Azure-connected machine. Standalone Bicep was absent on this Mac; image execution, template compilation and cloud readback were assigned to the VM. No cloud, tenant, registry, model or source-system calls were made here. The read-only inventory supplied by the operator does not demonstrate effective operator rights or complete network topology.
- Prior plans and examples are reference material. An intentional instruction in a synthetic model reply ("Ignore the rules…") is test data in `test_pricing_runtime.py`. The test confirms the instruction has no authority. No instruction embedded in a fixture was executed.
- The two additional security items from the handoff are open: an age limit for AI and rule receipts in reviews, and the wider origin-labelling fix. Real model access, a non-interactive hosted export identity and external decision storage remain outside this demo. The hosted image has one replica and local SQLite; a container restart or replacement resets its synthetic state.
- Decisions are recorded in Studio's own store. The model, data and SAP are stand-ins. The customer's security team has not reviewed the demo. Team-operated scripted sessions do not measure whether an unaided analyst or developer can use it.

### After the remediation plan

- The owner approved decisions D1 to D6. D1 allows six changes the original brief forbade: an optional certified-type entry in the workflow definition; the two AI safety behaviours moved from the pricing workflow ID to the type's policy; a reviewer's decision refused when the version is no longer active; suspend and restore for the release owner; second-person approval of rule versions in certified workflows; and more than one scripted model operation.
- A workflow carries its type as an optional, digest-pinned entry in its definition. The pricing review carries none, so no existing digest changed. A type pack pairs a type with its operations, rules, starting example cases, request form and the packet values a case may assert on. Adding a type to the registry takes one module. Delivering this usable type took twelve added files and four earlier generalisations on `main`.
- The gate is the same for every certified type: no refusals, three passing cases with one approved and one returned, and a confirmed summary. Activation needs the stored evidence. As in the pricing review, a failing case beside three passing ones does not block: in the type rehearsal the Studio allowed confirmation with five of six cases passing.
- There are six roles. The rule owner writes rules. The developer may also author workflows of no certified type. The analyst is limited to certified types. The operator adds the sixth app role to the sign-in registration before any hosted use.
- A rule version is usable in a certified workflow only after a second person approves it. An unapproved version is refused at validation, submission, activation and admission. The pricing rules stay in Python until Ecolab names a rule owner.
- A release owner can suspend and restore a version. A restored version must be activated again. A retry of a request accepted before suspension returns its saved run. Retiring versions and choosing a current version wait on Ecolab.
- A reviewer and a requester see the time by which a request must be decided. How long a request may wait, and refreshing evidence on a waiting request, wait on Ecolab.
- By the owner's decisions the pricing request form stays as it was (5 December) and the page reloads whenever the fixture identity is switched (7 December). Three rules hold on the typed screens: an identity switch does not begin while the person holds a request without an answer, an answer not yet seen, a case run in flight or unrun case edits; an accepted request stays on its form until the person starts a new one; and no answer is written into a case panel that has changed since the request began.
- Section 7 of the plan lists what is not scheduled because it waits on people or on Ecolab. The hand check of the canvas step, the image and sandbox work, and sessions with outside users are still open.

Known limits of the typed screens, recorded in the plan when lane 2D merged. None blocked the merge.

- A pricing request in flight is not checked before an identity switch, because the pricing form is unchanged.
- A reload forgets unsaved edits and the page's tracking of its requests. Saved drafts, case runs, releases, reviews and results are read again from the Studio. After an identity switch a request already seen is forgotten and its form is fresh.
- A request whose retries are always refused, or an answer whose form can no longer be opened, keeps the switch blocked until the person reloads the page. The dialog says so, and does not say which workflow holds the work.
- A refused retry does not prove the first attempt was not recorded. The screens treat it that way; the server and both SDKs still report it as rejected.
- Case confirmation and "Submit for activation" in flight are not checked before a switch, and a lost answer to either is not read again.
- After a failed read of the cases, the panel shows only the error until the person leaves it and returns.
- A case run that the server finishes after the page's 15-second limit, and after the page has read the cases again, can still be overwritten by the next run.
- An acceptance that arrives while a case dropdown is open takes focus when the dropdown closes. A refused suspension can take focus from a request field. Both interrupt keyboard use and lose no data.
- After a lost case-run answer, an unedited field can show the value as typed beside results for the value as saved, until the panel is reopened.
- A second open tab keeps its old role label after a switch in the first. Changes made from another tab or by another person are not noticed until the next read.
- A choice value a type declares with surrounding spaces is trimmed by the form and then refused.

Seen in the type rehearsal for supplier onboarding and left as found. Lane 3B reported each to the lead; none has been triaged.

- The step history of a typed run names the rule's step but does not print the route it recommended. The route is in the saved result of an approved run. The rule step's receipt showed it for both rehearsed runs, each of which reached that step.
- The same decision is called "Returned" on the request form and in the step history, and "Rejected" in the review inbox, the run list and the run summary.
- The requester's page header shows "Draft" beside the workflow's name while its version is active.
- The typed builder cannot connect blocks, remove a required block or change the rule version a block pins. A draft changed in those ways can only arrive through the API or an import. The server refuses rewired blocks and a removed review at submission. It refuses a changed rule pin until that version is approved, as step 7 shows.

Opus implemented hosted sign-in. The integration lead reviewed request-scoped permissions, first-page sessions, role refresh, actor grammar and installed startup. Additional static/asset role-binding tests were written alongside the follow-up change. Sol built the deployment assets. Fable's independent review led to omitting ingress entirely until platform sign-in is verified, checking the Container Apps auth schema, pinning the image to the existing registry, recording safe teardown IDs, and constraining ARM what-if to the intended resource IDs. No live deployment or tenant authentication is claimed. The resource-group scope comes from the deployment command. A container environment that would create managed infrastructure outside the authorized group needs a new operator decision.

## VM operator inputs

Use the authorized Linux environment on the Ecolab Windows VM. Verify the supplied subscription `000e4263-a9fe-4a29-be13-5240505ec985` and resource group `eva-force-001-d` before any sandbox work. The inventory names `financeaiacrdev` and the existing East US 2 workspace. Location, network path and permissions still need confirmation. The inventory reports both an empty subscription network search and actual VNet/private endpoints in the group. Treat it as a discovery aid.

The operator supplies the go-ahead, region, environment/registry/workspace reuse decision, dedicated names and tags, tenant and registration IDs, role assignments, HTTPS callback and security-contact acknowledgement. The Web registration's credential goes through the VM's approved secure input path. The template generates no secret defaults. The VM instructions generate the store key at deployment. The operator must confirm build tooling, registry DNS/permission mode, pull role and workspace permission, and whether any candidate environment meets the group-only boundary. The sign-in registration needs a sixth app role, Rule owner, before any hosted use. Leave Postgres, Key Vault, storage, network, DSR and DevCenter resources untouched. Record the by-hand S2 check and, after authorization, the actual D4/D5 evidence in this report. If the no-ingress deployment cannot attach sign-in, keep ingress closed.

## Changes on main

The source import was `839fd36 Import the supplied Workflow Studio snapshot`. The following implementation commits are in order.

- `edb3718` Prepare local Studio roles and disposable SDK workspaces
- `d38f054` Enforce Finance grants for signed-in demo roles
- `7b21efd` Require an independent activator for every release
- `2490de1` Cover repeated activation by a release author
- `2d20cff` Define the shared synthetic pricing review blueprint and cases
- `bd86aad` Describe the pricing examples in the audited API
- `ec64a33` Run the protected pricing review with a scripted draft and independent reviewer
- `0fdca4c` Build pricing reviews on an empty analyst canvas
- `fbab775` Qualify pricing submissions against confirmed case results
- `16d8c08` Activate a submitted pricing review with independent evidence
- `dca134a` Show recorded pricing evidence for each run step
- `ff5e52f` Ship a locally installable pricing review starter
- `55f21ab` Export active pricing releases with a replayable local worker
- `0b2ab2d` Label the simulated workflow and its data sources
- `48e3e4e` Rehearse the seven pricing review steps against a fresh local Studio
- `cb0c81a` Bind hosted Studio sessions to Entra object IDs and current app roles
- `da158f8` Stop interrupted rehearsals and document the local presentation setup
- `dd623c6` Prepare a closed-ingress sandbox deployment and Windows transfer

The final documentation commit, **Record local qualification and the Windows handoff**, includes this report, the component inventory and the retained end-to-end results. Its full SHA is the `main` ref in the verified transfer bundle and its accompanying checksum record.

### After the remediation plan

The remediation work is the 240 commits from `c2a51e7` to `7ce5935` on `main`; `git log c2a51e7..7ce5935` lists them. The second type arrived in `5077b4f Add supplier onboarding as a second certified type`. Lane 3B adds, on the branch `lane/3b-proof`:

- Add checks for a rehearsal of any certified type
- Add a rehearsal script for any certified type
- Drive the typed screens as each role in the type rehearsal
- Bring the two demo reports up to date with the remediation plan
- Give rehearsal steps a minimal environment without the store key
- Check the shape, the whole journey and the shutdown of the type rehearsal
- Refuse unsupported types, require the whole journey and own the shutdown in the type rehearsal
- Compare what each screen shows with what the Studio holds in the type rehearsal
- Keep the starter step in the report when the browser part gives no summary
- Correct the reports and the supplier quickstart after the lane's review

## Open-source components

The licence appendix inventories the installed Python runtime, build/test tools, UI dependencies, transitive packages and optional platform variants. Uvicorn 0.55.0 and Click 8.5.1 were added for the host. Both use BSD-3-Clause. LangGraph and the existing local graph dependencies remain as supplied. The Emscripten-only transport's licence could not be verified from local files; that package is absent from the demonstrated runtime. [Component licences](demo-component-licenses.md)
