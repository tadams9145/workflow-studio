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

import { useSyncExternalStore } from "react";

/** One place work can be held: one form or panel of the signed-in person. */
export interface HeldSlot<T> {
  get(): T | undefined;
  hold(value: T): void;
  drop(): void;
  /** Calls `listener` after anything held changes; returns how to stop. */
  subscribe(listener: () => void): () => void;
}

export class HeldWork {
  private identity = "";
  // Each sign-in is one generation. A sign-out or a change of identity ends it, and a slot
  // taken in an ended generation reads and writes nothing, even if the same person signs in.
  private generation = 0;
  private entries = new Map<string, unknown>();
  private listeners = new Set<() => void>();

  private changed() {
    for (const listener of [...this.listeners]) listener();
  }

  /** Starts holding for `identity`, ending the session of whoever held before. */
  private enter(identity: string) {
    if (identity !== this.identity) {
      this.identity = identity;
      this.generation += 1;
      this.entries.clear();
      // Told after rendering, so no form is updated while another is drawn.
      queueMicrotask(() => this.changed());
    }
  }

  /** The slot `name` of `identity` in the current sign-in. */
  slot<T>(identity: string, name: string): HeldSlot<T> {
    this.enter(identity);
    const generation = this.generation;
    const current = () => this.identity === identity && this.generation === generation;
    return {
      get: () => (current() ? (this.entries.get(name) as T | undefined) : undefined),
      hold: (value: T) => {
        if (!current()) return;
        this.entries.set(name, value);
        this.changed();
      },
      drop: () => {
        if (!current() || !this.entries.has(name)) return;
        this.entries.delete(name);
        this.changed();
      },
      subscribe: (listener: () => void) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
      },
    };
  }

  /** Ends the current sign-in: everything held is dropped and every slot taken stops working. */
  signOut() {
    this.identity = "";
    this.generation += 1;
    this.entries.clear();
    this.changed();
  }
}

/** What a mounted form shows of a slot, kept current as the slot changes. */
export function useHeld<T>(slot: HeldSlot<T>): T | undefined {
  return useSyncExternalStore(slot.subscribe, slot.get, slot.get);
}

/**
 * One send of a prepared request. It is held while pending and while its outcome is unknown.
 * An acceptance or a refusal is held only until a form shows it, so a form opened again while
 * the answer was on its way still learns the outcome; then the form drops it.
 */
export type HeldAttempt<I, R, F = unknown> = { id: number; intent: I } & (
  | { state: "pending" }
  | { state: "unknown"; message: string }
  | { state: "accepted"; run: R }
  | { state: "refused"; message: string; failure: F }
);
export type AttemptOutcome<R, F = unknown> =
  | { state: "unknown"; message: string }
  | { state: "accepted"; run: R }
  | { state: "refused"; message: string; failure: F };

let attempts = 0;

/** Holds a new send of `intent` as pending and returns its number. */
export function beginAttempt<I, R, F>(
  slot: HeldSlot<HeldAttempt<I, R, F>>,
  intent: I,
): number {
  const id = ++attempts;
  slot.hold({ id, intent, state: "pending" });
  return id;
}

/** Records the outcome of send `id`; an answer to any other send changes nothing. */
export function settleAttempt<I, R, F>(
  slot: HeldSlot<HeldAttempt<I, R, F>>,
  id: number,
  outcome: AttemptOutcome<R, F>,
): boolean {
  const held = slot.get();
  if (!held || held.id !== id) return false;
  slot.hold({ id, intent: held.intent, ...outcome } as HeldAttempt<I, R, F>);
  return true;
}

/** True while a held send stands in the form's way: pending, or its outcome unknown. */
export function attemptOpen(attempt: { state: string } | undefined): boolean {
  return attempt?.state === "pending" || attempt?.state === "unknown";
}

/**
 * Unrun case edits, kept with the draft revision they were made to. Each change is a new
 * generation, so an action started from earlier edits cannot clear later ones.
 */
export interface HeldCaseEdits<C> {
  revision: number;
  cases: C[];
  generation: number;
}

// Edit generations come from one counter that never restarts, so a number once handed out is
// never handed out again: an action holding an old one can never match a later edit.
let editGenerations = 0;

export function holdCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
  cases: C[],
) {
  slot.hold({ revision, cases, generation: ++editGenerations });
}

/** The generation of the edits held now, which an action records when it starts. */
export function caseEditGeneration<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
): number | undefined {
  return slot.get()?.generation;
}

/** Clears held edits only if they are still the generation the action started from. */
export function releaseCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  generation: number | undefined,
): boolean {
  const held = slot.get();
  if (!held || held.generation !== generation) return false;
  slot.drop();
  return true;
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
