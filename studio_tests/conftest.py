"""Keeps this folder on the import path for its shared test helpers.

The no-socket guard and the synthetic key are installed by the root conftest.
"""

# Lane 7B1 moved every database handle behind the store. Tests written before then, the
# principle tests among them, stay byte for byte as they were and reach stored rows through
# the store's test helper under their old name. Nothing in workflow_studio_server defines ``db``.
from workflow_studio_server.runtime import Studio  # noqa: E402
from workflow_studio_server.store.testing import legacy_handle  # noqa: E402

# ``with studio.db:`` is the store's real write transaction; the rest is its one connection.
Studio.db = property(legacy_handle)  # type: ignore[attr-defined]
