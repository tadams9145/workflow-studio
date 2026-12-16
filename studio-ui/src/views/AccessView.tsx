/**
 * Access: what a release owner manages about callers (`06-SPECS.md` sections 3.1, 3.3, 3.6).
 *
 * Scope grants say on which requests of a type a person or application acts. Calling
 * applications are registered for the workflows they may use. Blocks stop a caller at once.
 * Every change is an authority record with an audit record, written by the server, which also
 * decides every right: this view only hides what the identity cannot use.
 */
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";
import { Ban, KeyRound, RefreshCw, ShieldCheck, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { PageHeader } from "@/components/PageHeader";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Field } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { StudioRequestError } from "../../../packages/workflow-studio-client/src/errors";
import {
  accessPaths,
  describeGrantValues,
  parseApplication,
  parseScopeValues,
  parseSubject,
  type CallerBlock,
  type CallingApplication,
  type GrantableType,
  type ScopeGrant,
} from "../access-view";

type Api = <T>(path: string, method?: string, body?: unknown) => Promise<T>;
type Area = "scope" | "applications" | "blocks" | "refresh" | "dialog";
type Message = { area: Area; kind: "error" | "done"; text: string };
type FieldIssue = { field: string; text: string };
type Action =
  | { kind: "change"; grant: ScopeGrant }
  | {
      kind: "remove";
      area: Exclude<Area, "refresh" | "dialog">;
      title: string;
      description: string;
      path: string;
      done: string;
    };

function Feedback({ message, area }: { message: Message | null; area: Area }) {
  const text = (kind: Message["kind"]) =>
    message?.area === area && message.kind === kind ? message.text : "";
  return (
    <>
      <div
        className={text("error") ? "feedback error" : "sr-only"}
        role="alert"
        aria-atomic="true"
      >
        <span>{text("error")}</span>
      </div>
      <div
        className={text("done") ? "feedback success" : "sr-only"}
        role="status"
        aria-atomic="true"
      >
        <span>{text("done")}</span>
      </div>
    </>
  );
}

function AccessFieldError({ id, error }: { id: string; error?: FieldIssue }) {
  return (
    <p
      id={`${id}-error`}
      className={error ? "review-error" : "sr-only"}
      role="alert"
    >
      {error?.text}
    </p>
  );
}

function fieldAccessibility(error?: FieldIssue, hint?: string) {
  return {
    "aria-invalid": error ? true : undefined,
    "aria-describedby": error
      ? [`${error.field}-error`, hint].filter(Boolean).join(" ")
      : hint,
  };
}

function ScopeValuesField({
  id,
  kind,
  all,
  values,
  error,
  onAllChange,
  onValuesChange,
}: {
  id: string;
  kind?: GrantableType;
  all: boolean;
  values: string;
  error?: FieldIssue;
  onAllChange: (all: boolean) => void;
  onValuesChange: (values: string) => void;
}) {
  return (
    <div className="field">
      <label className="access-check">
        <input
          type="checkbox"
          checked={all}
          onChange={(event) => onAllChange(event.target.checked)}
        />
        All values
      </label>
      <label className="field-label" htmlFor={id}>
        Values
      </label>
      <Input
        id={id}
        value={values}
        disabled={all}
        placeholder={kind?.values[0]}
        {...fieldAccessibility(error, `${id}-hint`)}
        onChange={(event) => onValuesChange(event.target.value)}
      />
      <p className="field-hint" id={`${id}-hint`}>
        {kind
          ? `Available ${kind.scope.replaceAll("_", " ")} values include ${kind.values.join(", ")}.`
          : "Choose a type to see available values."}
      </p>
      <AccessFieldError id={id} error={error} />
    </div>
  );
}

