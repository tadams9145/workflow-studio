import { useCallback, useEffect, useRef, useState } from "react";
import { BriefcaseBusiness, RefreshCw, UserRound } from "lucide-react";
import {
  assessmentPath,
  DeskRequestError,
  request,
  requestKey,
  sameInput,
} from "./api";
import type {
  ACR,
  Assessment,
  CreateBody,
  Decision,
  DecisionBody,
  DeskReleases,
  Evidence,
  Inputs,
  Session,
} from "./api";
import { DeskDetails } from "./DeskDetails";
import { BusinessDesk } from "./BusinessDesk";
import type { DecisionDraft, DeskAction } from "./DeskDetails";
import { Identity } from "./Identity";
import { matches, Queue, views } from "./Queue";
import type { QueueRow, View } from "./Queue";
import { ReleaseOverview } from "./ReleaseOverview";
import type { ReleaseStatus } from "./ReleaseOverview";
import { Button, Loading, Modal, Notice, SyntheticBanner } from "./ui";
import {
  activeRun,
  confirmRequestText,
  recommendation,
  reviewCandidate,
  role,
} from "./presentation";

type Route = { view: View; kind?: "acr" | "assessment"; id?: string };
function readRoute(): Route {
  const [view, kind, raw] = location.hash.slice(2).split("/");
  if (view !== "queue" && view !== "review" && view !== "saved")
    return { view: "queue" };
  if ((kind === "acr" && view === "queue") || kind === "assessment") {
    try {
      const id = decodeURIComponent(raw ?? "");
      if (
        kind === "assessment"
          ? /^asm_[a-f0-9]{32}$/.test(id)
          : id && id.length <= 240
      ) {
        return { view, kind, id };
      }
    } catch {
      // An invalid encoded selection falls back to the list.
    }
  }
  return { view };
}

const routeUrl = ({ view, kind, id }: Route) =>
  `#/${view}${kind && id ? `/${kind}/${encodeURIComponent(id)}` : ""}`;
const acrKey = (input: Inputs) =>
  `${input.acr_id}:${input.revision}:${input.agreement_id}`;
const createKey = (input: Inputs, supersedes?: string) =>
  JSON.stringify([acrKey(input), supersedes]);
const errorMessage = (error: unknown) =>
  error instanceof DeskRequestError
    ? error.message
    : "The desk could not complete this request.";

function needsAcknowledgement(state: string) {
  return state === "unknown" || state === "prepared" || state === "not_sent";
}

type Confirmation =
  | { action: "submit" | "reassess"; input: Inputs; supersedes?: string }
  | {
      action: "decide";
      decision: Decision;
      assessmentId: string;
      packetDigest: string;
    };

