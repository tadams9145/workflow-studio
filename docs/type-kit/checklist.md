# Type certification and scope

- [ ] Record the stable type ID, version and exact digest from `PACK.descriptor.pin()`. Keep prior version pins when existing requests depend on them. Attach the case and rehearsal evidence to the signed review.
- [ ] Record the directory object IDs of the Finance process owner and security reviewer who signed, the date and the reference to the filed review. A release owner enters the record in Studio. Confirm that it is audited and bound to the exact type pin.
- [ ] Confirm that a missing record blocks activation in the production profile. For an explicitly provisional test environment, record the reason and confirm the visible provisional status. Production requires both signers.
- [ ] Define the record scope and its authoritative attributes. Identify who can request, review and see content. Test a requester and a reviewer both inside and outside the scope and confirm that an application is restricted to its registered workflows and scopes. Verify that an out-of-scope record gets the same refusal as a missing record.
- [ ] Test that a requester and the person named as the source record's raiser cannot decide it. Confirm that the reviewer must explicitly attest when the source supplies no raiser identity.
- [ ] Describe each read-only operation, rule and AI draft. Confirm that shipped parts wait for separate approval where required, rules use verified source values, and a model refusal or hostile output cannot authorize a result.
- [ ] Exercise approval, return, independent activation, suspension, restoration and replay. Confirm that only one approved result is saved and that no draft text is saved. Keep the tests for the seven principles intact.

## Reuse and release compatibility

- [ ] Check the admission mode, scope values and operation binding in the pack. For a scoped synthetic record, vary the department independently of the caller. Check both the form and raw submission paths. Test role changes before reads, decisions, continuation, replay and publication.
- [ ] Record the business identity and how long it stays unique. Exercise the original key, a different key, a different caller, a different workflow and a store restart. State what happens after a return.
- [ ] Run [pack conformance](README.md#run-the-offline-checks-in-ci) for every offered version that uses the generic evaluator. Compare observed paths, rules and result schema with the reviewed contract. Keep business expectations independent of the rule.
- [ ] Build separate definitions through Builder and Python. Compare canonical graphs while keeping workflow identities and release pins distinct. Record whether Builder was tested through its API or in a browser.
- [ ] Run the release comparison against the previous contract with its lock. Check approved, returned and malformed responses with both exported clients. Record the transport and package versions used and distinguish offline replay from a hosted run.
- [ ] Rebuild the starter into a new directory, verify its bytes, and check that the SDK discovers it. Regenerate reserved types only through the registry build. Count shared edits and document anything the generic path still cannot express.
