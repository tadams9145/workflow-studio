import assert from "node:assert/strict";
import { existsSync, readFileSync } from "node:fs";
import test from "node:test";
import { refusalStatusCodes } from "./dist/errors.js";
import { Client, StudioRequestError } from "./dist/index.js";

const staged = new URL("./refusal_outcomes.json", import.meta.url);
const inRepo = new URL("../../studio_tests/fixtures/refusal_outcomes.json", import.meta.url);
const rows = JSON.parse(readFileSync(existsSync(staged) ? staged : inRepo, "utf8"));

test("the client recognizes exactly the refusal codes and statuses in the fixture", () => {
  const expected = {};
  for (const [code, { statuses }] of Object.entries(rows)) {
    for (const status of statuses) (expected[status] ??= []).push(code);
  }
  for (const codes of Object.values(expected)) codes.sort();
  const recognized = Object.fromEntries(
    Object.entries(refusalStatusCodes).map(([status, codes]) => [status, [...codes].sort()]),
  );
  assert.deepEqual(recognized, expected);
});

for (const [code, { statuses, outcome }] of Object.entries(rows)) {
  for (const status of statuses) {
    test(`write refusal ${status} ${code} is ${outcome}`, async () => {
      const client = new Client(async () => ({
        status,
        json: async () => ({ code, message: "Fixture refusal" }),
      }));
      await assert.rejects(client.publish("synthetic-workflow", 1), (error) => {
        assert.ok(error instanceof StudioRequestError);
        assert.deepEqual([error.statusCode, error.code, error.outcome], [status, code, outcome]);
        return true;
      });
    });
  }
}

for (const code of ["logic_conflict"]) {
  test(`write refusal 422 ${code} falls back to an unknown outcome`, async () => {
    const client = new Client(async () => ({
      status: 422,
      json: async () => ({ code, message: "Fixture refusal" }),
    }));
    await assert.rejects(client.publish("synthetic-workflow", 1), {
      code: "request_failed",
      outcome: "unknown",
    });
  });
}
