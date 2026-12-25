# Design system

The web UI in `frontend/src` runs in the browser and inside the desktop app. It follows
Apple's [Human Interface Guidelines](https://developer.apple.com/design/human-interface-guidelines/)
for macOS conventions and WCAG 2.2 AA everywhere. This page is the contract for anyone
changing the UI. The `apple-design` skill in `.agents/skills/` reviews changes against it.

## Point of view

ALP is a quiet, native-feeling workspace. One element carries the brand: the cyan of the app
icon. Cyan means **primary action, selection or live activity**, and nothing else. Status uses
its own colours, and everything else is neutral.

The composer is the one raised surface of a chat: it holds the text, the model that will read
it and the way to send it. Keep everything around it flat and quiet.

Don't add glows, gradient text, background grids, drifting or blinking decoration, or a card
grid with identical shadows. If a visual choice has no reason rooted in ALP, leave it out.

## Tokens

Tokens are CSS variables in `src/index.css`, defined once for light (`:root`) and once for
dark (`:root.dark`). `src/lib/theme.ts` always writes a resolved `light` or `dark` class to
`<html>`, including for the "System" setting, so the tokens and Tailwind's `dark:` variant
always agree. `prefers-contrast: more` (macOS Increase Contrast) strengthens text, borders and
the accent.

Text and controls meet WCAG 2.2 AA on every background they sit on:

| Token | Light | Dark | Contrast (light / dark) |
|---|---|---|---|
| `--color-text` on `--color-bg` | `#1d1d1f` on `#ffffff` | `#f5f5f7` on `#1a1a1c` | 16.8 / 16.0 |
| `--color-text-secondary` on `--color-bg` | `#4b4b52` | `#b8b8c0` | 8.7 / 8.8 |
| `--color-text-tertiary` on `--color-bg` | `#66666d` | `#9a9aa3` | 5.7 / 6.2 |
| `--color-text-tertiary` on `--color-bg-tertiary` | on `#ebebef` | on `#2c2c30` | 4.8 / 5.0 |
| `--color-accent` on `--color-bg` | `#0e7490` | `#3fc8e4` | 5.4 / 8.8 |
| `--color-on-accent` on `--color-accent` | `#ffffff` | `#0b1215` | 5.4 / 9.5 |
| `--color-error` on `--color-bg` | `#b42318` | `#ff7a70` | 6.6 / 6.8 |
| `--color-success` on `--color-bg` | `#15803d` | `#4ade80` | 5.0 / 10.0 |
| `--color-warning` on `--color-bg` | `#a15c07` | `#f5b14a` | 5.2 / 9.3 |
| `--color-input-border` on `--color-bg` (WCAG 1.4.11) | `#8a8a90` | `#7a7a82` | 3.4 / 4.1 |

Change a colour only with its new contrast figures, and update this table.

## Utilities

`index.css` maps the tokens to Tailwind utilities. Use these classes, not inline
`style={{ color: 'var(--…)' }}` objects, so hover, focus and dark variants work without
JavaScript.

| Purpose | Classes |
|---|---|
| Backgrounds | `bg-canvas`, `bg-elevated` (popovers, cards), `bg-chrome` (sidebar), `bg-fill-1` (hover), `bg-fill-2` (selected or pressed) |
| Text | `text-fg`, `text-fg-2`, `text-fg-3` |
| Borders | `border-line`, `border-line-subtle`, `border-line-strong` (form fields) |
| Brand | `bg-tint`, `hover:bg-tint-hover`, `text-tint`, `bg-tint-soft`, `text-on-tint` |
| Status | `text-danger`, `text-positive`, `text-caution`, `text-agent` and their `bg-*/10` tints |
| Elevation | `shadow-raised`, `shadow-overlay` |
| Type | `text-footnote` (11 px, the smallest size), `text-callout` (13 px), `text-sm` for body, `text-title` (15 px) for toolbar titles, `.prose` for answers |
| Groups | `.panel` (one card), `.inset-list` (rows or cells on one surface, with hairlines between them) |
| Glass | `glass` (toolbars), `glass-chrome` (the sidebar and the system panel over a narrow window) |

`cn()` in `src/lib/utils.ts` registers `footnote`, `callout` and `title` with tailwind-merge as font
sizes, so `cn('text-footnote', 'text-fg-2')` keeps both classes. Add any new size there too.

