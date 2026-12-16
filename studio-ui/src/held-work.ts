/**
 * Work a person would lose by moving to another view and back: a prepared request whose
 * outcome is unknown, and example case edits not yet run. It is kept in memory, and only for
 * the identity that left it. When another identity signs in, everything held is dropped, and
 * a slot taken for the earlier identity holds nothing more.
 *
 * Given a `RequestStore`, the keys and values of each request that was sent and has no answer
 * are also kept in the tab's session storage, for the identity that sent it, so that a reload
 * can recover them (BU-13): the request comes back with its outcome unknown, and only the same
 * request, with the same key, may be sent again. Nothing else is kept there.
 *
 * An identity switch reloads the page, so a switch does not begin while anything is held: see
 * `holding`.
 */

export type RequestOutcome = "accepted" | "refused" | "unknown";

/** A request is held only while its outcome is unknown; an answer of either kind ends it. */
export function holdsRequest(outcome: RequestOutcome): boolean {
  return outcome === "unknown";
}

import { useSyncExternalStore } from "react";
import type { CaseEditStore } from "./common/case-recovery";

/** One place work can be held: one form or panel of the signed-in person. */
export interface HeldSlot<T> {
  get(): T | undefined;
  hold(value: T): void;
  drop(): void;
  /** Calls `listener` after anything held changes; returns how to stop. */
  subscribe(listener: () => void): () => void;
  /** True while the sign-in this slot was taken in has not ended. */
  isCurrent(): boolean;
  /** Counts `work` as in flight for this slot until it settles, either way. */
  during<R>(work: Promise<R>): Promise<R>;
  /** How much work is in flight for this slot now; subscribers are told when it changes. */
  running(): number;
  /**
   * Counts `work` as in flight against an identity switch, as `during` does, without counting
   * it in `running`: for an action such as a confirmation, which a panel watching `running`
   * for work started elsewhere must not mistake for that.
   */
  acting<R>(work: Promise<R>): Promise<R>;
}

/** The slot a typed workflow's request is held in. */
export const requestSlot = (workflowId: string) => `request:${workflowId}`;
/** The slot a typed workflow's unrun case edits are held in. */
export const casesSlot = (workflowId: string) => `cases:${workflowId}`;

/** What the signed-in person holds that a reload would lose. */
export interface Holding {
  /** A request whose outcome is not known, or a rehearsal in flight. */
  waiting: boolean;
  /**
   * An answer no form has shown yet: an acceptance its form has not shown while nothing covered
   * the page, or a refusal or end its form has not taken.
   */
  answered: boolean;
  /** Case edits not yet run. */
  edits: boolean;
}

export const WAITING_BEFORE_SWITCH =
  "A request or case run you started has no answer yet. Wait for its answer, or retry the request, before you switch. If no answer ever comes, reload the page and check run history before you send the request again.";
export const ANSWERED_BEFORE_SWITCH =
  "A request you sent has an answer you have not seen. Close this dialog and open its request form before you switch. If you cannot open it, reload the page and check run history.";
export const EDITS_BEFORE_SWITCH =
  "Your example case changes have not been run. Run or discard them before you switch.";

/** What a person is told when a switch cannot begin; empty when nothing is held. */
export function heldBeforeSwitch(holding: Holding): string {
  return [
    holding.waiting && WAITING_BEFORE_SWITCH,
    holding.answered && ANSWERED_BEFORE_SWITCH,
    holding.edits && EDITS_BEFORE_SWITCH,
  ]
    .filter(Boolean)
    .join(" ");
}

/** What is kept across a reload of one unanswered request: its values, key and request. */
export interface StoredRequest {
  values: unknown;
  key: string;
  intent: unknown;
}

/** Where the unanswered requests of each identity are kept across a reload. */
export interface RequestStore {
  read(identity: string): Record<string, StoredRequest>;
  write(identity: string, requests: Record<string, StoredRequest>): void;
  retainIdentity?(identity: string): void;
}

/** What a request recovered after a reload says beside its Retry control. */
export const RECOVERED_REQUEST =
  "This request was sent before the page was reloaded, and its answer was not seen. Retry the same request to recover its status, or check Run history.";

