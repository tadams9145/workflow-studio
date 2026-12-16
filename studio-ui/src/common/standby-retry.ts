import { StudioRequestError } from "../../../packages/workflow-studio-client/src/errors";

const writeMethods = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const maxAttempts = 30;

class StandbyWriteRefusal extends StudioRequestError {
  constructor(public readonly standbySeconds: number | undefined) {
    super(
      "Studio's standby did not accept this write. Try again when a writer is available.",
      503,
      undefined,
      "not_writer",
      "rejected",
    );
  }
}

export function standbyWriteRefusal(
  method: string,
  status: number,
  data: unknown,
) {
  if (
    status !== 503 ||
    !writeMethods.has(method.toUpperCase()) ||
    !data ||
    typeof data !== "object" ||
    !("code" in data) ||
    data.code !== "not_writer"
  )
    return undefined;

  const delay =
    "retry_after_seconds" in data ? data.retry_after_seconds : undefined;
  const seconds =
    typeof delay === "number" &&
    Number.isInteger(delay) &&
    delay >= 1 &&
    delay <= 60
      ? delay
      : undefined;
  return new StandbyWriteRefusal(seconds);
}

const wait = (milliseconds: number) =>
  new Promise<void>((resolve) => setTimeout(resolve, milliseconds));

export async function retryStandby<T>(
  send: () => Promise<T>,
  pause = wait,
): Promise<T> {
  for (let attempt = 1; ; attempt++) {
    try {
      return await send();
    } catch (error) {
      if (
        !(error instanceof StandbyWriteRefusal) ||
        error.standbySeconds === undefined ||
        attempt >= maxAttempts
      )
        throw error;
      await pause(error.standbySeconds * 1000);
    }
  }
}
