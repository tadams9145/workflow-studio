# Studio interaction contract

## Redesigned workspace navigation

The precision workspace uses compact workflow actions, a labeled sidebar that collapses
to an icon rail, a collapsible step library and step inspector, and an expandable Test
run panel. These are presentation controls: collapsing a panel does not publish, submit a run,
discard inputs or alter server authority. Clicking or adding a step opens its
configuration. The narrow-screen editor stacks its panels while review and result
content remains reachable in normal document flow.

The visual system applies immediate press feedback without submitting on pointer
down, consistent spatial grouping and local system typography. React Flow owns
graph manipulation; visual feedback does not delay or lock input. Reduced motion,
reduced transparency and increased contrast are independent user preferences.
Reduced motion stills every transition, including a button's give under the pointer;
under forced colours every focus ring, selection, pressed toggle and the chosen theme
stays visible in the system's colours.
The Studio opens in the dark theme. The sidebar's Theme radios offer Dark, Light and
Match system as one Tab stop moved by arrow keys; a choice other than Dark is kept in
this browser's storage under `workflow-studio.theme`, and choosing Dark removes it, so
a browser that never chose keeps nothing.
The sidebar holds, top to bottom and in Tab order after the skip link, the brand and
its collapse toggle, New workflow or Browse rules, the workspace views, then the
environment, the signed-in role, Sign out or Switch fixture identity, and the Theme
radios. It shows the views only beside a page that has them, and nothing sits above
the page. Collapsed, it shows icons only, keeps every control's name for assistive
technology and shows the name beside its icon on hover and keyboard focus. A collapsed
sidebar is kept in this browser's storage under `workflow-studio.sidebar`, and
expanding removes it. At 1020px and below it shows collapsed whatever was chosen, and
at 760px and below it is a strip above the page with its views labeled.
Run history, Review inbox, Releases, Audit record, Access and API & SDK each open with
one page header: the page's only h1, which navigation focuses as before, one line saying
what the page holds, and the page's own action at the row's end. Filters sit on a
toolbar row below it and Refresh ends that row; Tab order follows reading order. A
status reads as a dot and its word. The dot is drawn by the stylesheet, so a row's text
and a status's accessible name are the word alone. Select lists and dialogs open from
the control that opened them and close back to it, at once under reduced motion; focus
moves into and out of them as before.
Solid panel surfaces preserve legibility. No preference changes workflow state,
permissions, entered text, request keys or the selected published version.
Workspace navigation returns to the top of the selected view. Opening a run from
Review inbox focuses the Run history heading after that requested run loads.
Ordinary refresh and polling do not move focus. Crossing the 480px canvas-width
threshold fits the graph to the available workspace; ordinary dragging and zooming
remain under React Flow's control. This reframing does not edit node positions.
The pricing canvas opens at a readable size. A review too wide to read at 75%
opens at its first block instead of shrinking, and adding a block does not refit
the view. A block chosen from the block list, added, or marked by a check is
brought into view without changing the zoom. Fit workflow to canvas still shows
the whole review on request. None of this edits node positions. The pricing
canvas keeps one height, set by the window rather than by its content, so the picture
takes most of the window: choosing a block lengthens its settings, not the picture.
Beside the pricing canvas's Build heading, a few words say where the draft stands
with the server: not checked, accepted, a number of problems, or not checked since
the last change. They are plain text; the live region below still announces each
check. Problems the server placed on blocks are also listed once above the canvas,
each named by its block. Choosing one selects that block and leaves focus on the list.
Above the pricing canvas, on the row of the workflow title and its version at desktop
widths and below it when narrower, three steps (Build, Test, Submit) each carry a few words
repeating what the page already says: whether the draft is saved, how the example
cases stand, and what Submit still needs. A step whose part of the page is on screen
is a button that scrolls there and focuses its heading; the others are text. The
steps report only. They do not gate anything and are not announced. Submit names a
version only when the server's record of the newest version carries this exact saved
draft and this confirmation; until that has been read, or when it cannot be, the step
says so and does not call the draft ready.
The pricing canvas keeps its 25 most recent edits. Undo and Redo step through them
one edit at a time, by button or by Control or Command with Z (Shift for redo) or
with Y, announce the step in the canvas's status region, and leave focus on the
button used. In a text field those keystrokes belong to the field. A step marks the
draft unsaved, even when it returns the review to what was saved.
The builder for every other certified type shows a picture of the draft's blocks
above its block list. The picture is an illustration of the list and nothing more:
it reads as one image whose words name every block and where it leads, it points to
the list, and nothing in it takes focus, the pointer or a tab stop. Blocks are drawn
where the type places them and cannot be moved. Below 48rem the picture is not shown.
On the pricing canvas, a selected block with an exit that leads nowhere offers "Add
the next block" in its settings: choose the exit and the block, and one action places
the block, connects the exit to it, selects it and moves focus to its settings
heading. It is one edit, so one Undo takes back both. The server judges the result as
it judges a block placed and connected by hand. On the canvas, each such exit carries a
"+" beside its port, named for the block and the exit. It selects the block, chooses
that exit in "Add the next block" and moves focus to the block to add; it adds nothing
itself. Read-only pictures carry no "+".
Dragging selects a step without opening a hidden inspector or changing panel
geometry. Pointer-rate positions live inside WorkflowCanvas; release commits all
moved positions as one local edit and one Undo entry. Keyboard movement commits
through the same edit guard. A concurrent status update retains an active drag's
position. Finished positions, Undo and loaded workflows reconcile from the draft.

