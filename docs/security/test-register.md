# Security test register

This baseline preserves the dated test results and original traceability codes. A result applies only to the checks and revision in its run record. Record new tenant observations separately.

## How to read the table

| Column | Meaning |
|---|---|
| Test | Stable identifier for the scenario |
| Lane | The lane that builds what is not built yet, or that removes what the test is about. Empty for a test that is complete |
| Check | Associated acceptance criterion |
| Status | `built`: tests for all of it are in the gate today. `partial`: some are, and the lane named builds the rest. `planned`: nothing is built, and the lane named builds it. `ends-with-removal`: the code it concerns is removed by the lane named. `not-applicable`: the design excludes it, and the decision is named |
| Held by | The tests that exist, as `file::test`. A test whose lane has not merged is not listed |
| Procedure | A written procedure in `procedures.md` that proves the rest in a deployed environment, where one is needed |
| Result | `passed` and a date for a row whose cited tests were all run and passed; otherwise `not run` or `not applicable` |

A row's result is about the tests it cites and nothing more. For a `partial` row it does not say the test is finished.

## Register

| Test | Proves | Lane | Check | Status | Held by | Procedure | Result |
|---|---|---|---|---|---|---|---|
| ST-01 | Model facts cannot decide | 9B | PC-21 | partial | `studio_tests/test_pricing_runtime.py::test_an_instruction_in_the_model_reply_changes_neither_route_nor_outcome`; `studio_tests/test_pricing_runtime.py::test_no_usable_draft_still_reaches_review_and_records_why`; `studio_tests/test_model_operations.py::test_a_new_model_operation_s_draft_is_kept_from_facts_and_decisions_like_any_other`; `studio_tests/test_supplier_onboarding.py::test_supplier_structure_refuses_unaccepted_drafts` | - | passed 2026-12-11 |
| ST-02 | Origins are untrusted by default | 7I | PC-14 | partial | `studio_tests/test_security_origin.py::test_st02_validator_and_runtime_deny_untrusted_connections` | - | passed 2026-12-13 |
| ST-03 | Intent is saved before a call leaves | 7D | PC-10 | partial | `studio_tests/test_durable.py::test_restart_before_dispatch_recovers`; `studio_tests/test_durable.py::test_uncertain_nonrepeatable_operation_is_never_replayed` | - | passed 2026-12-13 |
| ST-04 | Separation of duties | 7C | PC-08 | partial | `studio_tests/test_security_governance.py::test_st04_author_cannot_approve_own_tool`; `studio_tests/test_security_governance.py::test_st04_even_dual_grant_cannot_self_approve`; `studio_tests/test_security_governance.py::test_st04_release_author_with_activation_permission_cannot_activate`; `studio_tests/test_independent_activation.py::test_the_person_who_submitted_a_certified_version_may_not_activate_it` | P-08 | passed 2026-12-11 |
| ST-05 | No implicit privileged session | 7C | PC-08 | partial | `studio_tests/test_security_session.py::test_st05_anonymous_has_no_permissions_and_cannot_mutate`; `studio_tests/test_security_session.py::test_st05_explicit_sign_in_rotates_and_invalidates_old_session`; `studio_tests/test_pricing_hosted.py::test_every_api_route_refuses_a_request_without_the_principal` | P-08 | passed 2026-12-11 |
| ST-06 | A decision message is only a pointer. There is no message: the decision and its requeue are one transaction | 7B1 | PC-07 | planned | - | - | not run |
| ST-07 | Source facts come only from producers. The code it concerns is removed | 9F | PC-25 | ends-with-removal | - | - | not run |
| ST-08 | Call arguments are bound to the run, the step and the input digest | 7D | PC-10 | planned | - | - | not run |
| ST-09 | Controls are traceable to the path that runs: one recording implementation, one writer | 7A, 7E | PC-06, PC-11 | planned | - | - | not run |
| ST-10 | No agent-to-agent or MCP route exists | 7H | PC-13 | planned | - | - | not run |
| ST-11 | The submitter is checked again on resume; from lane 7C the block list is checked as well | 7C | PC-08 | partial | `studio_tests/test_security_revocation.py::test_st11_admission_and_replay_recheck_current_grants`; `studio_tests/test_security_revocation.py::test_st11_all_versions_recheck_at_every_boundary`; `studio_tests/test_security_revocation.py::test_st11_review_resume_rechecks_requester` | P-08 | passed 2026-12-11 |
| ST-12 | Revocation survives a restore: lost restrictions are applied again, lost grants are listed | 7E | PC-11 | planned | - | P-07 | not run |
| ST-13 | Tampering is detected: rows today, deletion and rollback with the chain | 7E | PC-11 | partial | `studio_tests/test_security_mac.py::test_st13_unkeyed_rehash_cannot_forge_authority`; `studio_tests/test_security_mac.py::test_st13_key_external_and_rows_bound_to_identity`; `studio_tests/test_security_mac.py::test_st13_missing_key_fails_before_database_creation`; `studio_tests/test_security_mac.py::test_st13_legacy_unsigned_store_requires_reviewed_migration`; `studio_tests/test_security_mac.py::test_st13_port_review_rewritten_result_and_relabelled_origin` | P-07 | passed 2026-12-11 |
| ST-14 | A marker planted in a request does not appear in any log, trace or metric | 7F | PC-09 | planned | - | P-09 | not run |
| ST-15 | Model failure policy: a refusal, a time-out or a malformed answer reaches the reviewer without a draft | 7D, 7H | PC-10, PC-13 | partial | `studio_tests/test_pricing_runtime.py::test_no_usable_draft_still_reaches_review_and_records_why` | - | passed 2026-12-11 |
| ST-16 | Budget limits refuse before a model is called | 7G, 7D | PC-12 | planned | - | - | not run |
| ST-17 | Reviewer prose is grounded: a sentence tied to no finding is dropped | 9B | PC-21 | planned | - | - | not run |
| ST-18 | Request keys are scoped to the caller | - | PC-04 | built | `studio_tests/test_security_idempotency.py::test_st18_second_caller_cannot_reuse_first_callers_key` | - | passed 2026-12-11 |
| ST-19 | Freshness is the type's policy, not the author's | 7I, 9D | PC-14, PC-23 | partial | `studio_tests/test_security_freshness.py::test_st19_author_cannot_extend_trusted_window`; `studio_tests/test_security_freshness.py::test_st19_new_capture_does_not_refresh_old_source`; `studio_tests/test_security_freshness.py::test_st19_version_change_supersedes_packet` | - | passed 2026-12-11 |
| ST-20 | An observer cannot consume a handoff. The code it concerns is removed | 9F | PC-25 | ends-with-removal | - | - | not run |
| ST-21 | The analytics path. No trace and no copy of results goes to the analytics platform (DA-13) | - | - | not-applicable | - | - | not applicable |
| ST-22 | The network path to the model is the one the design names, and `studio` has none | 8A | PC-15, PC-19 | planned | - | P-02 | not run |
| ST-23 | The front door is the only entry to `studio` | 8A | PC-15, PC-19 | planned | - | P-01 | not run |
| ST-24 | Queue sender restriction. There is no queue (AR-05) | - | - | not-applicable | - | - | not applicable |
| ST-25 | Database grants: the application's role cannot change a table; only the migration role can | 8A | PC-15, PC-19 | planned | - | P-03 | not run |
| ST-26 | Workload identity and secrets: one identity per workload, no shared identity, no stored secret but the key ring | 8A | PC-15 | planned | - | P-04 | not run |
| ST-27 | Evidence store hardening. There is no evidence store (DA-03) | - | - | not-applicable | - | - | not applicable |
| ST-28 | Signed artifacts are verified before every deployment and after every copy | 8B | PC-16 | planned | - | P-06 | not run |
| ST-29 | Dependency confusion: packages come from the private feed and are pinned by hash | 8B | PC-16 | planned | - | - | not run |
| ST-30 | Secret scanning on every change. The script has it; the pipeline that runs it on every change waits for the customer's project | 6B | PC-02 | partial | `studio_tests/test_gate_script.py::test_the_secret_scan_keeps_every_rule_and_allows_only_named_shapes`; `studio_tests/test_gate_script.py::test_a_record_signing_key_in_ordinary_source_is_not_excused`; `studio_tests/test_gate_boundary.py::test_the_scan_keeps_only_rule_file_and_line` | - | passed 2026-12-11 |
| ST-31 | Vulnerable components are blocked: a high or critical finding with a fix stops the release | 8B | PC-16 | planned | - | - | not run |
| ST-32 | Tests run against the code under test, in a clean checkout. The script has it; the pipeline part waits for the customer's project | 6B | PC-02 | partial | `studio_tests/test_gate_script.py::test_the_gate_builds_what_it_needs_before_it_tests`; `studio_tests/test_gate_script.py::test_gate_scripts_are_strict_executable_and_portable` | - | passed 2026-12-11 |
| ST-33 | Engine pin and upgrade: a build resumes every kept set of checkpoints | 7B2, 8B | PC-07, PC-16 | planned | - | - | not run |
| ST-34 | Environments are kept apart: production shares nothing, and what is shared below production is the recorded list | 7H, 8A, 9A | PC-13, PC-15, PC-20 | planned | - | P-05 | not run |
| ST-35 | Extension isolation or removal. The extension runner is removed | 7A | PC-06 | ends-with-removal | - | - | not run |
| ST-36 | A validator fails closed: a faulty type pack stops the start and is named | - | PC-04 | built | `studio_tests/test_pack_startup_check.py::test_a_pack_module_without_a_pack_is_named`; `studio_tests/test_pack_startup_check.py::test_an_invalid_part_is_named`; `studio_tests/test_pack_startup_check.py::test_a_load_fault_carries_no_traceback_of_its_own` | - | passed 2026-12-11 |
| ST-37 to ST-43 | Agent server, agent-to-agent and MCP gates. Not applicable while PR-05 and AR-07 hold | - | - | not-applicable | - | - | not applicable |
| NEW-01 | A standby cannot write; a cut connection stops the writer; the previous build starts on the new schema | 7B2 | PC-07 | planned | - | - | not run |
| NEW-02 | A blocked caller is refused at once; every route declares a right; the content security policy is on every response | 7C | PC-08 | planned | - | P-08 | not run |
| NEW-03 | A case run uses no test identity and leaves only its result | 7J | PC-33 | planned | - | - | not run |
| NEW-04 | An operation that writes cannot be registered; the broker refuses a malformed input and a call past its limits | 7D | PC-10 | planned | - | - | not run |
| NEW-05 | An authority record without an audit record is found; a restore is reconciled; a row signed with an older key verifies | 7E | PC-11 | planned | - | P-07 | not run |
| NEW-06 | An answer marked synthetic is refused where live data is expected, and the reverse | 9A | PC-20 | planned | - | - | not run |
| NEW-07 | A hostile file does not run, is reported as not read, and leaves no text behind | 9I | PC-35 | planned | - | - | not run |
| NEW-08 | Two requests for one source record give one run; a record outside the submitter's scope and a missing one get the same refusal | 9B | PC-21 | planned | - | - | not run |
| A-01 | Role and rights invariants: an expected and refused access matrix over every combination of roles, and look-alike role claims that grant nothing | - | PC-17 | built | `studio_tests/test_security_role_invariants.py::test_the_expected_and_refused_access_matrix`; `studio_tests/test_security_role_invariants.py::test_a_set_of_roles_gets_everything_its_roles_hold_or_nothing`; `studio_tests/test_security_role_invariants.py::test_a_role_claim_that_is_not_exactly_a_role_grants_nothing` | - | passed 2026-12-11 |
| A-02 | These documents stay true: the register, procedures, threat model and deck are complete and consistent, cite tests that exist, and hold no environment value | - | PC-17 | built | `studio_tests/test_security_assurance_docs.py::test_the_register_lists_every_security_test_once`; `studio_tests/test_security_assurance_docs.py::test_every_built_claim_points_at_tests_that_exist`; `studio_tests/test_security_assurance_docs.py::test_no_document_holds_an_environment_value_or_a_secret` | - | passed 2026-12-11 |