function availableSessionStorage(): Storage | undefined {
  try {
    return globalThis.sessionStorage;
  } catch {
    return undefined;
  }
}

const STORED_REQUESTS = "workflow-studio.unanswered-requests.v1";

/**
 * The tab's session storage as a `RequestStore`. Storage that cannot be read or written, as in
 * a private window, keeps nothing and breaks nothing: the page then works as it did before.
 */
export function sessionRequestStore(
  storage: Pick<Storage, "getItem" | "setItem" | "removeItem"> | undefined = availableSessionStorage(),
): RequestStore {
  const all = (): Record<string, Record<string, StoredRequest>> => {
    try {
      const raw = storage?.getItem(STORED_REQUESTS);
      const parsed: unknown = raw ? JSON.parse(raw) : {};
      return parsed && typeof parsed === "object" && !Array.isArray(parsed)
        ? (parsed as Record<string, Record<string, StoredRequest>>)
        : {};
    } catch {
      return {};
    }
  };
  const save = (next: Record<string, Record<string, StoredRequest>>) => {
    try {
      if (Object.keys(next).length)
        storage?.setItem(STORED_REQUESTS, JSON.stringify(next));
      else storage?.removeItem(STORED_REQUESTS);
    } catch {
      /* Nothing is kept across a reload; what is held in memory is unchanged. */
    }
  };
  return {
    read: (identity) => {
      const found = all()[identity];
      if (!found || typeof found !== "object") return {};
      return Object.fromEntries(
        Object.entries(found).filter(
          ([name, item]) =>
            name.startsWith("request:") &&
            !!item &&
            typeof item === "object" &&
            typeof item.key === "string" &&
            item.key !== "" &&
            !!item.intent &&
            typeof item.intent === "object",
        ),
      );
    },
    write: (identity, requests) => {
      const next = { ...all() };
      if (Object.keys(requests).length) next[identity] = requests;
      else delete next[identity];
      save(next);
    },
    retainIdentity: (identity) => {
      const previous = all();
      const own = Object.hasOwn(previous, identity)
        ? previous[identity]
        : undefined;
      save(identity && own ? { [identity]: own } : {});
    },
  };
}

/** True for a held request that was sent and has no answer: what a reload must not lose. */
function unanswered(value: unknown): value is StoredRequest & { state: string } {
  if (!value || typeof value !== "object") return false;
  const held = value as { state?: unknown; intent?: unknown; key?: unknown };
  return (
    (held.state === "pending" || held.state === "unknown") &&
    !!held.intent &&
    typeof held.key === "string"
  );
}

