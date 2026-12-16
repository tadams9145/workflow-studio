import {
  CircleCheck,
  CircleHelp,
  Clock3,
  History,
  Play,
  X,
} from "lucide-react";
import type { Run } from "@/types";
import { workflowCategories as stepCategories } from "@/workflow-icons";
import { returnedWords } from "@/decision-words";
/** The colour of a status dot. It only repeats what the status word says. */
export type StatusTone = "success" | "attention" | "danger" | "neutral";

export const runStates = {
  completed: {
    title: "Run completed",
    label: "Completed",
    icon: CircleCheck,
    tone: "success",
  },
  blocked: {
    title: "Run blocked",
    label: "Blocked",
    icon: CircleHelp,
    tone: "attention",
  },
  queued: {
    title: "Run queued",
    label: "Queued",
    icon: Clock3,
    tone: "neutral",
  },
  running: {
    title: "Run running",
    label: "Running",
    icon: Play,
    tone: "neutral",
  },
  recovering: {
    title: "Run recovering",
    label: "Recovering",
    icon: History,
    tone: "neutral",
  },
  awaiting_review: {
    title: "Awaiting review",
    label: "Awaiting review",
    icon: stepCategories.review.icon,
    tone: "attention",
  },
  rejected: {
    title: returnedWords.runTitle,
    label: returnedWords.state,
    icon: X,
    tone: "danger",
  },
} satisfies Record<
  Run["status"],
  { title: string; label: string; icon: typeof Play; tone: StatusTone }
>;

export const utc = (value: string) =>
  new Date(value).toLocaleTimeString("en-US", {
    timeZone: "UTC",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }) + " UTC";
