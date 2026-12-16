import { execFileSync } from "node:child_process";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";

export const runId = `run_${"a".repeat(24)}`;
export const reviewId = `rev_${"b".repeat(24)}`;
export const workflowId = "supplier.approval-v1";
const time = "2026-11-12T12:00:00Z";
const releaseId = `rel_${"c".repeat(24)}`;
const receiptId = `rcp_${"d".repeat(24)}`;
const otherReviewId = `rev_${"e".repeat(24)}`;
export const unknownRunId = `run_${"f".repeat(24)}`;
const digest = "0".repeat(64);
const { content } = JSON.parse(
  await readFile(
    new URL("../examples/service_brief.bundle.json", import.meta.url),
    "utf8",
  ),
);
export const draft = { spec: content.workflow, revision: 1, saved_at: time };
export const otherDraft = {
  ...draft,
  spec: { ...draft.spec, id: workflowId, name: "Linked supplier workflow" },
};
export const step = {
  node_id: "read-source",
  label: "Read source",
  sequence: 1,
  status: "completed",
  receipt_id: receiptId,
  time,
};
const run = {
  id: runId,
  release_id: releaseId,
  release_digest: digest,
  workflow_name: otherDraft.spec.name,
  version: 2,
  status: "awaiting_review",
  inputs: {},
  steps: [step],
  receipts: { [step.node_id]: receiptId },
  approval: { review_id: reviewId, packet_digest: digest, status: "pending" },
  result: null,
  reason: null,
  created_at: time,
  finished_at: null,
};
export const receipt = {
  id: receiptId,
  run_id: runId,
  node_id: step.node_id,
  operation_id: "route.test.source",
  invocation_id: "inv_test",
  release_digest: digest,
  content_digest: digest,
  captured_at: time,
  payload: { value: "synthetic" },
  lineage: {},
};
const packet = {
  packet: {
    schema_version: 1,
    id: reviewId,
    run_id: runId,
    workflow_id: workflowId,
    release_id: releaseId,
    release_digest: digest,
    node_id: step.node_id,
    submitter: "author",
    fields: { value: "synthetic" },
    origins: { value: "derived" },
    receipt_digests: {},
    created_at: time,
    expires_at: "2099-01-01T00:00:00Z",
    evidence_max_age_seconds: 3600,
  },
  packet_digest: digest,
  status: "pending",
  decision: null,
};
const secondPacket = {
  ...packet,
  packet: { ...packet.packet, id: otherReviewId },
};
export const responses = new Map([
  [
    "/api/session",
    {
      csrf: "fixture",
      subject: "reviewer",
      team: "lab",
      permissions: ["read", "author", "review", "submit"],
    },
  ],
  ["/api/workflows", [draft]],
  [`/api/workflows/${workflowId}`, otherDraft],
  [
    "/api/catalog",
    content.operations.map((operation) => ({ operation, status: "approved" })),
  ],
  ["/api/runs", [run]],
  [`/api/runs/${runId}`, run],
  [`/api/runs/${runId}/evidence/${receiptId}`, receipt],
  ["/api/reviews", [packet, secondPacket]],
  [`/api/reviews/${reviewId}`, packet],
  [`/api/reviews/${otherReviewId}`, secondPacket],
]);
/** Use the actual offline generators and release endpoint envelope for Workbench. */
export function workbenchFixtures(python) {
  const fixture = JSON.parse(
    execFileSync(
      python,
      [
        "-B",
        "-c",
        `
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from workflow_studio_sdk.integration import generate_integration_project
from workflow_studio_sdk.release_contract import ReleaseContract
from workflow_studio_server.runtime import Studio

with TemporaryDirectory(prefix="workflow-studio-ui-release-") as directory:
    studio = Studio(Path(directory) / "rehearsal.sqlite")
    try:
        release = studio.publish("lab", "service-brief", 1)
        contract = ReleaseContract.model_validate({"schema_version": 1, "release": release})
        projects = {}
        for language in ("python", "typescript"):
            files = generate_integration_project(contract, language)
            projects[language] = {"files": files, "manifest": json.loads(files["consumer-lock.json"])}
        print(json.dumps({
            "summary": {name: value for name, value in release.items() if name != "material"},
            "contract": contract.dumps(),
            "projects": projects,
        }))
    finally:
        studio.close()
`,
      ],
      { cwd: fileURLToPath(new URL("../", import.meta.url)), encoding: "utf8" },
    ),
  );
  const release = fixture.summary;
  const root = `/api/releases/${release.id}`;
  return {
    ...fixture,
    responses: new Map([
      ["/api/releases", JSON.stringify([release])],
      [`${root}/contract`, fixture.contract],
      ...Object.entries(fixture.projects).map(([language, project]) => [
        `${root}/integration?language=${language}`,
        JSON.stringify(project),
      ]),
    ]),
    acknowledgement: {
      ...run,
      id: `run_${"1".repeat(24)}`,
      release_id: release.id,
      release_digest: release.digest,
      version: release.version,
      workflow_name: draft.spec.name,
      status: "queued",
      approval: undefined,
      steps: [],
      receipts: {},
    },
  };
}

export function archiveContents(python, path) {
  return JSON.parse(
    execFileSync(
      python,
      [
        "-B",
        "-c",
        "import base64, json, sys, zipfile\nwith zipfile.ZipFile(sys.argv[1]) as archive:\n assert archive.testzip() is None\n print(json.dumps({name: base64.b64encode(archive.read(name)).decode() for name in archive.namelist()}))",
        path,
      ],
      { encoding: "utf8" },
    ),
  );
}

export function encodedFiles(files) {
  return Object.fromEntries(
    Object.entries(files).map(([name, text]) => [
      name,
      Buffer.from(text).toString("base64"),
    ]),
  );
}

export function openApiFixture(python) {
  return execFileSync(
    python,
    [
      "-B",
      "-c",
      `
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

with TemporaryDirectory(prefix="workflow-studio-ui-openapi-") as directory:
    studio = Studio(Path(directory) / "rehearsal.sqlite")
    try:
        print(json.dumps(create_app(studio).openapi()))
    finally:
        studio.close()
`,
    ],
    { cwd: fileURLToPath(new URL("../", import.meta.url)), encoding: "utf8" },
  );
}
