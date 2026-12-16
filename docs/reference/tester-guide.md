# Workflow Studio sandbox tester guide

Use the UAT app to see whether you can build, check, submit, activate, request
and review a workflow, and whether each handoff makes sense. Pricing review
version 2 is the primary pricing tester journey. Use the supplied synthetic
examples for pricing, supplier onboarding and sales movers review.

## Before you start

Use the UAT address and session window the test coordinator shares with you.
Connect from the corporate network or approved corporate remote access. Use
your own browser profile and sign in with your assigned work account. On a
shared device, start a fresh private window and check which account is shown.
When you finish, close all private windows before the next tester signs in.
If you cannot get in or your assigned controls are missing, tell the coordinator.

The app uses synthetic data, fixture sources and a scripted model. Use the
supplied examples and fictional values in forms and free text. Reviews save
decisions inside the sandbox. They send nothing to live systems.

## Follow the handoffs

| Role | What to do |
| --- | --- |
| Analyst | In **Builder**, choose **New workflow** and follow the instructions below for your assigned journey. Use **Run cases** with the synthetic examples. When they pass, read and confirm the summary, choose **Submit for activation**, and give the Release owner and Requester the workflow's display name. |
| Rule owner | If assigned the guideline exercise, open **Browse rules** and follow the CSV steps below. Tell the Release owner which rule and version to review. |
| Release owner | In the rule exercise, open **Browse rules**, read the shared version someone else published, and use **Approve this version** and **Confirm approval** if it is correct. For a submitted workflow, read the case evidence and summary, then **Activate** it if the evidence supports it. |
| Requester | Open the active workflow, submit a synthetic request using the supplied example, and check its status. |
| Reviewer | Open the waiting request in the review inbox and read its evidence and recommended route. A packet with an **Exact proposal** section (pricing version 1, supplier onboarding and sales movers) needs a **Decision reason** for either decision. Choose **Approve packet** to approve. To return it, choose **Return** on the pricing request, or **Return packet** on the supplier and sales movers requests. A request listed under **Pricing reviews (version 2)** works differently: follow the pricing version 2 paragraph below. The requester and reviewer must be different people. |
| Developer | If assigned the SDK or exported-client exercise, follow the coordinator's local Studio instructions. Hosted sandbox sign-in is for people in a browser. SDK and exported clients use the local Studio for this exercise. |

Use separate people for the roles where available. For a two-person journey,
one person holds Analyst, Rule owner, Developer and Reviewer. The other
holds Release owner and Requester. Combining Release owner with Analyst,
Rule owner or Developer gives that account no Studio rights. If assigned the
no-role check, sign in and look for **No Studio role assigned**. If sign-in
stops before Studio opens, report that to the coordinator so they know which
part of the check you reached.

**Pricing version 2 reviews.** As Analyst, choose **New workflow** in **Builder**,
then select **Pricing change review (version 2)**. Select
**Extract from documents (AI-proposed)** and **Summarise the findings (draft)**
for the supplied journey. Enter a fictional **Workflow name** and **Workflow ID**,
then choose **Create draft**. In **Example cases**, use the coordinator's examples,
choose **Run cases**, and review the results. When the cases pass, choose
**I have read the summary and it does what I meant**, then **Submit for activation**.
Give the Release owner and Requester the workflow name.

As Release owner, open the Analyst's workflow from **Saved workflows** in
**API & SDK**, return to **Builder**, read the submitted case evidence and
summary, and choose **Activate** if the evidence supports it.

As Requester, open **Run history**, finds **Pricing requests (version 2)**, chooses
the **Workflow**, enters a synthetic **Source request ID** the coordinator
supplies, and chooses **Send for review**. **Your pricing requests** lists each
one. A Reviewer opens **Review inbox**, finds **Pricing reviews (version 2)**, and
opens the request. Read **Findings**, **Source values beside extracted values**,
**Checks**, the AI draft and the attachments. Use these decision controls:

- The buttons are **Approve** and **Return**, with a box labelled **Reason for
  return**.
- **Return** stays disabled until you type a reason. **Approve** with the reason
  box empty approves at once.
- If a reason is typed and you choose **Approve**, the Studio asks first:
  "Approving will discard the return reason." Choose **Keep editing** to go back
  with your reason still in the box, or **Approve and discard reason** to approve.
  The reason is not recorded with an approval.
