# Roll back

Runbook R-02 · Independent validation pending (PC-18)

## When to use this

- A release has been deployed and the environment is worse for it: the smoke check failed, no process became the writer, an alert is firing that the previous release did not cause, or the owner or the delivery lead says it must go back.
- A deployment has stopped part-way and the environment holds a mix of old and new revisions.

Rolling back is deploying the previous release's digests. It is not a restore of data. If records are lost or damaged, use R-03.

## Who does it

- **The delivery lead decides.** In production the delivery lead decides with a release owner, who is a person, and tells the owner.
- **The pipeline deploys.** The operator starts the pipeline's deploy stage with the previous digests and reads the checks. Nobody starts a revision by hand, and nobody changes a revision outside the pipeline: that is what the origin alert is for (`SE-06`).
- A person who made the release must not be the only one to decide that it is fine to stay.

## Before you start

- The pipeline's record names the last release that passed its smoke check in this environment. Take its digests from the record. They are the **previous digests**.
- The owner has given the go-ahead for this environment, and the resource group is named at the keyboard.
- No row-upgrade or re-signing task ran under the new release. Read the Studio's audit record for the start and end of those tasks since the deployment. If one ran, a row may now be in a shape or under a key that the previous build does not read. That is a stop, and the owner decides.
- The previous release's images are still in the registry and their signatures still verify. They are signed and referenced by digest, so they are.

## Steps

1. **Say what is wrong,** in one line, and write the time. Keep the failed revision's name. Do not delete it.
2. **Read the audit record** for the tasks named above. If either started under the new release, stop here.
3. **Find the previous digests** in the pipeline's record: the images of the last release that passed its smoke check here. Compare them with the digests now running, and write "different".
4. **Start the pipeline's deploy stage with the previous digests.** Never by tag, and never a rebuild: the same images, the same signatures. A rebuild is a new release and goes through R-01.
5. **Let the pipeline verify each signature** before a revision starts, and run the migration job. The migration job has nothing newer to apply. A build accepts a range of schema versions, so the previous build starts against the schema the new one left (`AR-23`). A migration that would have broken it was to be split across two deployments, so there is none to undo.
6. **Let the previous revision start as a standby** and take over from the new one, as in a deployment. Writes are refused for a few seconds with a retry time. Read that exactly one process is the writer.
7. **Read the smoke check.** It must pass.
8. **Read the waiting runs.** A run waiting for a review is still waiting, and a run in progress resumes from its checkpoint. A request that the new release accepted is still recorded under its caller and key. Nothing recorded is lost by a roll back.
9. **Tell the owner and the delivery lead,** and open a defect for the release that was rolled back, with what was seen and not what was in any request.

## Check it worked

- Every digest running in the environment equals a digest of the previous release.
- The smoke check passed and `studio` and `broker` report ready.
- One `studio` process is the writer, and the "no writer" alert is quiet.
- The alert or symptom that caused the roll back has gone. If it has not, the new release was not the cause: go to R-06.

## Stop conditions

- A row-upgrade or re-signing task ran under the new release, or the key ring was extended under it and the previous build cannot read the ring.
- A signature of the previous release does not verify.
- The migration job fails on the previous digests.
- The smoke check fails on the previous release as well.
- No process holds the lease for two minutes.
- Anyone proposes to start a revision, change an image or edit an application's settings outside the pipeline.

If the previous release fails too, do not try a third one by hand. The delivery lead takes it to the owner with the pipeline's records.

## What to record

- The reason, in one line, the time of the decision, and who decided.
- The digests rolled back from and to, by their first twelve characters.
- The pipeline's run, the signature checks and the smoke check's result.
- Whether a row-upgrade or re-signing task had run, and what the audit record showed.
- The defect that was opened for the release, and what the owner was told.
