# Deploy

Runbook R-01 · Independent validation pending (PC-18)

## When to use this

- A release goes to development, test or production. Development takes every change merged to `main` with no manual step. Test and production each wait for a named approval (`IN-11`).
- An environment is created for the first time. That is done in three passes, in the order in the second half of this file (`IN-15`).
- One of the two sandbox apps, the dev app or the UAT app, is deployed. They are different: the operator deploys them by hand, from their own template, and the last section says how.

## Who does it

- **The pipeline** deploys. A person starts nothing by hand in development, test or production, except the first creation of an environment's foundation, where the operator may run the first pass in development.
- **The named approver** approves test and production as an approval check on the pipeline's environment. In Release 1 that is the delivery lead. The approver must not be the person who started the release.
- **The operator** reads the preview and the read-backs, and records them.
- **A release owner**, who is a person, approves each new operation and rule version that a release ships, in the Studio. Nothing is approved automatically. The one exception is a development environment that has rehearsal applications, where the audit record marks the approval (`ID-08`).
- **The platform team, the administrators and the registration's owners** do the second pass. The program cannot create a role assignment or a sign-in registration, and never changes the customer's network (`IN-10`, `ID-12`).
- A build session never signs in as a person, and never acts as an approver.

## Before you start

- The owner has given the go-ahead for this environment in the session, and the resource group is named at the keyboard.
- The change is merged to `main`. The pipeline's record shows the gate passed on that commit, the images were built and checked, a component list was written, and the scan found no high or critical vulnerability that has a fix (`SE-06`).
- Each image is signed by the pipeline and is referenced by digest, never by tag.
- For test and production: the same release already passed in the environment below it, with its smoke check.
- For production's first release: every line of the approved go-live checklist is true.
- For an environment's first creation: the platform team's subnets and rules exist; for test and production, the pipeline's identity and service connection exist; the encryption-key decision (`SE-07`) was made before the first database is created, because it cannot be changed after.

## Steps

1. **Read the pipeline's record for the release.** The gate, the image check, the component list and the scan all passed, and the digests it will deploy are the ones it signed. Write the digests down by their first twelve characters.
2. **Read the preview.** The pipeline previews the template before every deployment, and a person reads it. Expect new revisions of `studio` and `broker`, the two jobs, and alerts. Two other things are expected and are not a stop: the platform-managed resource group that a network-joined container environment creates beside the program's, and the tags and security-log settings that the customer's policy adds to what was created. Anything outside the named resource group beyond those two is a stop.
3. **Let the pipeline verify each signature** before anything starts. The platform does not check signatures itself.
4. **Let the migration job run first.** `migrate` runs with its own identity before the new `studio` revision. Read that it succeeded. One run at a time. A migration that would break the previous build is split across two deployments, so that a roll back is always possible (`AR-23`).
5. **Let the new revision start by digest.** `broker` starts, then `studio`. The new `studio` revision is a standby until the old one stops. It serves reads and refuses writes with a retry time, and when the old process releases the store's lease it becomes the writer within seconds (`AR-23`). Callers are told to retry for those seconds. Read that exactly one process reports that it is the writer.
6. **Read the smoke check.** It runs as the pipeline's own identity, through the front door. An anonymous call is refused as unauthenticated, and a call with the pipeline's own valid token is refused with the code for an unregistered application. It creates no request.
7. **If the release ships new operations or rule versions,** a release owner opens the Studio, reads the list of what is waiting, and approves each new operation and each new rule version. A release owner does not approve a part that they registered. Until approved, a workflow that uses the part is refused.
8. **Test only: copy, verify, deploy.** After the named approval, the pipeline copies the same images and their signatures by digest into test's registry, verifies each signature there, runs the migration job, starts the revision and runs the smoke check. After any change to sign-in or roles, and before go-live, named people run the acceptance script with their own sign-in (`ID-16`).
9. **Production only: the same,** after its own named approval, into production's registry. At the first release also complete the go-live checklist. Where the gateway's module runs for the first time, take its checks in `docs/security/procedures.md` (P-01).
10. **Read back and record.** For each application and job, read the digest it runs and compare with step 1. Read that no alert is firing, and that the writer has not been absent for two minutes.

## Check it worked

