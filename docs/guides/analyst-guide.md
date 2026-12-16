# Analyst guide: build, check and submit a workflow

You build a workflow in Workflow Studio, prove with example cases that it does what you meant, and submit it. A second person activates it. This guide takes you through that once, for the two business types the Studio has today: the pricing change review and the supplier onboarding review.

**Status of this guide.** These steps use synthetic records. An independent first-time user trial is pending. Verify organizational sign-in and role assignments in the target environment. Use made-up values in every form.

## What you will do

1. Choose a certified type and start a workflow of it.
2. Build the workflow on the canvas, or name its blocks.
3. Write example cases: made-up requests with the outcome you expect.
4. Run the cases and read what happened.
5. Read the plain-language summary, and confirm that it says what you meant.
6. Submit the workflow for activation.
7. Tell the release owner which workflow to look at.

Some words have one meaning here. A **certified type** is a pattern of required and optional blocks that every workflow of that type must fit. A **block** is one step on the canvas. A **version** is a frozen copy of a workflow. **Submit for activation** freezes a version and asks for it to be activated. **Activate** means a second person makes the version runnable. A **case** is a made-up request with its expected outcome.

## Before you start

You need the **Analyst** role. The roles are separate on purpose, and a person never holds both an authoring right and a releasing right.

| Role | What it can do |
|---|---|
| Analyst | Build workflows of certified types, run cases, submit for activation |
| Rule owner | Write rule versions and test them |
| Release owner | Approve parts such as operations and rule versions, activate, suspend and restore versions |
| Requester | Submit a request to an active workflow |
| Reviewer | Approve a request or return it with a reason |
| Developer | Build from code, including workflows of no type; write rules; also submit requests |

Two limits follow from this. You cannot activate your own submission: the person who activates a version is never one of its editors, its first submitter, or the person who confirmed its cases. And an account that holds Release owner together with Analyst, Rule owner or Developer gets no Studio rights at all. If you sign in and see **No Studio role assigned**, tell the person who set up your access.

To run the Studio on your own computer, follow [the local start page](../../README.md) or ask a developer. On the hosted apps, use the address and session window your test coordinator gives you, and read [the tester guide](../reference/tester-guide.md): it says what the app is and is not, and how to report what you find. The hosted apps clear their drafts, runs and decisions whenever they restart or are redeployed.

## 1. Start a workflow

1. Open **Builder** and choose **New workflow**.
2. For the original pricing demo, select **Pricing change review** and choose **Open pricing canvas**. For a new source-based review, choose **Pricing change review (version 2)** or **Pricing change review (version 3)**, enter a fresh name and ID and choose **Create draft**. Keep the extraction step for the supplied document comparison case.
3. For a supplier or invoice review, select **Supplier onboarding review** or **Synthetic invoice discrepancy review**, enter a made-up workflow name and ID, and choose **Create draft**.

You will also see **Blank workflow**. It makes a workflow of no type, which only the Developer role may do. If you are not a developer, the Studio refuses it. Stay with a certified type.

To open a draft you saved earlier, open **API & SDK** and choose it under **Saved workflows**, then go back to **Builder**.

## 2. Build the workflow

The Studio decides which blocks you may use and how they may be joined. The palette shows only the blocks your type allows, and the server checks the whole graph against the type every time.

The original pricing review has a canvas and a list. Add the blocks with the buttons named like `Add Condition`: Condition, In-flight check, Finance rules, AI summary (draft), Review and Save result. The **Builder view** buttons, **Canvas** and **Block list**, switch between the canvas and a list of the same blocks. You can do everything from the list with the keyboard alone. In **Block list**, each block under **Blocks on the canvas** is a button, with its number of problems after its name when it has any. Choose one to open its **Block settings**. **Remove block** returns focus to the **Blocks on the canvas** heading. Use **From**, **To** and **Connect** to join blocks, **Remove** beside a connection to take it away, and **Remove block** to delete the block. Choose **Check with server** at any time. A refusal appears on the block it concerns and says the rule you broke and one way to fix it. **Undo** restores the draft as it was before your last change.

