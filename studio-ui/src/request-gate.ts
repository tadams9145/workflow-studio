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
 * The address to reload after a switch: the review inbox, as after any switch, carrying in the
 * address alone whether the switch was refused, so the reloaded page can say so once.
 */
export function addressAfterSwitch(current: string, refused: boolean): string {
  const url = new URL(current);
  url.searchParams.delete(OUTCOME);
  if (refused) url.searchParams.set(OUTCOME, "refused");
  url.hash = "#/reviews";
  return url.toString();
}

/** Whether the page was reloaded after a refused switch, and its address without that mark. */
export function readSwitchOutcome(current: string): { refused: boolean; address: string } {
  const url = new URL(current);
  const refused = url.searchParams.get(OUTCOME) === "refused";
  url.searchParams.delete(OUTCOME);
  return { refused, address: url.toString() };
}
