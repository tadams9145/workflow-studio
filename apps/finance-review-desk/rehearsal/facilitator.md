# Facilitator script

## Setup

Assign one person each to analyst and independent COE reviewer. If one participant plays both roles, use separate fixture identities and record the role switch on the feedback sheet. Assign an observer to capture exact wording, where participants look for evidence, and any assistance they request. Keep fixture codes on the host console and use fictional data throughout.

For a hands-on run, use a new workspace from the packaged seed. Follow the project’s `LAUNCHER.md` to start Studio and Desk in the foreground on verified unused loopback ports. Have the active v1 Desk and the v2 candidate workflow ready in the same workspace. Follow `EVOLUTION.md` when the exercise calls for publishing, generating, and adopting v2. Keep the original `generated/` client and the same workspace throughout. If a hands-on run is unavailable, use the case cards as a tabletop exercise and record that format on the feedback sheet. Allow participants to say what they would look for on each screen.

## Opening prompt

“You’re reviewing fictional ACRs for the COE. Work as you normally would and say what you expect before acting. The Desk records a local COE disposition. Springboard and SAP are disconnected. I’ll ask what you would need to trust or act on each outcome.”

## Run the cases

1. Give the analyst the **Continue** card. Ask them to confirm the ACR ID, revision and agreement ID, submit the assessment, and pause before review. Ask the analyst how they know a separate reviewer must decide. Leave this v1 assessment pending for the release exercise.
2. Give the participants the **Return** and **Reject** cards in turn. Let the reviewer choose and explain a decision before prompting. If the reviewer chooses a different action, record their reasoning and use a fresh assessment to demonstrate the intended branch. On approval, have the analyst use **Save local disposition**, reopen, and check that a repeated save shows the same record. On rejection, ask them to find the reason and whether a local disposition is available.
3. Give the analyst the **Stale source** card. Ask what they would do next and which source information they need. If the case is blocked, ask where they found the cause and whether they can send it for review or save a disposition.
4. Publish v2 in Studio in the same workspace. Before generating or adopting v2, ask which release Studio just published and which release Desk will use for a new request. Have the analyst find both labels. Review the v1-to-v2 comparison, generate into a new directory with explicit acknowledgment, then stop and restart the launcher with the explicit adoption flags. Keep the same Desk database.
5. Give the participants the **Release change** card. Ask the reviewer to open the pending v1 packet from step 1, confirm which version governs it and make a decision with a reason. If approved, have the analyst save the old v1 disposition. Have the analyst create a new assessment for the same ACR and compare the v2 packet to the old v1 packet. Restart with the v2 pin and ask participants to find both assessments again.
6. Ask participants to locate operational events and the verified evidence receipts for an approved result. Ask what each tells them and which IDs they would cite if another reviewer asked how the result was produced. Record their words before showing the rubric.

## Debrief questions

- What do “recommendation,” “decision,” “local disposition,” and “publication receipt” mean in your work? What wording would you change?
- What evidence must be present to assess a confirmed ACR revision? Which source, timestamp, finding, guideline version, reviewer or decision details are necessary to act? Who checks source freshness?
- Who can submit, independently decide, save the local disposition, and handle a return? What should happen if the person available to review is also the submitter?
- When is it appropriate to approve a return? When should a reviewer reject the packet? Who follows up in either case?
- If the app cannot confirm a request or decision write, what would you do? What would help you distinguish replaying the original intent from creating a reassessment?
- How can you tell which release governs a new submission, a pending review, and a saved disposition? Who should accept behavior changes before adoption?
- Which evidence would you rely on for an audit? What would a timeline of events help you investigate?

Stop any hosts started for the session and confirm they exited. Record participant decisions, observed timings and follow-up owners on the feedback sheet during the session.
