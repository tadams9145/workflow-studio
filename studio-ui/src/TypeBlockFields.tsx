import { useState } from "react";
import { Button } from "@/components/ui/button";
import {
  mappingSlots,
  readableOutputs,
  readField,
  restoreMapping,
  stopReading,
} from "./type-builder";
import type { Binding, CertifiedTypeDefinition, Step, Workflow } from "./types";

/** The certified destinations stay visible when disconnected. The server still checks
 * unfinished edits, including extra fields the type does not accept. */
export function TypeBlockFields({
  definition,
  spec,
  node,
  label,
  outputs,
  editable,
  busy,
  onChange,
}: {
  definition: CertifiedTypeDefinition;
  spec: Workflow;
  node: Step;
  label: string;
  outputs: ReadonlyMap<string, readonly string[]>;
  editable: boolean;
  busy: boolean;
  onChange: (next: Workflow, announcement: string) => void;
}) {
  const [chosen, setChosen] = useState("");
  const slots = mappingSlots(definition, spec, node.id);
  const reads = Object.keys(node.bindings);
  const extras = reads.filter(
    (name) => !slots.some((slot) => slot.name === name),
  );
  const offered = editable ? readableOutputs(spec, node, outputs) : [];
  if (!reads.length && !slots.length && !offered.length) return null;
  const describe = (binding: Binding) => {
    const block = spec.nodes.find((item) => item.id === binding.source);
    const from =
      binding.source === "input"
        ? "Request"
        : block
          ? block.label || "Unnamed block"
          : "Missing block";
    return `${from} · ${[binding.field, ...(binding.path ?? [])].join(".")}`;
  };
  const pick = offered.find(
    (item) => `${item.source}|${item.field}` === chosen,
  );
  const id = `type-block-${node.id}-read`;
  const stop = (name: string) =>
    onChange(
      stopReading(spec, node.id, name),
      `${label} no longer reads ${name}.`,
    );
  const restore = (name: string) =>
    onChange(
      restoreMapping(definition, spec, node.id, name),
      `Restored ${name} for ${label}.`,
    );

  return (
    <details
      className="type-block-connections"
      aria-label={`Fields ${label} reads from other blocks`}
    >
      <summary>Fields it reads ({reads.length})</summary>
      <ul className="type-block-connection-list">
        {slots.map(({ name, source, matches }) => {
          const current = node.bindings[name];
          return (
            <li key={name} className="type-block-connect">
              <code>{name}</code>
              {editable && source ? (
                <>
                  <select
                    aria-label={`Source for ${name}`}
                    className="input"
                    disabled={busy}
                    value={matches ? "default" : ""}
                    onChange={(event) =>
                      event.target.value ? restore(name) : stop(name)
                    }
                  >
                    <option value="">
                      {current && !matches
                        ? `Outside type · ${describe(current)}`
                        : "Disconnected"}
                    </option>
                    <option value="default">{describe(source)}</option>
                  </select>
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    disabled={busy}
                    onClick={() => (matches ? stop(name) : restore(name))}
                  >
                    {matches ? `Stop reading ${name}` : `Restore ${name}`}
                  </Button>
                </>
              ) : (
                <span>{current ? describe(current) : "Disconnected"}</span>
              )}
              {!source && (
                <span>Restore the source block to reconnect this field.</span>
              )}
            </li>
          );
        })}
        {extras.map((name) => (
          <li key={name}>
            <span>
              <code>{name}</code> from {describe(node.bindings[name])} · Outside
              type
            </span>
            {editable && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                disabled={busy}
                onClick={() => stop(name)}
              >
                Stop reading {name}
              </Button>
            )}
          </li>
        ))}
      </ul>
      {offered.length > 0 && (
        <div className="type-block-connect">
          <span className="pricing-meta" id={`${id}-hint`}>
            Extra fields are draft edits. Studio refuses fields outside the
            certified mappings, including AI drafts in a saved result.
          </span>
          <label className="field-label" htmlFor={id}>
            {label} reads
          </label>
          <select
            className="input"
            id={id}
            aria-describedby={`${id}-hint`}
            value={pick ? chosen : ""}
            disabled={busy}
            onChange={(event) => setChosen(event.target.value)}
          >
            <option value="">Choose an extra output</option>
            {offered.map((item) => (
              <option
                key={`${item.source}|${item.field}`}
                value={`${item.source}|${item.field}`}
              >
                {item.label} · {item.field}
              </option>
            ))}
          </select>
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={busy || !pick}
            onClick={() => {
              if (!pick) return;
              onChange(
                readField(spec, node.id, pick.source, pick.field),
                `Added ${pick.field} for the server to check.`,
              );
              setChosen("");
            }}
          >
            Read field
          </Button>
        </div>
      )}
    </details>
  );
}