**The supplier and sales movers reviews show a fixed layout.** You name its blocks and turn its optional blocks on or off. The type supplies the connections to begin with, and you can change them within what the type allows. Each block has a group named for it, such as `Connections from Read the supplier registry`, headed **Leads to**. It lists where the block goes next. Choose the button named like `Remove connection to Choose a review route` to take one away. Then pick the next block in the box named like `Connect Read the supplier registry to` (it starts at **Choose a block**) and choose **Connect**. Where a block has more than one way out, a second box named **Way out** chooses which. (That box is read from the interface's code. The supplier and sales movers blocks seen so far have one way out each, so it did not appear.) After either action, focus returns to that box, so you can carry on from the keyboard. The server still refuses a graph the type does not accept, and a refusal appears on the block it concerns.

### What the Studio always refuses

- Anything a model wrote connected to a condition, a route, an approver, a read or a saved result. AI text is a draft, labelled as one, and never decides anything.
- A second review, or no review.
- A loop.
- A required block missing.
- A part you may not use, or one that a second person has not yet approved.

You never write code, an expression or a prompt. A rule enters a workflow only as an approved version that a rule owner wrote.

## 3. Write and run example cases

Open **Example cases**. Each case is a form: a made-up request, what the reviewer does, and the route and outcome you expect. Write at least three, and up to twelve. At least one must end in an approval and one in a return. The form reminds you to use made-up data.

For the pricing review, a good starting set is a request above the reference price that is approved, a request below it that is returned, and a request with an OPA in flight that is returned. The tester guide names the examples it supplies.

Choose **Run cases**. The Studio runs each case through your workflow on made-up data and shows the route and outcome it observed next to the one you expected. A case that fails shows both, so you can see which of the two is wrong, your expectation or your workflow. Change the case or the workflow, then run the cases again.

For an invoice comparison, check all ten supplied examples. Open the trace for a return and explain which observation drove the recommendation. A return saves no approved result. Approval records the reviewed comparison in Studio and makes no payment.

The list headed **Before you can submit** tells you what is still missing. It can say:

- Run the changed cases.
- Run the example cases for this version of the draft.
- Read and confirm the summary for these results.
- At least three cases must pass.
- At least one passing case must end in approval.
- At least one passing case must end in a return.
- Every example case must pass.

When it is empty, the Studio says **Ready to submit for activation.**

A case result belongs to the version of the draft it ran against. When you save a change, the new version has no results, and the list tells you to run the cases again. The server holds the same line as the screen: it refuses a confirmation or a submission while any case fails.

## 4. Read the summary and confirm it

The **Plain-language summary** says what the workflow reads, what the AI drafts, which rules apply, who decides and what is saved. Code writes it from the workflow's definition; no model does. It changes when you change a setting, and it does not change when you only move a block.

Read all of it. If it does not say what you meant, the workflow is wrong, not the summary. When it is right, select **I have read the summary and it does what I meant**. That records that you confirmed this version of the cases.

## 5. Submit for activation

Choose **Submit for activation**. The Studio freezes a version. A frozen version cannot be changed; to revise it you submit a new version. The page shows who submitted it and when.

Tell the release owner the workflow's display name. They read the summary, the case results and what the workflow reads and saves, and then activate it. Nothing can run until they do. You cannot do this step, whatever your other roles.

If the release owner suspends a version later, it takes no new requests and no review decisions until it is restored and activated again. Its past runs and evidence stay readable.

## 6. See what happened afterwards

When the workflow is active, a requester submits a request and a reviewer decides it. **Run history** lists the runs. Select one to see each step with its status, who decided and when, and the reason if the request was returned. AI text shows as an **AI draft**, with the name of the model that produced it. The scripted model used in the demo says so.

**Not yet:** a complete keyboard and screen-reader pass. See `docs/reference/accessibility-pass-script.md` for the scoped Orca run. A full pass remains pending and a person's own results are not recorded yet (PC-26).

## If something is refused

Read the message first. It names the block and the rule, and gives one way to fix it. If you cannot tell why, copy the message exactly into your report, with the steps that led to it. The tester guide says how to report, and what to leave out of a report.

See [the SDK guide](sdk-guide.md) if you want to do the same journey from code: it takes a workflow of a certified type from its first draft to a submission with commands, and a release owner can activate it the same way.
