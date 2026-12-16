"""The image holds the store's migrations (lane 7B2): the build context admits them."""

from pathlib import Path

from workflow_studio_server.store.migrate import MIGRATIONS

from studio_tests.test_pricing_deployment_files import _included_in_context

ROOT = Path(__file__).resolve().parents[1]


def test_every_migration_is_in_the_image_build_context():
    rules = (ROOT / ".dockerignore").read_text().splitlines()
    files = sorted(MIGRATIONS.glob("*.sql"))
    assert files
    for path in files:
        relative = path.relative_to(ROOT).as_posix()
        for minimum in (0, 1):
            assert _included_in_context(relative, rules, recursive_minimum=minimum), relative
    # Nothing else in the folder is admitted.
    assert not _included_in_context(
        "packages/workflow-studio-server/src/workflow_studio_server/store/migrations/notes.txt",
        rules,
        recursive_minimum=0,
    )
