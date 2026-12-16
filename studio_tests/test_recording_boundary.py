"""AR-03 keeps SQL document writes and authority writes behind the Studio recorder."""

import ast
from pathlib import Path

from workflow_studio_server.recording import AUTHORITY_KINDS


def test_only_the_recorder_writes_authority_records():
    studio = (
        Path(__file__).resolve().parents[1]
        / "packages/workflow-studio-server/src/workflow_studio_server"
    )
    protected = AUTHORITY_KINDS - {"run", "review"} | {"security_audit", "audit_access"}
    violations = []
    for path in studio.rglob("*.py"):
        if path.name == "recording.py" or (studio / "store") in path.parents:
            continue
        for node in ast.walk(ast.parse(path.read_text())):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                sql = " ".join(node.value.casefold().split())
                if sql.startswith(
                    ("insert into documents", "update documents", "delete from documents")
                ):
                    violations.append((path.name, node.lineno, "document SQL"))
            if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
                continue
            # Draft runs and undecided review packets use the normal store path. Their
            # authoritative projections are checked by the reciprocal verifier.
            if node.func.attr == "write_authority":
                violations.append((path.name, node.lineno, "authority store write"))
            position = {
                "put": 0,
                "insert": 0,
                "_insert": 0,
                "write": 2,
                "write_document": 1,
            }.get(node.func.attr)
            if position is None or len(node.args) <= position:
                continue
            kind = node.args[position]
            if isinstance(kind, ast.Constant) and kind.value in protected:
                violations.append((path.name, node.lineno, kind.value))
    assert violations == []
