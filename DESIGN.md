---
version: alpha
name: Workflow Studio
description: A compact visual workflow editor with a readable trail from each run to its saved evidence.
theme-default: dark
colors:
  primary: "#262626"
  primary-hover: "#383838"
  primary-press: "#171717"
  foreground: "#1f1f1f"
  background: "#f5f5f5"
  surface: "#ffffff"
  chrome: "#fafafa"
  muted: "#5e5e5e"
  border: "#e3e3e3"
  input-border: "#7d7d7d"
  subtle: "#efefef"
  hover: "#ebebeb"
  pressed: "#e0e0e0"
  selected: "#eaf2ff"
  selected-border: "#a8c1ea"
  selected-ink: "#214e95"
  focus: "#2a60bc"
  canvas: "#f2f2f2"
  canvas-dot: "#cccccc"
  graph-line: "#6e6e6e"
  success: "#226348"
  success-surface: "#eff8f2"
  danger: "#a42f3f"
  danger-surface: "#fcf1f3"
  warning: "#80551a"
  warning-surface: "#fdf6e8"
  category-api: "#355b92"
  category-api-surface: "#eef3fc"
  category-data: "#366561"
  category-data-surface: "#edf5f4"
  category-model: "#624597"
  category-model-surface: "#f2edfb"
  category-condition: "#7b561c"
  category-condition-surface: "#fbf3e4"
  category-review: "#8a4165"
  category-review-surface: "#faeef5"
  category-publish: "#4d596d"
  category-publish-surface: "#edf0f6"
  scrollbar-thumb: "#8f8f8f"
  scrollbar-track: "#f2f2f2"
  scrollbar-hover: "#6b6b6b"
  scrollbar-active: "#545454"
  on-primary: "#ffffff"
  on-danger: "#ffffff"
  action: "#2a60bc"
  action-hover: "#24529f"
  action-press: "#1e4687"
  on-action: "#ffffff"
  surface-raised: "#ffffff"
  node-border: "#c4c4c4"
colors-dark:
  primary: "#f5f5f5"
  primary-hover: "#e2e2e2"
  primary-press: "#cfcfcf"
  foreground: "#f5f5f5"
  background: "#171717"
  surface: "#262626"
  chrome: "#262626"
  muted: "#b8b8b8"
  border: "#2e2e2e"
  input-border: "#7a7a7a"
  subtle: "#2b2b2b"
  hover: "#303030"
  pressed: "#383838"
  selected: "#1d2b40"
  selected-border: "#5b8fe0"
  selected-ink: "#b8d3ff"
  focus: "#6aa5ff"
  canvas: "#171717"
  canvas-dot: "#3d3d3d"
  graph-line: "#7a7a7a"
  success: "#5fc98f"
  success-surface: "#15301f"
  danger: "#ff8f99"
  danger-surface: "#3a1a1f"
  warning: "#e6b45c"
  warning-surface: "#33260c"
  category-api: "#82b1f5"
  category-api-surface: "#1c2a40"
  category-data: "#5ccab9"
  category-data-surface: "#16302d"
  category-model: "#ac9df8"
  category-model-surface: "#272243"
  category-condition: "#e3b565"
  category-condition-surface: "#33280f"
  category-review: "#f092bb"
  category-review-surface: "#3a1d2b"
  category-publish: "#aab5c7"
  category-publish-surface: "#2a303a"
  scrollbar-thumb: "#5c5c5c"
  scrollbar-track: "#1e1e1e"
  scrollbar-hover: "#767676"
  scrollbar-active: "#8c8c8c"
  on-primary: "#171717"
  on-danger: "#1f0d10"
  action: "#2d6bd6"
  action-hover: "#3170d8"
  action-press: "#2862c4"
  on-action: "#ffffff"
  surface-raised: "#2b2b2b"
  node-border: "#4a4a4a"
colors-contrast:
  border: "#757575"
  input-border: "#4d4d4d"
  selected-border: "#2a60bc"
  graph-line: "#4d4d4d"
  node-border: "#4d4d4d"
