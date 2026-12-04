---
name: frontend-react
description: >-
  Frontend engineering for the ALP web UI in frontend/src: React 19, TypeScript (strict), Vite
  8, Tailwind CSS 4 with Base UI/shadcn-style components, zustand, react-router, react-markdown
  and KaTeX, recharts, SSE streaming and vitest. The same UI runs in the browser (PWA served by
  alp serve) and in the Tauri desktop app. Use for building or fixing components, pages,
  stores and API clients, for accessibility and performance work, and for frontend tests.
---

# Frontend engineering for ALP

Build accessible, fast and well-tested UI that works the same in a browser and in the
desktop webview.

## The codebase

| Path | Contents |
|---|---|
| `src/main.tsx`, `src/App.tsx` | Bootstrap, routing, first-run gating (`isTauri()`) |
| `src/pages/` | Route pages: Chat, Agents, Dashboard, Data sources and others |
| `src/components/` | Feature components (`Chat/`, `Dashboard/`, `Sidebar/`, `setup/`), the command palette, modals |
| `src/components/ui/` | Base UI primitives in shadcn style (button, dialog, input, select, tooltip, sonner). Reuse them before writing new ones |
| `src/lib/api.ts` | The single client for the ALP server (auth headers, endpoints) and Tauri `invoke()` wrappers |
| `src/lib/store.ts` | zustand store (models, conversations, stream ownership) |
| `src/lib/sse.ts`, `useAgentEvents.ts` | Streaming chat and the agent event socket |
| `src/index.css`, `src/styles/` | Tailwind 4 setup and theme tokens (CSS variables, light, `.dark`, `prefers-color-scheme`) |
| `vite.config.ts` | `@` alias, PWA (workbox), manual chunks, dev proxy |

### Build outputs

- `npm run build` writes to `../src/alp/server/static`, which `alp serve` serves.
- `npm run build:tauri` writes to `frontend/dist`, which the desktop bundle uses.
- Both are generated. Never edit them.

## Rules

- **TypeScript is strict.**
  - Prefer `unknown` plus narrowing over `any`.
  - Type API responses at the boundary in `lib/api.ts`.
  - Import with `@/`.
- **One path to the server.**
  - Every HTTP, SSE and WebSocket call goes through `lib/api.ts`, `lib/sse.ts` and
    `useAgentEvents`, so auth and base URLs stay consistent.
  - Every Tauri call goes through `invoke()` wrappers in `lib/api.ts`, gated by `isTauri()`.
- **State:**
  - Global state lives in the zustand store. Read it through narrow selectors to avoid
    re-renders.
  - Keep component-local state local.
  - Effects clean up after themselves: abort controllers, sockets, timers, listeners.
- **Streaming:**
  - Streams can be cancelled (`AbortController`) and survive navigation according to the
    store's stream-ownership rules. See `store.stream-ownership.test.ts`.
  - Do not re-render the whole transcript per token.
- **Styling:**
  - Use Tailwind utilities with the tokens from `src/index.css`. No hex values in
    components.
  - Merge classes with `cn()` (`@/lib/utils`) and build variants with
    `class-variance-authority`.
  - Every new token gets light and dark values.
- **Accessibility (WCAG 2.2 AA)**, built in from the start:
  - Use Base UI primitives for dialogs, menus, selects and tooltips. They handle focus and
    ARIA.
  - Give icon-only buttons an `aria-label`.
  - Keep a visible `focus-visible` style and full keyboard operation.
  - Use semantic elements (`button`, `nav`, `main`, lists).
  - Respect `prefers-reduced-motion`: wrap animation in `MotionConfig reducedMotion="user"`
    or use `useReducedMotion`.
  - Announce stream completion and errors through polite live regions.
- **Security:**
  - Render model and user content with `react-markdown` and the configured remark and
    rehype plugins. Never use `dangerouslySetInnerHTML` on model or user text.
  - Give external links `rel="noopener noreferrer"`. In the desktop app, open them in the
    system browser.
  - Only public values may use the `VITE_` prefix: they are bundled into the client.
- **Performance:**
  - Lazy-load heavy routes and libraries (KaTeX, highlight.js, recharts).
  - Keep the manual chunk groups in `vite.config.ts` meaningful.
  - Virtualize very long lists.
  - Avoid layout thrash while streaming.
- **PWA:** when you add a server route prefix, add it to `navigateFallbackDenylist` in
  `vite.config.ts`. Otherwise the service worker serves `index.html` for API calls.
- **Dependencies:**
  - Adding or upgrading a package changes `package-lock.json`, and `make audit` checks it.
    Ask before adding a dependency.
  - Keep `allowScripts` closed for new packages.

## Tests

- Vitest runs in the default Node environment. There is no jsdom or Testing Library. The
  existing patterns are:
  - pure logic tests (reducers, parsers, store actions)
  - static rendering with `renderToStaticMarkup` from `react-dom/server`
  - `vi.fn()` / `vi.mock()` for `fetch` and `@tauri-apps/api/core`
- Put tests next to the code as `*.test.ts` / `*.test.tsx`.
- Extract logic from components so it can be tested directly. Adding jsdom or Testing
  Library is a dependency change, so ask first.
- Every bug fix gets a regression test.

## Commands

```bash
cd frontend && npx vitest run src/lib/sse.test.ts   # one test file
cd frontend && npm test                             # all frontend tests
cd frontend && npx tsc --noEmit                     # type-check
cd frontend && npm run dev                          # dev server on :5173, proxies /v1, /health and /api to :8000
make frontend                                       # full gate: npm ci, node tests, vitest, tsc, build
```

`make frontend` needs `frontend/package-lock.json` (`npm ci`). Use npm 11.21.3, the version
in `packageManager`.

## Definition of done

1. Type-check and tests pass, and `make frontend` passes.
2. The UI works with the keyboard, in light and dark, at 200% zoom, at the smallest supported
   window (900×600), and with reduced motion.
3. In the desktop app, desktop-only paths are gated by `isTauri()` and the browser build
   still works.
4. For bigger UI changes, ask for an `apple-design` review.

---
Adapted for ALP from the `engineering-frontend-developer` skill in the Agents Skills collection
(BYOKG room `Skills`, MIT license).
