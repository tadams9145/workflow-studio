/**
 * The path one example case took through a workflow, read from the steps the server
 * recorded for it. Nothing here repeats an engine rule: a connection was taken when the
 * case reached its two blocks one straight after the other.
 */

export type CaseStep = { node_id: string; status: string };
export type Connection = { source: string; target: string; port: string };
export type CasePath = {
  /** The case's name. */
  name: string;
  /** The blocks the case reached, in the order it reached them. */
  order: string[];
  /** Keys of the connections the case took; see `connectionKey`. */
  taken: string[];
  /** The last block the case reached, or null when no step was recorded. */
  ended: string | null;
};

export const connectionKey = (edge: Connection) =>
  `${edge.source}:${edge.port}:${edge.target}`;

export function casePath(
  name: string,
  steps: readonly CaseStep[],
  edges: readonly Connection[],
): CasePath {
  const order: string[] = [];
  for (const step of steps)
    if (!order.includes(step.node_id)) order.push(step.node_id);
  const taken = order.flatMap((source, index) =>
    edges
      .filter(
        (edge) => edge.source === source && edge.target === order[index + 1],
      )
      .map(connectionKey),
  );
  return { name, order, taken, ended: order.at(-1) ?? null };
}