- The smoke check passed, as in step 6.
- Every digest running in the environment equals a digest in the pipeline's record.
- `studio` and `broker` report ready. One `studio` process is the writer. The "no writer", "service unhealthy" and "run stuck" alerts are quiet.
- Waiting runs resumed. A run that was waiting before the deployment is waiting after it, or finished.
- For a first creation: the security procedures P-01, P-03, P-04 and P-05 in `docs/security/procedures.md` are taken.

## Stop conditions

- The preview creates or changes anything outside the named resource group, beyond the two expected things.
- A signature does not verify, or a digest differs from the pipeline's record.
- The migration job fails, or the schema version it leaves is not one the previous build accepts.
- No process holds the lease for two minutes after the new revision started.
- The smoke check fails, or the anonymous call is answered with anything but a refusal.
- A step would have a person type, paste or read out a key, a token or a password. Never do it: stop.
- A policy refuses what the template declares, such as a public address on a network-joined environment. Do not work round it: the owner decides.

When a stop is hit and the new revision is running, decide with the delivery lead whether to roll back (R-02). Do not delete the failed revision before the cause is known.

## What to record

- The pipeline's run, the digests deployed by their first twelve characters, and who approved test or production and when.
- What the preview showed, in words: the kinds of change, and that nothing was outside the group.
- The smoke check's result, and the date and time the writer was confirmed.
- Which new parts a release owner approved, by their identifiers in the Studio's audit record, and when.
- For a first creation: each pass, who ran it, the written request that went to each party, and the date it was done.

## Creating an environment for the first time

Three passes, because the people who deploy may not change the network and cannot grant access (`IN-15`). Each request to another party is one written request, sent as an attached file and not pasted into the body of a message, because a mail filter has rewritten an address in a body (`ID-12`). The identifiers in a request are read at the keyboard from the deployment and are written nowhere in this repository.

1. **Before the first pass,** the platform team adds the subnets, their rules, the delegation and the private names from the platform input list. For test and production it also makes the pipeline's identity, its service connection and its role. Check each exists. Do not create any of it.
2. **First pass, foundation.** The pipeline, or in development the operator the first time, runs the foundation template: monitoring, registry, key vault, database, identities, the container environments on the subnets provided, and the private endpoints. It grants no access. The template creates no network.
3. **Second pass, access.** An administrator runs the roles template: the role assignments in `deploy/platform/access.bicep`, and nothing else. The database's Entra administrator, through just-in-time elevation, runs the roles script once, which creates the two database roles. The platform team writes each private endpoint's name into its zone. The registration's owners add the environment's address, assign the roles to the people from the owner's list, and give `BrokerCaller` to `studio`'s identity and `WorkflowCaller` to the pipeline's. Nobody holds ReleaseOwner together with Developer, Analyst or RuleOwner.
4. **Third pass, applications.** The pipeline runs the applications template. The order inside it is fixed: the jobs are created; on the very first run `rotate-key` creates the key ring, so that nobody sees a key; `migrate` runs; `broker` starts; `studio` starts; and in production the gateway is configured. Later releases run this pass only.

The second pass waits on four parties. Send each request as soon as the first pass has produced the names it needs.

## The two sandbox apps

The dev app and the UAT app are a smaller shape: one container each, in one shared environment, with a restricted public address and the platform's built-in sign-in. The operator deploys them by hand from their own template, once for each app (`DM-08`). The sandbox's own runbook is `deploy/sandbox-validation.md`. These rules hold whichever way it reads:

- The dev app is deployed first. The UAT app is deployed from the same image at agreed times only (`DM-14`).
- A deployment clears an app's data, because each app keeps SQLite inside its container (`DM-09`). Tell the testers before a UAT deployment.
- The image is built in the registry from a commit of `main` on which the gate passed, and read back by digest.
- The template creates only the app and its sign-in settings. It does not create the pull identity, the container environment or the registry, which already exist and are shared by both apps.
- Ingress stays switched on, because the platform's sign-in settings need it. "Closed" means locked to an address that nothing uses. It is opened to the corporate ranges only after the app's start-up check has passed, and before anyone signs in the operator calls it with no token and reads the refusal.
- A build session never signs in as a person. The people who hold the roles take the hosted steps with their own sign-in.
