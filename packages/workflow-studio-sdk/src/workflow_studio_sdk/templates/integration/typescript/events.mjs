import { StudioRequestError } from "@workflow-studio/client";

export async function readEvents(handle, store, action, consumer, limit) {
  if (consumer.trim() !== consumer || !/^[A-Za-z0-9_-]{1,64}$/.test(consumer)) {
    throw new Error(
      "Use a consumer name of 1 to 64 letters, digits, underscores or hyphens.",
    );
  }
  const previous = store.checkpoint(consumer, handle.id);
  const identity = { run_id: handle.id, consumer };
  let page;
  try {
    page = await handle.getEvents({ cursor: previous[0] ?? undefined, limit });
  } catch (error) {
    if (
      !(error instanceof StudioRequestError) ||
      error.statusCode !== 410 ||
      error.code !== "cursor_expired"
    ) {
      throw error;
    }
    if (action === "events") return { ...identity, state: "cursor_expired" };
    const snapshot = await handle.inspect();
    if (
      !store.reconcileEvents(consumer, handle.id, previous, snapshot.status)
    ) {
      return { ...identity, state: "checkpoint_changed" };
    }
    return { ...identity, state: "reconciled", run_status: snapshot.status };
  }
  if (action === "reconcile-events")
    return { ...identity, state: "cursor_current" };
  const count = store.recordEventPage(
    consumer,
    handle.id,
    previous,
    page.events,
    page.next_cursor,
  );
  if (count === null) return { ...identity, state: "checkpoint_changed" };
  return {
    ...identity,
    state: "events",
    recorded: count,
    has_more: page.has_more,
  };
}
