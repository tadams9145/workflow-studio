import { sha256 } from "../../packages/workflow-studio-client/src/canonical";
import { validateFrozenLogic } from "../../packages/workflow-studio-client/src/logic-contract";
import type { Evaluation, LogicApi, LogicBatch } from "./custom-logic";
import type { LogicCase, LogicFrozen } from "./types";
import { authoringWire } from "./workflow-authoring";

export type FrozenLogicComparison = {
  baseline: LogicFrozen;
  candidate: LogicFrozen;
  casesDigest: string;
  results: { sample: LogicCase; before: Evaluation; after: Evaluation }[];
};

type ComparisonResponse = {
  digest: string;
  cases_digest: string;
  batch: LogicBatch;
};

export async function compareFrozenExamples(
  api: LogicApi,
  baseline: LogicFrozen,
  candidate: LogicFrozen,
): Promise<FrozenLogicComparison> {
  await Promise.all([
    validateFrozenLogic(baseline),
    validateFrozenLogic(candidate),
  ]);
  const cases = baseline.definition.cases;
  const casesDigest = await sha256(cases);
  const evaluate = async ({ definition, digest }: LogicFrozen) => {
    const report = await api<ComparisonResponse>(
      "/logic/assistance/compare",
      "POST",
      authoringWire({ definition, digest, cases }),
    );
    if (
      report.digest !== digest ||
      report.cases_digest !== casesDigest ||
      report.batch?.cases.length !== cases.length ||
      report.batch.cases.some(
        (item, index) => item.id !== cases[index].id || !item.actual,
      )
    )
      throw new Error(
        "The test response did not match the retained inputs and program.",
      );
    return report.batch.cases;
  };
  const [before, after] = await Promise.all([
    evaluate(baseline),
    evaluate(candidate),
  ]);
  return {
    baseline,
    candidate,
    casesDigest,
    results: cases.map((sample, index) => ({
      sample,
      before: before[index].actual,
      after: after[index].actual,
    })),
  };
}
