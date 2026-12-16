import { parseWireJson } from "../../packages/workflow-studio-client/src/canonical";
import {
  compareFrozenExamples,
  type FrozenLogicComparison,
} from "./frozen-logic-comparison";
import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { formatAuthoringJson } from "./workflow-authoring";
import { LogicApproval, useRuleApprovals } from "./LogicApproval";
import {
  GuidelineDifferences,
  GuidelineImport,
  GuidelineRows,
  guidelineRows,
} from "./GuidelineTable";
import { approvalLabel } from "./rule-approval";
import { LogicAssistance } from "./LogicAssistance";
import { LogicSelect, LogicText, LogicToggle } from "./LogicFields";
import {
  LogicFieldsEditor,
  LogicProgramEditor,
  LogicReferenceEditor,
} from "./LogicProgram";
import {
  FrozenLogicComparisonResults,
  LogicBatchResults,
  LogicExamplesEditor,
  LogicTryInput,
  LogicVersionComparison,
} from "./LogicExamples";
import { divisionLogic, supportLogic } from "./support-logic";
import {
  emptyLogic,
  logicAccessDenied,
  logicPath,
  logicStatus as status,
  newLogicId,
  sameLogicValue,
  type LogicApi,
  type LogicBatch,
  type LogicRecord,
} from "./custom-logic";
import type {
  LogicCase,
  LogicDefinition,
  LogicFrozen,
  LogicPin,
  LogicSummary,
  LogicUsage,
  LogicPublishRequest,
} from "./types";

type CatalogItem = LogicSummary;
type Usage = LogicUsage;
type SaveIntent = Omit<LogicRecord, "id" | "digest">;
type PublishIntent = LogicPublishRequest;
type Pending =
  | { type: "save"; body: SaveIntent }
  | { type: "publish"; body: PublishIntent; previousVersions: number[] };
type Launch = {
  workflowId: string;
  workflowName: string;
  pin?: LogicPin;
  edit?: boolean;
  trigger: HTMLElement | null;
};

const namePattern = /^[a-z][a-z0-9_.-]{0,63}$/;
const isDraft = (item: CatalogItem): item is LogicRecord =>
  "definition" in item && !!item.definition;
const title = (item: CatalogItem) =>
  isDraft(item) ? item.definition.label : (item.label ?? item.id);
const message = (error: unknown) =>
  error instanceof Error ? error.message : "The rule request failed.";
const uncertain = (error: unknown) =>
  status(error) === undefined || Number(status(error)) >= 500;

function acceptedSave(proposed: SaveIntent, existing: LogicRecord) {
  return (
    existing.revision === proposed.revision + 1 &&
    existing.id === proposed.definition.id &&
    existing.workflow_id === proposed.workflow_id &&
    existing.visibility === proposed.visibility &&
    sameLogicValue(existing.definition, proposed.definition) &&
    sameLogicValue(existing.case_reasons, proposed.case_reasons)
  );
}