## Layout

- **Toolbar.** Every view starts with the `Toolbar` from `src/components/Page.tsx`: one title,
  which is the view's only `h1`, then its actions. Use `Page` for a view that scrolls as a
  whole, with `width="narrow"` for forms and reading, and `BackButton` as `leading` in a detail
  view. The title is the name the sidebar shows.
- **Floating chrome.** The sidebar and the system panel are inset, rounded panels. The approvals
  bell stays in the top corner, and `Toolbar` keeps both top corners free.
- **Glass is for this layer only.** Content scrolls beneath a toolbar, so the toolbar is glass.
  Messages, cards and lists are not. Both utilities turn opaque with
  `prefers-reduced-transparency`, `prefers-contrast: more` and `forced-colors`.
- **One current row.** The sidebar marks one row at a time: the section on screen, or the open
  chat.
- **Lists before cards.** Several items of one kind are an `.inset-list`, not a grid of cards.
  Cards are for items with their own actions and state, such as agents.
- **Empty views** use `EmptyState`: an icon, what belongs here and the action that starts it.

## Components

`src/components/ui` wraps Base UI primitives in the tokens:

- `Button`: `default` is the brand action. Use at most one or two per view. Buttons with text
  are capsules and fields are rounded rectangles, so the two never look alike. Icon buttons are
  rounded squares.
- A native `<select>` is drawn as a pop-up button by a base rule in `index.css`. Don't style its
  arrow again.
- `Dialog`, and `ConfirmDialog` for irreversible actions.
- `Input`, `Select`, `Tooltip` (500 ms delay) and `Kbd`.

`src/lib/platform.ts` writes shortcuts per platform: `shortcutLabel('K')` is "⌘K" on macOS and
"Ctrl+K" elsewhere.

## Rules

- **Focus.** Every control shows a focus ring. `:focus-visible` draws a 2 px accent outline
  globally. If you add `outline-none`, replace it with `focus-visible:ring-2
  focus-visible:ring-ring`.
- **Names.** Icon-only buttons have an `aria-label`. A `title` alone is not enough.
- **Hidden controls.** Controls revealed on hover also appear on keyboard focus
  (`group-focus-within:opacity-100`) and on touch screens (`[@media(hover:none)]:opacity-100`).
  Collapsed regions get `inert` so they leave the tab order.
- **Colour is never the only signal.** Pair it with a label, an icon or text.
- **A warning is a warning.** `Notice` with `tone="caution"` is for something wrong or risky. A
  normal state, such as not being signed in as the operator, is `neutral`.
- **Destructive actions.**
  - An irreversible action, such as deleting a model or an agent, gets a `ConfirmDialog`.
    Focus starts on Cancel, and the confirm button names the action ("Delete Model").
  - A reversible action happens at once and offers Undo in a toast, as deleting a chat does.
    Toasts appear at the top centre, below the toolbar, so they never cover the composer.
  - Never use `window.alert` or `window.confirm`.
- **One primary action.** A view has at most one or two `default` buttons. Repeated row
  actions, such as Sync Now on every connector, use `outline`. An empty state that offers
  the primary action hides the same button in the page header.
- **Streaming.** Announce the start and the end of a reply through a polite live region,
  never every token. Stop is always available: the stop button, Esc in the composer, or ⌘.
- **Motion.** Motion must have a purpose. `prefers-reduced-motion` stops decorative
  animation globally, `motion` components follow `MotionConfig reducedMotion="user"`, and
  spinners slow down instead of stopping.
- **Copy.**
  - Title Case for buttons, tabs, menu items and dialog titles. Sentence case for everything
    else.
  - Buttons name what they do ("Save Key", not "Submit").
  - Errors say what went wrong and how to fix it, without apologising.
  - Use the "…" character in progress labels ("Saving…").
- **AI transparency.**
  - Every answer shows the engine and model that produced it.
  - The model picker says where a model runs, using `describeModelHost()` in
    `src/lib/model-location.ts`. It never claims more than the server reports: a model is
    "Local" only when `GET /v1/models` gives it `location: "local"`. Anything else is shown
    as "Cloud". The UI doesn't infer the location from `owned_by` or the model ID.
  - Cloud models are labelled as sending messages to their provider.
