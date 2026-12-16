-- oldest_supported: 1
-- The document table, its sequence and the columns derived from the body (AR-29).
CREATE TABLE documents (
    seq BIGINT GENERATED ALWAYS AS IDENTITY UNIQUE,
    kind TEXT NOT NULL,
    id TEXT NOT NULL,
    team TEXT NOT NULL,
    body TEXT NOT NULL,
    data JSONB NOT NULL,
    digest TEXT NOT NULL,
    status TEXT,
    changed_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    not_before TIMESTAMPTZ,
    waits_for TEXT,
    -- The body's shape (AR-26), derived in the same write, for finding rows to rewrite.
    shape INTEGER NOT NULL DEFAULT 1,
    claimed_by TEXT,
    PRIMARY KEY (kind, id, team)
);
CREATE INDEX documents_listing ON documents (kind, team, seq DESC);
CREATE INDEX documents_by_status ON documents (kind, team, status, seq DESC);
CREATE INDEX documents_by_shape ON documents (kind, shape);
CREATE INDEX documents_claimable ON documents (seq)
    WHERE kind = 'run' AND status IN ('queued', 'recovering') AND claimed_by IS NULL;
