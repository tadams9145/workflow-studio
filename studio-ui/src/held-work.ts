/**
 * Work a person would lose by moving to another view and back: a prepared request whose
 * outcome is unknown, and example case edits not yet run. It is kept in memory only, never in
 * browser storage, and only for the identity that left it. When another identity signs in,
 * everything held is dropped, and a slot taken for the earlier identity holds nothing more.
 */

export type RequestOutcome = "accepted" | "refused" | "unknown";

/** A request is held only while its outcome is unknown; an answer of either kind ends it. */
export function holdsRequest(outcome: RequestOutcome): boolean {
  return outcome === "unknown";
}

/** One place work can be held: one form or panel of the signed-in person. */
export interface HeldSlot<T> {
  get(): T | undefined;
  hold(value: T): void;
  drop(): void;
}

export class HeldWork {
  private identity = "";
  private entries = new Map<string, unknown>();

  /** Starts holding for `identity`, dropping whatever another identity left. */
  private enter(identity: string) {
    if (identity !== this.identity) {
      this.identity = identity;
      this.entries.clear();
    }
  }

  /** The slot `name` of `identity`. It stops working once another identity has signed in. */
  slot<T>(identity: string, name: string): HeldSlot<T> {
    this.enter(identity);
    const current = () => this.identity === identity;
    return {
      get: () => (current() ? (this.entries.get(name) as T | undefined) : undefined),
      hold: (value: T) => {
        if (current()) this.entries.set(name, value);
      },
      drop: () => {
        if (current()) this.entries.delete(name);
      },
    };
  }

  signOut() {
    this.identity = "";
    this.entries.clear();
  }
}

/** Unrun case edits, kept with the draft revision they were made to. */
export interface HeldCaseEdits<C> {
  revision: number;
  cases: C[];
}

export function holdCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
  cases: C[],
) {
  slot.hold({ revision, cases });
}

/** The edits held for this revision; edits to any other revision are dropped. */
export function heldCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
): C[] | undefined {
  const held = slot.get();
  if (held && held.revision !== revision) slot.drop();
  return held?.revision === revision ? held.cases : undefined;
}