The review inbox stays mounted after its first visit for the current fixture
identity. Switching workspace views retains the selected packet, reason and pending
request keys, invalidates freshness while hidden, and refreshes on return. A
successful refresh can discover an already committed decision; that outcome is
displayed rather than offering another decision. Identity changes reset the inbox.
Only a locally acknowledged decision moves focus to its recorded-outcome heading.
Refresh does not steal keyboard focus. The server remains the permission authority.

Sources: the user's synthetic/offline experiment request; `packages/workflow-studio-server/src/workflow_studio_server/contracts.py`, `validation.py`, `runtime.py`, and `api.py`.

| Capability | Canonical owner | Source of truth | Allowed variants | Verification |
|---|---|---|---|---|
| Form | shared Input/Textarea and Field | studio contracts | operation / node / run | browser journey and API tests |
| Select/Listbox | shadcn Select (authored) | DESIGN.md | binding / connection / scenario | open popup, keyboard, narrow browser |
| Scrollbar | global styles.css | DESIGN.md | panel / document | browser inspection |
| Toast | page status region | API outcomes | success / error | browser journey |
| CRUD | App workflow actions | revisioned draft API | save / duplicate / publish | conflict and validation tests |

Save retains the editor and commits a revision. Publish saves first, validates on the server and creates an immutable version. Moving/editing nodes invalidates the current publish selection; runs always use a named published version. Browser state never authorizes execution. Undo reverses local edits; it does not undo runs or publication. Node deletion is reversible with Undo.

The operation catalog has a draft/approved lifecycle; the demo operator can approve local synthetic fixtures. This does not model enterprise separation of duties. Auth is a temporary, same-origin, local demo session. Team scope comes from the server session. No route accepts a caller-provided team. Real identity and credential management are out of scope.

The editor retains a request key for the same published version and input text until it receives a run response. Changing the input and restoring it still allows replay while the editor stays open. Each deliberate run after a successful response gets a new key. After a lost response, history remains available and the editor waits for an explicit retry. Server errors are bounded and user-entered text never becomes error diagnostics.

AI output is a labelled draft annotation. It cannot drive source arguments or branch decisions. Legacy saved results retain pending review. Schema v3 review workflows save an approved result only after an independent decision. No external posting controls exist. History and receipts are scoped to the workspace and show only synthetic declared fields. Lists are bounded to 100 records; catalog search is local with an immediate clear action.

Initial load and API actions show honest pending state; failure leaves entered data intact. Unsaved changes are retained during panel switches and guarded on page unload. A second window's revision conflict is shown without overwriting either draft. All visible times use UTC. Layout and graph changes use a single undo history; dynamic requests use a shared busy guard and never display stale receipts after switching runs.

