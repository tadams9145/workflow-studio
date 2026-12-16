import { parseWireJson } from "../../../packages/workflow-studio-client/src/canonical.js";
import { authoringWire } from "@/workflow-authoring";

export type CaseEdits = { revision: number; cases: unknown[] };
type CaseEntries = Record<string, CaseEdits>;
export type CaseEditStore = ReturnType<typeof sessionCaseEditStore>;
type TabStorage = Pick<Storage, "getItem" | "setItem" | "removeItem">;

const key = "workflow-studio.case-edits.v1";

function tabStorage(): TabStorage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

export function sessionCaseEditStore(storage = tabStorage()) {
  function stored(): { owner: string; entries: CaseEntries } | null {
    try {
      const raw = storage?.getItem(key);
      const saved =
        raw && (parseWireJson(raw) as { owner?: unknown; entries?: unknown });
      if (
        !saved ||
        typeof saved.owner !== "string" ||
        !saved.entries ||
        typeof saved.entries !== "object"
      )
        return null;
      return {
        owner: saved.owner,
        entries: Object.fromEntries(
          Object.entries(saved.entries).filter(
            ([slot, value]) =>
              slot.startsWith("cases:") &&
              value &&
              Number.isSafeInteger(value.revision) &&
              value.revision > 0 &&
              Array.isArray(value.cases),
          ),
        ),
      };
    } catch {
      return null;
    }
  }
  const clear = () => {
    try {
      storage?.removeItem(key);
    } catch {
      /* no persistence in this tab */
    }
  };
  return {
    read(owner: string): CaseEntries {
      const saved = stored();
      return owner && saved?.owner === owner ? saved.entries : {};
    },
    write(owner: string, entries: CaseEntries) {
      try {
        if (owner && Object.keys(entries).length)
          storage?.setItem(key, authoringWire({ owner, entries }));
        else clear();
      } catch {
        // Keep the form usable when tab storage is unavailable or full.
      }
    },
    retainIdentity(owner: string) {
      if (!owner || stored()?.owner !== owner) clear();
    },
  };
}
