import { PricingCases } from "./PricingCases";
import { PricingRelease } from "./PricingRelease";
import { PricingCanvas } from "./PricingCanvas";
import { emptyPricingWorkflow, type PricingBlueprint } from "./pricing-authoring";
import { PricingRunDetails } from "./PricingRunDetails";
import { PricingRequester } from "./PricingRequester";
import { findActiveRelease } from "./active-release";
import { VersionBadge } from "./VersionBadge";
import { useReleaseVersions } from "./pricing-versions";
import {
  authoringRights,
  importIfAllowed,
  importRefusal,
  isCertifiedDraft,
} from "./authoring-rights";
import {
  addTypeDetail,
  catalogFor,
  createTypedDraft,
  dialogTypes,
  draftType,
  failTypeDetail,
  finishTypeRead,
  neededType,
  readTypeDetail,
  noTypeReads,
  pinnedView,
  readTypeCatalog,
  startTypeRead,
  type TypeReads,
} from "./workflow-types";
import { TypeBuilder } from "./TypeBuilder";
import { TypeCaseResults, TypeCases } from "./TypeCases";
import { TypeRequester } from "./TypeRequester";
import { historyKind } from "./type-run";
import { typedPanels } from "./type-builder";
import {
  submissionBelongs,
  submissionContext,
  typeEvidencePath,
  type TypeCaseRun,
} from "./type-cases";
import type { TypedRelease } from "./PricingRelease";
import { refusal, type Refusal } from "./type-refusals";
import { casesSlot, HeldWork, heldBeforeSwitch, requestSlot } from "./held-work";
import {
  addressAfterSwitch,
  pageGate,
  readSwitchOutcome,
  switchNotice,
  switchOutcome,
} from "./request-gate";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  Handle,
  MarkerType,
  Position,
  ReactFlowProvider,
  type Connection,
  type Edge,
  type NodeProps,
  type Node as FlowNode,
} from "@xyflow/react";
import {
  ArrowRight,
  Download,
  Upload,
  Save,
  ScanSearch,
  SlidersHorizontal,
  FileJson,
  Network,
  UserRoundCog,
  ListChecks,
  ReceiptText,
  ArrowUpRight,
  CheckCheck,
  ChevronDown,
  ChevronRight,
  CircleCheck,
  CircleHelp,
  Clock3,
  Braces,
  Copy,
  FileText,
  Eye,
  EyeOff,
  History,
  Layers,
  Loader2,
  PanelRight,
  Play,
  Plus,
  RefreshCw,
  Search,
  ShieldCheck,
  Trash2,
  Undo2,
  Unplug,
  Workflow as WorkflowIcon,
  X,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Badge } from "@/components/ui/badge";
import { Choice, Field } from "@/components/ui/field";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type {
  Binding,
  CatalogItem,
  Draft,
  EdgeSpec,
  Issue,
  Operation,
  Receipt,
  Release,
  Run,
  Step,
  Workflow,
  FieldSpec,
  ImportPreview,
  WorkflowBundle,
  LogicFrozen,
  JsonValue,
} from "./types";

import { WorkflowCanvas } from "./WorkflowCanvas";
import {
  ConnectionDetails,
  executionConnectionId,
  executionExitLabels,
} from "./ConnectionDetails";
import {
  ProviderIcon,
  ProviderIdentity,
  resolveProvider,
} from "./provider-identity";
import {
  WorkflowGlyph,
  workflowCategories as stepCategories,
} from "./workflow-icons";
import type { PositionUpdates } from "./canvas-state";

import { responseError } from "../../packages/eva-workflow-client/src/errors";
import { NewWorkflowDialog } from "./NewWorkflowDialog";
import { WorkflowInputs } from "./WorkflowInputs";
import {
  authoringWire,
  formatAuthoringJson,
  inputSchemaVersion,
} from "./workflow-authoring";
import { parseWireJson } from "../../packages/eva-workflow-client/src/canonical.js";
import { ApiReference } from "./ApiReference";
import { CustomLogicDialog } from "./CustomLogic";
import { LogicExplanationView } from "./LogicExamples";
import { RunLogicEvidence } from "./RunLogicEvidence";
import { QualifyLogicImport } from "./QualifyLogicImport";
import { LogicValues } from "./LogicFields";
import {
  pruneWorkflowPins,
  setChildPin,
  setExtensionPin,
  setLogicPin,
} from "./custom-logic";
import { WorkflowCallLibrary, type CallCandidate } from "./WorkflowCallLibrary";
import { childOutputFields } from "../../packages/eva-workflow-client/src/release-contract";
import { IntegrationWorkbench } from "./IntegrationWorkbench";
import { ReviewInbox } from "./ReviewInbox";
import {
  AcrBusinessEvidence,
  AcrCaseState,
  useAcrCase,
} from "./AcrBusinessEvidence";
import { SdkExamples } from "./SdkExamples";
import {
  WorkspaceFrame,
  workspaceViews,
  type WorkspaceView,
} from "./WorkspaceFrame";
import { useWorkspaceRoute, workspaceHash } from "./workspace-route";

const RUN_ACCEPTED =
  "Run accepted. You can leave this page and follow it in Run history.";
const RUN_BLOCKED = "Run blocked. See the reason below.";
const RUN_COMPLETED = "Run completed. The saved result is ready to inspect.";
const flowSteps = [
  { kind: "logic", label: "Custom logic" },
  { kind: "subworkflow", label: "Subworkflow" },
  { kind: "extension", label: "Local extension" },
  { kind: "condition", label: "Condition" },
  { kind: "publish", label: "Save result" },
  { kind: "review", label: "Review" },
] as const;

const runStates = {
  completed: { title: "Run completed", label: "Completed", icon: CircleCheck },
  blocked: { title: "Run blocked", label: "Blocked", icon: CircleHelp },
  queued: { title: "Run queued", label: "Queued", icon: Clock3 },
  running: { title: "Run running", label: "Running", icon: Play },
  recovering: { title: "Run recovering", label: "Recovering", icon: History },
  awaiting_review: {
    title: "Awaiting review",
    label: "Awaiting review",
    icon: stepCategories.review.icon,
  },
  rejected: { title: "Review rejected", label: "Rejected", icon: X },
} satisfies Record<
  Run["status"],
  { title: string; label: string; icon: typeof Play }
>;

type NodeData = {
  step: Step;
  connection?: string;
  status?: string;
  invalid?: boolean;
  [key: string]: unknown;
};

function operationCategory(connection?: string): "api" | "data" | "model" {
  if (connection === "scripted-model") return "model";
  if (connection === "snowflake-fixture") return "data";
  return "api";
}

const WorkflowNode = memo(
  function WorkflowNode({ data, selected }: NodeProps<FlowNode<NodeData>>) {
    const { step, connection, status, invalid } = data;
    const category =
      step.kind === "operation" ? operationCategory(connection) : step.kind;
    const { label } = stepCategories[category];
    const provider =
      step.kind === "operation" ? resolveProvider(connection) : null;
    const inputCount = Object.keys(step.bindings).length;
    return (
      <div
        className={`workflow-node ${selected ? "is-selected" : ""} ${invalid ? "is-invalid" : ""} ${status === "completed" ? "is-complete" : ""}`}
        data-category={category}
      >
        <Handle type="target" position={Position.Top} />
        <div className="node-title">
          <span className="node-icon" data-category={category}>
            {provider ? (
              <ProviderIcon connection={connection} size={20} />
            ) : (
              <WorkflowGlyph kind={category} size={20} />
            )}
          </span>
          <div className="node-heading">
            <strong title={step.label}>{step.label}</strong>
            <span className="node-category">
              {provider ? `${provider.service} · ${provider.mode}` : label}
            </span>
          </div>
          {status === "completed" ? (
            <CircleCheck
              className="node-status"
              size={14}
              aria-label="Completed"
            />
          ) : invalid ? (
            <CircleHelp
              className="node-status"
              size={14}
              aria-label="Needs attention"
            />
          ) : null}
        </div>
        <div className="node-meta">
          <code>
            {step.operation ||
              (step.kind === "condition"
                ? `equals ${String(step.equals ?? "…")}`
                : step.kind === "review"
                  ? "Approve → save · Reject → end"
                  : step.kind === "logic"
                    ? `Rule version ${step.logic?.version ?? "—"}`
                    : step.kind === "subworkflow"
                      ? step.child?.release_id
                      : step.kind === "extension"
                        ? `Extension version ${step.extension?.version ?? "—"}`
                        : "Saved result")}
          </code>
          <span>
            {inputCount} {inputCount === 1 ? "input" : "inputs"}
          </span>
        </div>
        {step.kind === "condition" ? (
          <>
            <Handle
              id="yes"
              type="source"
              position={Position.Bottom}
              style={{ left: "28%" }}
            />
            <Handle
              id="no"
              type="source"
              position={Position.Bottom}
              style={{ left: "75%" }}
            />
            <div className="branch-labels">
              <span>Yes</span>
              <span>No</span>
            </div>
          </>
        ) : step.kind !== "publish" ? (
          <Handle
            id={step.kind === "review" ? "approved" : "next"}
            type="source"
            position={Position.Bottom}
          />
        ) : null}
      </div>
    );
  },
  (previous, next) =>
    previous.data === next.data && previous.selected === next.selected,
);
const nodeTypes = { workflow: WorkflowNode };
const pretty = (value: unknown) => JSON.stringify(value, null, 2);
function jsonObject(
  text: string,
  reviver?: Parameters<typeof JSON.parse>[1],
): Record<string, unknown> {
  const value: unknown = JSON.parse(text, reviver);
  if (!value || typeof value !== "object" || Array.isArray(value))
    throw new Error();
  return value as Record<string, unknown>;
}

function importRequest(
  text: string,
  preview = false,
): [string, "POST", unknown] {
  let versionTwo = false;
  try {
    const document = jsonObject(text);
    versionTwo =
      document.format === "eva.workflow.bundle" && document.version === 2;
  } catch {
    /* The legacy endpoint supplies the validation error. */
  }
  return versionTwo
    ? [
        preview ? "/logic/import/preview" : "/logic/import",
        "POST",
        `{"document":${text.trim()}}`,
      ]
    : [preview ? "/imports/preview" : "/imports", "POST", { document: text }];
}

function readRunInput(text: string): Record<string, JsonValue> {
  try {
    const value = parseWireJson(text);
    return value && typeof value === "object" && !Array.isArray(value)
      ? (value as Record<string, JsonValue>)
      : {};
  } catch {
    return {};
  }
}

const decodeDraft = async <T,>(text: string): Promise<T> =>
  parseWireJson(text) as T;

const utc = (value: string) =>
  new Date(value).toLocaleTimeString("en-US", {
    timeZone: "UTC",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  }) + " UTC";

const pricingWorkflowId = "finance-acr-demo-v1";

