# Application pricing and release checks

These operations use the caller's current identity and workspace. Pricing type versions 2 and 3 share `/api/pricing-review/v2/requests` (called `R` below). JSON fields are exact. Optional fields are absent unless specified. IDs and digests are strings, digests are lowercase SHA-256 hex, and release IDs match `rel_[0-9a-f]{24}`. Encode each path segment separately. For recovery paths only, represent the keys `.` and `..` as `~1` and `~2` respectively so URL parsers preserve them. Submit the original key in JSON.

## Submit and recover

- `POST R` with `{workflow_id, request_id, key, release_id?}` returns HTTP 202 and `{state:"being_admitted", reference}`. Keys match `[A-Za-z0-9_.:-]{1,128}`. Keep the key until the outcome is known. An exact retry keeps its reference. A changed source or workflow gives HTTP 409 `request_key_reused`. New work uses the explicit active release or, when omitted, the highest active version.
- `GET R/{reference}/status` returns the status below. The original `GET R/{reference}` keeps its admission-only answer.
- `GET R/by-key/{key}` returns the same status, `{state:"abandoned"}` or `{state:"unrecorded"}`. An unrecorded key can still race an in-flight submit. A denied or lost reply leaves prior acceptance uncertain.
- `POST R/by-key/{key}/give-up` takes no body. It atomically marks an unused key abandoned and returns `{state:"abandoned"}`. Repeating it is safe. A recorded request returns its status unchanged, including while pending or after refusal. A subsequent submit of an abandoned key gets HTTP 409 `request_abandoned`.

Every status contains `{reference, state, workflow_id, release_id, release_digest, request_id}`. References match `adm-[0-9a-f]{32}`. The state determines all additional fields.

| State | Additional fields |
|---|---|
| `being_admitted` | None |
| `refused` | `code` is `request_not_available` or `source_wait_expired` |
| `admitted` | `run_id` matching `pr2-[0-9a-f]{32}`, boolean `existing`, integer `resubmission` ≥ 0 and `run_status` |
| `admitted` with `run_status:"approved"` | Also `packet_digest` |

A missing record, a source refusal and an out-of-scope record all return `request_not_available`. A temporary source outage keeps the request pending while the worker retries. If the wait reaches its deadline, the caller sees `source_wait_expired` on the original reference and key. Both refusals are final for that key.

Run statuses are `queued`, `held`, `in_review`, `approved`, `returned`, `expired` and `closed`. An admitted status identifies the **actual run's release**. Before displaying status or reading a result, compare the workflow, ID, digest and source request ID with the saved intent. A duplicate can belong to an older release or another workflow. Stop on any mismatch.

## Read an approval

`GET R/{reference}/result?release_id=...` returns HTTP 200 and exactly `{request_id, resubmission, route, approval_level, findings, packet_digest}`. Each finding contains exactly `{rule_version, label}` with label `source` or `AI-assisted`. All values are strings except the nonnegative integer resubmission and the findings array. Check the request, resubmission and packet digest against the approved status before consumption.

The caller must own the request and run, retain read and submit rights, hold the record's division and, for applications, remain registered for both workflows. Content reads are recorded. Missing and inaccessible references give HTTP 404 `unavailable`. General sign-in, caller block and registration failures still apply. A different requested or deduplicated pin gives HTTP 409 `pricing_release_mismatch`. A missing or unverified approval gives HTTP 409 `pricing_result_unavailable`. Approved results survive retirement and can be read without a source connection.

## Check a release online

`GET /api/releases/{release_id}/eligibility?workflow_id=...` supports generic and pricing releases. HTTP 200 returns `{workflow_id, release_id, release_digest, eligible, reason, replacement_id, replacement_version}`. Match the returned identity and digest to the local lock. Boolean `eligible` is true only for reason `active`. Other reasons are `published`, `suspended`, `declined`, `retired` and `pricing_source_unavailable` (no configured source). A mismatched workflow, inaccessible release or missing release gives HTTP 404 `unavailable`.

For an inactive pin, a current active alternative supplies a release ID and positive integer workflow version. Both replacement fields are null otherwise. Never switch automatically. This is a point-in-time eligibility check. Submission rechecks the release, and the worker determines record-specific access.
