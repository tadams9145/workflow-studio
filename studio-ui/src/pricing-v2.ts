// What a reviewer sees of a pricing review, version 2 (lane 9B). The server decides every
// right; these helpers only arrange what it sent. Extracted values are AI-proposed and the
// draft is an AI draft, and both say so wherever they appear.

/** Paths for the workspace's `api` helper, which adds `/api` itself. */
export const pricingV2Root = "/pricing-review/v2";
/** A version 2 run ID, as the server makes them; the review route accepts it. */
export const pricingV2RunId = /^pr2-[a-f0-9]{32}$/;

export function isPricingV2Run(id: string | undefined): id is string {
  return id !== undefined && pricingV2RunId.exec(id)?.[0] === id;
}

/** The one thing a requester sends: a source request ID (06-SPECS 8). */
export const sourceRequestId = /^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$/;

export type PricingV2Sent = {
  reference: string;
  request_id: string;
  state: "being_admitted" | "admitted" | "refused";
  code?: "source_wait_expired" | "request_not_available";
  run_id?: string;
  run_status?: string;
  existing?: boolean;
  message?: string;
  reason?: string;
};

const runWords: Record<string, string> = {
  queued: "being checked",
  held: "waiting",
  in_review: "waiting for a reviewer",
  approved: "approved",
  returned: "returned",
  expired: "expired before a decision",
  closed: "closed because its version was retired",
  // Its run, result and packet were removed at the end of the retention period.
  retained: "removed after its retention period",
};

/** A run's status in the words its requester sees, for any reader. */
export function runStatusWords(status: string): string {
  return runWords[status] ?? status.replaceAll("_", " ");
}

/** A run without its content (06-SPECS.md section 14): what every reader in scope sees. */
export type PricingV2Outline = {
  id: string;
  type_id: string;
  resubmission: number;
  workflow_id: string;
  release_id: string;
  version: number;
  status: string;
  recommended_route: { label: string } | null;
  steps: {
    id: string;
    label: string;
    status: string;
    version: string | null;
    time?: string | null;
  }[];
  decision: { reviewer: string; at: string } | null;
  content: { visible: false; who: string };
};

const outlineStepWords: Record<string, string> = {
  completed: "Completed",
  waiting: "Waiting",
  skipped: "Skipped",
  unverified: "No verified extraction",
  "no-draft": "No AI draft",
};

/** A step's status in words; its version, if any, follows. Its time is shown on its own. */
export function stepStatusWords(
  step: PricingV2Outline["steps"][number],
): string {
  const words =
    outlineStepWords[step.status] ?? step.status.replaceAll("-", " ");
  return step.version ? `${words} · ${step.version}` : words;
}

/** True for the refusal of a packet to someone who may read only the run's outline. */
export function isContentRefusal(failure: unknown): boolean {
  return (
    !!failure &&
    typeof failure === "object" &&
    (failure as { code?: unknown }).code === "content_not_permitted"
  );
}

/** Only the caller's own source deadline distinguishes a refusal. */
export function requestStateWords(row: PricingV2Sent): string {
  if (row.state === "refused")
    return row.code === "source_wait_expired"
      ? "closed because the wait for the pricing source expired"
      : "not available";
  if (row.state === "being_admitted") return "being admitted";
  return runWords[row.run_status ?? ""] ?? "admitted";
}

/** A workflow in the workspace whose active release takes version 2 requests. */
export type PricingV2Workflow = {
  workflow_id: string;
  name: string;
  release_id: string;
  guideline: { id: string; version: number; digest: string };
};

export type PricingV2InboxRow = {
  id: string;
  request_id: string;
  resubmission: number;
  route: { id: string; label: string };
  created_at: string;
};

export type Where = {
  attachment_id: string;
  page?: number | null;
  sheet?: string | null;
  cell?: string | null;
  line?: number | null;
};

export type Extracted = {
  price: string | null;
  currency: string | null;
  where: Where | null;
  label: string;
};

export type ComparisonRow = {
  line_id: string | null;
  item: string;
  change_type: string | null;
  source: {
    requested_price: string;
    currency: string;
    current_price: string | null;
    floor_price: string | null;
  } | null;
  extracted: Extracted[];
  status:
    "matches" | "differs" | "not-stated" | "not-verified" | "not-on-request";
};

export type Finding = {
  id: string;
  rule_version: string;
  class: "source" | "ai-assisted";
  label: string;
  outcome: string;
  route: string;
  lines: string[];
};

export type Check = {
  rule: string;
  class: "source" | "ai-assisted";
  status: string;
};

