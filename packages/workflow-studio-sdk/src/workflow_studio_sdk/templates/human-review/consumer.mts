import { readSync } from "node:fs";
import {
  Client,
  createLoopbackTransport,
  StudioRequestError,
  StudioWaitTimeout,
} from "@workflow-studio/client";

function requesterCode(): string | undefined {
  if (process.stdin.isTTY) return;
  const buffer = Buffer.alloc(131);
  let size = 0;
  while (size < buffer.length) {
    const count = readSync(0, buffer, size, buffer.length - size, null);
    if (!count) break;
    size += count;
    if (buffer.subarray(0, size).includes(10)) break;
  }
  const line = buffer.toString("utf8", 0, size).split("\n", 1)[0].replace(/\r$/, "");
  if (/^[A-Za-z0-9_-]{16,128}$/.test(line)) return line;
}

async function main(): Promise<number> {
  const [origin, action, id, requestKey, requestId = "REQ-001"] = process.argv.slice(2);
  if (!origin || !id || (action !== "inspect" && !((action === "submit" || action === "replay") && requestKey))) {
    console.error("Pass ORIGIN submit|replay RELEASE_ID REQUEST_KEY [REQUEST_ID] or ORIGIN inspect RUN_ID.");
    return 2;
  }

  let studio: Client | undefined;
  try {
    const code = requesterCode();
    if (!code) {
      console.error("Pipe the current synthetic requester code on standard input.");
      return 2;
    }
    const transport = createLoopbackTransport(origin);
    studio = new Client(transport);
    await studio.connect();
    try {
      await studio.signInFixture(code);
      const response = await transport("/api/session", { method: "GET", headers: {}, redirect: "error" });
      const identity = await response.json();
      if (response.status !== 200 || !identity || typeof identity !== "object" ||
          !("subject" in identity) || identity.subject !== "requester") {
        throw new Error();
      }
    } catch {
      console.error("Sign in with the current synthetic requester code.");
      return 1;
    }
    let run;
    if ((action === "submit" || action === "replay") && requestKey) {
      const admitted = await studio.submitRun(id, { request_id: requestId }, requestKey, { recovery: action === "replay" });
      run = await studio.waitForRun(admitted.id);
    } else {
      run = await studio.getRun(id);
    }
    process.stdout.write(JSON.stringify({ id: run.id, status: run.status }) + "\n");
    return 0;
  } catch (error) {
    if (error instanceof StudioWaitTimeout) {
      console.error(`Observation timed out. Inspect run ${error.runId}.`);
    } else if (error instanceof StudioRequestError && error.outcome === "unknown") {
      console.error("Write outcome unknown. Inspect Studio history and retain the original request key.");
    } else if (error instanceof StudioRequestError) {
      console.error(`Studio request failed (${error.code}). Check the loopback address and arguments.`);
    } else {
      console.error("Unable to complete the local Studio request.");
    }
    return 1;
  } finally {
    studio?.close();
  }
}

process.exitCode = await main();