export function App() {
  const [session, setSession] = useState<Session | null>(null);
  const [sessionError, setSessionError] = useState("");
  const [loadingSession, setLoadingSession] = useState(true);
  const [switching, setSwitching] = useState(false);
  const [signingIn, setSigningIn] = useState(false);
  const [businessDirty, setBusinessDirty] = useState(false);
  const [businessBusy, setBusinessBusy] = useState(false);
  const identityPending = useRef(false);
  const identityTrigger = useRef<HTMLButtonElement>(null);
  const sessionRecovery = useRef<Promise<Session> | null>(null);
  const pendingNavigation = useRef(false);
  const actor =
    session?.authenticated && session.permissions.includes("read")
      ? JSON.stringify([session.team, session.subject])
      : null;
  const business = session?.workspace_mode === "business";

  const [route, setRoute] = useState<Route>(readRoute);
  const [queries, setQueries] = useState<Record<View, string>>({
    queue: "",
    review: "",
    saved: "",
  });
  const [acrs, setACRs] = useState<ACR[]>([]);
  const [assessments, setAssessments] = useState<Assessment[]>([]);
  const [listLoading, setListLoading] = useState(false);
  const [listError, setListError] = useState("");
  const listRequest = useRef<AbortController | null>(null);
  const [releaseSnapshot, setReleaseSnapshot] = useState<{
    actor: string;
    catalog: DeskReleases | null;
    status: ReleaseStatus;
  } | null>(null);
  const releaseRequest = useRef<AbortController | null>(null);
  const deskReleases =
    releaseSnapshot?.actor === actor ? releaseSnapshot : null;

  const [detail, setDetail] = useState<{
    item: Assessment;
    fresh: boolean;
  } | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const detailRequest = useRef<AbortController | null>(null);
  const [actionError, setActionError] = useState("");
  const [announcement, setAnnouncement] = useState("");
  const [busy, setBusy] = useState<DeskAction | null>(null);
  const mutating = useRef(false);
  const [confirmation, setConfirmation] = useState<Confirmation | null>(null);
  const confirmationTrigger = useRef<HTMLElement | null>(null);
  const [decisionDrafts, setDecisionDrafts] = useState<
    Record<string, DecisionDraft>
  >({});
  const [acknowledged, setAcknowledged] = useState<string | null>(null);
  const [createRequests, setCreateRequests] = useState<
    Record<string, CreateBody>
  >({});
  const [decisionRequests, setDecisionRequests] = useState<
    Record<string, DecisionBody>
  >({});
  const [now, setNow] = useState(Date.now);

  const [evidence, setEvidence] = useState<Evidence | null>(null);
  const [evidenceLoading, setEvidenceLoading] = useState(false);
  const [evidenceError, setEvidenceError] = useState("");
  const evidenceRequest = useRef<AbortController | null>(null);
  const heading = useRef<HTMLHeadingElement>(null);
  const focusDetail = useRef(false);

  const rows =
    route.view === "queue"
      ? acrs.map((record) => ({
          key: acrKey(record),
          record,
          assessment:
            assessments.find((item) => sameInput(item.inputs, record)) ?? null,
        }))
      : assessments
          .filter((item) =>
            route.view === "review"
              ? reviewCandidate(item)
              : Boolean(item.handoff),
          )
          .map((item) => ({
            key: item.id,
            assessment: item,
            record: acrs.find((record) => sameInput(record, item.inputs)),
          }));
  const picked =
    route.kind === "acr"
      ? rows.find((row) => row.key === route.id)
      : route.kind === "assessment"
        ? rows.find((row) => row.assessment?.id === route.id)
        : rows[0];
  const selectedId =
    route.kind === "assessment" ? route.id : picked?.assessment?.id;
  const item =
    detail?.item.id === selectedId
      ? (detail?.item ?? null)
      : (assessments.find((entry) => entry.id === selectedId) ?? null);
  const record =
    picked?.record ??
    (item && acrs.find((row) => sameInput(item.inputs, row))) ??
    undefined;
  const selectedRow =
    route.view === "queue"
      ? (picked?.key ?? (record && acrKey(record)))
      : picked?.key;
  const fresh =
    detail?.item.id === selectedId &&
    detail?.fresh === true &&
    !detailLoading &&
    !detailError;
  const input = item?.inputs ?? record;
  const history = input
    ? assessments.filter((entry) => sameInput(entry.inputs, input))
    : [];
  const draftKey = JSON.stringify([
    actor,
    item?.id,
    item?.review?.packet_digest,
  ]);
  const pendingCreateKey = input
    ? JSON.stringify([actor, createKey(input, item?.id)])
    : "";
  const pendingDecision = !item?.review?.decision
    ? (decisionRequests[draftKey] ??
      item?.decision_intents?.find(
        (intent) =>
          intent.subject === session?.subject &&
          intent.packet_digest === item?.review?.packet_digest &&
          needsAcknowledgement(intent.intent_state),
      ))
    : undefined;

  const navigate = (next: Route, focus = false) => {
    if (location.hash !== routeUrl(next)) historyPush(next);
    setRoute(next);
    setActionError("");
    setAcknowledged(null);
    focusDetail.current = focus;
    if (focus) heading.current?.focus();
  };

  function historyPush(next: Route) {
    window.history.pushState(null, "", routeUrl(next));
  }

  useEffect(() => {
    const restore = () => {
      setRoute(readRoute());
      setActionError("");
      setAcknowledged(null);
      if (!mutating.current) setConfirmation(null);
    };
    window.addEventListener("popstate", restore);
    window.addEventListener("hashchange", restore);
    return () => {
      window.removeEventListener("popstate", restore);
      window.removeEventListener("hashchange", restore);
    };
  }, []);

  const readSession = useCallback(async (signal?: AbortSignal) => {
    setLoadingSession(true);
    setSessionError("");
    try {
      setSession(await request<Session>("/session", { signal }));
    } catch (error) {
      if (!signal?.aborted) setSessionError(errorMessage(error));
    } finally {
      if (!signal?.aborted) setLoadingSession(false);
    }
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    void readSession(controller.signal);
    return () => controller.abort();
  }, [readSession]);

  const refreshIfExpired = useCallback((error: unknown) => {
    if (
      error instanceof DeskRequestError &&
      error.status === 401 &&
      !sessionRecovery.current
    ) {
      listRequest.current?.abort();
      releaseRequest.current?.abort();
      detailRequest.current?.abort();
      evidenceRequest.current?.abort();
      setACRs([]);
      setAssessments([]);
      setReleaseSnapshot(null);
      setDetail(null);
      setEvidence(null);
      setSession(
        (previous) =>
          previous && {
            ...previous,
            authenticated: false,
            team: null,
            subject: null,
            permissions: [],
          },
      );
      setSessionError(
        "The fixture session expired. Sign in again to continue.",
      );
      setLoadingSession(true);
      const recovery = request<Session>("/session");
      sessionRecovery.current = recovery;
      void recovery
        .then(setSession, () => {
          setSession(null);
          setSessionError(
            "The session could not be renewed. Refresh the session before signing in.",
          );
        })
        .finally(() => {
          sessionRecovery.current = null;
          setLoadingSession(false);
        });
    }
  }, []);

  const loadReleases = useCallback(async () => {
    if (!actor) return;
    releaseRequest.current?.abort();
    const controller = new AbortController();
    releaseRequest.current = controller;
    setReleaseSnapshot((previous) => ({
      actor,
      catalog: previous?.actor === actor ? previous.catalog : null,
      status: "loading",
    }));
    try {
      const catalog = await request<DeskReleases>("/releases", {
        signal: controller.signal,
      });
      if (!controller.signal.aborted)
        setReleaseSnapshot({ actor, catalog, status: "ready" });
    } catch (error) {
      if (controller.signal.aborted) return;
      const inaccessible =
        error instanceof DeskRequestError &&
        [401, 403, 404].includes(error.status);
      setReleaseSnapshot((previous) =>
        previous?.actor === actor
          ? {
              ...previous,
              catalog: inaccessible ? null : previous.catalog,
              status: "unavailable",
            }
          : previous,
      );
      refreshIfExpired(error);
    }
  }, [actor, refreshIfExpired]);

  const loadList = useCallback(async () => {
    if (!actor || business) return;
    void loadReleases();
    listRequest.current?.abort();
    const controller = new AbortController();
    listRequest.current = controller;
    setListLoading(true);
    setListError("");
    const [queue, saved] = await Promise.allSettled([
      request<{ acrs: ACR[] }>("/acrs", { signal: controller.signal }),
      request<{ assessments: Assessment[] }>("/assessments", {
        signal: controller.signal,
      }),
    ]);
    if (controller.signal.aborted) return;
    if (queue.status === "fulfilled") setACRs(queue.value.acrs);
    if (saved.status === "fulfilled") {
      setAssessments(saved.value.assessments);
      const received = new Set(
        saved.value.assessments.map((entry) => entry.request_key),
      );
      setCreateRequests((previous) =>
        Object.fromEntries(
          Object.entries(previous).filter(
            ([, body]) => !received.has(body.request_key),
          ),
        ),
      );
    }
    for (const result of [queue, saved]) {
      if (result.status === "rejected") {
        refreshIfExpired(result.reason);
        setListError(errorMessage(result.reason));
      }
    }
    setListLoading(false);
  }, [actor, business, loadReleases, refreshIfExpired]);

  const commit = useCallback((value: Assessment) => {
    setAssessments((previous) => {
      const next = [
        value,
        ...previous.filter((entry) => entry.id !== value.id),
      ];
      return next.sort((a, b) => b.created_at.localeCompare(a.created_at));
    });
    setDetail({ item: value, fresh: true });
    if (value.review?.decision) {
      const key = JSON.stringify([
        JSON.stringify([value.team, value.review.decision.reviewer]),
        value.id,
        value.review.packet_digest,
      ]);
      setDecisionRequests((previous) => {
        if (!previous[key]) return previous;
        const next = { ...previous };
        delete next[key];
        return next;
      });
      setDecisionDrafts((previous) => {
        if (!previous[key]) return previous;
        const next = { ...previous };
        delete next[key];
        return next;
      });
    }
  }, []);

  const loadDetail = useCallback(
    async (id: string, quiet = false) => {
      if (!actor || business) return;
      detailRequest.current?.abort();
      const controller = new AbortController();
      detailRequest.current = controller;
      if (!quiet) {
        setDetailLoading(true);
        setDetail((previous) =>
          previous ? { ...previous, fresh: false } : null,
        );
      }
      setDetailError("");
      try {
        const value = await request<Assessment>(assessmentPath(id), {
          signal: controller.signal,
        });
        if (!controller.signal.aborted) commit(value);
      } catch (error) {
        if (controller.signal.aborted) return;
        refreshIfExpired(error);
        setDetail((previous) =>
          previous ? { ...previous, fresh: false } : null,
        );
        if (
          error instanceof DeskRequestError &&
          (error.status === 403 || error.status === 404)
        ) {
          setAssessments((previous) =>
            previous.filter((entry) => entry.id !== id),
          );
          setDetail(null);
        }
        setDetailError(errorMessage(error));
      } finally {
        if (!controller.signal.aborted) setDetailLoading(false);
      }
    },
    [actor, business, commit, refreshIfExpired],
  );

  useEffect(() => {
    void loadList();
    return () => {
      listRequest.current?.abort();
      releaseRequest.current?.abort();
    };
  }, [loadList]);

  useEffect(() => {
    setDetailError("");
    setDetailLoading(false);
    if (selectedId) void loadDetail(selectedId);
    return () => detailRequest.current?.abort();
  }, [selectedId, loadDetail]);

  useEffect(() => {
    setEvidence(null);
    setEvidenceError("");
    setEvidenceLoading(false);
    return () => evidenceRequest.current?.abort();
  }, [selectedId, actor]);

  const runStatus = item?.run?.status ?? item?.last_observed_status;
  const itemError = item?.error?.code;
  useEffect(() => {
    if (
      !selectedId ||
      !activeRun(runStatus) ||
      busy ||
      detailError ||
      itemError ||
      detailLoading
    )
      return;
    let count = 0;
    let timer: number;
    let cancelled = false;
    const poll = async () => {
      await loadDetail(selectedId, true);
      if (!cancelled && ++count < 20) timer = window.setTimeout(poll, 2500);
    };
    timer = window.setTimeout(poll, 2500);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [
    selectedId,
    runStatus,
    busy,
    detailError,
    itemError,
    detailLoading,
    loadDetail,
  ]);

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 10000);
    return () => window.clearInterval(timer);
  }, []);

  useEffect(() => {
    if (!focusDetail.current || detailLoading) return;
    heading.current?.focus();
    focusDetail.current = false;
  }, [selectedId, detailLoading, route]);

  const actorKey = actor === null ? "" : JSON.stringify(actor);
  const belongsToActor = (key: string) =>
    Boolean(actorKey && key.startsWith("[" + actorKey + ","));
  const hasDraft =
    businessDirty ||
    Object.entries(decisionDrafts).some(
      ([key, value]) => belongsToActor(key) && value.reason.trim(),
    ) ||
    Object.keys(createRequests).some(belongsToActor) ||
    Object.keys(decisionRequests).some(belongsToActor);
  useEffect(() => {
    if (!hasDraft) return;
    const guard = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", guard);
    return () => window.removeEventListener("beforeunload", guard);
  }, [hasDraft]);

  function clearWorkspace() {
    listRequest.current?.abort();
    releaseRequest.current?.abort();
    detailRequest.current?.abort();
    evidenceRequest.current?.abort();
    setACRs([]);
    setAssessments([]);
    setReleaseSnapshot(null);
    setDetail(null);
    setDecisionDrafts({});
    setCreateRequests({});
    setDecisionRequests({});
    setActionError("");
    setAcknowledged(null);
  }

  const signIn = async (code: string) => {
    if (identityPending.current || !session)
      return "Refresh the fixture session and try again.";
    identityPending.current = true;
    setSigningIn(true);
    try {
      const next = await request<Session>("/session/identity", {
        csrf: session.csrf,
        body: { access_code: code },
      });
      if (!next.authenticated)
        return "The fixture access code was not accepted.";
      if (
        actor &&
        (next.team !== session.team || next.subject !== session.subject)
      )
        clearWorkspace();
      setSession(next);
      setSwitching(false);
      setSessionError("");
      if (!switching) pendingNavigation.current = true;
      if (
        actor &&
        next.team === session.team &&
        next.subject === session.subject
      ) {
        void loadList();
        if (selectedId) void loadDetail(selectedId);
      }
      return "";
    } catch (error) {
      if (error instanceof DeskRequestError && error.uncertain) {
        setSessionError(
          "The identity change could not be confirmed. Refresh the session before continuing.",
        );
        clearWorkspace();
        setSwitching(false);
        setSession(null);
      }
      return errorMessage(error);
    } finally {
      identityPending.current = false;
      setSigningIn(false);
    }
  };

  useEffect(() => {
    if (actor && pendingNavigation.current) {
      pendingNavigation.current = false;
      document.getElementById("desk-heading")?.focus();
    }
  }, [actor]);

  const loadEvidence = async () => {
    if (!item || !item.run_id || evidenceLoading || busy) return;
    evidenceRequest.current?.abort();
    const controller = new AbortController();
    evidenceRequest.current = controller;
    setEvidenceLoading(true);
    setEvidenceError("");
    try {
      const value = await request<Evidence>(
        assessmentPath(item.id) + "/evidence",
        { signal: controller.signal },
      );
      if (!controller.signal.aborted) setEvidence(value);
    } catch (error) {
      if (controller.signal.aborted) return;
      refreshIfExpired(error);
      setEvidenceError(errorMessage(error));
    } finally {
      if (!controller.signal.aborted) setEvidenceLoading(false);
    }
  };

  const mutate = async (
    action: DeskAction,
    data?: CreateBody | DecisionBody,
  ) => {
    if (
      !session ||
      !actor ||
      mutating.current ||
      (!item && action !== "submit")
    )
      return;
    mutating.current = true;
    detailRequest.current?.abort();
    listRequest.current?.abort();
    setListLoading(false);
    setDetailLoading(false);
    setBusy(action);
    setActionError("");
    const create = action === "submit" || action === "reassess";
    const body =
      action === "decide" && data && "packet_digest" in data
        ? {
            packet_digest: data.packet_digest,
            decision: data.decision,
            reason: data.reason,
            request_key: data.request_key,
          }
        : data;
    const suffix = {
      submit: "",
      reassess: "",
      replay: "/replay",
      decide: "/decisions",
      consume: "/consume",
      events: "/events",
      reconcile: "/reconcile-events",
    }[action];
    const path = create ? "/assessments" : assessmentPath(item!.id) + suffix;
    const forget = () => {
      if (create)
        setCreateRequests((previous) => {
          const next = { ...previous };
          delete next[pendingCreateKey];
          return next;
        });
      if (action === "decide")
        setDecisionRequests((previous) => {
          const next = { ...previous };
          delete next[draftKey];
          return next;
        });
    };
    try {
      const next = await request<Assessment>(path, {
        csrf: session.csrf,
        body,
      });
      commit(next);
      forget();
      if (create)
        navigate({ view: route.view, kind: "assessment", id: next.id }, true);
      if (action === "decide" && next.review?.decision)
        setAcknowledged(next.id);
      setAnnouncement(
        action === "events"
          ? "Event checkpoint refreshed."
          : action === "reconcile"
            ? "Event checkpoint reconciled."
            : action === "consume" && next.handoff
              ? "Local disposition saved."
              : (next.error?.message ?? "Assessment updated."),
      );
    } catch (error) {
      refreshIfExpired(error);
      const uncertain = error instanceof DeskRequestError && error.uncertain;
      if (!uncertain) forget();
      if (action === "decide")
        setDetail((previous) =>
          previous ? { ...previous, fresh: false } : null,
        );
      if (
        error instanceof DeskRequestError &&
        (action === "events" || action === "reconcile") &&
        ["cursor_expired", "cursor_changed", "cursor_current"].includes(
          error.detail.code,
        ) &&
        item
      ) {
        await loadDetail(item.id);
      }
      if (create && !uncertain && item === null) void loadList();
      if (
        action === "reassess" &&
        error instanceof DeskRequestError &&
        error.detail.code === "desk_release_changed"
      ) {
        void loadReleases();
      }
      setActionError(
        uncertain && (create || action === "decide")
          ? "The acknowledgement is unknown. Refresh to check the saved state or explicitly replay the original request."
          : errorMessage(error),
      );
    } finally {
      mutating.current = false;
      setBusy(null);
      setConfirmation(null);
    }
  };

  const showConfirmation = (value: Confirmation) => {
    confirmationTrigger.current =
      document.activeElement instanceof HTMLElement
        ? document.activeElement
        : null;
    setConfirmation(value);
  };

  const startAction = (
    action: DeskAction,
    decision?: Decision | DecisionBody,
  ) => {
    if (busy || mutating.current || !session) return;
    if (action === "submit" || action === "reassess") {
      if (!input || !session.permissions.includes("submit")) return;
      const retained = createRequests[pendingCreateKey];
      if (retained) void mutate(action, retained);
      else showConfirmation({ action, input, supersedes: item?.id });
      return;
    }
    if (action === "decide") {
      if (
        !session.permissions.includes("review") ||
        !item?.review ||
        item.review.packet.submitter === session.subject ||
        !decision
      )
        return;
      if (typeof decision === "object") void mutate("decide", decision);
      else
        showConfirmation({
          action,
          decision,
          assessmentId: item.id,
          packetDigest: item.review.packet_digest,
        });
      return;
    }
    void mutate(action);
  };

  const confirmAction = () => {
    if (!confirmation || !session || busy || mutating.current) return;
    if (confirmation.action === "decide") {
      const reason = decisionDrafts[draftKey]?.reason.trim();
      if (
        !item?.review ||
        item.id !== confirmation.assessmentId ||
        item.review.packet_digest !== confirmation.packetDigest ||
        !fresh ||
        !reason ||
        reason.length > 500 ||
        !session.permissions.includes("review") ||
        item.review.packet.submitter === session.subject ||
        item.review.status !== "pending" ||
        Date.parse(item.review.packet.expires_at) <= Date.now()
      ) {
        setConfirmation(null);
        setActionError(
          "The decision could not be recorded. Refresh the assessment and check the review window.",
        );
        return;
      }
      const body: DecisionBody = {
        packet_digest: item.review.packet_digest,
        decision: confirmation.decision,
        reason,
        request_key: requestKey(),
      };
      setDecisionRequests((previous) => ({ ...previous, [draftKey]: body }));
      void mutate("decide", body);
      return;
    }
    if (
      !session.permissions.includes("submit") ||
      !input ||
      !sameInput(input, confirmation.input) ||
      confirmation.supersedes !== item?.id
    ) {
      setConfirmation(null);
      setActionError(
        "The selected assessment changed. Confirm the inputs again.",
      );
      return;
    }
    const { acr_id, revision, agreement_id } = confirmation.input;
    const body = {
      acr_id,
      revision,
      agreement_id,
      request_key: requestKey(),
      supersedes: confirmation.supersedes,
    };
    setCreateRequests((previous) => ({
      ...previous,
      [pendingCreateKey]: body,
    }));
    void mutate(confirmation.action, body);
  };

  const selectRow = (row: QueueRow) =>
    navigate(
      row.assessment
        ? { view: route.view, kind: "assessment", id: row.assessment.id }
        : { view: route.view, kind: "acr", id: row.key },
      true,
    );

  const actionLabel =
    confirmation?.action === "decide"
      ? confirmation.decision === "reject"
        ? "Reject assessment"
        : `Approve ${recommendation(item?.review?.packet.fields.recommendation ?? "continue").toLowerCase()}`
      : confirmation?.action === "reassess"
        ? "Request reassessment"
        : "Request assessment";
  const activeRelease =
    deskReleases?.status === "ready" ? deskReleases.catalog?.active : undefined;
  const confirmationText =
    confirmation?.action === "decide"
      ? confirmation.decision === "reject"
        ? "Reject the exact reviewed packet. The run ends without a published disposition."
        : "Approve the exact reviewed packet as a local COE disposition. Springboard and SAP remain disconnected."
      : confirmation
        ? confirmRequestText(confirmation.input, activeRelease?.version)
        : "";

  return (
    <>
      <a
        className="skip-link"
        href="#main"
        onClick={(event) => {
          event.preventDefault();
          document.getElementById("main")?.focus();
        }}
      >
        Skip to main content
      </a>
      <header className="product-bar">
        <div className="product-inner">
          <div className="product-brand">
            <span className="brand-icon">
              <BriefcaseBusiness aria-hidden="true" />
            </span>
            <div>
              <strong>Workflow Studio</strong>
              <span>Finance Review Desk</span>
            </div>
          </div>
          {session?.authenticated && (
            <div className="identity-bar">
              <div className="identity-summary">
                <UserRound aria-hidden="true" />
                <span>
                  <strong>{session.subject}</strong>
                  <span>
                    {business && session.permissions.includes("finance_assign")
                      ? "Supervisor"
                      : role(session)}{" "}
                    · {session.team}
                  </span>
                </span>
              </div>
              <Button
                ref={identityTrigger}
                tone="ghost"
                disabled={Boolean(busy) || businessBusy}
                onClick={() => setSwitching(true)}
              >
                Switch identity
              </Button>
            </div>
          )}
        </div>
      </header>
      <SyntheticBanner />
      <main id="main" className="page" tabIndex={-1}>
        {!actor || !session ? (
          <div className="signed-out">
            <div className="intro">
              <h1>ACR Finance Review Desk</h1>
              <p>
                Assess a fictional agreement change request, route its
                recommendation to independent review, and save the approved
                local disposition.
              </p>
            </div>
            <div className="panel identity-panel">
              {sessionError && <Notice tone="danger">{sessionError}</Notice>}
              {loadingSession ? (
                <Loading>Checking the fixture session</Loading>
              ) : session?.authenticated ? (
                <Notice tone="warning">
                  This fixture identity lacks desk read access. Use Switch
                  identity to continue.
                </Notice>
              ) : session ? (
                <Identity pending={signingIn} onSignIn={signIn} />
              ) : (
                <Button
                  onClick={() => {
                    void readSession();
                  }}
                >
                  <RefreshCw aria-hidden="true" /> Refresh session
                </Button>
              )}
            </div>
          </div>
        ) : business ? (
          <BusinessDesk
            key={actor}
            session={session}
            onSessionError={refreshIfExpired}
            onDirty={setBusinessDirty}
            onBusy={setBusinessBusy}
          />
        ) : (
          <>
            <div className="desk-intro">
              <div>
                <h1 id="desk-heading" tabIndex={-1}>
                  ACR Finance Review Desk
                </h1>
                <p>{views[route.view].description}</p>
              </div>
              <Button
                disabled={Boolean(busy) || listLoading}
                pending={listLoading}
                onClick={() => {
                  void loadList();
                }}
              >
                <RefreshCw aria-hidden="true" /> Refresh queue
              </Button>
            </div>
            <nav className="desk-nav" aria-label="Finance Desk">
              {Object.entries(views).map(([key, { label, icon: Icon }]) => (
                <a
                  key={key}
                  href={routeUrl({ view: key as View })}
                  aria-current={route.view === key ? "page" : undefined}
                  onClick={(event) => {
                    if (
                      event.ctrlKey ||
                      event.metaKey ||
                      event.shiftKey ||
                      event.altKey
                    )
                      return;
                    event.preventDefault();
                    if (!busy) navigate({ view: key as View });
                  }}
                >
                  <Icon aria-hidden="true" />
                  {label}
                </a>
              ))}
            </nav>
            <ReleaseOverview
              catalog={deskReleases?.catalog ?? null}
              status={deskReleases?.status ?? "loading"}
            />
            <div className="workspace">
              <Queue
                view={route.view}
                rows={rows.filter((row) => matches(row, queries[route.view]))}
                total={rows.length}
                selected={selectedRow}
                query={queries[route.view]}
                loading={listLoading}
                error={listError}
                now={now}
                locked={Boolean(busy)}
                onSelect={(row) => {
                  if (!busy) selectRow(row);
                }}
                onQuery={(query) =>
                  setQueries((previous) => ({
                    ...previous,
                    [route.view]: query,
                  }))
                }
                onRefresh={() => {
                  if (!busy) void loadList();
                }}
              />
              <DeskDetails
                record={record}
                item={item}
                history={history}
                session={session}
                now={now}
                fresh={fresh}
                loading={detailLoading}
                error={detailError}
                actionError={actionError}
                busy={busy}
                draft={decisionDrafts[draftKey]}
                localCreatePending={Boolean(createRequests[pendingCreateKey])}
                onAction={startAction}
                onOpen={(id) => {
                  if (!busy)
                    navigate(
                      { view: route.view, kind: "assessment", id },
                      true,
                    );
                }}
                onRefresh={() => {
                  if (selectedId && !busy) void loadDetail(selectedId);
                }}
                onDraft={(value) =>
                  setDecisionDrafts((previous) => ({
                    ...previous,
                    [draftKey]: value,
                  }))
                }
                pendingDecision={pendingDecision}
                evidence={evidence?.run_id === item?.run_id ? evidence : null}
                evidenceLoading={evidenceLoading}
                evidenceError={evidenceError}
                onEvidence={() => {
                  void loadEvidence();
                }}
                headingRef={heading}
                acknowledged={acknowledged}
              />
            </div>
          </>
        )}
        <div className="screen-reader" role="status" aria-live="polite">
          {announcement}
        </div>
      </main>
      <Modal
        title="Switch fixture identity"
        open={switching}
        description={
          hasDraft
            ? "Enter a fixture access code. Switching identities clears unsent drafts and browser-held retry details."
            : "Enter the access code supplied for the analyst, COE reviewer or observer fixture."
        }
        onOpenChange={setSwitching}
        pending={signingIn}
        onRestoreFocus={() => identityTrigger.current?.focus()}
      >
        {switching && (
          <Identity pending={signingIn} switching onSignIn={signIn} />
        )}
      </Modal>
      <Modal
        title={actionLabel}
        description={confirmationText}
        open={Boolean(confirmation)}
        pending={Boolean(busy)}
        onOpenChange={(open) => {
          if (!open) setConfirmation(null);
        }}
        onRestoreFocus={() => {
          const trigger = confirmationTrigger.current;
          if (
            trigger?.isConnected &&
            !(trigger instanceof HTMLButtonElement && trigger.disabled)
          ) {
            trigger.focus();
          } else if (!document.activeElement?.closest(".decision-outcome")) {
            heading.current?.focus();
          }
        }}
      >
        {confirmation && (
          <div className="actions modal-actions">
            <Button
              onClick={() => setConfirmation(null)}
              disabled={Boolean(busy)}
            >
              Cancel
            </Button>
            <Button
              tone={
                confirmation.action === "decide" &&
                confirmation.decision === "reject"
                  ? "danger"
                  : "primary"
              }
              disabled={Boolean(busy)}
              pending={Boolean(busy)}
              onClick={confirmAction}
            >
              {actionLabel}
            </Button>
          </div>
        )}
      </Modal>
    </>
  );
}
