import type { HTMLAttributes, ReactNode } from "react";
import { CircleCheck, CircleDot, CircleHelp, OctagonAlert } from "lucide-react";

/** The one thing a block says about its state. A block shows at most one. */
export type BlockStatus =
  | { kind: "accepted" }
  | { kind: "refused"; problems: number }
  | { kind: "reached" }
  | { kind: "missed" }
  | { kind: "completed" }
  | { kind: "attention" };

function StatusMark({ status }: { status: BlockStatus }) {
  if (status.kind === "completed")
    return (
      <CircleCheck
        className="node-status"
        data-status="completed"
        size={14}
        aria-label="Completed"
      />
    );
  if (status.kind === "attention")
    return (
      <CircleHelp
        className="node-status"
        data-status="attention"
        size={14}
        aria-label="Needs attention"
      />
    );
  if (status.kind === "reached")
    return (
      <span className="node-status" data-status="reached">
        <CircleDot size={14} aria-hidden="true" />
        <span className="sr-only">Reached by this case</span>
      </span>
    );
  if (status.kind === "missed")
    return (
      <span className="node-status" data-status="missed">
        <span className="sr-only">Not reached by this case</span>
      </span>
    );
  if (status.kind === "accepted")
    return (
      <span className="node-status" data-status="accepted">
        <CircleCheck size={14} aria-hidden="true" />
        <span className="sr-only">Accepted by the server</span>
      </span>
    );
  return (
    <span className="node-status" data-status="refused">
      <OctagonAlert size={14} aria-hidden="true" />
      <span aria-hidden="true">{status.problems}</span>
      <span className="sr-only">
        Refused by the server: {status.problems}{" "}
        {status.problems === 1 ? "problem" : "problems"}
      </span>
    </span>
  );
}

type Props = Omit<HTMLAttributes<HTMLDivElement>, "title"> & {
  /** Colours the icon tile and the caption; nothing else on the card takes it. */
  category: string;
  icon: ReactNode;
  title: string;
  caption: ReactNode;
  status?: BlockStatus | null;
  /** One quiet line under the title: a fact about the block, never a form. */
  footer?: ReactNode;
  /** The server's words about this block. They hang beneath the card, so the card
      keeps its size and its handles stay where connections meet them. */
  problems?: readonly string[];
  selected?: boolean;
  invalid?: boolean;
  /** Handles and the names of the block's ways out. */
  children?: ReactNode;
};

/** The card every canvas draws a block with. */
export function BlockCard({
  category,
  icon,
  title,
  caption,
  status,
  footer,
  problems = [],
  selected,
  invalid,
  className,
  children,
  ...rest
}: Props) {
  const classes = [
    "workflow-node",
    className,
    selected && "is-selected",
    invalid && "is-invalid",
    status?.kind === "completed" && "is-complete",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <div className={classes} data-category={category} {...rest}>
      <div className="node-title">
        <span className="node-icon" data-category={category}>
          {icon}
        </span>
        <div className="node-heading">
          <strong title={title}>{title}</strong>
          <span className="node-category">{caption}</span>
        </div>
        {/* The slot keeps its room when empty, so a status arriving never rewraps the
            title or changes the height of the card. */}
        <span className="node-status-slot">
          {status && <StatusMark status={status} />}
        </span>
      </div>
      {footer && <div className="node-meta">{footer}</div>}
      {children}
      {problems.length > 0 && (
        <ul className="node-problems" aria-label="Problems">
          {problems.map((problem, index) => (
            <li key={index}>{problem}</li>
          ))}
        </ul>
      )}
    </div>
  );
}
