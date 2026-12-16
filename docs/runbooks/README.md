# Operations runbooks

Validate the steps with the platform owner for the chosen environment. Each procedure includes prerequisites, stop conditions and the evidence to record.

## The eight runbooks

| Runbook | Title | Use it when | State |
|---|---|---|---|
| R-01 | [Deploy](deploy.md) | A release goes to development, test or production, an environment is created for the first time, or a sandbox app is deployed | Written, not yet followed |
| R-02 | [Roll back](roll-back.md) | A release misbehaves and the previous one must run again | Written, not yet followed |
| R-03 | [Restore from backup](restore-from-backup.md) | The database must go back to an earlier point, and the rehearsal in test before go-live | Written, not yet followed |
| R-04 | [Rotate the key](rotate-key.md) | The record-signing key ring gets a new key, or an old key leaves it | Written, not yet followed |
| R-05 | [Suspend or retire a version](suspend-or-retire-version.md) | A version must stop taking requests or decisions, or end for good | Independent validation pending |
| R-06 | [Respond to an incident](respond-to-incident.md) | An alert fires or a person reports something wrong | Written, not yet followed |
| R-07 | [Review access](review-access.md) | Before go-live, and at the interval the owner sets | Written, not yet followed |
| R-08 | [Tear down](tear-down.md) | An environment, or a sandbox app, is removed | Written, not yet followed |

The record of who has followed which runbook is [followed-record.md](followed-record.md).

## State of PC-18

**PC-18 is not met.** An independent operator must follow each procedure in development or test and record the result before claiming readiness.

## How the runbooks are written

- **People by role.** The owner; the delivery lead; the operator; a release owner, who is a person; the named approver for test and production, who in Release 1 is the delivery lead; the administrators of the platform and of the sign-in registration; the identity team; the platform team; the customer's security contact. No name appears in any runbook.
- **Nothing is run from a person's shell against the database** (`AR-28`). A change to a record is made in the Studio, by a release owner calling an audited route, or by a job with its own identity that the pipeline starts. A read of the platform's state is a read-back through the platform's own tools.
- **No standing access** (`ID-10`). Where a step needs access that nobody holds, it is just-in-time elevation, for the step and no longer, with a reason.
- **A build session never signs in as a person.** A step that needs a role is taken by the person who holds it.
- **No value is written.** A subscription, a tenant, a resource group, a network, an address, a name from the customer's platform, a token, a key: none is in a runbook or in its record. A step says where the value lives: the pipeline's environment settings, the pipeline's record, the platform. A read-back is written as the name of a setting, a count, a code or "equal".
- **Secrets are never read.** A key is made inside a job and never printed. A vault is listed by secret name. If a tool prints a value, stop.
- **A preview before a change.** A deployment, and a removal, is previewed first and the preview is read. If it touches anything outside the resource group named at the keyboard, stop.
- **The go-ahead.** No step changes an environment until the owner has said so in the session, for that environment.
- **A stop is a stop.** Each runbook lists what stops it. When one is hit, write what was seen by name and not by value, tell the delivery lead and the owner, and wait. Do not try another way round.
- **Evidence.** Each runbook lists what to record. It goes to the pipeline's record, to the Studio's audit record, and to the operations record that the delivery lead keeps, which is outside this repository because it names people.

## What each runbook waits for

| Runbook | Needs, before it can be followed for real |
|---|---|
| R-01 | The templates, the pipeline and the customer's Azure DevOps project; the platform team's subnets; the owner's go-ahead for each environment. The sandbox apps need the standalone template and validation procedure |
| R-02 | R-01 |
| R-03 | The audit chain, anchors and the reconciliation; a test environment; the platform's restore, used with just-in-time elevation |
| R-04 | The key ring and the `rotate-key` job |
| R-05 | A release owner and a disposable version for each lifecycle action |
| R-06 | The alerts, the audit chain and blocks, and the customer's security contact |
| R-07 | The registrations, scope grants and calling applications, and lists from the identity and platform teams |
| R-08 | R-01, and the owner's decision about each thing removed |

## What these runbooks do not cover

- Operating production day to day: support is the delivery team in business hours, and the delivery lead names the rota before go-live (`OP-05`).
- Dependency updates, which have their own monthly lane (`OP-04`).
- The security procedures of `docs/security/procedures.md`, which prove an environment's access and network, though several steps here point to them.

## How the tests keep them true

[studio_tests/test_runbooks.py](../../studio_tests/test_runbooks.py) runs in the gate. It holds the eight in this index, in one shape; holds each to the things only it must say; fails on a command the design forbids, on an environment value or a secret, and on a broken link; and fails if the record claims a runbook was followed when it was not. It cannot show that a runbook works. Following it once does.