- If the packet shows **I confirm that I did not raise this request.**, tick it
  before either button works.
- Studio answers with "Decision saved: approved." or "Decision saved: returned."
- The Requester sees an approved request as approved, and a returned one with
  **Return reason:** and the reason. A returned request has no saved result.
- The Studio reads the source again if the evidence has aged. While "The source
  evidence is too old. Reading the source again." is shown, both buttons are off.
  Choose **Check for refreshed evidence**.
- If the source has changed since the request was sent, **Source evidence
  changed** appears, with a **Changed source values** table. Each row names the
  item and field, with its **Before** value and its **Current** value. Read it
  before you decide.
- A decision on a packet that is out of date is refused with "The source changed
  when it was read again. Review the current packet." and nothing is saved. The
  packet is read again and the confirmation box is cleared, so read it, tick the
  box if it is shown, and decide again.
- "This review expired before a decision." means no decision is possible. Ask the
  Requester to send it again.
- The person who raised a request cannot decide it. The packet shows no decision
  controls and says "Another reviewer must decide this request."

When request retention is configured, **Your pricing requests** can show
**removed after its retention period**. Studio removes the finished run,
review packet, saved result and attachment pin. The source request ID and
consumed request key remain in the admission and idempotency records, which
prevent another run for the same source request and source resubmission.
Access records follow their own retention period.

**Pricing canvas.** For an assigned version 1 exercise, in **New workflow**, select **Pricing change review**, then
choose **Open pricing canvas**. On an empty canvas add Condition, In-flight check,
Finance rules, AI summary (draft), Review and Save result with the buttons named like `Add Condition`.
To work without the canvas, choose **Block list** under **Builder view**. Each
block under **Blocks on the canvas** is a button that opens its **Block settings**.
Select **Is an OPA in flight?** and use **Connect** to link its Yes branch to
**Check in-flight OPA** and its No branch to **Evaluate cited changes**. Connect
**Check in-flight OPA** to **Evaluate cited changes**. Continue from there to
**Draft a request summary**, then **Review the exact proposal**, then
**Publish the approved proposal**.
Choose **Check with server**, resolve any marked problems and **Save draft**.
In **Example cases**, check the sample values and expected outcomes.

**Supplier canvas.** In **New workflow**, select **Supplier onboarding review**.
Enter a fictional workflow name and ID, choose
**Create draft**, and name the blocks and add or remove optional blocks as the
type allows. The baseline builder supplies their connections. Try changing one:
in the group for a block, such as `Connections from Read the supplier registry`,
choose the button named like `Remove connection to Choose a review route`. Then pick the
block again in the box named like `Connect Read the supplier registry to`, starting
at **Choose a block**, and choose **Connect**. Record which action you tried and what the screen showed.

**Sales movers canvas.** In **New workflow**, select **Sales movers review**,
enter a fictional workflow name and ID, and choose **Create draft**. Choose
**Run cases**. The four supplied examples are `ties-by-product-key`,
`mapping-on-report-date`, `withheld-values-accepted` and `benchmark-differs`,
and all four should pass. Read the summary, select **I have read the summary and
it does what I meant**, and choose **Submit for activation**. The Analyst cannot
activate it.

**Finding a saved workflow.** If pricing opens when you need supplier onboarding,
open **API & SDK**. Under **Workflow settings**, choose the display name the
Analyst shared from **Saved workflows**, then return to **Builder**. The Release
owner can now inspect the submitted version, and the Requester can use the
request form after activation.

**Opening the rule editor.** A Rule owner working alone can open **Browse rules**
from **Builder**. If you also hold Analyst and Developer, save your current work
first. In **New workflow**, select **Blank workflow**, give it a fictional name
and ID, and choose **Create draft**. In its **Builder**, open the step library
if it is hidden and choose **Custom logic** under **Flow control**. Use this
draft for the rule exercise. Return to the supplier workflow using **Saved workflows**.

**Pricing guideline exercise**

1. As Rule owner, choose **Browse rules** then **Import guideline CSV**. Give the rule a name you can share. Choose **Load synthetic table** to start with fictional rows and independent test examples.
2. Review the preview and choose **Save draft**, **Test examples**, then **Publish rule version**. The first published version waits for approval.
3. Choose **Back to versions**, **Edit rule draft**, then **Load revised synthetic table**. To exercise the file import, copy the text from **Guideline CSV text** into a UTF-8 `.csv` file, change a finding, select the file in **Guideline CSV file**, and choose **Preview CSV**. Verify the differences, then save, test and publish the new version.
4. As a different person with the Release owner role, open **Browse rules** and select the shared rule and its latest version. Read **Guideline differences** before choosing **Approve this version** and **Confirm approval**. Check that the earlier version has its own approval status.

