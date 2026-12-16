# Suspend or retire a version

Runbook R-05 · Independent validation pending (PC-18)

Confirm the state transitions on a disposable release first. Stop if the approved workflow differs from the behavior below.

## When to use this

- **Suspend** a version that is active or submitted, when something is wrong and it must stop taking requests and decisions while the cause is found. A suspension is reversible.
- **Restore** a suspended version when the cause is gone.
- **Decline** a submitted version that must never run.
- **Retire** an active or suspended version for good, because a newer version replaces it or the type has ended.

## Who does it

- **A release owner, who is a person,** does each of these in the Studio. It is an audited authority change, written to the audit record with who did it and why (`SE-03`, `AR-28`).
- The release owner must not be someone who edited, submitted or confirmed the version if the next step is to activate it again. A restore returns the version to submitted, and activating it again is subject to the same independence rule as the first time (`ID-09`).
- A build session never does it. An analyst or a developer cannot: they hold no right to.
- The delivery lead is told. In an incident, R-06 sends you here.

## Before you start

- The owner has given the go-ahead for this environment, and in production the delivery lead has agreed the action.
- Find where the version is used. The Studio lists the workflows and versions that pin an operation or a rule version, and their states. If the list is incomplete, ask the analyst who built the workflow.
- Know what waits on the version: requests that are waiting for a review, and requests not yet decided.
- Read the version's current state and write it down.

## Steps

**Suspend (today)**

1. **Open the version in the Studio** as the release owner and read its state: submitted or active.
2. **Suspend it,** with a reason a person can read. Do not put request content in the reason.
3. **Read what changed.** The version is suspended. New requests and decisions on it are refused. An exact retry of an earlier submission still returns the recorded answer and nothing else about the key.
4. **Tell the people who submit to it,** through the delivery lead, that it is suspended and why.

**Restore (today)**

5. **When the cause is gone, restore it.** The version returns to submitted. It is not active, and it must be activated again.
6. **A different person activates it,** under the same conditions as before: not an editor, the first submitter or the person who confirmed the cases and the summary. The cases run against the frozen version at activation, and an activation whose cases fail is refused.

**Decline and retire**

7. **Decline** a submitted version, with a reason. It can never run. The reason is shown to its editors.
8. **Retire** an active or suspended version. New requests are refused, and the refusal names the current version of that workflow. Requests waiting on an active version can be decided for 14 days, or until their own deadline if that is sooner, and are then closed. Requests waiting on a suspended version are closed at once. Approved results stay readable.
9. **Read the effect.** A refused request names the state and the current version. A closed request shows the reason in its status, to its requester.

## Check it worked

- The version's state in the Studio is the one intended, and the audit record has one new entry for the action, with the release owner as the actor.
- A synthetic request to the version, in development or test only, is refused with the state in its answer. Never test this in production by sending a request.
- After a restore: the version is submitted, and after activation it is active, and a synthetic request is accepted in development or test.
- After a database restore (R-03), the reconciliation applies a lost suspension again. It applies a lost decline or retirement again as well.

## Stop conditions

- The version in question is not the one intended. Read its identifier and its state before acting, and again after.
- Requests are waiting on it and nobody has said what the business does with them.
- The person who would activate it again is an editor, a submitter or the confirmer.
- A step needs the database to be changed by hand. It never does.
- The state after the action is not the one expected for the requested transition.

## What to record

- The version, its state before and after, and the action: suspend, restore, decline or retire.
- The reason, as written in the Studio, and who the release owner was by role.
- The audit sequence number of the record the action wrote.
- Who was told, and when, and what happened to the requests that were waiting.
- For a retirement: the date the 14 days end, and the current version it names.
