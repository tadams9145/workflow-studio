// The one table of links from the screens to the guides. The pages are built from
// docs/guides/ by scripts/build_guides.py into the interface's `guides` folder, beside the
// API reference's `api-docs`. A screen reaches a guide only through this table, and a test
// checks that every entry names a page the build produces.
export const guidesDirectory = "/guides";
export const guidesIndex = `${guidesDirectory}/index.html`;

export const guideLinks = [
  {
    id: "analyst",
    label: "Analyst guide",
    name: "analyst guide",
    summary:
      "Build, check and submit a workflow on the screens, and what the Studio does not do yet.",
    href: `${guidesDirectory}/analyst-guide.html`,
  },
  {
    id: "sdk",
    label: "SDK guide",
    name: "SDK guide",
    summary:
      "Starter projects, certified types, a local Studio and the Python and TypeScript clients.",
    href: `${guidesDirectory}/sdk-guide.html`,
  },
] as const;

export type GuideId = (typeof guideLinks)[number]["id"];

export function guideLink(id: string) {
  const found = guideLinks.find((link) => link.id === id);
  if (!found) throw new Error(`No guide has the identifier ${id}.`);
  return found;
}
