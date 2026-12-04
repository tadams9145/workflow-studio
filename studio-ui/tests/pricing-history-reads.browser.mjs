// Opening a pricing run in Run history reads its frozen release contract once, as it did
// before other certified types had run details. Answers are hand-written from the shared
// pricing fixtures, as in the pricing history check.
import assert from "node:assert/strict";
import {
  browserTest,
  origin,
  release,
  releaseId,
  spec,
  packetFor,
  runFor,
  runId,
} from "./pricing-request-fixtures.mjs";

await browserTest(async (newPage) => {
  const runs = [runFor(1, "approved"), runFor(2, "rejected")];
  const packets = [packetFor(1, "approved"), packetFor(2, "rejected")];
  const reads = [];
  const { page, errors } = await newPage("analyst", ["read", "author"], (request, path) => {
    if (request.method() === "GET") reads.push(path);
    if (path === "/api/runs") return { json: runs };
    if (path === `/api/releases/${releaseId}/contract`)
      return {
        json: {
          release: { ...release, material: { spec, operations: {}, team: "lab" } },
        },
      };
    const run = runs.find(({ id }) => path === `/api/runs/${id}`);
    const packet = packets.find(({ packet }) => path === `/api/reviews/${packet.id}`);
    const json = run ?? packet;
    return json ? { json } : undefined;
  });
  const contract = `/api/releases/${releaseId}/contract`;
  const history = page.getByRole("region", { name: "Pricing step history" });
  for (const n of [1, 2]) {
    await page.goto(`${origin}/#/runs/${runId(n)}`);
    await history.getByText("Workflow version 1").waitFor();
    await history.locator('[data-pricing-step="review"]').getByText("Reviewed by").waitFor();
    // Reads started late would arrive within this pause.
    await page.waitForTimeout(1000);
  }
  const counted = reads.filter((path) => path === contract).length;
  console.log(`release contract reads for two pricing runs: ${counted}`);
  assert.equal(counted, 2, "one release contract read for each pricing run");
  // No run details for another kind of workflow are drawn for a pricing run.
  assert.equal(await page.getByRole("region", { name: /step history$/ }).count(), 1);
  assert.deepEqual(errors, []);
  console.log("PASS each pricing run's release contract is read once");
});
