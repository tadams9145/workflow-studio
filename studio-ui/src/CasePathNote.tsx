import { useEffect, useRef } from "react";
import { Button } from "@/components/ui/button";
import type { CasePath } from "./case-path";

/**
 * Says in words what the canvas is drawing: which example case, how far it went and
 * where it ended. It takes focus when a case is chosen, so a person who chose it from
 * the results table below is brought to the picture.
 */
export function CasePathNote({
  path,
  labels,
  onClear,
}: {
  path: CasePath;
  /** Block names by ID, for every block on the canvas. */
  labels: ReadonlyMap<string, string>;
  onClear?: () => void;
}) {
  const sentence = useRef<HTMLParagraphElement>(null);
  useEffect(() => {
    sentence.current?.focus();
  }, [path.name]);
  const reached = path.order.filter((id) => labels.has(id));
  const end = path.ended ? labels.get(path.ended) : undefined;
  return (
    <div className="case-path-note">
      <p ref={sentence} tabIndex={-1}>
        <strong>Case {path.name}</strong> reached {reached.length} of{" "}
        {labels.size} blocks{end ? `, ending at ${end}` : ""}. Its path is drawn
        solid; the rest is dashed.
      </p>
      {onClear && (
        <Button type="button" variant="outline" size="sm" onClick={onClear}>
          Clear path
        </Button>
      )}
    </div>
  );
}