No-results, empty history, API unavailable, invalid graph, successful run, alternate branch and blocked run are deliberate states. Native selects are not used. Node and edge drag is supplemented by add/remove and connection controls. Tab/Arrow/Escape behavior comes from maintained UI primitives. Mobile has a full-width canvas followed by configuration and results; controls remain reachable without horizontal document overflow.

Milestone 1 uses the shared SDK contracts in `packages/workflow-studio-sdk/src/workflow_studio_sdk/`.
Import is owned by the API & SDK flow using the shared Dialog, Field, Textarea and
status/error components. Check import previews the exact text on the server; editing
that text invalidates the preview. Import creates a new draft and never overwrites
existing workflows or different operation versions. New operations remain draft;
matching operations retain their existing status. Failures preserve the text. The
dialog restores focus to Import workflow on close, and its actions remain reachable
on narrow screens. Import and bundle export are disabled while the current draft is
unsaved, with a visible explanation. The shared busy guard prevents duplicate actions.

Bundle export reads the saved workflow, its pinned-by-ID operation definitions and
saved scenarios. A scenario is retained after edits and may then fail; the editor
never updates expected results to make a test pass. A bundle has an integrity digest,
not an approval or publisher signature. Plain workflow JSON remains a separate export.
Nested field mappings use explicit path segments; whole arrays and objects can be
mapped, and object results render as JSON. Receipt provenance shows the complete path.
The service-specific scenario selector appears only for workflows with the service
case input; other workflows have a Use example inputs action and editable JSON.

SDK 0.5 examples use the same local controls and code surfaces. Python and TypeScript
tabs offer a copy action with announced success or a selectable-text fallback.
Execution snippets require an explicitly selected published release for the current
workflow; unsaved edits hide those snippets. Release inputs come from a separate
consumer file, never from an unrelated or newer draft. Definition examples identify
their save revision and publish the returned revision. They do not execute a draft.
The caller retains the release, input file and request key across uncertain outcomes.
Waiting or observation stops at independent review; examples never auto-approve.
Starter commands describe the optional developer runtime and disposable test workspace.

Milestone 2A adds Queue durable run in the existing run panel. It shares revisioned
publication, input validation, the busy guard and request-key preservation with
synchronous execution. A 202 acknowledgement means saved/queued, never completed.
The shared RunInspector owns queued/running/recovering/completed/blocked labels,
read-only execution events and Refresh run status in builder and history. Status
polling is bounded, ignores responses for a previously selected run, and stops on
error. It never resubmits work. Returning through history uses persisted run IDs.
When polling reaches a terminal status, that run's acceptance notice gives way
to its completed or blocked status. The next step and restart guidance appear
only while the run is active.
Uncertain outcomes direct the user to inspect retained evidence before starting a
new run. Recovery needs the same saved workspace; temporary workspace deletion is
not disguised as durability. DESIGN.md tokens and shared controls remain unchanged.

Milestone 2B adds a Review node and workspace-wide Review inbox using shared Button,
Textarea, Badge, Dialog and Field components. The Review node maps the exact proposal;
its Approved edge leads to a result with identical bindings. Rejection ends the run.
The page's heading identifies the review workspace and the sidebar the current synthetic
identity; neither names an unrelated selected authoring draft. The open workflow's version
and draft actions belong to Builder and API & SDK, on the row that opens each page, not to
the sidebar. Approve/reject requires a reason; invalid input
retains text and focuses the field. An immutable packet displays source origins,
expiry, release/digest and API-readable receipts. Decision acknowledgement and run
completion are separate states. All JSON scroll regions are keyboard focusable.

ReviewInbox owns selection/loading/empty/failure/decision state. Refresh failure
keeps the reason and disables decisions until a successful refresh. A lost response
keeps a key for the same packet/action/reason; retry is explicit, never automatic.
RunInspector adds awaiting review and rejected without implying a saved result or
active worker. The synthetic identity Dialog masks codes, allows explicit reveal,
and clears on close/success. Author, reviewer and observer grants are server-owned;
role hints and disabled controls improve clarity and never authorize a decision.
Role switching is disabled while a draft is unsaved. Fixture codes are process-only;
restart reloads session state while retaining run/packet/receipt identity.