## The seven principle tests

`08-SECURITY-AND-TESTS.md` section 1 lists the tests that hold the seven principles. They are in the gate and this lane does not touch them. The table says where each principle is held today, so that a reader can find it. It adds nothing to what section 1 says is built and what is not.

| Principle | Held today by | Still to come |
|---|---|---|
| 1. A model proposes; it never decides | The rows ST-01, ST-02 and ST-15 | The instruction test for supplier onboarding (6E); the property test for pricing version 2 (9B); origin across storage (7I) |
| 2. Two people to release | The rows ST-04 and A-01; `studio_tests/test_rule_approval.py::test_hosted_author_cannot_switch_roles_to_approve`; `studio_tests/test_model_operation_approval.py::test_a_second_model_operation_is_approved_by_a_second_person_and_runs_on_the_adapter` | Shipped parts (7C) |
| 3. A person decides each case | `studio_tests/test_security_revocation.py::test_st11_review_resume_rechecks_requester`; the row A-01 holds that no role both submits and decides | The person who raised the record in the source cannot decide (9B) |
| 4. Read-only towards sources | None yet | The broker's table and the contract (7D, 9A) |
| 5. Only approved parts | `studio_tests/test_security_governance.py::test_st04_publication_does_not_activate` | Shipped parts and the production profile (7C, 7H) |
| 6. One definition | `studio_tests/test_refusal_outcomes.py::test_refusal_inventory_matches_fixture`; `studio_tests/test_recovery_outcomes.py::test_recovery_outcomes_match_the_shared_table` | The digest comparison (6E) |
| 7. Say what is simulated | `studio_tests/test_pricing_demo_disclosures.py::test_studio_identifies_simulated_data_model_sources_and_storage` | The synthetic banner (9A) |

