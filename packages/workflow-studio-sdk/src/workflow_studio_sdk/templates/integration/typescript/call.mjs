import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { parseArgs } from "node:util";
import { Client, StudioRequestError } from "@workflow-studio/client";
import { Store } from "./store.mjs";
import { execute, verifyLock } from "./worker.mjs";
import { bind } from "./workflow.ts";

async function main() {
  const { values, positionals } = parseArgs({
    options: {
      origin: { type: "string" },
      database: { type: "string" },
      caller: { type: "string" },
      "event-id": { type: "string" },
      "id-field": { type: "string", default: "@ID_FIELD@" },
      input: { type: "string" },
      "allow-insecure-loopback": { type: "boolean" },
    },
    allowPositionals: true,
  });
  if (
    !values.origin ||
    !values.database ||
    !values.caller ||
    positionals.length === 0 ||
    (values["event-id"] !== undefined &&
      (!values["event-id"] || positionals.length !== 1))
  )
    throw new Error(
      "Supply an origin, database, caller and one request per explicit event ID.",
    );
  await verifyLock();

  const input =
    values.input ?? new URL("./example-input.json", import.meta.url);
  const defaults = JSON.parse(readFileSync(input, "utf8"));
  const field = values["id-field"];
  if (
    !defaults ||
    !Object.hasOwn(defaults, field) ||
    typeof defaults[field] !== "string"
  )
    throw new Error("Choose a string request ID field in the input object.");

  const lines = createInterface({ input: process.stdin });
  let token;
  try {
    for await (const line of lines) {
      token = line.trim();
      break;
    }
  } finally {
    lines.close();
  }
  if (!token || token.length > 16384)
    throw new Error("Supply an application access token.");
  const client = Client.application(values.origin, {
    token: () => token,
    allowInsecureLoopback: values["allow-insecure-loopback"],
  });
  try {
    const workflow = bind(client);
    const requests = positionals.map((id) => {
      const event = JSON.stringify(
        values["event-id"] ? ["event", values["event-id"]] : [field, id],
      );
      return [event, workflow.validateInputs({ ...defaults, [field]: id })];
    });
    const store = new Store(values.database, {
      environment: values.origin,
      caller: values.caller,
    });
    try {
      for (const [event, inputs] of requests) {
        const key = store.requestKey(event);
        const response = await execute(workflow, store, "submit", key, inputs, {
          event,
          lookup: (id) => client.getRequestStatus(id),
        });
        console.log(JSON.stringify(response));
      }
    } finally {
      store.close();
    }
  } finally {
    client.close();
  }
}

try {
  await main();
} catch (error) {
  if (error instanceof StudioRequestError) {
    console.error(
      JSON.stringify({ error: error.code, outcome: error.outcome }),
    );
  } else {
    console.error("The caller could not read or submit its request IDs.");
  }
  process.exitCode = 1;
}
