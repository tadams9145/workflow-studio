# Offline ACR business rehearsal

This packaged Finance Desk 0.3.1 uses the separate immutable workflow
`finance-acr-business-v1` and SDK/runtime 1.0.0. It includes generated Python and
TypeScript clients, installed offline dependencies, compiled UI, a fresh closed
Studio seed, and SHA-256 manifests. Python 3.12 on the platform in `project-manifest.json`
is required. No repository imports or registry downloads are required to run it.

All policy, division, identity and routing values are fictional DEMO configuration.
They are not approved Finance rules. Springboard and SAP are disconnected.
Draft write-back remains unresolved and disabled; final SAP posting remains
Springboard-owned. DSR is a separate future workflow.

## Start in a fresh directory

Copy this complete project directory to your chosen location. Inspect port ownership
with `lsof -nP -iTCP -sTCP:LISTEN`. From the project directory:

The signed seed includes its audit journal. The launcher must use the same external store key provider as the build. Configure it through your approved local environment before starting Studio. Never bundle the key or copy a database without its matching journal.

```sh
python3.12 bootstrap.py --environment .venv --workspace workspace
.venv/bin/python launch.py --workspace workspace --workspace-mode business --studio-port 8853 --desk-port 8854
```

Keep the ordinary foreground session open. Studio is at http://127.0.0.1:8853/ and
Desk at http://127.0.0.1:8854/. Use the console's process-local author, reviewer,
observer or supervisor code to sign in explicitly. Never persist these codes.
Ctrl-C stops both owned children. No background service or OS persistence is used.
A managed tool session may end between turns; the launcher cannot guarantee its
controlling session's lifetime.

## Complete the local lifecycle

1. Sign in as author. Explicitly load the fictional dossier example. Inspect its
   structured change lines and matching pipe-delimited source document. Example
   loading sets source time once; later viewing/submission does not refresh facts.
2. Register the source snapshot, then explicitly request an assessment. The Desk
   stores each mutation's original key and payload before dispatch.
3. Inspect OPA routing, source citations, per-change arithmetic, reference results,
   freshness, policy digest, route/return draft and specialist note.
4. Reopen the saved assessment after a pause. Reads never resubmit.
5. Sign in as the separate reviewer. Read the exact packet, enter a reason and
   approve the proposal or reject the assessment. Approving a return is distinct
   from rejecting an assessment; rejection creates no approved disposition.
6. Return as author and claim the completed approved local disposition. Repeated
   consumption is repeat-safe. This is not Springboard approval or SAP posting.
7. Explicitly change material source facts with the expected generation and reason.
   Old pending approvals/publications/claims lose current eligibility. Historical
   records and exact replay acknowledgements remain available. Submit a new
   assessment explicitly; registration alone does not execute one.
8. Use the local downstream simulator to record source status examples, including
   correction/resubmission and externally observed approval/posting outcomes.
   It never invokes another system. Reconcile cursor expiry explicitly.
9. Use the supervisor identity for assignment. SLA and risk remain not configured;
   elapsed age and disposition counts are observations, not approved business KPIs.

See BUSINESS.md for the exact bounded document grammar, illustrative rules,
independent expected values and unsupported cases. The rehearsal/ directory has
case cards, facilitator guidance and blank human feedback. Human usability and
Finance acceptance remain unmeasured until an actual rehearsal.

## Recovery and release boundaries

Unknown acknowledgements remain unknown. Inspect the recorded intent, then replay
only its original body and key through the explicit recovery action. Closing a
screen or timing out while observing never cancels execution. Submission
idempotency does not promise exactly-once application side effects.

Case generation, source revision, rule version, software release and assessment
identity are separate. New software publication alone does not alter source facts.
The generated/ directory binds to the published release in this project's seed.
`prepare.py` can compare an explicitly selected candidate to an explicit baseline
and write a new client directory; it never adopts and refuses breaking changes.
Runtime business execution additionally requires its reviewed evaluator/policy pin.

Do not adopt this incompatible workflow into a legacy finance-acr-review Desk
workspace. Keep the older project/database and this new workspace separate. Legacy
examples and the original v1→v2 demonstration remain in their retained project.
Migration tests use disposable copies, not user databases.

The source/ directory is for inspection. Actual package-only checks remove it to
prove the installed artifacts suffice. Verification status and limitations belong
to the accompanying engineering handoff; startup/rendering alone is not a full
browser, accessibility or Finance acceptance result.
