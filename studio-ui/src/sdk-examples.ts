import type { Draft, Release } from "./types.ts";

export const sdkLanguages = ["Python", "TypeScript"] as const;
export type SdkLanguage = (typeof sdkLanguages)[number];

export const starterCommands = `workflow-studio init review-starter --template human-review
cd review-starter
workflow-studio doctor
workflow-studio test --review-cases review-cases.json`;

export function authoringExample(language: SdkLanguage, draft: Draft) {
  const workflowId = JSON.stringify(draft.spec.id);
  const file = JSON.stringify(`${draft.spec.id}.json`);
  const revision = draft.revision;
  return language === "Python"
    ? `import json
import os
from pathlib import Path

from workflow_studio_sdk import Client

try:
    spec = json.loads(Path(${file}).read_text(encoding="utf-8"))
except (OSError, ValueError):
    raise SystemExit("Read the exported workflow JSON file.") from None
if not isinstance(spec, dict) or spec.get("id") != ${workflowId}:
    raise SystemExit("Use the exported JSON for this workflow.")

with Client.loopback(os.environ["STUDIO_URL"]) as client:
    if access_code := os.getenv("STUDIO_FIXTURE_ACCESS_CODE"):
        client.sign_in_fixture(access_code)
    saved = client.save(spec, revision=${revision})
    print("Saved revision:", saved["revision"])
    release = client.publish(${workflowId}, revision=saved["revision"])
    print("Published release:", release["id"])
    # This version cannot run yet. A different person, signed in with the
    # release owner role, must activate it from their own session:
    #     client.activate(release_id)
    # The author of a version cannot activate it.
    print("Ask a release owner to activate this version before it runs.")
`
    : `import { readFile } from "node:fs/promises";
import { Client, createLoopbackTransport, type Workflow } from "@workflow-studio/client";

const url = process.env.STUDIO_URL;
if (!url) throw new Error("Set STUDIO_URL to your local Studio URL.");
let spec: Workflow;
try {
  spec = JSON.parse(await readFile(${file}, "utf8"));
} catch {
  throw new Error("Read the exported workflow JSON file.");
}
if (spec?.id !== ${workflowId}) throw new Error("Use the exported JSON for this workflow.");

const client = new Client(createLoopbackTransport(url));
try {
  await client.connect();
  const accessCode = process.env.STUDIO_FIXTURE_ACCESS_CODE;
  if (accessCode) await client.signInFixture(accessCode);
  const saved = await client.save(spec, ${revision});
  console.log("Saved revision:", saved.revision);
  const release = await client.publish(${workflowId}, saved.revision);
  console.log("Published release:", release.id);
  // This version cannot run yet. A different person, signed in with the
  // release owner role, must activate it in Studio first.
  // The author of a version cannot activate it.
  console.log("Ask a release owner to activate this version before it runs.");
} finally {
  client.close();
}
`;
}

export function executionExample(language: SdkLanguage, release: Release) {
  const releaseId = JSON.stringify(release.id);
  return language === "Python"
    ? `import asyncio
import json
import os
from pathlib import Path

from workflow_studio_sdk import AsyncClient, StudioRequestError, StudioWaitTimeout

async def main():
    try:
        inputs = json.loads(Path("inputs.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise SystemExit("Read the run inputs from inputs.json.") from None
    if not isinstance(inputs, dict):
        raise SystemExit("Use a JSON object in inputs.json.")
    # Keep this caller-supplied key with the exact release and input file.
    key = os.environ["STUDIO_REQUEST_KEY"]
    async with await AsyncClient.loopback(os.environ["STUDIO_URL"]) as client:
        if access_code := os.getenv("STUDIO_FIXTURE_ACCESS_CODE"):
            await client.sign_in_fixture(access_code)
        try:
            admitted = await client.submit_run(${releaseId}, inputs, key=key)
        except StudioRequestError as error:
            print("Check Run history before explicitly replaying with key:", error.request_key or key)
            raise SystemExit(1) from None

        print("Accepted run:", admitted.id)
        try:
            run = await client.wait_for_run(admitted.id, timeout=30)
        except (StudioRequestError, StudioWaitTimeout):
            print("Inspect the accepted run in Run history:", admitted.id)
            raise SystemExit(1) from None
        print("Status:", run.status)
        if run.status == "awaiting_review":
            print("Ask an independent reviewer to open Review inbox.")
        if run.result:
            receipt = await client.get_evidence(run.id, run.result.receipt_id)
            print("Result receipt:", receipt.id)

if __name__ == "__main__":
    asyncio.run(main())
`
    : `import { readFile } from "node:fs/promises";
import { Client, createLoopbackTransport, StudioRequestError, StudioWaitTimeout, type JsonValue } from "@workflow-studio/client";

const url = process.env.STUDIO_URL;
const key = process.env.STUDIO_REQUEST_KEY;
if (!url || !key) throw new Error("Set STUDIO_URL and STUDIO_REQUEST_KEY.");
// Keep the caller-supplied key with the exact release and input file.
let inputs: Record<string, JsonValue>;
try {
  inputs = JSON.parse(await readFile("inputs.json", "utf8"));
} catch {
  throw new Error("Read the run inputs from inputs.json.");
}
if (!inputs || typeof inputs !== "object" || Array.isArray(inputs)) {
  throw new Error("Use a JSON object in inputs.json.");
}

async function main(client: Client, requestKey: string) {
  await client.connect();
  const accessCode = process.env.STUDIO_FIXTURE_ACCESS_CODE;
  if (accessCode) await client.signInFixture(accessCode);
  let admitted;
  try {
    admitted = await client.submitRun(${releaseId}, inputs, requestKey);
  } catch (error) {
    const replayKey = error instanceof StudioRequestError ? error.requestKey ?? requestKey : requestKey;
    console.error("Check Run history before explicitly replaying with key:", replayKey);
    process.exitCode = 1;
    return;
  }

  console.log("Accepted run:", admitted.id);
  let run;
  try {
    run = await client.waitForRun(admitted.id, 30_000);
  } catch (error) {
    if (!(error instanceof StudioRequestError || error instanceof StudioWaitTimeout)) throw error;
    console.error("Inspect the accepted run in Run history:", admitted.id);
    process.exitCode = 1;
    return;
  }
  console.log("Status:", run.status);
  if (run.status === "awaiting_review") {
    console.log("Ask an independent reviewer to open Review inbox.");
  }
  if (run.result) {
    const receipt = await client.evidence(run.id, run.result.receipt_id);
    console.log("Result receipt:", receipt.id);
  }
}

const client = new Client(createLoopbackTransport(url));
try {
  await main(client, key);
} finally {
  client.close();
}
`;
}
