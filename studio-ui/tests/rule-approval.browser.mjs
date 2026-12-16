import assert from "node:assert/strict";
import { otherDraft } from "../../scripts/dx_ui_fixtures.mjs";
import { browserTest, origin } from "./pricing-request-fixtures.mjs";

const id = "ticket-queue";
const label = "Choose a ticket queue";
const digest = "3".repeat(64);
const definition = {
  id,
  label,
  description: "Routes synthetic tickets.",
  evaluator: "workflow-studio.eval/1",
  inputs: [],
  output_fields: [],
  cases: [],
};
const frozen = { id, version: 2, digest, definition };
const path = "/api/logic/definitions/" + id;

await browserTest(async (newPage) => {
  async function open(
    subject,
    permissions,
    { author = false, shared = true, refusal } = {},
  ) {
    let entry = {
      logic_id: id,
      version: 2,
      digest,
      status: "unapproved",
      approved_at: null,
      approved_by: null,
    };
    const writes = [];
    const { page, errors } = await newPage(
      subject,
      permissions,
      (request, url) => {
        if (url === "/api/workflows") return { json: [otherDraft] };
        if (url === "/api/logic/definitions")
          return {
            json: [
              {
                id,
                version: 2,
                digest,
                label,
                workflow_id: shared ? null : otherDraft.spec.id,
                visibility: shared ? "shared" : "private",
              },
            ],
          };
        if (url === path + "/versions") return { json: [frozen] };
        if (url === path + "/usage") return { json: [] };
        if (url === "/api/logic/approvals")
          return { json: [{ ...entry, is_author: author, shared }] };
        if (url.startsWith("/api/logic/") && request.method() !== "GET") {
          writes.push({ url, body: request.postDataJSON() });
          assert.equal(url, path + "/versions/2/approval");
          if (refusal)
            return { status: refusal[0], json: { code: refusal[1] } };
          entry = {
            ...entry,
            status: "approved",
            approved_at: "2026-11-02T10:12:13Z",
            approved_by: subject,
          };
          return { json: entry };
        }
      },
    );
    page.setDefaultTimeout(4500);
    await page.goto(origin + "/#/workflows/" + otherDraft.spec.id);
    await page.getByRole("button", { name: "Browse rules" }).click();
    const dialog = page.getByRole("dialog", { name: "Custom logic" });
    await dialog.getByLabel("Rule", { exact: true }).selectOption(id);
    await dialog.getByText("Waiting for approval", { exact: true }).waitFor();
    return { page, dialog, writes, errors };
  }

  async function approve(dialog, writes) {
    await dialog.getByRole("button", { name: "Approve this version" }).click();
    await dialog
      .getByText("Approve Choose a ticket queue, version 2?")
      .waitFor();
    assert.equal(writes.length, 0);
    await dialog.getByRole("button", { name: "Confirm approval" }).click();
  }

  for (const refusal of [
    undefined,
    [
      403,
      "independent_approver_required",
      "A different person must approve this version.",
    ],
    [
      409,
      "rule_approval_mismatch",
      "Reload and read this rule version again before approving it.",
    ],
    [404, "unavailable", "This rule version is no longer available to you."],
  ]) {
    const { page, dialog, writes, errors } = await open(
      "release-owner",
      ["read", "approve_tool"],
      { refusal },
    );
    assert.equal(
      await dialog.getByRole("button", { name: "Create rule" }).count(),
      0,
    );
    await approve(dialog, writes);
    if (refusal)
      await dialog.getByRole("alert").filter({ hasText: refusal[2] }).waitFor();
    else {
      await dialog
        .getByText("Approved by a second person · 2026-11-02 10:12:13 UTC", {
          exact: true,
        })
        .waitFor();
      assert.equal(
        await dialog
          .getByRole("button", { name: "Approve this version" })
          .count(),
        0,
      );
    }
    assert.deepEqual(writes, [
      { url: path + "/versions/2/approval", body: { digest } },
    ]);
    assert.deepEqual(errors, []);
    await page.context().close();
  }

  for (const shared of [true, false]) {
    const { page, dialog, writes } = await open(
      "rule-owner",
      ["read", "author_rule", "approve_tool"],
      { author: true, shared },
    );
    await dialog
      .getByText("A different person must approve this version.", {
        exact: true,
      })
      .waitFor();
    if (!shared)
      await dialog
        .getByText("Share this rule before it can be approved.")
        .waitFor();
    await dialog.getByRole("button", { name: "Create rule" }).waitFor();
    assert.equal(
      await dialog
        .getByRole("button", { name: "Approve this version" })
        .count(),
      0,
    );
    assert.equal(
      await dialog
        .getByRole("button", { name: "Use selected version" })
        .count(),
      0,
    );
    assert.deepEqual(writes, []);
    await page.context().close();
  }

  const { dialog, writes } = await open("reviewer", ["read", "review"]);
  await dialog.getByText("Your role cannot change rules.").waitFor();
  for (const text of [
    "Create rule",
    "Edit rule draft",
    "Save draft",
    "Publish rule version",
    "Approve this version",
  ])
    assert.equal(
      await dialog.getByRole("button", { name: text, exact: true }).count(),
      0,
    );
  assert.deepEqual(writes, []);
});
