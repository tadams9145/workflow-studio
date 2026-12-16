# Store authentication key

The Studio constructor accepts `key_provider: Callable[[], bytes]`. If omitted it reads exactly one of `STUDIO_STORE_MAC_KEY` (hex) or `STUDIO_STORE_MAC_KEY_FILE` (absolute, non-symlink file containing hex). The key must contain at least 32 bytes. Missing, conflicting or malformed configuration refuses startup before the database is created. Never put the key in SQLite, a workflow, a request, a committed configuration file, or the database backup set.

For disconnected tests, the root conftest supplies an ephemeral synthetic key independently of the database. Tests of the provider explicitly replace or remove it. Local operators must provision their own key outside the store through their approved secret mechanism. This change does not automatically generate a persistent secret or install a service.

Document MACs bind the format/version, record kind, ID, workspace and canonical content. Finance writes and native LangGraph checkpoint writes use the same authenticated storage path. A separately derived HMAC key signs event cursors; the old database cursor-key table is no longer created or used. Content digests in SDK evidence remain non-secret public hashes, separate from the database MAC.

Unsigned legacy databases and databases opened with another key are refused. No automatic re-signing or migration is provided: that would bless potentially altered records. Preserve a legacy store and its evidence for a separately reviewed migration or use a new disposable synthetic store. Key rotation, enterprise Key Vault wiring, retention and recovery are platform work.

This is row tamper detection, not encryption, full rollback detection, or an append-only external audit log. A valid old signed snapshot can still restore old grants. Q14's independent journal and reconciliation remain necessary. Deletion detection and privileged process/key compromise require controls outside this local database boundary.