colors-dark-contrast:
  border: "#8a8a8a"
  input-border: "#9e9e9e"
  selected-border: "#6aa5ff"
  graph-line: "#9e9e9e"
  node-border: "#8a8a8a"
effects:
  shadow-control: "0 1px 2px rgb(25 39 62 / 6%)"
  shadow-node: "0 1px 2px rgb(25 39 62 / 6%), 0 4px 10px rgb(25 39 62 / 7%)"
  shadow-floating: "0 2px 6px rgb(25 39 62 / 8%), 0 14px 32px rgb(25 39 62 / 13%)"
  modal-scrim: "rgb(20 30 48 / 38%)"
  modal-scrim-solid: "rgb(20 30 48 / 68%)"
effects-dark:
  shadow-control: "0 1px 2px rgb(0 0 0 / 30%)"
  shadow-node: "0 1px 2px rgb(0 0 0 / 30%)"
  shadow-floating: "0 4px 12px rgb(0 0 0 / 35%), 0 16px 40px rgb(0 0 0 / 45%)"
  modal-scrim: "rgb(0 0 0 / 55%)"
  modal-scrim-solid: "rgb(0 0 0 / 78%)"
typography:
  sans:
    fontFamily: 'system-ui, -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif'
  mono:
    fontFamily: '"SFMono-Regular", Consolas, "Liberation Mono", monospace'
  title:
    fontSize: 1.25rem
    fontWeight: 500
    lineHeight: 1.2
    letterSpacing: -0.01em
  section:
    fontSize: 1rem
    fontWeight: 500
    lineHeight: 1.3
    letterSpacing: 0em
  body:
    fontSize: 0.875rem
    fontWeight: 400
    lineHeight: 1.45
    letterSpacing: 0em
  meta:
    fontSize: 0.75rem
    fontWeight: 400
    lineHeight: 1.35
    letterSpacing: 0em
rounded:
  DEFAULT: "0.5rem"
  node: "0.875rem"
  panel: "0.5rem"
spacing:
  control: "0.5rem"
  sidebar: "13rem"
  rail: "3.625rem"
  library: "15rem"
  inspector: "20rem"
  page: "2rem"
  page-narrow: "1rem"
  toolbar-field: "15rem"
