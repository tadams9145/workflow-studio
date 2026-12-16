# Respond to an incident

Runbook R-06 · Independent validation pending (PC-18)

## When to use this

- A platform alert fires and the cause is not plainly an ordinary fault. Service-health alerts (service unhealthy, worker stopped, run stuck, queue length, source failing, broker limits, model budget) are first handled by R-01 and R-02. They come here when the cause may be an attack, a leak or a fault in what protects records.
- A person reports something wrong: content where it should not be, a person's access that should have ended, an image that nobody deployed, a record that changed.
- An alert fires after a restore. R-03 explains the ones a restore causes.

Alerts go to the build team in development and test, and to a group the customer names in production (`OP-02`).

## Who does it

- **The delivery lead is the incident lead.** The lead decides, keeps the timeline and tells the owner and the customer's security contact.
- **A release owner, who is a person,** takes the actions that only the Studio allows: blocking a caller, suspending a version, acknowledging an audit alert, reconciling after a restore.
- **The operator** reads the platform's records with just-in-time elevation, for the time it takes (`ID-10`). Nobody holds standing access to data, and nobody runs anything from a shell against the database (`AR-28`).
- **The identity team, the platform team and the administrators** remove a role, a right or an identity. The program cannot.
- A build session must not sign in as a person, delete a log, or decide that an incident is closed.

## Before you start

- Start the timeline now: the time, what was seen, by whom. Names are written by role.
- Decide whether the first action is to stop the harm. If someone may be acting, stop them first. If something may have been lost, preserve it first. When both are true, stop the harm by the smallest audited action, which is a block or a suspension, and then preserve.
- The customer's security contact is told, with what is known, without waiting for the cause.
- The owner's go-ahead covers the environment. In an incident the owner is told at once, and the actions below are within it.

## Steps

The general order. The cases after this section say what each alert adds.

1. **Say what was seen,** in one line, with the alert's name if there is one. Do not copy request content into the timeline or a message.
2. **Stop the harm with the smallest audited action.** Block a person or an application at once (a release owner does it in the Studio); suspend a version (R-05); stop a deployment. A block is checked on every request and each time a run resumes, and it is an audit record.
3. **Preserve the evidence.** Do not delete or change a log, a trace, an anchor, a revision, an image, an old database server or an audit record. Read them and note what is there by name and count.
4. **Tell the customer's security contact** and the owner, with the timeline so far.
5. **Find the cause,** by reading: the audit record, the access records of reads of content, the anchors, the pipeline's record, the platform's activity log. Verify the audit chain in full, as a person who holds the audit right.
6. **Remove what let it happen,** through the party that owns it: the identity team removes a role, the administrators remove a right, the platform team a rule, the pipeline redeploys signed digests. A person who found the cause does not make the change from outside its owner.
7. **Put right what was harmed,** with the business owners: requests, decisions and results that were affected are listed for them (R-03, step 9).
8. **Close it with the owner.** What was learned is put into the threat model as a row, or into the register as a test, in `docs/security/`. The timeline is kept.

## Check it worked

- The harm has stopped, and an alert that fired has cleared for its own reason, not because it was silenced.
- The audit chain verifies in full, and the anchor stream is unbroken or its break is explained.
- Everything that was blocked or suspended is either restored on purpose by a release owner or still blocked on purpose.
- The owner and the security contact have the timeline.

## Stop conditions

- A step would delete, overwrite or reset evidence. Do not delete anything to make an alert go away.
- Anyone proposes to repair a record by hand in the database. It is never done.
- A key, a token or a password is shown by a tool or asked of a person. Never copy it anywhere: stop and say where it was seen.
- The cause cannot be found by reading. Do not test the environment to find it: no probing of addresses, no forged tokens, no load. The security contact and the owner decide what a test is allowed to be.
- The incident touches production and no one has told the customer's group that receives production alerts.

## What to record

