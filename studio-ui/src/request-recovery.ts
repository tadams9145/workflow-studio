import { runStatus } from "../../packages/workflow-studio-client/src/wire";
import {
  holdsAttempt,
  retryAttempt,
  SendStopped,
  sendFor,
  settleAttempt,
  type HeldAttempt,
  type HeldSlot,
} from "./held-work";
import type { RequestStatus, Run } from "./types";
import type { TypesApi } from "./workflow-types";

export type KnownRun = Pick<Run, "id" | "status"> & Partial<Pick<Run, "reason">>;

export const STOP_WAITING_NOTE =
  "Check whether Studio recorded this request. To start over, wait for Studio to confirm it has closed this key.";

function requestStatus(value: unknown): RequestStatus | undefined {
  if (!value || typeof value !== "object" || Array.isArray(value)) return;
  const data = value as Record<string, unknown>;
  const size = Object.keys(data).length;
  if (size === 1 && (data.state === "unrecorded" || data.state === "abandoned"))
    return { state: data.state };
  if (
    size === 3 && data.state === "accepted" &&
    typeof data.run_id === "string" && /^run_[a-f0-9]{24}$/.test(data.run_id) &&
    runStatus(data.status)
  ) return { state: "accepted", run_id: data.run_id, status: data.status };
}

/** Reconcile the held key. A scoped acceptance stands even if the run cannot be read. */
export async function recoverRequest<I, F, V>(
  slot: HeldSlot<HeldAttempt<I, KnownRun, F, V>>,
  api: TypesApi,
  giveUp: boolean,
): Promise<void> {
  const held = slot.get();
  if (held?.state !== "unknown") return;
  const id = retryAttempt(slot, giveUp ? "give_up" : "status");
  if (id === null) return;
  const send = sendFor(slot, id, api);
  try {
    const answer = requestStatus(await (giveUp
      ? send("/submissions/by-key/give-up", "POST", { key: held.key })
      : send(`/submissions/by-key/${encodeURIComponent(held.key)}`)));
    if (answer?.state === "accepted") {
      settleAttempt(slot, id, {
        state: "accepted", run: { id: answer.run_id, status: answer.status },
      });
    } else if (answer?.state === "abandoned" && holdsAttempt(slot, id)) {
      slot.hold({
        id, state: "ended", values: held.values, key: held.key, intent: null,
        message: "Studio closed this request key. You can start a new request.",
      });
    } else {
      settleAttempt(slot, id, {
        state: "unknown",
        message: !giveUp && answer?.state === "unrecorded"
          ? "Studio has no record for this key yet. The original request may still arrive."
          : "Studio could not confirm the status of this request. Keep the same key.",
      });
    }
  } catch (error) {
    if (error instanceof SendStopped) return;
    settleAttempt(slot, id, {
      state: "unknown",
      message: "Studio could not confirm the status of this request. Keep the same key.",
    });
  }
}
