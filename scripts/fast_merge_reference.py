"""Run the pinned 6B comparison and emit only its status and match classes."""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from pathlib import Path
from types import ModuleType

CLASSES = ("address", "email", "guid", "host", "person", "resource")
MATCH_LINE = re.compile(r"Environment value \((" + "|".join(CLASSES) + r")\) in a release file: .+")
MATCH_HEADER = [
    "Stop for the owner (10-RULES.md section 4; rule 17): an environment value is",
    "outside source-of-truth/AZURE_INVENTORY.md. Only the path and class are shown.",
]


def classify(code: int, stdout: str, tree: str) -> dict:
    lines = stdout.splitlines()
    if code == 0 and lines == [f"No environment value outside the inventory in {tree[:12]}"]:
        return {"result": "clear", "classes": []}
    if code == 1 and lines[:2] == MATCH_HEADER and lines[2:]:
        matches = [MATCH_LINE.fullmatch(line) for line in lines[2:]]
        if all(matches):
            classes = sorted({match[1] for match in matches if match is not None})
            return {"result": "match", "classes": classes}
    return {"result": "error", "classes": []}


def gate_module(source: bytes, root: Path) -> ModuleType:
    """Load the original source unchanged. Loading it performs no comparison."""
    module = ModuleType("_fast_merge_pinned_gate")
    location = str(root / "scripts/gate_support.py")
    module.__file__ = location
    sys.modules[module.__name__] = module
    exec(compile(source, location, "exec"), module.__dict__)
    return module


def main() -> None:
    result = {"result": "error", "classes": []}
    try:
        repository, tree, reference = sys.argv[1:]
        # The scanner's original stdout stays in this process, and stderr is discarded by
        # the caller. Only the unchanged tree-values command opens the reference.
        with contextlib.redirect_stdout(io.StringIO()) as captured:
            gate = gate_module(sys.stdin.buffer.read(), Path(repository))
            code = gate.main(
                ["tree-values", "--repo", repository, "--tree", tree, "--reference", reference]
            )
        result = classify(code, captured.getvalue(), tree)
    except Exception:
        pass
    print(json.dumps(result))


if __name__ == "__main__":
    main()
