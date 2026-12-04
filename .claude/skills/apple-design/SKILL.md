---
name: apple-design
description: >-
  Reviews or improves the ALP desktop app (Tauri 2 on macOS) and the web UI in frontend/src
  against Apple's Human Interface Guidelines, WCAG 2.2 AA accessibility and a design-craft lens.
  Use when the user shares screenshots, mockups or UI code and wants feedback. Also use when they
  ask whether a screen feels native on macOS, or ask for a design review, an accessibility audit,
  a dark-mode check, better copy, or a "less generic" look.
---

# Apple design review for ALP

Review with two lenses at once:

- **Platform reviewer.** Knows the HIG and keeps the app honest to macOS and the web.
- **Studio design lead.** Keeps the app from looking like every other generated chat UI.

Every review carries both lenses. The guidelines are design principles here, not Swift APIs.
Translate Apple's vocabulary to React, CSS and Tauri, and never water the principle down.

## What you are reviewing

- **Web UI** in `frontend/src`:
  - React 19 with Tailwind CSS 4.
  - Base UI primitives wrapped in `src/components/ui` (button, dialog, input, select, tooltip,
    sonner).
  - Theme tokens are CSS variables in `src/index.css`, with light, `.dark` and
    `prefers-color-scheme` variants.
  - Lucide icons, the `motion` library and the Geist variable font.
- **Where it runs.** The same UI runs in two places, so WCAG applies everywhere and macOS
  conventions apply inside the desktop app:
  - in a browser, as a PWA served by `alp serve`
  - inside the Tauri desktop app
- **Desktop shell** in `frontend/src-tauri`:
  - One `main` window: 1280×800, minimum 900×600, native decorations.
  - A tray icon and its menu.
  - A global-shortcut overlay window (`src/overlay.html`).
  - Notifications, autostart and the updater.
  - Window and menu code lives in `src/lib.rs`.
- **Product.** An AI assistant: chat with streaming answers, agents, tool approvals
  (`ApprovalBell`), dashboards and charts, memory and data sources, and first-run setup
  (`SetupScreen`, `InferenceSourceSetup`, `OptInModal`).

## Sources: read before you cite

Each guideline is a page at `https://developer.apple.com/design/human-interface-guidelines/<slug>`.
Open the page before citing it, and quote the heading you rely on, as in `buttons › Best
practices`. If no page covers a point, label it as your judgment. Never invent a guideline.
Apple revises pages often, so do not review from memory.

**Always load:** `accessibility`, `layout`, `typography`, `color`, `dark-mode` and
`designing-for-macos`.

**Then load 3 to 6 pages for what is on screen:**

