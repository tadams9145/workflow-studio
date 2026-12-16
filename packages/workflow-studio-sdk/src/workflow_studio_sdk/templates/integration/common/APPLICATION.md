# Workflow Studio application project

This project submits to one immutable workflow release. Keep the generated
workflow module, `release-contract.json` and `consumer-lock.json` together.
Export a new project when adopting a new version. See [setup and commands](BACKEND.md).

Give the calling application the Studio API's `WorkflowCaller` role and have
a release owner register its identity for this workflow and scope. Use the
application access token for the Studio API audience. A deployment integration
can supply a callback that obtains or refreshes that token using its workload
identity, or client credentials where required. Keep credential configuration in
the host's identity provider. The commands below read a current token from
standard input. They use HTTPS for Studio.

Use a stable, non-secret caller name with `--caller` and one protected
SQLite database per consumer. Keep it through restarts. The calling example
accepts IDs from the upstream application and fills the chosen `--id-field`
in `example-input.json` or `--input`. A new intent binds the Studio origin,
caller, workflow, release, upstream event and validated inputs before any
submission. Retrying that event with changed inputs fails. For a distinct
resubmission, pass one ID and a new `--event-id`. Save the printed request key.

`check-lock` verifies the files offline. An authenticated `check-release`
reports current eligibility and any replacement without changing the pin.
After an uncertain reply, use `recover --key KEY` to read by key without
resending. An unrecorded read can race a submission. Only an explicit
`give-up` can abandon an unused key. Keep using the original release and
database for pending work. A separate person reviews the request in Studio.

The local result and consumed marker commit together. The worker reports
whether that invocation recorded the effect. For external delivery, use
an outbox and an idempotent destination. Legacy keys remain readable in
their original consumer database. Keep old databases with their original
caller and origin since legacy records lack that metadata.