Verification: `studio_tests/test_reviews.py`, installed consumers in
`examples/human_approval/`, `scripts/approval_demo.py` and
`scripts/approval_browser_check.mjs`. The browser rehearsal covers restart, exact
proposal/source evidence, author/observer denial, lost acknowledgements, failed
refresh, reason validation, keyboard rejection and 390px layout with local axe scans.
The existing Studio/foundation/durable browser rehearsals remain regression gates.

## Provider identity and connection inspection

`provider-identity.tsx` owns presentation of exact connection identifiers from the
operation catalog. Azure Functions and Snowflake identities represent local fixture
adapters, not external sessions. Scripted models and synthetic APIs remain local.
Unknown identifiers never inherit a cloud provider. Filters include only providers
present in the current catalog and remain local presentation state; filtering never
changes the workflow. Clearing filters/search restores the library immediately.

Execution-edge inspection is read-only and available through canvas selection and
an authored Select in the inspector. Highlighting/inspecting does not edit the
workflow or change Undo history. Details derive source, destination, branch and
field mappings from the current draft. A field binding may reference a different
upstream step or run input; absence of a direct mapping on an execution edge is
shown honestly. Existing connection creation/removal retains its edit guards.

Receipt/provider identity must be backed by immutable recorded data. Existing
receipts contain origin categories but no historical connection identifier; keep
generic source-origin presentation rather than inferring a provider from mutable
catalog entries, operation names or current workflow selection.

## Developer navigation

The workspace router owns hash parsing and browser history. Builder links use
`#/workflows/WORKFLOW_ID`, Run history uses `#/runs/RUN_ID` with optional
`?step=NODE_ID`, and Review inbox uses `#/reviews/REVIEW_ID`. Collection views
remain available from the sidebar's views. IDs must match the domain format before
a detail request is made. Saved workflows, runs, receipts and packets use their
existing read and team authorization; missing and unauthorized records share an
unavailable state. An executed step's link identifies a recorded node, and a
receipt opens only if that run records one for the step.

The Builder retains its unsaved draft when opening runs, reviews or API & SDK.
A link to another workflow waits until the current draft is saved; the link's
recovery action returns to that draft. Review reasons and decision replay keys
are scoped to the packet and current fixture identity and survive Back/Forward.
A decision requires fresh packet data. Navigating and reading details never
submit work or record decisions.

## Integration workbench

API & SDK uses the shared authored Select, Button, Field, Textarea and code
surface. The workbench starts without a selected version and verifies the
selected immutable release contract before enabling project export or run
submission. Release version, ID and digest stay visible. A later draft edit
cannot change the selected published release or its generated files.

Download project packages the read-only integration response files into a
single ZIP, preserving each path and UTF-8 file byte. Python and TypeScript
use the same server generators as the offline projects. Submit integration run
explicitly queues the selected release using the existing durable submission
endpoint. The response viewer identifies the last accepted response and links
to its persisted run. A read-only fixture can export projects.

Input text and uncertain requests remain in memory for the current fixture
identity and published release while the user navigates. An uncertain response
directs the user to Run history and leaves a replay action for the identical
release, input text and request key. Editing does not submit. No action
automatically replays, cancels, approves or saves a request.

## Offline API reference

API & SDK includes a read-only endpoint browser and a link to the bundled
standalone reference. Both use the same OpenAPI artifact from the runtime build.
The Studio browser loads the local artifact on first expansion, retains the
query across workspace navigation, and offers immediate clear and retry actions.
Search uses endpoint methods, paths, summaries, and referenced schema names.
Endpoint disclosures show request and response declarations, including any
referenced local definitions. Looking up an endpoint never calls it.
The standalone reference and the guides wear the Studio's colours and type but do not
follow the sidebar's Theme choice: they open dark and turn light only when the
operating system asks for light.

## Visual input authoring

