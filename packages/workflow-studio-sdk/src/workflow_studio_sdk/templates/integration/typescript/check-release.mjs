import { readFileSync } from "node:fs";
import { compareReleases, validateReleaseLock } from "@workflow-studio/client";
import { manifest, releaseContractJson } from "./workflow.ts";

const exitCodes = { compatible: 0, breaking: 2, review_required: 3 };
try {
  if (process.argv.length !== 3) throw new Error();
  const baseline = readFileSync(
    new URL("./release-contract.json", import.meta.url),
    "utf8",
  );
  if (baseline !== releaseContractJson) throw new Error();
  const lock = readFileSync(
    new URL("./consumer-lock.json", import.meta.url),
    "utf8",
  );
  await validateReleaseLock(lock, baseline, {
    generatorVersion: manifest.generator_version,
  });
  const candidate = readFileSync(process.argv[2], "utf8");
  const report = await compareReleases(baseline, candidate);
  console.log(JSON.stringify(report));
  process.exitCode = exitCodes[report.status];
} catch {
  console.error(
    "Check the pinned release contract, consumer lock and candidate contract.",
  );
  process.exitCode = 1;
}
