"""A checkout's Studio finds the checkout's interface build with no UI argument.

Lane 7A moved the server from the repository root into
packages/workflow-studio-server/src/workflow_studio_server, four folders deeper. The local
server, the hosted entry point and the SDK's `dev` and `doctor` commands each look for
studio-ui/dist in the checkout when no UI is named; a lookup still made from the old depth
stopped the Access keyboard fixture before it offered any role.
"""

import sys
from pathlib import Path

import pytest
from workflow_studio_sdk import cli
from workflow_studio_server import hosted, server

ROOT = Path(__file__).resolve().parents[1]
CHECKOUT_UI = ROOT / "studio-ui/dist"


def test_the_local_server_and_the_hosted_entry_point_default_to_the_checkouts_build():
    assert server.CHECKOUT_UI == CHECKOUT_UI
    assert hosted.CHECKOUT_UI == CHECKOUT_UI


def test_the_local_server_serves_the_checkouts_build_when_no_ui_is_named(monkeypatch):
    served = []
    monkeypatch.setattr(server, "run_server", lambda port, ui, *a, **k: served.append(ui))
    monkeypatch.setattr(sys, "argv", ["server", "--demo", "--no-worker", "--port", "8800"])
    server.main()
    assert served == [CHECKOUT_UI]


def test_a_named_ui_still_wins(monkeypatch, tmp_path):
    served = []
    monkeypatch.setattr(server, "run_server", lambda port, ui, *a, **k: served.append(ui))
    monkeypatch.setattr(
        sys, "argv", ["server", "--no-worker", "--port", "8800", "--ui-directory", str(tmp_path)]
    )
    server.main()
    assert served == [tmp_path]


def test_the_sdk_finds_the_checkouts_build_beside_the_server_package(monkeypatch):
    index = CHECKOUT_UI / "index.html"
    real = Path.is_file
    # Only the checkout's build counts as present, whatever this machine has built.
    monkeypatch.setattr(
        Path, "is_file", lambda self: self == index or (real(self) and self.name != "index.html")
    )
    _missing, found = cli._runtime_status()
    assert found == CHECKOUT_UI


@pytest.mark.parametrize("module", [server, hosted])
def test_no_server_module_looks_for_the_build_beside_itself(module):
    source = Path(module.__file__).read_text(encoding="utf-8")
    assert 'parents[1] / "studio-ui/dist"' not in source
