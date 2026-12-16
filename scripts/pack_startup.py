"""Check shipped type packs before a supervisor opens a workspace."""

import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

# The exit status of this script's pack check when a shipped type pack is faulty.
PACK_FAULT = 78
FAULT_LIMIT = 1000


def fault_report(message: str) -> bytes:
    """The one line the pack check writes to its report file for a faulty pack.

    The message is cut to plain text of a bounded length, so that every fault can be reported.
    """
    plain = "".join(mark if mark.isprintable() else "?" for mark in message[:FAULT_LIMIT])
    if len(message) > FAULT_LIMIT:
        plain = plain[:-1] + "…"
    return (json.dumps({"code": "type_pack_invalid", "message": plain}) + "\n").encode()


def reported_fault(returncode: int, report: Path) -> str | None:
    """The fault the pack check reported, or None.

    This is the one thing a child writes that is repeated, and only as the exact line
    fault_report() writes for it: nothing added, repeated or padded. Whatever a child prints
    stays withheld.
    """
    if returncode != PACK_FAULT:
        return None
    try:
        with report.open("rb") as kept:
            # Longer than any report, so a larger file is never read whole.
            written = kept.read(16 * FAULT_LIMIT)
        document = json.loads(written)
    except (OSError, ValueError, RecursionError):
        return None
    message = document.get("message") if isinstance(document, dict) else None
    if not isinstance(message, str) or not message:
        return None
    return message if written == fault_report(message) else None


def pack_check(report: Path) -> int:
    """Child mode: check the shipped type packs as every start of the Studio does.

    A fault goes to `report`, apart from anything a pack prints, with the status PACK_FAULT.
    """
    if report.exists() or report.is_symlink():
        raise FileExistsError(report)
    sys.path.insert(0, str(ROOT))
    from workflow_studio_server.offline import install_guard

    install_guard()
    from workflow_studio_server.type_packs import PackFault, format_pack_fault, validate

    try:
        validate()
    except PackFault as fault:
        with report.open("xb") as output:
            output.write(fault_report(format_pack_fault(fault)))
        return PACK_FAULT
    return 0


def check_child(directory: Path, script: Path) -> str | None:
    """Run the pack check before any workspace is prepared; the fault it reports, or None.

    The check is given no store key, so its report cannot repeat one. A check that reports
    no fault changes nothing: the rehearsal goes on as before.
    """
    report = directory / "pack-fault.json"
    environment = {
        name: value
        for name, value in os.environ.items()
        if not name.startswith("STUDIO_STORE_MAC_KEY")
    }
    try:
        done = subprocess.run(
            [sys.executable, str(script), "--pack-check", str(report)],
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=30,
        )
    except subprocess.TimeoutExpired:
        return "The certified type pack check timed out."
    return reported_fault(done.returncode, report)


def report_path(argv: list[str]) -> Path | None:
    if len(argv) != 2 or argv[0] != "--pack-check" or not Path(argv[1]).is_absolute():
        return None
    return Path(argv[1])
