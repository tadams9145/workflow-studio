import { useEffect, useRef, useState, type FormEvent } from "react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { PageHeader } from "@/components/PageHeader";
import "./audit.css";

type Entry = {
  sequence: number;
  time: string;
  actor: string;
  actor_kind: string;
  action: string;
  kind: string;
  target: string;
  digest: string;
  previous_hash: string;
  hash: string;
  request_id?: string;
  packet_digest?: string;
  reconciliation?: number;
};

type Verification = {
  status: "ok" | "integrity_failed" | "restore_required" | "anchor_unavailable";
  sequence: number;
  anchored?: number;
  reason?: string;
};

type Reconciliation = {
  sequence: number;
  lost: Entry[];
  restrictions: Entry[];
  grants: Entry[];
  outcomes: Entry[];
};

type Props = {
  api: <T>(path: string, method?: string, body?: unknown) => Promise<T>;
  canManageReleases: boolean;
};

const statusText: Record<Verification["status"], string> = {
  ok: "The audit chain and its authority records verified.",
  integrity_failed: "Verification found an integrity alert.",
  restore_required: "The saved audit chain is behind its anchors. Reconcile the restore to resume activations and decisions.",
  anchor_unavailable: "The anchor stream is unavailable.",
};
const verifying = "Verifying the audit chain…";
const rangeErrorId = "audit-range-error";

function verificationText(verification: Verification): string {
  return verification.reason === "pricing_v2_unattested"
    ? "A saved pricing v2 outcome has no audit record from when it was decided or saved."
    : statusText[verification.status];
}

function AuditEntries({ entries }: { entries: Entry[] }) {
  return (
    <ul className="audit-entries">
      {entries.map((entry) => (
        <li key={entry.sequence}>
          <div className="audit-entry-heading">
            <strong>{entry.action.replaceAll("_", " ")}</strong>
            <time dateTime={entry.time}>
              {new Date(entry.time).toLocaleString(undefined, { timeZoneName: "short" })}
            </time>
          </div>
          <div>{entry.kind} · {entry.target}</div>
          <div>{entry.actor} · {entry.actor_kind.replaceAll("_", " ")}</div>
          {entry.request_id && <div>Run {entry.request_id}</div>}
          {entry.reconciliation && <div>Reconciliation {entry.reconciliation}</div>}
          <details>
            {/* Fifty disclosures named alike cannot be told apart in a screen reader's list. */}
            <summary>
              Verification details<span className="sr-only"> for record {entry.sequence}</span>
            </summary>
            <dl>
              <dt>Sequence</dt><dd>{entry.sequence}</dd>
              <dt>Object digest</dt><dd>{entry.digest}</dd>
              <dt>Previous hash</dt><dd>{entry.previous_hash}</dd>
              <dt>Hash</dt><dd>{entry.hash}</dd>
              {entry.packet_digest && <><dt>Review packet digest</dt><dd>{entry.packet_digest}</dd></>}
            </dl>
          </details>
        </li>
      ))}
    </ul>
  );
}

const pageSize = 50;

/** Focus an element that is still in the page, else the first fallback that is. */
function focusFirst(...targets: (HTMLElement | null)[]) {
  targets.find((target) => target?.isConnected)?.focus();
}

const focusLost = () =>
  !document.activeElement || document.activeElement === document.body;