| On screen | Pages |
|---|---|
| Sidebar, navigation, toolbars | `sidebars`, `toolbars`, `split-views`, `searching` |
| Buttons, menus, command palette | `buttons`, `menus`, `context-menus`, `the-menu-bar`, `keyboards` |
| Dialogs, sheets, alerts, toasts | `modality`, `sheets`, `alerts`, `popovers`, `feedback` |
| Forms and settings | `entering-data`, `text-fields`, `toggles`, `pickers`, `settings` |
| Lists, chat transcript, cards | `lists-and-tables`, `collections`, `scroll-views`, `labels` |
| Loading, streaming, errors, empty states | `loading`, `progress-indicators`, `feedback`, `writing` |
| First run, consent, permissions | `onboarding`, `launching`, `privacy`, `managing-accounts` |
| Blur, translucency, glass | `materials` (and Apple's Liquid Glass guidance) |
| Icons, app icon, tray icon | `icons`, `sf-symbols`, `app-icons` |
| Motion | `motion` |
| Charts and dashboards | `charting-data`, `charts` |
| AI features | `generative-ai`, `machine-learning` |
| Windows, overlay, notifications | `windows`, `notifications`, `focus-and-selection`, `pointing-devices` |
| Brand expression | `branding`, `design-principles` |

For web accessibility, cite WCAG 2.2 success criteria by number, such as `1.4.3 Contrast
(Minimum)`.

## Review process

### 1. Establish context

Pin down these points before judging. Infer what you can, and ask only when the answer would
change the review.

- **Surface.** Desktop app, browser, or both.
- **Artifact.** Code, a screenshot or a description. Say what it can and cannot prove. Compute
  contrast from real color values, not from a JPEG.
- **Thesis.** The screen's single job, and the one thing it should be remembered by.
- **Goal.** A full audit, a specific worry, or a direction for improvement.

### 2. Use Apple's design principles as the first filter

Ask one question for each principle:

| Principle | Question |
|---|---|
| Purpose | What is the screen for? |
| Agency | Can people skip, undo and recover? |
| Responsibility | Are data use and AI actions transparent? |
| Familiarity | Does it match platform patterns? |
| Flexibility | Does it hold up at every size, input method and text size? |
| Simplicity | Has every element earned its place? |
| Craft | Is it finished? |
| Delight | Is there a feeling, without decoration for its own sake? |

A screen that fails a principle has a bigger problem than any single guideline it breaks.

### 3. Audit through five lenses, in order

**Lens 1: Accessibility. Failures are Critical.**

- **Contrast:**
  - Body text needs 4.5:1.
  - Large text needs 3:1. Large means 24 px or more, or 18.66 px or more in bold.
  - UI components and focus indicators need 3:1 (WCAG 1.4.11).
  - Show the numbers.
- **Type:**
  - macOS body text defaults to 13 pt, with a 10 pt minimum. Avoid thin weights at small
    sizes.
  - In CSS, text must survive 200% zoom (WCAG 1.4.4) and text spacing overrides (1.4.12).
- **Targets:**
  - macOS controls default to about 28 pt, with a 20 pt minimum.
  - Web pointer targets need at least 24×24 CSS px (WCAG 2.5.8).
- **Keyboard:**
  - Everything works from the keyboard.
  - Focus is always visible (2.4.7) and never hidden behind sticky headers (2.4.11).
  - Dialogs trap focus and return it when they close.
  - Escape closes the overlay and dialogs.
- **Meaning:**
  - Nothing is conveyed by color alone.
  - Icon-only buttons have an accessible name.
  - Streaming chat output is announced politely (`aria-live="polite"`), not on every token.
- **Preferences:** honor `prefers-reduced-motion`, `prefers-reduced-transparency`,
  `prefers-contrast` and `forced-colors`.

**Lens 2: Platform conventions. Failures are usually High.**

- **Menus and commands:**
  - Every command is reachable from a menu or the command palette.
  - Standard shortcuts behave as expected: Cmd on macOS, Ctrl elsewhere.
  - Copy, Paste, Undo and Select All work in every text field. On macOS this depends on the
    app menu having an Edit menu. Verify it, don't assume it.
- **Settings:**
  - Settings open with Cmd-, (Cmd-Comma) on macOS.
  - They hold general, infrequently changed options, not primary workflows.
- **Windows:**
  - Windows resize fluidly down to the minimum size.
  - Never keep critical information in a bottom bar.
  - Native traffic lights stay unobstructed. A custom title bar must keep a drag region.
- **Tray:** the menu-bar icon is a monochrome template image that adapts to light and dark
  menu bars.
- **Notifications:** ask for permission in context, with an honest reason, never at launch.
- **Appearance:**
  - Light and dark follow the system by default.
  - Glass, blur or `backdrop-filter` belongs only on the floating functional layer (toolbars,
    popovers), never on content such as messages or cards.

**Lens 3: Visual design and craft. Findings are High or Medium.**

- **Color:**
  - One color means one thing.
  - Colors come from tokens in `src/index.css`, never hex values hard-coded in components.
  - Every token works in light, dark and increased contrast.
- **Type and layout:**
  - Use few typefaces, with a clear scale.
  - Alignment and grouping show hierarchy.
  - Layout follows the available space.
- **Icons:** they share one visual language (Lucide) and match the weight of adjacent text.
- **Motion:** it is purposeful, brief, interruptible and rare on frequent actions.
- **Craft questions:**
  - **Point of view.** Name what this screen would be remembered by. A deliberately quiet
    utility is a valid answer.
  - **Template check.** Watch for the generic AI-app look: a near-black page with one neon
    accent, gradient hero numbers, a card grid with identical shadows, or "01/02/03" markers
    on content that isn't a sequence. If a choice has no reason rooted in ALP, it is a
    default.
  - **One signature element, everything else quiet.** Brand color is for primary actions and
    status.
  - **Remove one accessory.** Name something that can go without loss, or say the design is
    already lean.

**Lens 4: Interaction. Findings are usually Medium.**

- **Loading:**
  - Something appears immediately.
  - Progress is determinate when possible.
  - Streaming shows activity and can be stopped.
- **Feedback:**
  - Feedback lives in the interface (inline states, toasts), not in modal alerts.
  - Alerts are rare and never shown at launch.
- **Destructive actions:**
  - Destructive, irreversible actions (deleting models, memory or agents) get a clear warning
    and a Cancel button.
  - Undo covers the rest.
- **Modals:** a modal has one short task and an obvious way out.

**Lens 5: Content and writing. Findings are usually Medium.**

- **Labels:**
  - Labels say what happens: "Save key", not "Submit".
  - An action keeps its name through the whole flow.
- **Capitalization:** title case for menu items and buttons in the desktop app. Pick one
  convention per surface and apply it everywhere.
- **Errors:** errors say what went wrong and how to fix it, in plain words and without
  apologizing.
- **Empty states:** they invite the next action.

### 4. ALP-specific checks

- **Generative AI UX:**
  - Answers are clearly AI-generated.
  - Sources and citations are visible.
  - People can stop, retry, edit and copy.
  - Tool calls that change things go through visible approvals.
  - Failures and offline engines degrade gracefully.
  - The model and engine in use are discoverable.
- **First run:**
  - Setup is skippable where possible and never blocks on network.
  - Nothing asks to share usage data: ALP has no analytics.
- **Dashboards:**
  - Charts have titles, units and accessible summaries.
  - Color-blind-safe palettes, with no meaning carried by hue alone.

### 5. Search the code when you have it

These patterns are leads, not findings. Open each match and confirm what it renders.

| Pattern in `frontend/src` | Possible finding |
|---|---|
| `#[0-9a-fA-F]{3,8}` in `.tsx` | Hard-coded color outside tokens |
| `outline-none` / `focus:outline-none` without a `focus-visible:` replacement | Invisible keyboard focus |
| `onClick` on a `div` or `span` without a role or key handler | Mouse-only control |
| `<button>` with only an icon and no `aria-label` | Unnamed control |
| `backdrop-blur` / `backdrop-filter` on content | Glass in the content layer |
| `motion.` / `animate-` with no reduced-motion handling (no `MotionConfig reducedMotion="user"` or `useReducedMotion`) | Motion ignores user settings |
| `text-[10px]`, `text-[11px]` on body copy | Below readable minimums |
| `alert(`, `confirm(` | Native alerts for in-app feedback |

## Report format

```text
## Design review: <screen or flow>

### Summary
Two or three sentences. Rating: Excellent / Good / Needs work / Critical issues.
The screen's thesis and what it will be remembered by (or that it lacks one).

### Critical
- **What**: the problem, with numbers when you have them
- **Why**: `page › heading` (HIG link) or a WCAG criterion, with a short quote
- **Fix**: the concrete change in React/Tailwind/Tauri terms, with `path:line`

### Improvements
Same format, each tagged High, Medium or Low.

### Craft notes
Point of view, typography, signature element, restraint.

### What works
Specific patterns to keep.

### Platform notes
Desktop app versus browser differences.
```

Include only the sections that have content. Summary always appears.

### Severity and rating

**Severity:**

- **Critical:** accessibility failures, or a broken convention that confuses people.
- **High:** real friction, poor contrast, looks foreign on its platform, or looks templated.
- **Medium:** suboptimal patterns or missed system components.
- **Low:** polish.

**Rating:**

- **Critical issues:** any Critical finding.
- **Needs work:** several High findings.
- **Good:** at most a couple of High findings.
- **Excellent:** nothing above Medium, and a clear point of view.

## Working rules

- **Numbers, not adjectives.** "12 px `#9a9a9a` on `#ffffff` is 2.8:1, below 4.5:1" beats
  "hard to read".
- **Speak React, Tailwind and Tauri.** Name the token, the class or the component to change.
- **Name the trade-off** when a guideline collides with a product need, then recommend.
- **Review the flow, not only the screen.**
- **Don't over-critique.** A strong design gets a short review.
- **Don't flatten the personality.** Guidelines exist for usability, not sameness.
- **Improvement mode.** When asked to improve a design, work in this order:
  1. Review it first.
  2. Propose a compact token plan: 4 to 6 colors with light and dark values and contrast
     figures, the type scale, one signature element, and at most one motion moment.
  3. Critique the plan for genericness, then sequence the work: accessibility, conventions,
     craft, polish.

---
Adapted for ALP from the `design-apple` skill in the Agents Skills collection (BYOKG room
`Skills`, MIT license). The HIG itself is Apple's, so link to it rather than copying it into
the repository.
