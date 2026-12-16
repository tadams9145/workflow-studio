"""Open the packaged synthetic Studio seed in a foreground local host."""

import argparse
from pathlib import Path

import workflow_studio_server
from workflow_studio_server.server import DevServerError, run_server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--port", type=int, default=8843)
    args = parser.parse_args()
    if not args.database.is_file():
        parser.error("Use the workspace seed created by bootstrap.py.")
    try:
        run_server(
            args.port,
            Path(workflow_studio_server.__file__).parent / "ui",
            args.database,
            review_fixtures=True,
        )
    except DevServerError as error:
        parser.error(error.message)


if __name__ == "__main__":
    main()