New workflow opens the shared dialog from Builder or API & SDK. Create draft
submits revision 0 through the revisioned workflow API and opens the saved draft
in Builder. The initial editable Save result step satisfies the required first
step. The author maps fields and connects steps before publishing. A failed save
keeps the submitted name, ID and description in the dialog.

Edit workflow inputs opens the shared dialog from the canvas toolbar or Workflow
inputs in API & SDK. Field names, types and required status use shared form
controls. Advanced schema JSON supports nested properties, array items, nullable
values, formats, enums and array limits. Apply validates both the schema and the
example and records a single draft edit. Save draft persists that edit. The Test
run panel loads the applied example only through Use example inputs, preserving
any independently entered run input text.

Unapplied text survives closing and reopening the dialog and switching workspace
views. Apply or discard before switching workflows, importing a replacement draft
or switching fixture identities. Publication waits for unapplied edits to be
resolved. Removed or renamed mapped fields and inaccessible nested paths are
listed with their step and target field. Authors can close the dialog and repair
the mappings in Builder, then resume the input edit. No binding, scenario, run or
example value is rewritten automatically. Closing restores focus to the trigger.

## Finance Desk release visibility

The Desk release overview reads `/desk/releases` for the signed-in fixture
identity. It shows the active release for new requests and exposes the identifiers
of retained releases in a native disclosure. Publishing in Studio makes a version
available for explicit operator adoption at Desk startup. Refresh queue rechecks
the active release and preserves the open assessment, focus, review drafts and
retry keys. A failed refresh marks same-identity release data as last checked.
Expired or unauthorized sessions clear inaccessible release data.

The Desk records the active release when it admits a new request or reassessment.
The confirmation displays the verified release version when available. The server
owns selection and admission. Queue rows and assessment history display each
record's persisted release version. Assessment details show that version and its
immutable ID and digest even while the original acknowledgement is unknown.
Replaying a persisted intent uses its original key and release. Reassessment starts
a new linked intent. Review, source evidence, execution diagnostics and publication
receipts retain their existing controls and meaning.

## Finance ACR business workspace

The Desk selects its legacy or business workspace from the current server
session. The business workspace shows its active release and uses bounded case
and assessment lists. Search and queue filters stay local. Case and assessment
links use the business hash route. Refreshes and active-run status checks read
saved state and retain the selected record, entered text and keyboard focus.

A specialist explicitly saves a structured dossier and then requests an
assessment for its saved generation. Loading the fictional example explicitly
sets the source timestamp and document header to the current UTC second. Other
refreshes and submissions preserve entered source times. Document text, change
lines and decimal inputs follow the bounded demo contract. Missing prices remain
blank in the form and render as Missing in evidence. Closing a changed dossier
requires confirmation. A material update requires a reason and confirmation
that the old generation loses current eligibility.

The case header shows source freshness, assessment state and the current
published disposition independently. Historical generations and immutable
assessment records remain openable. Case and release data that fail to refresh
are last checked. Current independent review requires a fresh case and exact
packet. The Desk ages source freshness against the server response time and demo
policy while a case stays open. When the cutoff is reached, or the server time is
unavailable, protected actions require a current source check. The reason stays
scoped to that packet and identity. The UI labels approval of a business return
and rejection of an assessment separately.
The case can keep an earlier approved disposition while a newer assessment is
rejected. Source citations expose the document ID, line and digest, alongside
server-calculated amounts and demo rule IDs. Saved local dispositions retain
claim and result identity. Studio packet and run views show the same generation,
findings and local disposition concepts using existing review and run controls.

Uncertain actions show explicit original-request replay. Refresh reads durable
intents and decisions. Replay sends the original packet or payload and key.
Only the server can decide whether a saved acknowledgement is still current.
Fixture identity changes clear browser-held text and pending-request state.

Desk 0.3.1 freezes dossier editing while its save is pending, preserving the exact
submitted values for failure and original-request recovery. Closing an unchanged
editor returns focus to its initiating control or the case heading. Scrollable
timelines have named keyboard focus targets. Actual focus behavior remains a
browser verification criterion.

