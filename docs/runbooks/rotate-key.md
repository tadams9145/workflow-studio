# Rotate the key

Runbook R-04 · Independent validation pending (PC-18)

## When to use this

- The key ring that signs the records gets a new key, on the schedule the owner sets or because a key may have been exposed. If a key may have been exposed, open R-06 as well and do both.
- An old key is removed from the ring, because no row and no backup needs it any more.

The record-signing secret is a small document in the key vault: a set of keys, each with an ID, and the ID of the current one. Each row records the ID of the key that signed it. The ring is created, extended and trimmed only by the `rotate-key` job, so that no person ever sees a key (`SE-04`).

## Who does it

- **The pipeline** starts the `rotate-key` job, behind a named approval (`AR-28`). The operator reads the checks. In Release 1 the named approver is the delivery lead, and the approver must not be the person who asked for the rotation.
- **The `rotate-key` job** runs as its own identity. It can read the ring and write a new version of it. It can reach no other secret and no database.
- **`studio`**, the one writer, re-signs the rows. No person does.
- No person reads, types, pastes or carries a key, ever. If a tool shows one, that is a stop.

## Before you start

- The owner has given the go-ahead for this environment, and the resource group is named at the keyboard.
- The key vault has soft delete and purge protection. Only the job's identity and `studio`'s can touch the secret.
- `studio` is healthy and one process is the writer. A previous re-signing has finished, or this is the first rotation.
- For removing a key: `studio` reports that no row is signed with it, and 14 days, the backup period, have passed since that became true. Both are read, not assumed.
- The previous release can still be deployed (R-02). A rotation is never begun in the same hour as a deployment.

## Steps

**To add a key**

1. **Ask for the named approval** of the job's run in the pipeline, with the reason.
2. **Start the `rotate-key` job** through the pipeline. It makes a new key inside the job, adds it to the ring as the current key, and writes the ring back as a new version of the secret. It prints nothing. Read that it succeeded, by its status and not by any output.
3. **Restart `studio`** by deploying the same digests through the pipeline (R-01 steps 5 and 6). A mounted secret is read when a revision starts, so the new key is used only after the restart.
4. **Let the writer re-sign.** `studio` signs again, in batches, every row signed with an older key. It writes an audit record when it begins and another when it ends. Rows signed with different keys are valid side by side throughout, so nothing stops while it runs.
5. **Read the progress.** `studio` reports how many rows are signed with each key. The "re-signing" alert fires if rows are still signed with an older key 24 hours after the key was added.
6. **Verify the chain in full,** as a person who holds the audit right, once the end record is written.

**To remove an old key, later**

7. **Read the two conditions again:** no row is signed with the key, and the backup period of 14 days has passed since that was first true.
8. **Ask for the named approval,** and start the `rotate-key` job in its removal form through the pipeline. It writes the ring back without that key. Restart `studio` as in step 3.

## Check it worked

- The audit record holds the beginning and the end of the re-signing, and the chain verifies.
- `studio` reports every row signed with the current key, or only the rows still waiting, and the count goes down.
- The "re-signing" alert is quiet, and the smoke check passes.
- The vault's secret has one more version, and no other secret changed. Read the versions by their count and their dates, and never a value.

## Stop conditions

- The job prints anything, or a step would have a person see, hold or move a key. Never do it.
- The job fails, or `studio` does not start after the restart. Do not delete the new version of the secret. Go to R-06, "the key ring is lost or unreadable", if a revision cannot read the ring.
- The re-signing does not finish, or the alert fires and does not clear.
- A key would be removed while a row, or a backup inside the 14 days, still needs it. Rows signed with a lost key cannot be verified, and nothing in the product can restore that.
- The vault's purge protection or soft delete is off.

## What to record

- The reason, the named approval and who gave it, and the pipeline's run for each job start.
- The audit sequence numbers of the re-signing's begin and end records.
- The count of rows by key before and after, and the time the "re-signing" alert cleared.
- For a removal: the report that no row used the key, and the date that the 14 days ended.
- That no person saw a key, which is the pipeline's record that the job ran with its own identity.
