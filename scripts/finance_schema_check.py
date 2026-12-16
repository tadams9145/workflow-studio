"""Compile the exact generated Finance TypeScript client and compare input validation."""

import argparse
import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, cast

from offline_packages import install_typescript_tarball
from workflow_studio_sdk import Client, StudioRequestError, generate_client
from workflow_studio_sdk.release_contract import ReleaseContract

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--project", type=Path, required=True)
    args = parser.parse_args()
    project = args.project.resolve()
    contract = ReleaseContract.load((project / "generated/release.contract.json").read_bytes())
    python_source = project / "generated/workflow.py"
    typescript_source = project / "generated/workflow.ts"
    assert python_source.read_text() == generate_client(contract, "python")
    assert typescript_source.read_text() == generate_client(contract, "typescript")
    spec = importlib.util.spec_from_file_location("finance_schema_workflow", python_source)
    assert spec and spec.loader
    generated = importlib.util.module_from_spec(spec)
    sys.dont_write_bytecode = True
    spec.loader.exec_module(generated)
    # Local validation must never need a transport, submission or observer.
    bound = generated.bind(cast(Client, None))
    example = json.dumps(contract.release.material.spec.example_input, separators=(",", ":"))
    cases = {
        "valid": example,
        "float_revision": example.replace('"revision":3', '"revision":3.0'),
        "exponent_revision": example.replace('"revision":3', '"revision":3e0'),
        "boolean_revision": example.replace('"revision":3', '"revision":true'),
        "null_revision": example.replace('"revision":3', '"revision":null'),
        "string_revision": example.replace('"revision":3', '"revision":"3"'),
        "extra_field": example[:-1] + ',"extra":true}',
        "missing_field": json.dumps(
            {key: value for key, value in json.loads(example).items() if key != "agreement_id"}
        ),
    }
    results: dict[str, bool] = {}
    for name, document in cases.items():
        try:
            bound.validate_inputs(json.loads(document))
            results[name] = True
        except StudioRequestError:
            results[name] = False
    with tempfile.TemporaryDirectory(prefix="workflow-studio-finance-typescript-") as scratch:
        directory = Path(scratch)
        package = install_typescript_tarball(
            project / "workflow-studio-client-0.8.1.tgz", directory, "0.8.1"
        )
        (directory / "package.json").write_text('{"type":"module"}\n')
        shutil.copyfile(typescript_source, directory / "workflow.ts")
        subprocess.run(
            [
                str(ROOT / "studio-ui/node_modules/.bin/tsc"),
                "--strict",
                "--exactOptionalPropertyTypes",
                "--skipLibCheck",
                "--target",
                "ES2022",
                "--module",
                "NodeNext",
                "--outDir",
                str(directory / "compiled"),
                str(directory / "workflow.ts"),
            ],
            cwd=directory,
            check=True,
            timeout=60,
        )
        script = directory / "check.mjs"
        script.write_text("""import { readFileSync } from "node:fs";
import { bind } from "./compiled/workflow.js";
import { Client } from "@workflow-studio/client";
import { parseWireJson } from "./node_modules/@workflow-studio/client/dist/canonical.js";
let calls = 0;
const bound = bind(new Client(async () => { calls++; throw Error("Unexpected transport call"); }));
const results = {};
for (const [name, text] of Object.entries(JSON.parse(readFileSync(0, "utf8")))) {
  try { bound.validateInputs(parseWireJson(text)); results[name] = true; }
  catch { results[name] = false; }
}
if (calls) throw Error("Validation called transport");
console.log(JSON.stringify(results));
""")
        observed: Any = json.loads(
            subprocess.run(
                ["node", str(script)],
                cwd=directory,
                input=json.dumps(cases),
                text=True,
                capture_output=True,
                check=True,
                timeout=60,
            ).stdout
        )
        assert results == observed == {name: name == "valid" for name in cases}, (results, observed)
        assert package.is_relative_to(directory)
    print(
        json.dumps(
            {
                "generated_typescript_compiled": True,
                "validation_parity": results,
                "validation_transport_calls": 0,
                "release_id": contract.release.id,
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