export class HeldWork {
  constructor(
    private readonly store?: RequestStore,
    private readonly caseStore?: CaseEditStore,
  ) {}
  private identity = "";
  // Each sign-in is one generation. A sign-out or a change of identity ends it, and a slot
  // taken in an ended generation reads and writes nothing, even if the same person signs in.
  private generation = 0;
  private entries = new Map<string, unknown>();
  // Work in flight, by slot, in the current sign-in.
  private running = new Map<string, number>();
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
      this.running.clear();
      this.recovered.clear();
      // Told after rendering, so no form is updated while another is drawn.
      queueMicrotask(() => this.changed());
    }
  }

  /** Establishes scope only after Studio confirms the signed-in identity. */
  confirmIdentity(
    identity: string,
    canRecoverRequests = true,
    canRecoverCases = true,
  ) {
    this.enter(identity);
    this.store?.retainIdentity?.(canRecoverRequests ? identity : "");
    this.caseStore?.retainIdentity(canRecoverCases ? identity : "");
  }

  /** Only restore a stored case edit against the draft revision it was made against. */
  confirmCaseDrafts(drafts: ReadonlyMap<string, number>): boolean {
    if (!this.caseStore) return false;
    const all = this.caseStore.read(this.identity);
    const verified = Object.fromEntries(
      Object.entries(all).filter(
        ([slot, edits]) =>
          drafts.get(slot.slice("cases:".length)) === edits.revision,
      ),
    );
    if (Object.keys(verified).length === Object.keys(all).length) return false;
    this.caseStore.write(this.identity, verified);
    return true;
  }

  private keepCases(name: string, edits?: HeldCaseEdits<unknown>) {
    if (!this.caseStore || !name.startsWith("cases:")) return;
    const current = this.caseStore.read(this.identity);
    if (edits && Array.isArray(edits.cases) && !edits.fromSavedCases)
      current[name] = { revision: edits.revision, cases: edits.cases };
    else delete current[name];
    this.caseStore.write(this.identity, current);
  }

  /** Workflow IDs behind the same held work that prevents an identity switch. */
  blockingWorkflows(): string[] {
    const slots = new Set([
      ...this.running.keys(),
      ...Object.keys(this.store?.read(this.identity) ?? {}),
      ...Object.keys(this.caseStore?.read(this.identity) ?? {}),
    ]);
    for (const [name, value] of this.entries) {
      const attempt = value as { state: string; seen?: boolean };
      if (
        name.startsWith("cases:") ||
        (name.startsWith("request:") &&
          !(attempt.state === "accepted" && attempt.seen))
      )
        slots.add(name);
    }
    const ids = new Set<string>();
    for (const slot of slots) {
      const name = /^(?:cases|request):([^#]+)(?:#acting)?$/.exec(slot)?.[1];
      if (name) ids.add(name);
    }
    return [...ids];
  }

  /** Keeps exactly the current identity's unanswered requests across a reload. */
  private keep() {
    if (!this.store || !this.identity) return;
    const requests = this.store.read(this.identity);
    // An unopened workflow may still have a request worth recovering after a reload.
    for (const name of this.recovered) delete requests[name];
    for (const [name, value] of this.entries)
      if (name.startsWith("request:") && unanswered(value))
        requests[name] = { values: value.values, key: value.key, intent: value.intent };
    this.store.write(this.identity, requests);
  }

  /** A request kept across a reload comes back once, with its outcome unknown. */
  private recover(name: string) {
    if (!this.store || !this.identity || this.entries.has(name)) return;
    if (!name.startsWith("request:") || this.recovered.has(name)) return;
    this.recovered.add(name);
    const kept = this.store.read(this.identity)[name];
    if (!kept) return;
    this.entries.set(name, {
      id: ++attempts,
      values: kept.values,
      key: kept.key,
      intent: kept.intent,
      state: "unknown",
      message: RECOVERED_REQUEST,
    });
  }
  // The request slots already looked for in storage in this sign-in.
  private recovered = new Set<string>();

  /** The slot `name` of `identity` in the current sign-in. */
  slot<T>(identity: string, name: string): HeldSlot<T> {
    this.enter(identity);
    this.recover(name);
    if (name.startsWith("cases:") && !this.entries.has(name)) {
      const stored = this.caseStore?.read(identity)[name];
      if (stored)
        this.entries.set(name, { ...stored, generation: ++editGenerations });
    }
    const generation = this.generation;
    const current = () => this.identity === identity && this.generation === generation;
    return {
      get: () => (current() ? (this.entries.get(name) as T | undefined) : undefined),
      hold: (value: T) => {
        if (!current()) return;
        this.entries.set(name, value);
        this.keepCases(name, value as HeldCaseEdits<unknown>);
        if (name.startsWith("request:")) this.keep();
        this.changed();
      },
      drop: () => {
        if (!current() || !this.entries.has(name)) return;
        this.entries.delete(name);
        this.keepCases(name);
        if (name.startsWith("request:")) this.keep();
        this.changed();
      },
      subscribe: (listener: () => void) => {
        this.listeners.add(listener);
        return () => this.listeners.delete(listener);
      },
      isCurrent: current,
      during: <R>(work: Promise<R>): Promise<R> => {
        if (!current()) return work;
        this.running.set(name, (this.running.get(name) ?? 0) + 1);
        this.changed();
        const done = () => {
          if (!current()) return;
          const left = (this.running.get(name) ?? 1) - 1;
          if (left > 0) this.running.set(name, left);
          else this.running.delete(name);
          this.changed();
        };
        return work.finally(done);
      },
      running: () => (current() ? (this.running.get(name) ?? 0) : 0),
      acting: <R>(work: Promise<R>): Promise<R> => {
        if (!current()) return work;
        const key = `${name}#acting`;
        this.running.set(key, (this.running.get(key) ?? 0) + 1);
        this.changed();
        const done = () => {
          if (!current()) return;
          const left = (this.running.get(key) ?? 1) - 1;
          if (left > 0) this.running.set(key, left);
          else this.running.delete(key);
          this.changed();
        };
        return work.finally(done);
      },
    };
  }

  /**
   * What the signed-in person holds now that a reload would lose: a request from the moment
   * Submit is pressed until its outcome is known, a rehearsal in flight, an answer no form has
   * shown yet, and unrun case edits. An acceptance nobody has seen is in a switch's way: the
   * reload would forget it, and a fresh form could send the same request again.
   */
  holding(): Holding {
    let waiting =
      this.running.size > 0 ||
      Object.keys(this.store?.read(this.identity) ?? {}).length > 0;
    let answered = false;
    let edits = Object.keys(this.caseStore?.read(this.identity) ?? {}).length > 0;
    for (const [name, value] of this.entries) {
      if (name.startsWith("request:")) {
        const attempt = value as { state: string; seen?: boolean };
        if (attemptOpen(attempt)) waiting = true;
        // A seen acceptance is kept to be shown again, and is in no switch's way.
        else if (!(attempt.state === "accepted" && attempt.seen)) answered = true;
      }
      if (name.startsWith("cases:")) {
        const cases = value as HeldCaseEdits<unknown>;
        if (!cases.fromSavedCases) edits = true;
        else if (cases.uncertainRun) waiting = true;
      }
    }
    return { waiting, answered, edits };
  }

  /** Ends the current sign-in: everything held is dropped and every slot taken stops working. */
  signOut() {
    this.identity = "";
    this.generation += 1;
    this.entries.clear();
    this.running.clear();
    this.recovered.clear();
    this.changed();
  }

  /**
   * A chain of requests begun now, in the current sign-in. Its `api` sends only while that same
   * sign-in is current, checked as each request is sent. An identity switch reloads the page,
   * so this is a second line: it stops a chain whose sign-in has ended within this page.
   */
  ticket<Send extends (...args: never[]) => Promise<unknown>>(send: Send): SignIn<Send> {
    const identity = this.identity;
    const generation = this.generation;
    const holds = () => this.identity === identity && this.generation === generation;
    const api = ((...args: Parameters<Send>) =>
      holds() ? send(...args) : Promise.reject(new SendStopped())) as unknown as Send;
    return { api, holds };
  }
}

/** A chain of requests bound to the sign-in it began in. */
export interface SignIn<Send> {
  api: Send;
  /** True while the sign-in the chain began in is still current and nothing blocks it. */
  holds(): boolean;
}

/** How much work is in flight for a slot, kept current as it changes. */
export function useRunning(slot: HeldSlot<unknown>): number {
  return useSyncExternalStore(slot.subscribe, slot.running, slot.running);
}

/** What a mounted form shows of a slot, kept current as the slot changes. */
export function useHeld<T>(slot: HeldSlot<T>): T | undefined {
  return useSyncExternalStore(slot.subscribe, slot.get, slot.get);
}

/**
 * One request a person asked for, from the moment Submit was pressed: its values and key, and
 * once the active version is known, the request itself. It is held for the sign-in it began in.
 * An accepted request stays held, and is what its form shows, until the person starts a new
 * request from it; `seen` says whether its form has shown it while nothing covered the page.
 *
 * - preparing: the active version is being looked up; nothing has been sent.
 * - pending: the request has been sent and no answer has arrived.
 * - unknown: no answer could be read as a refusal; only the same request may be sent again.
 * - accepted: settled; held until a new request is started from it.
 * - refused, ended: settled; held until a form takes it while nothing covers the page. Ended
 *   means nothing was sent or the Studio confirmed that the key was abandoned.
 */
export type HeldAttempt<I, R, F = unknown, V = unknown> = {
  id: number;
  values: V;
  key: string;
  intent: I | null;
} & (
  | { state: "preparing" }
  | { state: "pending"; recovery?: "status" | "give_up" }
  | { state: "unknown"; message: string }
  | { state: "accepted"; run: R; seen: boolean }
  | { state: "refused"; message: string; failure: F }
  | { state: "ended"; message: string }
);
export type AttemptOutcome<R, F = unknown> =
  | { state: "unknown"; message: string }
  | { state: "accepted"; run: R }
  | { state: "refused"; message: string; failure: F };

// Attempt numbers come from one counter that never restarts.
let attempts = 0;

/** True while an attempt stands in the form's way: preparing, pending, or its outcome unknown. */
export function attemptOpen(attempt: { state: string } | undefined): boolean {
  return (
    attempt?.state === "preparing" ||
    attempt?.state === "pending" ||
    attempt?.state === "unknown"
  );
}

/**
 * Whether a form takes a refusal or an end out of held work now: only while nothing covers the
 * page, so neither is swallowed unseen. An acceptance is never taken; it stays held.
 */
export function takesAnswer(
  attempt: { state: string } | undefined,
  covered: boolean,
): boolean {
  return !covered && (attempt?.state === "refused" || attempt?.state === "ended");
}

/** Marks held acceptance `id` as seen: its form has shown it while nothing covered the page. */
export function markSeen(slot: HeldSlot<{ id: number; state: string; seen?: boolean }>, id: number): boolean {
  const held = slot.get();
  if (!holdsAttempt(slot, id) || held?.state !== "accepted" || held.seen) return false;
  slot.hold({ ...held, seen: true });
  return true;
}

/** Lets go of held acceptance `id`, once seen, when the person starts a new request from it. */
export function startNewFrom(
  slot: HeldSlot<{ id: number; state: string; seen?: boolean }>,
  id: number,
): boolean {
  const held = slot.get();
  if (!holdsAttempt(slot, id) || held?.state !== "accepted" || !held.seen) return false;
  slot.drop();
  return true;
}

/** True while attempt `id` is still the one held for the sign-in it began in. */
export function holdsAttempt(slot: HeldSlot<{ id: number }>, id: number): boolean {
  return slot.isCurrent() && slot.get()?.id === id;
}

/**
 * Holds a new attempt the moment Submit is pressed, before anything is looked up or sent:
 * preparing, or pending when its request is already prepared. Returns its number, or null when
 * another attempt is still open, in which case nothing may start.
 */
export function startAttempt<I, R, F, V>(
  slot: HeldSlot<HeldAttempt<I, R, F, V>>,
  values: V,
  key: string,
  intent: I | null = null,
): number | null {
  if (!slot.isCurrent() || attemptOpen(slot.get())) return null;
  const id = ++attempts;
  slot.hold(
    intent
      ? { id, values, key, intent, state: "pending" }
      : { id, values, key, intent: null, state: "preparing" },
  );
  return id;
}

/** Moves a preparing attempt to pending with its request. Only the held attempt may move. */
export function prepareAttempt<I, R, F, V>(
  slot: HeldSlot<HeldAttempt<I, R, F, V>>,
  id: number,
  intent: I,
): boolean {
  const held = slot.get();
  if (!holdsAttempt(slot, id) || held?.state !== "preparing") return false;
  slot.hold({ id, values: held.values, key: held.key, intent, state: "pending" });
  return true;
}

/** Ends a preparing attempt with nothing sent, so the form is free again. */
export function endAttempt<I, R, F, V>(
  slot: HeldSlot<HeldAttempt<I, R, F, V>>,
  id: number,
  message: string,
): boolean {
  const held = slot.get();
  if (!holdsAttempt(slot, id) || held?.state !== "preparing") return false;
  slot.hold({ id, values: held.values, key: held.key, intent: null, state: "ended", message });
  return true;
}

/** Sends an unknown attempt's same request again, as a new attempt. Returns its number. */
export function retryAttempt<I, R, F, V>(
  slot: HeldSlot<HeldAttempt<I, R, F, V>>,
  recovery?: "status" | "give_up",
): number | null {
  const held = slot.get();
  if (!slot.isCurrent() || held?.state !== "unknown" || !held.intent) return null;
  const id = ++attempts;
  slot.hold({
    id, values: held.values, key: held.key, intent: held.intent, state: "pending",
    ...(recovery ? { recovery } : {}),
  });
  return id;
}

/** Records the answer to a pending attempt; an answer to any other attempt changes nothing. */
export function settleAttempt<I, R, F, V>(
  slot: HeldSlot<HeldAttempt<I, R, F, V>>,
  id: number,
  outcome: AttemptOutcome<R, F>,
): boolean {
  const held = slot.get();
  if (!holdsAttempt(slot, id) || held?.state !== "pending") return false;
  slot.hold({
    id,
    values: held.values,
    key: held.key,
    intent: held.intent,
    ...outcome,
    ...(outcome.state === "accepted" ? { seen: false } : {}),
  } as HeldAttempt<I, R, F, V>);
  return true;
}

/** Thrown, before anything is sent, when the attempt a send belongs to is no longer held. */
export class SendStopped extends Error {
  constructor() {
    super("The request was not sent, because it no longer belongs to the person signed in.");
    this.name = "SendStopped";
  }
}

/**
 * The request function to send attempt `id` with: it sends only while that attempt is still
 * held for the sign-in it began in, checked at the moment of sending.
 */
export function sendFor<Send extends (...args: never[]) => Promise<unknown>>(
  slot: HeldSlot<{ id: number }>,
  id: number,
  send: Send,
): Send {
  return ((...args: Parameters<Send>) => {
    if (!holdsAttempt(slot, id)) return Promise.reject(new SendStopped());
    return send(...args);
  }) as unknown as Send;
}

/**
 * Unrun case edits, kept with the draft revision they were made to. Each change is a new
 * generation, so an action started from earlier edits cannot clear later ones.
 */
export interface HeldCaseEdits<C> {
  revision: number;
  cases: C[];
  generation: number;
  fromSavedCases?: true;
  uncertainRun?: { before: string | undefined; submitted: unknown };
}

/** Remember a lost case response alongside the edits it ran. */
export function holdUncertainCaseRun<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  generation: number | undefined,
  before: string | undefined,
  submitted: unknown,
): void {
  const held = slot.get();
  if (held && held.generation === generation)
    slot.hold({ ...held, uncertainRun: { before, submitted } });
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

/** Track a run of saved cases without recording it as an edit. */
export function beginCaseRun<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
  cases: C[],
): number {
  const held = slot.get();
  if (held) return held.generation;
  const generation = ++editGenerations;
  slot.hold({ revision, cases, generation, fromSavedCases: true });
  return generation;
}