Read responses belong to the currently bound case or assessment. Navigation during
a mutation retains the user's latest selection; an older acknowledgement may
refresh the current view but cannot restore a previous selection or cancel a new
selection's read through a stale URL. Receipts and diagnostics clear on explicit
access denial, and last-checked evidence is labelled after transient read failure.
Review controls also require a successfully refreshed policy grant for the current
subject, division and configured approval level, including review of a business
return and replay. The server remains the decision authority.

The downstream panel records synthetic source events with explicit event ID,
revision, sequence, timestamp and reported status. It shows source time and
receipt time separately. A status from a superseded generation is historical
even when both generations share the same source revision. An expired cursor
offers an explicit read-only snapshot reconciliation that refreshes the case.
The simulator accepts another report after the reconciled event page and case
snapshot agree. Case assignment is a supervisor action over the server's demo
role and division list. Age is displayed as last reported. SLA and risk remain
unconfigured. All Desk actions use existing buttons, disclosures and dialogs.

Starting a simulator event draft pins its displayed default sequence, source
revision and case generation. A later snapshot change preserves the draft and
requires explicit use of the current case context before a new dispatch. Typed
sequence/revision values are never silently replaced. Confirmation rechecks the
loaded context; exact original-request recovery keeps its original payload.

## Custom logic authoring and reuse

Open Custom logic from the Builder library. Choose a published version or
create a workflow-private rule. Choose support queue and Division probe are
explicit synthetic templates with independent expected examples. Under Fields,
declare inputs and outputs, including whether an input is required and whether
it accepts null. Under Program, edit derived values, final output formulas and
decision rows. The formula dialog offers a visual expression tree and parsed
formula text. Entered text stays in the dialog while the server parses it, and
switching to the builder reconciles the two views. Applying or cancelling a
formula returns focus to its trigger. The decision table checks all ordinary
rows and uses Otherwise when none matches. Moving a valid constant into a table copies it to each row with distinct
expression IDs. A table output can move to a common formula when every row
and Otherwise provide the same valid constant.
Removing a table requires an explicit confirmation.

Examples keep submitted inputs, expectations and actual execution separate.
Authors can enter expected input or evaluation errors, try a new input and
review coverage plus the analyzer result for the exact saved revision.
Changed or removed saved expectations require a reason. Editing a draft
clears its test result and any analyzer acknowledgement. A revision conflict
keeps the local draft open. An uncertain save or publication requires an
explicit check of the retained record before retrying. Lost access clears
protected rule previews and disables their actions.

Publish a workflow-private version, or explicitly save visibility as shared and
test and publish again. Choose an exact version in Builder and map the node's
inputs. The selected rule is pinned when the workflow draft is saved, and the
workflow has its own publication action. The version chooser compares expected
examples and displays authorized usage. An author can also run both frozen
versions on every retained baseline input, including removed examples. The
results show both program digests and the retained cases digest. To demonstrate adoption, use v1 in two
workflows and change Ticket intake alone to v2. Changing a pin requires
behavioral review even when the declared fields match.

Reference rows have typed declared fields and a distinct revision. Assistance
presents CSV, JSON table and spreadsheet formula sources with explicit
mapping. AI-assisted rule writing is out of Release 1 (PR-05). Preview page shows
changed or removed formulas in derived values, ordinary rows, Otherwise and
final outputs. Authors can test the current draft and proposal with the same
independent examples. Applying a proposal preserves those expectations and
returns to Program for editing. Qualification requires a separate save and
server test. Exported logic bundles import as drafts. Qualify pinned rules
shows test results and any digest-bound acknowledgements before publication.

A workflow does not embed another workflow and has no extension blocks (BU-06).
The run inspector
shows successful and failed logic receipts with pinned evaluator, clause IDs
and selected row, subject to evidence access.

In API & SDK, choose a published v2 release to inspect its pinned rule
identity and view the generated Python or TypeScript source. Studio verifies
the release and both copies of the consumer lock before offering the project.
The code preview uses the files included in the download.

Browser qualification covers 1440×900, 1280×800 and 390×844 authoring, keyboard
and focus behavior, contained overflow and axe results. Static component
checks do not establish these outcomes.