components:
  button:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.on-primary}"
    rounded: "{rounded.DEFAULT}"
  hovered-primary:
    backgroundColor: "{colors.primary-hover}"
    textColor: "{colors.on-primary}"
  pressed-primary:
    backgroundColor: "{colors.primary-press}"
    textColor: "{colors.on-primary}"
  action-button:
    backgroundColor: "{colors.action}"
    textColor: "{colors.on-action}"
    rounded: "{rounded.DEFAULT}"
  hovered-action:
    backgroundColor: "{colors.action-hover}"
    textColor: "{colors.on-action}"
  pressed-action:
    backgroundColor: "{colors.action-press}"
    textColor: "{colors.on-action}"
  danger-button:
    backgroundColor: "{colors.danger}"
    textColor: "{colors.on-danger}"
  pressed-control:
    backgroundColor: "{colors.pressed}"
    textColor: "{colors.foreground}"
  node:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.node}"
  node-outline:
    backgroundColor: "{colors.node-border}"
  outline-button:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.foreground}"
  hovered-control:
    backgroundColor: "{colors.hover}"
    textColor: "{colors.foreground}"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.foreground}"
  input-outline:
    backgroundColor: "{colors.input-border}"
  focus-outline:
    backgroundColor: "{colors.focus}"
  selected-row:
    backgroundColor: "{colors.selected}"
    textColor: "{colors.selected-ink}"
  selection-border:
    backgroundColor: "{colors.selected-border}"
  chrome:
    backgroundColor: "{colors.chrome}"
    textColor: "{colors.foreground}"
  code-block:
    backgroundColor: "{colors.chrome}"
    textColor: "{colors.foreground}"
  workspace:
    backgroundColor: "{colors.background}"
    textColor: "{colors.foreground}"
  secondary-control:
    backgroundColor: "{colors.subtle}"
    textColor: "{colors.foreground}"
  caption:
    textColor: "{colors.muted}"
  separator:
    backgroundColor: "{colors.border}"
  complete:
    backgroundColor: "{colors.success-surface}"
    textColor: "{colors.success}"
  error:
    textColor: "{colors.danger}"
    backgroundColor: "{colors.danger-surface}"
  pending:
    textColor: "{colors.warning}"
    backgroundColor: "{colors.warning-surface}"
  canvas:
    backgroundColor: "{colors.canvas}"
  canvas-dot:
    backgroundColor: "{colors.canvas-dot}"
  graph-line:
    backgroundColor: "{colors.graph-line}"
  api-category:
    backgroundColor: "{colors.category-api-surface}"
    textColor: "{colors.category-api}"
  data-category:
    backgroundColor: "{colors.category-data-surface}"
    textColor: "{colors.category-data}"
  model-category:
    backgroundColor: "{colors.category-model-surface}"
    textColor: "{colors.category-model}"
  condition-category:
    backgroundColor: "{colors.category-condition-surface}"
    textColor: "{colors.category-condition}"
  review-category:
    backgroundColor: "{colors.category-review-surface}"
    textColor: "{colors.category-review}"
  publish-category:
    backgroundColor: "{colors.category-publish-surface}"
    textColor: "{colors.category-publish}"
  scrollbar:
    backgroundColor: "{colors.scrollbar-track}"
  scrollbar-thumb:
    backgroundColor: "{colors.scrollbar-thumb}"
  hovered-scrollbar-thumb:
    backgroundColor: "{colors.scrollbar-hover}"
  active-scrollbar-thumb:
    backgroundColor: "{colors.scrollbar-active}"
---

# Workflow Studio design

## Overview

Workflow Studio is an English-language, local workbench for composing workflows, testing them with synthetic inputs, and inspecting committed evidence. The canvas is the primary work surface. Run history and Review inbox surface the same workflow names, run IDs, decision state, and evidence that the runtime records. Show timestamps in UTC.

`DESIGN.md` owns the tokens above. `scripts/design_tokens.py` generates `studio-ui/src/tokens.css`, and its `--check` mode fails when that file is stale. The Tailwind adapter and application stylesheet consume those variables. `UX-CONTRACT.md` owns behavior and recovery.

There are two themes. `colors` and `colors-dark` name the same colours, `effects` and `effects-dark` the same shadows and scrims, and `colors-contrast` and `colors-dark-contrast` the outlines that increased contrast strengthens. These theme maps extend the format and are read only by the generator. The `theme-default` theme sits on the page root; the other applies when the root carries its `data-theme` value, or `data-theme="system"` while the operating system asks for that scheme. Every pair of text and ground, and every control boundary, meets WCAG AA in both themes; `studio_tests/test_design_tokens.py` lists the pairs.

The generated API reference and guides use the same colours, the system font and the four type roles, and keep their own structure and text. Each builder carries a literal copy of what the generator's `page_tokens()` derives from these tokens, so the image builds the pages without `DESIGN.md`; `studio_tests/test_generated_page_palette.py` fails when a copy differs from `DESIGN.md`, and holds the pages to legible text in both schemes. They do not follow the Studio's theme choice: they are dark, the default theme, unless the operating system asks for light, and increased contrast strengthens their outlines in the same way.

## Colors

The default theme is dark: a neutral ladder of page and canvas, then chrome and cards, then raised nodes, active navigation and table headers, separated by 1px hairlines rather than shadows. The light theme follows the same ladder in neutral grays, with white editing and reading surfaces. A person chooses Dark, Light or Match system from the sidebar; only a choice other than Dark is kept, in that browser. The change applies at once, with transitions held off for that one style pass: easing between two inverted palettes would pass through text too faint to read. In both themes the canvas carries a low-contrast dot grid to establish the boundary of the workflow, and React Flow's own parts draw from the same tokens. Primary actions use the strongest neutral: charcoal in light, near-white in dark. Navigation, the active node, selected runs and packets, and keyboard focus use a restrained blue. Category color lives in the icon tile and small category label. Outcome colors accompany explicit text or icons.