- The timeline, with times and roles, and the name of each alert.
- Each action taken, who took it, by role, and the audit sequence number it wrote.
- What was preserved and where, and that nothing was deleted.
- Who was told and when: the owner, the security contact, the business owners, the privacy owner where personal data is involved.
- The cause when known, the fix, and the row added to the threat model or the register.

## Cases

### Sign-in refusals: a spike, or a stolen token

The alert is a spike in refused tokens, refused roles or blocked callers. Read the access log by request ID and refusal code, with caller and role and no body. If one person or application is clearly the source, block them (a release owner). A removed role keeps working until the person's token expires, about an hour, unless blocked, so block first and ask the identity team to remove the assignment second. Read the access records of what that caller read, and the audit record of what they did.

### A compromised person or calling application

Block the person or the application. Remove their scope grants and, for an application, its registration, as audited actions by a release owner. The identity team removes the role or the application's role assignment. Then read what they read and changed, and list it for the business owners.

### Request content seen in a log, trace or metric

This is a defect and a privacy matter, because telemetry carries metadata only and a test searches for a planted marker (`SE-08`). Do not copy the content anywhere. Write the name of the table and the count. Restrict who can read the workspace. If the owner decides, deploy with telemetry switched off, which exports nothing and changes nothing else. The customer's privacy owner decides whether and how the data is deleted, and until then do not delete it. Open a defect for the lane that owns the code.

### Audit chain: the verifier reports a break

The alert is "audit chain": a break, a gap, an authority record with no audit record, or a chain behind its last anchor. `studio` refuses new activations until a release owner acknowledges the alert through the audited route. Do not acknowledge it until the cause is known. If a restore explains it, R-03. If not, treat it as suspected tampering: preserve the database, read the anchors in the monitoring workspace, and tell the security contact. Someone who holds the signing key and can write to the database can add a row with a valid check, so a clean verification does not rule out that a person with both did it.

### Anchor stream: a number backwards, two hashes, or silence

The alert runs in the monitoring service and needs nothing from `studio`. A number going backwards or two hashes for one number follows a restore, and otherwise means the chain was rolled back or rewritten. Silence for two hours may be a broken export and not an attack: read the export's health first. Anyone whose role can delete the workspace or its tables could remove the anchors, and the product has no defence against that, so check the workspace's own activity log for deletions. Tell the security contact in every case except an explained restore.

### Image or revision origin: something other than the pipeline changed it

The alert fires when an image was pushed or a revision changed by an identity other than the pipeline. In test and production only the pipeline's identity can, so an alert there is a compromise until shown otherwise. In the sandbox and development, anyone who holds the contributor role on the group can, so it may be a person. Read which identity did it, and compare the running digests with the pipeline's record. Redeploy the last signed digests through the pipeline (R-02), and have the administrators remove the right from the identity that was not the pipeline.

### The key ring is lost or unreadable

Rows signed with a lost key cannot be verified, and nothing in the product can restore that. The vault's soft delete and purge protection are the defence, and only two identities can touch the secret. An administrator, with just-in-time elevation, recovers the secret from soft delete. Read its versions by count and date, never by value. `studio` will not start without a key it can read. Do not make a new ring to get started: a new ring would sign new rows and leave every old row unverifiable. Take it to the owner.

### Model failing and Data marker: a model or a source misbehaves

"Model failing" is more than five failed model calls in fifteen minutes, or a run held because the model that answered is not the one approved. "Data marker" is the broker refusing an answer because its data was marked synthetic where live data was expected, or the reverse. The runs are held, which is the design working. The owner decides whether to switch the model off with a deployment. Do not point the broker at another source or model to clear the alert: a mismatch between what was asked for and what answered is the thing to understand.

### A vulnerability in a component

The vulnerability check blocks a release with a high or critical finding that has a fix. For a running environment, the update goes in through the dependency lane, at once and not on the monthly schedule, and through the whole gate (`OP-04`). Do not patch a running image by hand. Stop new deployments until the update is in if the finding is exploitable in the product as built, and say so to the owner.
