import assert from "node:assert/strict";
import {
  browserTest,
  packetFor,
  runId,
  time,
} from "./pricing-request-fixtures.mjs";

const origin = "http://127.0.0.1:8807";
const pricingRun = `pr2-${"a".repeat(32)}`;
const priorRun = {
  id: runId(1),
  workflow_name: "Synthetic version 1 pricing run",
  version: 1,
  status: "awaiting_review",
  created_at: time,
};
const exact = (scope, value) => scope.getByText(value, { exact: true });

await browserTest(
  async (newPage) => {
    for (const mode of ["empty", "version 2 only", "mixed"]) {
      const older = mode === "mixed";
      const versionTwo = mode !== "empty";
      const lists = {
        "/api/runs": older ? [priorRun] : [],
        "/api/reviews": older ? [packetFor(1)] : [],
        "/api/pricing-review/v2/inbox": versionTwo
          ? [
              {
                id: pricingRun,
                request_id: "synthetic-review",
                resubmission: 1,
                route: { id: "standard", label: "Standard review" },
                created_at: time,
              },
            ]
          : [],
        "/api/pricing-review/v2/requests": versionTwo
          ? [
              {
                reference: `adm-${"b".repeat(32)}`,
                request_id: "synthetic-review",
                state: "admitted",
                existing: false,
                run_id: pricingRun,
                run_status: "in_review",
              },
            ]
          : [],
        "/api/pricing-review/v2/workflows": versionTwo
          ? [
              {
                workflow_id: "synthetic-pricing-v2",
                name: "Synthetic pricing version 2",
                release_id: `rel_${"c".repeat(24)}`,
              },
            ]
          : [],
      };
      const read = (_request, path) =>
        Object.hasOwn(lists, path) ? { json: lists[path] } : undefined;
      const requester = await newPage("requester", ["read", "submit"], read);
      const reviewer = await newPage("reviewer", ["read", "review"], read);

      await requester.page.goto(`${origin}/#/runs`);
      const history = requester.page.getByRole("region", {
        name: "Run history",
        exact: true,
      });
      if (versionTwo) {
        await requester.page
          .getByRole("list", { name: "Your pricing requests" })
          .getByText("Request synthetic-review: waiting for a reviewer", {
            exact: true,
          })
          .waitFor();
      }
      if (older) await exact(history, priorRun.workflow_name).waitFor();
      else await exact(history, "No runs in this list").waitFor();
      assert.equal(
        await exact(
          history,
          "Open the builder and publish your first workflow.",
        ).count(),
        0,
      );
      assert.equal(await exact(history, "No runs yet").count(), 0);

      await reviewer.page.goto(`${origin}/#/reviews`);
      const inbox = reviewer.page.getByRole("region", {
        name: "Review inbox",
        exact: true,
      });
      const v2Inbox = reviewer.page.getByRole("region", {
        name: "Pricing reviews, version 2",
      });
      if (versionTwo) {
        await v2Inbox
          .getByRole("button", { name: /^Request synthetic-review/ })
          .waitFor();
      } else
        await exact(v2Inbox, "No pricing review is waiting for you.").waitFor();
      if (older) {
        await inbox
          .getByRole("navigation", { name: "Review packets" })
          .getByText(packetFor(1).packet.id, { exact: true })
          .waitFor();
      } else await exact(inbox, "No review packets in this list").waitFor();
      assert.equal(await exact(inbox, "No review packets yet").count(), 0);
      assert.deepEqual([...requester.errors, ...reviewer.errors], []);
      await requester.page.context().close();
      await reviewer.page.context().close();
      console.log(`PASS ${mode} requester history and reviewer inbox`);
    }
  },
  { serverOrigin: origin },
);
