import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import {
  mkdir,
  mkdtemp,
  readFile,
  rm,
  symlink,
  writeFile,
} from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { parseArgs, promisify } from "node:util";

import {
  authoringExample,
  executionExample,
} from "../studio-ui/src/sdk-examples.ts";

const { values: args } = parseArgs({
  options: {
    python: { type: "string" },
    "client-package": { type: "string" },
    help: { type: "boolean" },
  },
});
if (args.help) {
  console.log(
    "Usage: node scripts/sdk_examples_check.mjs --python INSTALLED_SDK_PYTHON --client-package INSTALLED_TYPESCRIPT_PACKAGE_DIRECTORY",
  );
  process.exit(0);
}
assert.ok(
  args.python && args["client-package"],
  "Pass installed Python and TypeScript consumer paths, or use --help.",
);
const python = resolve(args.python);
const tsPackage = resolve(args["client-package"]);
const run = promisify(execFile);
const root = fileURLToPath(new URL("..", import.meta.url));
const studioModules = join(root, "studio-ui", "node_modules");
const bundle = JSON.parse(
  await readFile(join(root, "examples/service_brief.bundle.json"), "utf8"),
);
const draft = {
  spec: bundle.content.workflow,
  revision: 3,
  saved_at: "2026-11-11T00:00:00Z",
};
const date = draft.saved_at;
const release = {
  id: "rel_" + "a".repeat(24),
  workflow_id: draft.spec.id,
  version: 1,
  digest: "b".repeat(64),
  created_at: date,
};
const runId = "run_" + "c".repeat(24);
const receiptId = "rcp_" + "d".repeat(24);
const inputs = draft.spec.example_input;
const key = "studio-snippet-request-key";
const code = "local_fixture_secret_for_test";
const failureMarker = "SENSITIVE_PRIVATE_RESPONSE";
const execution = {
  mode: "durable",
  attempt: 0,
  max_attempts: 3,
  next_node: draft.spec.nodes[0].id,
  step_attempts: {},
  events: [{ sequence: 1, code: "submitted", time: date }],
};
const accepted = {
  id: runId,
  workflow_name: draft.spec.name,
  release_id: release.id,
  release_digest: release.digest,
  version: release.version,
  status: "queued",
  inputs,
  created_at: date,
  finished_at: null,
  steps: [],
  receipts: {},
  result: null,
  reason: null,
  execution,
};
const pending = {
  ...accepted,
  status: "awaiting_review",
  approval: {
    review_id: "rev_" + "e".repeat(24),
    packet_digest: "f".repeat(64),
    status: "pending",
  },
  execution: { ...execution, attempt: 1 },
};
const payload = { example: "synthetic" };
const completed = {
  ...accepted,
  status: "completed",
  finished_at: date,
  execution: { ...execution, attempt: 1, next_node: null },
  receipts: { save: receiptId },
  result: {
    fields: payload,
    origins: { example: "synthetic_source" },
    receipt_id: receiptId,
    review: "pending",
  },
};
const evidence = {
  id: receiptId,
  run_id: runId,
  node_id: "save",
  invocation_id: "inv_" + "a".repeat(24),
  operation_id: "publish",
  release_digest: release.digest,
  request_digest: "1".repeat(64),
  content_digest: createHash("sha256")
    .update(JSON.stringify(payload))
    .digest("hex"),
  origin: "synthetic_source",
  payload,
  lineage: {},
  captured_at: date,
  integrity: "verified",
};

let scenario = "";
let requests = [];
let serverError;
const server = createServer(async (request, response) => {
  try {
    const chunks = [];
    for await (const chunk of request) chunks.push(chunk);
    const body = chunks.length
      ? JSON.parse(Buffer.concat(chunks).toString())
      : undefined;
    const route = `${request.method} ${request.url}`;
    requests.push(route);
    response.setHeader("content-type", "application/json");
    function send(status, value) {
      response.writeHead(status).end(JSON.stringify(value));
    }

    if (route === "GET /api/session") {
      response.setHeader(
        "set-cookie",
        "studio_session=snippet_session; Path=/; HttpOnly; SameSite=Strict; Max-Age=3600",
      );
      return send(200, { csrf: "first-csrf" });
    }
    assert.equal(request.headers.cookie, "studio_session=snippet_session");
    if (route === "POST /api/session/identity") {
      assert.deepEqual(body, { access_code: code });
      assert.equal(request.headers["x-studio-csrf"], "first-csrf");
      return send(200, { csrf: "fixture-csrf" });
    }
    assert.equal(request.headers["x-studio-csrf"], "fixture-csrf");
    if (route === `PUT /api/workflows/${draft.spec.id}`) {
      assert.equal(scenario, "author");
      assert.deepEqual(body, { spec: draft.spec, revision: draft.revision });
      return send(200, { ...draft, revision: draft.revision + 1 });
    }
    if (route === `POST /api/workflows/${draft.spec.id}/publish`) {
      assert.equal(scenario, "author");
      assert.deepEqual(body, { revision: draft.revision + 1 });
      return send(200, release);
    }
    if (route === "POST /api/submissions") {
      assert.notEqual(scenario, "author");
      assert.deepEqual(body, {
        release_id: release.id,
        inputs,
        idempotency_key: key,
      });
      if (scenario === "lost") return request.socket.destroy();
      return send(202, accepted);
    }
    if (route === `GET /api/runs/${runId}`) {
      if (scenario === "read-failure")
        return send(500, { message: failureMarker });
      if (scenario === "review") return send(200, pending);
      assert.equal(scenario, "complete");
      return send(200, completed);
    }
    assert.equal(scenario, "complete");
    assert.equal(route, `GET /api/runs/${runId}/evidence/${receiptId}`);
    return send(200, evidence);
  } catch (error) {
    serverError ??= error;
    response.writeHead(500).end("{}");
  }
});

