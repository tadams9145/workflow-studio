const channelName = "workflow-studio.identity-change";
const switchTimeout = 20_000;

export interface IdentityChanges {
  begin(): void;
  finish(): void;
  close(): void;
}

/** Tabs share the session cookie. This channel only carries invalidation signals. */
export function watchIdentityChanges(
  suspend: () => void,
  reload: () => void,
): IdentityChanges {
  const channel =
    typeof BroadcastChannel === "undefined"
      ? undefined
      : new BroadcastChannel(channelName);
  let pending: ReturnType<typeof setTimeout> | undefined;
  const refresh = () => {
    clearTimeout(pending);
    pending = undefined;
    suspend();
    reload();
  };
  channel?.addEventListener("message", (event) => {
    if (event.data === "suspend" && pending === undefined) {
      suspend();
      // A tab that disappears during its identity exchange cannot leave its peers suspended.
      pending = setTimeout(refresh, switchTimeout);
    } else if (event.data === "reload") {
      refresh();
    }
  });
  return {
    begin: () => channel?.postMessage("suspend"),
    finish: () => channel?.postMessage("reload"),
    close: () => {
      clearTimeout(pending);
      channel?.close();
    },
  };
}