export default function AccessView({
  api,
  canManage,
  allowLocalSubjects,
  onDialogCoverageChange,
}: {
  api: Api;
  /** The identity holds manage_releases. */
  canManage: boolean;
  /** Local fixture role IDs may be named, as well as object IDs. */
  allowLocalSubjects: boolean;
  onDialogCoverageChange: (covered: boolean) => void;
}) {
  const [scopeTypes, setScopeTypes] = useState<GrantableType[]>();
  const [grantType, setGrantType] = useState<string>();
  const [grants, setGrants] = useState<ScopeGrant[]>([]);
  const [applications, setApplications] = useState<CallingApplication[]>([]);
  const [blocks, setBlocks] = useState<CallerBlock[]>([]);
  const [message, setMessage] = useState<Message | null>(null);
  const [refreshFeedback, setRefreshFeedback] = useState<Message | null>(null);
  const [pending, setPending] = useState(false);
  const [fieldIssue, setFieldIssue] = useState<FieldIssue | null>(null);
  const [action, setAction] = useState<Action | null>(null);
  const [accessActionOpen, setAccessActionOpen] = useState(false);
  const returnFocus = useRef<{
    trigger: HTMLButtonElement;
    heading: string;
  } | null>(null);
  const afterDialog = useRef<Message | null>(null);
  const [editAll, setEditAll] = useState(true);
  const [editValues, setEditValues] = useState("");

  // The closing dialog still covers the page until Radix returns focus and clears the action.
  const dialogCoversPage = canManage && action !== null;
  useLayoutEffect(() => {
    if (!dialogCoversPage) return;
    onDialogCoverageChange(true);
    return () => onDialogCoverageChange(false);
  }, [dialogCoversPage, onDialogCoverageChange]);

  useLayoutEffect(() => {
    if (fieldIssue) document.getElementById(fieldIssue.field)?.focus();
  }, [fieldIssue]);

  const issueFor = (field: string) =>
    fieldIssue?.field === field ? fieldIssue : undefined;
  const clearIssue = (field: string) => {
    if (fieldIssue?.field === field) setFieldIssue(null);
  };
  const rejectField = (field: string, text: string) => {
    setMessage(null);
    setFieldIssue({ field, text });
  };

  const reload = useCallback(
    async (announce = false) => {
      try {
        const [g, a, b, offered] = await Promise.all([
          api<ScopeGrant[]>(accessPaths.grants),
          api<CallingApplication[]>(accessPaths.applications),
          api<CallerBlock[]>(accessPaths.blocks),
          api<GrantableType[]>(accessPaths.types),
        ]);
        setScopeTypes(offered);
        // Only auto-select a single type on first load. A refresh that removes
        // the current selection must never retarget the form to another type.
        setGrantType((previous) =>
          previous === undefined && offered.length === 1
            ? offered[0].id
            : offered.some((type) => type.id === previous)
              ? previous
              : "",
        );
        setGrants(g);
        setApplications(a);
        setBlocks(b);
        setRefreshFeedback(
          announce
            ? {
                area: "refresh",
                kind: "done",
                text: "Access records refreshed.",
              }
            : null,
        );
      } catch (error) {
        setRefreshFeedback({
          area: "refresh",
          kind: "error",
          text:
            error instanceof StudioRequestError
              ? error.message
              : "Access records could not be refreshed. Try Refresh again.",
        });
      }
    },
    [api],
  );

  useEffect(() => {
    if (canManage) void reload();
  }, [canManage, reload]);

  const refresh = async () => {
    if (pending) return;
    setPending(true);
    setRefreshFeedback(null);
    await reload(true);
    setPending(false);
  };

  const act = async (
    area: Area,
    done: string,
    change: () => Promise<unknown>,
  ) => {
    if (pending) return;
    setPending(true);
    setMessage(null);
    setFieldIssue(null);
    try {
      await change();
      const success: Message = { area, kind: "done", text: done };
      if (accessActionOpen) {
        await reload();
        afterDialog.current = success;
        setAccessActionOpen(false);
      } else {
        setMessage(success);
        await reload();
      }
    } catch (error) {
      setMessage({
        area: accessActionOpen ? "dialog" : area,
        kind: "error",
        text:
          error instanceof StudioRequestError
            ? error.message
            : "Studio could not confirm the access change. Refresh to check what was saved before trying again.",
      });
    } finally {
      setPending(false);
    }
  };

  const openAction = (
    next: Action,
    trigger: HTMLButtonElement,
    heading: string,
  ) => {
    returnFocus.current = { trigger, heading };
    setMessage(null);
    setFieldIssue(null);
    if (next.kind === "change") {
      setEditAll(next.grant.values.includes("*"));
      setEditValues(
        next.grant.values.filter((value) => value !== "*").join(", "),
      );
    }
    setAction(next);
    setAccessActionOpen(true);
  };

  const submitAction = (event: FormEvent) => {
    event.preventDefault();
    if (pending || !action) return;
    if (action.kind === "remove") {
      void act(action.area, action.done, () => api(action.path, "DELETE"));
      return;
    }
    const values = parseScopeValues(editValues, editAll);
    if (!values.ok) return rejectField("edit-grant-values", values.message);
    const { type_id, subject } = action.grant;
    void act("scope", "Scope grant changed.", () =>
      api(accessPaths.grant(type_id, subject), "PUT", { values: values.value }),
    );
  };

  // Scope grant form.
  const scopeFor = (id: string | undefined) =>
    scopeTypes?.find((type) => type.id === id);
  const [grantSubject, setGrantSubject] = useState("");
  const [grantAll, setGrantAll] = useState(true);
  const [grantValues, setGrantValues] = useState("");
  const submitGrant = (event: FormEvent) => {
    event.preventDefault();
    if (pending || !grantType) return;
    const subject = parseSubject(grantSubject, allowLocalSubjects);
    const values = parseScopeValues(grantValues, grantAll);
    if (!subject.ok) return rejectField("grant-subject", subject.message);
    if (!values.ok) return rejectField("grant-values", values.message);
    void act("scope", "Scope granted.", () =>
      api(accessPaths.grant(grantType, subject.value), "PUT", {
        values: values.value,
      }),
    );
  };

  // Calling application form.
  const [appId, setAppId] = useState("");
  const [appName, setAppName] = useState("");
  const [appWorkflows, setAppWorkflows] = useState("");
  const submitApplication = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const parsed = parseApplication(appId, appName, appWorkflows);
    if (!parsed.ok) return rejectField(parsed.field, parsed.message);
    void act("applications", "Application registered.", () =>
      api(
        accessPaths.application(parsed.value.objectId),
        "PUT",
        parsed.value.body,
      ),
    );
  };

  // Block form.
  const [blockId, setBlockId] = useState("");
  const submitBlock = (event: FormEvent) => {
    event.preventDefault();
    if (pending) return;
    const subject = parseSubject(blockId, allowLocalSubjects);
    if (!subject.ok) return rejectField("block-id", subject.message);
    void act("blocks", "Caller blocked.", () =>
      api(accessPaths.block(subject.value), "PUT"),
    );
  };

  if (!canManage) {
    return (
      <section aria-label="Access">
        <PageHeader title="Access" />
        <p role="alert" className="page-notice">
          Only a release owner manages scopes, calling applications and blocks.
        </p>
      </section>
    );
  }

  return (
    <section className="access-view" aria-labelledby="access-heading">
      <PageHeader
        id="access-heading"
        title={
          <>
            <KeyRound size={18} aria-hidden="true" /> Access
          </>
        }
        description="Rights come from each person's or application's role. Here a release owner decides on which requests they act, which applications may call, and who is stopped at once. Every change is recorded in the audit record. Synthetic data only."
        actions={
          <Button
            variant="outline"
            aria-disabled={pending || undefined}
            onClick={() => void refresh()}
          >
            <RefreshCw size={15} aria-hidden="true" /> Refresh
          </Button>
        }
      />
      <Feedback message={refreshFeedback} area="refresh" />

      <section aria-labelledby="scope-heading" className="access-section">
        <h2 id="scope-heading" tabIndex={-1}>
          <ShieldCheck size={16} aria-hidden="true" /> Scope grants
        </h2>
        <p className="section-description">
          A person with a role and no scope for a type can open its pages and
          sees none of its requests. Values marked unavailable grant no access.
        </p>
        <table className="access-table">
          <caption className="sr-only">Stored scope grants</caption>
          <thead>
            <tr>
              <th scope="col">Person or application</th>
              <th scope="col">Type</th>
              <th scope="col">Values</th>
              <th scope="col">Changed by</th>
              <th scope="col">
                <span className="sr-only">Actions</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {grants.length === 0 ? (
              <tr>
                <td colSpan={5}>No scope has been granted here yet.</td>
              </tr>
            ) : (
              grants.map((grant) => (
                <tr key={`${grant.type_id}.${grant.subject}`}>
                  <td>
                    <code>{grant.subject}</code>
                  </td>
                  <td>{grant.type_id}</td>
                  <td>
                    {grant.scope}:{" "}
                    {describeGrantValues(grant, scopeFor(grant.type_id))}
                  </td>
                  <td>
                    <code>{grant.changed_by}</code>
                  </td>
                  <td>
                    <div className="flex flex-wrap gap-2">
                      {scopeFor(grant.type_id)?.scope === grant.scope && (
                        <Button
                          variant="outline"
                          size="sm"
                          disabled={pending}
                          aria-haspopup="dialog"
                          aria-label={`Change ${grant.type_id} scope for ${grant.subject}`}
                          onClick={(event) =>
                            openAction(
                              { kind: "change", grant },
                              event.currentTarget,
                              "scope-heading",
                            )
                          }
                        >
                          Change
                        </Button>
                      )}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={pending}
                        aria-haspopup="dialog"
                        aria-label={`Remove ${grant.type_id} scope from ${grant.subject}`}
                        onClick={(event) =>
                          openAction(
                            {
                              kind: "remove",
                              area: "scope",
                              title: "Remove scope grant",
                              description: `Remove ${grant.type_id} scope from ${grant.subject}?`,
                              path: accessPaths.grant(
                                grant.type_id,
                                grant.subject,
                              ),
                              done: "Scope removed.",
                            },
                            event.currentTarget,
                            "scope-heading",
                          )
                        }
                      >
                        <Trash2 size={14} aria-hidden="true" /> Remove
                      </Button>
                    </div>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        <form
          className="access-form"
          onSubmit={submitGrant}
          aria-label="Grant a scope"
        >
          <Field label="Type" htmlFor="grant-type">
            <select
              id="grant-type"
              className="studio-input"
              value={grantType ?? ""}
              disabled={!scopeTypes?.length || pending}
              onChange={(event) => {
                setGrantType(event.target.value);
                setGrantValues("");
                setGrantAll(false);
                setMessage((last) => (last?.area === "scope" ? null : last));
                clearIssue("grant-values");
              }}
            >
              {!grantType && (
                <option value="">
                  {!scopeTypes
                    ? "Loading types…"
                    : scopeTypes.length
                      ? "Choose a type"
                      : "No types with a scope to grant"}
                </option>
              )}
              {scopeTypes?.map((type) => (
                <option key={type.id} value={type.id}>
                  {type.label}
                </option>
              ))}
            </select>
          </Field>
          <Field label="Object ID" htmlFor="grant-subject">
            <Input
              id="grant-subject"
              value={grantSubject}
              autoComplete="off"
              spellCheck={false}
              {...fieldAccessibility(issueFor("grant-subject"))}
              onChange={(event) => {
                clearIssue("grant-subject");
                setGrantSubject(event.target.value);
              }}
            />
            <AccessFieldError
              id="grant-subject"
              error={issueFor("grant-subject")}
            />
          </Field>
          <ScopeValuesField
            id="grant-values"
            kind={scopeFor(grantType)}
            all={grantAll}
            values={grantValues}
            error={issueFor("grant-values")}
            onAllChange={(checked) => {
              clearIssue("grant-values");
              setGrantAll(checked);
            }}
            onValuesChange={(values) => {
              clearIssue("grant-values");
              setGrantValues(values);
            }}
          />
          <div className="field">
            <Button
              type="submit"
              disabled={!grantType}
              aria-disabled={pending || undefined}
              aria-describedby="grant-effect"
            >
              Grant scope
            </Button>
            <p id="grant-effect" className="field-hint">
              Grant scope replaces all existing values for this recipient across
              every version of the selected type.
            </p>
          </div>
        </form>
        <Feedback message={message} area="scope" />
      </section>

      <section
        aria-labelledby="applications-heading"
        className="access-section"
      >
        <h2 id="applications-heading" tabIndex={-1}>
          Calling applications
        </h2>
        <p className="section-description">
          A registered application may submit to its workflows and read what it
          submitted, nothing else. Give it a scope above as well. An application
          that is not registered is refused even with a valid token.
        </p>
        <table className="access-table">
          <caption className="sr-only">Registered calling applications</caption>
          <thead>
            <tr>
              <th scope="col">Application</th>
              <th scope="col">Object ID</th>
              <th scope="col">Workflows</th>
              <th scope="col">
                <span className="sr-only">Remove</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {applications.length === 0 ? (
              <tr>
                <td colSpan={4}>No application is registered.</td>
              </tr>
            ) : (
              applications.map((application) => (
                <tr key={application.object_id}>
                  <td>{application.display_name}</td>
                  <td>
                    <code>{application.object_id}</code>
                  </td>
                  <td>{application.workflow_ids.join(", ")}</td>
                  <td>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={pending}
                      aria-haspopup="dialog"
                      aria-label={`Remove ${application.display_name}`}
                      onClick={(event) =>
                        openAction(
                          {
                            kind: "remove",
                            area: "applications",
                            title: "Remove calling application",
                            description: `Remove ${application.display_name} from the registered calling applications?`,
                            path: accessPaths.application(
                              application.object_id,
                            ),
                            done: "Application removed.",
                          },
                          event.currentTarget,
                          "applications-heading",
                        )
                      }
                    >
                      <Trash2 size={14} aria-hidden="true" /> Remove
                    </Button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        <form
          className="access-form"
          onSubmit={submitApplication}
          aria-label="Register an application"
        >
          <Field label="Object ID" htmlFor="app-id">
            <Input
              id="app-id"
              value={appId}
              autoComplete="off"
              spellCheck={false}
              {...fieldAccessibility(issueFor("app-id"))}
              onChange={(event) => {
                clearIssue("app-id");
                setAppId(event.target.value);
              }}
            />
            <AccessFieldError id="app-id" error={issueFor("app-id")} />
          </Field>
          <Field label="Display name" htmlFor="app-name">
            <Input
              id="app-name"
              value={appName}
              {...fieldAccessibility(issueFor("app-name"))}
              onChange={(event) => {
                clearIssue("app-name");
                setAppName(event.target.value);
              }}
            />
            <AccessFieldError id="app-name" error={issueFor("app-name")} />
          </Field>
          <Field label="Workflow IDs" htmlFor="app-workflows">
            <Input
              id="app-workflows"
              value={appWorkflows}
              spellCheck={false}
              {...fieldAccessibility(
                issueFor("app-workflows"),
                "app-workflows-hint",
              )}
              onChange={(event) => {
                clearIssue("app-workflows");
                setAppWorkflows(event.target.value);
              }}
            />
            <p className="field-hint" id="app-workflows-hint">
              Separate with commas.
            </p>
            <AccessFieldError
              id="app-workflows"
              error={issueFor("app-workflows")}
            />
          </Field>
          <Button type="submit" aria-disabled={pending || undefined}>
            Register application
          </Button>
        </form>
        <Feedback message={message} area="applications" />
      </section>

      <section aria-labelledby="blocks-heading" className="access-section">
        <h2 id="blocks-heading" tabIndex={-1}>
          <Ban size={16} aria-hidden="true" /> Blocks
        </h2>
        <p className="section-description">
          A blocked person or application is refused on their next request, and
          a run resumed for them is refused too. Without a block, a removed role
          stops working when the current token expires, about an hour later.
        </p>
        <table className="access-table">
          <caption className="sr-only">Blocked callers</caption>
          <thead>
            <tr>
              <th scope="col">Object ID</th>
              <th scope="col">Blocked by</th>
              <th scope="col">
                <span className="sr-only">Unblock</span>
              </th>
            </tr>
          </thead>
          <tbody>
            {blocks.length === 0 ? (
              <tr>
                <td colSpan={3}>Nobody is blocked.</td>
              </tr>
            ) : (
              blocks.map((block) => (
                <tr key={block.object_id}>
                  <td>
                    <code>{block.object_id}</code>
                  </td>
                  <td>
                    <code>{block.changed_by}</code>
                  </td>
                  <td>
                    <Button
                      variant="outline"
                      size="sm"
                      disabled={pending}
                      aria-haspopup="dialog"
                      aria-label={`Unblock ${block.object_id}`}
                      onClick={(event) =>
                        openAction(
                          {
                            kind: "remove",
                            area: "blocks",
                            title: "Unblock caller",
                            description: `Unblock ${block.object_id}?`,
                            path: accessPaths.block(block.object_id),
                            done: "Caller unblocked.",
                          },
                          event.currentTarget,
                          "blocks-heading",
                        )
                      }
                    >
                      Unblock
                    </Button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>
        <form
          className="access-form"
          onSubmit={submitBlock}
          aria-label="Block a caller"
        >
          <Field label="Object ID" htmlFor="block-id">
            <Input
              id="block-id"
              value={blockId}
              autoComplete="off"
              spellCheck={false}
              {...fieldAccessibility(issueFor("block-id"))}
              onChange={(event) => {
                clearIssue("block-id");
                setBlockId(event.target.value);
              }}
            />
            <AccessFieldError id="block-id" error={issueFor("block-id")} />
          </Field>
          <Button
            type="submit"
            variant="destructive"
            aria-disabled={pending || undefined}
          >
            Block caller
          </Button>
        </form>
        <Feedback message={message} area="blocks" />
      </section>
      <Dialog
        open={accessActionOpen}
        onOpenChange={(open) => {
          if (!open && !pending) setAccessActionOpen(false);
        }}
      >
        <DialogContent
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            setAction(null);
            const focus = returnFocus.current;
            returnFocus.current = null;
            if (focus) {
              const target =
                focus.trigger.isConnected && !focus.trigger.disabled
                  ? focus.trigger
                  : document.getElementById(focus.heading);
              target?.focus();
            }
            if (afterDialog.current) {
              setMessage(afterDialog.current);
              afterDialog.current = null;
            }
          }}
        >
          {action && (
            <>
              <DialogHeader>
                <DialogTitle>
                  {action.kind === "change"
                    ? "Change scope grant"
                    : action.title}
                </DialogTitle>
                <DialogDescription>
                  {action.kind === "change"
                    ? `Change ${action.grant.type_id} scope for ${action.grant.subject}.`
                    : action.description}
                </DialogDescription>
              </DialogHeader>
              <form className="grid gap-3" onSubmit={submitAction}>
                {action.kind === "change" && (
                  <ScopeValuesField
                    id="edit-grant-values"
                    kind={scopeFor(action.grant.type_id)}
                    all={editAll}
                    values={editValues}
                    error={issueFor("edit-grant-values")}
                    onAllChange={(checked) => {
                      clearIssue("edit-grant-values");
                      setEditAll(checked);
                    }}
                    onValuesChange={(values) => {
                      clearIssue("edit-grant-values");
                      setEditValues(values);
                    }}
                  />
                )}
                <Feedback message={message} area="dialog" />
                <DialogFooter>
                  <DialogClose asChild>
                    <Button
                      type="button"
                      variant="outline"
                      aria-disabled={pending || undefined}
                    >
                      Cancel
                    </Button>
                  </DialogClose>
                  <Button
                    type="submit"
                    aria-disabled={pending || undefined}
                    variant={
                      action.kind === "remove" && action.area !== "blocks"
                        ? "destructive"
                        : "default"
                    }
                  >
                    {action.kind === "change"
                      ? "Save scope grant"
                      : action.title}
                  </Button>
                </DialogFooter>
              </form>
            </>
          )}
        </DialogContent>
      </Dialog>
    </section>
  );
}
