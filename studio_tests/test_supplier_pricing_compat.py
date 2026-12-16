"""Adding an offered type leaves the published pricing variants stable."""

from pathlib import Path

import pytest
from workflow_studio_sdk.certified_types import builtin
from workflow_studio_server import type_packs

from studio_tests.test_pricing_runtime import _studio
from studio_tests.test_type_parity import ROWS


@pytest.mark.parametrize("include_summary", [True, False], ids=["with-summary", "without-summary"])
def test_pricing_release_matches_its_recorded_digest_beside_supplier(
    tmp_path: Path, include_summary: bool
) -> None:
    assert "supplier-onboarding" in {pack.descriptor.id for pack in type_packs.packs()}
    assert type_packs.get("pricing-review").descriptor.pin() == builtin()[0].pin()
    studio, release = _studio(tmp_path, include_summary=include_summary)  # type: ignore[no-untyped-call]
    try:
        variant = "with-summary" if include_summary else "without-summary"
        assert release["digest"] == ROWS[f"pricing/release/{variant}"]["expect"]["digest"]
    finally:
        studio.close()
