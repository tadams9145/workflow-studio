-- oldest_supported: 1
-- Journal sequences have fixed-width ASCII IDs. Use byte order even on a locale-aware database.
CREATE INDEX documents_journal ON documents (team, id COLLATE "C", kind)
    WHERE kind IN ('security_audit', 'audit_access');
-- Derive the lookup from the exact signed text, never the independently writable query copy.
CREATE INDEX documents_related ON documents (kind, team,
    (CASE WHEN body IS JSON OBJECT THEN
        CASE WHEN kind='request' THEN CAST(body AS jsonb)->>'run_id'
             ELSE CAST(body AS jsonb)->'binding'->>'run_id' END END), id)
    WHERE kind IN ('request', 'attachment_download_intent', 'attachment_download_receipt');
-- Partial indexes skip active work before a retention batch opens any signed rows.
CREATE INDEX retention_run ON documents (team, seq DESC)
    WHERE kind='run' AND status IN ('completed','blocked','rejected');
CREATE INDEX retention_pricing_v2_run ON documents (team, seq DESC)
    WHERE kind='pricing_v2_run' AND status IN ('approved','returned','expired','closed','in_review');