export function CustomLogicDialog({
  launch,
  api,
  permissions,
  canUse,
  onClose,
  onUse,
}: {
  launch: Launch;
  api: LogicApi;
  permissions: string[];
  canUse: boolean;
  onClose: () => void;
  onUse: (frozen: LogicFrozen) => void;
}) {
  const canAuthor = permissions.includes("author_rule");
  const canApprove = permissions.includes("approve_tool");
  const { workflowId, workflowName, pin } = launch;
  const [catalog, setCatalog] = useState<CatalogItem[] | null>(null);
  const [itemId, setItemId] = useState(pin?.id ?? "");
  const [versions, setVersions] = useState<LogicFrozen[]>([]);
  const approvals = useRuleApprovals(api);
  const approvalFor = (item: LogicFrozen) =>
    approvals.find(item.id, item.version, item.digest);
  const showApproval = (item: LogicFrozen) => (
    <LogicApproval
      key={item.id + ":" + item.version + ":" + item.digest}
      api={api}
      entry={approvalFor(item)}
      label={item.definition.label}
      canApprove={canApprove}
      loading={approvals.checking}
      onApproval={approvals.update}
      onUnavailable={() => {
        revoke();
        setError("This rule version is no longer available to you.");
      }}
    />
  );
  const [usage, setUsage] = useState<Usage[] | null>(null);
  const [chosenVersion, setChosenVersion] = useState(pin?.version ?? 0);
  const [editor, setEditor] = useState(false);
  const [record, setRecord] = useState<LogicRecord | null>(null);
  const [definition, setDefinition] = useState(emptyLogic);
  const [guidelineEditor, setGuidelineEditor] = useState(false);
  const [visibility, setVisibility] =
    useState<LogicRecord["visibility"]>("private");
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [tab, setTab] = useState("fields");
  const [batch, setBatch] = useState<LogicBatch | null>(null);
  const [comparison, setComparison] = useState<LogicBatch | null>(null);
  const [versionComparison, setVersionComparison] =
    useState<FrozenLogicComparison | null>(null);
  const [trial, setTrial] = useState<LogicBatch | null>(null);
  const [ack, setAck] = useState(false);
  const [retainedPublication, setRetainedPublication] =
    useState<PublishIntent | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [pending, setPending] = useState<Pending | null>(null);
  const [conflict, setConflict] = useState<LogicRecord | null>(null);
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [accessLost, setAccessLost] = useState(false);
  const [notice, setNotice] = useState("");
  const heading = useRef<HTMLHeadingElement>(null);
  const write = useRef(false);
  const readSequence = useRef(0);
  const active = useRef(false);
  const denied = useRef(false);
  const editButton = useRef<HTMLButtonElement>(null);
  const chooser = useRef<HTMLDivElement>(null);
  const selectedItem = catalog?.find((item) => item.id === itemId);
  const version = versions.find((item) => item.version === chosenVersion);
  const newest = versions.reduce<LogicFrozen | undefined>(
    (previous, current) =>
      !previous || previous.version < current.version ? current : previous,
    undefined,
  );
  const pinnedVersion = versions.find(
    (candidate) => candidate.digest === pin?.digest,
  );
  const predecessor = versions.reduce<LogicFrozen | undefined>(
    (previous, item) =>
      version &&
      item.version < version.version &&
      (!previous || item.version > previous.version)
        ? item
        : previous,
    undefined,
  );
  const reference =
    pin?.id === itemId ? (pinnedVersion ?? predecessor) : predecessor;
  const publishedRows = guidelineRows(version?.definition);
  const previousRows = guidelineRows(predecessor?.definition);
  const newestRows = guidelineRows(newest?.definition);
  const draftRows = guidelineRows(definition);
  const dirty =
    editor &&
    (record
      ? !sameLogicValue(record.definition, definition) ||
        record.visibility !== visibility ||
        Object.keys(reasons).length > 0
      : !sameLogicValue(emptyLogic(), definition));
  const path = logicPath(record?.id ?? definition.id);
  const disabled = !!busy || !!pending || !!conflict || !canAuthor;
  const belongsHere = (item: CatalogItem) =>
    item.visibility === "shared" || item.workflow_id === workflowId;
  const visible = catalog?.filter(belongsHere) ?? [];
  const revoke = () => {
    denied.current = true;
    setAccessLost(true);
    setCatalog(null);
    setVersions([]);
    setUsage(null);
    setPending(null);
    setConflict(null);
    setRecord(null);
    setDefinition(emptyLogic());
    setError(
      "Access to this rule changed. Open Custom logic again to refresh access.",
    );
    resetTest();
  };
  const resetTest = () => {
    setBatch(null);
    setTrial(null);
    setComparison(null);
    setVersionComparison(null);
    setAck(false);
    setRetainedPublication(null);
  };
  const change = (next: LogicDefinition) => {
    setDefinition(next);
    resetTest();
  };
  const applyRecord = (next: LogicRecord) => {
    setRecord(next);
    setDefinition(next.definition);
    setReasons({});
    setVisibility(next.visibility);
    setItemId(next.id);
    setCatalog((current) => [
      next,
      ...(current ?? []).filter((item) => item.id !== next.id),
    ]);
    resetTest();
  };

  useEffect(() => {
    active.current = true;
    const sequence = ++readSequence.current;
    void api<CatalogItem[]>("/logic/definitions").then(
      (rows) => {
        if (
          active.current &&
          !denied.current &&
          sequence === readSequence.current
        )
          setCatalog(rows);
      },
      (reason) => {
        if (
          active.current &&
          !denied.current &&
          sequence === readSequence.current
        ) {
          if (logicAccessDenied(reason)) revoke();
          else setError(message(reason));
        }
      },
    );
    return () => {
      active.current = false;
    };
  }, [api]);

  useEffect(() => {
    if (!itemId || !catalog || accessLost) return;
    let current = true;
    setVersions([]);
    setUsage(null);
    setConfirm(false);
    const resource = logicPath(itemId);
    void api<LogicFrozen[]>(
      `${resource}/versions`,
      "GET",
      undefined,
      async (source) => parseWireJson(source) as LogicFrozen[],
    ).then(
      (rows) => {
        if (!current || denied.current) return;
        setVersions(rows);
        const chosen = rows.find((row) => row.digest === pin?.digest);
        const latest = rows.reduce(
          (previous, row) => Math.max(previous, row.version),
          0,
        );
        setChosenVersion(chosen?.version ?? latest);
      },
      (reason) => {
        if (current) {
          if (logicAccessDenied(reason)) revoke();
          else setError(message(reason));
        }
      },
    );
    void api<Usage[]>(`${resource}/usage`).then(
      (rows) => {
        if (current && !denied.current) setUsage(rows);
      },
      (reason) => {
        if (current) {
          setUsage(null);
          if (logicAccessDenied(reason)) revoke();
        }
      },
    );
    return () => {
      current = false;
    };
    // Reload the dependency view on entry, on selection and after the first catalog response.
  }, [api, itemId, !!catalog, pin?.digest, accessLost]);

  const execute = async (label: string, run: () => Promise<void>) => {
    if (write.current || denied.current) return;
    write.current = true;
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await run();
    } catch (reason) {
      if (active.current) {
        if (logicAccessDenied(reason)) revoke();
        else setError(message(reason));
      }
    } finally {
      write.current = false;
      if (active.current) setBusy("");
    }
  };

  const start = (template: LogicDefinition) => {
    setEditor(true);
    setGuidelineEditor(false);
    setRecord(null);
    setReasons({});
    setVisibility(workflowId ? "private" : "shared");
    setConflict(null);
    setConfirm(false);
    setTab("fields");
    setError("");
    setNotice("");
    setVersions([]);
    setUsage(null);
    setItemId("");
    change(template);
    heading.current?.focus();
  };

  const startGuideline = () => {
    start({ ...emptyLogic(), id: newLogicId("guidelines"), label: "Pricing guideline table" });
    setGuidelineEditor(true);
    setTab("guidelines");
    setVisibility("shared");
  };

  const previewGuideline = (body: { source: string } | { sample: "baseline" | "revised" }) =>
    void execute("Preparing guideline draft", async () => {
      const next = await api<{ definition: LogicDefinition }>(`${path}/guideline-preview`, "POST", {
        ...body,
        revision: record?.revision ?? 0,
        label: definition.label,
      });
      if (!active.current || denied.current) return;
      change({
        ...next.definition,
        cases: draftRows ? definition.cases : next.definition.cases,
      });
      setNotice("CSV preview ready. Review the table and save your draft.");
    });

  const savedCases = record?.definition.cases ?? [];
  const changedCases = [
    ...savedCases.filter(
      (item) =>
        !definition.cases.some(
          (sample) => sample.id === item.id && sameLogicValue(item, sample),
        ),
    ),
    ...(newest?.definition.cases ?? []).filter(
      (item) =>
        !savedCases.some((sample) => sample.id === item.id) &&
        definition.cases.some(
          (sample) => sample.id === item.id && !sameLogicValue(item, sample),
        ),
    ),
  ];
  const requiredReasons = changedCases.filter(
    (item) => !reasons[item.id]?.trim(),
  );
  const save = () =>
    void execute("Saving draft", async () => {
      const intent: SaveIntent = {
        revision: record?.revision ?? 0,
        definition,
        visibility,
        workflow_id: visibility === "private" ? workflowId : null,
        case_reasons: Object.fromEntries(
          changedCases.map((item) => [item.id, reasons[item.id]?.trim() ?? ""]),
        ),
      };
      try {
        const next = await api<LogicRecord>(path, "PUT", intent);
        if (denied.current) return;
        if (!acceptedSave(intent, next))
          throw new Error("The save acknowledgement did not match this draft.");
        applyRecord(next);
        setNotice(`Saved draft revision ${next.revision}.`);
      } catch (reason) {
        if (status(reason) === 409) {
          const current = await api<LogicRecord>(path).catch((problem) => {
            if (logicAccessDenied(problem)) throw problem;
            return null;
          });
          if (current) setConflict(current);
          throw new Error(
            "The saved revision changed. Your local edits are still open.",
          );
        }
        if (!uncertain(reason)) throw reason;
        setPending({ type: "save", body: intent });
        throw new Error(
          "The save acknowledgement is uncertain. Check the saved draft before retrying.",
        );
      }
    });

  const refreshVersions = async (id: string) => {
    const list = await api<LogicFrozen[]>(`${logicPath(id)}/versions`);
    setVersions(list);
    return list;
  };

  const adoptPublished = (frozen: LogicFrozen) => {
    approvals.refresh();
    setVersions((old) => [
      frozen,
      ...old.filter((item) => item.version !== frozen.version),
    ]);
    setChosenVersion(frozen.version);
    setNotice(`Published immutable version ${frozen.version}.`);
  };

  const publish = () =>
    void execute("Publishing rule", async () => {
      if (!record || !batch || dirty) return;
      const intent: PublishIntent = retainedPublication ?? {
        revision: record.revision,
        digest: record.digest,
        ...(ack && batch.analysis.status === "inconclusive"
          ? {
              acknowledgement: {
                digest: record.digest,
                analyzer: batch.analysis.analyzer,
              },
            }
          : {}),
      };
      try {
        const frozen = await api<LogicFrozen>(
          `${path}/publish`,
          "POST",
          intent,
        );
        if (denied.current) return;
        if (frozen.id !== record.id || frozen.digest !== intent.digest)
          throw new Error(
            "The publication acknowledgement did not match this draft.",
          );
        adoptPublished(frozen);
        setRetainedPublication(null);
      } catch (reason) {
        if (!uncertain(reason)) throw reason;
        setPending({
          type: "publish",
          body: intent,
          previousVersions: versions.map((item) => item.version),
        });
        throw new Error(
          "The publication acknowledgement is uncertain. Check immutable versions before retrying.",
        );
      }
    });

  const reconcile = () =>
    void execute("Checking saved rule", async () => {
      if (!pending) return;
      if (pending.type === "save") {
        const saved = await api<LogicRecord>(
          logicPath(pending.body.definition.id),
        ).catch((reason) => {
          if (status(reason) === 404 && pending.body.revision === 0)
            return null;
          throw reason;
        });
        if (saved && acceptedSave(pending.body, saved)) {
          applyRecord(saved);
          setNotice(`Recovered saved revision ${saved.revision}.`);
        } else if (saved && saved.revision !== pending.body.revision) {
          setConflict(saved);
          setError(
            "Another revision was saved. Your local edits are still open.",
          );
        } else {
          setNotice(
            "The attempted save is absent. Your draft is ready for an explicit retry.",
          );
        }
      } else {
        const list = await refreshVersions(definition.id);
        const frozen = list.find(
          (item) =>
            item.digest === pending.body.digest &&
            !pending.previousVersions.includes(item.version),
        );
        if (frozen) {
          adoptPublished(frozen);
          setRetainedPublication(null);
        } else {
          const saved = await api<LogicRecord>(path);
          if (denied.current) return;
          if (
            !record ||
            saved.revision !== pending.body.revision ||
            saved.digest !== pending.body.digest ||
            saved.visibility !== record.visibility ||
            saved.workflow_id !== record.workflow_id
          ) {
            setRetainedPublication(null);
            setConflict(saved);
            setError(
              "The saved rule changed. Review the current revision before publishing.",
            );
          } else {
            setRetainedPublication(pending.body);
            setNotice(
              "The exact saved revision still matches. Retry the same publication to confirm its outcome.",
            );
          }
        }
      }
      setPending(null);
    });

  const evaluate = (
    kind: "qualification" | "comparison" | "trial",
    cases?: LogicCase[],
  ) =>
    void execute(
      kind === "qualification" ? "Testing examples" : "Evaluating rule",
      async () => {
        if (!record || dirty) return;
        if (kind === "qualification") {
          setBatch(null);
          setAck(false);
          setRetainedPublication(null);
        }
        if (kind === "comparison") setComparison(null);
        if (kind === "trial") setTrial(null);
        const { revision, digest } = record;
        const evaluation = await api<LogicBatch>(`${path}/test`, "POST", {
          revision,
          digest,
          ...(cases ? { cases } : {}),
        });
        if (denied.current) return;
        if (
          evaluation.revision !== revision ||
          evaluation.digest !== digest ||
          evaluation.evaluator !== definition.evaluator
        )
          throw new Error(
            "The evaluation response did not match the saved rule.",
          );
        if (kind === "qualification") setBatch(evaluation);
        if (kind === "comparison") setComparison(evaluation);
        if (kind === "trial") setTrial(evaluation);
      },
    );

  const covered =
    batch &&
    (definition.table?.rows.every((row) =>
      batch.coverage.rows.includes(row.id),
    ) ??
      true) &&
    (!definition.table ||
      batch.analysis.otherwise_reachable === false ||
      batch.coverage.otherwise);
  const eligible =
    !!batch?.passed &&
    covered &&
    batch.analysis.status !== "defect" &&
    (batch.analysis.status !== "inconclusive" || ack) &&
    definition.cases.length > 0;
  const close = () => {
    if (write.current || pending) return;
    if (dirty) {
      setConfirm(true);
      return;
    }
    onClose();
  };

  function leaveEditor() {
    setEditor(false);
    setConflict(null);
    setConfirm(false);
    setError("");
    resetTest();
    requestAnimationFrame(() =>
      (editButton.current ?? chooser.current)?.focus(),
    );
  }

  return (
    <Dialog
      open
      onOpenChange={(open) => {
        if (!open) close();
      }}
    >
      <DialogContent
        className="logic-dialog"
        onOpenAutoFocus={(event) => {
          event.preventDefault();
          heading.current?.focus();
        }}
        onCloseAutoFocus={(event) => {
          event.preventDefault();
          launch.trigger?.focus();
        }}
      >
        <DialogHeader>
          <DialogTitle ref={heading} tabIndex={-1}>
            {editor ? definition.label || "New custom logic" : "Custom logic"}
          </DialogTitle>
          <DialogDescription>
            {editor
              ? guidelineEditor
                ? "Review guideline rows and test the saved draft with independent examples."
                : "Author formulas and qualify a saved rule with independent examples."
              : workflowId
                ? `Choose a published rule version for ${workflowName}.`
                : "Choose a published rule version."}
          </DialogDescription>
        </DialogHeader>
        {!canAuthor && <p>Your role cannot change rules.</p>}
        {error && (
          <p className="inline-error" role="alert">
            {error}
          </p>
        )}
        {notice && (
          <p className="logic-status" role="status">
            {notice}
          </p>
        )}
        {busy && <p role="status">{busy}…</p>}
        {pending && (
          <Button variant="outline" disabled={!!busy} onClick={reconcile}>
            Check saved {pending.type === "save" ? "draft" : "versions"}
          </Button>
        )}
        {conflict && (
          <div className="logic-card">
            <p>
              Server revision {conflict.revision} · {conflict.definition.label}
            </p>
            <details>
              <summary>Review differences in retained examples</summary>
              <LogicVersionComparison
                baseline={{
                  id: conflict.id,
                  digest: conflict.digest,
                  version: conflict.revision,
                  definition: conflict.definition,
                }}
                candidate={definition}
              />
            </details>
            <div className="logic-controls">
              <Button
                variant="outline"
                onClick={() => {
                  setRecord(conflict);
                  setConflict(null);
                  resetTest();
                  setError("");
                }}
              >
                Keep my edits on revision {conflict.revision}
              </Button>
              <Button
                variant="ghost"
                onClick={() => {
                  applyRecord(conflict);
                  setConflict(null);
                  setError("");
                }}
              >
                Replace my edits with server draft
              </Button>
            </div>
          </div>
        )}
        {confirm && !accessLost && (
          <div className="logic-card" role="status">
            <p>Discard unsaved rule edits?</p>
            <div className="logic-controls">
              <Button variant="outline" onClick={() => setConfirm(false)}>
                Keep editing
              </Button>
              <Button variant="destructive" onClick={onClose}>
                Discard and close
              </Button>
            </div>
          </div>
        )}
        {accessLost ? (
          <DialogFooter>
            <Button variant="outline" onClick={onClose}>
              Close
            </Button>
          </DialogFooter>
        ) : editor ? (
          <>
            <fieldset className="logic-stack" disabled={disabled}>
              <div className="logic-controls">
                <LogicText
                  label="Rule name"
                  value={definition.label}
                  onChange={(label) => change({ ...definition, label })}
                />
                {!record && (
                  <LogicText
                    label="Rule ID"
                    value={definition.id}
                    onChange={(id) => change({ ...definition, id })}
                  />
                )}
                <LogicSelect
                  label="Visibility"
                  value={visibility}
                  options={[
                    ["private", "Workflow private", !workflowId],
                    ["shared", "Shared with the team"],
                  ]}
                  onChange={(next) => {
                    setVisibility(next as LogicRecord["visibility"]);
                    resetTest();
                  }}
                />
              </div>
              <LogicText
                label="Description"
                value={definition.description}
                onChange={(description) =>
                  change({ ...definition, description })
                }
              />
              <Tabs value={tab} onValueChange={setTab}>
                <TabsList
                  className="logic-tabs"
                  aria-label="Custom logic editor sections"
                >
                  {guidelineEditor ? (
                    <TabsTrigger value="guidelines">Guideline table</TabsTrigger>
                  ) : (
                    <>
                      <TabsTrigger value="fields">Fields</TabsTrigger>
                      <TabsTrigger value="program">Program</TabsTrigger>
                      <TabsTrigger value="data">Reference data</TabsTrigger>
                      <TabsTrigger value="assistance">Assistance</TabsTrigger>
                    </>
                  )}
                  <TabsTrigger value="examples">Examples</TabsTrigger>
                  <TabsTrigger value="versions">Versions</TabsTrigger>
                </TabsList>
                {guidelineEditor && (
                  <TabsContent value="guidelines">
                    <GuidelineImport
                      definition={definition}
                      saved={!!record}
                      validIdentity={namePattern.test(definition.id) && !!definition.label.trim()}
                      onPreview={previewGuideline}
                    />
                    {newest && newestRows && draftRows && (
                      <GuidelineDifferences candidate={draftRows} previous={newestRows} version={newest.version} />
                    )}
                  </TabsContent>
                )}
                <TabsContent value="fields">
                  <LogicFieldsEditor
                    definition={definition}
                    onChange={change}
                  />
                </TabsContent>
                <TabsContent value="program">
                  <LogicProgramEditor
                    definition={definition}
                    onChange={change}
                    api={api}
                    onDenied={revoke}
                  />
                </TabsContent>
                <TabsContent value="data">
                  <LogicReferenceEditor
                    definition={definition}
                    onChange={change}
                  />
                </TabsContent>
                <TabsContent value="examples">
                  <LogicExamplesEditor
                    definition={definition}
                    onChange={change}
                    baseline={newest}
                    savedCases={savedCases}
                    reasons={reasons}
                    onReasons={(next) => {
                      setReasons(next);
                      resetTest();
                    }}
                  />
                  {record && (
                    <LogicTryInput
                      key={record.revision}
                      definition={definition}
                      disabled={disabled || dirty}
                      result={trial}
                      onEdit={() => setTrial(null)}
                      onRun={(sample) => evaluate("trial", [sample])}
                    />
                  )}
                  {batch && (
                    <LogicBatchResults
                      batch={batch}
                      title="Example results"
                      qualification
                    />
                  )}
                  {batch?.analysis.status === "inconclusive" && (
                    <LogicToggle
                      label="Acknowledge that the analyzer could not prove that rows are disjoint. Runtime ambiguity still fails."
                      checked={ack}
                      onChange={setAck}
                    />
                  )}
                  {!!requiredReasons.length && (
                    <p role="status">
                      Add reasons for changed examples:{" "}
                      {requiredReasons.map((item) => item.id).join(", ")}.
                    </p>
                  )}
                </TabsContent>
                <TabsContent value="assistance">
                  <LogicAssistance
                    api={api}
                    definition={definition}
                    onDenied={revoke}
                    onAdopt={(next) => {
                      change(next);
                      setTab("program");
                      setNotice(
                        "Proposal applied to your local draft. Save and rerun the independent examples.",
                      );
                    }}
                  />
                </TabsContent>
                <TabsContent value="versions">
                  {newest ? (
                    <>
                      {showApproval(newest)}
                      <LogicVersionComparison
                        baseline={newest}
                        candidate={definition}
                      />
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={disabled || dirty || !record}
                        onClick={() =>
                          evaluate("comparison", newest.definition.cases)
                        }
                      >
                        Run version {newest.version} examples on this draft
                      </Button>
                      {comparison && (
                        <LogicBatchResults
                          batch={comparison}
                          title="Earlier expectations and draft results"
                          qualification
                        />
                      )}
                    </>
                  ) : (
                    <p>
                      Publish the first version to establish the comparison
                      baseline.
                    </p>
                  )}
                </TabsContent>
              </Tabs>
            </fieldset>
            <DialogFooter className="logic-footer">
              <Button
                variant="ghost"
                disabled={!!busy || !!pending || dirty}
                onClick={leaveEditor}
              >
                Back to versions
              </Button>
              <Button
                variant="outline"
                disabled={
                  disabled ||
                  (guidelineEditor && !draftRows) ||
                  !namePattern.test(definition.id) ||
                  !definition.label.trim() ||
                  !!requiredReasons.length ||
                  (!!record && !dirty)
                }
                onClick={save}
              >
                Save draft
              </Button>
              <Button
                variant="outline"
                disabled={disabled || !record || dirty}
                onClick={() => {
                  setTab("examples");
                  evaluate("qualification");
                }}
              >
                Test examples
              </Button>
              <Button
                disabled={disabled || !record || dirty || !eligible}
                onClick={publish}
              >
                {retainedPublication
                  ? "Retry same publication"
                  : "Publish rule version"}
              </Button>
            </DialogFooter>
          </>
        ) : (
          <>
            <div ref={chooser} tabIndex={-1} className="logic-controls">
              {catalog && (
                <LogicSelect
                  label="Rule"
                  value={itemId}
                  options={[
                    ["", "Choose a rule"],
                    ...(!visible.some((item) => item.id === itemId) && itemId
                      ? [[itemId, itemId] as [string, string]]
                      : []),
                    ...visible.map((item): [string, string] => [
                      item.id,
                      `${title(item)} · ${item.visibility === "private" ? "Workflow private" : "Shared"}`,
                    ]),
                  ]}
                  onChange={(id) => {
                    if (busy) return;
                    setVersionComparison(null);
                    setItemId(id);
                    setError("");
                    setNotice("");
                  }}
                />
              )}
              {canAuthor && (
                <Button variant="outline" onClick={() => start(emptyLogic())}>
                  Create rule
                </Button>
              )}
              {canAuthor && (
                <Button variant="outline" onClick={startGuideline}>
                  Import guideline CSV
                </Button>
              )}
              {canAuthor && (
                <Button variant="ghost" onClick={() => start(supportLogic())}>
                  Choose support queue template
                </Button>
              )}
              {canAuthor && (
                <Button variant="ghost" onClick={() => start(divisionLogic())}>
                  Division probe template
                </Button>
              )}
            </div>
            {!catalog && !error && <p role="status">Loading rules…</p>}
            {itemId && (
              <>
                {versions.length > 0 && (
                  <LogicSelect
                    label="Published version"
                    value={String(chosenVersion)}
                    options={versions.map((item) => [
                      String(item.version),
                      `Version ${item.version} · ${approvals.checking ? "Checking approval…" : approvalLabel(approvalFor(item))}${item.digest === pin?.digest ? " · In use in this workflow" : ""}`,
                    ])}
                    onChange={(value) => {
                      if (busy) return;
                      setVersionComparison(null);
                      setChosenVersion(Number(value));
                    }}
                  />
                )}
                {version && (
                  <div className="logic-subgroup">
                    <h3>{version.definition.label}</h3>
                    <p>{version.definition.description}</p>
                    {publishedRows && <GuidelineRows rows={publishedRows} />}
                    {publishedRows && previousRows && predecessor && (
                      <GuidelineDifferences candidate={publishedRows} previous={previousRows} version={predecessor.version} />
                    )}
                    <details className="logic-card">
                      <summary>
                        Read the published rule and its examples
                      </summary>
                      <pre tabIndex={0}>
                        {formatAuthoringJson(version.definition)}
                      </pre>
                    </details>
                    {showApproval(version)}
                    <dl className="logic-value-list">
                      <div>
                        <dt>Digest</dt>
                        <dd>
                          <code>{version.digest}</code>
                        </dd>
                      </div>
                      <div>
                        <dt>Evaluator</dt>
                        <dd>
                          <code>{version.definition.evaluator}</code>
                        </dd>
                      </div>
                      <div>
                        <dt>Inputs</dt>
                        <dd>
                          {version.definition.inputs
                            .map((field) => field.name)
                            .join(", ") || "None"}
                        </dd>
                      </div>
                      <div>
                        <dt>Outputs</dt>
                        <dd>
                          {version.definition.output_fields
                            .map((field) => field.name)
                            .join(", ") || "None"}
                        </dd>
                      </div>
                    </dl>
                    {reference && reference.digest !== version.digest && (
                      <>
                        <p>
                          Version {reference.version} ·{" "}
                          {approvalLabel(approvalFor(reference))}
                        </p>
                        <LogicVersionComparison
                          baseline={reference}
                          candidate={version.definition}
                        />
                        {canAuthor && reference.definition.cases.length > 0 && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={!!busy}
                            onClick={() =>
                              void execute(
                                "Comparing retained examples",
                                async () => {
                                  setVersionComparison(null);
                                  const result = await compareFrozenExamples(
                                    api,
                                    reference,
                                    version,
                                  );
                                  if (!denied.current)
                                    setVersionComparison(result);
                                },
                              )
                            }
                          >
                            Run version {reference.version} examples on both
                            versions
                          </Button>
                        )}
                        {canAuthor &&
                          versionComparison?.baseline.digest ===
                            reference.digest &&
                          versionComparison.candidate.digest ===
                            version.digest && (
                            <FrozenLogicComparisonResults
                              comparison={versionComparison}
                            />
                          )}
                      </>
                    )}
                    {usage && (
                      <details className="logic-card">
                        <summary>
                          Workflow usage (
                          {
                            usage.filter(
                              (item) => item.digest === version.digest,
                            ).length
                          }
                          )
                        </summary>
                        <ul className="logic-value-list">
                          {usage
                            .filter((item) => item.digest === version.digest)
                            .map((item) => (
                              <li
                                key={`${item.workflow_id}:${item.node_id}:${item.release_id ?? item.revision}`}
                              >
                                <strong>{item.workflow_id}</strong> ·{" "}
                                {item.node_id} ·{" "}
                                {item.release_id
                                  ? `Release ${item.release_id}`
                                  : `Draft revision ${item.revision}`}
                              </li>
                            ))}
                        </ul>
                      </details>
                    )}
                  </div>
                )}
                {canAuthor && selectedItem && isDraft(selectedItem) && (
                  <Button
                    ref={editButton}
                    size="sm"
                    variant="outline"
                    onClick={() => {
                      applyRecord(selectedItem);
                      setEditor(true);
                      const isGuideline = !!guidelineRows(selectedItem.definition);
                      setGuidelineEditor(isGuideline);
                      setTab(isGuideline ? "guidelines" : "fields");
                      heading.current?.focus();
                    }}
                  >
                    Edit rule draft
                  </Button>
                )}
              </>
            )}
            <DialogFooter className="logic-footer">
              <Button variant="outline" onClick={close}>
                Close
              </Button>
              {canUse && (
                <Button
                  disabled={
                    !version || version.digest === pin?.digest ||
                    (!!publishedRows && approvalFor(version)?.status !== "approved")
                  }
                  onClick={() => {
                    if (version) onUse(version);
                  }}
                >
                  {pin ? "Adopt selected version" : "Use selected version"}
                </Button>
              )}
            </DialogFooter>
          </>
        )}
      </DialogContent>
    </Dialog>
  );
}