function StudioApp() {
  const [identity, setIdentity] = useState({
    subject: "anonymous",
    team: "lab",
    permissions: [] as string[],
    fixture_sign_in: false,
    sign_in_mode: undefined as "local" | "entra" | undefined,
    roles: [] as string[],
  });
  const hostedIdentity = identity.sign_in_mode === "entra";
  const identityLabel = hostedIdentity ? identity.roles.join(", ") || "No assigned role" : identity.subject;
  const [identityOpen, setIdentityOpen] = useState(false);
  const [logicLaunch, setLogicLaunch] = useState<{
    workflowId: string;
    workflowName: string;
    trigger: HTMLElement;
    node?: Step;
  } | null>(null);
  const [callLaunch, setCallLaunch] = useState<{
    workflowId: string;
    trigger: HTMLElement;
    kind: CallCandidate["kind"];
    node?: Step;
  } | null>(null);
  const logicFocusAfterAdd = useRef(false);
  const [qualifyImportOpen, setQualifyImportOpen] = useState(false);
  const qualifyImportTrigger = useRef<HTMLButtonElement>(null);
  const callFocusAfterAdd = useRef(false);
  const callInspectorTrigger = useRef<HTMLButtonElement>(null);
  const logicInspectorTrigger = useRef<HTMLButtonElement>(null);
  const [typedRunInputs, setTypedRunInputs] = useState(true);
  const [accessCode, setAccessCode] = useState("");
  const [showAccessCode, setShowAccessCode] = useState(false);
  const accessRef = useRef<HTMLInputElement>(null);
  const canApproveTool = identity.permissions.includes("approve_tool");
  const canSubmit = identity.permissions.includes("submit");
  const canActivate = identity.permissions.includes("activate");
  const canManageReleases = identity.permissions.includes("manage_releases");
  const registerTrigger = useRef<HTMLButtonElement>(null);
  const [workflows, setWorkflows] = useState<Draft[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null),
    [catalog, setCatalog] = useState<CatalogItem[]>([]),
    [selected, setSelected] = useState("case");
  const [loading, setLoading] = useState(true),
    [busy, setBusy] = useState(""),
    [error, setError] = useState(""),
    [notice, setNotice] = useState("");
  const [dirty, setDirty] = useState(false),
    [undo, setUndo] = useState<Workflow[]>([]),
    [issues, setIssues] = useState<Issue[]>([]);
  const [workspaceReady, setWorkspaceReady] = useState(false);
  const [newWorkflowOpen, setNewWorkflowOpen] = useState(false);
  // Work a person must not lose by visiting another view: requests whose outcome is unknown
  // and unrun case edits. Memory only, for the signed-in identity only.
  const heldWork = useRef(new HeldWork()).current;
  // How the identity switch before this reload ended, when it was refused or could not be
  // confirmed; read once, and removed from the address before anything else reads it.
  const endedSwitch = useRef<ReturnType<typeof readSwitchOutcome> | null>(null);
  if (endedSwitch.current === null) {
    endedSwitch.current = readSwitchOutcome(window.location.href);
    if (endedSwitch.current.address !== window.location.href)
      window.history.replaceState(null, "", endedSwitch.current.address);
  }
  // What the reopened switch dialog says about the switch before this reload. Kept apart from
  // the page's other messages, so a later failure cannot replace it; it lasts until the dialog
  // is closed or another switch is confirmed.
  const [switchNote, setSwitchNote] = useState("");
  // True once this page has read its session; the identity label is shown only then.
  const [sessionKnown, setSessionKnown] = useState(false);
  // The server's refusal of the last draft started from a certified type.
  const [typedRefusal, setTypedRefusal] = useState<Refusal | null>(null);
  const [workflowInputsOpen, setWorkflowInputsOpen] = useState(false);
  const [inputEditsPending, setInputEditsPending] = useState(false);
  const newWorkflowTrigger = useRef<HTMLButtonElement>(null);
  const workflowInputsTrigger = useRef<HTMLButtonElement>(null);
  const newWorkflowCreated = useRef(false);
  const blockWorkflowSwitch =
    dirty ||
    inputEditsPending ||
    !!logicLaunch ||
    !!callLaunch ||
    qualifyImportOpen;
  const [release, setRelease] = useState<Release | null>(null),
    [run, setRun] = useState<Run | null>(null),
    [receipt, setReceipt] = useState<Receipt | null>(null);
  const [history, setHistory] = useState<Run[]>([]);
  const { route, navigate } = useWorkspaceRoute();
  const view = route.view;
  const workflowId = route.view === "build" ? route.workflowId : undefined;
  const routeRunId = route.view === "history" ? route.runId : undefined;
  const routeStepId = route.view === "history" ? route.stepId : undefined;
  const routeReviewId = route.view === "reviews" ? route.reviewId : undefined;
  const [unavailableWorkflow, setUnavailableWorkflow] = useState("");
  const [unavailableRun, setUnavailableRun] = useState("");
  const navigateView = (next: WorkspaceView) => {
    if (next === view && !route.invalid) return;
    if (next === "build") navigate({ view: next, workflowId: draft?.spec.id });
    else navigate({ view: next });
  };
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [view]);
  const historyHeading = useRef<HTMLHeadingElement>(null);
  const [historyFocusTarget, setHistoryFocusTarget] = useState<string | null>(
    null,
  );
  const [visitedReviewIdentity, setVisitedReviewIdentity] = useState("");
  const reviewIdentity = `${identity.team}:${identity.subject}`;
  useEffect(() => {
    if (view === "reviews" && !loading)
      setVisitedReviewIdentity(reviewIdentity);
  }, [view, loading, reviewIdentity]);
  const [search, setSearch] = useState("");
  const [providerFilter, setProviderFilter] = useState("all");
  const [connectionSelection, setConnectionSelection] = useState<{
    workflow: string;
    edge: string;
  } | null>(null);
  const [libraryOpen, setLibraryOpen] = useState(true);
  const [inspectorOpen, setInspectorOpen] = useState(true);
  const [runOpen, setRunOpen] = useState(true);
  const librarySearch = useRef<HTMLInputElement>(null);
  const identityTrigger = useRef<HTMLButtonElement>(null);
  const [scenario, setScenario] = useState("CASE-1042"),
    [runInput, setRunInput] = useState('{"case_id":"CASE-1042"}');
  const [registerOpen, setRegisterOpen] = useState(false),
    [connectionFrom, setConnectionFrom] = useState(""),
    [connectionTo, setConnectionTo] = useState(""),
    [connectionPort, setConnectionPort] = useState("next");
  const [importOpen, setImportOpen] = useState(false),
    [importText, setImportText] = useState(""),
    [importPreview, setImportPreview] = useState<ImportPreview | null>(null);
  const importTrigger = useRef<HTMLButtonElement>(null);
  const importInput = useRef<HTMLTextAreaElement>(null);
  useEffect(() => {
    if (importOpen && error) importInput.current?.focus();
  }, [importOpen, error]);
  const [opName, setOpName] = useState("Read service policy"),
    [opId, setOpId] = useState("policy.lookup.v1"),
    [opConnection, setOpConnection] = useState("snowflake-fixture");
  const [opInput, setOpInput] = useState('{"region":"Midwest"}'),
    [opOutput, setOpOutput] = useState(
      '{"response_window":"Next business day"}',
    );
  const csrf = useRef(""),
    pendingRuns = useRef(new Map<string, string>()),
    receiptSequence = useRef(0),
    busyRef = useRef(false);
  const spec = draft?.spec;
  const isPricing = spec?.id === pricingWorkflowId;
  // The offered certified types, read once for each identity and again each time Builder
  // opens. Only the latest read for the identity signed in counts.
  const [typeReads, setTypeReads] = useState<TypeReads>(noTypeReads);
  // The types read for the person signed in; null until they have been read.
  const typeCatalog = catalogFor(typeReads, reviewIdentity);
  // A pinned draft opens only once its type is resolved for the person signed in.
  const pinned = spec ? pinnedView(spec, typeReads, reviewIdentity) : "none";
  const typeUnread = pinned === "loading";
  const typeUnavailable = pinned === "failed" || pinned === "not-offered";
  // A draft of a certified type carries its pin, or has an ID an offered type reserves. Any
  // other workflow is read-only for a person who may build certified types only.
  const rights = authoringRights(
    identity.permissions,
    spec ? { certified: isCertifiedDraft(spec, typeCatalog) } : null,
  );
  // A pinned draft whose type is not resolved cannot be changed or published from here.
  const canAuthor = rights.canAuthor && !typeUnread && !typeUnavailable;
  const { certifiedOnly } = rights;
  // The offered type of the open draft, other than the pricing review, which keeps its own
  // screens.
  const typedType = isPricing ? undefined : draftType(typeCatalog, spec);
  // An import is judged by the workflow being imported, whatever workflow is open.
  const importRefused = importPreview &&
    importRefusal(
      identity.permissions,
      importPreview.workflow?.id,
      isCertifiedDraft(importPreview.workflow, typeCatalog),
    );
  const nodeCount = spec?.nodes.length;
  useEffect(() => {
    const page = loading
      ? "Opening workspace"
      : !spec
        ? "Workspace unavailable"
        : view === "build"
          ? spec.name
          : workspaceViews.find((item) => item.id === view)?.label;
    document.title = `${page} | Workflow Studio`;
  }, [loading, spec?.name, view]);
  const operations = useMemo(
    () =>
      Object.fromEntries(
        catalog
          .filter((c) => c.status === "approved")
          .map((c) => [c.operation.id, c.operation]),
      ),
    [catalog],
  );
  const step = spec?.nodes.find((n) => n.id === selected),
    op = step?.operation ? operations[step.operation] : undefined;
  const stepLogic = step?.logic
    ? spec?.logic_definitions?.[step.logic.digest]
    : undefined;
  const stepChild = step?.child
    ? spec?.child_releases?.[step.child.release_digest]
    : undefined;
  const stepExtension = step?.extension
    ? spec?.extensions?.[step.extension.digest]
    : undefined;
  const callInputs = stepChild?.material.spec.inputs ?? stepExtension?.inputs;
  useEffect(() => {
    if (
      callFocusAfterAdd.current &&
      !callLaunch &&
      (stepChild || stepExtension)
    ) {
      callFocusAfterAdd.current = false;
      callInspectorTrigger.current?.focus();
    }
  }, [callLaunch, stepChild, stepExtension]);
  useEffect(() => {
    if (logicFocusAfterAdd.current && !logicLaunch && stepLogic) {
      logicFocusAfterAdd.current = false;
      logicInspectorTrigger.current?.focus();
    }
  }, [logicLaunch, stepLogic]);
  const stepCategory =
    step &&
    stepCategories[
      step.kind === "operation" ? operationCategory(op?.connection) : step.kind
    ];
  const stepsById = useMemo(
    () => new Map(spec?.nodes.map((node) => [node.id, node])),
    [spec?.nodes],
  );
  const selectedConnection =
    spec && connectionSelection?.workflow === spec.id
      ? spec.edges.find(
          (edge) => executionConnectionId(edge) === connectionSelection.edge,
        )
      : undefined;
  const selectedEdgeId = selectedConnection
    ? executionConnectionId(selectedConnection)
    : undefined;
  const connectionSource =
    selectedConnection && stepsById.get(selectedConnection.source);
  const connectionDestination =
    selectedConnection && stepsById.get(selectedConnection.target);
  const markStepSelected = useCallback((id: string) => {
    setSelected(id);
    setConnectionSelection(null);
  }, []);
  const selectStep = (id: string) => {
    markStepSelected(id);
    setInspectorOpen(true);
  };
  const selectConnection = (edge: string) => {
    if (!spec) return;
    setConnectionSelection((current) =>
      current?.workflow === spec.id && current.edge === edge
        ? current
        : { workflow: spec.id, edge },
    );
    setInspectorOpen(true);
  };

  // Sends one request. Everything the page sends goes through `api` below, which passes the
  // page's request gate; only the identity switch calls this directly.
  const ungatedRequest = useCallback(
    async <T,>(
      path: string,
      method = "GET",
      body?: unknown,
      decode?: (text: string) => Promise<T>,
    ): Promise<T> => {
      const controller = new AbortController(),
        timeout = setTimeout(() => controller.abort(), 15000);
      try {
        const response = await fetch(`/api${path}`, {
          method,
          headers: {
            "Content-Type": "application/json",
            "x-studio-csrf": csrf.current,
          },
          credentials: "same-origin",
          body: typeof body === "string" ? body : JSON.stringify(body),
          signal: controller.signal,
        });
        if (response.ok && decode) return await decode(await response.text());
        // A refusal keeps its status whatever its body is, so a missing address is recognised.
        let unreadable = "";
        const data = await response.json().catch(() => {
          unreadable =
            "Studio returned an unreadable response. Check run history before retrying.";
          if (response.ok) throw new Error(unreadable);
          return null;
        });
        if (!response.ok) {
          const failure = responseError(
            response.status,
            data,
            method === "GET",
            new Set(),
            new Set(),
          );
          failure.message =
            unreadable ||
            (typeof data?.message === "string"
              ? data.message
              : "The request could not be completed.");
          if (path.startsWith("/logic/") && response.status === 422) {
            const locator = [data?.field, data?.clause_id].filter(
              (item) =>
                typeof item === "string" &&
                /^[a-z][a-z0-9_.-]{0,63}$/.test(item),
            );
            if (locator.length) failure.message += ` (${locator.join(" · ")})`;
          }
          throw failure;
        }
        return data as T;
      } catch (e) {
        if (e instanceof Error && e.name === "AbortError")
          throw new Error(
            "The response timed out. Check run history before retrying; a run may already have finished.",
          );
        if (e instanceof TypeError)
          throw new Error(
            "Studio is unavailable. Keep your draft open and retry when the connection returns.",
          );
        throw e;
      } finally {
        clearTimeout(timeout);
      }
    },
    [],
  );
  // The one request helper of the page. Once an identity switch has begun it sends nothing,
  // and its callers never hear back, so nothing they started writes anything.
  const api = useCallback(
    <T,>(
      path: string,
      method = "GET",
      body?: unknown,
      decode?: (text: string) => Promise<T>,
    ): Promise<T> => pageGate.pass(() => ungatedRequest<T>(path, method, body, decode)),
    [ungatedRequest],
  );
  // Begins a chain of requests for a typed screen, bound to the sign-in it began in: it sends
  // nothing once that sign-in has ended or while an identity is being exchanged, checked at
  // the moment each request is sent.
  const signIn = useCallback(() => heldWork.ticket(api), [api, heldWork]);
  // True while any dialog or overlay App can open covers the page, each under the condition it
  // is shown under. A form shows an answer as seen, or takes a refusal, only while this is false.
  const covered =
    identityOpen ||
    newWorkflowOpen ||
    (workflowInputsOpen && !!spec) ||
    (qualifyImportOpen && !!draft && identity.permissions.includes("author_rule")) ||
    (!!logicLaunch && logicLaunch.workflowId === (spec?.id ?? "")) ||
    (!!callLaunch && callLaunch.workflowId === spec?.id) ||
    (importOpen && view === "contract") ||
    registerOpen;
  const inBuilder = view === "build";
  const canRead = identity.permissions.includes("read");
  // The identity the offered types were last read for, and how many reads have started.
  const typesReadFor = useRef("");
  const typeReadNumber = useRef(0);
  // Raised by Try again on an unavailable workflow type.
  const [typeRetries, setTypeRetries] = useState(0);
  const typesRetried = useRef(0);
  useEffect(() => {
    if (loading || !canRead) return;
    // Read once for each identity, again whenever Builder is opened, and on Try again.
    if (
      !inBuilder &&
      typesReadFor.current === reviewIdentity &&
      typesRetried.current === typeRetries
    )
      return;
    typesReadFor.current = reviewIdentity;
    typesRetried.current = typeRetries;
    const identity = reviewIdentity;
    const number = ++typeReadNumber.current;
    setTypeReads((state) => startTypeRead(state, identity, number));
    readTypeCatalog(api).then(
      (catalog) =>
        setTypeReads((state) => finishTypeRead(state, identity, number, { catalog })),
      () =>
        setTypeReads((state) =>
          finishTypeRead(state, identity, number, { failed: true }),
        ),
    );
  }, [api, loading, canRead, reviewIdentity, inBuilder, typeRetries]);
  // A type's full record is read only when a screen needs it: the open draft's type, the types
  // the New workflow dialog lists, and the type of a run whose details are on screen.
  const [historyType, setHistoryType] = useState<string>();
  const wantedTypes = [
    ...new Set(
      [
        isPricing ? undefined : neededType(typeCatalog, spec),
        ...(newWorkflowOpen ? dialogTypes(typeCatalog) : []),
        view === "history" ? historyType : undefined,
      ].filter((id): id is string => !!id),
    ),
  ];
  const typeDetailsStarted = useRef(new Set<string>());
  useEffect(() => {
    if (!typeCatalog) return;
    const identity = reviewIdentity;
    for (const id of wantedTypes) {
      const key = `${identity}\n${typeReads.latest}\n${id}`;
      if (
        typeCatalog.types.some((type) => type.definition.id === id) ||
        typeReads.failed.includes(id) ||
        typeDetailsStarted.current.has(key)
      )
        continue;
      typeDetailsStarted.current.add(key);
      // The answer counts only while this list read is still the latest and offers the type.
      const number = typeReads.latest;
      readTypeDetail(api, id).then(
        (type) => setTypeReads((state) => addTypeDetail(state, identity, number, type)),
        () => setTypeReads((state) => failTypeDetail(state, identity, number, id)),
      );
    }
    // The wanted list is compared by its contents.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, typeCatalog, typeReads.latest, typeReads.failed, reviewIdentity, wantedTypes.join("\n")]);
  // The release panel's versions. The heading describes the one the panel shows.
  // A typed workflow's versions use the same panel, with its own evidence and results.
  const pricingVersions = useReleaseVersions(api,
    typedType && spec ? spec.id : pricingWorkflowId,
    (isPricing || !!typedType) && !loading && view === "build" &&
      (canAuthor || canActivate || canManageReleases),
    release, setError,
    typedType ? "Unable to load submitted versions." : undefined,
    typedType ? reviewIdentity : undefined);
  const typedShown = typedPanels({
    canAuthor,
    canSubmit,
    canActivate,
    canManage: canManageReleases,
  });
  const typedRelease: TypedRelease | undefined = typedType && {
    evidencePath: typeEvidencePath,
    results: (run) => (
      <TypeCaseResults run={run as TypeCaseRun} observed={typedType.observed} />
    ),
    subject: identity.subject,
  };
  const [pricingHistoryRelease, setPricingHistoryRelease] = useState<string>();
  // The release last looked up for that, so no run details are drawn before it is known.
  const [pricingHistoryChecked, setPricingHistoryChecked] = useState<string>();
  useEffect(() => {
    let current = true;
    if (view === "history" && run?.release_id && run.inputs?.dossier) {
      const id = run.release_id;
      void api<Release[]>("/releases").then(
        (versions) => { if (current) {
          setPricingHistoryRelease(
            versions.find((v) => v.id === id && v.workflow_id === pricingWorkflowId)?.id,
          );
          setPricingHistoryChecked(id);
        } },
        () => { if (current) {
          setPricingHistoryRelease(undefined);
          setPricingHistoryChecked(id);
        } },
      );
    }
    return () => { current = false; };
  }, [api, view, run?.release_id, identity.subject]);
  useEffect(() => {
    if (!run || !["queued", "running", "recovering"].includes(run.status))
      return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let polls = 0;
    const poll = async () => {
      try {
        const current = await api<Run>(`/runs/${run.id}`);
        if (stopped) return;
        setRun((previous) =>
          previous?.id === current.id ? current : previous,
        );
        if (
          ["completed", "blocked", "rejected", "awaiting_review"].includes(
            current.status,
          )
        ) {
          setNotice((previous) =>
            previous === RUN_ACCEPTED
              ? current.status === "completed"
                ? RUN_COMPLETED
                : current.status === "awaiting_review"
                  ? "Waiting for an independent reviewer. Open Review inbox."
                  : current.status === "rejected"
                    ? "Review rejected. No result was saved."
                    : RUN_BLOCKED
              : previous,
          );
          return;
        }
        if (++polls < 40) timer = setTimeout(() => void poll(), 750);
        else
          setNotice(
            "This run is still active. Refresh its status when you are ready; no new run is needed.",
          );
      } catch {
        if (!stopped)
          setError(
            "Status updates stopped. Your accepted run remains saved. Reopen it from Run history after reconnecting.",
          );
      }
    };
    timer = setTimeout(() => void poll(), 750);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [api, run?.id, run?.status]);
  useEffect(() => {
    if (run)
      setHistory((items) =>
        items.map((item) =>
          item.id === run.id
            ? { ...item, status: run.status, reason: run.reason }
            : item,
        ),
      );
  }, [run?.id, run?.status, run?.reason]);
  const work = async (label: string, fn: () => Promise<void>) => {
    if (busyRef.current) return;
    busyRef.current = true;
    setBusy(label);
    setError("");
    setNotice("");
    try {
      await fn();
    } catch (e) {
      setError(
        e instanceof Error ? e.message : "The action could not be completed.",
      );
    } finally {
      busyRef.current = false;
      setBusy("");
    }
  };
  const load = useCallback(async () => {
    setLoading(true);
    setWorkspaceReady(false);
    setError("");
    try {
      const session = await api<{
        csrf: string;
        subject: string;
        team: string;
        permissions: string[];
        fixture_sign_in: boolean;
        sign_in_mode?: "local" | "entra";
        roles?: string[];
      }>("/session");
      csrf.current = session.csrf;
      setIdentity({ ...session, sign_in_mode: session.sign_in_mode ?? "local", roles: session.roles ?? [] });
      setSessionKnown(true);
      // The switch before the reload was refused or could not be confirmed: say so where it
      // was asked for, once, and only where fixture sign-in is offered.
      const notice = switchNotice(endedSwitch.current?.outcome ?? null, session.fixture_sign_in);
      if (endedSwitch.current) endedSwitch.current = { ...endedSwitch.current, outcome: null };
      if (notice) {
        setSwitchNote(notice);
        setIdentityOpen(true);
      }
      if (!session.permissions.includes("read")) {
        setWorkflows([]);
        setCatalog([]);
        setHistory([]);
        setDraft(null);
        setRun(null);
        setReceipt(null);
        setRelease(null);
        return;
      }
      const [flows, items, logs] = await Promise.all([
        api<Draft[]>("/workflows", "GET", undefined, decodeDraft),
        api<CatalogItem[]>("/catalog"),
        api<Run[]>("/runs"),
      ]);
      const current =
        flows.find((f) => f.spec.id === pricingWorkflowId) ||
        flows.find((f) => f.spec.id === "service-brief") || flows[0];
      setWorkflows(flows);
      setDraft(current ?? null);
      if (current) {
        markStepSelected(current.spec.nodes[0]?.id ?? "");
        setRunInput(formatAuthoringJson(current.spec.example_input));
      }
      setCatalog(items);
      setHistory(logs);
      setWorkspaceReady(true);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Unable to open the studio.");
    } finally {
      setLoading(false);
    }
  }, [api, markStepSelected]);
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (blockWorkflowSwitch) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [blockWorkflowSwitch]);
  const openWorkflow = useCallback(
    (target: Draft) => {
      setDraft(target);
      setWorkflows((items) =>
        items.some((item) => item.spec.id === target.spec.id)
          ? items
          : [target, ...items].slice(0, 100),
      );
      markStepSelected(target.spec.nodes[0]?.id ?? "");
      setUndo([]);
      setRelease(null);
      setRun(null);
      receiptSequence.current++;
      setReceipt(null);
      setIssues([]);
      setRunInput(formatAuthoringJson(target.spec.example_input));
    },
    [markStepSelected],
  );

  useEffect(() => {
    if (
      !workflowId ||
      loading ||
      workflowId === spec?.id ||
      blockWorkflowSwitch ||
      busy
    )
      return;
    let current = true;
    setUnavailableWorkflow("");
    void api<Draft>(
      `/workflows/${workflowId}`,
      "GET",
      undefined,
      decodeDraft,
    ).then(
      (target) => {
        if (!current) return;
        if (target?.spec?.id === workflowId) openWorkflow(target);
        else setUnavailableWorkflow(workflowId);
      },
      () => {
        if (current) setUnavailableWorkflow(workflowId);
      },
    );
    return () => {
      current = false;
    };
  }, [
    api,
    workflowId,
    loading,
    spec?.id,
    blockWorkflowSwitch,
    busy,
    openWorkflow,
  ]);

  useEffect(() => {
    if (loading || view !== "history") return;
    let current = true;
    void api<Run[]>("/runs").then(
      (items) => {
        if (current) setHistory(items);
      },
      () => {
        /* Keep the list available when the refresh fails. */
      },
    );
    return () => {
      current = false;
    };
  }, [api, loading, view]);

  useEffect(() => {
    if (loading || !routeRunId) return;
    let current = true;
    setUnavailableRun("");
    receiptSequence.current++;
    setReceipt(null);
    void api<Run>(`/runs/${routeRunId}`).then(
      (target) => {
        if (!current) return;
        if (target?.id === routeRunId) setRun(target);
        else setUnavailableRun(routeRunId);
      },
      () => {
        if (current) setUnavailableRun(routeRunId);
      },
    );
    return () => {
      current = false;
    };
  }, [api, loading, routeRunId]);

  useEffect(() => {
    if (historyFocusTarget === null) return;
    if (view !== "history" || historyFocusTarget !== (routeRunId ?? "")) {
      setHistoryFocusTarget(null);
      return;
    }
    if (routeRunId && run?.id !== routeRunId && unavailableRun !== routeRunId)
      return;
    setHistoryFocusTarget(null);
    historyHeading.current?.focus({ preventScroll: true });
  }, [historyFocusTarget, view, routeRunId, run?.id, unavailableRun]);
  const openRunHistory = (id?: string) => {
    setHistoryFocusTarget(id ?? "");
    navigate({ view: "history", runId: id });
  };

  const routedStep =
    routeStepId && run?.id === routeRunId
      ? run?.steps
          .slice()
          .reverse()
          .find((step) => step.node_id === routeStepId)
      : undefined;
  const routedReceiptId = routedStep?.receipt_id;
  const [unavailableReceipt, setUnavailableReceipt] = useState("");
  const [receiptStepSelection, setReceiptStepSelection] = useState("");
  useEffect(() => {
    if (!routeRunId) return;
    setReceiptStepSelection("");
    setReceipt(null);
    if (!routeStepId || !routedReceiptId) return;
    const sequence = ++receiptSequence.current;
    setUnavailableReceipt("");
    void api<Receipt>(`/runs/${routeRunId}/evidence/${routedReceiptId}`).then(
      (evidence) => {
        if (sequence !== receiptSequence.current) return;
        if (
          evidence?.id === routedReceiptId &&
          evidence.run_id === routeRunId
        ) {
          setReceipt(evidence);
          setReceiptStepSelection(routeStepId);
        } else {
          setUnavailableReceipt(routedReceiptId);
        }
      },
      () => {
        if (sequence === receiptSequence.current)
          setUnavailableReceipt(routedReceiptId);
      },
    );
    return () => {
      receiptSequence.current++;
    };
  }, [api, routeRunId, routeStepId, routedReceiptId]);
  const edit = (fn: (copy: Workflow) => void) => {
    if (!draft || busyRef.current || !canAuthor) return;
    const copy = structuredClone(draft.spec);
    // Schema and example changes replace these values. Keep their decoded numeric tokens.
    copy.inputs = draft.spec.inputs;
    copy.example_input = draft.spec.example_input;
    if (draft.spec.logic_definitions)
      copy.logic_definitions = draft.spec.logic_definitions;
    if (draft.spec.child_releases)
      copy.child_releases = draft.spec.child_releases;
    if (draft.spec.extensions) copy.extensions = draft.spec.extensions;
    fn(copy);
    pruneWorkflowPins(copy);
    setUndo((old) => [...old.slice(-24), draft.spec]);
    setDraft({ ...draft, spec: copy });
    setDirty(true);
    setIssues([]);
    setError("");
    setRelease(null);
  };
  const commitPositions = (positions: PositionUpdates) => {
    if (
      !spec ||
      !spec.nodes.some((node) => {
        const position = positions[node.id];
        return (
          position &&
          (position.x !== node.position.x || position.y !== node.position.y)
        );
      })
    )
      return;
    edit((copy) => {
      for (const node of copy.nodes) {
        if (positions[node.id]) node.position = positions[node.id];
      }
    });
  };
  const updateNode = (change: Partial<Step>) =>
    edit((copy) => {
      const target = copy.nodes.find((n) => n.id === selected);
      if (target) Object.assign(target, change);
    });
  const save = async () => {
    if (!draft) throw new Error("Open a workflow first.");
    if (!dirty) return draft;
    const saved = await api<Draft>(
      `${draft.spec.schema_version === 4 ? "/logic" : ""}/workflows/${draft.spec.id}`,
      "PUT",
      authoringWire({
        spec: draft.spec,
        revision: draft.revision,
      }),
      decodeDraft,
    );
    setDraft(saved);
    setWorkflows((old) => [
      saved,
      ...old.filter((f) => f.spec.id !== saved.spec.id),
    ]);
    setDirty(false);
    return saved;
  };
  const check = async () => {
    const result = await api<{ valid: boolean; issues: Issue[] }>(
      spec?.schema_version === 4 ? "/logic/validate" : "/validate",
      "POST",
      authoringWire(spec),
    );
    setIssues(result.issues);
    if (!result.valid) {
      const issueNode = result.issues.find((i) => i.node_id)?.node_id;
      if (issueNode) selectStep(issueNode);
      setRunOpen(true);
      throw new Error("Fix the highlighted workflow issues before publishing.");
    }
    setNotice(
      "Workflow checked. Every required input and connection is valid.",
    );
  };
  const publish = async () => {
    if (inputEditsPending)
      throw new Error(
        "Apply or discard pending input edits before publishing.",
      );
    await check();
    const saved = await save();
    const published = await api<Release>(
      `/workflows/${saved.spec.id}/publish`,
      "POST",
      { revision: saved.revision },
    );
    setRelease(published);
    setNotice(`Version ${published.version} submitted for activation.`);
    return published;
  };
  // Who has which workflow open now, so a late answer is shown only where it was asked for.
  const openContext = useRef("");
  openContext.current = submissionContext(reviewIdentity, spec?.id);
  /**
   * Submits the open typed draft for activation under the shared busy guard. Its answer is
   * returned to the panel that asked; the release is shown only if the same person still has
   * the same workflow open. The server checks the draft and its cases.
   */
  const submitTyped = async (send: typeof api = api): Promise<Release> => {
    if (!draft) throw new Error("Open a workflow first.");
    if (busyRef.current)
      throw new Error("Another action is still in progress. Try again when it has finished.");
    busyRef.current = true;
    setBusy("Submitting");
    const started = openContext.current;
    try {
      const published = await send<Release>(
        `/workflows/${draft.spec.id}/publish`,
        "POST",
        { revision: draft.revision },
      );
      if (submissionBelongs(started, openContext.current)) setRelease(published);
      return published;
    } finally {
      busyRef.current = false;
      setBusy("");
    }
  };
  const inspect = async (runId: string, receiptId: string) => {
    const sequence = ++receiptSequence.current;
    setReceipt(null);
    const evidence = await api<Receipt>(`/runs/${runId}/evidence/${receiptId}`);
    if (sequence === receiptSequence.current) setReceipt(evidence);
  };
  const execute = async (durable = false) => {
    setRunOpen(true);
    durable =
      durable ||
      !!spec?.nodes.some((node) =>
        ["review", "logic", "subworkflow", "extension"].includes(node.kind),
      );
    const inputText = runInput.trim();
    try {
      jsonObject(inputText);
    } catch {
      throw new Error("Enter a valid JSON object in Run inputs.");
    }
    const published = spec && await findActiveRelease(api, spec.id);
    if (!published) throw new Error("A release owner must activate a version before it can run.");
    const attempt = `${published.id}:${inputText}`;
    const key = pendingRuns.current.get(attempt) || crypto.randomUUID();
    pendingRuns.current.set(attempt, key);
    // Preserve the input JSON so the server can detect duplicate keys.
    const result = await api<Run>(
      durable ? "/submissions" : "/runs",
      "POST",
      `{"release_id":${JSON.stringify(published.id)},"inputs":${inputText},"idempotency_key":${JSON.stringify(key)}}`,
    );
    pendingRuns.current.delete(attempt);
    receiptSequence.current++;
    setReceipt(null);
    setRun(result);
    setNotice(
      result.status === "completed"
        ? RUN_COMPLETED
        : result.status === "blocked"
          ? RUN_BLOCKED
          : RUN_ACCEPTED,
    );
    setHistory(await api<Run[]>("/runs"));
    if (result.result) await inspect(result.id, result.result.receipt_id);
  };
  const add = (operation?: Operation, kind: Step["kind"] = "operation") => {
    const id = `step-${crypto.randomUUID().slice(0, 6)}`;
    edit((copy) => {
      if (operation?.schema_version === 2 && copy.schema_version === 1)
        copy.schema_version = 2;
      if (kind === "review" && copy.schema_version < 3) copy.schema_version = 3;
      copy.nodes.push({
        id,
        kind,
        label:
          operation?.label ||
          (kind === "condition"
            ? "Check condition"
            : kind === "review"
              ? "Review proposal"
              : "Save result"),
        operation: operation?.id || null,
        bindings: {},
        equals: kind === "condition" ? "high" : null,
        ...(kind === "review"
          ? {
              review: {
                expires_after_seconds: 3600,
                evidence_max_age_seconds: 86400,
              },
            }
          : {}),
        position: {
          x: 50,
          y: Math.max(0, ...copy.nodes.map((n) => n.position.y)) + 190,
        },
      });
    });
    selectStep(id);
  };
  const openLogic = (trigger: HTMLElement, node?: Step) => {
    setLogicLaunch({
      workflowId: spec?.id ?? "",
      workflowName: spec?.name ?? "",
      trigger,
      node,
    });
  };
  const applyLogic = (frozen: LogicFrozen) => {
    if (!spec || !logicLaunch || logicLaunch.workflowId !== spec.id) return;
    const id =
      logicLaunch.node?.id ?? `logic-${crypto.randomUUID().slice(0, 8)}`;
    edit((copy) => {
      if (!logicLaunch.node)
        copy.nodes.push({
          id,
          kind: "logic",
          label: frozen.definition.label,
          operation: null,
          bindings: {},
          equals: null,
          position: {
            x: 50,
            y: Math.max(0, ...copy.nodes.map((node) => node.position.y)) + 190,
          },
        });
      setLogicPin(copy, id, frozen);
    });
    setNotice(
      `Rule version ${frozen.version} selected. Save the workflow draft to retain this pin.`,
    );
    setLogicLaunch(null);
    logicFocusAfterAdd.current = true;
    selectStep(id);
  };
  const openCall = (
    kind: CallCandidate["kind"],
    trigger: HTMLElement,
    node?: Step,
  ) => {
    if (spec) setCallLaunch({ workflowId: spec.id, trigger, kind, node });
  };
  const applyCall = (candidate: CallCandidate) => {
    if (!spec || !callLaunch || callLaunch.workflowId !== spec.id) return;
    const id = callLaunch.node?.id ?? `call-${crypto.randomUUID().slice(0, 8)}`;
    const label =
      candidate.kind === "subworkflow"
        ? candidate.release.material.spec.name
        : candidate.extension.label;
    edit((copy) => {
      if (!callLaunch.node)
        copy.nodes.push({
          id,
          kind: candidate.kind,
          label,
          operation: null,
          bindings: {},
          equals: null,
          position: {
            x: 50,
            y: Math.max(0, ...copy.nodes.map((node) => node.position.y)) + 190,
          },
        });
      if (candidate.kind === "subworkflow")
        setChildPin(copy, id, candidate.release);
      else setExtensionPin(copy, id, candidate.digest, candidate.extension);
    });
    setNotice(
      "Call version selected. Save the workflow draft to retain this pin.",
    );
    setCallLaunch(null);
    callFocusAfterAdd.current = true;
    selectStep(id);
  };
  const connect = (connection: Connection) => {
    if (!connection.source || !connection.target) return;
    const port = (connection.sourceHandle || "next") as EdgeSpec["port"];
    edit((copy) => {
      copy.edges = copy.edges.filter(
        (e) => !(e.source === connection.source && e.port === port),
      );
      copy.edges.push({
        source: connection.source,
        target: connection.target,
        port,
      });
    });
  };
  const sourceOptions = useMemo(() => {
    if (!spec) return [];
    const fields = (
      source: string,
      label: string,
      list: FieldSpec[],
      root?: string,
      path: string[] = [],
    ): { value: string; label: string }[] =>
      list.flatMap((f) => {
        const key = root || f.name;
        const nested = root ? [...path, f.name] : [];
        return [
          {
            value: [source, key, ...nested].join("|"),
            label: `${label} → ${[key, ...nested].join(".")}`,
          },
          ...(f.type === "object" && !f.nullable
            ? fields(source, label, f.properties || [], key, nested)
            : []),
        ];
      });
    const outputs = (node: Step): FieldSpec[] => {
      if (node.operation) return operations[node.operation]?.outputs ?? [];
      if (node.logic)
        return (
          spec.logic_definitions?.[node.logic.digest]?.definition
            .output_fields ?? []
        );
      if (node.extension)
        return spec.extensions?.[node.extension.digest]?.outputs ?? [];
      if (node.child) {
        const child = spec.child_releases?.[node.child.release_digest];
        try {
          return child ? childOutputFields(child) : [];
        } catch {
          return [];
        }
      }
      return node.kind === "condition"
        ? [{ name: "outcome", type: "string" }]
        : [];
    };
    return [
      ...fields("input", "Run input", spec.inputs),
      ...spec.nodes
        .filter((n) => n.id !== selected)
        .flatMap((node) => fields(node.id, node.label, outputs(node))),
    ];
  }, [spec, selected, operations]);
  const bind = (field: string, value: string) => {
    const [source, fromField, ...path] = value.split("|");
    edit((copy) => {
      if (path.length && copy.schema_version === 1) copy.schema_version = 2;
      const target = copy.nodes.find((n) => n.id === selected);
      if (target) target.bindings[field] = { source, field: fromField, path };
    });
  };
  const nodes = useMemo(
    () =>
      spec?.nodes.map((n) => ({
        id: n.id,
        type: "workflow",
        position: n.position,
        data: {
          step: n,
          connection: n.operation
            ? operations[n.operation]?.connection
            : undefined,
          status:
            !dirty && release?.id === run?.release_id
              ? run?.steps.filter((s) => s.node_id === n.id).at(-1)?.status
              : undefined,
          invalid: issues.some((i) => i.node_id === n.id),
        },
        selected: n.id === selected && !selectedEdgeId,
      })) || [],
    [spec, operations, dirty, release, run, issues, selected, selectedEdgeId],
  );
  const edges = useMemo<Edge[]>(
    () =>
      spec?.edges.map((edge) => {
        const id = executionConnectionId(edge);
        const isSelected = selectedEdgeId === id;
        const adjacent =
          !selectedEdgeId &&
          (edge.source === selected || edge.target === selected);
        const color = isSelected
          ? "var(--selected-ink)"
          : adjacent
            ? "var(--focus)"
            : "var(--graph-line)";
        const from = stepsById.get(edge.source)?.label ?? edge.source;
        const to = stepsById.get(edge.target)?.label ?? edge.target;
        const exit = executionExitLabels[edge.port];

        return {
          id,
          source: edge.source,
          target: edge.target,
          sourceHandle: edge.port,
          label: edge.port === "next" ? undefined : exit,
          ariaLabel: `${from} to ${to}, ${exit} exit`,
          className: adjacent ? "is-adjacent" : undefined,
          selected: isSelected,
          type: "smoothstep",
          markerEnd: { type: MarkerType.ArrowClosed, color },
          labelStyle: { fill: "var(--muted)", fontSize: 12 },
        };
      }) || [],
    [spec?.edges, selected, selectedEdgeId, stepsById],
  );
  const register = async () => {
    const schema = (text: string) => {
      const fractionalFields = new Set<string>();
      const object = jsonObject(
        text,
        (key, value, context?: { source?: string }) => {
          if (
            typeof value === "number" &&
            context?.source &&
            /[.eE]/.test(context.source)
          )
            fractionalFields.add(key);
          return value;
        },
      );
      return Object.entries(object).map(([name, value]) => ({
        name,
        type:
          typeof value === "number"
            ? Number.isInteger(value) && !fractionalFields.has(name)
              ? "integer"
              : "number"
            : typeof value,
      }));
    };
    let inputs, outputs;
    try {
      inputs = schema(opInput);
      outputs = schema(opOutput);
    } catch {
      throw new Error(
        "Input and response examples must be valid JSON objects.",
      );
    }
    const contract = JSON.stringify({
      id: opId,
      label: opName,
      description:
        "Team-defined synthetic endpoint. Returns the saved fixture response.",
      connection: opConnection,
      inputs,
      outputs,
    });
    // Keep the original examples so API validation sees exactly what was entered.
    await api(
      "/operations",
      "POST",
      `${contract.slice(0, -1)},"example_input":${opInput},"fixture_response":${opOutput}}`,
    );
    setCatalog(await api<CatalogItem[]>("/catalog"));
    setRegisterOpen(false);
    setNotice(
      "Endpoint draft saved. Approve its fixture contract in the catalog to use it.",
    );
  };

  const catalogProviders = useMemo(() => {
    const providers = new Set<string>();
    const entries = catalog.map((item) => {
      const identity = resolveProvider(item.operation.connection);
      providers.add(identity.provider);
      return { item, identity };
    });
    return {
      entries,
      options: [
        { value: "all", label: "All providers" },
        ...Array.from(providers)
          .sort((a, b) => a.localeCompare(b))
          .map((provider) => ({ value: provider, label: provider })),
      ],
    };
  }, [catalog]);
  const activeProvider = catalogProviders.options.some(
    ({ value }) => value === providerFilter,
  )
    ? providerFilter
    : "all";
  const query = search.trim().toLowerCase();
  const visibleCatalog = catalogProviders.entries.filter(
    ({ item: { operation }, identity }) =>
      (activeProvider === "all" || identity.provider === activeProvider) &&
      [
        operation.label,
        operation.id,
        operation.connection,
        identity.provider,
        identity.service,
        identity.mode,
      ]
        .join(" ")
        .toLowerCase()
        .includes(query),
  );
  const visibleFlowSteps =
    activeProvider === "all"
      ? flowSteps.filter(({ kind, label }) =>
          `${label} ${stepCategories[kind].label}`
            .toLowerCase()
            .includes(query),
        )
      : [];
  const cannotAdd = !!busy || !canAuthor || (nodeCount ?? 0) >= 20;
  const showWorkflowContext =
    view === "contract" ||
    (view === "build" &&
      !route.invalid &&
      (!workflowId || workflowId === spec?.id));

  const showNewWorkflow =
    workspaceReady &&
    !loading &&
    (view === "build" || view === "contract" || !spec);
  const openInputs = () => setWorkflowInputsOpen(true);
  const restoreNewWorkflowFocus = () => {
    if (newWorkflowCreated.current) {
      newWorkflowCreated.current = false;
      workflowInputsTrigger.current?.focus();
    } else newWorkflowTrigger.current?.focus();
  };

  return (
    <div className="studio-shell">
      <header className="product-bar">
        <a
          className="brand"
          href={workspaceHash({ view: "build", workflowId: spec?.id })}
          aria-label="Workflow Studio home"
        >
          <span className="brand-mark">
            <WorkflowIcon size={17} aria-hidden="true" />
          </span>
          <strong className="brand-wordmark">Workflow Studio</strong>
        </a>
        {!loading && spec && (
          <div className="product-context">
            <div className="title-line">
              {view === "history" ? (
                <span className="product-context-label">Run history</span>
              ) : (
                <h1 title={showWorkflowContext ? spec.name : undefined}>
                  {view === "reviews"
                    ? "Human reviews"
                    : showWorkflowContext
                      ? spec.name
                      : "Builder"}
                </h1>
              )}
              {showWorkflowContext && (
                <VersionBadge api={api} release={release} dirty={dirty}
                  panel={pricingVersions.heading} />
              )}
            </div>
          </div>
        )}
        {!loading && spec && showWorkflowContext && !isPricing && !typedType &&
          pinned === "none" && (
          <fieldset
            className="heading-actions"
            aria-label="Workflow actions"
          >
            <Button
              variant="outline"
              size="sm"
              disabled={!!busy || !canAuthor || inputEditsPending}
              aria-label="Duplicate workflow"
              title="Create an independent copy of this workflow"
              onClick={() => {
                const copy = { ...spec };
                copy.id = `flow-${crypto.randomUUID().slice(0, 8)}`;
                copy.name = `${copy.name.slice(0, 65)} copy`;
                setDraft({ spec: copy, revision: 0, saved_at: "" });
                if (view === "build") navigate({ view, workflowId: copy.id });
                setDirty(true);
                setUndo([]);
                setRelease(null);
                setIssues([]);
                setRun(null);
                setReceipt(null);
                setNotice(
                  "Independent draft created. Save it to keep it in this workspace.",
                );
              }}
            >
              <Copy size={15} />
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!!busy || !canAuthor}
              onClick={() =>
                void work("Saving", async () => {
                  await save();
                  setNotice("Draft saved in Studio.");
                })
              }
            >
              <Save size={15} aria-hidden="true" /> Save draft
            </Button>
            <Button
              variant="outline"
              size="sm"
              disabled={!!busy || !rights.canPublish || inputEditsPending}
              onClick={() =>
                void work("Publishing", async () => {
                  await publish();
                })
              }
            >
              <ArrowUpRight size={15} /> Publish version
            </Button>
            <Button
              size="sm"
              disabled={!!busy || !canSubmit || inputEditsPending}
              className="run-button"
              aria-busy={busy === "Running"}
              onClick={() => void work("Running", () => execute())}
            >
              {busy === "Running" ? (
                <Loader2 size={15} className="spin" />
              ) : (
                <Play size={15} />
              )}{" "}
              Run workflow
            </Button>
          </fieldset>
        )}
        <div className="product-right">
          {showNewWorkflow && !canAuthor && identity.permissions.includes("read") && (
            <Button
              variant="outline"
              size="sm"
              disabled={!!busy}
              onClick={(event) => openLogic(event.currentTarget)}
            >
              Browse rules
            </Button>
          )}
          {showNewWorkflow && rights.canStart && (
            <Button
              ref={newWorkflowTrigger}
              variant="outline"
              size="sm"
              disabled={!!busy || blockWorkflowSwitch}
              title={
                blockWorkflowSwitch
                  ? "Apply or discard input edits and save the current draft first."
                  : undefined
              }
              onClick={() => {
                setError("");
                setTypedRefusal(null);
                setNewWorkflowOpen(true);
              }}
            >
              <Plus size={15} aria-hidden="true" /> New workflow
            </Button>
          )}
          <span
            className="workspace-mode"
            title="Synthetic pricing data, simulated sources and scripted AI."
          >
            <ShieldCheck size={14} aria-hidden="true" />
            {identity.sign_in_mode === undefined ? "Synthetic workspace" : hostedIdentity ? "Entra · synthetic" : "Local · synthetic"}
          </span>
          {sessionKnown ? (
            <span className="identity-label">{identityLabel}</span>
          ) : (
            // Keeps the label's place until the session is read, so the header does not move.
            <span className="identity-label-pending" aria-hidden="true">
              {identityLabel}
            </span>
          )}
          {identity.fixture_sign_in && (
            <Button
              variant="outline"
              size="sm"
              ref={identityTrigger}
              disabled={!!busy || blockWorkflowSwitch}
              title={
                blockWorkflowSwitch
                  ? "Save the draft before switching identities"
                  : undefined
              }
              onClick={() => setIdentityOpen(true)}
            >
              <UserRoundCog size={15} aria-hidden="true" /> Switch fixture
              identity
            </Button>
          )}
        </div>
      </header>
      <NewWorkflowDialog
        open={newWorkflowOpen}
        busy={busy === "Creating draft"}
        error={error}
        onOpenChange={setNewWorkflowOpen}
        restoreFocus={restoreNewWorkflowFocus}
        allowBlank={rights.offersBlank}
        // The pricing review keeps its own canvas, so it is offered as before and not here.
        types={(typeCatalog?.types ?? []).filter(
          (type) => type.definition.workflow_id !== pricingWorkflowId,
        )}
        refusal={typedRefusal}
        onCreateTyped={rights.offersCertified ? (type, body) =>
          void work("Creating draft", async () => {
            setTypedRefusal(null);
            try {
              const saved = await createTypedDraft(api, type.definition.id, body);
              openWorkflow(saved);
              setDirty(false);
              setNewWorkflowOpen(false);
              navigate({ view: "build", workflowId: saved.spec.id });
              setNotice(
                `${type.definition.label} draft created. Run its example cases before submitting it.`,
              );
            } catch (failure) {
              // Shown in the dialog, beside the field it concerns.
              setTypedRefusal(refusal(failure));
            }
          }) : undefined}
        onCreatePricing={rights.offersCertified ? () => void work("Creating draft", async () => {
          const existing = workflows.find((flow) => flow.spec.id === pricingWorkflowId);
          const blueprint = existing ? null : await api<PricingBlueprint>("/pricing-review/blueprint");
          const next = existing ?? { spec: emptyPricingWorkflow(blueprint!), revision: 0, saved_at: "" };
          openWorkflow(next);
          setDirty(false);
          setNewWorkflowOpen(false);
          navigate({ view: "build", workflowId: pricingWorkflowId });
        }) : undefined}
        onCreate={(next) =>
          void work("Creating draft", async () => {
            const saved = await api<Draft>(
              `/workflows/${next.id}`,
              "PUT",
              { spec: next, revision: 0 },
              decodeDraft,
            );
            openWorkflow(saved);
            newWorkflowCreated.current = true;
            navigate({ view: "build", workflowId: saved.spec.id });
            setNewWorkflowOpen(false);
            setNotice(
              "Draft created. Define workflow inputs or add steps in Builder.",
            );
          })
        }
      />
      {spec && (
        <WorkflowInputs
          key={spec.id}
          spec={spec}
          open={workflowInputsOpen}
          disabled={!!busy || !canAuthor}
          onOpenChange={setWorkflowInputsOpen}
          onPendingChange={setInputEditsPending}
          restoreFocus={() => workflowInputsTrigger.current?.focus()}
          onApply={(fields, example) => {
            edit((copy) => {
              copy.inputs = fields;
              copy.example_input = example;
              copy.schema_version = inputSchemaVersion(
                copy.schema_version,
                fields,
              );
            });
            setNotice(
              "Inputs applied to the draft. Save draft to keep these changes.",
            );
          }}
        />
      )}
      <Dialog
        open={identityOpen}
        onOpenChange={(open) => {
          if (!busy) {
            setIdentityOpen(open);
            if (!open) {
              setSwitchNote("");
              setAccessCode("");
              setShowAccessCode(false);
            }
          }
        }}
      >
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            identityTrigger.current?.focus();
          }}
        >
          <DialogHeader>
            <DialogTitle>Switch synthetic identity</DialogTitle>
            <DialogDescription>
              Use a temporary fixture access code printed by this local server.
              These identities simulate permissions; they are not enterprise
              sign-in.
            </DialogDescription>
          </DialogHeader>
          <form
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              if (accessCode.length < 16) {
                setError("Enter a current fixture access code.");
                accessRef.current?.focus();
                return;
              }
              void work("Switching identity", async () => {
                // The reload that ends every switch forgets what is held in memory, so a switch
                // does not begin while the person holds a request or rehearsal without its
                // answer, or unrun case edits. The check and the closing of the gate happen in
                // one turn, so nothing can be held between them.
                const held = heldBeforeSwitch(heldWork.holding());
                if (held) {
                  setError(held);
                  return;
                }
                // The switch begins: what was said about the previous one no longer applies.
                setSwitchNote("");
                // From this moment the page sends nothing but the switch itself, and when the
                // switch has ended, however it ended, the page reloads: what the person then
                // sees is whoever the server's session says is signed in. Nothing the previous
                // person started is still running, and nothing held in memory survives.
                pageGate.close();
                let failure: unknown = null;
                try {
                  await pageGate.exempt(() =>
                    ungatedRequest("/session/identity", "POST", { access_code: accessCode }),
                  );
                } catch (thrown) {
                  failure = thrown ?? "unknown";
                }
                // Refused, or not confirmed: the person is told so after the reload.
                window.history.replaceState(
                  null,
                  "",
                  addressAfterSwitch(window.location.href, switchOutcome(failure)),
                );
                window.location.reload();
              });
            }}
          >
            <Field label="Fixture access code" htmlFor="fixture-access-code">
              <div className="fixture-code">
                <Input
                  id="fixture-access-code"
                  ref={accessRef}
                  type={showAccessCode ? "text" : "password"}
                  value={accessCode}
                  autoComplete="off"
                  onChange={(event) => setAccessCode(event.target.value)}
                />
                <Button
                  type="button"
                  variant="outline"
                  aria-label={
                    showAccessCode ? "Hide access code" : "Show access code"
                  }
                  onClick={() => setShowAccessCode(!showAccessCode)}
                >
                  {showAccessCode ? <EyeOff size={16} /> : <Eye size={16} />}
                </Button>
              </div>
            </Field>
            {switchNote && (
              <p role="alert" className="review-error">
                {switchNote}
              </p>
            )}
            {error && (
              <p role="alert" className="review-error">
                {error}
              </p>
            )}
            <DialogFooter>
              <Button type="submit" disabled={!!busy}>
                Use fixture identity
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
      {qualifyImportOpen && draft && identity.permissions.includes("author_rule") && (
        <QualifyLogicImport
          api={api}
          draft={draft}
          canApprove={canApproveTool}
          trigger={qualifyImportTrigger.current}
          onClose={() => setQualifyImportOpen(false)}
          onSuccess={() => {
            setQualifyImportOpen(false);
            setNotice(
              "Pinned rule versions qualified. Publish the workflow in Builder.",
            );
          }}
        />
      )}
      {logicLaunch && logicLaunch.workflowId === (spec?.id ?? "") && (
        <CustomLogicDialog
          launch={{ ...logicLaunch, pin: logicLaunch.node?.logic }}
          api={api}
          key={JSON.stringify([identity.team, identity.subject, identity.permissions])}
          permissions={identity.permissions}
          canUse={canAuthor && (!!logicLaunch.node || !cannotAdd)}
          onClose={() => setLogicLaunch(null)}
          onUse={applyLogic}
        />
      )}
      {callLaunch && callLaunch.workflowId === spec?.id && (
        <WorkflowCallLibrary
          kind={callLaunch.kind}
          workflowId={callLaunch.workflowId}
          api={api}
          trigger={callLaunch.trigger}
          childDigest={callLaunch.node?.child?.release_digest}
          extensionPin={callLaunch.node?.extension}
          onClose={() => setCallLaunch(null)}
          onUse={applyCall}
        />
      )}
      {loading ? (
        <main className="loading-page">
          <Loader2 className="spin" />
          <h1>Opening your workspace</h1>
          <p>Loading the workflow catalog.</p>
        </main>
      ) : identity.fixture_sign_in && identity.subject === "anonymous" ? (
        <main className="loading-page">
          <h1>Sign in to Workflow Studio</h1>
          <p>Choose Switch fixture identity and enter the access code for your role.</p>
        </main>
      ) : hostedIdentity && !identity.permissions.includes("read") ? (
        <main className="loading-page">
          <h1>No Studio role assigned</h1>
          <p>Your administrator can assign a Workflow Studio app role.</p>
        </main>
      ) : !spec ? (
        <main className="loading-page">
          {workspaceReady ? <WorkflowIcon /> : <Unplug />}
          <h1>
            {workspaceReady ? "No workflows yet" : "Workspace unavailable"}
          </h1>
          {!workspaceReady ? (
            <>
              <p role="alert">{error}</p>
              <Button onClick={() => void load()}>
                <RefreshCw size={16} aria-hidden="true" /> Try again
              </Button>
            </>
          ) : (
            <p>
              {canAuthor
                ? "Create a workflow to start building in this workspace."
                : "Saved workflows will appear here when an author creates one."}
            </p>
          )}
        </main>
      ) : (
        <WorkspaceFrame
          view={view}
          onNavigate={navigateView}
          libraryOpen={libraryOpen}
          onToggleLibrary={() => setLibraryOpen((open) => !open)}
        >
          <div
            className={`feedback ${error ? "error" : notice && notice !== RUN_BLOCKED ? "success" : "quiet"}${error || notice ? "" : " sr-only"}`}
            role={error ? "alert" : "status"}
            aria-live="polite"
          >
            {error || notice === RUN_BLOCKED ? (
              <CircleHelp size={15} aria-hidden="true" />
            ) : notice ? (
              <CircleCheck size={15} aria-hidden="true" />
            ) : null}
            <span>{error || notice || busy}</span>
            {(error || notice) && (
              <button
                type="button"
                aria-label="Dismiss message"
                onClick={() => {
                  setError("");
                  setNotice("");
                }}
              >
                <X size={14} aria-hidden="true" />
              </button>
            )}
          </div>
          {certifiedOnly && (view === "build" || view === "contract") && (
            <p
              id="authoring-permission-note"
              className="section-description workspace-readonly"
            >
              Your role can build certified workflow types only. This workflow
              is read-only.
            </p>
          )}
          {!canAuthor && !certifiedOnly && (
            <p
              id="authoring-permission-note"
              className="section-description workspace-readonly"
            >
              Signed in as {identityLabel}. Authoring is read-only; current
              permissions are checked by the server.
            </p>
          )}
          {(view === "reviews" || visitedReviewIdentity === reviewIdentity) && (
            <div hidden={view !== "reviews" || route.invalid}>
              <ReviewInbox
                key={reviewIdentity}
                activeView={view === "reviews" && !route.invalid}
                reviewId={routeReviewId}
                onSelect={(reviewId) => navigate({ view: "reviews", reviewId })}
                api={api}
                subject={identity.subject}
                canReview={identity.permissions.includes("review")}
                busy={busy}
                work={work}
                openRun={openRunHistory}
              />
            </div>
          )}
          {route.invalid ? (
            <section className="run-empty" aria-label="Invalid workspace link">
              <div>
                <h2>Invalid workspace link</h2>
                <p>
                  Open a workflow, run or review from the workspace navigation.
                </p>
                <Button
                  variant="outline"
                  onClick={() =>
                    navigate({ view: "build", workflowId: spec.id })
                  }
                >
                  Return to Builder
                </Button>
              </div>
            </section>
          ) : view === "build" && workflowId && workflowId !== spec.id ? (
            <section className="run-empty" aria-label="Opening workflow">
              <div>
                {blockWorkflowSwitch ? (
                  <>
                    <h2>Your draft has unsaved changes</h2>
                    <p>
                      Return to your current draft, apply or discard input
                      edits, and save it before opening this workflow.
                    </p>
                  </>
                ) : unavailableWorkflow === workflowId ? (
                  <>
                    <h2>Workflow unavailable</h2>
                    <p role="alert">
                      This workflow could not be opened with the current
                      workspace and identity.
                    </p>
                  </>
                ) : (
                  <p role="status">Opening workflow…</p>
                )}
                {(blockWorkflowSwitch ||
                  unavailableWorkflow === workflowId) && (
                  <Button
                    variant="outline"
                    onClick={() =>
                      navigate({ view: "build", workflowId: spec.id })
                    }
                  >
                    Return to current draft
                  </Button>
                )}
              </div>
            </section>
          ) : view === "build" && typeUnavailable ? (
            <section className="run-empty" aria-labelledby="type-unavailable-title">
              <div>
                <h2 id="type-unavailable-title">Workflow type unavailable</h2>
                <p role="alert">
                  {pinned === "failed"
                    ? "The workflow types could not be read, so this workflow cannot be opened yet."
                    : "This workflow's type is not offered here, so it cannot be edited."}
                </p>
                <Button
                  variant="outline"
                  onClick={() => setTypeRetries((count) => count + 1)}
                >
                  Try again
                </Button>
              </div>
            </section>
          ) : view === "build" && typeUnread ? (
            <p role="status" className="run-empty">
              Opening the workflow type…
            </p>
          ) : view === "build" && typedType && (typedShown.builder || typedShown.request || typedShown.release) ? (
            // Each panel is shown by the right it needs; one does not take the place of another.
            <>
              {typedShown.builder && (
                <TypeBuilder
                  key={identity.subject + spec.id}
                  api={api}
                  type={typedType}
                  spec={spec}
                  editable
                  dirty={dirty}
                  busy={!!busy}
                  onChange={(next) => {
                    setDraft((previous) => previous && { ...previous, spec: next });
                    setDirty(true);
                    setRelease(null);
                  }}
                  onSave={() =>
                    void work("Saving", async () => {
                      await save();
                      setNotice("Draft saved in Studio.");
                    })
                  }
                />
              )}
              {typedShown.builder && draft && draft.revision > 0 && !dirty && (
                <TypeCases
                  key={spec.id + draft.revision}
                  api={api}
                  workflowId={spec.id}
                  revision={draft.revision}
                  type={typedType}
                  canAuthor={canAuthor}
                  canPublish={identity.permissions.includes("publish")}
                  onSubmit={submitTyped}
                  signIn={signIn}
                  held={heldWork.slot(reviewIdentity, casesSlot(spec.id))}
                />
              )}
              {typedShown.request && (
                <TypeRequester
                  key={identity.subject + spec.id}
                  api={api}
                  signIn={signIn}
                  workflowId={spec.id}
                  type={typedType}
                  canSubmit={canSubmit}
                  releaseChanges={pricingVersions.changes}
                  openRun={openRunHistory}
                  held={heldWork.slot(reviewIdentity, requestSlot(spec.id))}
                  covered={covered}
                />
              )}
              {typedShown.release &&
                (pricingVersions.panel ? (
                  <PricingRelease
                    api={api}
                    {...pricingVersions.panel}
                    canActivate={canActivate}
                    canManage={canManageReleases}
                    typed={typedRelease}
                  />
                ) : (
                  !typedShown.builder && (
                    <p className="section-description">
                      No {typedType.definition.noun} has been submitted for
                      activation.
                    </p>
                  )
                ))}
            </>
          ) : view === "build" && isPricing && canAuthor ? (
            <>
            <PricingCanvas
              key={identity.subject + spec.id}
              api={api}
              catalog={catalog}
              initial={spec}
              editable
              onChange={(next) => {
                setDraft((previous) => previous && ({ ...previous, spec: next }));
                setDirty(true);
                setRelease(null);
              }}
              onSave={async (next) => {
                const saved = await api<Draft>(`/workflows/${next.id}`, "PUT",
                  authoringWire({ spec: next, revision: draft?.revision ?? 0 }), decodeDraft);
                setDraft(saved);
                setWorkflows((previous) => [saved, ...previous.filter((f) => f.spec.id !== next.id)]);
                setDirty(false);
              }}
            />
            {draft && draft.revision > 0 && !dirty && (
              <PricingCases key={spec.id + draft.revision} api={api}
                workflowId={spec.id} revision={draft.revision} canAuthor={canAuthor}
                canPublish={identity.permissions.includes("publish")}
                onSubmit={async () => { await publish(); }} />
            )}
            {pricingVersions.panel && <PricingRelease api={api} {...pricingVersions.panel}
              canActivate={canActivate} canManage={canManageReleases} />}
            </>
          ) : view === "build" && isPricing && (canSubmit || canActivate || canManageReleases) ? (
            // Each part a person is permitted is shown; one does not take the place of another.
            <>
            {canSubmit && (
            <PricingRequester
              key={identity.subject}
              api={api}
              canSubmit={canSubmit}
              releaseChanges={pricingVersions.changes}
              openRun={openRunHistory}
            />
            )}
            {(canActivate || canManageReleases) && (pricingVersions.panel ?
              <PricingRelease api={api} {...pricingVersions.panel}
                canActivate={canActivate} canManage={canManageReleases} /> :
              <p className="section-description">No pricing review has been submitted for activation.</p>)}
            </>
          ) : view === "build" ? (
            <>
              <div
                className="builder-layout"
                data-library-open={libraryOpen}
                data-inspector-open={inspectorOpen}
              >
                <aside
                  id="step-library"
                  className="catalog-panel"
                  aria-labelledby="step-library-heading"
                  hidden={!libraryOpen}
                >
                  <div className="panel-heading">
                    <h2 id="step-library-heading">Step library</h2>
                  </div>
                  <div className="search-field">
                    <Search size={15} aria-hidden="true" />
                    <Input
                      ref={librarySearch}
                      aria-label="Search steps"
                      placeholder="Search steps"
                      value={search}
                      onChange={(event) => setSearch(event.target.value)}
                    />
                    {search && (
                      <button
                        type="button"
                        onClick={() => {
                          setSearch("");
                          librarySearch.current?.focus();
                        }}
                        aria-label="Clear step search"
                      >
                        <X size={14} aria-hidden="true" />
                      </button>
                    )}
                  </div>
                  <div className="provider-filter">
                    <Choice
                      label="Filter by provider"
                      value={activeProvider}
                      onChange={setProviderFilter}
                      items={catalogProviders.options}
                    />
                  </div>
                  {visibleCatalog.length > 0 && (
                    <>
                      <h3 className="section-label">
                        Operations <span>{visibleCatalog.length}</span>
                      </h3>
                      <div className="catalog-list">
                        {visibleCatalog.map(({ item, identity }) => {
                          const { operation } = item;
                          const category = operationCategory(
                            operation.connection,
                          );
                          return (
                            <div key={operation.id} className="catalog-item">
                              <button
                                type="button"
                                disabled={
                                  cannotAdd || item.status !== "approved"
                                }
                                onClick={() => add(operation)}
                              >
                                <span
                                  className="catalog-icon"
                                  data-category={category}
                                >
                                  <ProviderIcon
                                    connection={operation.connection}
                                    size={18}
                                  />
                                </span>
                                <span>
                                  <strong>{operation.label}</strong>
                                  <small>
                                    {identity.service} · {identity.mode}
                                  </small>
                                </span>
                                <Plus size={14} aria-hidden="true" />
                              </button>
                              {item.status === "draft" && canApproveTool && (
                                <Button
                                  size="sm"
                                  variant="outline"
                                  disabled={!!busy}
                                  onClick={() =>
                                    void work("Approving", async () => {
                                      await api(
                                        `/operations/${operation.id}/approve`,
                                        "POST",
                                        {},
                                      );
                                      setCatalog(
                                        await api<CatalogItem[]>("/catalog"),
                                      );
                                      setNotice(
                                        "Synthetic endpoint approved for this workspace.",
                                      );
                                    })
                                  }
                                >
                                  Approve fixture
                                </Button>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    </>
                  )}
                  {visibleFlowSteps.length > 0 && (
                    <>
                      <h3 className="section-label">Flow control</h3>
                      <div className="flow-step-list">
                        {visibleFlowSteps.map(({ kind, label }) => {
                          return (
                            <button
                              type="button"
                              key={kind}
                              className="utility-step"
                              disabled={cannotAdd}
                              onClick={(event) => {
                                if (kind === "logic")
                                  openLogic(event.currentTarget);
                                else if (
                                  kind === "subworkflow" ||
                                  kind === "extension"
                                )
                                  openCall(kind, event.currentTarget);
                                else add(undefined, kind);
                              }}
                            >
                              <span
                                className="catalog-icon"
                                data-category={kind}
                              >
                                <WorkflowGlyph kind={kind} />
                              </span>
                              <span>{label}</span>
                              <Plus size={14} aria-hidden="true" />
                            </button>
                          );
                        })}
                      </div>
                    </>
                  )}
                  {!visibleCatalog.length && !visibleFlowSteps.length && (
                    <p className="empty-copy" role="status">
                      {activeProvider === "all"
                        ? "No matching steps. Clear the search to see the catalog."
                        : "No matching steps. Clear the search or change the provider filter."}
                    </p>
                  )}
                  {spec.nodes.length >= 20 && (
                    <p className="section-description">
                      Remove a step to add another. This workflow has reached
                      the 20-step limit.
                    </p>
                  )}
                  <Button
                    variant="outline"
                    className="register-button"
                    size="sm"
                    ref={registerTrigger}
                    disabled={!!busy || !identity.permissions.includes("author")}
                    onClick={() => setRegisterOpen(true)}
                  >
                    <Plus size={15} aria-hidden="true" /> Register endpoint
                  </Button>
                </aside>
                <section
                  className="canvas-panel"
                  aria-label="Visual workflow editor"
                >
                  <div className="canvas-toolbar">
                    <div className="canvas-counts">
                      <strong>
                        {spec.nodes.length}{" "}
                        {spec.nodes.length === 1 ? "step" : "steps"}
                      </strong>
                      <span aria-hidden="true">·</span>
                      <span>
                        {spec.edges.length}{" "}
                        {spec.edges.length === 1 ? "connection" : "connections"}
                      </span>
                    </div>
                    <div className="canvas-actions">
                      <Button
                        ref={
                          view === "build" ? workflowInputsTrigger : undefined
                        }
                        variant="ghost"
                        size="sm"
                        disabled={!!busy || !canAuthor}
                        onClick={openInputs}
                      >
                        <Braces size={15} aria-hidden="true" />{" "}
                        {inputEditsPending
                          ? "Resume input edits"
                          : "Edit workflow inputs"}
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        aria-label="Undo last edit"
                        title="Undo last edit"
                        disabled={!undo.length || !!busy || !canAuthor}
                        onClick={() => {
                          const previous = undo.at(-1)!;
                          setDraft({ ...draft!, spec: previous });
                          setUndo(undo.slice(0, -1));
                          if (!previous.nodes.some((n) => n.id === selected))
                            markStepSelected(previous.nodes[0]?.id ?? "");
                          if (
                            selectedEdgeId &&
                            !previous.edges.some(
                              (edge) =>
                                executionConnectionId(edge) === selectedEdgeId,
                            )
                          )
                            setConnectionSelection(null);
                          setError("");
                          setDirty(true);
                          setRelease(null);
                          setIssues([]);
                        }}
                      >
                        <Undo2 size={15} />
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        disabled={!!busy || !canAuthor}
                        onClick={() => void work("Checking", check)}
                      >
                        <CheckCheck size={15} /> Check workflow
                      </Button>
                      <Button
                        type="button"
                        variant="ghost"
                        size="sm"
                        aria-label={
                          inspectorOpen
                            ? "Hide step inspector"
                            : "Show step inspector"
                        }
                        title={
                          inspectorOpen
                            ? "Hide step inspector"
                            : "Show step inspector"
                        }
                        aria-expanded={inspectorOpen}
                        aria-controls="step-inspector"
                        onClick={() => setInspectorOpen((open) => !open)}
                      >
                        <PanelRight size={16} aria-hidden="true" />
                      </Button>
                    </div>
                  </div>
                  <div className="flow-canvas">
                    <WorkflowCanvas
                      key={spec.id}
                      nodes={nodes}
                      edges={edges}
                      nodeTypes={nodeTypes}
                      onNodeClick={(_, n) => selectStep(n.id)}
                      editable={!busy && canAuthor}
                      onStepSelect={markStepSelected}
                      onPositionsCommit={commitPositions}
                      onConnect={connect}
                      onEdgeClick={(_, edge) => selectConnection(edge.id)}
                      onEdgesChange={(changes) => {
                        for (const change of changes) {
                          if (change.type !== "select") continue;
                          if (change.selected) selectConnection(change.id);
                          else {
                            setConnectionSelection((current) =>
                              current?.edge === change.id ? null : current,
                            );
                          }
                        }
                      }}
                      onEdgesDelete={(deleted) =>
                        edit((copy) => {
                          copy.edges = copy.edges.filter(
                            (e) =>
                              !deleted.some(
                                (d) => d.id === executionConnectionId(e),
                              ),
                          );
                        })
                      }
                      onNodesDelete={(deleted) => {
                        const ids = new Set(deleted.map((n) => n.id));
                        if (spec.nodes.every((node) => ids.has(node.id))) {
                          setError("Keep at least one step in the workflow.");
                          return;
                        }
                        edit((copy) => {
                          copy.nodes = copy.nodes.filter((n) => !ids.has(n.id));
                          copy.edges = copy.edges.filter(
                            (e) => !ids.has(e.source) && !ids.has(e.target),
                          );
                        });
                      }}
                    />
                  </div>
                </section>
                <aside
                  id="step-inspector"
                  className="inspector-panel"
                  aria-label="Step configuration"
                  hidden={!inspectorOpen}
                  tabIndex={-1}
                >
                  <div className="panel-heading">
                    <div>
                      <span className="inspector-label">
                        {selectedConnection
                          ? "Connection inspector"
                          : "Step inspector"}
                      </span>
                      <h2>
                        {selectedConnection
                          ? "Execution connection"
                          : step
                            ? step.label
                            : "Select a step"}
                      </h2>
                      {!selectedConnection && stepCategory && (
                        <div className="inspector-step-category">
                          {step?.kind === "operation" ? (
                            <ProviderIdentity
                              connection={op?.connection}
                              compact
                            />
                          ) : (
                            stepCategory.label
                          )}
                        </div>
                      )}
                    </div>
                  </div>
                  {spec.edges.length > 0 && (
                    <div className="inspector-edge-picker">
                      <Choice
                        label="Inspect execution connection"
                        placeholder="Inspect a connection"
                        value={selectedEdgeId ?? ""}
                        onChange={(id) =>
                          id === "back-to-step"
                            ? setConnectionSelection(null)
                            : selectConnection(id)
                        }
                        items={[
                          ...(selectedConnection
                            ? [
                                {
                                  value: "back-to-step",
                                  label: "Back to step configuration",
                                },
                              ]
                            : []),
                          ...spec.edges.map((edge) => ({
                            value: executionConnectionId(edge),
                            label: `${stepsById.get(edge.source)?.label ?? edge.source} → ${stepsById.get(edge.target)?.label ?? edge.target} · ${executionExitLabels[edge.port]}`,
                          })),
                        ]}
                      />
                    </div>
                  )}
                  {selectedConnection ? (
                    <ConnectionDetails
                      edge={selectedConnection}
                      source={connectionSource}
                      destination={connectionDestination}
                      sourceConnection={
                        connectionSource?.operation
                          ? operations[connectionSource.operation]?.connection
                          : undefined
                      }
                      destinationConnection={
                        connectionDestination?.operation
                          ? operations[connectionDestination.operation]
                              ?.connection
                          : undefined
                      }
                    />
                  ) : step ? (
                    <Tabs defaultValue="configure" key={selected}>
                      <TabsList
                        className="inspector-tabs"
                        aria-label="Step inspector views"
                      >
                        <TabsTrigger value="configure">
                          <SlidersHorizontal size={14} aria-hidden="true" />
                          Configure
                        </TabsTrigger>
                        <TabsTrigger value="contract">
                          <FileJson size={14} aria-hidden="true" />
                          Contract
                        </TabsTrigger>
                      </TabsList>
                      <TabsContent value="configure">
                        <fieldset
                          className="inspector-body min-w-0 border-0"
                          aria-label="Step configuration fields"
                          aria-describedby={
                            canAuthor ? undefined : "authoring-permission-note"
                          }
                          disabled={!canAuthor}
                        >
                          <div className="inspector-identity">
                            <Field label="Step name" htmlFor="step-name">
                              <Input
                                id="step-name"
                                value={step.label}
                                onChange={(e) =>
                                  updateNode({ label: e.target.value })
                                }
                              />
                            </Field>
                            <div className="meta-row">
                              <span>Step ID</span>
                              <code>{step.id}</code>
                            </div>
                            {op && (
                              <p className="operation-description">
                                {op.description}
                              </p>
                            )}
                          </div>
                          {step.kind === "review" && step.review && (
                            <div className="inspector-section inspector-policy">
                              <h3 className="inspector-section-title">
                                <WorkflowGlyph kind="review" size={16} /> Review
                                policy
                              </h3>
                              <p className="section-description">
                                One independent reviewer. Approval continues to
                                the exact saved result; rejection ends the run.
                              </p>
                              <Field
                                label="Review expiry (seconds)"
                                htmlFor="review-expiry"
                              >
                                <Input
                                  id="review-expiry"
                                  type="number"
                                  min={60}
                                  max={86400}
                                  value={step.review.expires_after_seconds}
                                  onChange={(event) =>
                                    updateNode({
                                      review: {
                                        ...step.review!,
                                        expires_after_seconds: Number(
                                          event.target.value,
                                        ),
                                      },
                                    })
                                  }
                                />
                              </Field>
                              <Field
                                label="Evidence age limit (seconds)"
                                htmlFor="review-evidence-age"
                              >
                                <Input
                                  id="review-evidence-age"
                                  type="number"
                                  min={60}
                                  max={86400}
                                  value={step.review.evidence_max_age_seconds}
                                  onChange={(event) =>
                                    updateNode({
                                      review: {
                                        ...step.review!,
                                        evidence_max_age_seconds: Number(
                                          event.target.value,
                                        ),
                                      },
                                    })
                                  }
                                />
                              </Field>
                            </div>
                          )}
                          {stepLogic && (
                            <div className="inspector-section">
                              <h3 className="inspector-section-title">
                                <WorkflowGlyph kind="logic" size={16} /> Pinned
                                rule
                              </h3>
                              <p>
                                {stepLogic.definition.label} · Version{" "}
                                {stepLogic.version}
                              </p>
                              <p className="section-description">
                                {stepLogic.definition.evaluator}
                              </p>
                              <Button
                                ref={logicInspectorTrigger}
                                variant="outline"
                                size="sm"
                                disabled={!!busy}
                                onClick={(event) =>
                                  openLogic(event.currentTarget, step)
                                }
                              >
                                Compare rule versions
                              </Button>
                            </div>
                          )}
                          {(stepChild || stepExtension) && (
                            <div className="inspector-section">
                              <h3 className="inspector-section-title">
                                <WorkflowGlyph
                                  kind={stepChild ? "subworkflow" : "extension"}
                                  size={16}
                                />{" "}
                                Pinned call
                              </h3>
                              <p>
                                {stepChild?.material.spec.name ??
                                  stepExtension?.label}{" "}
                                · Version{" "}
                                {stepChild?.version ?? stepExtension?.version}
                              </p>
                              <p className="section-description">
                                {stepChild
                                  ? "Runs independently with its published release."
                                  : stepExtension?.effect === "write"
                                    ? "Writes to the isolated synthetic ledger."
                                    : "Pure local calculation."}
                              </p>
                              <Button
                                ref={callInspectorTrigger}
                                variant="outline"
                                size="sm"
                                disabled={!!busy}
                                onClick={(event) =>
                                  openCall(
                                    stepChild ? "subworkflow" : "extension",
                                    event.currentTarget,
                                    step,
                                  )
                                }
                              >
                                Change pinned call
                              </Button>
                            </div>
                          )}
                          {step.kind === "condition" && (
                            <div className="inspector-section">
                              <h3 className="inspector-section-title">
                                <WorkflowGlyph kind="condition" size={16} />{" "}
                                Condition
                              </h3>
                              <Field label="Equals">
                                <Input
                                  aria-label="Condition equals"
                                  value={String(step.equals ?? "")}
                                  onChange={(e) =>
                                    updateNode({ equals: e.target.value })
                                  }
                                />
                              </Field>
                            </div>
                          )}
                          <div className="inspector-section">
                            <h3 className="inspector-section-title">
                              <Network size={16} aria-hidden="true" /> Input
                              mapping
                            </h3>
                            <p className="section-description">
                              Choose where each field comes from.
                            </p>
                            {step.kind === "review" && step.review && (
                              <Button
                                variant="outline"
                                size="sm"
                                disabled={!!busy || !canAuthor}
                                onClick={() => {
                                  const target = spec.nodes.find(
                                    (n) => n.kind === "publish",
                                  );
                                  if (target)
                                    updateNode({
                                      bindings: structuredClone(
                                        target.bindings,
                                      ),
                                    });
                                }}
                              >
                                <Copy size={15} aria-hidden="true" /> Copy saved
                                result fields
                              </Button>
                            )}
                            {(
                              (
                                op?.inputs ??
                                stepLogic?.definition.inputs ??
                                callInputs
                              )?.map((f) => f.name) ||
                              (step.kind === "condition"
                                ? ["value"]
                                : Object.keys(step.bindings))
                            ).map((field, fieldIndex) => (
                              <Field
                                key={
                                  ["publish", "review"].includes(step.kind)
                                    ? fieldIndex
                                    : field
                                }
                                label={
                                  ["publish", "review"].includes(step.kind)
                                    ? "Result field"
                                    : field
                                }
                              >
                                {["publish", "review"].includes(step.kind) && (
                                  <div className="result-mapping-name">
                                    <Input
                                      aria-label={`Result field name ${field}`}
                                      value={field}
                                      maxLength={64}
                                      onChange={(event) => {
                                        const name = event.target.value;
                                        if (
                                          name !== field &&
                                          name in step.bindings
                                        ) {
                                          setError(
                                            "Result field names must be unique.",
                                          );
                                          return;
                                        }
                                        updateNode({
                                          bindings: Object.fromEntries(
                                            Object.entries(step.bindings).map(
                                              ([key, value]) => [
                                                key === field ? name : key,
                                                value,
                                              ],
                                            ),
                                          ),
                                        });
                                      }}
                                    />
                                    <Button
                                      variant="ghost"
                                      size="sm"
                                      aria-label={`Remove result field ${field}`}
                                      disabled={!!busy}
                                      onClick={() =>
                                        updateNode({
                                          bindings: Object.fromEntries(
                                            Object.entries(
                                              step.bindings,
                                            ).filter(([key]) => key !== field),
                                          ),
                                        })
                                      }
                                    >
                                      <X size={14} />
                                    </Button>
                                  </div>
                                )}
                                <Choice
                                  label={`Map ${field}`}
                                  value={
                                    step.bindings[field]
                                      ? [
                                          step.bindings[field].source,
                                          step.bindings[field].field,
                                          ...(step.bindings[field].path || []),
                                        ].join("|")
                                      : ""
                                  }
                                  items={sourceOptions}
                                  onChange={(value) => bind(field, value)}
                                />
                              </Field>
                            ))}
                            {["publish", "review"].includes(step.kind) && (
                              <Button
                                variant="outline"
                                size="sm"
                                disabled={
                                  !!busy ||
                                  Object.keys(step.bindings).length >= 12
                                }
                                onClick={() => {
                                  let suffix =
                                    Object.keys(step.bindings).length + 1;
                                  while (`field_${suffix}` in step.bindings)
                                    suffix++;
                                  updateNode({
                                    bindings: {
                                      ...step.bindings,
                                      [`field_${suffix}`]: {
                                        source: "input",
                                        field: spec.inputs[0]?.name || "value",
                                      },
                                    },
                                  });
                                }}
                              >
                                <Plus size={14} /> Add result field
                              </Button>
                            )}
                          </div>
                          {issues
                            .filter((i) => i.node_id === selected)
                            .map((i, index) => (
                              <div className="inline-error" key={index}>
                                <CircleHelp size={14} />
                                <p>
                                  {i.field && <strong>{i.field}: </strong>}
                                  {i.message}
                                </p>
                              </div>
                            ))}
                          <div className="guardrail-note">
                            <ShieldCheck size={16} />
                            <div>
                              <strong>Checked again at execution</strong>
                              <p>
                                {op?.connection === "scripted-model"
                                  ? "Draft output can be saved as an annotation. It cannot change source facts or make authorization decisions."
                                  : "Only approved operations and declared fields can run. Data stays within this synthetic workspace."}
                              </p>
                            </div>
                          </div>
                          <div className="inspector-section inspector-connections">
                            <h3 className="inspector-section-title">
                              <Network size={16} aria-hidden="true" />{" "}
                              Connections
                            </h3>
                            <p className="section-description">
                              Connect steps without dragging.
                            </p>
                            <div className="connection-fields">
                              <Field label="From">
                                <Choice
                                  label="Connection from"
                                  value={connectionFrom}
                                  onChange={(value) => {
                                    setConnectionFrom(value);
                                    setConnectionPort(
                                      spec.nodes.find((n) => n.id === value)
                                        ?.kind === "condition"
                                        ? "yes"
                                        : spec.nodes.find((n) => n.id === value)
                                              ?.kind === "review"
                                          ? "approved"
                                          : "next",
                                    );
                                  }}
                                  items={spec.nodes
                                    .filter((n) => n.kind !== "publish")
                                    .map((n) => ({
                                      value: n.id,
                                      label: n.label,
                                    }))}
                                />
                              </Field>
                              <Field label="Exit">
                                <Choice
                                  label="Connection exit"
                                  value={connectionPort}
                                  onChange={setConnectionPort}
                                  items={
                                    spec.nodes.find(
                                      (n) => n.id === connectionFrom,
                                    )?.kind === "condition"
                                      ? [
                                          { value: "yes", label: "Yes" },
                                          { value: "no", label: "No" },
                                        ]
                                      : spec.nodes.find(
                                            (n) => n.id === connectionFrom,
                                          )?.kind === "review"
                                        ? [
                                            {
                                              value: "approved",
                                              label:
                                                "Approved (rejection ends run)",
                                            },
                                          ]
                                        : [{ value: "next", label: "Next" }]
                                  }
                                />
                              </Field>
                              <Field label="To">
                                <Choice
                                  label="Connection to"
                                  value={connectionTo}
                                  onChange={setConnectionTo}
                                  items={spec.nodes
                                    .filter((n) => n.id !== connectionFrom)
                                    .map((n) => ({
                                      value: n.id,
                                      label: n.label,
                                    }))}
                                />
                              </Field>
                              <Button
                                variant="outline"
                                size="sm"
                                disabled={
                                  !connectionFrom || !connectionTo || !!busy
                                }
                                onClick={() =>
                                  connect({
                                    source: connectionFrom,
                                    target: connectionTo,
                                    sourceHandle: connectionPort,
                                    targetHandle: null,
                                  })
                                }
                              >
                                <Network size={14} aria-hidden="true" /> Connect
                                steps
                              </Button>
                            </div>
                            <ul className="connection-list">
                              {spec.edges
                                .filter(
                                  (e) =>
                                    e.source === selected ||
                                    e.target === selected,
                                )
                                .map((e) => (
                                  <li
                                    className="edge-row"
                                    key={executionConnectionId(e)}
                                  >
                                    <span title={`${e.source} → ${e.target}`}>
                                      {stepsById.get(e.source)?.label ??
                                        e.source}{" "}
                                      →{" "}
                                      {stepsById.get(e.target)?.label ??
                                        e.target}{" "}
                                      · {executionExitLabels[e.port]}
                                    </span>
                                    <button
                                      type="button"
                                      aria-label={`Remove connection ${e.source} to ${e.target}, ${executionExitLabels[e.port]} exit`}
                                      onClick={() =>
                                        edit((copy) => {
                                          copy.edges = copy.edges.filter(
                                            (x) =>
                                              x !== e &&
                                              !(
                                                x.source === e.source &&
                                                x.target === e.target &&
                                                x.port === e.port
                                              ),
                                          );
                                        })
                                      }
                                    >
                                      <X size={13} />
                                    </button>
                                  </li>
                                ))}
                            </ul>
                          </div>
                          <Button
                            variant="ghost"
                            size="sm"
                            className="delete-step"
                            disabled={spec.nodes.length < 2 || !!busy}
                            onClick={() => {
                              edit((copy) => {
                                copy.nodes = copy.nodes.filter(
                                  (n) => n.id !== selected,
                                );
                                copy.edges = copy.edges.filter(
                                  (e) =>
                                    e.source !== selected &&
                                    e.target !== selected,
                                );
                              });
                              markStepSelected(
                                spec.nodes.find((n) => n.id !== selected)?.id ||
                                  "",
                              );
                            }}
                          >
                            <Trash2 size={14} /> Remove step
                          </Button>
                        </fieldset>
                      </TabsContent>
                      <TabsContent value="contract">
                        <div className="inspector-body">
                          <p className="section-description">
                            {op
                              ? "Declared request and response shapes. No source endpoint is contacted."
                              : "This step uses mapped values from preceding steps."}
                          </p>
                          {op ? (
                            <>
                              <p className="section-label">REQUEST</p>
                              <pre
                                className="code-block"
                                tabIndex={0}
                                aria-label="Operation request schema"
                              >
                                {pretty(
                                  catalog.find((c) => c.operation.id === op.id)
                                    ?.request_schema,
                                )}
                              </pre>
                              <p className="section-label">RESPONSE</p>
                              <pre
                                className="code-block"
                                tabIndex={0}
                                aria-label="Operation response schema"
                              >
                                {pretty(
                                  catalog.find((c) => c.operation.id === op.id)
                                    ?.response_schema,
                                )}
                              </pre>
                              <p className="section-label">EXAMPLE RESPONSE</p>
                              <pre
                                className="code-block"
                                tabIndex={0}
                                aria-label="Example response JSON"
                              >
                                {pretty(op.fixture_response)}
                              </pre>
                            </>
                          ) : stepChild || stepExtension ? (
                            <div className="logic-subgroup">
                              <h3>
                                {stepChild?.material.spec.name ??
                                  stepExtension?.label}{" "}
                                · Version{" "}
                                {stepChild?.version ?? stepExtension?.version}
                              </h3>
                              <dl className="logic-value-list">
                                <div>
                                  <dt>Digest</dt>
                                  <dd>
                                    <code>
                                      {step.child?.release_digest ??
                                        step.extension?.digest}
                                    </code>
                                  </dd>
                                </div>
                                <div>
                                  <dt>Inputs</dt>
                                  <dd>
                                    {callInputs
                                      ?.map((field) => field.name)
                                      .join(", ") || "None"}
                                  </dd>
                                </div>
                                {stepChild && (
                                  <div>
                                    <dt>Release</dt>
                                    <dd>
                                      <code>{stepChild.id}</code>
                                    </dd>
                                  </div>
                                )}
                                {stepExtension && (
                                  <>
                                    <div>
                                      <dt>Outputs</dt>
                                      <dd>
                                        {stepExtension.outputs
                                          .map((field) => field.name)
                                          .join(", ") || "None"}
                                      </dd>
                                    </div>
                                    <div>
                                      <dt>Effect</dt>
                                      <dd>{stepExtension.effect}</dd>
                                    </div>
                                    <div>
                                      <dt>Permissions</dt>
                                      <dd>
                                        {stepExtension.permissions.join(", ") ||
                                          "None"}
                                      </dd>
                                    </div>
                                  </>
                                )}
                              </dl>
                            </div>
                          ) : stepLogic ? (
                            <div className="logic-subgroup">
                              <h3>
                                {stepLogic.definition.label} · Version{" "}
                                {stepLogic.version}
                              </h3>
                              <dl className="logic-value-list">
                                <div>
                                  <dt>Digest</dt>
                                  <dd>
                                    <code>{stepLogic.digest}</code>
                                  </dd>
                                </div>
                                <div>
                                  <dt>Evaluator</dt>
                                  <dd>{stepLogic.definition.evaluator}</dd>
                                </div>
                                <div>
                                  <dt>Inputs</dt>
                                  <dd>
                                    {stepLogic.definition.inputs
                                      .map((field) => field.name)
                                      .join(", ")}
                                  </dd>
                                </div>
                                <div>
                                  <dt>Outputs</dt>
                                  <dd>
                                    {stepLogic.definition.output_fields
                                      .map((field) => field.name)
                                      .join(", ")}
                                  </dd>
                                </div>
                              </dl>
                              <Button
                                variant="outline"
                                size="sm"
                                onClick={(event) =>
                                  openLogic(event.currentTarget, step)
                                }
                              >
                                Inspect rule versions
                              </Button>
                            </div>
                          ) : (
                            <pre
                              className="code-block"
                              tabIndex={0}
                              aria-label="Step bindings JSON"
                            >
                              {pretty(step.bindings)}
                            </pre>
                          )}
                        </div>
                      </TabsContent>
                    </Tabs>
                  ) : (
                    <p className="empty-copy">
                      Choose a node on the canvas to configure its inputs.
                    </p>
                  )}
                </aside>
              </div>
              <section className="run-area" aria-labelledby="run-panel-toggle">
                <div className="run-dock">
                  <Button
                    id="run-panel-toggle"
                    type="button"
                    variant="ghost"
                    aria-expanded={runOpen}
                    aria-controls="run-panel-content"
                    onClick={() => setRunOpen((open) => !open)}
                  >
                    <Play size={14} aria-hidden="true" />
                    Test run
                    {runOpen ? (
                      <ChevronDown size={15} aria-hidden="true" />
                    ) : (
                      <ChevronRight size={15} aria-hidden="true" />
                    )}
                  </Button>
                  {!runOpen && run && (
                    <span className={`run-dock-status ${run.status}`}>
                      {runStates[run.status].label}
                    </span>
                  )}
                </div>
                <div id="run-panel-content" hidden={!runOpen}>
                  <div className="run-setup">
                    <div className="run-setup-intro">
                      <h2 id="test-run-inputs">Run inputs</h2>
                      <p id="test-run-inputs-note">
                        {spec.schema_version === 4
                          ? "Choose an example or enter synthetic values for this run."
                          : "Choose an example or edit the JSON to test the workflow with synthetic inputs."}
                      </p>
                    </div>
                    <div className="run-inputs">
                      {spec.id === "service-brief" &&
                      spec.inputs.length === 1 &&
                      spec.inputs[0].name === "case_id" &&
                      spec.inputs[0].type === "string" &&
                      !spec.inputs[0].format &&
                      !spec.inputs[0].enum?.length ? (
                        <Choice
                          label="Demo scenario"
                          value={scenario}
                          onChange={(value) => {
                            setScenario(value);
                            setRunInput(pretty({ case_id: value }));
                          }}
                          items={[
                            {
                              value: "CASE-1042",
                              label: "Urgent case · AI draft",
                            },
                            {
                              value: "CASE-1043",
                              label: "Routine case · direct result",
                            },
                            {
                              value: "CASE-STALE",
                              label: "Stale case · safely blocked",
                            },
                          ]}
                        />
                      ) : null}
                      <Button
                        variant="outline"
                        disabled={!!busy}
                        onClick={() =>
                          setRunInput(formatAuthoringJson(spec.example_input))
                        }
                      >
                        <FileJson size={16} aria-hidden="true" /> Use example
                        inputs
                      </Button>
                      {spec.schema_version === 4 && (
                        <Button
                          variant="ghost"
                          size="sm"
                          type="button"
                          onClick={() =>
                            setTypedRunInputs((current) => !current)
                          }
                        >
                          {typedRunInputs ? "Edit JSON" : "Edit input fields"}
                        </Button>
                      )}
                      {spec.schema_version === 4 && typedRunInputs ? (
                        <fieldset
                          className="logic-run-fields"
                          disabled={!!busy}
                          aria-label="Synthetic run input values"
                        >
                          <LogicValues
                            fields={spec.inputs}
                            values={readRunInput(runInput)}
                            onChange={(values) =>
                              setRunInput(formatAuthoringJson(values))
                            }
                          />
                        </fieldset>
                      ) : (
                        <Textarea
                          aria-labelledby="test-run-inputs"
                          aria-describedby="test-run-inputs-note"
                          className="resize-none run-json"
                          value={runInput}
                          onChange={(e) => {
                            setRunInput(e.target.value);
                          }}
                          rows={3}
                        />
                      )}
                    </div>
                    <div className="run-setup-actions">
                      <Button
                        variant="outline"
                        disabled={!!busy || !canSubmit || inputEditsPending}
                        onClick={() =>
                          void work("Submitting", () => execute(true))
                        }
                      >
                        <Clock3 size={16} aria-hidden="true" /> Queue durable
                        run
                      </Button>
                    </div>
                  </div>
                  {issues.length > 0 && (
                    <div className="validation-summary">
                      <strong>
                        {issues.length} workflow issue
                        {issues.length === 1 ? "" : "s"}
                      </strong>
                      {issues.map(({ node_id, message }, index) =>
                        node_id ? (
                          <button
                            type="button"
                            key={index}
                            onClick={() => {
                              selectStep(node_id);
                              requestAnimationFrame(() =>
                                document
                                  .getElementById("step-inspector")
                                  ?.focus(),
                              );
                            }}
                          >
                            <code>{node_id}</code> {message}
                          </button>
                        ) : (
                          <p key={index}>{message}</p>
                        ),
                      )}
                    </div>
                  )}
                  {run ? (
                    <RunInspector
                      run={run}
                      api={api}
                      onRunOpen={openRunHistory}
                      refresh={() =>
                        void work("Refreshing run", async () => {
                          setRun(await api<Run>(`/runs/${run.id}`));
                        })
                      }
                      receipt={receipt}
                      busy={busy}
                      inspect={(id) =>
                        void work("Inspecting", () => inspect(run.id, id))
                      }
                    />
                  ) : (
                    <div className="run-empty">
                      <span className="run-empty-icon">
                        <FileText size={24} />
                      </span>
                      <div>
                        <strong>Your first run starts here</strong>
                        <p>
                          Publish and run the workflow. Its saved result, path,
                          and evidence will appear here.
                        </p>
                      </div>
                    </div>
                  )}
                </div>
              </section>
            </>
          ) : view === "history" ? (
            <section className="history-page" aria-labelledby="history-heading">
              <div className="page-section-heading">
                <div>
                  <h1 id="history-heading" ref={historyHeading} tabIndex={-1}>
                    Run history
                  </h1>
                  <p>
                    Inspect a prior run without querying its sources again. Up
                    to 100 recent runs.
                  </p>
                </div>
                <Button
                  variant="outline"
                  disabled={!!busy}
                  onClick={() =>
                    void work("Refreshing", async () =>
                      setHistory(await api<Run[]>("/runs")),
                    )
                  }
                >
                  <RefreshCw size={15} aria-hidden="true" /> Refresh
                </Button>
              </div>
              {history.length ? (
                <div className="history-list">
                  {history.map((item) => {
                    const current = (routeRunId || run?.id) === item.id;
                    const { label, icon: StatusIcon } = runStates[item.status];
                    return (
                      <button
                        type="button"
                        className={`history-row${current ? " selected" : ""}`}
                        key={item.id}
                        disabled={!!busy}
                        aria-current={current ? "true" : undefined}
                        onClick={() =>
                          navigate({ view: "history", runId: item.id })
                        }
                      >
                        <span className={`history-status ${item.status}`}>
                          <StatusIcon size={17} aria-hidden="true" />
                        </span>
                        <span className="history-entry">
                          <strong className="history-entry-title">
                            {item.workflow_name}
                          </strong>
                          <code>{item.id}</code>
                        </span>
                        <Badge variant="outline">v{item.version}</Badge>
                        <span className="status-word">{label}</span>
                        <time dateTime={item.created_at}>
                          {utc(item.created_at)}
                        </time>
                        <ChevronRight size={16} aria-hidden="true" />
                      </button>
                    );
                  })}
                </div>
              ) : (
                <div className="run-empty">
                  <History />
                  <div>
                    <strong>No runs yet</strong>
                    <p>Open the builder and publish your first workflow.</p>
                  </div>
                </div>
              )}
              {run && run.id === routeRunId && pricingHistoryRelease === run.release_id && (
                <PricingRunDetails api={api} run={run} />
              )}
              {run && run.id === routeRunId &&
                historyKind(run, pricingHistoryChecked, pricingHistoryRelease) === "other" && (
                // Shown only once the run's frozen workflow is read and is of a certified type.
                <PricingRunDetails
                  api={api}
                  run={run}
                  typed={{ catalog: typeCatalog, need: setHistoryType }}
                />
              )}
              {routeRunId && unavailableRun === routeRunId ? (
                <p role="alert" className="run-empty">
                  This run could not be opened with the current workspace and
                  identity.
                </p>
              ) : routeRunId && run?.id !== routeRunId ? (
                <p role="status" className="run-empty">
                  Opening run…
                </p>
              ) : (
                run && (
                  <RunInspector
                    run={run}
                    api={api}
                    onRunOpen={openRunHistory}
                    selectedStep={routedStep}
                    stepUnavailable={!!routeStepId && !routedStep}
                    receiptUnavailable={
                      !!routedReceiptId &&
                      routedReceiptId === unavailableReceipt
                    }
                    onStepSelect={(stepId) =>
                      navigate({ view: "history", runId: run.id, stepId })
                    }
                    onReviewOpen={(reviewId) =>
                      navigate({ view: "reviews", reviewId })
                    }
                    refresh={() =>
                      void work("Refreshing run", async () => {
                        setRun(await api<Run>(`/runs/${run.id}`));
                      })
                    }
                    receipt={
                      (routeStepId ?? "") === receiptStepSelection
                        ? receipt
                        : null
                    }
                    busy={busy}
                    inspect={(id) =>
                      void work("Inspecting", () => inspect(run.id, id))
                    }
                  />
                )
              )}
            </section>
          ) : null}
          <section
            className="contract-page"
            hidden={view !== "contract"}
            aria-labelledby="contract-heading"
          >
            <div className="page-section-heading">
              <div>
                <h2 id="contract-heading">API &amp; SDK</h2>
                <p>
                  The editor and SDK use the same workflow definition.{" "}
                  {hostedIdentity
                    ? "The exported project runs against a Studio on the same machine, not this hosted Studio."
                    : "Run the exported project against your local Studio."}
                </p>
              </div>
            </div>
            <IntegrationWorkbench
              active={view === "contract"}
              api={api}
              work={work}
              workflowId={spec.id}
              currentRelease={release}
              busy={busy}
              canSubmit={canSubmit}
              hosted={hostedIdentity}
              openRun={openRunHistory}
            />
            <ApiReference active={view === "contract"} />
            <div className="contract-grid">
              <div className="contract-column">
                <section
                  className="contract-card"
                  aria-labelledby="workflow-settings-heading"
                >
                  <h3
                    id="workflow-settings-heading"
                    className="contract-card-heading"
                  >
                    <WorkflowIcon size={18} aria-hidden="true" /> Workflow
                    settings
                  </h3>
                  <Field label="Workflow name" htmlFor="workflow-name">
                    <Input
                      id="workflow-name"
                      readOnly={!canAuthor}
                      value={spec.name}
                      onChange={(e) =>
                        edit((copy) => {
                          copy.name = e.target.value;
                        })
                      }
                    />
                  </Field>
                  <Field
                    label="Saved workflows"
                    hint="Apply or discard input edits and save the draft before switching workflows."
                  >
                    <Choice
                      label="Saved workflows"
                      disabled={blockWorkflowSwitch || !!busy}
                      value={
                        workflows.some((w) => w.spec.id === spec.id)
                          ? spec.id
                          : ""
                      }
                      items={workflows.map((w) => ({
                        value: w.spec.id,
                        label: w.spec.name,
                      }))}
                      onChange={(id) => {
                        if (blockWorkflowSwitch) {
                          setError(
                            "Apply or discard input edits and save the draft before switching workflows.",
                          );
                          return;
                        }
                        const target = workflows.find((w) => w.spec.id === id)!;
                        openWorkflow(target);
                      }}
                    />
                  </Field>
                </section>
                <section
                  className="contract-card"
                  aria-labelledby="workflow-inputs-heading"
                >
                  <h3
                    id="workflow-inputs-heading"
                    className="contract-card-heading"
                  >
                    <Braces size={18} aria-hidden="true" /> Workflow inputs
                  </h3>
                  <p className="section-description">
                    {spec.inputs.length
                      ? `${spec.inputs.length} ${spec.inputs.length === 1 ? "field" : "fields"} declared for this workflow.`
                      : "This workflow accepts no inputs."}
                  </p>
                  {canAuthor && (
                    <div className="contract-actions">
                      <Button
                        ref={
                          view === "contract"
                            ? workflowInputsTrigger
                            : undefined
                        }
                        variant="outline"
                        size="sm"
                        disabled={!!busy}
                        onClick={openInputs}
                      >
                        <Braces size={15} aria-hidden="true" />{" "}
                        {inputEditsPending
                          ? "Resume input edits"
                          : "Edit workflow inputs"}
                      </Button>
                    </div>
                  )}
                  <pre
                    className="code-block"
                    tabIndex={0}
                    aria-label="Workflow inputs JSON"
                  >
                    {formatAuthoringJson(spec.example_input)}
                  </pre>
                </section>
                {view === "contract" && (
                  <SdkExamples
                    api={api}
                    draft={draft!}
                    dirty={dirty}
                    currentRelease={release}
                  />
                )}
              </div>
              <div className="contract-column">
                <section
                  className="contract-card"
                  aria-labelledby="workflow-definition-heading"
                >
                  <h3
                    id="workflow-definition-heading"
                    className="contract-card-heading"
                  >
                    <Layers size={18} aria-hidden="true" /> Workflow definition
                  </h3>
                  <p className="section-description">{spec.description}</p>
                  <p className="section-description">
                    Download this draft, edit it in code, and validate it
                    through{" "}
                    <code>
                      {spec.schema_version === 4
                        ? "POST /api/logic/validate"
                        : "POST /api/validate"}
                    </code>
                    .
                  </p>
                  <div className="contract-actions">
                    {identity.permissions.includes("author_rule") &&
                      Object.keys(spec.logic_definitions ?? {}).length > 0 && (
                        <Button
                          ref={qualifyImportTrigger}
                          variant="outline"
                          disabled={!!busy || dirty}
                          onClick={() => setQualifyImportOpen(true)}
                        >
                          Qualify pinned rules
                        </Button>
                      )}
                    <Button
                      variant="outline"
                      onClick={() => {
                        const a = document.createElement("a");
                        a.href = URL.createObjectURL(
                          new Blob([formatAuthoringJson(spec)], {
                            type: "application/json",
                          }),
                        );
                        a.download = `${spec.id}.json`;
                        a.click();
                        URL.revokeObjectURL(a.href);
                      }}
                    >
                      <Download size={15} aria-hidden="true" /> Export workflow
                      JSON
                    </Button>
                    <Button
                      variant="outline"
                      ref={importTrigger}
                      disabled={!!busy || blockWorkflowSwitch || !rights.canImport}
                      onClick={() => {
                        setImportOpen(true);
                        setImportPreview(null);
                        setError("");
                      }}
                    >
                      <Upload size={15} aria-hidden="true" /> Import workflow
                    </Button>
                    <Button
                      variant="outline"
                      disabled={!!busy || dirty}
                      onClick={() =>
                        void work("Exporting", async () => {
                          const bundle = await api<WorkflowBundle>(
                            `/workflows/${spec.id}/bundle`,
                            "GET",
                            undefined,
                            decodeDraft,
                          );
                          const a = document.createElement("a");
                          a.href = URL.createObjectURL(
                            new Blob([authoringWire(bundle)], {
                              type: "application/json",
                            }),
                          );
                          a.download = `${spec.id}.bundle.json`;
                          a.click();
                          URL.revokeObjectURL(a.href);
                          setNotice(
                            "Bundle exported with operation fixtures and saved tests.",
                          );
                        })
                      }
                    >
                      <Download size={15} aria-hidden="true" /> Export workflow
                      bundle
                    </Button>
                  </div>
                  <p className="section-description">
                    Save your draft before importing or exporting a bundle.
                    Bundles include synthetic operations and tests; imported
                    operations require fixture approval.
                  </p>
                  <pre
                    className="code-block definition-preview"
                    tabIndex={0}
                    aria-label="Workflow definition JSON"
                  >
                    {pretty(spec)}
                  </pre>
                </section>
              </div>
            </div>
          </section>
          <Dialog
            open={importOpen && view === "contract"}
            onOpenChange={(open) => {
              if (!busy) setImportOpen(open);
            }}
          >
            <DialogContent
              className="endpoint-dialog"
              onCloseAutoFocus={(event) => {
                event.preventDefault();
                importTrigger.current?.focus();
              }}
            >
              <DialogHeader>
                <DialogTitle>Import a workflow</DialogTitle>
                <DialogDescription>
                  Paste workflow JSON or a portable bundle. Existing workflows
                  and operation versions are preserved. New operations are
                  imported as drafts.
                  {!identity.permissions.includes("author_uncertified") &&
                    " Your role can import certified workflow types only."}
                </DialogDescription>
              </DialogHeader>
              <form
                noValidate
                onSubmit={(event) => {
                  event.preventDefault();
                  void work("Checking import", async () => {
                    const preview = await api<ImportPreview>(
                      ...importRequest(importText, true),
                    );
                    setImportPreview(preview);
                    const refused = importRefusal(
                      identity.permissions,
                      preview.workflow?.id,
                      isCertifiedDraft(preview.workflow, typeCatalog),
                    );
                    if (refused) throw new Error(refused);
                    if (!preview.valid)
                      throw new Error(
                        "Resolve the listed workflow issues before importing.",
                      );
                  });
                }}
              >
                <Field
                  label="Workflow or bundle JSON"
                  htmlFor="workflow-import"
                >
                  <Textarea
                    id="workflow-import"
                    ref={importInput}
                    aria-label="Workflow or bundle JSON"
                    className="resize-none"
                    rows={12}
                    value={importText}
                    disabled={!!busy}
                    aria-invalid={!!error}
                    aria-describedby={error ? "import-error" : undefined}
                    onChange={(event) => {
                      setImportText(event.target.value);
                      setImportPreview(null);
                      setError("");
                    }}
                  />
                </Field>
                {error && (
                  <p id="import-error" role="alert" className="inline-error">
                    {error}
                  </p>
                )}
                {importPreview && (
                  <div role="status">
                    <strong>{importPreview.workflow.name}</strong>
                    <p>
                      {importPreview.workflow.nodes.length} steps ·{" "}
                      {importPreview.operations.length} included operations ·{" "}
                      {importPreview.tests.length} tests
                    </p>
                    {importPreview.issues.map((issue, i) => (
                      <p key={i}>{issue.message}</p>
                    ))}
                  </div>
                )}
                <DialogFooter>
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!!busy}
                    onClick={() => setImportOpen(false)}
                  >
                    Cancel
                  </Button>
                  <Button
                    type="submit"
                    variant="outline"
                    disabled={!!busy || !importText.trim()}
                  >
                    <ScanSearch size={16} aria-hidden="true" /> Check import
                  </Button>
                  <Button
                    type="button"
                    disabled={!!busy || !importPreview?.valid || !!importRefused}
                    onClick={() =>
                      void work("Importing", async () => {
                        // The import is refused here as well, whatever the button offered.
                        const imported = await importIfAllowed(
                          identity.permissions,
                          importPreview?.workflow?.id,
                          () =>
                            api<Draft>(
                              ...importRequest(importText),
                              decodeDraft,
                            ),
                          isCertifiedDraft(importPreview?.workflow, typeCatalog),
                        );
                        setDraft(imported);
                        setWorkflows((old) => [imported, ...old]);
                        markStepSelected(imported.spec.nodes[0].id);
                        setDirty(false);
                        setUndo([]);
                        setIssues([]);
                        setRelease(null);
                        setRun(null);
                        receiptSequence.current++;
                        setReceipt(null);
                        setRunInput(
                          formatAuthoringJson(imported.spec.example_input),
                        );
                        setImportOpen(false);
                        setImportText("");
                        setImportPreview(null);
                        setCatalog(await api<CatalogItem[]>("/catalog"));
                        setNotice(
                          imported.spec.schema_version === 4
                            ? "Workflow imported. Qualify its pinned rule versions before publishing."
                            : "Workflow imported. Approve its new synthetic fixtures in Builder before publishing.",
                        );
                      })
                    }
                  >
                    Import as new workflow
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
          <Dialog open={registerOpen} onOpenChange={setRegisterOpen}>
            <DialogContent
              className="endpoint-dialog"
              onCloseAutoFocus={(event) => {
                event.preventDefault();
                registerTrigger.current?.focus();
              }}
            >
              <DialogHeader>
                <DialogTitle>Register a synthetic endpoint</DialogTitle>
                <DialogDescription>
                  Define a reusable contract and its local response. No URL,
                  credential, or external connection is needed.
                </DialogDescription>
              </DialogHeader>
              <form
                noValidate
                onSubmit={(event) => {
                  event.preventDefault();
                  void work("Registering", register);
                }}
              >
                <div className="dialog-form">
                  <Field label="Display name">
                    <Input
                      aria-label="Endpoint display name"
                      value={opName}
                      onChange={(e) => setOpName(e.target.value)}
                    />
                  </Field>
                  <Field
                    label="Operation ID"
                    hint="Lowercase identifier with a version, for example policy.lookup.v1."
                  >
                    <Input
                      aria-label="Operation ID"
                      value={opId}
                      onChange={(e) => setOpId(e.target.value)}
                    />
                  </Field>
                  <Field label="Connection contract">
                    <Choice
                      label="Endpoint connection contract"
                      value={opConnection}
                      onChange={setOpConnection}
                      items={[
                        {
                          value: "snowflake-fixture",
                          label: "Snowflake · synthetic",
                        },
                        {
                          value: "azure-function-fixture",
                          label: "Azure Functions · synthetic",
                        },
                      ]}
                    />
                  </Field>
                  <Field
                    label="Example request"
                    hint="Flat JSON object. Field types are derived from this example."
                  >
                    <Textarea
                      aria-label="Example request"
                      className="resize-none"
                      value={opInput}
                      onChange={(e) => setOpInput(e.target.value)}
                      rows={3}
                    />
                  </Field>
                  <Field label="Fixture response">
                    <Textarea
                      aria-label="Fixture response"
                      className="resize-none"
                      value={opOutput}
                      onChange={(e) => setOpOutput(e.target.value)}
                      rows={3}
                    />
                  </Field>
                  {error && (
                    <p className="inline-error" role="alert">
                      {error}
                    </p>
                  )}
                </div>
                <DialogFooter>
                  <Button
                    type="button"
                    variant="outline"
                    onClick={() => setRegisterOpen(false)}
                  >
                    Cancel
                  </Button>
                  <Button type="submit" disabled={!!busy}>
                    {busy ? (
                      <Loader2 size={15} className="spin" />
                    ) : (
                      <Plus size={15} />
                    )}{" "}
                    Save endpoint draft
                  </Button>
                </DialogFooter>
              </form>
            </DialogContent>
          </Dialog>
        </WorkspaceFrame>
      )}
    </div>
  );
}

function RunInspector({
  run,
  api,
  refresh,
  receipt,
  inspect,
  busy,
  selectedStep,
  stepUnavailable,
  receiptUnavailable,
  onStepSelect,
  onReviewOpen,
  onRunOpen,
}: {
  run: Run;
  api: <T>(path: string, method?: string, body?: unknown) => Promise<T>;
  selectedStep?: Run["steps"][number];
  stepUnavailable?: boolean;
  receiptUnavailable?: boolean;
  onStepSelect?: (id: string) => void;
  onReviewOpen?: (id: string) => void;
  onRunOpen?: (id: string) => void;
  refresh: () => void;
  receipt: Receipt | null;
  inspect: (id: string) => void;
  busy: string;
}) {
  const dossier = run.inputs.dossier;
  const business =
    run.workflow_name === "ACR Business Assessment" &&
    dossier &&
    typeof dossier === "object" &&
    !Array.isArray(dossier);
  const acrCase = useAcrCase(
    api,
    business ? dossier.acr_id : undefined,
    business ? run : null,
  );
  const completed = run.steps.filter(
    (s) => s.status === "completed" || (s.status === "blocked" && s.receipt_id),
  );
  const logicEvidence = receipt?.logic;
  const active = ["queued", "running", "recovering"].includes(run.status);
  const reviewStatus = run.approval?.status;
  const decisionRecorded =
    reviewStatus === "approved" || reviewStatus === "rejected";
  const { title, icon: StatusIcon } = runStates[run.status];
  const executionDetails = run.execution && (
    <div className="execution-details">
      <Clock3 size={19} aria-hidden="true" />
      <div>
        <strong>
          Durable execution · attempt {run.execution.attempt} of{" "}
          {run.execution.max_attempts}
        </strong>
        <p>
          {active && run.execution.next_node
            ? `Next step: ${run.execution.next_node}. `
            : ""}
          This run stays in history when you leave the page.
          {active && " Restart recovery requires the same saved workspace."}
        </p>
        <Button variant="outline" disabled={!!busy} onClick={refresh}>
          Refresh run status
        </Button>
        <details>
          <summary>
            <ListChecks size={15} aria-hidden="true" /> Execution events
          </summary>
          <ol>
            {run.execution.events.map((event) => (
              <li key={event.sequence}>
                {event.code.replaceAll("_", " ")} ·{" "}
                <time dateTime={event.time}>{utc(event.time)}</time>
              </li>
            ))}
          </ol>
        </details>
      </div>
    </div>
  );
  const approvalDetails = run.approval && (
    <div className="execution-details">
      <ShieldCheck size={19} aria-hidden="true" />
      <div>
        <strong>Review {run.approval.status}</strong>
        <p>
          {run.status === "awaiting_review"
            ? "Open Review inbox to inspect this proposal and record an independent decision. No worker is occupied while waiting."
            : decisionRecorded
              ? "The decision remains in Review inbox. Approval does not override current permissions or evidence requirements."
              : "The proposal and its evidence remain available in Review inbox."}
        </p>
        <code>{run.approval.review_id}</code>
        {onReviewOpen && (
          <Button
            variant="outline"
            onClick={() => onReviewOpen(run.approval!.review_id)}
          >
            Open review packet <ArrowUpRight size={15} aria-hidden="true" />
          </Button>
        )}
      </div>
    </div>
  );
  return (
    <section className="run-inspector" aria-labelledby="run-heading-title">
      <div className="run-header">
        <div className="run-heading">
          <div className="run-heading-line">
            <h2 className="run-heading-title" id="run-heading-title">
              {run.workflow_name}
            </h2>
            <span className={`run-status ${run.status}`}>
              <StatusIcon size={16} aria-hidden="true" /> {title}
            </span>
          </div>
          <code className="run-id">{run.id}</code>
        </div>
        <span className="run-header-meta">
          <Clock3 size={14} aria-hidden="true" />
          <time dateTime={run.created_at}>{utc(run.created_at)}</time>
          <span className="footer-separator" aria-hidden="true">
            ·
          </span>
          <span>Version {run.version}</span>
        </span>
      </div>
      {business && (
        <AcrCaseState
          {...acrCase}
          runId={run.id}
          generation={
            typeof run.inputs.generation === "number"
              ? run.inputs.generation
              : undefined
          }
        />
      )}
      {run.reason && (
        <div className="blocked-reason">
          <ShieldCheck size={19} aria-hidden="true" />
          <div>
            <strong>{run.reason.code.replaceAll("_", " ")}</strong>
            <p>{run.reason.message}</p>
            <p>
              {run.reason.code === "outcome_unknown"
                ? "Inspect the retained evidence before starting another run. The uncertain operation was not replayed."
                : "Correct the source condition and start a new run. This record remains unchanged."}
            </p>
          </div>
        </div>
      )}
      <RunLogicEvidence
        key={run.id}
        run={run}
        api={api}
        openRun={onRunOpen}
        refresh={refresh}
      />
      {active && executionDetails}
      {run.status === "awaiting_review" && approvalDetails}
      <section
        className="evidence-section"
        aria-labelledby="executed-steps-heading"
      >
        <h3 className="evidence-heading" id="executed-steps-heading">
          <ListChecks size={16} aria-hidden="true" /> Executed steps
        </h3>
        {completed.length ? (
          <ol
            className="evidence-trail"
            role="list"
            aria-labelledby="executed-steps-heading"
          >
            {completed.map((s, index) => {
              const current = selectedStep
                ? selectedStep.sequence === s.sequence
                : !!s.receipt_id && receipt?.id === s.receipt_id;
              return (
                <li className="trail-item" key={s.sequence}>
                  <button
                    type="button"
                    disabled={!!busy || !s.receipt_id}
                    className={current ? "selected" : ""}
                    aria-current={current ? "true" : undefined}
                    onClick={() => {
                      if (onStepSelect) onStepSelect(s.node_id);
                      else if (s.receipt_id) inspect(s.receipt_id);
                    }}
                  >
                    {s.status === "blocked" ? (
                      <CircleHelp size={15} aria-hidden="true" />
                    ) : (
                      <CircleCheck size={15} aria-hidden="true" />
                    )}
                    <span>
                      {s.label}
                      {s.status === "blocked" ? " · Blocked" : ""}
                    </span>
                    <ArrowUpRight size={13} aria-hidden="true" />
                  </button>
                  {index < completed.length - 1 && (
                    <ArrowRight size={16} aria-hidden="true" />
                  )}
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="section-description evidence-empty">
            No step completed; no result or receipt was published.
          </p>
        )}
      </section>
      {stepUnavailable && (
        <p role="alert" className="run-empty">
          This run has no recorded step at that link.
        </p>
      )}
      {selectedStep && !selectedStep.receipt_id && (
        <p className="run-empty">
          {selectedStep.label} · {selectedStep.status}. No receipt was recorded
          for this step.
        </p>
      )}
      {receiptUnavailable && (
        <p role="alert" className="run-empty">
          The receipt could not be opened with the current workspace and
          identity.
        </p>
      )}
      <div className="run-detail-grid">
        <section
          className="saved-result"
          aria-labelledby="saved-result-heading"
        >
          <div className="result-state">
            <h3 className="eyebrow" id="saved-result-heading">
              <WorkflowGlyph kind="publish" size={16} /> Saved result
            </h3>
            {run.result && (
              <Badge variant="outline" data-review-state={run.result.review}>
                {run.result.review === "approved"
                  ? "Review approved"
                  : "Review pending"}
              </Badge>
            )}
          </div>
          {run.result ? (
            <>
              {business ? (
                <AcrBusinessEvidence fields={run.result.fields} published />
              ) : (
                Object.entries(run.result.fields).map(([key, value]) => (
                  <div className="result-field" key={key}>
                    <div>
                      <span>{key}</span>
                      <Badge variant="secondary">
                        {run.result!.origins[key] === "ai_draft"
                          ? "AI draft"
                          : run.result!.origins[key] === "caller"
                            ? "Run input"
                            : run.result!.origins[key] === "derived"
                              ? "Derived"
                              : "Synthetic source"}
                      </Badge>
                    </div>
                    {value !== null && typeof value === "object" ? (
                      <pre
                        className="code-block"
                        tabIndex={0}
                        aria-label={`Result field ${key} JSON`}
                      >
                        {pretty(value)}
                      </pre>
                    ) : (
                      <p>{String(value)}</p>
                    )}
                  </div>
                ))
              )}
              <p className="result-footnote">
                <ShieldCheck size={14} aria-hidden="true" />{" "}
                {run.result.review === "approved"
                  ? "Saved after independent review."
                  : "Saved for review."}{" "}
                No message or source change was sent.
              </p>
            </>
          ) : (
            <p className="empty-copy">
              {run.status === "blocked"
                ? "A blocked run does not have a saved result."
                : run.status === "rejected"
                  ? "The reviewer rejected this proposal. No result was saved."
                  : run.status === "awaiting_review"
                    ? "The proposal is awaiting review. No result has been saved yet."
                    : "Execution has not finished. No result has been saved yet."}
            </p>
          )}
        </section>
        <section
          className="receipt-detail"
          aria-labelledby="receipt-inspector-heading"
        >
          {receipt ? (
            <>
              <span className="eyebrow" id="receipt-inspector-heading">
                <ReceiptText size={16} aria-hidden="true" /> Receipt inspector
              </span>
              <div className="receipt-title">
                <h3>{receipt.operation_id}</h3>
                <span>
                  <ShieldCheck size={14} aria-hidden="true" /> Verified
                </span>
              </div>
              <dl>
                <div>
                  <dt>Receipt</dt>
                  <dd>{receipt.id}</dd>
                </div>
                <div>
                  <dt>Invocation</dt>
                  <dd>{receipt.invocation_id}</dd>
                </div>
                <div>
                  <dt>Content digest</dt>
                  <dd>{receipt.content_digest}</dd>
                </div>
                <div>
                  <dt>Release digest</dt>
                  <dd>{receipt.release_digest}</dd>
                </div>
                <div>
                  <dt>Captured</dt>
                  <dd>
                    <time dateTime={receipt.captured_at}>
                      {utc(receipt.captured_at)}
                    </time>
                  </dd>
                </div>
              </dl>
              {receipt.child && (
                <details>
                  <summary>
                    <WorkflowGlyph kind="subworkflow" size={15} /> Child receipt
                  </summary>
                  <dl className="logic-value-list">
                    <div>
                      <dt>Child release</dt>
                      <dd>
                        <code>{receipt.child.release_id}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Release digest</dt>
                      <dd>
                        <code>{receipt.child.release_digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Child result receipt</dt>
                      <dd>
                        <code>{receipt.child.receipt_id}</code>
                      </dd>
                    </div>
                  </dl>
                  {onRunOpen && (
                    <Button
                      size="sm"
                      variant="outline"
                      onClick={() => onRunOpen(receipt.child!.run_id)}
                    >
                      Open child run
                    </Button>
                  )}
                </details>
              )}
              {receipt.extension && (
                <details>
                  <summary>
                    <WorkflowGlyph kind="extension" size={15} /> Extension
                    receipt
                  </summary>
                  <dl className="logic-value-list">
                    <div>
                      <dt>Extension</dt>
                      <dd>
                        {receipt.extension.pin.id} · Version{" "}
                        {receipt.extension.pin.version}
                      </dd>
                    </div>
                    <div>
                      <dt>Digest</dt>
                      <dd>
                        <code>{receipt.extension.pin.digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Kind</dt>
                      <dd>{receipt.extension.kind}</dd>
                    </div>
                    {receipt.extension.kind === "synthetic_service" &&
                      receipt.extension.intent_key && (
                        <div>
                          <dt>Intent</dt>
                          <dd>
                            <code>{receipt.extension.intent_key}</code>
                          </dd>
                        </div>
                      )}
                    {receipt.extension.kind === "synthetic_service" &&
                      receipt.extension.reconciled && (
                        <div>
                          <dt>Outcome</dt>
                          <dd>
                            Recovered from the retained ledger confirmation
                          </dd>
                        </div>
                      )}
                  </dl>
                </details>
              )}
              {logicEvidence && (
                <details className="logic-receipt">
                  <summary>
                    <WorkflowGlyph kind="logic" size={15} /> Rule explanation
                  </summary>
                  <dl className="logic-value-list">
                    <div>
                      <dt>Rule</dt>
                      <dd>
                        {logicEvidence.pin.id} · Version{" "}
                        {logicEvidence.pin.version}
                      </dd>
                    </div>
                    <div>
                      <dt>Digest</dt>
                      <dd>
                        <code>{logicEvidence.pin.digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Evaluator</dt>
                      <dd>{logicEvidence.evaluator}</dd>
                    </div>
                    {logicEvidence.error && (
                      <div>
                        <dt>Failure</dt>
                        <dd>
                          {[
                            logicEvidence.error.code,
                            logicEvidence.error.field,
                            logicEvidence.error.clause_id,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </dd>
                      </div>
                    )}
                  </dl>
                  <LogicExplanationView
                    explanation={logicEvidence.explanation}
                  />
                </details>
              )}
              <details>
                <summary>
                  <FileJson size={15} aria-hidden="true" /> Permitted output
                  fields
                </summary>
                <pre
                  className="code-block"
                  tabIndex={0}
                  aria-label="Receipt output JSON"
                >
                  {pretty(receipt.payload)}
                </pre>
              </details>
              <details>
                <summary>
                  <Network size={15} aria-hidden="true" /> Input provenance
                </summary>
                {Object.entries(receipt.lineage).map(([field, source]) => (
                  <div className="lineage-row" key={field}>
                    <code>{field}</code>
                    <span>
                      {[
                        source.source,
                        source.field,
                        ...(source.path || []),
                      ].join(".")}
                    </span>
                    {source.receipt_id ? (
                      <button
                        type="button"
                        disabled={!!busy}
                        onClick={() => inspect(source.receipt_id!)}
                      >
                        Trace receipt{" "}
                        <ArrowUpRight size={12} aria-hidden="true" />
                      </button>
                    ) : (
                      <span>Run input</span>
                    )}
                  </div>
                ))}
              </details>
            </>
          ) : (
            <>
              <h3 className="eyebrow" id="receipt-inspector-heading">
                <ReceiptText size={16} aria-hidden="true" /> Receipt inspector
              </h3>
              <p className="empty-copy">
                Select a completed step to inspect its receipt and field
                provenance.
              </p>
            </>
          )}
        </section>
      </div>
      {!active && executionDetails}
      {run.status !== "awaiting_review" && approvalDetails}
    </section>
  );
}

export default function App() {
  return (
    <ReactFlowProvider>
      <StudioApp />
    </ReactFlowProvider>
  );
}