export type PricingV2Packet = {
  type: { id: string; version: number };
  request: {
    request_id: string;
    resubmission: number;
    agreement_id: string;
    customer_id: string | null;
    division: string | null;
    raiser_directory_id?: string | null;
  };
  outcome: string;
  route: { id: string; label: string };
  approval_level: string;
  findings: Finding[];
  checks: Check[];
  comparison: ComparisonRow[];
  attachments: {
    attachment_id: string;
    name: string;
    media_type: string | null;
    size: number | null;
    read: boolean;
  }[];
  notes: string[];
  draft: {
    label: string;
    model?: string;
    sentences: { text: string; finding: string }[];
  } | null;
  evidence: { as_of: string; synthetic: boolean };
  digest: string;
  run: { id: string; status: string };
  decision_eligibility?:
    "eligible" | "confirm_not_raiser" | "not_independent" | "not_reviewer";
  /** Why this run's version takes no decision now, as the server would refuse it. */
  version_refusal?: { code: string; message: string } | null;
  source_changes?: {
    item: string;
    field: string;
    before: string | null;
    after: string | null;
  }[];
  freshness: {
    // "stale": too old and not read again, because the version takes no decision now.
    state: "current" | "reading_again" | "stale" | "closed";
    as_of: string;
    changes: string[];
  };
};

const rowWords: Record<ComparisonRow["status"], string> = {
  matches: "Matches the request",
  differs: "Differs from the request",
  "not-stated": "Not stated in the documents",
  "not-verified": "Not verified",
  "not-on-request": "In a document, not on the request",
};

export function rowStatusWords(status: ComparisonRow["status"]): string {
  return rowWords[status] ?? "Not verified";
}

/** A difference is marked when a document disagrees with the request, never otherwise. */
export function isDifference(row: ComparisonRow): boolean {
  return row.status === "differs" || row.status === "not-on-request";
}

export function whereWords(
  where: Where | null,
  names: Record<string, string>,
): string {
  if (!where) return "Location not given";
  const file = names[where.attachment_id] ?? where.attachment_id;
  const place = [
    where.page != null ? `page ${where.page}` : "",
    where.sheet ? `sheet ${where.sheet}` : "",
    where.cell ? `cell ${where.cell}` : "",
    where.line != null ? `line ${where.line}` : "",
  ].filter(Boolean);
  return place.length ? `${file}, ${place.join(", ")}` : file;
}

export function sourcePrice(row: ComparisonRow): string {
  return row.source
    ? `${row.source.requested_price} ${row.source.currency}`
    : "Not on the request";
}

export function extractedPrice(value: Extracted): string {
  if (value.price == null) return "No price stated";
  return value.currency ? `${value.price} ${value.currency}` : value.price;
}

const checkWords: Record<string, string> = {
  fired: "Finding",
  passed: "Passed",
  "not-verified": "Not verified",
  "not-applicable": "Not applicable",
};

/** An AI-assisted check that added nothing is never shown as passed. */
export function checkStatusWords(check: Check): string {
  if (check.class === "ai-assisted" && check.status !== "fired")
    return "Not verified";
  return checkWords[check.status] ?? "Not verified";
}

/** Where the source names no identity for the raiser, a decision needs this confirmation. */
export function needsRaiserConfirmation(packet: PricingV2Packet): boolean {
  return packet.decision_eligibility === undefined
    ? packet.request.raiser_directory_id == null
    : packet.decision_eligibility === "confirm_not_raiser";
}

export function decisionBody(
  action: "approve" | "return",
  packet: PricingV2Packet,
  confirmed: boolean,
  reason = "",
): {
  action: "approve" | "return";
  not_raiser_confirmed: boolean;
  reason?: string;
} {
  return {
    action,
    not_raiser_confirmed: needsRaiserConfirmation(packet) && confirmed,
    ...(action === "return" && reason.trim() && { reason: reason.trim() }),
  };
}

/** One pinned file's address for the page's gated request helper, which adds `/api`. */
export function attachmentPath(runId: string, attachmentId: string): string {
  return `${pricingV2Root}/runs/${encodeURIComponent(runId)}/attachments/${encodeURIComponent(attachmentId)}`;
}

export function downloadPath(runId: string, attachmentId: string): string {
  // The link's own address, `/api` included; a click saves it through `saveAttachment`.
  return `/api${attachmentPath(runId, attachmentId)}`;
}

type SaveEnvironment = {
  createObjectURL: (blob: Blob) => string;
  revokeObjectURL: (url: string) => void;
  save: (url: string, name: string) => void;
};

function browserSave(): SaveEnvironment {
  return {
    createObjectURL: (blob) => URL.createObjectURL(blob),
    revokeObjectURL: (url) => URL.revokeObjectURL(url),
    save: (url, name) => {
      const link = document.createElement("a");
      link.href = url;
      link.download = name;
      link.click();
    },
  };
}

/**
 * Save one pinned file that `load` reads through the page's gated request helper. A link the
 * browser follows carries the session cookie but never a bearer token, so with token sign-in
 * it would be refused; the helper carries whichever the Studio signs in with. A refusal
 * rejects, and nothing is saved.
 */
export async function saveAttachment(
  load: () => Promise<Blob>,
  name: string,
  env: SaveEnvironment = browserSave(),
): Promise<void> {
  const url = env.createObjectURL(await load());
  env.save(url, name);
  // The browser has taken the file once the click is handled; the address is then let go.
  setTimeout(() => env.revokeObjectURL(url), 60_000);
}

export function findingsFor(
  packet: PricingV2Packet,
  findingId: string,
): Finding | undefined {
  return packet.findings.find((finding) => finding.id === findingId);
}
