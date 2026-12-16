
## Pricing review

Use the setup and commands in [BACKEND.md](BACKEND.md). This release takes
one source `request_id`. The certified synthetic input in `example-input.json`
and the simulated approval in `example-result.json` exercise the offline
contract. The digest in the example is synthetic. A real approval must match
its own packet digest and resubmission number. A rule change may change the
recommended route.

Run `check-lock` offline and `check-release` with an origin and identity to
see current eligibility. A replacement is information only. Keep the original
database and pin for requests that have already been admitted.

Use one key per upstream event. Pricing keys accept 1 to 128 ASCII letters,
digits, periods, underscores, colons or hyphens. After `submit`, use `inspect`
for the current status and `consume` for the approved result. A separate
reviewer decides an `in_review` request in Studio. A return, hold or expiry
records no result.

The worker verifies the response against the saved key before it stores a
reference. If a reply is lost, use `recover` to check that key without
sending again. An unrecorded read can race a submission. If you choose
to retry, `replay` checks the key first and sends the same inputs and pin
only if Studio has no record. This also recovers an interruption between
saving the intent and sending it. After a definite `not_sent`, repeating
`submit` with the original inputs and key can retry the unsent request.
Use `give-up` to abandon an unused key before starting a new intent. A
recorded reference takes precedence.

The local effect and its consumed marker commit in one SQLite transaction.
Keep one database per consumer and restrict file access. For external effects,
use a transactional outbox and an idempotent destination.