const workspace = await mkdtemp(join(tmpdir(), "workflow-studio-sdk-examples-"));
try {
  const org = join(workspace, "node_modules", "@workflow-studio");
  await mkdir(org, { recursive: true });
  await symlink(tsPackage, join(org, "client"), "dir");
  await writeFile(join(workspace, "inputs.json"), JSON.stringify(inputs));
  await writeFile(
    join(workspace, `${draft.spec.id}.json`),
    JSON.stringify(draft.spec),
  );

  const languages = [
    { label: "Python", interpreter: python, flags: ["-I", "-B"], ext: "py" },
    {
      label: "TypeScript",
      interpreter: process.execPath,
      flags: [],
      ext: "mts",
    },
  ];
  for (const { label, ext } of languages) {
    await writeFile(
      join(workspace, `author.${ext}`),
      authoringExample(label, draft),
    );
    await writeFile(
      join(workspace, `execute.${ext}`),
      executionExample(label, release),
    );
  }
  await run(
    join(studioModules, ".bin", "tsc"),
    [
      "--strict",
      "--noEmit",
      "--target",
      "ES2023",
      "--module",
      "NodeNext",
      "--types",
      "node",
      "--typeRoots",
      join(studioModules, "@types"),
      "author.mts",
      "execute.mts",
    ],
    { cwd: workspace, timeout: 20_000 },
  );

  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const env = {
    PATH: process.env.PATH,
    STUDIO_URL: `http://127.0.0.1:${server.address().port}`,
    STUDIO_FIXTURE_ACCESS_CODE: code,
    STUDIO_REQUEST_KEY: key,
  };
  const common = ["GET /api/session", "POST /api/session/identity"];
  const cases = [
    {
      name: "author",
      file: "author",
      exit: 0,
      output: release.id,
      routes: [
        `PUT /api/workflows/${draft.spec.id}`,
        `POST /api/workflows/${draft.spec.id}/publish`,
      ],
    },
    {
      name: "complete",
      file: "execute",
      exit: 0,
      output: receiptId,
      routes: [
        "POST /api/submissions",
        `GET /api/runs/${runId}`,
        `GET /api/runs/${runId}/evidence/${receiptId}`,
      ],
    },
    {
      name: "review",
      file: "execute",
      exit: 0,
      output: "independent reviewer",
      routes: ["POST /api/submissions", `GET /api/runs/${runId}`],
    },
    {
      name: "lost",
      file: "execute",
      exit: 1,
      output: key,
      routes: ["POST /api/submissions"],
    },
    {
      name: "read-failure",
      file: "execute",
      exit: 1,
      output: `Inspect the accepted run in Run history: ${runId}`,
      routes: ["POST /api/submissions", `GET /api/runs/${runId}`],
    },
  ];
  for (const { label, interpreter, flags, ext } of languages) {
    for (const example of cases) {
      scenario = example.name;
      requests = [];
      serverError = undefined;
      let output;
      let exit = 0;
      try {
        output = await run(interpreter, [...flags, `${example.file}.${ext}`], {
          cwd: workspace,
          env,
          timeout: 20_000,
        });
      } catch (error) {
        exit = error.code;
        output = error;
      }
      if (serverError) throw serverError;
      const text = output.stdout + output.stderr;
      assert.ok(
        !text.includes(code) && !text.includes(failureMarker),
        `${label} ${scenario} exposed private data`,
      );
      assert.deepEqual(
        requests,
        [...common, ...example.routes],
        `${label} ${scenario} request sequence`,
      );
      assert.equal(exit, example.exit, `${label} ${scenario} exit code`);
      assert.ok(text.includes(example.output), `${label} ${scenario} result`);
    }
  }
  console.log(
    "Generated Python and TypeScript SDK examples passed 10 installed-consumer cases.",
  );
} finally {
  if (server.listening) await new Promise((done) => server.close(done));
  await rm(workspace, { recursive: true, force: true });
}
