/**
 * The page's one request gate. Every request the page makes passes through it. The moment a
 * person confirms an identity switch, the gate closes: from then on nothing is sent but the
 * switch itself, and the page reloads once the switch has ended, however it ended. A request
 * refused by the closed gate never settles, so its caller neither succeeds nor fails and
 * writes nothing; the reload ends it.
 */
export class RequestGate {
  private shut = false;

  get closed(): boolean {
    return this.shut;
  }

  /** Closes the gate for the rest of this page's life. */
  close() {
    this.shut = true;
  }

  /** Sends the request while the gate is open; once it is closed, nothing is sent. */
  pass<T>(send: () => Promise<T>): Promise<T> {
    return this.shut ? new Promise<T>(() => {}) : send();
  }

  /** The identity switch itself, which is sent although the gate has just closed. */
  exempt<T>(send: () => Promise<T>): Promise<T> {
    return send();
  }
}

/** The gate of this page. */
export const pageGate = new RequestGate();

const OUTCOME = "identity";

/**
 * How a switch ended: accepted; refused, when the Studio answered with a refusal; or
 * unconfirmed, when no answer came, or the Studio failed, so who is signed in now is whatever
 * the session read after the reload says.
 */
export type SwitchOutcome = "accepted" | "refused" | "unconfirmed";

/** How a switch ended, from what the switch request threw, or null when it did not throw. */
export function switchOutcome(failure: unknown): SwitchOutcome {
  if (failure === null) return "accepted";
  const status =
    failure && typeof failure === "object"
      ? (failure as { statusCode?: unknown }).statusCode
      : undefined;
  return typeof status === "number" && status >= 400 && status < 500 ? "refused" : "unconfirmed";
}

/**
 * The address to reload after a switch: the review inbox, as after any switch, carrying in the
 * address alone a switch that was refused or could not be confirmed, so the reloaded page can
 * say so once.
 */
export function addressAfterSwitch(current: string, outcome: SwitchOutcome): string {
  const url = new URL(current);
  url.searchParams.delete(OUTCOME);
  if (outcome !== "accepted") url.searchParams.set(OUTCOME, outcome);
  url.hash = "#/reviews";
  return url.toString();
}

/** How the switch before this reload ended, if it was not accepted, and the address without the mark. */
export function readSwitchOutcome(current: string): {
  outcome: Exclude<SwitchOutcome, "accepted"> | null;
  address: string;
} {
  const url = new URL(current);
  const mark = url.searchParams.get(OUTCOME);
  url.searchParams.delete(OUTCOME);
  return {
    outcome: mark === "refused" || mark === "unconfirmed" ? mark : null,
    address: url.toString(),
  };
}

/**
 * What the reopened switch dialog says after the reload. Only where the session offers fixture
 * sign-in: with hosted sign-in there is no such dialog, whatever the address says.
 */
export function switchNotice(
  outcome: Exclude<SwitchOutcome, "accepted"> | null,
  fixtureSignIn: boolean,
): string {
  if (!fixtureSignIn) return "";
  if (outcome === "refused") return "Enter a current fixture access code.";
  if (outcome === "unconfirmed")
    return "The switch could not be confirmed; the header shows who is signed in now.";
  return "";
}
