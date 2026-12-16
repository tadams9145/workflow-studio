import type { HTMLAttributes, ReactNode } from "react";

/**
 * A few words saying where something stands, with an icon. It is plain text beside a
 * heading: a screen that also announces the change does that in its own live region.
 * The colour only repeats what the words and the icon already say.
 */
export function StateChip({
  tone = "neutral",
  icon,
  children,
  ...rest
}: {
  tone?: "neutral" | "attention" | "success" | "danger";
  icon: ReactNode;
  children: ReactNode;
} & HTMLAttributes<HTMLSpanElement>) {
  return (
    <span className="state-chip" data-tone={tone} {...rest}>
      {icon}
      {children}
    </span>
  );
}
