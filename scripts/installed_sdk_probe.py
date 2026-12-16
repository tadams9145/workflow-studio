"""Run inside the isolated installation. The parent owns the development listener."""

import sys
from importlib.util import find_spec
from pathlib import Path


def main(profile: str, port: str | None = None) -> None:
    import workflow_studio_sdk as sdk

    assert Path(sdk.__file__).resolve().is_relative_to(sys.prefix)
    assert sdk.Client and sdk.WorkflowBundle
    if profile == "sdk":
        assert find_spec("workflow_studio_server") is None
        assert find_spec("workflow_studio_synthetic") is None
        return

    import workflow_studio_server as runtime
    from workflow_studio_sdk import cli

    assert Path(runtime.__file__).resolve().is_relative_to(sys.prefix)
    assert cli._require_runtime() == Path(runtime.__file__).parent / "ui"
    if profile == "server":
        from workflow_studio_server.store import migrate, postgres

        assert find_spec("workflow_studio_synthetic") is None
        assert [m.number for m in migrate.load()] == list(range(1, postgres.SCHEMA_NUMBER + 1))
        assert cli.main(["doctor"]) == 0
        return

    import workflow_studio_synthetic as synthetic
    from workflow_studio_server.pricing_v2 import real

    assert profile == "development"
    assert Path(synthetic.__file__).resolve().is_relative_to(sys.prefix)
    assert real.mock_source().read("approval-levels").observation.synthetic

    # Exercise the installed CLI's default UI discovery and disposable database.
    # No checkout UI argument, import overrides, or listener doubles are allowed.
    if not port or cli.main(["dev", "--port", port]) != 0:
        raise RuntimeError("The installed local Studio failed to run.")


if __name__ == "__main__":
    main(*sys.argv[1:])