/** The generation of the edits held now, which an action records when it starts. */
export function caseEditGeneration<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
): number | undefined {
  return slot.get()?.generation;
}

/**
 * Clears held edits only if they are still the generation the action started from, and, when
 * given, of the revision the action belongs to.
 */
export function releaseCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  generation: number | undefined,
  revision?: number,
): boolean {
  const held = slot.get();
  if (!held || held.generation !== generation) return false;
  if (revision !== undefined && held.revision !== revision) return false;
  slot.drop();
  return true;
}

/**
 * The edits to show for this revision. Edits held for an earlier revision, made before the
 * draft was saved again, are carried to this one: held again for it under a new generation,
 * as if just made here, so an action started from the earlier ones cannot clear them. A
 * workflow's type, and so the shape of its cases, cannot change between revisions. Edits held
 * for a later revision are neither given nor touched.
 *
 * Unrun edits are the whole list of cases as the person last saw and changed it: every change
 * holds the list on screen, and no answer is written over that list once anything on the panel
 * has changed since its request began.
 */
export function carryCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
): C[] | undefined {
  const held = slot.get();
  if (!held || held.revision > revision) return undefined;
  if (held.fromSavedCases) {
    if (held.revision < revision) slot.drop();
    return held.revision === revision && held.uncertainRun ? held.cases : undefined;
  }
  if (held.revision < revision) holdCaseEdits(slot, revision, held.cases);
  return held.cases;
}

/**
 * The edits held for this revision. Edits held for any other revision are neither given nor
 * dropped: a read for one revision never decides what happens to another's.
 */
export function heldCaseEdits<C>(
  slot: HeldSlot<HeldCaseEdits<C>>,
  revision: number,
): C[] | undefined {
  const held = slot.get();
  return held?.revision === revision ? held.cases : undefined;
}
