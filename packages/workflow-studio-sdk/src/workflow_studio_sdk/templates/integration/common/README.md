# Workflow Studio release worker

This project is bound to one published release. The release ID, version, digest
and generator version are in `consumer-lock.json`. Keep it with
`release-contract.json` and the generated `workflow` module. Export a fresh
project when upgrading a release. Use `example-input.json` as a synthetic
request and see [BACKEND.md](BACKEND.md) for offline setup and commands.

Run `check-lock` to verify these files offline. Run `check-release` with
the Studio origin and identity for current eligibility and any replacement.
The worker always keeps this project's pin.

Pass an explicit HTTP loopback origin and a protected SQLite database path.
Supply a process-local synthetic access code on standard input for each
invocation. Keep access codes out of files, arguments and source control.

| Command | Behavior |
| --- | --- |
| `submit --key KEY --input FILE` | Validate inputs and commit an intent before admitting a run. A duplicate key with identical inputs observes the saved run if available. Changed inputs under the same key fail. |
| `inspect --key KEY` | Reopen the accepted run from the intent store and observe its current outcome. |
| `recover --key KEY` | Read an unresolved key without submitting. Verify the recovered run and its inputs before saving its ID. |
| `replay --key KEY` | Look up the key first. Explicitly retry the saved inputs and pin only when the key is unrecorded. |
| `give-up --key KEY` | Abandon an unused key or recover the accepted run. |
| `consume --key KEY` | Reopen the run and write a local result row once it has a validated completed result and any required approval. |

Use one stable key per business request, with 8 to 80 ASCII letters, digits,
underscores or hyphens. Keep the database when restarting. SQLite grants the
initial dispatch to one caller for each key. A concurrent duplicate can see
`unknown` while the first caller is still saving the run ID. It can inspect
again after that caller finishes.

A crash can occur after the intent commit, during dispatch, or before saving
the accepted run ID. The durable intent remains `unknown` in each case.
Use `recover` first. An unrecorded key can still be in flight. Only use
`replay` after deciding to retry the same intent. Keep one database per
consumer. Use legacy keys with the original caller and environment. If
observation times out, the worker reports
`waiting` with the saved run ID. Inspect that run again as it progresses.

A review pause returns `awaiting_review` and a review ID. An independent
reviewer decides it in Studio. Reopen after the decision to see `completed`,
`rejected`, or `blocked`. Use `consume` for approved results. The example
effect is a local SQLite insert keyed by run ID. Repeated or concurrent
consumption leaves one row. Workflow Studio deduplicates submission. For external writes
or notifications, use a durable application effect key and a destination
that supports idempotency or transactional delivery.

## Read run events

Use `events --key KEY --consumer NAME [--limit 1..100]` to record one page of
safe event metadata. Keep a stable consumer name for each independent job.
Run again while `has_more` is true. The event effects and cursor share one
SQLite transaction, so a rejected or interrupted page can be read again.
The cursor and event IDs are scoped to the accepted run. Event processing
never submits work or writes the separate result effect.

If a read returns `cursor_expired`, run `reconcile-events --key KEY --consumer
NAME` explicitly. It verifies the expiry, reads the current run snapshot and
records its status while resetting that consumer's cursor. Review the snapshot
status and then run `events` again to read the retained boundary. Prior event
effects stay in the store. A reported gap or `checkpoint_changed` calls for a
fresh read from the saved checkpoint.