Use one table per UTF-8 CSV, at most 16 KiB and 40 rules. Use the header

```csv
rule_id,left,operator,right,route,finding
price.below-floor,requested_price,lt,floor_price,senior-review,Requested price is below the floor.
document.currency-differs,document_currency,ne,requested_currency,return-to-preparer,Document currency differs from the request.
line.change-type,change_type,not_in,supply|machine|documented,return-to-preparer,The change type is outside the guideline.
```

- Give each rule a stable, unique lowercase ID. Put quotes around cells that contain commas.
- Price inputs are `requested_price`, `current_price`, `floor_price`, `machine_price`, `machine_rate`, `submitted_price` and `document_price`. Compare them to another price input or to a decimal such as `0.00`, using `eq`, `ne`, `lt`, `le`, `gt` or `ge`.
- Boolean inputs are `end_date_changed`, `raiser_authorized` and `required_document_present`. Compare them to another Boolean input, `TRUE` or `FALSE`, using `eq` or `ne`.
- Compare `requested_currency` and `document_currency` to each other or to a three-letter uppercase currency code, using `eq` or `ne`. Compare `change_type` to a case-sensitive source identifier such as `machine`. Compare `document_price_status` to `value`, `pending` or `non_numeric`. For these text inputs, `in` and `not_in` accept up to eight distinct literal values separated by `|`. A table with many text checks can reach the evaluator's expression limit before 40 rows.
- Use a route of `standard-review`, `senior-review` or `return-to-preparer`. Write the reason a reviewer should see in `finding`.
- Studio reads `submitted_price` only from request facts. It reads `document_price`, `document_currency` and `document_price_status` only from AI-proposed facts. All other inputs are source facts. An AI-assisted check can add a finding. When it adds none, it is unverified.
- For a table you write yourself, add independent examples in **Examples** before publishing. Cover each rule ID and an unknown ID. In a price example set `left_price` and `right_price`. In a Boolean example set `left_flag` and `right_flag`. Use `0.00` and `false` for unused price and Boolean fields. For a text input, set `left_text`. Also set `right_text` when the CSV names a second fact. Expect `matched` and the route. An unmatched check uses `standard-review`.

**Sales movers journey.** The data is synthetic and no model is used. Two
supplied dates show the two kinds of result.

1. As Release owner, open **API & SDK**, choose the Analyst's workflow under
   **Saved workflows**, return to **Builder**, read the case evidence and
   **Activate** it. If it is not listed, reload the page.
2. As Requester, find the workflow the same way, so that **Builder** shows its
   request form. Choose **Report date (synthetic data)** `Tue 3 March 2026` and
   **Submit sales movers review request**. The status says **Awaiting review**,
   shows the run ID and the time by which a reviewer must decide, and offers
   **Refresh status**, **Open run history** and **Start a new request**. Choose
   **Start a new request** and send `Thu 5 March 2026` the same way.
3. As Reviewer, open **Review inbox**. Each waiting request shows its
   `report_date` on its card, so open the one you want. The packet lists its
   fields by name. `top_movers` is a table that starts with
   `rank` and lists the ten movers in rank order. **Exact value as recorded**
   under it shows the same list as the Studio saved it.
4. For **Tue 3 March 2026**, check these:

   | Field | Expect | In business terms |
   | --- | --- | --- |
   | `route` | `ready_to_issue` | Ready to issue |
   | `benchmark_check` | `matches` | The movers match the published benchmark |
   | `reconciliation` | `balanced` | The ten movers and the rest add up to the group total |
   | `withheld_check` | `none` | No value is withheld, and `withheld_values` is empty |
   | `group_total_change` and `benchmark_total_change` | 540 and 540 | The group moved by 540, and the benchmark says 540 |
   | Ranks 1 and 2 | `AO-102` at -600 and `AO-106` at +600 | A tie in size. The product key puts `AO-102` first |
   | `totals` | `top_ten_change` 550, `remainder_change` -10, `remainder_count` 4, `unattributed_change` 0, `unchanged_count` 0 | The top ten moved 550, and the other four products moved -10 between them |

   Enter a **Decision reason** and choose **Approve packet**.
