"""The presenter can identify the simulations before claiming what the demo proves."""

from pathlib import Path

from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

from scripts.build_api_docs import HTML

ROOT = Path(__file__).resolve().parents[1]


def test_studio_identifies_simulated_data_model_sources_and_storage(tmp_path):
    studio = Studio(tmp_path / "disclosures.sqlite")
    try:
        title = create_app(studio).openapi()["info"]["title"]
        assert title.startswith("Workflow Studio") and "synthetic" in title
    finally:
        studio.close()
    assert "Workflow Studio" in (ROOT / "studio-ui/index.html").read_text()
    assert "Workflow Studio" in HTML
    disclosures = (ROOT / "docs/DEMO.md").read_text().lower()
    for term in ("scripted", "sap", "synthetic", "sqlite", "replica", "restart", "local studio"):
        assert term in disclosures
