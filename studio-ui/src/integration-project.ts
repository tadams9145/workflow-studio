import { canonicalJson } from "../../packages/workflow-studio-client/src/canonical";
import { validateReleaseLock } from "../../packages/workflow-studio-client/src/release-compatibility";
import { parseReleaseContract } from "../../packages/workflow-studio-client/src/release-contract";
import type { Release } from "./types";

export type IntegrationProject = {
  files: Record<string, string>;
  manifest: unknown;
};

export async function verifyIntegrationProject(
  project: IntegrationProject,
  expected: Release,
) {
  const error = () =>
    new Error("The generated project did not match the selected release.");
  if (
    !project?.files ||
    typeof project.files["release-contract.json"] !== "string" ||
    typeof project.files["consumer-lock.json"] !== "string"
  )
    throw error();
  const contract = await parseReleaseContract(
    project.files["release-contract.json"],
  );
  const { release } = contract;
  if (
    release.id !== expected.id ||
    release.digest !== expected.digest ||
    release.workflow_id !== expected.workflow_id ||
    release.version !== expected.version
  )
    throw error();
  const [downloadedLock, responseLock] = await Promise.all([
    validateReleaseLock(project.files["consumer-lock.json"], contract),
    validateReleaseLock(project.manifest, contract),
  ]);
  if (canonicalJson(downloadedLock) !== canonicalJson(responseLock))
    throw error();
  return project.files;
}