5. For **Thu 5 March 2026**, check these:

   | Field | Expect | In business terms |
   | --- | --- | --- |
   | `route` | `check_findings` | Check the findings before issuing |
   | `benchmark_check` | `matches` | The movers match the published benchmark |
   | `reconciliation` | `withheld_values` | The gap to the group total is explained by the withheld values |
   | `withheld_check` | `missing_and_masked` | One value is missing and one is masked |
   | `withheld_values` | `AO-107` with status `missing` and `AO-109` with status `masked` | The two products whose values the source did not give |
   | `group_total_change` and `benchmark_total_change` | 620 and 620 | The group moved by 620, and the benchmark says 620 |
   | `totals` | `top_ten_change` 555, `remainder_change` 25, `remainder_count` 2, `unattributed_change` 40, `unchanged_count` 1 | 555 and 25 are attributed to products, and 40 is not |
   | Ranks 1 to 10 | `AO-108` +440, `AO-103` +330, `AO-110` -305, `AO-113` -260, `AO-101` +210, `AO-114` +185, `AO-105` -160, `AO-112` +120, `AO-102` -95, `AO-115` +90 | The ten largest moves up or down |

   Choose **Return packet** with the reason box empty and check that it is refused
   with "Enter a reason before recording a decision." Then enter a fictional
   reason and choose **Return packet**. The supplied case for this date expects an
   approval, so an approval is also a fair test. This journey asks for a return so
   that you see both outcomes.
6. As Requester, choose **Refresh status** on each request. The 3 March request
   says **Approved**. Its decision reason is not shown on the status. The 5 March
   request says **Returned** and shows **Return reason** with the exact reason you
   entered. In **Run history**, the approved run has a saved result and the
   returned run has none. Under a run, **Open review packet** shows the exact
   packet and reason.

**Recovering a request after a reload.** A reload clears the request form, but the
request Studio accepted is not lost, and sending it again would make a second
one. Open **Run history**. Each run is listed by its workflow name and run ID,
with its status, and the status you saw on the form showed the same run ID.
Select that run. It shows the same status and, for a returned request, the
reason. Choose **Refresh** in **Run history** if it is not listed yet.

## Resets and what the results mean

Every restart or redeployment clears the app's saved drafts, runs and
decisions. The coordinator will share the agreed redeployment windows.
Updates go to the dev app for checks first. Complete your handoffs and send
any observations before the next agreed UAT redeployment. If the app resets mid-session,
restart the journey with the supplied examples.

This is a usability session ahead of formal Release 1 acceptance in the test
environment. Request deadlines and routing thresholds are demo settings.
The sandbox uses temporary SQLite storage and browser sign-in. The session
provides no evidence for PostgreSQL durability, broker behavior, client token
sign-in, real model behavior or live source integrations.

## If you use a keyboard or screen reader

You are welcome to test with the keyboard alone or with a screen reader. The written script is `docs/reference/accessibility-pass-script.md`. One scoped Orca run has been recorded and a person's own full pass has not, so say which keyboard, browser and screen reader you used, and report anything that reads or behaves oddly. In an earlier pricing version 2 packet replay at `7cf242a`, **Approving** followed the changed values by 14 ms. At `5cc6845`, Orca completed the unsaved approval, before and current values, and refusal with no trailing busy message in the headless replay. Speech Dispatcher and a null audio sink recorded completion. Read the **Changed source values** table to verify both values. On **Releases**, the spoken summary after you choose a workflow was not always heard. The version facts are also spoken on the button.

The pricing Builder’s **Release for activation** panel fit at 390 and 320 CSS pixels in a headless Chromium check with long, persisted synthetic case names. At 320 pixels, **Passed** can wrap under **Result**. The accessibility script records the tested revision and scope.

## Report an observation

Send it to the test coordinator through the channel they gave you. Include
the workflow type, your role, the screen and action, the steps to reproduce,
what you expected, what happened, and whether you could continue. Mention a
known reset or redeployment if it affected the result. The coordinator will
route the finding to the team.

Describe the steps using generic labels such as “the example request.” Leave
out customer data, names, email addresses, app addresses, environment and
record identifiers, credentials and tokens. Use plain text in place of raw
logs or screenshots that could reveal those values.
