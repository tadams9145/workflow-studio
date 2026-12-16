import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { DatabaseSync } from "node:sqlite";
import { StudioRequestError } from "@workflow-studio/client";
import { manifest } from "./workflow.ts";

export function sorted(value) {
  if (Array.isArray(value)) return value.map(sorted);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(
      Object.keys(value)
        .sort()
        .map((key) => [key, sorted(value[key])]),
    );
  }
  return value;
}

// Preserve the original bytes for fingerprints while comparing JSON values
// from either language, including legacy ASCII-escaped inputs and effects.
export function matches(stored, value) {
  return (
    JSON.stringify(sorted(JSON.parse(stored))) === JSON.stringify(sorted(value))
  );
}

const fingerprint = (text) => createHash("sha256").update(text).digest("hex");

export function bindingConflict(key) {
  return new StudioRequestError(
    "The recorded request conflicts with its acknowledgement or saved history.",
    undefined,
    key,
    "request_binding_conflict",
    "unknown",
  );
}

export class Store {
  constructor(path, { environment = "", caller = "fixture" } = {}) {
    this.environment = environment.replace(/\/+$/, "").toLowerCase();
    this.caller = caller;
    this.db = new DatabaseSync(path);
    this.db.exec(
      "PRAGMA busy_timeout = 5000; PRAGMA foreign_keys = ON; PRAGMA synchronous = FULL;",
    );
    this.db.exec(readFileSync(new URL("./store.sql", import.meta.url), "utf8"));
  }

  close() {
    this.db.close();
  }

