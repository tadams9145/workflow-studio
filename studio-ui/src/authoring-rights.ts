export interface AuthoringRights {
  /** May change the open workflow. */
  canAuthor: boolean;
  /** The open workflow is read-only because this role builds certified types only. */
  certifiedOnly: boolean;
  /** May publish the open workflow. */
  canPublish: boolean;
  /** May open the New workflow dialog. */
  canStart: boolean;
  offersBlank: boolean;
  offersCertified: boolean;
  /** May open Import. What may then be imported is decided by `importRefusal`. */
  canImport: boolean;
}

// Type-only, so this module still loads on its own.
import type { TypeCatalog } from "./workflow-types";

/**
 * The workflow ID the built-in pricing review type reserves. It is used only until the
 * offered types have been read, so the pricing review opens as it always has meanwhile.
 */
const builtInReservations: readonly unknown[] = ["finance-acr-demo-v1"];

/** True for a workflow ID the built-in type reserves, before the offered types are read. */
export function isCertifiedType(workflowId: unknown): boolean {
  return builtInReservations.includes(workflowId);
}

/**
 * Whether a draft is a certified workflow type: it carries a type pin, or an offered type
 * reserves its workflow ID, as the types list says. Until the list has been read (`catalog`
 * null), the built-in reservation counts. The server decides in the end; this only shapes
 * the screen.
 */
export function isCertifiedDraft(
  spec: { id: unknown; certified_type?: unknown } | null | undefined,
  catalog: TypeCatalog | null,
): boolean {
  if (!spec || typeof spec.id !== "string" || !spec.id) return false;
  const pin = spec.certified_type;
  if (
    pin &&
    typeof pin === "object" &&
    !Array.isArray(pin) &&
    typeof (pin as { id?: unknown }).id === "string" &&
    (pin as { id: string }).id
  )
    return true;
  if (!catalog) return isCertifiedType(spec.id);
  // Reservations come from the types list, which every reader may see.
  return catalog.offered.some((type) => type.workflow_id === spec.id);
}

/**
 * What a person may author. Building a workflow that is not a certified type needs the
 * `author_uncertified` permission as well as `author`; a session that does not list it,
 * including one from a server that does not know it, builds certified types only.
 * Publishing needs `publish`, and for a workflow that is not a certified type
 * `author_uncertified` as well.
 */
export function authoringRights(
  permissions: readonly string[],
  workflow: { certified: boolean; surface?: string } | null,
): AuthoringRights {
  const author = permissions.includes("author");
  const anyType = permissions.includes("author_uncertified");
  const allowedType = anyType || !workflow || workflow.certified;
  // Unsaved drafts have no origin yet. The server marks historical drafts unresolved.
  const editable = workflow?.surface === undefined || workflow.surface === "canvas";
  return {
    canAuthor: author && allowedType && editable,
    certifiedOnly: author && !allowedType,
    canPublish: permissions.includes("publish") && allowedType && editable,
    canStart: author,
    // A draft started with `author_uncertified` alone could not be edited.
    offersBlank: author && anyType,
    offersCertified: author,
    canImport: author,
  };
}

/**
 * Why a person may not import one workflow, or null when they may. It is the imported
 * workflow that decides, not the one that is open.
 */
export function importRefusal(
  permissions: readonly string[],
  workflowId: unknown,
  /** Whether the imported workflow is a certified type; by default, the built-in reservation. */
  certified: boolean = isCertifiedType(workflowId),
): string | null {
  if (!permissions.includes("author"))
    return "Your role cannot import workflows.";
  return permissions.includes("author_uncertified") || certified
    ? null
    : "Your role can build certified workflow types only, so this workflow cannot be imported.";
}

/**
 * Sends an import only for a workflow the person may import. The final import goes through
 * here whatever the screen offered: a refused import throws its reason and nothing is sent.
 */
export async function importIfAllowed<T>(
  permissions: readonly string[],
  workflowId: unknown,
  send: () => Promise<T>,
  certified: boolean = isCertifiedType(workflowId),
): Promise<T> {
  const refused = importRefusal(permissions, workflowId, certified);
  if (refused) throw new Error(refused);
  return send();
}
