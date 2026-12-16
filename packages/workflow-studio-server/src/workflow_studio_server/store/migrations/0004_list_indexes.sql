-- oldest_supported: 1
-- Highest release version of one workflow. Do not rewrite documents or change admission.
CREATE INDEX IF NOT EXISTS list_release_version ON documents
    (team, (data #>> '{workflow_id}'),
     (CASE WHEN (data #>> '{version}') ~ '^[1-9][0-9]{0,18}$'
           THEN CAST((data #>> '{version}') AS numeric) END) DESC, id)
    WHERE kind='release';