  transaction(operation) {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const result = operation();
      this.db.exec("COMMIT");
      return result;
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  requestKey(event) {
    const legacy = "request-" + fingerprint(event);
    if (
      this.db.prepare("SELECT 1 FROM intents WHERE request_key = ?").get(legacy)
    ) {
      this.read(legacy);
      return legacy;
    }
    const identity = [
      this.environment,
      this.caller,
      manifest.workflow_id,
      manifest.release_id,
      manifest.release_digest,
      event,
    ];
    return "request-" + fingerprint(JSON.stringify(identity));
  }

  read(key) {
    const row = this.db
      .prepare("SELECT * FROM intents WHERE request_key = ?")
      .get(key);
    if (
      row &&
      (row.release_id !== manifest.release_id ||
        row.release_digest !== manifest.release_digest)
    ) {
      throw new Error("This intent belongs to another release.");
    }
    const context = this.db
      .prepare("SELECT * FROM intent_context WHERE request_key = ?")
      .get(key);
    if (
      context &&
      (context.environment !== this.environment ||
        context.caller !== this.caller ||
        context.workflow_id !== manifest.workflow_id ||
        context.input_digest !== fingerprint(row.inputs))
    )
      throw new Error(
        "The caller, environment or inputs differ from the saved intent.",
      );
    return row;
  }

  claim(key, inputs, event) {
    const serialized = JSON.stringify(sorted(inputs));
    return this.transaction(() => {
      const inserted = this.db
        .prepare(
          "INSERT INTO intents (request_key, release_id, release_digest, inputs) VALUES (?, ?, ?, ?) ON CONFLICT(request_key) DO NOTHING",
        )
        .run(key, manifest.release_id, manifest.release_digest, serialized);
      const row = this.read(key);
      if (!row || !matches(row.inputs, inputs))
        throw new Error("The request key already belongs to different inputs.");
      if (this.environment) {
        this.db
          .prepare(
            "INSERT INTO intent_context VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(request_key) DO NOTHING",
          )
          .run(
            key,
            this.environment,
            this.caller,
            manifest.workflow_id,
            event ?? key,
            fingerprint(row.inputs),
          );
        if (
          event !== undefined &&
          this.db
            .prepare(
              "SELECT upstream_event FROM intent_context WHERE request_key = ?",
            )
            .get(key).upstream_event !== event
        )
          throw new Error("The request key already belongs to another event.");
      }
      return [row, inserted.changes === 1];
    });
  }

  abandoned(key) {
    return Boolean(
      this.db
        .prepare("SELECT 1 FROM abandoned_keys WHERE request_key = ?")
        .get(key),
    );
  }

  abandon(key) {
    this.transaction(() => {
      if (this.read(key).run_id !== null || this.reference(key))
        throw new Error("An accepted request cannot be abandoned.");
      this.db
        .prepare("INSERT INTO abandoned_keys VALUES (?) ON CONFLICT DO NOTHING")
        .run(key);
    });
  }

  reference(key) {
    return this.db
      .prepare("SELECT reference FROM admission_refs WHERE request_key = ?")
      .get(key)?.reference;
  }

  markUnsent(key) {
    this.db
      .prepare(
        "INSERT INTO pricing_dispatch VALUES (?, 'not_sent', NULL) ON CONFLICT DO NOTHING",
      )
      .run(key);
  }

  takeUnsent(key) {
    // One caller can spend the proof of a local, pre-send failure.
    return (
      this.db
        .prepare(
          "DELETE FROM pricing_dispatch WHERE request_key = ? AND state = 'not_sent'",
        )
        .run(key).changes === 1
    );
  }

  verifiedReference(key) {
    const verified = this.db
      .prepare(
        "SELECT reference FROM pricing_dispatch WHERE request_key = ? AND state = 'verified'",
      )
      .get(key);
    if (!verified) return undefined;
    if (this.reference(key) !== verified.reference)
      throw new Error("The saved reference differs from its verified binding.");
    return verified.reference;
  }

  admit(key, status) {
    // Commit the verified reference, run and any terminal evidence together.
    this.transaction(() => {
      const intent = this.read(key);
      const reference = status.reference;
      const verified = this.verifiedReference(key);
      if (this.abandoned(key) || (verified && verified !== reference))
        throw new Error("Admission disagrees with the saved reference.");
      // A legacy acknowledgement can be repaired until it is bound to a run.
      const linked =
        intent.run_id !== null ||
        this.db
          .prepare("SELECT 1 FROM admission_runs WHERE request_key = ?")
          .get(key);
      if (
        linked &&
        (status.state !== "admitted" ||
          (this.reference(key) ?? reference) !== reference)
      )
        throw new Error(
          "The saved run is no longer associated with this request.",
        );
      if (!verified) {
        this.db
          .prepare(
            "INSERT INTO admission_refs VALUES (?, ?) ON CONFLICT(request_key) DO UPDATE SET reference = excluded.reference",
          )
          .run(key, reference);
        this.db
          .prepare(
            "INSERT INTO pricing_dispatch VALUES (?, 'verified', ?) ON CONFLICT(request_key) DO UPDATE SET state = 'verified', reference = excluded.reference",
          )
          .run(key, reference);
      }
      if (status.state !== "admitted") return;
      const runId = status.run_id;
      const owner = this.db
        .prepare("SELECT request_key FROM intents WHERE run_id = ?")
        .get(runId);
      if (!owner) this.accept(key, runId);
      else if (
        !matches(this.read(owner.request_key).inputs, JSON.parse(intent.inputs))
      )
        throw new Error("The admitted run belongs to another request.");
      this.db
        .prepare(
          "INSERT INTO admission_runs VALUES (?, ?) ON CONFLICT(request_key) DO NOTHING",
        )
        .run(key, runId);
      if (
        (intent.run_id !== null && intent.run_id !== runId) ||
        this.db
          .prepare("SELECT run_id FROM admission_runs WHERE request_key = ?")
          .get(key).run_id !== runId
      )
        throw new Error("Admission disagrees with the saved run.");

      // Recreating a handle must not let a terminal decision or approval digest change.
      const state = status.run_status;
      if (state === "retained") return;
      const terminal = ["approved", "returned", "closed", "expired"].includes(
        state,
      )
        ? JSON.stringify([state, status.packet_digest ?? null])
        : null;
      const resubmission = status.resubmission ?? null;
      this.db
        .prepare(
          "INSERT INTO admission_evidence VALUES (?, ?, ?) ON CONFLICT(run_id) DO UPDATE SET " +
            "resubmission = coalesce(resubmission, excluded.resubmission), " +
            "terminal = coalesce(terminal, excluded.terminal)",
        )
        .run(runId, resubmission, terminal);
      const previous = this.db
        .prepare("SELECT * FROM admission_evidence WHERE run_id = ?")
        .get(runId);
      if (
        previous.resubmission !== resubmission ||
        previous.terminal !== terminal
      )
        throw new Error("Pricing resubmission or terminal evidence changed.");
    });
  }

  accept(key, runId) {
    const updated = this.db
      .prepare(
        "UPDATE intents SET run_id = ? WHERE request_key = ? AND (run_id IS NULL OR run_id = ?) AND NOT EXISTS (SELECT 1 FROM abandoned_keys WHERE request_key = ?)",
      )
      .run(runId, key, runId, key);
    if (updated.changes !== 1)
      throw new Error("Admission disagrees with the saved intent.");
  }

  confirmedRun(key) {
    return this.db
      .prepare("SELECT run_id FROM confirmed_runs WHERE request_key = ?")
      .get(key)?.run_id;
  }

  confirmRun(intent, runId) {
    // Repair an unused legacy acknowledgement and lock in the verified key together.
    const key = intent.request_key;
    this.transaction(() => {
      const current = this.read(key);
      if (!current || current.inputs !== intent.inputs || this.abandoned(key))
        throw bindingConflict(key);
      const prior = current.run_id;
      const confirmed = this.confirmedRun(key);
      if (confirmed !== undefined) {
        if (prior !== runId || confirmed !== runId) throw bindingConflict(key);
        return;
      }
      if (prior !== runId) {
        if (
          prior !== intent.run_id ||
          this.db
            .prepare(
              "SELECT 1 FROM intents WHERE run_id = ? " +
                "UNION ALL SELECT 1 FROM effects WHERE run_id = ? " +
                "UNION ALL SELECT 1 FROM event_checkpoints WHERE run_id = ? " +
                "UNION ALL SELECT 1 FROM event_effects WHERE run_id = ? LIMIT 1",
            )
            .get(runId, prior, prior, prior)
        )
          throw bindingConflict(key);
        this.db
          .prepare("UPDATE intents SET run_id = ? WHERE request_key = ?")
          .run(runId, key);
      }
      this.db
        .prepare("INSERT INTO confirmed_runs VALUES (?, ?)")
        .run(key, runId);
    });
  }

  recordEffect(runId, fields) {
    // One application consumer per database. A pre-upgrade effect already counts.
    const serialized = JSON.stringify(sorted(fields));
    return this.transaction(() => {
      const inserted = this.db
        .prepare(
          "INSERT INTO effects (run_id, fields) VALUES (?, ?) ON CONFLICT(run_id) DO NOTHING",
        )
        .run(runId, serialized);
      const saved = this.db
        .prepare("SELECT fields FROM effects WHERE run_id = ?")
        .get(runId).fields;
      if (!matches(saved, fields))
        throw new Error("A previously consumed run has different fields.");
      this.db
        .prepare("INSERT INTO consumed VALUES (?, ?) ON CONFLICT DO NOTHING")
        .run(this.caller, runId);
      return inserted.changes === 1;
    });
  }

  checkpoint(consumer, runId) {
    const row = this.db
      .prepare(
        "SELECT cursor, sequence FROM event_checkpoints WHERE consumer = ? AND run_id = ?",
      )
      .get(consumer, runId);
    return [row?.cursor ?? null, row?.sequence ?? null];
  }

  recordEventPage(consumer, runId, previous, events, nextCursor) {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const [cursor, savedSequence] = this.checkpoint(consumer, runId);
      if (cursor !== previous[0] || savedSequence !== previous[1]) {
        this.db.exec("ROLLBACK");
        return null;
      }
      let count = 0;
      let sequence = savedSequence;
      let lastInPage = null;
      const find = this.db.prepare(
        "SELECT sequence, event_type, status FROM event_effects WHERE consumer = ? AND run_id = ? AND event_id = ?",
      );
      const insert = this.db.prepare(
        "INSERT INTO event_effects VALUES (?, ?, ?, ?, ?, ?)",
      );
      for (const event of events) {
        if (lastInPage !== null && event.sequence !== lastInPage + 1) {
          throw new Error("The event page is not contiguous.");
        }
        lastInPage = event.sequence;
        const prior = find.get(consumer, runId, event.event_id);
        if (prior) {
          if (
            prior.sequence !== event.sequence ||
            prior.event_type !== event.type ||
            prior.status !== event.status
          ) {
            throw new Error("The event ID disagrees with the saved event.");
          }
        } else {
          if (sequence !== null && event.sequence <= sequence) {
            throw new Error("A stale event disagrees with the saved sequence.");
          }
          insert.run(
            consumer,
            runId,
            event.event_id,
            event.sequence,
            event.type,
            event.status,
          );
          count += 1;
        }
        if (sequence === null || event.sequence > sequence) {
          if (sequence !== null && event.sequence !== sequence + 1) {
            throw new Error("The event stream has a gap.");
          }
          sequence = event.sequence;
        }
      }
      if (cursor === null || sequence !== savedSequence) {
        this.db
          .prepare(
            "INSERT INTO event_checkpoints (consumer, run_id, cursor, sequence) VALUES (?, ?, ?, ?) ON CONFLICT (consumer, run_id) DO UPDATE SET cursor = excluded.cursor, sequence = excluded.sequence",
          )
          .run(consumer, runId, nextCursor, sequence);
      }
      this.db.exec("COMMIT");
      return count;
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }

  reconcileEvents(consumer, runId, previous, status) {
    return (
      this.db
        .prepare(
          "UPDATE event_checkpoints SET cursor = NULL, sequence = NULL, reconciled_status = ? WHERE consumer = ? AND run_id = ? AND cursor = ? AND sequence IS ?",
        )
        .run(status, consumer, runId, ...previous).changes === 1
    );
  }
}
