# Keyboard and screen-reader pass: written script (PC-26)

11 December 2026 · Lane 10A · Written against `acb08c8`. **No full pass has been recorded.** This page is the script a person follows with a keyboard and a screen reader. The result table at the end is empty until someone does it. A scoped Orca run is summarised under "Screen-reader evidence so far", and it does not stand in for the table.

The automated accessibility checks (axe scans, the breakage check, the seven views' own browser tests) are separate and run in [the gate](running-the-gate.md). This script does not repeat them. It covers what only a person can judge: whether the order, the names and the announcements make sense.

## Before you start

1. Start a local Studio with `--demo`, as in [`README.md`](../../README.md). It prints six fixture access codes. Keep them out of recordings and notes.
2. Use one browser and one screen reader for the whole pass, and write both down with their versions: for example VoiceOver with Safari, or NVDA with Firefox. Do the keyboard part first with the screen reader off, then repeat the checks marked **SR** with it on.
3. Use a mouse for nothing except to put the pointer out of the way. If you cannot do a step without it, that is a finding.
4. Use a fresh private window for each role. Sign in with **Switch fixture identity**, enter the code and choose **Use fixture identity**.

Keys: **Tab** and **Shift+Tab** move between controls, **Enter** and **Space** activate, **Esc** closes a dialog, arrow keys move inside a list, a menu or a canvas. Say which key you pressed when you record a finding.

## Which role sees which route

The navigation, named **Workspace views**, shows only the routes a role may use. Check that each role sees exactly its row.

| Route (address) | Builder `#/` | Run history `#/runs` | Review inbox `#/reviews` | API & SDK `#/api` | Releases `#/releases` | Audit record `#/audit` | Access `#/access` |
|---|---|---|---|---|---|---|---|
| Developer, Analyst | yes | yes | yes | yes | yes | no | no |
| Rule owner, Requester, Reviewer | yes | yes | yes | yes | no | no | no |
| Release owner | yes | yes | yes | yes | yes | yes | yes |

At `acb08c8`, a local Studio showed these rows. The Auditor is not one of the six `--demo` codes, so the Audit record is walked as the Release owner, who also holds the right to read it.

## Start of every walk: the skip link

Do this once for each role, on a freshly loaded page, before the route checks. Note the address in the browser bar first.

1. Press **Tab** once. Focus lands on a link named **Skip to main content**, before the navigation. It shows a visible focus ring. (SR) It is read as a link with that name.
2. Press **Enter**. Focus moves into the main region, which is named after the route you are on. The address in the browser bar does not change.
3. Press **Tab**. The next stop is the first control inside the main region, not the navigation.

## Every route: the same checks

Do these on each route in the order given below. They are the ones a person notices first.

1. **Reach it by keyboard.** Tab to its button in **Workspace views**, press **Enter**. The button is announced with its name (SR) and shows a visible focus ring. The button for the route you are on is announced as current (SR).
2. **Where focus is.** Right after **Enter** on the route's button, focus is on the page title, the one level-1 heading, and the address in the browser bar becomes that route's address. Then press **Tab** five times and write down the first five stops: the first stop is inside the main region. Focus must never disappear, jump to the top of the page unannounced, or get stuck. **Shift+Tab** must walk back the same way. A page that is read or refreshed by itself must not move focus: that is checked under **Audit record**.
3. **Headings (SR).** Open the headings list. There is one level-1 heading, and it names the route (on Builder it is the workflow's name), with sub-sections below it in order. Write down the title the screen reader gives. The main region is also named after the route.
4. **Landmarks (SR).** The page has a navigation named **Workspace views** and one main region. Jump between landmarks and confirm you can reach the main region without tabbing through the whole navigation.
5. **Every control has a name (SR).** A control read as "button" or "edit text" with nothing else is a finding. Write down the control and the screen.
6. **Status and errors (SR).** Do the route's one action below. The result, a refusal or an empty state is announced without you moving focus to it, and reads in plain words.
7. **Zoom and width.** At 200% zoom and in a 390-pixel-wide window, the route still works by keyboard and nothing is cut off or needs sideways scrolling.

## The seven routes

### 1. Builder (`#/`)

Role: Analyst. Do this three times: the pricing builder, the supplier builder and the sales movers builder. Choose each in **New workflow**.

- Open **New workflow** by keyboard. A dialog opens, focus moves into it, **Tab** stays inside it, and **Esc** closes it and returns focus to **New workflow**.

**Pricing builder** (**Open pricing canvas**):

- Tab to the **Builder view** group. It holds two buttons, **Canvas** and **Block list**, and the one in use is announced as pressed (SR).
- Add a block with a button named like `Add Condition`. Choose **Block list**. The canvas goes away and the list stays.
- Under the heading **Blocks on the canvas**, each block is a button named after the block, with " · 1 problem" after it when the server has marked one. Choose a block. Its **Block settings** open, with **Block name**, **Apply settings** and **Remove block**.
- With two or more blocks, find the **Connect this block** group with **From** (only where the block has more than one way out), **To** and **Connect**, and the list named `Connections from this block` with a button like `Remove connection to Choose a review route` for each. Make one connection and remove one. A refusal is announced and names the block.
- Choose **Remove block**. Focus returns to the heading **Blocks on the canvas**, not to the top of the page.

**Supplier and sales movers builders** (**Create draft**):

- Each block has a group named for it, such as `Connections from Read the supplier registry`, headed **Leads to**. Walk the groups with **Tab**.
- Choose the button named like `Remove connection to Choose a review route`. Focus lands on the box named like `Connect Read the supplier registry to`, and the removed connection is gone from the list.
- In that box, choose a block with the arrow keys, starting from **Choose a block**. **Connect** stays disabled until you choose. Choose **Connect**. Focus returns to the same box, the new connection is listed, and the change is announced (SR).
- Where a block has more than one way out, a second box, **Way out**, picks which. None of the supplier or sales movers blocks seen in the comparison had one, so this is read from the code and not run.
- Say what you could not do without a pointer.

### 2. Run history (`#/runs`)

Role: Requester or Analyst. A list of runs, and a run's details.

- Move through the list of runs by keyboard. Each run is one stop and is announced with its workflow, run ID, version and status.
- Open one run. Its detail appears, and you can get back to the list without a pointer.
- **Action to try:** choose **Refresh**. "Loading runs…" and, for an empty list, "No runs in this list" are announced.

### 3. Review inbox (`#/reviews`)

Roles: Requester submits one request first, then Reviewer reads it.

- Tab to a waiting packet and open it. Focus moves into the packet or its heading.
- Read the packet by heading. For a sales movers packet, **Exact value as recorded** opens with **Enter** or **Space**.
- **Action to try:** choose **Return packet** with the **Decision reason** empty. The refusal "Enter a reason before recording a decision." is announced and focus returns to the reason box.

### 4. API & SDK (`#/api`)

Role: Developer or Analyst. Workflow settings, SDK examples, API reference, guides.

- Tab through **Integrate this workflow**, **Open standalone reference**, **Browse and search API endpoints** and the two guide links. Links that open a new tab say so in their name (SR).
- **Action to try:** open **Browse and search API endpoints**, type in **Search API endpoints**, and hear the count of matching endpoints without moving focus.
- Choose **Copy example** on one example. "Copied." or the fallback message is announced.

### 5. Releases (`#/releases`)

Roles: Release owner, and Developer or Analyst for the empty state.

- Walk the headings **Releases** and **Certification**. As Analyst, with nothing submitted, an empty state is read, and **Tab** does not leave you in a dead end.
- **Action to try (Release owner):** in the list of versions, reach the buttons a version offers (**Activate**, **Decline**, **Suspend**, **Restore**, **Retire**; a version offers only those its state allows) by keyboard. Choose **Activate** on a submitted version. The result is announced and the version's state changes in the list.

### 6. Audit record (`#/audit`)

Role: Release owner.

- Reach **Verify chain**, the **Actor** field, **Filter**, **Older** and the two date-and-time fields by keyboard. A date-and-time field can be filled with the keyboard alone.
- **Reading must not take focus.** Click nowhere. Tab to **Actor**, type a few letters, and press **Enter**, which asks the Studio to read the list again. Focus stays in **Actor** and the letters you typed are still there. If focus jumps to the top of the page or the text is cleared, that is a finding.
- **Action to try:** choose **Verify chain**. The outcome is announced, and a failure says what failed.

### 7. Access (`#/access`)

Role: Release owner.

- Walk **Scope grants**, **Calling applications** and **Blocks**. Each remove button is named like `Remove pricing-review scope from developer`, with the type and the person it applies to (SR).
- **Action to try:** choose **Refresh**. Removing a grant asks for no more than one extra confirmation, and the result is announced.

## What a role without the right sees

As Requester, then as Analyst, type each of these addresses into the browser bar and press **Enter**: `#/audit`, `#/access`, `#/releases`. For each, write down what is on screen, what the screen reader announces, and whether any figure or record is shown that the role should not read. The navigation must not offer a route the role has no right to, and must not mark one as current. Expected, where the role has no right: `#/audit` says "Your role cannot read the audit record.", and `#/access` says "Only a release owner manages scopes, calling applications and blocks.", each with no list or table. The Requester's `#/releases` shows its page title and the message "Your role cannot manage releases.", with no version list and no **Activate** button. The Analyst may use Releases, so it is marked current there. A record or a control the role should not have is a finding.

## Observed with the shared navigation fix

On 11 December 2026 a headless run drove the keyboard only through a local Studio built from `a666371` with `1e518d4` (shared workspace navigation) and `8d11a86` (the Block list). It is not a screen-reader pass and does not say what any screen reader says. A person must still confirm each item, and the results table below is for their findings, not these.

- First **Tab** on a loaded page reached **Skip to main content** for the Release owner, the Analyst and the Requester. **Enter** put focus in the main region, named **Review inbox** on that page, and the address stayed `#/reviews`. The next **Tab** went to **Review status**, the first control in the main region.
- After **Enter** on each route's button, the address was that route's address, the navigation marked that route as current, there was one level-1 heading, the main region had the route's name, and focus was on the heading. The headings were `Service response brief` (Builder, the workflow's name), **Run history**, **Review inbox**, **API & SDK**, **Releases**, **Audit record** and **Access**. The next **Tab** went inside the main region, except for the Analyst on Releases, where the next stop was the page body because the empty page has no control.
- Audit record, as the Release owner: with focus in **Actor**, typing and pressing **Enter** left focus in **Actor** and the text `synthetic` still there. The buttons were **Verify chain**, **Filter** and **Older**.
- Analyst and Requester, typed addresses: `#/audit` showed "Your role cannot read the audit record." with no level-1 heading and no route marked current. `#/access` showed the level-1 heading **Access** and "Only a release owner manages scopes, calling applications and blocks." with no route marked current. The Requester's `#/releases` showed **Releases** and no route marked current. That was the state when this run was made. On `ea78721` the page shows the message "Your role cannot manage releases." and no version list, which a keyboard-only headless run at that revision confirmed. The Requester's `#/access` still shows only the role message.

## Recorded at the base before the navigation fix (11 December 2026, `acb08c8`)

These were the observations before `1e518d4`, kept so a regression can be recognised. They no longer describe the current screens.

- After **Enter** on a route's button, focus stayed on that button, in every route.
- The page heading was inconsistent. Run history and Releases had a page-level heading with their own name. On Builder the title was the workflow's name. On Access it was **Builder**, with **Access** as a sub-heading. On Audit record there was only a sub-heading.
- There was no "skip to main content" link.
- A role without the right, such as the Requester, who typed `#/access` or `#/releases` saw the route's headings, and the navigation marked no route as current.

## What the Builder's names were when this script was last compared

Compared on 11 December 2026 with a headless keyboard run of a local Studio built from `acb08c8` with `8d11a86` (the pricing **Block list** and the typed connection focus). The run drove the keyboard only, and it is not a screen-reader pass.

- Pricing: **Canvas** and **Block list** under **Builder view**, pressed state `false` and `true` after choosing **Block list**, no canvas shown then, the heading **Blocks on the canvas**, one button per block, **Block name**, **Apply settings**, **Remove block**, and focus on the heading after **Remove block**.
- Supplier and sales movers: four groups each named like `Connections from Read the supplier registry`, headed **Leads to**, a `Remove connection to …` button, and the box `Connect … to` with **Choose a block** and the next blocks. After removing a connection and after **Connect**, focus was on that box.

## Screen-reader evidence so far

This section records what a tester has already seen with a real screen reader, so that the person doing the pass above does not start blind. It is **scoped** evidence from one tool, and it is not a pass: the results table below stays blank until a person does this script and writes in it, and nothing here says the Studio meets WCAG.

Orca 48.1 was used on 11 December 2026. The main run was on the Studio at `2087cd6`, and later checks used the revisions named in the table below. Each run's own record is held outside this repository, so each row says which revision it was seen on.

| Area | What was seen | State |
|---|---|---|
| Sign-in, skip link, headings list, landmarks list, navigation buttons | The first Tab reached the skip link and was read as a link. The headings list and the landmarks list opened and could be walked. The seven navigation buttons were reached in order and read by name | Worked in the run |
| 200% zoom, at `2087cd6` | The browser's own zoom was raised step by step to 200%. At 200% the navigation was walked backwards from the page to **Builder** on Builder, Run history, Review inbox, API & SDK, Releases and Audit record. Access was not part of this walk | Reached by keyboard. Whether each screen stays usable at 200% is for the person doing the pass |
| 390 pixels wide, at `2087cd6` | The same navigation walk was made at 390 pixels on the same six routes | The pricing Builder release panel overflowed in this run. The other routes were not reported as issues |
| Pricing release panel reflow, at `1df0e58` | Headless Chromium tested **Release for activation** at 390 and 320 CSS pixels with long, persisted synthetic case names. All evidence stayed visible. Tab reached the version picker, **Activate**, and **Suspend version** | This check covered the pricing release panel. At 320 pixels, **Passed** can wrap under **Result** without clipping |
| Changed source values in a pricing version 2 packet, at `7cf242a` | The original run read the **Changed source values** table row by row. In the later replay, the stale heading gave the decision restriction and **Check for refreshed evidence**. An unchanged refresh reported that the evidence was current once. After a refused approval, Orca dispatched the focused **Source evidence changed** heading and its before and current values once. The Analyst and Release Owner received a content-free outline | **Approving** followed the changed values by 14 ms. The generic refusal was visible and silent in this capture. The speech log records dispatch. Read the table to verify both values |
| Superseded pricing approval replay, at `5cc6845` | A real 409 moved focus to **Source evidence changed**. Orca presented the unsaved approval and both prices once, then the refusal. Speech Dispatcher recorded both messages completing in order with audio captured at a null sink. There was no trailing “Approving” or “Returning” during the uninterrupted replay | This was one headless Orca replay with a synthetic request. The AT-SPI trace supplied the wording because the DOM capture corrupted text. Human listening remains in the result record below |
| Choosing a workflow on Releases | Choosing a workflow worked. The summary of its versions that is spoken after the choice was heard in 1 of 3 trials by the release owner at `274a173`, and in 3 of 3 by an independent tester at `4b9241f4`. The same version facts are also spoken when the workflow's button takes focus | The spoken summary after the choice is intermittent. If you do not hear it, say so, and read the version rows or the focused button |
| Requester typing `#/access` or `#/releases`, then reloading | The first run showed the Requester more than the role should read. Later, Orca spoke the denial on a direct entry and on a reload, and the first Tab reached **Skip to main content**. Access was seen at `4a9c1bec`. Releases was seen at `4b9241f4`, with no release data read. `4b9241f4` has the same interface and server source as `ea78721` | Fixed, and seen with Orca at those revisions. See "What a role without the right sees" |
| Heading order and the wordiness of choosers | Heading order and the length of what a chooser reads out were reported as minor observations | Scoped limits, not blockers |

What is still for a person: every route and role in the script above, with a screen reader on, written in the table below. Orca on Linux is one screen reader. The script also asks for one on the platform a tester actually uses, such as VoiceOver or NVDA.

## Result record

One row per route and per role. Leave blank what was not done. Keep the screen reader's own words for anything that read badly.

| Date | Build | Browser and screen reader | Route | Role | Keyboard only | Screen reader | What happened | Finding and disposition |
|---|---|---|---|---|---|---|---|---|
| | | | Builder | | | | | |
| | | | Run history | | | | | |
| | | | Review inbox | | | | | |
| | | | API & SDK | | | | | |
| | | | Releases | | | | | |
| | | | Audit record | | | | | |
| | | | Access | | | | | |

A route passes only when a person has done every check above on it, with a screen reader on, and written that in this table. Until then PC-26's hand pass is not done.
