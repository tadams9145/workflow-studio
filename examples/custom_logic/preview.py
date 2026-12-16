"""Seed fictional custom logic and optionally serve a local Studio UI in the foreground."""

import argparse
import json
import socket
from pathlib import Path
from secrets import token_urlsafe

from collection_examples import (
    completeness_definition,
    procurement_definition,
    procurement_workflow,
)
from fastapi.testclient import TestClient
from fixtures import workflow
from journey import adopt_v2, initial_releases, session
from workflow_studio_server.api import create_app
from workflow_studio_server.demo_identities import seed_local_roles
from workflow_studio_server.runtime import Studio
from workflow_studio_server.server import run_server
from workflow_studio_server.type_packs import PackFault, format_pack_fault, validate


def collection_releases(author, owner):
    totals = author.qualify(author.save_rule(procurement_definition(), 0))
    reviewed = author.publish(procurement_workflow(totals), owner)
    completeness = author.qualify(author.save_rule(completeness_definition(), 0))
    return {
        "review-procurement-totals": (reviewed, totals),
        "inspection-document-completeness": (
            author.publish(workflow("inspection-document-completeness", completeness), owner),
            completeness,
        ),
    }


def seed(database, upgrade_intake):
    codes = {role: token_urlsafe(24) for role in ("developer", "release-owner")}
    service = Studio(database)
    try:
        seed_local_roles(service, "lab")
        app = create_app(
            service, fixture_access={code: ("lab", role) for role, code in codes.items()}
        )
        with (
            session(TestClient(app), codes, "developer") as author,
            session(TestClient(app), codes, "release-owner") as owner,
        ):
            releases = initial_releases(author, owner)
            if upgrade_intake:
                releases["intake-v2"] = adopt_v2(author, owner)
            releases.update(collection_releases(author, owner))
        return {
            name: {
                "release_id": contract.release.id,
                "release_version": contract.release.version,
                "logic_version": rule["version"],
            }
            for name, (contract, rule) in releases.items()
        }
    finally:
        service.close()


def main():
    try:
        # Before the port is probed or the database file is created.
        validate()
    except PackFault as fault:
        raise SystemExit(f"type_pack_invalid: {format_pack_fault(fault)}") from None
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ui-directory", type=Path, required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--upgrade-intake", action="store_true")
    parser.add_argument("--seed-only", action="store_true")
    args = parser.parse_args()
    ui = args.ui_directory.resolve()
    if not (ui / "index.html").is_file():
        parser.error("Supply the directory of a completed local Studio UI build.")
    if not 1024 <= args.port <= 65535:
        parser.error("Supply an unused loopback port in the permitted range.")
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(("127.0.0.1", args.port))
        except OSError:
            parser.error(f"Loopback port {args.port} is already in use.")

    database = args.database.absolute()
    artifacts = (
        database.with_name(database.name + suffix)
        for suffix in ("", ".lock", "-wal", "-shm", "-journal")
    )
    if any(path.exists() or path.is_symlink() for path in artifacts):
        parser.error("Supply a new disposable database path without related files.")
    if not database.parent.is_dir():
        parser.error("Create the disposable workspace directory first.")
    database.touch(exist_ok=False)

    releases = seed(database, args.upgrade_intake)
    print(json.dumps({"database": str(database), "releases": releases}, indent=2), flush=True)
    if not args.seed_only:
        run_server(args.port, ui, database, review_fixtures=True)


if __name__ == "__main__":
    main()
