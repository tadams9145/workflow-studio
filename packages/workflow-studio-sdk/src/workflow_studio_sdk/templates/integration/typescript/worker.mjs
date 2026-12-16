import { readFileSync } from "node:fs";
import { createInterface } from "node:readline";
import { parseArgs } from "node:util";
import { pathToFileURL } from "node:url";
import {
  Client,
  StudioRequestError,
  StudioWaitTimeout,
  createLoopbackTransport,
  validateReleaseLock,
} from "@workflow-studio/client";
import { readEvents } from "./events.mjs";
import { Store, bindingConflict, matches } from "./store.mjs";
import { bind, manifest, releaseContractJson } from "./workflow.ts";

const requiresReview = REVIEW_REQUIRED_BY_RELEASE;
const eventActions = ["events", "reconcile-events"];

export async function execute(
  workflow,
  store,
  action,
  key,
  inputs,
  { consumer = "", limit = 25, lookup, event } = {},
) {
  if (key.trim() !== key || !/^[A-Za-z0-9_-]{8,80}$/.test(key)) {
    throw new Error(
      "Use an application request key of 8 to 80 letters, digits, underscores or hyphens.",
    );
  }
  let row;
  let dispatch;
  if (action === "submit") {
    [row, dispatch] = store.claim(key, workflow.validateInputs(inputs), event);
  } else {
    row = store.read(key);
    if (!row) throw new Error("No intent for that request key.");
    dispatch = action === "replay" && row.run_id === null;
  }

  function checkRun(run, runId) {
    if (run.id !== runId || !matches(row.inputs, run.inputs))
      throw new Error("The accepted request differs from the saved intent.");
  }
  async function confirm(runId) {
    const confirmed = store.confirmedRun(key);
    if (confirmed !== undefined && confirmed !== runId)
      throw bindingConflict(key);
    if (confirmed !== runId || row.run_id !== runId) {
      checkRun(await workflow.reopen(runId).inspect(), runId);
      store.confirmRun(row, runId);
    }
  }
  async function recorded() {
    try {
      return await (lookup ? lookup(key) : workflow.getRequestStatus(key));
    } catch (error) {
      if (!(error instanceof StudioRequestError)) throw error;
      return null;
    }
  }
  const unknown = {
    state: "unknown",
    request_key: key,
    effect_recorded: false,
  };
  if (store.abandoned(key))
    return { state: "abandoned", request_key: key, effect_recorded: false };
  if (action === "give-up") {
    const status = await workflow.giveUpRequest(key);
    if (status.state === "accepted") {
      await confirm(status.run_id);
    } else if (status.state === "abandoned") store.abandon(key);
    return { request_key: key, ...status };
  }

  let runId = row.run_id;
  if (
    runId !== null ||
    ["recover", "replay", "consume"].includes(action) ||
    (event !== undefined && !dispatch)
  ) {
    const status = await recorded();
    if (!status) return unknown;
    if (status.state === "accepted") {
      await confirm(status.run_id);
      runId = status.run_id;
      dispatch = false;
    } else if (status.state === "abandoned") {
      if (runId !== null) throw bindingConflict(key);
      store.abandon(key);
      return { state: "abandoned", request_key: key, effect_recorded: false };
    } else if (status.state !== "unrecorded") {
      throw new Error("Invalid by-key status.");
    } else if (!dispatch) return unknown;
  }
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
    // The POST reply can name another run with identical inputs on this pin.
    const status = await recorded();
    if (!status || status.state === "unrecorded") return unknown;
    if (status.state !== "accepted" || status.run_id !== handle.id)
      throw bindingConflict(key);
    runId = status.run_id;
    await confirm(runId);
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
  checkRun(outcome.run, runId);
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
