import { sessionCaseEditStore } from "@/common/case-recovery";
import { flushSync } from "react-dom";
import { PricingSubmission } from "./pricing-admission";
import { currentRelease, releaseForRun } from "./active-release";
import { readRunOrOutline, type RunOutline } from "./run-outline";
import { useReleaseVersions } from "./pricing-versions";
import {
  authoringRights,
  importRefusal,
  isCertifiedDraft,
} from "./authoring-rights";
import {
  addTypeDetail,
  catalogFor,
  dialogTypes,
  keyOfType,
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
import { typedPanels } from "./type-builder";
import {
  submissionBelongs,
  submissionContext,
  typeEvidencePath,
} from "./type-cases";
import type { TypedRelease } from "./PricingRelease";
import { type Refusal } from "./type-refusals";
import { HeldWork, heldBeforeSwitch, sessionRequestStore } from "./held-work";
import { returnedWords } from "./decision-words";
import {
  addressAfterSwitch,
  pageGate,
  readOpeningSession,
  readSwitchOutcome,
  sessionExpired,
  switchNotice,
  switchOutcome,
} from "./request-gate";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { requestDeadline, requestTimeoutMessage } from "./case-run";
import { MarkerType, type Connection, type Edge } from "@xyflow/react";
import type {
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
  LogicFrozen,
} from "./types";
import {
  executionConnectionId,
  executionExitLabels,
} from "./ConnectionDetails";
import { resolveProvider } from "./provider-identity";
import { workflowCategories as stepCategories } from "./workflow-icons";
import type { PositionUpdates } from "./canvas-state";
import { responseError } from "../../packages/workflow-studio-client/src/errors";
import { authoringWire, formatAuthoringJson } from "./workflow-authoring";
import { pruneWorkflowPins, setLogicPin } from "./custom-logic";
import { guidelineOutputFields } from "../../packages/workflow-studio-client/src/release-contract";
import {
  canOpenAudit,
  canOpenReleases,
  workspaceViews,
  type WorkspaceView,
} from "./WorkspaceFrame";
import { useWorkspaceRoute } from "./workspace-route";
import { decodeDraft, jsonObject } from "@/common/workflow-json";
import { isBinaryDecode, type BinaryDecode } from "./binary-response";
import { operationCategory } from "@/common/WorkflowNode";
import { pricingWorkflowId } from "@/common/pricing-workflow";
import { RUN_ACCEPTED, RUN_BLOCKED, RUN_COMPLETED } from "@/common/run-notices";
import {
  watchIdentityChanges,
  type IdentityChanges,
} from "@/common/identity-changes";
import {
  clearDraftEdits,
  draftEdits,
  keepDraftEdits,
  readDraftEdits,
  restoreDraftEdits,
  type DraftEdits,
  type InputEdits,
} from "@/common/draft-recovery";
import { retryStandby, standbyWriteRefusal } from "@/common/standby-retry";
import {
  appendListItems,
  listAccessRefused,
  readListPage,
} from "@/common/list-paging";
import { draftId, draftPage, initialDrafts } from "@/common/draft-pages";
const flowSteps = [
  { kind: "logic", label: "Custom logic" },
  { kind: "condition", label: "Condition" },
  { kind: "publish", label: "Save result" },
  { kind: "review", label: "Review" },
] as const;

function runAccessRefused(error: unknown) {
  const status = (error as { statusCode?: number })?.statusCode;
  return (
    listAccessRefused(error) ||
    status === 404 ||
    status === 409 ||
    status === 410
  );
}

// Keep draft, session, route, and in-flight work alive across view changes.
export function useStudioWorkspace() {
  const [identity, setIdentity] = useState({
    subject: "anonymous",
    team: "lab",
    permissions: [] as string[],
    fixture_sign_in: false,
    sign_in_mode: undefined as "local" | "entra" | "entra-token" | undefined,
    roles: [] as string[],
  });
  const tokenIdentity = identity.sign_in_mode === "entra-token";
  const hostedIdentity = identity.sign_in_mode === "entra" || tokenIdentity;
  const identityLabel = hostedIdentity
    ? identity.roles.join(", ") || "No assigned role"
    : identity.subject;
  const [identityOpen, setIdentityOpen] = useState(false);
  const [logicLaunch, setLogicLaunch] = useState<{
    workflowId: string;
    workflowName: string;
    trigger: HTMLElement;
    node?: Step;
  } | null>(null);
  const logicFocusAfterAdd = useRef(false);
  const [qualifyImportOpen, setQualifyImportOpen] = useState(false);
  const qualifyImportTrigger = useRef<HTMLButtonElement>(null);
  const logicInspectorTrigger = useRef<HTMLButtonElement>(null);
  const [typedRunInputs, setTypedRunInputs] = useState(true);
  const [accessCode, setAccessCode] = useState("");
  const [showAccessCode, setShowAccessCode] = useState(false);
  const accessRef = useRef<HTMLInputElement>(null);
  const canApproveTool = identity.permissions.includes("approve_tool");
  const canSubmit = identity.permissions.includes("submit");
  const canActivate = identity.permissions.includes("activate");
  const canManageReleases = identity.permissions.includes("manage_releases");
  // The Releases view's rights, as `views/view-contract.ts` declares them (lane 9D).
  const canSeeReleases = canOpenReleases(identity.permissions);
  const canReadAudit = canOpenAudit(identity.permissions);
  const registerTrigger = useRef<HTMLButtonElement>(null);
  const [workflows, setWorkflows] = useState<Draft[]>([]);
  // Opening a picker row supplies the baseline for recovering edits. It is not a
  // local write and must not invalidate the other loaded pages or their cursor.
  const [pickedBaseline, setPickedBaseline] = useState<Draft | null>(null);
  const [savedWorkflowPicker, setSavedWorkflowPicker] = useState<{
    identity: string;
    workspaceList: Draft[];
    items: Draft[];
    cursor: string | null;
    extended: boolean;
    requested: ReadonlySet<string>;
  } | null>(null);
  const savedWorkflowRead = useRef(0);
  const [savedWorkflowError, setSavedWorkflowError] = useState(false);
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
  const [reloadRequired, setReloadRequired] = useState(false);
  const [newWorkflowOpen, setNewWorkflowOpen] = useState(false);
  // Unanswered requests and unrun case edits survive navigation and reload in this tab,
  // scoped to the signed-in identity and, for cases, to their saved draft revision.
  const [heldWork] = useState(
    () => new HeldWork(sessionRequestStore(), sessionCaseEditStore()),
  );
  const [pricingRequests] = useState(() => new PricingSubmission());
  const [identityChangingElsewhere, setIdentityChangingElsewhere] =
    useState(false);
  const identityChanges = useRef<IdentityChanges | null>(null);
  const managedReload = useRef(false);
  useEffect(() => {
    const changes = watchIdentityChanges(
      () => {
        pageGate.close();
        flushSync(() => {
          heldWork.signOut();
          pricingRequests.disconnect();
          setIdentityChangingElsewhere(true);
        });
      },
      () => {
        managedReload.current = true;
        window.location.reload();
      },
    );
    identityChanges.current = changes;
    return () => {
      changes.close();
      identityChanges.current = null;
    };
  }, [heldWork, pricingRequests]);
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
  const [inputEdits, setInputEdits] = useState<InputEdits | null>(null);
  const [inputEditorVersion, setInputEditorVersion] = useState(0);
  const [recoveredEdits, setRecoveredEdits] = useState<DraftEdits | null>(null);
  const newWorkflowTrigger = useRef<HTMLButtonElement>(null);
  const workflowInputsTrigger = useRef<HTMLButtonElement>(null);
  const newWorkflowCreated = useRef<"blank" | "typed" | null>(null);
  const blockWorkflowSwitch =
    dirty ||
    inputEditsPending ||
    !!logicLaunch ||
    qualifyImportOpen;
  const [release, setRelease] = useState<Release | null>(null),
    [run, setRun] = useState<Run | null>(null),
    [receipt, setReceipt] = useState<Receipt | null>(null);
  const [initialHistory, setInitialHistory] = useState<Run[]>([]);
  const { route, navigate } = useWorkspaceRoute();
  const view = route.view;
  const workflowId = route.view === "build" ? route.workflowId : undefined;
  const routeRunId = route.view === "history" ? route.runId : undefined;
  const routeStepId = route.view === "history" ? route.stepId : undefined;
  const routeReviewId = route.view === "reviews" ? route.reviewId : undefined;
  const [unavailableWorkflow, setUnavailableWorkflow] = useState("");
  const [unavailableRun, setUnavailableRun] = useState("");
  // A run this person may open without its content (06-SPECS.md section 14).
  const [withheldRun, setWithheldRun] = useState<RunOutline | null>(null);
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
  const [accessActionOpen, setAccessDialogCovered] = useState(false);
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
    runSequence = useRef(0),
    busyRef = useRef(false);
  const spec = draft?.spec;
  const isPricing = spec?.id === pricingWorkflowId;
  // The offered certified types, read once for each identity and again each time Builder
  // opens. Only the latest read for the identity signed in counts.
  const [typeReads, setTypeReads] = useState<TypeReads>(noTypeReads);
  // The types read for the person signed in; null until they have been read.
  const typeCatalog = catalogFor(typeReads, reviewIdentity);
  const recoveryBase = recoveredEdits
    ? workflows.find((item) => item.spec.id === recoveredEdits.id)
    : undefined;
  // A pinned draft opens only once its type is resolved for the person signed in.
  const pinned = spec ? pinnedView(spec, typeReads, reviewIdentity) : "none";
  const typeUnread = pinned === "loading";
  const typeUnavailable = pinned === "failed" || pinned === "not-offered";
  // A draft of a certified type carries its pin, or has an ID an offered type reserves. Any
  // other workflow is read-only for a person who may build certified types only.
  const rights = authoringRights(
    identity.permissions,
    spec
      ? {
          certified: isCertifiedDraft(spec, typeCatalog),
          surface: draft?.authoring_surface,
        }
      : null,
  );
  // A pinned draft whose type is not resolved cannot be changed or published from here.
  const canAuthor = rights.canAuthor && !typeUnread && !typeUnavailable;
  const { certifiedOnly } = rights;
  // The offered type of the open draft, other than the pricing review, which keeps its own
  // screens.
  const typedType = isPricing ? undefined : draftType(typeCatalog, spec);
  // An import is judged by the workflow being imported, whatever workflow is open.
  const importRefused =
    importPreview &&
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
      decode?: ((text: string) => Promise<T>) | BinaryDecode<T>,
    ): Promise<T> => {
      const controller = new AbortController(),
        timeout = setTimeout(() => controller.abort(), requestDeadline(path, method));
      try {
        const response = await fetch(`/api${path}`, {
          method,
          headers: {
            "Content-Type": "application/json",
            "x-studio-csrf": csrf.current,
            "x-studio-authoring-surface": "canvas",
          },
          credentials: "same-origin",
          body: typeof body === "string" ? body : JSON.stringify(body),
          signal: controller.signal,
        });
        if (response.ok && decode)
          return isBinaryDecode<T>(decode)
            ? await decode.bytes(await response.blob())
            : await decode(await response.text());
        // A refusal keeps its status whatever its body is, so a missing address is recognised.
        let unreadable = "";
        const data = await response.json().catch(() => {
          unreadable =
            "Studio returned an unreadable response. Check run history before retrying.";
          if (response.ok) throw new Error(unreadable);
          return null;
        });
        if (!response.ok) {
          const failure =
            standbyWriteRefusal(method, response.status, data) ??
            responseError(
              response.status,
              data,
              method === "GET",
              new Set(),
              new Set(),
              path,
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
          throw new Error(requestTimeoutMessage(path, method));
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
  const send = useCallback(
    <T,>(
      path: string,
      method = "GET",
      body?: unknown,
      decode?: ((text: string) => Promise<T>) | BinaryDecode<T>,
    ): Promise<T> =>
      pageGate.pass(() => ungatedRequest<T>(path, method, body, decode)),
    [ungatedRequest],
  );
  const api = useCallback(
    async <T,>(
      path: string,
      method = "GET",
      body?: unknown,
      decode?: ((text: string) => Promise<T>) | BinaryDecode<T>,
    ) => {
      // Keep the exact serialized body, including the request key, across attempts.
      const encoded = typeof body === "string" ? body : JSON.stringify(body);
      return retryStandby(() => send<T>(path, method, encoded, decode));
    },
    [send],
  );
  // Both requester views use the same gated client and tab-scoped submission.
  const requestApi = useMemo(
    () => Object.assign(api.bind(null), { pricingRequests }),
    [api, pricingRequests],
  );
  // Begins a chain of requests for a typed screen, bound to the sign-in it began in: it sends
  // nothing once that sign-in has ended or while an identity is being exchanged, checked at
  // the moment each request is sent.
  const signIn = useCallback(() => heldWork.ticket(api), [api, heldWork]);
  const picker =
    savedWorkflowPicker?.identity === reviewIdentity &&
    savedWorkflowPicker.workspaceList === workflows
      ? savedWorkflowPicker
      : null;
  const refreshSavedWorkflows = async (more = false) => {
    const cursor = more ? picker?.cursor : null;
    if (more && !cursor) return;
    if (
      !workspaceReady ||
      !identity.permissions.includes("read") ||
      pageGate.closed
    )
      return;
    const read = ++savedWorkflowRead.current;
    const ticket = signIn();
    const current = () =>
      read === savedWorkflowRead.current && ticket.holds() && !pageGate.closed;
    try {
      const requested = new Set(more ? picker?.requested : undefined);
      const page = await draftPage(ticket.api, cursor, requested);
      if (cursor) requested.add(cursor);
      const items = appendListItems(
        more && picker ? picker.items : [],
        page.items,
        draftId,
      );
      // The picker can discover drafts saved elsewhere while the workspace keeps its
      // active draft and the baseline needed to recover edits. Local writes supersede
      // the picker snapshot by replacing its workspace list.
      if (current()) {
        setSavedWorkflowError(false);
        setSavedWorkflowPicker({
          identity: reviewIdentity,
          workspaceList: !draft && items.length ? items : workflows,
          items,
          cursor: page.next_cursor,
          extended: more,
          requested,
        });
        if (!draft && items.length) {
          setWorkflows(items);
          openWorkflow(items[0]);
        }
      }
    } catch {
      if (current()) {
        setSavedWorkflowPicker(null);
        setSavedWorkflowError(true);
      }
    }
  };
  // True while any dialog or overlay App can open covers the page, each under the condition it
  // is shown under. A form shows an answer as seen, or takes a refusal, only while this is false.
  const covered =
    identityOpen ||
    newWorkflowOpen ||
    (workflowInputsOpen && !!spec) ||
    (qualifyImportOpen &&
      draft?.authoring_surface === "canvas" &&
      identity.permissions.includes("author_rule")) ||
    (!!logicLaunch && logicLaunch.workflowId === (spec?.id ?? "")) ||
    (importOpen && view === "contract") ||
    (accessActionOpen &&
      view === "access" &&
      !route.invalid &&
      canManageReleases) ||
    registerOpen;
  const inBuilder = view === "build";
  const canRead = identity.permissions.includes("read");
  // A role that reads every request's content in its scope (06-SPECS.md section 14).
  const contentRole =
    identity.permissions.includes("review") ||
    identity.permissions.includes("read_evidence");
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
        setTypeReads((state) =>
          finishTypeRead(state, identity, number, { catalog }),
        ),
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
        recoveryBase ? neededType(typeCatalog, recoveryBase.spec) : undefined,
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
        typeCatalog.types.some(
          (type) => keyOfType(type, typeCatalog.offered) === id,
        ) ||
        typeReads.failed.includes(id) ||
        typeDetailsStarted.current.has(key)
      )
        continue;
      typeDetailsStarted.current.add(key);
      // The answer counts only while this list read is still the latest and offers the type.
      const number = typeReads.latest;
      readTypeDetail(api, id).then(
        (type) =>
          setTypeReads((state) => addTypeDetail(state, identity, number, type)),
        () =>
          setTypeReads((state) => failTypeDetail(state, identity, number, id)),
      );
    }
    // The wanted list is compared by its contents.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [
    api,
    typeCatalog,
    typeReads.latest,
    typeReads.failed,
    reviewIdentity,
    wantedTypes.join("\n"),
  ]);
  // The release panel's versions. The heading describes the one the panel shows.
  // A typed workflow's versions use the same panel, with its own evidence and results.
  const pricingVersions = useReleaseVersions(
    api,
    typedType && spec ? spec.id : pricingWorkflowId,
    (isPricing || !!typedType) &&
      !loading &&
      view === "build" &&
      (canAuthor || canActivate || canManageReleases),
    release,
    setError,
    typedType ? "Unable to load submitted versions." : undefined,
    typedType ? reviewIdentity : undefined,
  );
  const typedShown = typedPanels({
    canAuthor,
    canSubmit,
    canActivate,
    canManage: canManageReleases,
  });
  const typedRelease: TypedRelease | undefined = typedType && {
    evidencePath: typeEvidencePath,
    observed: typedType.observed,
    subject: identity.subject,
  };
  const [pricingHistoryRelease, setPricingHistoryRelease] = useState<string>();
  // The release last looked up for that, so no run details are drawn before it is known.
  const [pricingHistoryChecked, setPricingHistoryChecked] = useState<string>();
  useEffect(() => {
    let current = true;
    if (view === "history" && run?.release_id && run.inputs?.dossier) {
      const id = run.release_id;
      void releaseForRun(api, pricingWorkflowId, id).then(
        (version) => {
          if (current) {
            setPricingHistoryRelease(version);
            setPricingHistoryChecked(id);
          }
        },
        () => {
          if (current) {
            setPricingHistoryRelease(undefined);
            setPricingHistoryChecked(id);
          }
        },
      );
    }
    return () => {
      current = false;
    };
  }, [api, view, run?.release_id, identity.subject]);
  // Both inspectors share the same run and evidence. A refusal must also
  // invalidate requests that started while the prior evidence was visible.
  const forgetRun = useCallback((id = "") => {
    runSequence.current++;
    receiptSequence.current++;
    setInitialHistory([]);
    setUnavailableRun(id);
    setRun(null);
    setWithheldRun(null);
    setReceipt(null);
    setPricingHistoryRelease(undefined);
    setPricingHistoryChecked(undefined);
    setHistoryType(undefined);
  }, []);
  const [historyUnavailable, setHistoryUnavailable] = useState(false);
  const historyRead = useCallback(
    (available: boolean) => {
      setHistoryUnavailable(!available);
      // After a fresh page the routed run and receipt can be authorized again.
      if (available) setUnavailableRun("");
      else forgetRun();
    },
    [forgetRun],
  );

  const visibleRunId = useRef(run?.id);
  visibleRunId.current =
    !routeRunId || routeRunId === run?.id ? run?.id : undefined;
  const readRunStatus = useCallback(
    async (id: string) => {
      if (visibleRunId.current !== id) return;
      const sequence = ++runSequence.current;
      const current = () =>
        sequence === runSequence.current && visibleRunId.current === id;
      let latest: Run;
      try {
        latest = await api<Run>(`/runs/${id}`);
      } catch (error) {
        if (!current()) return;
        if (runAccessRefused(error)) forgetRun(id);
        throw error;
      }
      if (!current()) return;
      if (latest?.id !== id) {
        forgetRun(id);
        throw new Error("Studio returned the wrong run.");
      }
      setRun((previous) => (previous?.id === id ? latest : previous));
      return latest;
    },
    [api, forgetRun],
  );
  const refreshRun = async (id: string) => {
    await readRunStatus(id);
  };
  useEffect(() => {
    if (!run || !["queued", "running", "recovering"].includes(run.status))
      return;
    let stopped = false;
    let timer: ReturnType<typeof setTimeout>;
    let polls = 0;
    const poll = async () => {
      try {
        const current = await readRunStatus(run.id);
        if (stopped) return;
        if (
          current &&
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
                    ? returnedWords.runNotice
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
      } catch (error) {
        if (!stopped)
          setError(
            runAccessRefused(error)
              ? "This run is no longer available with the current identity."
              : "Status updates stopped. Your accepted run remains saved. Reopen it from Run history after reconnecting.",
          );
      }
    };
    timer = setTimeout(() => void poll(), 750);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [readRunStatus, run?.id, run?.status]);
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
    setReloadRequired(false);
    setError("");
    try {
      const session = await readOpeningSession(() =>
        api<{
          csrf: string;
          subject: string;
          team: string;
          permissions: string[];
          fixture_sign_in: boolean;
          sign_in_mode?: "local" | "entra" | "entra-token";
          roles?: string[];
        }>("/session"),
      );
      if (pageGate.closed) return;
      csrf.current = session.csrf;
      const owner =
        session.permissions.includes("read") &&
        session.permissions.includes("author")
          ? `${session.team}:${session.subject}`
          : "";
      const edits = readDraftEdits(owner);
      setRecoveredEdits(edits);
      pricingRequests.confirm(
        session.team,
        session.subject,
        session.permissions.includes("read") && session.permissions.includes("submit"),
      );
      heldWork.confirmIdentity(
        session.permissions.includes("read")
          ? `${session.team}:${session.subject}`
          : "",
        session.permissions.includes("submit"),
        session.permissions.includes("author"),
      );
      setIdentity({
        ...session,
        sign_in_mode: session.sign_in_mode ?? "local",
        roles: session.roles ?? [],
      });
      setSessionKnown(true);
      // The switch before the reload was refused or could not be confirmed: say so where it
      // was asked for, once, and only where fixture sign-in is offered.
      const notice = switchNotice(
        endedSwitch.current?.outcome ?? null,
        session.fixture_sign_in,
      );
      if (endedSwitch.current)
        endedSwitch.current = { ...endedSwitch.current, outcome: null };
      if (notice) {
        setSwitchNote(notice);
        setIdentityOpen(true);
      }
      if (!session.permissions.includes("read")) {
        setWorkflows([]);
        setCatalog([]);
        setInitialHistory([]);
        setDraft(null);
        setRun(null);
        setReceipt(null);
        setRelease(null);
        return;
      }
      const [first, items, recentRuns] = await Promise.all([
        initialDrafts(api, [
          pricingWorkflowId,
          "service-brief",
          edits?.id ?? "",
          ...heldWork.blockingWorkflows(),
        ]),
        api<CatalogItem[]>("/catalog"),
        readListPage<Run>(api, "/runs"),
      ]);
      const flows = first.items;
      setSavedWorkflowError(false);
      setSavedWorkflowPicker({
        identity: `${session.team}:${session.subject}`,
        workspaceList: flows,
        items: flows,
        cursor: first.next_cursor,
        extended: false,
        requested: new Set(),
      });
      const current =
        flows.find((f) => f.spec.id === pricingWorkflowId) ||
        flows.find((f) => f.spec.id === "service-brief") ||
        flows[0];
      if (pageGate.closed) return;
      if (
        heldWork.confirmCaseDrafts(
          new Map(flows.map((flow) => [flow.spec.id, flow.revision])),
        )
      )
        setNotice(
          "Some unsaved example case edits could not be restored because their draft is no longer available at the same revision.",
        );
      setWorkflows(flows);
      setDraft(current ?? null);
      if (current) {
        markStepSelected(current.spec.nodes[0]?.id ?? "");
        setRunInput(formatAuthoringJson(current.spec.example_input));
      }
      setCatalog(items);
      setInitialHistory(recentRuns.items);
      setWorkspaceReady(true);
    } catch (e) {
      setReloadRequired(sessionExpired(e));
      setError(e instanceof Error ? e.message : "Unable to open the studio.");
    } finally {
      setLoading(false);
    }
  }, [api, heldWork, markStepSelected, pricingRequests]);
  useEffect(() => {
    void load();
  }, [load]);
  useEffect(() => {
    if (
      !sessionKnown ||
      loading ||
      !workspaceReady ||
      recoveredEdits ||
      identityChangingElsewhere
    )
      return;
    if (!dirty && !inputEdits) clearDraftEdits();
    else if (draft && canAuthor)
      keepDraftEdits(
        reviewIdentity,
        draftEdits(
          draft,
          pickedBaseline ? [pickedBaseline, ...workflows] : workflows,
          dirty,
          inputEdits,
        ),
      );
  }, [
    canAuthor,
    dirty,
    draft,
    identityChangingElsewhere,
    inputEdits,
    loading,
    pickedBaseline,
    recoveredEdits,
    reviewIdentity,
    sessionKnown,
    workflows,
    workspaceReady,
  ]);
  useEffect(() => {
    const guard = (event: BeforeUnloadEvent) => {
      if (
        !managedReload.current &&
        (blockWorkflowSwitch || heldWork.holding().edits)
      ) {
        event.preventDefault();
        event.returnValue = "";
      }
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [blockWorkflowSwitch, heldWork]);
  const openWorkflow = useCallback(
    (target: Draft, fromPicker = false) => {
      setDraft(target);
      setPickedBaseline(fromPicker ? target : null);
      if (!fromPicker)
        setWorkflows((items) =>
          items.some((item) => item.spec.id === target.spec.id)
            ? items
            : [target, ...items],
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

  const recoverable =
    recoveredEdits && restoreDraftEdits(recoveredEdits, workflows);
  const recoveryPin = recoveryBase
    ? pinnedView(recoveryBase.spec, typeReads, reviewIdentity)
    : "none";
  const canRestore =
    recoverable &&
    recoveryPin !== "loading" &&
    recoveryPin !== "failed" &&
    recoveryPin !== "not-offered" &&
    authoringRights(identity.permissions, {
      surface: recoveryBase?.authoring_surface,
      certified: isCertifiedDraft(
        recoveryBase ? recoveryBase.spec : { id: recoverable.spec.id },
        typeCatalog,
      ),
    }).canAuthor;
  const restoreEdits = () => {
    if (
      !canRestore ||
      !recoverable ||
      !recoveredEdits ||
      busyRef.current ||
      blockWorkflowSwitch
    )
      return;
    openWorkflow(recoverable);
    setDirty(!!recoveredEdits.changes);
    setInputEdits(recoveredEdits.inputs);
    setInputEditsPending(!!recoveredEdits.inputs);
    setWorkflowInputsOpen(!!recoveredEdits.inputs);
    setInputEditorVersion((version) => version + 1);
    setRecoveredEdits(null);
    navigate({ view: "build", workflowId: recoverable.spec.id });
  };
  const discardRecoveredEdits = () => {
    clearDraftEdits();
    setRecoveredEdits(null);
  };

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

  const historyBlocked = historyUnavailable || unavailableRun === routeRunId;
  useEffect(() => {
    if (loading || !routeRunId || historyBlocked) return;
    const sequence = ++runSequence.current;
    setUnavailableRun("");
    setWithheldRun(null);
    receiptSequence.current++;
    setReceipt(null);
    void readRunOrOutline<Run>(api, routeRunId, contentRole).then(
      (read) => {
        if (sequence !== runSequence.current) return;
        if (read.outline) {
          forgetRun();
          setWithheldRun(read.outline);
        } else if (read.run?.id === routeRunId) setRun(read.run);
        else forgetRun(routeRunId);
      },
      () => {
        if (sequence === runSequence.current) forgetRun(routeRunId);
      },
    );
    return () => {
      runSequence.current++;
    };
  }, [api, loading, routeRunId, contentRole, historyBlocked, forgetRun]);

  useEffect(() => {
    if (historyFocusTarget === null) return;
    if (view !== "history" || historyFocusTarget !== (routeRunId ?? "")) {
      setHistoryFocusTarget(null);
      return;
    }
    if (
      routeRunId &&
      run?.id !== routeRunId &&
      unavailableRun !== routeRunId &&
      withheldRun?.id !== routeRunId
    )
      return;
    setHistoryFocusTarget(null);
    historyHeading.current?.focus({ preventScroll: true });
  }, [historyFocusTarget, view, routeRunId, run?.id, unavailableRun, withheldRun?.id]);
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
    if (!canAuthor) throw new Error("This workflow is read-only in Builder.");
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
    if (!rights.canPublish) throw new Error("This workflow is read-only in Builder.");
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
    if (!rights.canPublish) throw new Error("This workflow is read-only in Builder.");
    if (!draft) throw new Error("Open a workflow first.");
    if (busyRef.current)
      throw new Error(
        "Another action is still in progress. Try again when it has finished.",
      );
    busyRef.current = true;
    setBusy("Submitting");
    const started = openContext.current;
    try {
      const published = await send<Release>(
        `/workflows/${draft.spec.id}/publish`,
        "POST",
        { revision: draft.revision },
      );
      if (submissionBelongs(started, openContext.current))
        setRelease(published);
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
        ["review", "logic"].includes(node.kind),
      );
    const inputText = runInput.trim();
    try {
      jsonObject(inputText);
    } catch {
      throw new Error("Enter a valid JSON object in Run inputs.");
    }
    const published = spec && (await currentRelease(api, spec.id));
    if (!published)
      throw new Error(
        "A release owner must activate a version before it can run.",
      );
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
      if (node.guideline_operation) return guidelineOutputFields();
      if (node.operation) return operations[node.operation]?.outputs ?? [];
      if (node.logic)
        return (
          spec.logic_definitions?.[node.logic.digest]?.definition
            .output_fields ?? []
        );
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
          type: "default",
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
    const created = newWorkflowCreated.current;
    newWorkflowCreated.current = null;
    if (created === "blank") {
      workflowInputsTrigger.current?.focus();
      return;
    }
    const typedName =
      created === "typed"
        ? document.querySelector<HTMLInputElement>(
            "#studio-main #type-workflow-name:enabled",
          )
        : null;
    (typedName ?? newWorkflowTrigger.current)?.focus();
  };
  const acceptImportedWorkflow = async (imported: Draft) => {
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
    setRunInput(formatAuthoringJson(imported.spec.example_input));
    setImportOpen(false);
    setImportText("");
    setImportPreview(null);
    setCatalog(await api<CatalogItem[]>("/catalog"));
    setNotice(
      imported.spec.schema_version === 4
        ? "Workflow imported. Qualify its pinned rule versions before publishing."
        : "Workflow imported. Approve its new synthetic fixtures in Builder before publishing.",
    );
  };

  const switchIdentity = () => {
    if (pageGate.closed) return;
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
      const pricing = pricingRequests.snapshot();
      if (pricing && !pricing.reference) {
        setError("Check the unanswered pricing request in Run history before switching identity.");
        return;
      }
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
      identityChanges.current?.begin();
      let failure: unknown = null;
      try {
        await pageGate.exempt(() =>
          ungatedRequest("/session/identity", "POST", {
            access_code: accessCode,
          }),
        );
      } catch (thrown) {
        failure = thrown ?? "unknown";
      }
      identityChanges.current?.finish();
      managedReload.current = true;
      // Refused, or not confirmed: the person is told so after the reload.
      window.history.replaceState(
        null,
        "",
        addressAfterSwitch(window.location.href, switchOutcome(failure)),
      );
      window.location.reload();
    });
  };

  return {
    identityChangingElsewhere,
    view,
    spec,
    route,
    navigate,
    navigateView,
    libraryOpen,
    setLibraryOpen,
    releases: { api, permissions: identity.permissions, visible: canSeeReleases },
    header: {
      api,
      blockWorkflowSwitch,
      busy,
      canAuthor,
      canSubmit,
      dirty,
      execute,
      hostedIdentity,
      identity,
      identityLabel,
      identityTrigger,
      inputEditsPending,
      isPricing,
      loading,
      navigate,
      newWorkflowTrigger,
      openLogic,
      pinned,
      pricingVersions,
      publish,
      release,
      rights,
      save,
      sessionKnown,
      setDirty,
      setDraft,
      setError,
      setIdentityOpen,
      setIssues,
      setNewWorkflowOpen,
      setNotice,
      setReceipt,
      setRelease,
      setRun,
      setTypedRefusal,
      setUndo,
      showNewWorkflow,
      showWorkflowContext,
      spec,
      typedType,
      view,
      work,
    },
    workflowDialogs: {
      api,
      applyLogic,
      busy,
      canApproveTool,
      canAuthor,
      cannotAdd,
      draft,
      edit,
      error,
      identity,
      logicLaunch,
      navigate,
      newWorkflowCreated,
      newWorkflowOpen,
      openWorkflow,
      qualifyImportOpen,
      qualifyImportTrigger,
      restoreNewWorkflowFocus,
      rights,
      setDirty,
      setInputEditsPending,
      inputEdits,
      inputEditorVersion,
      setInputEdits,
      setLogicLaunch,
      setNewWorkflowOpen,
      setNotice,
      setQualifyImportOpen,
      setTypedRefusal,
      setWorkflowInputsOpen,
      spec,
      typeCatalog,
      typedRefusal,
      work,
      workflowInputsOpen,
      workflowInputsTrigger,
      workflows,
    },
    identityDialog: {
      accessCode,
      accessRef,
      busy,
      error,
      identityOpen,
      identityTrigger,
      setAccessCode,
      setIdentityOpen,
      setShowAccessCode,
      setSwitchNote,
      showAccessCode,
      switchNote,
      switchIdentity,
      switchWorkflows: identityOpen
        ? heldWork.blockingWorkflows().map((id) => ({
            id,
            name:
              spec?.id === id
                ? spec.name
                : (workflows.find((workflow) => workflow.spec.id === id)?.spec
                    .name ?? id),
          }))
        : [],
    },
    endpointDialog: {
      busy,
      error,
      opConnection,
      opId,
      opInput,
      opName,
      opOutput,
      register,
      registerOpen,
      registerTrigger,
      setOpConnection,
      setOpId,
      setOpInput,
      setOpName,
      setOpOutput,
      setRegisterOpen,
      work,
    },
    standalone: {
      allowLocalSubjects: !hostedIdentity,
      api,
      canManageReleases,
      canReadAudit,
      permissions: identity.permissions,
      reviewIdentity,
      setAccessDialogCovered,
    },
    status: {
      loading,
      moreWorkflows:
        !spec && (picker?.cursor || savedWorkflowError)
          ? () =>
              work("Loading workflows", () =>
                refreshSavedWorkflows(!savedWorkflowError),
              )
          : undefined,
      savedWorkflowError,
      canAuthor,
      canManageReleases,
      canReadAudit,
      navigate,
      error,
      hostedIdentity,
      identity,
      load,
      reloadRequired,
      spec,
      workspaceReady,
    },
    feedback: {
      surface: draft?.authoring_surface,
      busy,
      canAuthor,
      certifiedOnly,
      error,
      identityLabel,
      notice,
      setError,
      setNotice,
      view,
      editRecovery: recoveredEdits && {
        label: canRestore && recoverable ? recoverable.spec.name : null,
        checkingType: recoveryPin === "loading",
        disabled: !!busy || blockWorkflowSwitch,
        restore: restoreEdits,
        discard: discardRecoveredEdits,
      },
    },
    // Preserve the inbox after its first visit for the same identity.
    keepReviewsMounted:
      view === "reviews" || visitedReviewIdentity === reviewIdentity,
    reviews: {
      active: view === "reviews" && !route.invalid,
      api,
      busy,
      canReview: identity.permissions.includes("review"),
      subject: identity.subject,
      selectReview: (reviewId: string) =>
        navigate({ view: "reviews", reviewId }),
      openRunHistory,
      reviewIdentity,
      routeReviewId,
      work,
    },
    history: {
      api: requestApi,
      busy,
      // An auditor may list who read a run's content (06-SPECS.md section 14).
      canAudit: identity.permissions.includes("read_evidence"),
      canSubmit,
      historyHeading,
      historyRead,
      initialHistory,
      inspect,
      navigate,
      openRunHistory,
      pricingHistoryChecked,
      pricingHistoryRelease,
      receipt,
      receiptStepSelection,
      routeRunId,
      routeStepId,
      routedReceiptId,
      routedStep,
      run,
      reviewIdentity,
      setHistoryType,
      refreshRun,
      typeCatalog,
      unavailableReceipt,
      unavailableRun,
      withheldRun,
      work,
    },
    contract: {
      acceptImportedWorkflow,
      active: view === "contract",
      api,
      blockWorkflowSwitch,
      busy,
      canAuthor,
      canSubmit,
      dirty,
      draft,
      edit,
      error,
      hostedIdentity,
      identity,
      importInput,
      importOpen,
      importPreview,
      importRefused,
      importText,
      importTrigger,
      inputEditsPending,
      openInputs,
      openRunHistory,
      openWorkflow: (target: Draft) => openWorkflow(target, true),
      qualifyImportTrigger,
      refreshSavedWorkflows,
      release,
      rights,
      savedWorkflowError,
      setError,
      setImportOpen,
      setImportPreview,
      setImportText,
      setNotice,
      setQualifyImportOpen,
      typeCatalog,
      work,
      workflowInputsTrigger,
      // After a local write show only the open draft until the picker refreshes.
      // Other baselines may still be needed for recovery despite a loss of access.
      workflows: savedWorkflowError
        ? []
        : (picker?.items ?? workflows.filter((row) => row.spec.id === spec?.id)),
      moreSavedWorkflows: picker?.cursor
        ? () => refreshSavedWorkflows(true)
        : undefined,
      extendedSavedWorkflows: !!picker?.extended,
    },
    stepLibrary: {
      activeProvider,
      add,
      api,
      busy,
      canApproveTool,
      cannotAdd,
      catalogProviders,
      identity,
      libraryOpen,
      librarySearch,
      openLogic,
      registerTrigger,
      search,
      setCatalog,
      setNotice,
      setProviderFilter,
      setRegisterOpen,
      setSearch,
      visibleCatalog,
      visibleFlowSteps,
      work,
    },
    canvas: {
      busy,
      canAuthor,
      check,
      commitPositions,
      connect,
      draft,
      edges,
      edit,
      inputEditsPending,
      inspectorOpen,
      markStepSelected,
      nodes,
      openInputs,
      selectConnection,
      selectStep,
      selected,
      selectedEdgeId,
      setConnectionSelection,
      setDirty,
      setDraft,
      setError,
      setInspectorOpen,
      setIssues,
      setRelease,
      setUndo,
      undo,
      view,
      work,
      workflowInputsTrigger,
    },
    stepInspector: {
      bind,
      busy,
      canAuthor,
      catalog,
      connect,
      connectionDestination,
      connectionFrom,
      connectionPort,
      connectionSource,
      connectionTo,
      edit,
      inspectorOpen,
      issues,
      logicInspectorTrigger,
      markStepSelected,
      op,
      openLogic,
      operations,
      selectConnection,
      selected,
      selectedConnection,
      selectedEdgeId,
      setConnectionFrom,
      setConnectionPort,
      setConnectionSelection,
      setConnectionTo,
      setError,
      sourceOptions,
      step,
      stepCategory,
      stepLogic,
      stepsById,
      updateNode,
    },
    runPanel: {
      api,
      busy,
      canSubmit,
      execute,
      inputEditsPending,
      inspect,
      issues,
      openRunHistory,
      receipt,
      run,
      runInput,
      runOpen,
      scenario,
      selectStep,
      refreshRun,
      setRunInput,
      setRunOpen,
      setScenario,
      setTypedRunInputs,
      typedRunInputs,
      work,
    },
    builder: {
      api: requestApi,
      blockWorkflowSwitch,
      busy,
      canActivate,
      canAuthor,
      canManageReleases,
      canSubmit,
      catalog,
      covered,
      dirty,
      draft,
      heldWork,
      identity,
      isPricing,
      navigate,
      openRunHistory,
      pinned,
      pricingVersions,
      publish,
      reviewIdentity,
      save,
      setDirty,
      setDraft,
      setNotice,
      setRelease,
      setTypeRetries,
      setWorkflows,
      signIn,
      submitTyped,
      typeUnavailable,
      typeUnread,
      typedRelease,
      typedShown,
      typedType,
      unavailableWorkflow,
      work,
      workflowId,
      libraryOpen,
      inspectorOpen,
    },
  };
}

export type WorkspaceState = ReturnType<typeof useStudioWorkspace>;