## Typography

Use the local system sans-serif with automatic optical sizing and local monospace for code, contracts, and evidence identifiers. Four type roles carry every size: a 20px page title at medium weight with slightly tightened tracking, 16px sections, 14px body for rows, controls, node names and descriptions, and 12px meta for IDs, timestamps, captions and category labels. Each role has its own leading, tight on the title and looser on body. Weights are regular (400) and medium (500); only the brand wordmark and step numbers use 600. Tracking is the font's own except on the title. Use sentence case for controls and headings. `studio-ui/tests/type-scale.test.mjs` holds the stylesheets and components to this scale.

## Layout

A 208px sidebar at the window's left carries Workflow Studio and its collapse toggle, New workflow or Browse rules, the labeled views (Builder, Run history, Review inbox and API & SDK, and by role Releases, Audit record and Access), then the synthetic environment, the identity and the theme. It is one solid chrome surface with a hairline edge; nothing sits above the page, and the sidebar does not repeat the page's name. Collapsed, it is the 58px rail of the same icons in the same places, each name shown beside its icon on hover and focus; it collapses by itself at 1020px and below, and its width eases over 200ms, at once under reduced motion. The open workflow's context lives in the page instead. In Builder the workflow title, its version badge and the Build, Test and Submit steps share one slim row, the steps drawn as one divided strip, and a general workflow's draft actions end that row; API & SDK opens with a row naming the workflow, its version and the same actions, above its heading; both rows wrap within the page at narrow widths. The pricing canvas below the Builder row takes the window's height less the rows above it, between the block palette and the blocks list. The general builder's 240px library and 320px inspector flank its canvas. The dot grid, a solid zoom pill floating at the canvas's lower left, and stable node frames keep the graph readable while panning and dragging. An exit with nothing connected shows a small "+" on a short stub beyond its port. Test run follows the editor in document flow. At narrower widths the inspector moves below the canvas. At 760px and below the sidebar becomes a strip above the single-column workspace, its views labeled. Long configuration and evidence remain reachable through panel or document scrolling.

Every page but Builder sits in one 32px gutter, 16px at 760px and below, and sets no width of its own; lists and tables take the room there is. Each opens with one page header: its only h1, one muted line saying what the page holds, and the page's own actions at the row's end, wrapping at narrow widths. Filters follow on one toolbar row, each at one width (240px for a select) rather than stretched, and Refresh ends that row. Runs and Releases' workflows are low-contrast row cards: the raised surface, a hairline, 8px corners, a fill one step up on hover and the selection's edge and fill when chosen. The Access tables and the Audit record read as tables, with a raised header row, hairline rules and room in each cell; the Audit record's header row is the line saying what the list holds. An empty list shows a centred icon above the words the page already says.

Review inbox pairs the packet list with a proposal reading surface, source evidence disclosures, and a decision form. Run history puts workflow name and run state first and uses the same evidence inspector as Builder. API & SDK groups workflow controls, local code examples, and definition actions with the same form and surface styles. Keep full identifiers and JSON available in context, with wrapping metadata and keyboard-scrollable code blocks.

## Elevation & Depth

Separate adjoining surfaces through tone and a thin border. Graph nodes are flat: a raised fill, a 1.5px outline and no shadow. Reserve shadow for zoom controls, menus, and dialogs. Use solid surfaces for editing, chrome, and overlays with text. A modal uses a dimming scrim to preserve orientation, with a more opaque equivalent for reduced transparency.

## Shapes

Use 8px corners for controls, reading panels, row cards and tables, 14px node corners and full pills for status. Apply compact badges to consequential state and versions. Use a small glyph and text label for node categories.