## The second review's AI tests

The second review added AT-01 to AT-20. The plan places them as follows, and none is a separate row above.

| AT group | Where it is held |
|---|---|
| Extraction challenges and grounded text | The evaluation sets (9G) and lane 9B: rows ST-01 and ST-17 |
| Origin kept across storage and refused at consumers | Lane 7I: row ST-02 |
| Receipts bound to their evidence | Lane 7I: row ST-02, check PC-14 |
| Review required for every AI-bearing version | The type rules, which are built (row ST-01) |
| The read-only source | Lane 9A: principle 4 |
| The served model's identity | Lane 7D: row ST-08, check PC-10 |
| A remote agent or an agent server | Not applicable (AR-07, PR-05) |

## What this register leaves out

The 77 review findings and what closed each are in `08-SECURITY-AND-TESTS.md` section 4. Lane 12B takes them, with this register, the threat model and the deck, into the package for the customer's security review (SE-10). The findings are not copied here, so that there is one table of them.

## Run record

### ST-02 and ST-03

- Date: 2026-12-13
- Based on: 0aeb838a
- Command: `python -m pytest -q studio_tests/test_security_origin.py studio_tests/test_durable.py::test_restart_before_dispatch_recovers studio_tests/test_durable.py::test_uncertain_nonrepeatable_operation_is_never_replayed --tb=short`
- Result: 15 passed, 0 failed

The local synthetic run used the revised ST-02 fixture. Five validator cases and five runtime cases checked the proposed origins. The runtime cases also verified that the broker used the approved operation digest. ST-03 covered two restart points before dispatch and three interruption points for a nonrepeatable operation.

### Original register run

- Date: 2026-12-11
- Based on: fd2edaa
- Command: `python -m pytest -q <the 23 test files that the Held by column cites>`
- Result: 1215 passed, 0 failed

The run was made with the shared virtual environment's interpreter, with this worktree's source first on the path, on one Mac with synthetic data and no network, on the sprint base. Of the 1,215, 1,191 are in the 22 files other than `studio_tests/test_security_assurance_docs.py`, and 24 are in that file. The role matrix of row A-01 was corrected on 2026-12-11 to the roles and rights of lanes 7C and 7E composed. It passed on the sprint base and on the spec composition, and it fails, by design and naming the gap, on either lane alone (`studio_tests/test_security_role_invariants.py`). It is not the whole gate: the whole gate is `scripts/gate.sh`, which needs `uv`, which is not on this machine, so the gate itself has not been run here. A row's result is only about the tests it cites.
