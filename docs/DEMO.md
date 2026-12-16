# A pricing decision in 15 minutes

Opening line — “A requester gives us a pricing reference. We can show who approved the rules, which facts a reviewer saw and whether a result was saved. Today’s data, identities and model are synthetic. Everything runs on this computer.”

## Before sharing a screen

On the VM use the verified Linux checkout. Start in its root using a private terminal. The command below starts the local seeded server. The secure random key lasts only for this disposable process.

```bash
STUDIO_STORE_MAC_KEY="$(.venv/bin/python -c 'import secrets; print(secrets.token_hex(32))')" \
  .venv/bin/workflow-studio dev --seeded --ui-directory studio-ui/dist --port 8788
```

If the port is occupied, use a fresh free loopback port and update the address accordingly. Keep the existing process intact. At http://127.0.0.1:8788 use **Switch fixture identity** in four separate browser profiles. Assign analyst, release-owner, requester and reviewer. Give each person only their own temporary code. Private windows can share cookies. Check the role label before every action.

Have an independent colleague ready to activate and review. A solo presenter may illustrate the four synthetic roles in isolated profiles, with that limitation stated. No network, registry installation, cloud access, payment or ERP posting is part of the presentation.

## Part A. Pricing change review

The local Studio uses SQLite and one replica. The model is scripted and all records are synthetic. A restart with a fresh workspace resets the example. No SAP connection is used. A developer can inspect the API reference and the result contract in API & SDK.

| Time | Role | Action and point to make |
|---|---|---|
| 0–2 min | Presenter | Use the opening line. Show a pricing change reaching a person who can see evidence and return an issue. |
| 2–5 min | Analyst | **Builder → New workflow → Pricing change review (version 2)**. Select **Extract from documents (AI-proposed)** and **Summarise the findings** (draft). Name it Pricing desk with ID `pricing-v2-desk`. Choose **Create draft** and **Run cases** in **Example cases**. Review the proposed routes and summary. Confirm only after the expected outcomes pass, then **Submit for activation**. |
| 5–7 min | Release owner | Open Pricing desk in the other profile. Check **Release for activation**, cases and version. **Activate** after review. Highlight the distinction between changing a draft and activating a version. |
| 7–10 min | Requester and reviewer | In **Run history → Pricing requests, version 2**, select Pricing desk and send the routine ID below. In **Review inbox**, select the request, inspect its source and recommended route and **Approve** only if current and appropriate. Refresh the requester panel to show the decision. |
| 10–13 min | Requester and reviewer | Send the second ID. Refresh the review inbox. Compare the $150 request to the $162 extracted amount. Point to the disagreement and the **AI draft** label. Enter the return reason below and **Return**. Refresh as requester. |
| 13–15 min | Analyst | In **Run history → Show pricing run history**, expand both runs. Point to **Save** completed for approval and skipped for return. Close with the next decision for Finance, which is whether the evidence and review roles meet its needs. |

Routine request

```text
SYN-ACR-2b72b98a9654df048283
```

Document discrepancy

```text
SYN-ACR-dd397a1a6e2c69d50277
```

Return reason — The extracted value differs from the request. Please reconcile it with the attachment.

## Optional exercises with fresh fixture profiles

## Part B. The supplier onboarding review

### B1. Build it as the analyst

Open **Builder → New workflow** and select **Supplier onboarding review**. Enter a fictional workflow name and ID and choose **Create draft**. Name the blocks, and turn the optional AI brief on or off. Say what the type does: it reads a fictional supplier registry, recommends a route, drafts a brief, and a person decides.

Under **Example cases**, read the six starter cases. Choose **Run cases**. Four recommend standard or enhanced review and are approved, and two recommend returning for missing documents and are returned. Read the **Plain-language summary**, select **I have read the summary and it does what I meant**, and choose **Submit for activation**.

### B2. Activate it as the release owner

In the release owner's window, open **API & SDK**, and under **Workflow settings** choose the supplier workflow's display name from **Saved workflows**. Return to **Builder**. Read its summary, access and case results, and choose **Activate**.

### B3. Request and decide as the requester and the reviewer

As the requester choose the supplier record **Demo Supplier One**, enter an **Annual spend (whole USD)** of 24999, and submit the supplier onboarding review request. Its recommended route is standard review. As the reviewer open the packet, read the evidence and the labelled AI draft, enter a reason, and choose **Approve packet**.

As the requester start a new request with **Demo Supplier Three** and any spend. Its documents are incomplete, so the recommended route is return for missing documents. As the reviewer, read the packet, enter a reason, and choose **Return packet**. The reviewer can choose a different outcome from the one the rule recommended; point this out. Show that the requester sees the reason.

## Part C. The rule owner

Say that rules are written by a rule owner, never by the analyst, and approved by a second person. As the rule owner open **Builder → Browse rules** and choose **Create rule**. Set **Visibility** to **Shared with the team**, then use **Save draft**, **Test examples** and **Publish rule version**. Tell the release owner which rule and version to read. As the release owner open **Browse rules**, read the shared version, and choose **Approve this version** and then **Confirm approval**. Say that the rule owner could not have approved their own version.

## Recovery and close

If the packet is stale, check again and read changed facts before deciding. If a submission is uncertain, refresh status using its original reference. Never send a duplicate to speed up the demo. If a draft or release already exists, resume it or restart a fresh disposable workspace. Avoid a live reinstall during the meeting. If recovery takes more than a minute, explain the expected outcome and pause the exercise.

The six-field approval contains the request ID, resubmission, route, approval level, findings and packet digest. The returned request has a reason and no approved result. The optional invoice example illustrates five-cent tolerance, excess quantity and missing receipt rules. It never moves money. No claims about a live model, Azure sign-in, real policies, audit certification, measured savings or user acceptance are supported by the demo.

End with Ctrl-C in the private terminal. Confirm the port closes and close the demonstration profiles. Restart with a fresh workspace for another run.
