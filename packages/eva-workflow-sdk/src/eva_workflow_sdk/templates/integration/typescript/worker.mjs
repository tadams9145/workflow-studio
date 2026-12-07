import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import {
  Client,
  StudioRequestError,
  StudioWaitTimeout,
  createLoopbackTransport,
} from "@eva/workflow-client";
import { readEvents } from "./events.mjs";
import { Store } from "./store.mjs";
import { bind } from "./workflow.ts";

const requiresReview = false;

export async function execute(
  workflow,
  store,
  action,
  key,
  inputs,
  { consumer = "", limit = 25 } = {},
) {
  if (key.trim() !== key || !/^[A-Za-z0-9_-]{8,80}$/.test(key)) {
    throw new Error(
      "Use an application request key of 8 to 80 letters, digits, underscores or hyphens.",
    );
  }
  let row;
  let dispatch;
  if (action === "submit") {
    [row, dispatch] = store.claim(key, workflow.validateInputs(inputs));
  } else {
    row = store.read(key);
    if (!row) throw new Error("No intent for that request key.");
    dispatch = action === "replay" && row.run_id === null;
  }

  let runId = row.run_id;
  if (dispatch) {
    const recovery = action === "replay";
    let handle;
    try {
      handle = await workflow.submit(JSON.parse(row.inputs), {
        requestKey: key,
        recovery,
      });
    } catch (error) {
      if (!(error instanceof StudioRequestError) || error.outcome !== "unknown")
        throw error;
      if (!recovery) return { state: "unknown", request_key: key };
      return {
        state: "unknown",
        request_key: key,
        message: "Replay remains uncertain. Keep the key and replay later.",
        effect_recorded: false,
      };
    }
    store.accept(key, handle.id);
    runId = handle.id;
  }

  if (runId === null) return { state: "unknown", request_key: key };
  const handle = workflow.reopen(runId);
  if (action === "events" || action === "reconcile-events") {
    return readEvents(handle, store, action, consumer, limit);
  }
  let outcome;
  try {
    outcome = await handle.observe({ timeoutMs: 10_000 });
  } catch (error) {
    if (!(error instanceof StudioWaitTimeout)) throw error;
    return { state: "waiting", run_id: runId, request_key: key };
  }
  return {
    state: outcome.state,
    run_id: runId,
    request_key: key,
    approved: outcome.approved,
    review_id: outcome.run.approval?.review_id ?? null,
    effect_recorded:
      action === "consume" &&
      outcome.state === "completed" &&
      (outcome.approved || !requiresReview) &&
      store.recordEffect(runId, outcome.fields),
  };
}

async function readStdinCode() {
  const lines = createInterface({ input: process.stdin });
  let code;
  try {
    for await (const line of lines) {
      code = line.trim();
      break;
    }
  } finally {
    lines.close();
  }
  return code;
}

export async function main(
  args = process.argv.slice(2),
  {
    readCode = readStdinCode,
    openClient = (origin) => new Client(createLoopbackTransport(origin)),
  } = {},
) {
  const { values, positionals } = parseArgs({
    args,
    options: {
      origin: { type: "string" },
      database: { type: "string" },
      key: { type: "string" },
      input: { type: "string" },
      consumer: { type: "string" },
      limit: { type: "string" },
      help: { type: "boolean" },
    },
    allowPositionals: true,
  });
  const [action] = positionals;
  if (values.help) {
    console.log(
      "node worker.mjs --origin LOOPBACK --database FILE submit|inspect|replay|consume|events|reconcile-events --key KEY [--input FILE] [--consumer NAME] [--limit 1..100]",
    );
    return;
  }
  const eventAction = action === "events" || action === "reconcile-events";
  if (
    positionals.length !== 1 ||
    (!eventAction &&
      !["submit", "inspect", "replay", "consume"].includes(action)) ||
    !values.origin ||
    !values.database ||
    !values.key ||
    (action === "submit") !== Boolean(values.input) ||
    eventAction !== Boolean(values.consumer) ||
    (values.limit !== undefined &&
      (action !== "events" || !/^(?:[1-9][0-9]?|100)$/.test(values.limit)))
  ) {
    throw new Error("Use --help for the worker arguments.");
  }
  const code = await readCode();
  if (!code || code.length > 512)
    throw new Error("Supply one synthetic access code on standard input.");
  const inputs = values.input
    ? JSON.parse(readFileSync(values.input, "utf8"))
    : undefined;
  const client = openClient(values.origin);
  try {
    await client.connect();
    await client.signInFixture(code);
    const store = new Store(values.database);
    try {
      return await execute(bind(client), store, action, values.key, inputs, {
        consumer: values.consumer,
        limit: values.limit === undefined ? 25 : Number(values.limit),
      });
    } finally {
      store.close();
    }
  } finally {
    client.close();
  }
}

if (
  process.argv[1] &&
  import.meta.url === pathToFileURL(process.argv[1]).href
) {
  try {
    const result = await main();
    if (result) console.log(JSON.stringify(result));
  } catch (error) {
    if (error instanceof StudioRequestError) {
      console.error(
        JSON.stringify({ error: error.code, outcome: error.outcome }),
      );
    } else {
      console.error(
        "Worker could not read or update its configuration or intent.",
      );
    }
    process.exitCode = 1;
  }
}
