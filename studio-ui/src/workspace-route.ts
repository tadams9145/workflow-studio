import { useEffect, useState } from "react";
import type { WorkspaceView } from "./WorkspaceFrame";

type WorkspaceRoute =
  | { view: "build"; workflowId?: string }
  | { view: "history"; runId?: string; stepId?: string }
  | { view: "reviews"; reviewId?: string }
  | { view: "contract" }
  | { view: "releases" }
  | { view: "audit" }
  | { view: "access" };

export type ParsedWorkspaceRoute = WorkspaceRoute & { invalid?: true };

const name = /^[a-z][a-z0-9_.-]{0,63}$/;
const runId = /^run_[a-f0-9]{24}$/;
// A review packet, or a pricing review version 2 run waiting for review (lane 9B).
const reviewId = /^(?:rev_[a-f0-9]{24}|pr2-[a-f0-9]{32})$/;

function matches(pattern: RegExp, value: string): boolean {
  return pattern.exec(value)?.[0] === value;
}

export function parseWorkspaceRoute(hash: string): ParsedWorkspaceRoute {
  if (hash === "" || hash === "#" || hash === "#/") return { view: "build" };
  if (hash === "#/audit") return { view: "audit" };
  if (hash === "#/api") return { view: "contract" };
  if (hash === "#/access") return { view: "access" };
  if (hash === "#/runs") return { view: "history" };
  if (hash === "#/reviews") return { view: "reviews" };
  if (hash === "#/releases") return { view: "releases" };
  const workflow = /^#\/workflows\/([^/?#]+)$/.exec(hash);
  if (workflow && matches(name, workflow[1])) {
    return { view: "build", workflowId: workflow[1] };
  }
  const run = /^#\/runs\/([^/?#]+)(?:\?step=([^/?#]+))?$/.exec(hash);
  if (
    run &&
    matches(runId, run[1]) &&
    (run[2] === undefined || matches(name, run[2]))
  ) {
    return run[2]
      ? { view: "history", runId: run[1], stepId: run[2] }
      : { view: "history", runId: run[1] };
  }
  const review = /^#\/reviews\/([^/?#]+)$/.exec(hash);
  if (review && matches(reviewId, review[1])) {
    return { view: "reviews", reviewId: review[1] };
  }
  const view: WorkspaceView = hash.startsWith("#/runs/")
    ? "history"
    : hash.startsWith("#/reviews/")
      ? "reviews"
      : "build";
  return { view, invalid: true };
}

export function workspaceHash(route: WorkspaceRoute): string {
  switch (route.view) {
    case "build":
      return route.workflowId ? `#/workflows/${route.workflowId}` : "#/";
    case "history":
      return route.runId
        ? `#/runs/${route.runId}${route.stepId ? `?step=${route.stepId}` : ""}`
        : "#/runs";
    case "reviews":
      return route.reviewId ? `#/reviews/${route.reviewId}` : "#/reviews";
    case "audit":
      return "#/audit";
    case "contract":
      return "#/api";
    case "releases":
      return "#/releases";
    case "access":
      return "#/access";
  }
}

export function useWorkspaceRoute() {
  const [hash, setHash] = useState(() => window.location.hash);
  useEffect(() => {
    const onHashChange = () => setHash(window.location.hash);
    window.addEventListener("hashchange", onHashChange);
    return () => window.removeEventListener("hashchange", onHashChange);
  }, []);
  return {
    route: parseWorkspaceRoute(hash),
    navigate: (route: WorkspaceRoute) => {
      const next = workspaceHash(route);
      if (window.location.hash !== next) window.location.hash = next;
      setHash(next);
    },
  };
}
