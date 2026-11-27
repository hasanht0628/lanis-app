# Lanis staff web app

React app for firm staff: the approvals inbox, cases and their lifecycle, what the agents are
doing, what needs attention, and agent / oversight stats. It talks only to the staff API (`/api/v1`, `app/api/v1/`).

```bash
make api          # the API on :8000 (and `make worker` for live progress / decisions)
make web          # this app on http://localhost:5173 - sign in as a seeded synthetic user
make web-types    # after changing the API: regenerate src/api/schema.d.ts
make web-check    # type-check + lint
make web-build    # production build -> dist/
```

Stack: Vite, React 19, TypeScript, TanStack Query (server state, polling), React Router,
Tailwind CSS v4 + shadcn/ui (Radix), openapi-fetch with types generated from the API's OpenAPI
schema, oxlint.

## Folder structure

```
src/
  main.tsx              entry point
  app/                  app wiring: providers, router, lazy pages, query client, theme
  api/                  typed API client (client.ts), errors, short type names (types.ts),
                        schema.d.ts = GENERATED from ../openapi.json (`make web-types`)
  auth/                 sign-in: token store, auth context/provider/hook, login page, route guard
  components/
    ui/                 shadcn/ui primitives (generated with the shadcn CLI - edit sparingly)
    layout/             app shell, page header, user menu, theme toggle
    common/             generic pieces: loading, empty/error states, status badge, key-values
    domain/             pieces shared by features: checklist, documents list, holds list
  features/             one folder per screen area - each owns its data hooks (api.ts),
    approvals/          its pages (*-page.tsx) and its private components (components/)
    cases/
    agents/
    attention/
    stats/              agent stats page (KPI tiles, runs-per-day chart, approval-rate meters)
  hooks/                hooks used across features (lookups, debounce)
  lib/                  formatting helpers, cn()
```

Rules of thumb: features never import from each other (shared pieces go to
`components/domain`); pages read data only through their feature's `api.ts`; nothing calls
`fetch` directly except `api/client.ts`.

## Security

- The token lives in `sessionStorage` (gone when the tab closes); a 401 signs the user out.
- Roles shown in the UI are a convenience: the API, the workflows and the database decide.
  A button an attorney sees but an operator does not is still refused for the operator.
- SSNs are never sent to the browser. Documents are fetched with the token and opened as a
  blob, never cached (`Cache-Control: no-store`).
- Dev sign-in exists only when the API runs with `AUTH_MODE=dev` (local/test). Production uses
  the firm's identity provider (OIDC) - the browser sign-in flow for it is not built yet.

## Charts

Charts are plain SVG (no chart library). Colors are role tokens in `src/index.css`
(`.viz-root`: `--viz-series-1`, `--viz-critical`, `--viz-track`, `--viz-grid`), validated
for light and dark surfaces. Failure uses the reserved critical color and is always named
(legend, tooltip, table view) - never color alone. Every chart has a hover/focus tooltip
and a table view.
