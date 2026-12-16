import { canonicalJson } from "./canonical.js";
import { invalidRequest, StudioObservationAborted } from "./errors.js";
import type { Run, WatchRunOptions } from "./types.js";

export class StudioWaitTimeout extends Error {
  constructor(public runId: string) {
    super(
      "Waiting timed out. Inspect the existing run; do not submit a replacement.",
    );
    this.name = "StudioWaitTimeout";
  }
}

export async function observe<T>(
  runId: string,
  signal: AbortSignal | undefined,
  action: () => Promise<T>,
  interruption: () => Error = () => new StudioObservationAborted(runId),
): Promise<T> {
  if (!signal) return action();
  if (signal.aborted) throw interruption();
  let abort: () => void = () => {};
  const stopped = new Promise<never>((_resolve, reject) => {
    abort = () => reject(interruption());
    signal.addEventListener("abort", abort, { once: true });
  });
  try {
    const value = await Promise.race([stopped, action()]);
    if (signal.aborted) throw interruption();
    return value;
  } finally {
    signal.removeEventListener("abort", abort);
  }
}

export async function pause(
  runId: string,
  milliseconds: number,
  signal: AbortSignal | undefined,
  interruption: () => Error,
): Promise<void> {
  let timer: ReturnType<typeof setTimeout> | undefined;
  try {
    await observe(
      runId,
      signal,
      () =>
        new Promise<void>((resolve) => {
          timer = setTimeout(resolve, milliseconds);
        }),
      interruption,
    );
  } finally {
    clearTimeout(timer);
  }
}

export function settled(run: Run): boolean {
  return (
    run.status === "completed" ||
    run.status === "blocked" ||
    run.status === "rejected" ||
    run.status === "awaiting_review"
  );
}

export async function* watchSnapshots(
  runId: string,
  inspect: (signal: AbortSignal) => Promise<Run>,
  {
    timeoutMs = 30000,
    intervalMs = 200,
    maxPolls = 150,
    signal,
  }: WatchRunOptions = {},
): AsyncGenerator<Run, void, void> {
  if (
    !Number.isFinite(timeoutMs) ||
    timeoutMs < 0 ||
    timeoutMs > 300000 ||
    !Number.isFinite(intervalMs) ||
    intervalMs < 10 ||
    intervalMs > 5000 ||
    !Number.isInteger(maxPolls) ||
    maxPolls < 1 ||
    maxPolls > 30001
  )
    throw invalidRequest(
      "Use a bounded wait timeout, polling interval, and poll count.",
    );
  const deadline = performance.now() + timeoutMs;
  const interruption = () =>
    signal?.aborted
      ? new StudioObservationAborted(runId)
      : new StudioWaitTimeout(runId);
  let previous: string | undefined;
  for (let poll = 1; poll <= maxPolls; poll++) {
    const budget = deadline - performance.now();
    if (poll > 1 && budget <= 0) throw interruption();
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), Math.max(0, budget));
    const pollingSignal = signal
      ? AbortSignal.any([signal, controller.signal])
      : controller.signal;
    let run: Run;
    try {
      run = await observe(
        runId,
        pollingSignal,
        () => inspect(pollingSignal),
        interruption,
      );
    } finally {
      clearTimeout(timer);
    }
    const finished = settled(run);
    const current = canonicalJson(run, false);
    if (current !== previous) {
      previous = current;
      yield run;
    }
    if (finished) return;
    if (signal?.aborted) throw interruption();
    const remaining = deadline - performance.now();
    if (poll === maxPolls || remaining <= 0) throw new StudioWaitTimeout(runId);
    await pause(runId, Math.min(intervalMs, remaining), signal, interruption);
  }
}
