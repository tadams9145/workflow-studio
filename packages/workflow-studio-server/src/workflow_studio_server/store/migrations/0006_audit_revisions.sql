-- oldest_supported: 1
-- Content-free, transactional witnesses. A rolled-back write cannot invalidate
-- a reader, and an older build writing documents advances the same counters.
CREATE TABLE studio_audit_revisions (
    team TEXT PRIMARY KEY,
    journal BIGINT NOT NULL DEFAULT 0,
    rewrites BIGINT NOT NULL DEFAULT 0,
    authority BIGINT NOT NULL DEFAULT 0,
    bindings BIGINT NOT NULL DEFAULT 0
);

CREATE FUNCTION studio_note_audit_revision() RETURNS trigger
LANGUAGE plpgsql AS $revision$
DECLARE
    workspace TEXT;
    label TEXT;
    appended BOOLEAN;
    links BOOLEAN;
BEGIN
    IF TG_OP = 'DELETE' THEN
        workspace := OLD.team;
        label := OLD.kind;
    ELSE
        workspace := NEW.team;
        label := NEW.kind;
    END IF;
    -- A direct SQL move invalidates both the origin and the destination.
    IF TG_OP = 'UPDATE' AND (OLD.team, OLD.kind) IS DISTINCT FROM (NEW.team, NEW.kind) THEN
        INSERT INTO studio_audit_revisions (team, rewrites) VALUES (OLD.team, 1)
        ON CONFLICT (team) DO UPDATE SET rewrites = studio_audit_revisions.rewrites + 1;
    END IF;
    appended := label IN ('security_audit', 'audit_access');
    links := label IN ('request', 'type_request',
                       'attachment_download_intent', 'attachment_download_receipt');
    IF NOT appended AND NOT links AND label NOT IN (
        'operation', 'operation_governance', 'release', 'release_governance',
        'activation_replay', 'activation_replay_index', 'logic_version', 'logic_sharing',
        'logic_approval', 'principal', 'finance_grant', 'finance_disposition',
        'review', 'run', 'calling_application', 'scope_grant', 'caller_block',
        'certification', 'audit_acknowledgment', 'pricing_v2_run', 'pricing_v2_result',
        'receipt', 'receipt_source', 'broker_receipt', 'broker_attempts', 'broker_intent'
    ) THEN
        RETURN NULL;
    END IF;
    INSERT INTO studio_audit_revisions (team, journal, rewrites, authority, bindings)
    VALUES (workspace, appended::int, (appended AND TG_OP <> 'INSERT')::int,
            (NOT appended AND NOT links)::int, links::int)
    ON CONFLICT (team) DO UPDATE SET
        journal = studio_audit_revisions.journal + excluded.journal,
        rewrites = studio_audit_revisions.rewrites + excluded.rewrites,
        authority = studio_audit_revisions.authority + excluded.authority,
        bindings = studio_audit_revisions.bindings + excluded.bindings;
    RETURN NULL;
END;
$revision$;

CREATE TRIGGER studio_document_revision
AFTER INSERT OR UPDATE OF kind, id, team, body, digest OR DELETE ON documents
FOR EACH ROW EXECUTE FUNCTION studio_note_audit_revision();
