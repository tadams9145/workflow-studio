-- oldest_supported: 1
-- Derived scheduling keys only. Preserve document bytes, signatures and sequence numbers.
CREATE INDEX IF NOT EXISTS generic_status ON documents (status,team,id,(data #>> '{_source_hold,since}'),(coalesce((data #>> '{_state_since}'),(data #>> '{created_at}')))) WHERE kind='run';
CREATE INDEX IF NOT EXISTS generic_ready ON documents ((greatest(coalesce((data #>> '{not_before}'),''),coalesce((data #>> '{_source_hold,next_at}'),'')))) WHERE kind='run' AND status IN ('queued','recovering') AND claimed_by IS NULL;
CREATE INDEX IF NOT EXISTS generic_held ON documents ((data #>> '{_source_hold,since}')) WHERE kind='run' AND status IN ('queued','recovering');
CREATE INDEX IF NOT EXISTS generic_review ON documents (team,(data #>> '{_review_id}')) WHERE kind='run' AND status='awaiting_review';
CREATE INDEX IF NOT EXISTS generic_expiry ON documents ((coalesce((data #>> '{packet,expires_at}'),''))) WHERE kind='review' AND coalesce(status,'pending')='pending';
CREATE INDEX IF NOT EXISTS generic_created ON documents ((data #>> '{packet,created_at}')) WHERE kind='review' AND coalesce(status,'pending')='pending';
CREATE INDEX IF NOT EXISTS generic_refresh ON documents ((coalesce((data #>> '{_refresh_at}'),'')),team,id) WHERE kind='run' AND status='awaiting_review';
CREATE INDEX IF NOT EXISTS generic_release ON documents (team,(data #>> '{release_id}')) WHERE kind='run' AND status IN ('queued','recovering','awaiting_review');
CREATE INDEX IF NOT EXISTS generic_retired ON documents ((CASE WHEN (data #>> '{retired_from}')='active' THEN (data #>> '{changed_at}') ELSE '' END)) WHERE kind='release_governance' AND status='retired';