## Components

Button, Input, Textarea, Badge, Select, Tabs, Dialog and PageHeader are shared primitives. Default controls are 32px tall and small ones 28px. Controls respond immediately to a press, buttons with a slight give to 97% that reduced motion removes, and return to their resting appearance with a short color transition. The active navigation item takes the pressed neutral fill rather than a color. Tabs are segmented inside a panel; a page's own tabs are underlined, the chosen one with a 2px line in the action color and the others muted. Status is a dot and its word in a neutral pill, drawn by the stylesheet on the word's own element, so the dot is never part of the word's text or name; its tone only repeats the word, and forced colors draw it in the text color. Select lists and dialogs grow from the control that opened them, fading in from 97% over 160ms, and leave the same way back to it; reduced motion shows and hides them at once. Keep React Flow's direct manipulation and the keyboard and form alternatives to canvas dragging. Use visible keyboard focus, stable control sizing, 44px touch targets for narrow review actions, and readable disabled controls. Reduced motion keeps static state feedback. Reduced transparency increases the modal scrim opacity. Increased contrast strengthens outlines and selection boundaries independently. Forced colors keep every choice visible in the system's colors: focus rings stay drawn, the selected node, row and tab, a pressed toggle and the chosen theme take the highlight, and a filled button keeps an edge so it still reads as a button. Preserve entered text through validation and request failures.

Provider identity uses the shared `provider-identity.tsx` registry and components.
Official, locally stored Azure Functions and Snowflake SVG assets retain their
proportions and brand colors on neutral icon tiles. Interface actions and workflow
concepts use Lucide SVGs, never emoji. Business action names lead, service names
follow, and synthetic/scripted execution is explicit. Unknown connections remain
neutral APIs; logos never imply a live or available integration. Provider color
must not replace execution status or selection colors.

Execution paths stay quiet by default; selection strengthens the relevant path
using the existing focus color. Connection inspection pairs source and destination
with the branch condition and actual field mappings. It reveals detail without
crowding every line. Keep labels readable, metadata wrap-safe and provider icons
at fixed dimensions. Do not animate edge particles or node geometry. Selection eases
the outline and the connection's colour; a block just added fades in over 160ms, and
reduced motion shows it at once.

The interface icon library is the locally installed Lucide package. The shared
`workflow-icons.tsx` vocabulary maps scripted AI to BrainCircuit, conditions to
Split, saved results to Archive, human review to UserRoundCheck, local APIs to
SquareCode and generic data to Database. Reuse these meanings across the library,
canvas and inspectors. Node glyphs are 24px and sit on the card without a tile, library glyphs 18px and
compact controls 14–16px; Lucide uses a consistent 1.75 stroke. Neutral bordered tiles
separate semantic stroke colors from vendor logos. Icons beside visible text are
decorative and do not change accessible names; essential labels remain visible.

## Do's and Don'ts

- Mark the workspace as local and synthetic and identify scripted AI output where it appears.
- Show committed run state, including queued work and a decision awaiting continuation.
- Keep saved drafts, published versions, and test runs identifiable through their existing labels and IDs.
- Keep fonts, graphics, and application assets local.

### Custom logic and pinned calls

Use the Custom logic glyph in the step library, canvas and authorized receipt
inspector. Place authoring in a wide dialog so a rule can be edited without
compressing the workflow canvas. Use native labeled controls for exact types,
null and absent values. Field, program, example, reference, version and
assistance panels share the existing dialog, tab, field and button treatments.

Present a decision row as a labeled disclosure with its condition and named
output formulas. Keep Otherwise visible as a distinct outcome. Render formula
changes and version comparisons in local scrolling tables. On narrow screens,
stack the field and outcome columns while keeping the controls visible. Place
revision, digest, evaluator and coverage near their corresponding rule or test
result. Show clause evidence only in a permitted receipt or example view.

A workflow does not embed another workflow and has no extension blocks (BU-06),
so the palette offers neither.
