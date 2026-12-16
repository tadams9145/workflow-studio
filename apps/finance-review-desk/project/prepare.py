"""Generate a Finance consumer from an explicit immutable Studio release."""

import argparse
import json
import sys
from pathlib import Path

from workflow_studio_sdk import Client, ReleaseContract, StudioRequestError, generate_client
from workflow_studio_sdk.release_comparison import compare_releases


def prepare_candidate(
    client: Client,
    release_id: str,
    baseline_contract_path: Path,
    output: Path,
    *,
    acknowledge_behavior_change: bool = False,
) -> ReleaseContract:
    """Compare releases and write a fresh pin using the caller's authenticated client."""
    if output.exists() or output.is_symlink():
        raise ValueError("Use a new output directory; existing pinned clients are preserved.")
    baseline = ReleaseContract.load(baseline_contract_path.read_bytes())
    contract = client.get_release_contract(release_id)
    comparison = compare_releases(baseline, contract)
    if comparison.status == "breaking":
        raise ValueError(
            "This release changes the Finance consumer contract; update and test the application first."
        )
    if comparison.status == "review_required" and not acknowledge_behavior_change:
        raise ValueError(
            "Review and rehearse the changed behavior, then explicitly acknowledge it."
        )

    files = {
        "workflow.py": generate_client(contract, "python"),
        "workflow.ts": generate_client(contract, "typescript"),
        "compatibility.json": comparison.model_dump_json(indent=2) + "\n",
        "release.contract.json": contract.dumps(),
    }
    output.mkdir(parents=True)
    created: list[Path] = []
    try:
        for filename, contents in files.items():
            path = output / filename
            with path.open("x", encoding="utf-8", newline="\n") as artifact:
                created.append(path)
                artifact.write(contents)
    except BaseException:
        for path in created:
            path.unlink()
        output.rmdir()
        raise
    return contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--release", required=True)
    parser.add_argument("--baseline-contract", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--acknowledge-behavior-change", action="store_true")
    args = parser.parse_args()
    code = sys.stdin.readline(513).strip()
    if not code or len(code) > 512:
        parser.error("Supply one current Studio fixture access code on standard input.")
    try:
        with Client.loopback(args.origin) as client:
            client.sign_in_fixture(code)
            contract = prepare_candidate(
                client,
                args.release,
                args.baseline_contract,
                args.output,
                acknowledge_behavior_change=args.acknowledge_behavior_change,
            )
    except (OSError, ValueError, StudioRequestError) as exc:
        parser.error(str(exc))
    print(
        json.dumps(
            {
                "release_id": contract.release.id,
                "release_digest": contract.release.digest,
                "output": str(args.output),
            }
        )
    )


if __name__ == "__main__":
    main()