export default function AuditView({ api, canManageReleases }: Props) {
  const [query, setQuery] = useState("");
  const [before, setBefore] = useState<number | null>(null);
  const [entries, setEntries] = useState<Entry[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [rangeError, setRangeError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const [verification, setVerification] = useState<Verification>();
  const [checking, setChecking] = useState(false);
  const [reconciliation, setReconciliation] = useState<Reconciliation>();
  const heading = useRef<HTMLHeadingElement>(null);
  const verifyButton = useRef<HTMLButtonElement>(null);
  const restoreHeading = useRef<HTMLHeadingElement>(null);
  const newest = useRef<HTMLButtonElement>(null);
  const older = useRef<HTMLButtonElement>(null);
  // Set when a paging button was pressed, so focus can follow once the page has loaded.
  const paging = useRef(false);

  useEffect(() => {
    let active = true;
    const parameters = new URLSearchParams(query);
    parameters.set("limit", String(pageSize));
    if (before !== null) parameters.set("before", String(before));
    setLoading(true);
    setError("");
    void api<Entry[]>(`/audit?${parameters}`)
      .then((records) => { if (active) setEntries(records); })
      .catch((reason: unknown) => {
        if (active) {
          setEntries([]);
          setError(reason instanceof Error ? reason.message : "Could not read the audit record.");
        }
      })
      .finally(() => { if (active) setLoading(false); });
    return () => { active = false; };
  }, [api, before, query, refresh]);

  // After paging, the pressed button may be gone (the last page has no Older).
  useEffect(() => {
    if (loading || !paging.current) return;
    paging.current = false;
    if (focusLost()) focusFirst(older.current, newest.current, heading.current);
  }, [loading]);

  function page(next: number | null) {
    paging.current = true;
    setBefore(next);
  }

  function filter(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const start = String(form.get("start") ?? "").trim();
    const end = String(form.get("end") ?? "").trim();
    if (start && end && new Date(start) > new Date(end)) {
      setRangeError("The From time must be before the To time.");
      return;
    }
    setRangeError("");
    const parameters = new URLSearchParams();
    for (const [name, value] of form) {
      if (typeof value !== "string" || !value.trim()) continue;
      const trimmed = value.trim();
      if (name === "start" || name === "end") {
        parameters.set(name, new Date(trimmed).toISOString());
      } else {
        parameters.set(name, name === "action" ? trimmed.replace(/\s+/g, "_") : trimmed);
      }
    }
    setBefore(null);
    setQuery(parameters.toString());
  }

  async function operate(action: "verify" | "acknowledge" | "reconcile") {
    // The busy control stays enabled and focused; a disabled button would drop focus.
    if (busy) return;
    setBusy(true);
    setError("");
    if (action === "verify") setChecking(true);
    try {
      if (action === "reconcile") {
        const result = await api<Reconciliation>("/audit/reconcile", "POST");
        setReconciliation(result);
        setVerification({ status: "ok", sequence: result.sequence });
        setBefore(null);
      } else {
        setVerification(await api<Verification>(`/audit/${action}`, "POST"));
      }
      if (action !== "verify") setRefresh((version) => version + 1);
      // The control just used disappears with the state it handled.
      if (action === "reconcile") requestAnimationFrame(() => focusFirst(restoreHeading.current, verifyButton.current));
      if (action === "acknowledge") requestAnimationFrame(() => focusFirst(verifyButton.current));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not complete the audit action.");
    } finally {
      setChecking(false);
      setBusy(false);
    }
  }

  const failed = !checking && verification !== undefined && verification.status !== "ok";
  const summary = loading
    ? "Loading audit records…"
    : error
      ? ""
      : entries.length
        ? `Showing ${entries.length} audit ${entries.length === 1 ? "record" : "records"}, newest first.`
        : "No audit records match.";

  return (
    <section className="audit-view" aria-labelledby="audit-heading">
      <PageHeader
        ref={heading}
        id="audit-heading"
        tabIndex={-1}
        title="Audit record"
        actions={
          <Button
            ref={verifyButton}
            variant="outline"
            aria-disabled={busy}
            onClick={() => void operate("verify")}
          >
            Verify chain
          </Button>
        }
      />
      <div className="audit-verification">
        {/* Kept in the page so each result, a repeated one too, is announced. */}
        <p role="status">{checking ? verifying : verification && !failed ? verificationText(verification) : ""}</p>
        {failed && <p role="alert">{verificationText(verification)}</p>}
        {canManageReleases && !checking && verification?.status === "restore_required" && (
          <Button aria-disabled={busy} onClick={() => void operate("reconcile")}>Reconcile restore</Button>
        )}
        {canManageReleases && !checking && verification?.status === "integrity_failed" && (
          <Button aria-disabled={busy} onClick={() => void operate("acknowledge")}>Acknowledge alert</Button>
        )}
      </div>
      {reconciliation && (
        <section aria-labelledby="audit-restore-heading">
          <h3 id="audit-restore-heading" ref={restoreHeading} tabIndex={-1}>
            Restore reconciliation {reconciliation.sequence}
          </h3>
          <p role="status">{reconciliation.restrictions.length} restrictions reapplied.</p>
          <details><summary>All lost changes ({reconciliation.lost.length})</summary><AuditEntries entries={reconciliation.lost} /></details>
          <details><summary>Grants to repeat ({reconciliation.grants.length})</summary><AuditEntries entries={reconciliation.grants} /></details>
          <details><summary>Lost decisions and results ({reconciliation.outcomes.length})</summary><AuditEntries entries={reconciliation.outcomes} /></details>
        </section>
      )}
      <form className="audit-filters" onSubmit={filter}>
        <label>From (local time) <Input type="datetime-local" name="start" aria-invalid={rangeError ? true : undefined} aria-describedby={rangeError ? rangeErrorId : undefined} /></label>
        <label>To (local time) <Input type="datetime-local" name="end" aria-invalid={rangeError ? true : undefined} aria-describedby={rangeError ? rangeErrorId : undefined} /></label>
        <label>Actor <Input name="actor" /></label>
        <label>Action <Input name="action" /></label>
        <label>Object ID <Input name="object" /></label>
        <Button type="submit">Filter</Button>
      </form>
      {rangeError && <p id={rangeErrorId} role="alert">{rangeError}</p>}
      {error && <p role="alert">{error}</p>}
      {/* One persistent region names what the list now holds after a filter or a page. */}
      <p role="status" className="audit-results">{summary}</p>
      {!loading && entries.length > 0 && <AuditEntries entries={entries} />}
      <div className="audit-pagination">
        {before !== null && <Button ref={newest} variant="outline" onClick={() => page(null)}>Newest</Button>}
        {entries.length === pageSize && (
          <Button ref={older} variant="outline" onClick={() => page(entries[entries.length - 1].sequence)}>Older</Button>
        )}
      </div>
    </section>
  );
}
