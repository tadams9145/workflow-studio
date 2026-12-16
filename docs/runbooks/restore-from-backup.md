# Restore from backup

Runbook R-03 · Independent validation pending (PC-18)

## When to use this

- The database's records are lost, damaged or wrong, and the owner decides to go back to an earlier point in time.
- The rehearsal in test before go-live, which is done once and whose evidence is kept (`OP-03`). The rehearsal follows every step below, in test, with synthetic data, and then takes the security procedure P-07 in `docs/security/procedures.md`.

The database's point-in-time backups are kept for 14 days. The target is no more than 15 minutes of data lost and service restored within one business day (`AR-13`). Nothing else holds business state: the key vault holds the key ring, the registry holds images the pipeline can rebuild, and the monitoring workspace holds the audit anchors.

## Who does it

- **The delivery lead decides** with the owner, and tells the customer's security contact.
- **The operator** carries out the platform's restore, with just-in-time elevation that is given for the restore and ends with it (`ID-10`). Nobody holds standing access to the data.
- **A release owner, who is a person,** runs the reconciliation in the Studio and does again, or has someone do again, each lost grant. A build session must not do either.
- **A second reader** reads each result. The person who chose the restore point must not be the only one to confirm that the result is right.

## Before you start

- The owner has given the go-ahead for this environment, and the resource group is named at the keyboard.
- The restore point is chosen, and the reason is written. It is before the damage and within the 14 days.
- The delivery lead has said what the business is told, and when. Callers see a retry time while `studio` restarts.
- The record-signing key ring is intact. A restore does not touch the key vault. If the ring is lost or unreadable, stop and go to R-06, because rows cannot be verified without it.
- The old server is **not** to be overwritten, stopped or deleted.

## Steps

1. **Write the restore point and the reason.** Tell the delivery lead and the security contact.
2. **Obtain just-in-time elevation** for the platform's restore, for the time it takes. Write the time it started.
3. **Restore the database to a new server** at the chosen time, with the platform's own point-in-time restore. Never over the live server. Do the restore with the platform's current documented steps for a flexible server, because the exact steps are the platform's and change.
4. **Check the new server's two roles.** The application role and the migration role must exist with their rights. If the restore did not keep them, an administrator runs the roles script again. The server takes Entra sign-in only.
5. **Point `studio` at the new server through the pipeline,** as a deployment of the same digests with the new server as the parameter (R-01, steps 2 to 5). Do not edit the application's settings by hand.
6. **Read what `studio` does at start.** It finds its audit chain behind the last anchor, raises the audit-chain alert, and refuses new activations and decisions until a release owner starts the reconciliation (`ID-13`). Confirm the refusal by reading it, not by trying to get round it.
7. **A release owner starts the reconciliation** in the Studio. It reads the anchors that are later than the restored head and:
   - lists every authority change that was lost;
   - applies each lost restriction again: a suspension, the removal of a calling application or of a scope grant, a block and a decline and a retirement. Each is a new audit record that names the reconciliation;
   - lists each lost grant for a person to do again: an activation, an approval of a part, a registration, a scope grant and a certification record;
   - lists lost decisions and results by request, for the business.
8. **Do again each lost grant.** A release owner, who is a person, activates, approves and registers again what was lost, each as a new audited action, and each only after reading why it was granted. A person who edited, submitted or confirmed a version still cannot activate it.
9. **Give the business its list.** The lost decisions and results are listed by request for Finance. `studio` cannot recover them. Say so plainly.
10. **Verify the chain in full,** as a person who holds the audit right. Expect no break. If the audit alert was raised, a release owner acknowledges it through the audited route, after the cause is known and not before.
11. **End the elevation.** Write the time it ended.
12. **Keep the old server** until the owner agrees in writing that it can go. Removing it is a tear-down decision (R-08), not part of this runbook.

## Check it worked

- The smoke check passes. It needs nothing registered in the Studio, so it passes after a restore with no person acting.
- The chain verifies in full, and the reconciliation's record names every change it applied.
- No person's role came back from the restore. Roles are read from sign-in on every request.
- A synthetic request, in test or development, goes from submission to a result.
- Exactly one process is the writer, and the "no writer" alert is quiet.

## Stop conditions

- The platform can only restore over the live server, or can only restore to a point outside the 14 days.
- The restored server's roles are missing and the roles script cannot be run.
- `studio` accepts an activation or a decision before the reconciliation has run.
- The chain does not verify after the reconciliation.
- The key ring is missing or unreadable.
- A lost restriction is not applied again by the reconciliation.
- Anyone proposes to repair a record by hand in the database.

## What to record

- The restore point and the reason, who decided, and who elevated, with the times the elevation started and ended.
- The reconciliation's output as counts by kind and the audit sequence numbers it wrote, with no request content and no person's identifier.
- Which lost grants were done again, by whom, by role, and when.
- What the business was told about lost decisions and results, and when.
- For the rehearsal in test: the evidence that `OP-03` asks to be kept, and the security procedure P-07's result.
