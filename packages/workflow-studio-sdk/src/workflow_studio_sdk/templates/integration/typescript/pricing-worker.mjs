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
import { Store } from "./store.mjs";
import {
  bind,
  manifest,
  releaseContractJson,
  resultSchema,
} from "./workflow.ts";

const eventActions = [];
function exact(value, keys) {
  return (
    value !== null &&
    typeof value === "object" &&
    !Array.isArray(value) &&
    Object.keys(value).length === keys.length &&
    keys.every((k) => Object.hasOwn(value, k))
  );
}

// These constraints come from the certified approval projection, including
// the only allowed route/level pairs and the closed nested finding shape.
const fields = resultSchema.properties;
const finding = resultSchema.$defs.SavedFinding;
const rule = new RegExp(finding.properties.rule_version.pattern);
const digest = new RegExp(fields.packet_digest.pattern);

function checkedResult(value, status) {
  if (
    !exact(value, resultSchema.required) ||
    value.request_id !== status.request_id ||
    value.packet_digest !== status.packet_digest ||
    typeof value.packet_digest !== "string" ||
    !digest.test(value.packet_digest) ||
    value.resubmission !== status.resubmission ||
    !Number.isSafeInteger(value.resubmission) ||
    value.resubmission < fields.resubmission.minimum ||
    !resultSchema.oneOf.some(
      ({ properties }) =>
        value.route === properties.route.const &&
        value.approval_level === properties.approval_level.const,
    ) ||
    !Array.isArray(value.findings) ||
    value.findings.length > fields.findings.maxItems ||
    !value.findings.every(
      (item) =>
        exact(item, finding.required) &&
        typeof item.rule_version === "string" &&
        rule.test(item.rule_version) &&
        finding.properties.label.enum.includes(item.label),
    )
  )
    throw new Error("The result does not match the approved pricing request.");
  return value;
}

export async function execute(
  workflow,
  store,
  action,
  key,
  inputs,
  { event } = {},
) {
  if (typeof key !== "string" || !/^[A-Za-z0-9_.:-]{1,128}$/.test(key))
    throw new Error("Use a valid pricing request key of 1 to 128 characters.");
  let [row, dispatch] =
    action === "submit"
      ? store.claim(key, workflow.validateInputs(inputs), event)
      : [store.read(key), false];
  if (!row) throw new Error("No intent for that request key.");
  const saved = workflow.validateInputs(JSON.parse(row.inputs));
  const requestId = saved.request_id;
  const response = { request_key: key, effect_recorded: false };
  if (store.abandoned(key)) return { ...response, state: "abandoned" };
  const unknown = { ...response, state: "unknown" };
  const verified = store.verifiedReference(key);
  let reference = verified;
  let status, handle;
  let sending = false,
    recovery = false;
  try {
    if (action === "give-up" && !reference) {
      status = await workflow.giveUpRequest(key);
      if (status.state === "abandoned") {
        store.abandon(key);
        return { ...response, state: "abandoned" };
      }
      if (status.state === "unrecorded") return unknown;
      reference = status.reference;
    } else if (reference && !["recover", "replay"].includes(action)) {
      handle = workflow.reopen(reference, requestId);
      status = await handle.status();
    } else {
      // Only explicit replay may resend an uncertain intent. A repeat submit can
      // retry a definite pre-send failure once, after an unrecorded lookup.
      if (!dispatch) {
        handle = await workflow.recover(key, requestId);
        if (!handle) {
          if (
            !["submit", "replay"].includes(action) ||
            store.reference(key) ||
            row.run_id !== null
          )
            return unknown;
          recovery = !store.takeUnsent(key);
          if (recovery && action !== "replay") return unknown;
          dispatch = true;
        }
      }
      if (dispatch) {
        sending = true;
        const ack = await workflow.submit(saved, { requestKey: key, recovery });
        sending = false;
        // Only the by-key read proves which resubmission this reference belongs to.
        handle = await workflow.recover(key, requestId);
        if (!handle) return unknown;
        if (handle.reference !== ack.reference)
          throw new StudioRequestError(
            "The acknowledgement differs from the recorded request.",
            undefined,
            key,
            "pricing_request_mismatch",
            "unknown",
          );
      }
      reference = handle.reference;
      status = await handle.status();
    }
  } catch (error) {
    if (error instanceof StudioWaitTimeout)
      return { ...response, state: "waiting", reference };
    if (error instanceof StudioRequestError) {
      if (error.code === "request_abandoned" && !reference) {
        store.abandon(key);
        return { ...response, state: "abandoned" };
      }
      if (error.code.endsWith("_mismatch")) throw error;
      if (sending && !recovery && error.outcome === "not_sent") {
        store.markUnsent(key);
        throw error;
      }
      if (error.outcome === "unknown" || (!verified && (!sending || recovery)))
        return unknown;
    }
    throw error;
  }
  if (
    status.reference !== reference ||
    typeof reference !== "string" ||
    !/^adm-[a-f0-9]{32}$/.test(reference) ||
    status.request_id !== requestId ||
    ["workflow_id", "release_id", "release_digest"].some(
      (k) => status[k] !== manifest[k],
    )
  )
    throw new Error("The admission belongs to a different request or release.");
  response.reference = reference;
  if (["being_admitted", "refused"].includes(status.state)) {
    store.admit(key, status);
    if (status.state === "refused") response.code = status.code;
    return { ...response, state: status.state };
  }
  const { run_id, run_status: state } = status;
  if (
    status.state !== "admitted" ||
    typeof run_id !== "string" ||
    !/^pr2-[a-f0-9]{32}$/.test(run_id) ||
    typeof state !== "string"
  )
    throw new Error("Invalid pricing admission.");
  store.admit(key, status);
  if (action === "consume" && state === "approved") {
    const result = await handle.result();
    response.effect_recorded = store.recordEffect(
      run_id,
      checkedResult(result, status),
    );
  }
  return { ...response, state, run_id };
}
