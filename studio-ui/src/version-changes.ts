/**
 * What differs between two versions of a workflow, in the words of the plain-language
 * summaries the server wrote for each. Nothing is interpreted here: a line is added when
 * only the newer summary has it and removed when only the older one has it. The summary
 * leaves out where blocks are drawn, so a version that only moved blocks compares as the
 * same.
 */

export type VersionSummary = {
  name: string;
  description: string;
  reads: string[];
  ai_drafts: string[];
  rules: string[];
  decides: string[];
  saves: string[];
  access: string[];
  blocks: { label: string; kind: string; settings: string[] }[];
  connections: string[];
  digest: string;
};

export type SectionChange = {
  title: string;
  added: string[];
  removed: string[];
};

export type VersionChanges = {
  /** True when the two summaries are the same summary. */
  same: boolean;
  /** Only the sections in which something was added or removed, in reading order. */
  sections: SectionChange[];
  added: number;
  removed: number;
};

const lists: [keyof VersionSummary, string][] = [
  ["reads", "What it reads"],
  ["ai_drafts", "What AI drafts"],
  ["rules", "Which rules apply"],
  ["decides", "Who decides"],
  ["saves", "What is saved"],
  ["access", "Access it needs"],
  ["connections", "How the blocks connect"],
];

/** Every block as lines: one naming it, then one for each of its settings. */
const blockLines = (summary: VersionSummary) =>
  summary.blocks.flatMap((block) => [
    `${block.label} (${block.kind})`,
    ...block.settings.map((setting) => `${block.label}: ${setting}`),
  ]);

function section(
  title: string,
  now: readonly string[],
  before: readonly string[],
): SectionChange {
  return {
    title,
    added: now.filter((line) => !before.includes(line)),
    removed: before.filter((line) => !now.includes(line)),
  };
}

export function versionChanges(
  now: VersionSummary,
  before: VersionSummary,
): VersionChanges {
  const all = [
    section(
      "Name and description",
      [now.name, now.description],
      [before.name, before.description],
    ),
    ...lists.map(([key, title]) =>
      section(title, now[key] as string[], before[key] as string[]),
    ),
    section("Blocks and their settings", blockLines(now), blockLines(before)),
  ];
  const sections = all.filter(
    (item) => item.added.length || item.removed.length,
  );
  const count = (pick: (item: SectionChange) => string[]) =>
    sections.reduce((total, item) => total + pick(item).length, 0);
  return {
    // Only the server's digest says two summaries are the same. Lines that read alike
    // under different digests are reported as a difference this comparison cannot show.
    same: now.digest === before.digest,
    sections,
    added: count((item) => item.added),
    removed: count((item) => item.removed),
  };
}

const plural = (count: number, one: string, many: string) =>
  `${count} ${count === 1 ? one : many}`;

/** One sentence for the comparison, before any detail is opened. */
export function changesHeadline(changes: VersionChanges): string {
  if (changes.same) return "No change to what the workflow does.";
  if (!changes.sections.length)
    return "The two summaries differ, but not in any line this comparison lists. Read both summaries before deciding.";
  const parts = [
    changes.added ? `${plural(changes.added, "line", "lines")} added` : "",
    changes.removed
      ? `${plural(changes.removed, "line", "lines")} removed`
      : "",
  ].filter(Boolean);
  return `What the workflow does has changed: ${parts.join(" and ")}.`;
}
