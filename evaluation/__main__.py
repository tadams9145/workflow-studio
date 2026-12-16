"""Run both evaluation sets against one configured model adapter and write the result.

    python -m evaluation --adapter scripted --out .demo-tmp/evaluation/result.json

It is run only on request, never in the gate against anything but the scripted adapter or the
hostile stand-in, and never in the production profile. The ``gateway`` adapter reads its three
settings from the environment and is used only with ``--live-model``, after Finance has set the
accuracy pass mark and the owner has said so in the session (``10-RULES.md`` rule 8).
"""

import argparse
import json
import os
import sys
from pathlib import Path

from workflow_studio_server.model_adapter import AdapterSettingError, ModelAdapter, from_setting

from .harness import evaluate
from .standins import HostileModel

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = ("scripted", "none", "hostile-stand-in", "gateway")


def _model(name: str, live: bool) -> ModelAdapter:
    if name == "hostile-stand-in":
        return HostileModel()
    if name == "gateway" and not live:
        raise AdapterSettingError("The gateway adapter calls a live model. Add --live-model.")
    return from_setting(name, os.environ)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation", description=__doc__)
    parser.add_argument("--adapter", choices=ADAPTERS, required=True)
    parser.add_argument("--out", type=Path, required=True, help="A new file under .demo-tmp/")
    parser.add_argument("--live-model", action="store_true", help="Allow the gateway adapter")
    parser.add_argument(
        "--no-workflow", action="store_true", help="Skip the pricing review's workflow property"
    )
    args = parser.parse_args(argv)
    for setting in ("STUDIO_PROFILE", "BROKER_PROFILE"):
        if os.environ.get(setting, "development") != "development":
            parser.error(f"{setting} is not development. Evaluation never runs in production.")
    out = args.out.resolve()
    if ROOT / ".demo-tmp" not in out.parents or out.exists():
        parser.error("Write the result to a new file under .demo-tmp/.")
    try:
        model = _model(args.adapter, args.live_model)
    except AdapterSettingError as error:
        parser.error(str(error))
    result = evaluate(model, adapter=args.adapter, workflow=not args.no_workflow)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(
        f"Wrote {out.relative_to(ROOT)}. Adversarial pass mark held: {result['adversarial_passed']}"
    )
    return 0 if result["adversarial_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
