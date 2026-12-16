/**
 * The words every screen uses for a reviewer's decision not to approve (BU-12). The code
 * keeps its own word, "rejected"; a person always reads "Returned". `GLOSSARY.md` maps the
 * two.
 */
export const returnedWords = {
  /** A run's or a review's state, as a badge or a list cell shows it. */
  state: "Returned",
  /** A run's state as its summary's heading gives it. */
  runTitle: "Request returned",
  /** Said once when a run the person started has been returned. */
  runNotice: "Request returned. No result was saved.",
  /** Said where a returned run's saved result would be. */
  noResult: "The reviewer returned this proposal. No result was saved.",
  /** The reviewer's control, for a packet of any workflow. */
  press: "Return packet",
  /** The reviewer's recorded decision. */
  recorded: "Return recorded",
  /** The guarded assessment's control and recorded decision. */
  pressAssessment: "Return assessment",
  recordedAssessment: "Assessment returned",
  /** How a review block's two ways out are described on the canvas. */
  reviewExits: "Approve → save · Return → end",
  /** The one exit a review block may be connected by. */
  approvedExit: "Approved (a return ends the run)",
  /** Why a submitter cannot decide their own proposal. */
  ownProposal:
    "The submitter cannot approve or return their own proposal. Use a different reviewer.",
} as const;

/** The words for a review's status. Any status not listed here is shown as it was given. */
export const reviewStateWords: Record<string, string> = {
  pending: "Pending",
  approved: "Approved",
  rejected: returnedWords.state,
  expired: "Expired",
};

export const NO_DRAFT_NOTE =
  "No AI draft: the model gave none for this request. Decide from the evidence.";

/**
 * Said on a pricing review's packet that carries no AI draft, as when the model refused or
 * gave nothing: the reviewer decides from the evidence alone. Null when the packet has a draft
 * or is not the pricing review's.
 */
export function missingDraftNote(
  pricing: boolean,
  packet: { fields: Record<string, unknown>; origins: Record<string, string> },
): string | null {
  if (!pricing) return null;
  const drafted =
    packet.origins.ai_summary === "ai_draft" &&
    typeof packet.fields.ai_summary === "string";
  return drafted
    ? null
    : NO_DRAFT_NOTE;
}
