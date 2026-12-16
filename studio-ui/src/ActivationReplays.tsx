import { useState } from "react";
import { Button } from "@/components/ui/button";
import { readReplays, type History } from "./compare-active";
import type { TypesApi } from "./workflow-types";

export function ReplayDetails({ history }: { history: History }) {
  const legacy = history.legacy_totals;
  return (
    <div className="comparison-report">
      {history.receipts.map((receipt) => (
        <details key={receipt.sequence}>
          <summary>
            Replay {receipt.sequence} · {receipt.passed} of {receipt.total}{" "}
            passed
            {" · "}
            {receipt.ran_by} at {receipt.ran_at}
          </summary>
          <ul>
            {receipt.results.map((result) => (
              <li key={result.name}>
                <strong>{result.name}</strong> · {result.actual_outcome}{" "}
                (expected {result.expected_outcome})
                {Object.entries(
                  result.observed ?? { route: result.actual_route },
                ).map(([name, value]) => (
                  <p key={name}>
                    {name} · {String(value)} (expected{" "}
                    {String(result.expected?.[name] ?? result.expected_route)})
                  </p>
                ))}
                <p>
                  {result.steps
                    .map((step) => `${step.node_id} (${step.status})`)
                    .join(" → ")}
                </p>
              </li>
            ))}
          </ul>
        </details>
      ))}
      {legacy && (
        <p>
          Earlier activation · totals only. {legacy.passed} of {legacy.total}{" "}
          passed
          {" · "}
          {legacy.ran_by} at {legacy.ran_at}. No individual results were
          recorded.
        </p>
      )}
      {!legacy && !history.receipts.length && (
        <p>No activation replays recorded.</p>
      )}
    </div>
  );
}

export function ActivationReplays({
  api,
  releaseId,
  digest,
}: {
  api: TypesApi;
  releaseId: string;
  digest: string;
}) {
  const [history, setHistory] = useState<History | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(false);
  async function load(before?: number) {
    setBusy(true);
    setError(false);
    try {
      const page = await readReplays(api, releaseId, digest, before);
      setHistory(page);
    } catch {
      setHistory(null);
      setError(true);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-label="Synthetic activation replays">
      <Button
        type="button"
        variant="outline"
        size="sm"
        disabled={busy}
        aria-expanded={!!history}
        onClick={() => (history ? setHistory(null) : void load())}
      >
        {history ? "Hide activation replays" : "Show activation replays"}
      </Button>
      {busy && <p role="status">Reading activation records…</p>}
      {error && (
        <p role="alert">
          Could not verify the replays for this release. Try again.
        </p>
      )}
      {history && (
        <>
          <p className="pricing-meta">
            Synthetic checks run at activation. The submitted results stay
            separate.
          </p>
          <ReplayDetails history={history} />
          {history.next_before && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={busy}
              onClick={() => void load(history.next_before ?? undefined)}
            >
              Earlier replays
            </Button>
          )}
        </>
      )}
    </section>
  );
}
