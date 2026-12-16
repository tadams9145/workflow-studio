-- The script that creates the two database roles (07-INFRASTRUCTURE.md sections 5 and 6;
-- IN-15, AR-26, 06-SPECS.md section 2.2 item 7). Written on paper: never run from here.
--
-- Run once for each environment, in the second pass, by the database server's Entra
-- administrator: the group that is empty in normal running and filled only through
-- just-in-time elevation (ID-10). It signs in to the database with its own Entra token. No
-- password exists, and none is created. Run it again after a restore to a new server, if
-- the restore did not keep the two roles (07 section 7, "Database roles after a restore").
--
-- Variables, all passed on the command line and none written in this file:
--   database               the product's database
--   application_role       the role `studio` signs in as; named for its managed identity
--   application_object_id  that identity's object id, read from pass 1's output at the keyboard
--   migration_role         the role the `migrate` job signs in as
--   migration_object_id    that identity's object id
--
-- Example (placeholders only):
--   psql -X "host=<<database-host>> dbname=postgres user=<<entra-administrator-role>> sslmode=verify-full" \
--        -v database=<<database>> -v application_role=<<studio-identity-name>> \
--        -v application_object_id=<<studio-principal-id>> -v migration_role=<<migrate-identity-name>> \
--        -v migration_object_id=<<migrate-principal-id>> -f deploy/platform/database-roles.sql
--
-- POINT TO CHECK (07 section 7, "Database sign-in without a password"): that a user-assigned
-- managed identity can be a database role, with password sign-in off. No fallback is
-- acceptable; if it does not hold, stop and tell the owner.
\set ON_ERROR_STOP on

-- Principal administration belongs in postgres. Only a separate product database
-- may receive grants. Keep the connection target a plain identifier.
SELECT current_database() = 'postgres'
   AND :'database' ~ '^[a-z][a-z0-9_]{0,62}$'
   AND :'database' NOT IN ('postgres','template0','template1','azure_maintenance','azure_sys')
   AND EXISTS (SELECT 1 FROM pg_database WHERE datname = :'database' AND NOT datistemplate)
   AND :'application_role' <> :'migration_role'
   AND :'application_object_id'::uuid <> :'migration_object_id'::uuid AS valid_target \gset
\if :valid_target
\else
  DO $$ BEGIN RAISE EXCEPTION 'Check administrator database, product database and distinct identities'; END $$;
\endif

-- The two roles, made from Entra identities and only if they do not exist.
SELECT format('SELECT pgaadauth_create_principal_with_oid(%L, %L, ''service'', false, false)',
              :'application_role', :'application_object_id')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'application_role') \gexec

SELECT format('SELECT pgaadauth_create_principal_with_oid(%L, %L, ''service'', false, false)',
              :'migration_role', :'migration_object_id')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'migration_role') \gexec

-- A previous role with the right name can still refer to a different identity.
WITH mappings AS (
  SELECT rolname AS rolename, coalesce(to_jsonb(p)->>'objectId', to_jsonb(p)->>'objectid')::uuid AS oid
  FROM pgaadauth_list_principals(false) AS p
)
SELECT EXISTS (SELECT 1 FROM mappings WHERE rolename = :'application_role' AND oid = :'application_object_id'::uuid)
   AND EXISTS (SELECT 1 FROM mappings WHERE rolename = :'migration_role' AND oid = :'migration_object_id'::uuid)
   AS identities_match \gset
\if :identities_match
\else
  DO $$ BEGIN RAISE EXCEPTION 'Database role identity mismatch'; END $$;
\endif

\connect -reuse-previous=on :database
SELECT current_database() = :'database' AS connected_to_product \gset
\if :connected_to_product
\else
  DO $$ BEGIN RAISE EXCEPTION 'Unexpected product database'; END $$;
\endif
BEGIN;

-- The migration role owns the schema and everything in it. The application role cannot.
ALTER SCHEMA public OWNER TO :"migration_role";
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"database" TO :"migration_role";
GRANT CONNECT ON DATABASE :"database" TO :"application_role";

-- The application role may read and write rows in the product's tables, and use their
-- sequences. It may not create, alter, drop, truncate or own anything: PC-19 shows that.
GRANT USAGE ON SCHEMA public TO :"application_role";
GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO :"application_role";
GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO :"application_role";

-- Tables the migration job makes later carry the same rights, so no migration has to grant them.
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO :"application_role";
ALTER DEFAULT PRIVILEGES FOR ROLE :"migration_role" IN SCHEMA public
  GRANT USAGE, SELECT ON SEQUENCES TO :"application_role";
COMMIT;
