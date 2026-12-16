import { useLayoutEffect, useRef, useState } from "react";
import { Link2, Link2Off } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  connect,
  connectionsFrom,
  connectTargets,
  disconnect,
  exitPorts,
  portWords,
  type ExitPort,
} from "./type-builder";
import type { Step, Workflow } from "./types";

/**
 * One block's connections in the typed builder (BU-01): where it leads, a control that
 * removes each connection, and a control that connects it to another block. Nothing here
 * decides whether the graph fits the type; the server does, and its answer is shown on the
 * block it names.
 */
export function TypeBlockConnections({
  spec,
  node,
  label,
  editable,
  busy,
  onChange,
}: {
  spec: Workflow;
  node: Step;
  /** The block's name as a person reads it in this row. */
  label: string;
  editable: boolean;
  busy: boolean;
  onChange: (next: Workflow, announcement: string) => void;
}) {
  const ports = exitPorts(node);
  const [port, setPort] = useState<ExitPort | "">("");
  const [target, setTarget] = useState("");
  const destination = useRef<HTMLSelectElement>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const restoreFocus = useRef(false);
  useLayoutEffect(() => {
    if (!restoreFocus.current) return;
    restoreFocus.current = false;
    (destination.current ?? heading.current)?.focus();
  });
  const chosenPort: ExitPort | undefined =
    port && ports.includes(port) ? port : ports[0];
  const edges = connectionsFrom(spec, node.id);
  const targets = chosenPort ? connectTargets(spec, node.id, chosenPort) : [];
  const chosenTarget = targets.some((item) => item.id === target) ? target : "";
  const name = (id: string) =>
    spec.nodes.find((item) => item.id === id)?.label || "Unnamed block";
  const from = node.label || label;
  const destinationName = (to: string, port: ExitPort) =>
    `${to}${port === "next" ? "" : ` via ${portWords(port)}`}`;
  const base = `type-block-${node.id}`;
  if (!ports.length && !edges.length) return null;
  return (
    <div
      className="type-block-connections"
      role="group"
      aria-label={`Connections from ${label}`}
    >
      <h5 ref={heading} tabIndex={-1}>
        Leads to
      </h5>
      {edges.length ? (
        <ul className="type-block-connection-list" role="list">
          {edges.map((edge) => {
            const to = name(edge.target);
            return (
              <li key={`${edge.port}:${edge.target}`}>
                <span>
                  {to}{" "}
                  <span className="pricing-meta">({portWords(edge.port)})</span>
                </span>
                {editable && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => {
                      restoreFocus.current = true;
                      onChange(
                        disconnect(spec, edge),
                        `Removed connection from ${from} to ${destinationName(to, edge.port)}.`,
                      );
                    }}
                  >
                    <Link2Off aria-hidden /> Remove connection to {to}
                  </Button>
                )}
              </li>
            );
          })}
        </ul>
      ) : (
        <span className="pricing-meta">Not connected to another block.</span>
      )}
      {editable && chosenPort && targets.length > 0 && (
        <div className="type-block-connect">
          <label className="field-label" htmlFor={`${base}-target`}>
            Connect {label} to
          </label>
          <select
            className="input"
            id={`${base}-target`}
            ref={destination}
            value={chosenTarget}
            disabled={busy}
            onChange={(event) => setTarget(event.target.value)}
          >
            <option value="">Choose a block</option>
            {targets.map((item) => (
              <option key={item.id} value={item.id}>
                {item.label || "Unnamed block"}
              </option>
            ))}
          </select>
          {ports.length > 1 && (
            <>
              <label className="field-label" htmlFor={`${base}-port`}>
                Way out
              </label>
              <select
                className="input"
                id={`${base}-port`}
                value={chosenPort}
                disabled={busy}
                onChange={(event) => setPort(event.target.value as ExitPort)}
              >
                {ports.map((item) => (
                  <option key={item} value={item}>
                    {portWords(item)}
                  </option>
                ))}
              </select>
            </>
          )}
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || !chosenTarget}
            onClick={() => {
              restoreFocus.current = true;
              onChange(
                connect(spec, node.id, chosenTarget, chosenPort),
                `Connected ${from} to ${destinationName(name(chosenTarget), chosenPort)}.`,
              );
              setTarget("");
            }}
          >
            <Link2 aria-hidden /> Connect
          </Button>
        </div>
      )}
    </div>
  );
}
