// Run one installed TypeScript command. The SDK still owns authorization, cookies,
// CSRF, allowed paths and validation. Replace only the in-memory fetch boundary.
import assert from "node:assert/strict";
import { createInterface } from "node:readline";
import {
  Client,
  createLoopbackTransport,
  StudioRequestError,
} from "@workflow-studio/client";
import { bind } from "./workflow.ts";
import { main } from "./worker.mjs";

const lines = createInterface({ input: process.stdin });
const reader = lines[Symbol.asyncIterator]();
async function read() {
  return JSON.parse((await reader.next()).value);
}

async function run(config) {
  const { action, args, application, code, origin, inputs, key } = config;
  globalThis.fetch = async (url, { method, headers, body }) => {
    assert.equal(new URL(url).origin, origin);
    console.log(
      JSON.stringify({
        method,
        path: url.slice(origin.length),
        headers: Object.fromEntries(headers),
        body,
      }),
    );
    const reply = await read();
    if (reply.timeout)
      throw new DOMException("Synthetic loss after commit", "TimeoutError");
    return new Response(reply.text, {
      status: reply.status,
      headers: reply.headers,
    });
  };
  if (action !== "public" && action !== "eligibility") {
    try {
      return await main(args, { readCode: async () => code });
    } catch (error) {
      if (action === "consume" && error instanceof StudioRequestError)
        return { error: error.code, outcome: error.outcome };
      throw error;
    }
  }
  const client = application
    ? Client.application(origin, { token: () => code })
    : new Client(createLoopbackTransport(origin));
  try {
    if (!application) {
      await client.connect();
      await client.signInFixture(code);
    }
    const workflow = bind(client);
    const eligibility = await workflow.checkRelease();
    if (action === "eligibility") return { eligibility };
    const recovered = await workflow.recover(key, inputs.request_id);
    assert.ok(recovered);
    const { reference } = recovered;
    const reopened = workflow.reopen(reference, inputs.request_id);
    return {
      eligibility,
      reference,
      status: await reopened.status(),
      result: await reopened.result(),
    };
  } finally {
    client.close();
  }
}

try {
  console.log(JSON.stringify({ result: await run(await read()) }));
} finally {
  lines.close();
  process.stdin.pause();
}
