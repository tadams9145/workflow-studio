# Finance Review Desk frontend

The React frontend is the local analyst and COE reviewer interface for the synthetic Finance Desk. It uses the same-origin `/desk` API and serves compiled assets with the packaged backend. Start the desk using the host instructions in the parent project. Obtain fixture access codes from the host bootstrap output and enter one in the desk. Codes are held only in the active form and cleared after submission. The browser stores neither credentials nor access codes.

## Rehearse the desk

1. Sign in as an analyst and check **Active release for new requests**. **Desk release history** shows the active and retained versions with their immutable identifiers. Publishing in Studio makes a release available. An operator adopts it separately at Desk startup.
2. Open an ACR and check its ID, revision and agreement before confirming **Request assessment**. The Desk records the release when it accepts the request. The record's **Assessment release** stays with it through review, completion and replay.
3. Use **Refresh assessment** to reopen a run and its review packet. Load verified receipts under **Source evidence**. Execution diagnostics and the saved event feed have their own disclosures.
4. Switch to a different fixture identity with COE review permission. Open the packet under **COE review**, enter a reason, then approve the exact recommendation or reject the assessment. Approving a return asks for changes. Rejecting ends the run without a disposition.
5. After an approved run completes, select **Save local disposition**. Reopen the record in **Saved dispositions** to see the exact result and its publication receipt. Springboard and SAP are disconnected.
6. After a restart, sign in again and reopen the saved assessment from the queue or its link. An unknown acknowledgement can be replayed with the original inputs and key. A reassessment is a new linked request using the active release. Event reconnect continues from the saved checkpoint. An expired checkpoint requires **Reconcile events**.

Search filters and unsent review drafts stay in memory while navigating as the same identity. An identity change clears the workspace. Confirmed intents and review decisions are recovered through the desk API. The UI uses UTC and its own local stylesheet derived from the Workflow Studio design tokens so the packaged app has no Studio UI runtime dependency. Radix owns modal focus containment. The desk uses native lists, buttons, links, text fields and disclosures.

## Local checks

Run the package's `typecheck` and `build` scripts with the provisioned local dependencies. The production build belongs in an isolated output directory. Presentation and static component tests can be bundled with the local esbuild binary and run with Node's test runner.

```sh
check_dir=$(mktemp -d)
./node_modules/.bin/esbuild src/*.test.ts* --bundle --platform=node --format=cjs --jsx=automatic --outdir="$check_dir" --out-extension:.js=.cjs
node --test "$check_dir"/*.test.cjs
```

## Business workspace

The host selects `finance-acr-business-v1` explicitly. Sign in as the specialist,
choose **New dossier**, then **Load synthetic example** to populate the bounded
fictional source and its current UTC timestamp. Save it and explicitly request
assessment. Change lines and their source document text can also be entered and
checked independently. Use **Update source dossier** for a changed generation.

Open the assessment as the independent reviewer to see the rule findings,
calculations, source citations and exact proposal. Record a reason when approving
its continue or return recommendation, or when rejecting the assessment. An
approved disposition can be saved locally by the specialist. Use case history to
inspect superseded generations and **Unconfirmed requests** to replay original
writes. The downstream panel shows synthetic events and read-only reconciliation.
Use a supervisor fixture to assign cases from the demo role list. The workspace
leaves SLA and risk unconfigured.
