import { useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  BookOpen,
  ChevronRight,
  RefreshCw,
  Search,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { pageGate } from "./request-gate";
import { Button, buttonVariants } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { GuideLinks } from "./GuideLinks";
import {
  readApiReference,
  searchApiReference,
  type ApiOperation,
} from "./api-reference";

const docsDirectory = "/api-docs";

function Schema({ label, value }: { label: string; value: object }) {
  return (
    <>
      <h4>{label}</h4>
      <pre className="code-block" tabIndex={0} aria-label={label}>
        {JSON.stringify(value, null, 2)}
      </pre>
    </>
  );
}

function Endpoint({ operation }: { operation: ApiOperation }) {
  const [open, setOpen] = useState(false);
  return (
    <li>
      <details onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>
          <ChevronRight
            className="api-reference-chevron"
            size={15}
            aria-hidden="true"
          />
          <Badge variant="outline">{operation.method}</Badge>
          <code>{operation.path}</code>
          {operation.summary && <span>{operation.summary}</span>}
        </summary>
        {open && (
          <div className="api-reference-schema">
            {operation.description && <p>{operation.description}</p>}
            {Object.keys(operation.request).length > 0 && (
              <Schema label="Request schema" value={operation.request} />
            )}
            <Schema label="Response schemas" value={operation.responses} />
            {Object.keys(operation.schemas).length > 0 && (
              <Schema
                label="Referenced definitions"
                value={operation.schemas}
              />
            )}
          </div>
        )}
      </details>
    </li>
  );
}

// How long typing must pause before the list and its count follow the search. A screen reader
// echoes each typed character and drops a live update that arrives while it is still speaking
// (Orca flushes its queue on the next keystroke), so the count changes once, after the pause.
const SEARCH_SETTLE_MS = 500;

// The search as it is shown once typing pauses; an emptied search (Clear) applies at once.
function useSettledQuery(query: string): string {
  const [settled, setSettled] = useState(query);
  useEffect(() => {
    if (!query) {
      setSettled("");
      return;
    }
    const timer = setTimeout(() => setSettled(query), SEARCH_SETTLE_MS);
    return () => clearTimeout(timer);
  }, [query]);
  return settled;
}

// The reference and, beside it, the links to the guides.
export function ApiReference({ active }: { active: boolean }) {
  return (
    <>
      <ApiReferenceCard active={active} />
      <GuideLinks />
    </>
  );
}

function ApiReferenceCard({ active }: { active: boolean }) {
  const [open, setOpen] = useState(false);
  const [operations, setOperations] = useState<ApiOperation[]>();
  const [failure, setFailure] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [query, setQuery] = useState("");
  const settledQuery = useSettledQuery(query);
  const searchRef = useRef<HTMLInputElement>(null);
  const retryRef = useRef<HTMLButtonElement>(null);
  const retryFocus = useRef(false);
  const results = searchApiReference(operations ?? [], settledQuery);
  useEffect(() => {
    if (!active || !open || operations) return;
    const controller = new AbortController();
    setFailure(false);
    const timeout = setTimeout(() => {
      setFailure(true);
      controller.abort();
    }, 15000);
    async function load() {
      try {
        // Passes the page's request gate like every other request.
        const response = await pageGate.pass(() => fetch(`${docsDirectory}/openapi.json`, {
          credentials: "same-origin",
          signal: controller.signal,
        }));
        if (!response.ok) throw new Error("API reference unavailable.");
        const next = readApiReference(await response.json());
        if (!controller.signal.aborted) setOperations(next);
      } catch {
        if (!controller.signal.aborted) setFailure(true);
      } finally {
        clearTimeout(timeout);
      }
    }
    void load();
    return () => {
      clearTimeout(timeout);
      controller.abort();
    };
  }, [active, open, operations, attempt]);
  useEffect(() => {
    if (!active || !open) {
      retryFocus.current = false;
      return;
    }
    if (!retryFocus.current) return;
    const target = operations
      ? searchRef.current
      : failure
        ? retryRef.current
        : null;
    if (target) {
      retryFocus.current = false;
      target.focus();
    }
  }, [active, open, operations, failure]);

  return (
    <section
      className="contract-card api-reference"
      aria-labelledby="api-reference-heading"
    >
      <div className="api-reference-heading">
        <h3 className="contract-card-heading" id="api-reference-heading">
          <BookOpen size={18} aria-hidden="true" /> API reference
        </h3>
        <a
          className={buttonVariants({ variant: "outline", size: "sm" })}
          href={`${docsDirectory}/index.html`}
          target="_blank"
          rel="noopener"
        >
          Open standalone reference
          <span className="sr-only"> (opens in a new tab)</span>{" "}
          <ArrowUpRight size={15} aria-hidden="true" />
        </a>
      </div>
      <details onToggle={(event) => setOpen(event.currentTarget.open)}>
        <summary>Browse and search API endpoints</summary>
        <div className="api-reference-content">
          {failure ? (
            <div>
              <p role="alert" className="inline-error">
                The bundled OpenAPI reference could not be loaded.
              </p>
              <Button
                type="button"
                variant="outline"
                ref={retryRef}
                onClick={() => {
                  retryFocus.current = true;
                  setAttempt((previous) => previous + 1);
                }}
              >
                <RefreshCw size={15} aria-hidden="true" /> Retry reference
              </Button>
            </div>
          ) : operations ? (
            <>
              <div className="search-field api-reference-search">
                <Search size={15} aria-hidden="true" />
                <Input
                  type="search"
                  ref={searchRef}
                  aria-label="Search API endpoints"
                  placeholder="Filter by method, path, or schema"
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                />
                {query && (
                  <button
                    type="button"
                    aria-label="Clear API search"
                    onClick={() => {
                      setQuery("");
                      searchRef.current?.focus();
                    }}
                  >
                    <X size={15} aria-hidden="true" />
                  </button>
                )}
              </div>
              <p
                role="status"
                aria-atomic="true"
                className="section-description"
              >
                {results.length
                  ? `${results.length} of ${operations.length} endpoints`
                  : "No endpoints match your search."}
              </p>
              {results.length > 0 && (
                <ul className="api-reference-endpoints">
                  {results.map((operation) => (
                    <Endpoint
                      key={`${operation.method} ${operation.path}`}
                      operation={operation}
                    />
                  ))}
                </ul>
              )}
            </>
          ) : (
            <p role="status" className="section-description">
              Loading API reference…
            </p>
          )}
        </div>
      </details>
    </section>
  );
}
