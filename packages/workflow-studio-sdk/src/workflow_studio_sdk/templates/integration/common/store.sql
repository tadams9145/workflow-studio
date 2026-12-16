CREATE TABLE IF NOT EXISTS intents (
    request_key TEXT PRIMARY KEY,
    release_id TEXT NOT NULL,
    release_digest TEXT NOT NULL,
    inputs TEXT NOT NULL,
    run_id TEXT UNIQUE
);
CREATE TABLE IF NOT EXISTS effects (
    run_id TEXT PRIMARY KEY REFERENCES intents(run_id),
    fields TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS event_checkpoints (
    consumer TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES intents(run_id),
    cursor TEXT,
    sequence INTEGER,
    reconciled_status TEXT,
    PRIMARY KEY (consumer, run_id)
);
CREATE TABLE IF NOT EXISTS event_effects (
    consumer TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES intents(run_id),
    event_id TEXT NOT NULL,
    sequence INTEGER NOT NULL,
    event_type TEXT NOT NULL,
    status TEXT NOT NULL,
    PRIMARY KEY (consumer, run_id, event_id),
    UNIQUE (consumer, run_id, sequence)
);

-- Additive tables keep the original keys, effects and local pricing references readable.
CREATE TABLE IF NOT EXISTS intent_context (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key),
    environment TEXT NOT NULL,
    caller TEXT NOT NULL,
    workflow_id TEXT NOT NULL,
    upstream_event TEXT NOT NULL,
    input_digest TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS admission_refs (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key),
    reference TEXT NOT NULL
);
-- Multiple source-request keys can resolve to the same business run.
CREATE TABLE IF NOT EXISTS admission_runs (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key),
    run_id TEXT NOT NULL REFERENCES intents(run_id)
);
CREATE TABLE IF NOT EXISTS consumed (
    consumer TEXT NOT NULL,
    run_id TEXT NOT NULL REFERENCES effects(run_id),
    PRIMARY KEY (consumer, run_id)
);
CREATE TABLE IF NOT EXISTS abandoned_keys (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key)
);
CREATE TABLE IF NOT EXISTS admission_evidence (
    run_id TEXT PRIMARY KEY REFERENCES intents(run_id),
    resubmission INTEGER,
    terminal TEXT
);

-- Every non-null binding came from a caller-scoped by-key read. An older
-- admission_refs row on its own is only an unverified acknowledgement.
CREATE TABLE IF NOT EXISTS pricing_dispatch (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key),
    state TEXT NOT NULL CHECK (state IN ('not_sent', 'verified')),
    reference TEXT,
    CHECK ((state = 'verified') = (reference IS NOT NULL))
);

-- Earlier generic workers saved POST replies in intents.run_id. Only a
-- caller-scoped key lookup and a matching pinned run can add this binding.
CREATE TABLE IF NOT EXISTS confirmed_runs (
    request_key TEXT PRIMARY KEY REFERENCES intents(request_key),
    run_id TEXT NOT NULL UNIQUE REFERENCES intents(run_id)
);
