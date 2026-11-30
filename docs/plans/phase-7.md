# Phase 7 – Design pass, documentation, translations and release 1.0

Status: **draft, waiting for the maintainer's approval** (2026-11-25, revised on the 6-O tip).
Every decision in §0 and every question in §10 has a recommended default; the defaults apply
until the maintainer decides.
Source of truth: [`docs/BRIEF.md`](../BRIEF.md) §4.9 (UI), §4.10 (wizard), §4.13 (HA surface),
§5 (security), §7 (open source, docs, i18n, community), §8 (definition of done), §9 (reference
system), §10 Phase 7; [`docs/roadmap.md`](../roadmap.md) Phase 7; [`docs/STATUS.md`](../STATUS.md)
"Open - Phase 7" and the `UNVERIFIED` table; [`docs/plans/phase-6.md`](phase-6.md) §8 (6-M, 6-O),
§9 and §10; ADR-0002, ADR-0005, ADR-0007, ADR-0008, ADR-0009, ADR-0010, ADR-0011, ADR-0015,
ADR-0016, ADR-0018 (with its addendum of 2026-11-25); and the new
[ADR-0019](../adr/0019-ui-design-system.md), [ADR-0020](../adr/0020-docs-site-and-translation.md)
and [ADR-0021](../adr/0021-ha-dashboard-surface-for-1-0.md) (PR 7-A).
Branches: stacked `phase-7/<letter>-<topic>` (§3), based on `phase-6/o-gaps` (§0.1).

Phase 7 turns a feature-complete beta into a public 1.0. Its first and largest part is a **UI
design pass**: the maintainer finds the panel "ok aber nicht hübsch und etwas unübersichtlich" and
wants to review it when it is finished. The rest closes the Phase 6 gaps that block a clean 1.0,
publishes the documentation site, opens the translation platform, decides the (small) Lovelace
scope, and makes the release verifiable: upgrades from every released schema, Pi 4 budgets measured
on aarch64, a security review, the maintainer's hardware acceptance and a final review.

**Nothing in Phase 7 weakens the safety layer.** The only new write path is the inverter limit
verification procedure (7-J); it writes through the gate in assisted mode with the user confirming
each step, and every invariant that protects against import or a looser limit stays in force
(ADR-0018 addendum). Shadow mode stays the default for every device and asset.

## 0. Context and decisions

### 0.1 Starting point (verified in the tree of `phase-6/o-gaps` on 2026-11-25)

- **Two lines of history must meet first.** The Phase 6 stack (`phase-6/a-plan` … `n-docs`,
  `o-gaps`) contains Phase 5 up to 5-H (analytics core 5-B, storage and `day_summary` /
  `accuracy_day` 5-C, history API 5-D, plan chart v2 5-F, history view 5-G, decision log 5-H) but
  **not** the tail: `phase-5/e-params` (parameter registry, `scripts/gen_params.py`),
  `i-expert-ui`, `j-backtest`, `k-whatif` and `l-docs` are not ancestors of `phase-6/o-gaps` (no
  `suncore/params`, no `scripts/gen_params.py`, no what-if route in the frontend). ADR-0014 and
  ADR-0015 are in the tree (written in 5-A); their 5-E/5-J implementations are not. The parameter
  reference, expert mode, backtesting and what-if must be integrated before the design pass
  touches the views (PR 7-B, skipped when `main` already has both stacks).
- **What 6-O closed (not planned again):** island and §14a notifications from the grid monitor
  (start at once, end after 120 s without the signal) and "EV target at risk" from the newest
  plan's `planner.ev.target_shortfall`; the `notify.quiet_hint` text (en, de) that matches the
  rate limiter; read-only MQTT entities for the grid (month peak, grid state, §14a, island), the
  battery (action, lease), the EV (mode, target SoC/energy/time, plug, phases, vehicle SoC), the
  heat pump (SG state, lift) and programs (job state, planned start), with golden discovery
  payloads.
- **What 6-O left open (planned here or deferred):** the site sensors `plan_cost_today`,
  `savings_today`, `autarky_today`, `pv_forecast_error`, `next_action` (in the catalogue with
  names, not in `SUPPORTED`); the MQTT event types `island_*`, `para14a_*`, `program_*`,
  `cheap_window_*`, `ev_target_at_risk` (only "device switched", "proposal" and "error" fire);
  HA **commands** for EV mode and target, program arming, comfort band and battery settings
  (deferred past 1.0, decision 9); a push for a target that the plan meets and the controller
  later misses (tied to the late-car root cause, WP9). The data for the five sensors already
  exists on this tip (`day_summary`, `DaySummaryJob.preview`, `accuracy_day`, the plan), so the
  HA work (7-H) does **not** wait for 7-B.
- **Frontend** (`frontend/`, Svelte 5.57, Vite 8.3, ECharts 5.6, `intl-messageformat` 12): views
  in `src/lib/views/` `Now`, `Plan`, `History`, `Decisions`, `Settings`, `Setup` (wizard, 10 step
  ids in `lib/wizard/steps.ts` that are stored in `wizard.completed_steps` and never change), and
  on the Phase 5 tail `WhatIf`. Navigation is five pill links in a wrapping header with the
  emergency stop, the mode badge and the connection state; on phones the header wraps into three
  rows.
- **Styling:** `src/app.css` defines HA-named colour variables (light, dark, `data-theme`), two
  layout tokens (`--sc-radius`, `--sc-gap`) and shared classes (`.card`, `.btn`, `.input`,
  `.notice`, `.chip-tag`); every component adds its own scoped sizes, paddings and colours. The
  theme bridge (`lib/theme/bridge.ts`) copies twelve HA theme variables from the parent frame
  (copying on a running HA is `UNVERIFIED`, STATUS). The variable names themselves, including
  the five `--energy-*` names SunCore uses, are **verified** against the HA frontend source
  (`src/resources/theme/color/color.globals.ts`, branch `dev`, read 2026-11-25); the STATUS row
  "Energy colour variable names" can be closed. There is no card component, no type or spacing
  scale, no elevation, and no shared chart theme: the plan chart takes a `ChartColors` object
  (`lib/plan/chartOption.ts`), the history charts build their own (`lib/history/chartOptions.ts`).
- **Bundle** (`frontend/scripts/bundle-size.mjs`, one language counted): Phase 6 tip first paint
  123.5 of 125 kB, total without ECharts 228.6 of 250 kB (6-M). The Phase 5 tail measured 106.3 kB
  first paint on its own line; the merged figure is unknown until 7-B.
- **Screenshots:** `frontend/e2e/screenshots.spec.ts` (skill `demo-screenshots`) captures phone
  375×667 and tablet 768×1024, light and dark, en and de. No desktop size; the committed set is
  light only and has no Phase 6 views. The demo house has no EV, heat pump or program device.
- **Demo and MQTT:** the HA entity service is not built in demo mode
  (`app/ha_entities.py`: `None` in demo mode), so neither the screenshots nor a demo-based smoke
  test exercise MQTT today (WP13 adds a CI-only switch).
- **Docs:** user guides en/de under `docs/user/<lang>/` (identical structure), the compatibility
  list `docs/user/compatibility.md` generated by `scripts/gen_compat.py` (one file, no language
  folder), screenshots under `docs/assets/screenshots/`. The guides link out of `docs/user` to
  ADRs, `templates/README.md`, `CONTRIBUTING.md`, `addon/suncore/DOCS.md` and the screenshots.
  The parameter reference (`scripts/gen_params.py` into `docs/reference/parameters*.md`) exists
  only on the Phase 5 tail. There is **no `mkdocs.yml`**. ADR-0008 chose MkDocs Material +
  `mkdocs-static-i18n` with `docs/` as the site root.
- **Docs toolchain risk (new since ADR-0008, verified 2026-11-25):** the Material for MkDocs blog
  post "MkDocs 2.0" (published 2026-02-18, updated 2026-10-02) says MkDocs 2.0 (pre-release
  `2.0.dev2` since 2026-08-30) has no plugin system and is incompatible with Material; Material
  9.7.5 limits MkDocs to `<2`; critical maintenance is extended to 2027-05-05; the team
  recommends its successor Zensical, which is "not fully there yet" on plugin support. Material's
  newest release is 9.8.1 (2026-11-07; 9.8.0 requires Python ≥ 3.11); its `requirements.txt` on
  `master` pins `mkdocs>=1.6,<2`. `mkdocs-static-i18n` is 1.3.1 on `main` (MIT, `mkdocs>=1.5.2`).
  This needs a superseding ADR (ADR-0020).
- **Translations:** frontend catalogues `frontend/src/lib/i18n/locales/{en,de}.json` (2214 keys);
  the backend catalogue `suncore/i18n/catalogue/<lang>.json` (683 keys) is **generated** from them
  by prefix (`scripts/gen_backend_catalogue.py`, ADR-0016), so a Weblate "backend" component
  (ADR-0007) would be a second source of truth; app option translations
  `addon/*/translations/*.yaml`.
- **Release:** release-please manifest mode, stable app `addon/suncore` at `0.2.0` with
  `stage: experimental`, beta app (`0.3.0-beta.74` on this tip) derived as
  `<stable minor + 1>-beta.<n>` by `scripts/beta_version.py` (ADR-0009 addendum), images for
  aarch64 and amd64 through `home-assistant/builder`, Cosign, smoke test `scripts/smoke_image.sh`
  (demo mode, idle memory after 60 s ≤ 300 MiB, per architecture on `main`). Release PR #17
  (stable) is still open.
- **Storage schemas:** `suncore.db` 6 (Phase 6), `timeseries.db` 3; every config section carries
  its own `schema_version`. Earlier versions refuse newer databases ("export before updating").
- **Community files:** `CODE_OF_CONDUCT.md`, `CONTRIBUTING.md`, `SECURITY.md`, issue templates,
  PR template, `NOTICE`, Dependabot and CodeQL exist. The bug template asks for "Diagnostics →
  Export", which **does not exist** (BRIEF §5 "anonymisierter Diagnose-Export").

### 0.2 Decisions (default, maintainer may override)

1. **Design pass before everything else on the frontend**, in reviewable steps: tokens, base
   components, shell and navigation first (7-D), then the views (7-E, 7-F, 7-G). Two review stops
   for the maintainer with screenshots (after 7-D and after 7-G). ADR-0019 records the design
   system.
2. **Tokens layer over the HA theme, not instead of it** (ADR-0019): HA theme variables stay the
   input (the bridge is unchanged); semantic `--sc-*` tokens derive from them with our defaults as
   fallback. The panel keeps following the user's HA theme (BRIEF §4.9 "HA-Look").
3. **Navigation: four destinations** – *Now*, *Plan*, *Analysis* (tabs History, Decisions,
   What-if), *Settings*. Top bar on tablet and desktop, bottom bar on phones; the emergency stop is
   in the top bar on every size. **Hash routes do not change** (`#/decisions`, `#/whatif`,
   `#/?device=` keep working; notifications and the decision log link to them).
4. **No new runtime dependency for the design** (no UI kit, no icon font, no CSS framework).
   Icons are inline SVG paths, licence checked and attributed in `NOTICE`. Budgets unchanged.
5. **Docs site: MkDocs 1.6 + Material 9.8 + `mkdocs-static-i18n` 1.3, pinned in a lockfile**,
   published from `docs/user` (en, de) with the generated reference and the compatibility list
   under each language folder; engineering docs stay on GitHub and are linked, not published.
   Re-evaluate Zensical before 2027-05-05 (ADR-0020, supersedes ADR-0008).
6. **Weblate for the UI and the app options only**; the backend catalogue stays generated; user
   docs are translated by pull request for 1.0 (ADR-0020, supersedes the component list of
   ADR-0007).
7. **Lovelace for 1.0 = a documented dashboard recipe** with built-in cards on the MQTT
   entities; a custom card and the companion integration (ADR-0005) come after 1.0 (ADR-0021).
8. **Phase 6 gaps closed in Phase 7:** inverter verification procedure with a dialog (7-J), panel
   fields for `para14a`, `shed_rank`, the island keep list, evcc `loadpoint_id` and
   `topic_prefix` and a manual MQTT broker (7-G), COP at the current weather and model quality on
   the heat pump card (7-I), the five site sensors and the missing MQTT event types (7-H), the
   anonymised diagnostics export (7-I), the late-car target gap (7-K, root cause first).
9. **Not in 1.0** (default): HA commands for EV mode/target, program arming, comfort band and
   battery settings (6-O, own PR with `control-safety` after 1.0), grid pre-heating execution,
   `generic.heat_pump_select`, `button.press` remote start, evcc plan clear and mode reset, the
   live `flex` feed (polling stays unless the Now redesign needs it), the standalone container,
   built-in PV/price fallbacks, calibration charging, per-phase limits, V2H, several vehicles per
   charger, EEBus and the certified §14a path.
10. **Versioning:** the stable app goes from `0.2.0` straight to `1.0.0`; release candidates are
    betas `1.0.0-beta.<n>` (the base derivation is changed in a PR, as ADR-0009's addendum
    prescribes). `stage: experimental` is removed from the stable app at 1.0 (verified against the
    Supervisor source in 7-N). An upgrade from 0.2.0 to 1.0.0 is a release gate.
11. **1.0 needs the maintainer's hardware acceptance** stages H0–H6 (§6); stage H7 (first day with
    real surplus) is a gate too unless the maintainer decides otherwise (question 10). Device
    families without hardware (wallbox, evcc, heat pump, programs, inverter limit) ship as
    "simulator-verified", stay shadow by default and capped at assisted until confirmed.

## 1. Goals and acceptance criteria

Phase 7 is done when:

1. **Design pass:** every view uses the token system and the shared components; a scripted check
   finds no raw colour literals outside the token files; the navigation follows decision 3; the
   maintainer has reviewed before/after screenshots (phone 390×844 and desktop 1280×800, light and
   dark, en) of Now, Plan, Analysis, Settings and the wizard and accepted them (review stop 2).
2. **Accessibility:** axe (WCAG 2.1 AA) passes on every view and wizard step at phone and desktop
   size in light and dark; a unit test proves ≥ 4.5:1 for text tokens and ≥ 3:1 for UI and chart
   line tokens against their surfaces in both schemes; keyboard-only walk-through of the main
   flows recorded in Playwright; `prefers-reduced-motion` stops the flow animation.
3. **Budgets:** first paint ≤ 115 kB gzip (budget stays 125), total without ECharts ≤ 250 kB,
   ECharts chunks within the Phase 5 budgets; no new runtime dependency.
4. **Phase 6 gaps:** the items of decision 8 are merged with tests; the inverter verification
   procedure has a `control-safety` sign-off table; `limit_verified` can only be set by a passed
   procedure (or an import that keeps the identity).
5. **Docs site:** `mkdocs build --strict` passes in CI; the site is deployed to GitHub Pages on a
   release with `latest` and `1.0`; English and German user docs have the same pages; the
   parameter reference and the compatibility list are generated and checked; screenshots of every
   view come from the demo (light and dark, en and de).
6. **Weblate:** the project is live with the components of decision 6, pushes to a `weblate`
   branch, CI accepts its pull requests (generators re-run, ICU checks pass), README badge.
7. **HA dashboard:** the dashboard recipe works on the maintainer's HA with the MQTT entities
   (stage H4) and is in the docs en/de.
8. **Release readiness:** migration tests from every released `suncore.db` (1–6) and
   `timeseries.db` (1–3) schema and every config section version; an upgrade test of the 0.2.0
   stable data directory to 1.0; the loaded smoke test (MQTT broker, full-house demo, plans
   running) stays below 300 MiB on aarch64 and amd64; the planner benchmark "full house" ≤ 10 s on
   the aarch64 CI runner (and on a Pi 4 or HA Green if available, question 14); stable and beta
   app configs pass the app linter; the security review has no open high or medium finding.
9. **Acceptance:** stages H0–H6 of §6 are done on the maintainer's system without an open blocking
   deviation; H7 per question 10. A final `reviewer` (Fable) pass on the whole Phase 7 diff.
10. **Release:** `1.0.0` published through release-please with the `prepare-release` skill; the
    stable image manifest lists aarch64 and amd64 with a Cosign signature; release notes say what
    is simulator-verified only; Discussions announcement.

Exit (maintainer): installs `1.0.0-beta.<n>`, reviews the design gallery, runs §6, reads the docs
site in German, sees the Weblate project, approves the release PR.

## 2. Work packages

Owner = subagent that implements it. Budget (CLAUDE.md, BRIEF §10 Phase 7 "Sonnet/Haiku,
Abschluss-Review mit Fable"): **Fable** for the design system spec (ADR-0019 and the token values,
with `frontend-engineer`), the inverter verification procedure (`control-safety`), the late-car
root cause if it lands in the controller, the security review and the final review; **Sonnet** for
frontend views, backend gaps, docs site, release engineering; **Haiku** for catalogue sync and
mechanical screenshot runs. At most two subagents in parallel; every WP ends with a commit and a
push; every frontend PR attaches before/after screenshots (BRIEF §8).

### WP1 – Plan and ADRs · `architect`, reviewed by `reviewer`

This plan; **ADR-0019** UI design system (token layers over HA theme variables, component set,
navigation, chart theme, budgets); **ADR-0020** documentation site and translation workflow
(supersedes ADR-0008 and the component list of ADR-0007: MkDocs pinned with an exit plan, site
root `docs/user`, Weblate components, docs translated by PR; one ADR because the docs translation
path is the point where both meet); **ADR-0021** HA dashboard surface for 1.0 (dashboard recipe,
custom card and companion integration after 1.0; supersedes the Phase 7 timing of the companion
integration in ADR-0005); an **ADR-0018 addendum** (ADR-0018 is still proposed) for the inverter
verification procedure. Boundary rules: unchanged. The MkDocs layout spike needs a build and
moves to the first commit of 7-L (§8, 7-A).

### WP2 – Integration of the Phase 5 tail · `backend-engineer`, `frontend-engineer`

Only if `main` does not contain both stacks when Phase 7 starts. Merge `phase-5/l-docs` (which
carries 5-E, 5-I, 5-J, 5-K) into the Phase 6 tip including 6-O; resolve the catalogues as unions,
the router and `vite.config.ts` chunks, the STATUS and the boundary tests; regenerate OpenAPI,
`schema.d.ts`, `gen_params`, `gen_backend_catalogue`, `gen_compat`; record the merged bundle
figures. `control-safety` reads only the conflict resolutions in `safety/` and in the parameter
registry's safety bounds (ADR-0015 decision 4). No new behaviour.

### WP3 – Demo devices for the flexible loads · `backend-engineer` (Sonnet)

The demo house gains, behind `SUNCORE_DEMO_FLEX=1` (on in Playwright and the screenshots, off by
default like `SUNCORE_DEMO_BATTERY_CONTROL`): one EV on a generic wallbox with the "arrives late"
profile, one washing machine on a plug (`generic.program_*`), one heat pump with SG-Ready
(`generic.heat_pump_*`), all from the existing simulator devices (`SimWallbox`, `SimProgram`,
`SimHeatPump`) and templates, all in shadow. The demo never touches `/data` (unchanged). This
makes the Phase 6 views reachable for the design pass, the screenshots and acceptance step H6.

### WP4 – Design system and shell · `frontend-engineer` (Sonnet), spec with Fable

**Tokens** (`frontend/src/lib/theme/tokens.css`, mirrored read-only in `tokens.ts` for charts):

| Group | Tokens | Values (light / dark default; HA theme overrides the colour inputs) |
| --- | --- | --- |
| Colour inputs | the twelve HA variables of `THEME_MAP` plus `--energy-*` | unchanged names (verified, §0.1); bridge unchanged |
| Surfaces | `--sc-surface`, `--sc-surface-raised`, `--sc-surface-sunken`, `--sc-outline`, `--sc-outline-strong` | derived from `--card-background-color`, `--primary-background-color`, `--divider-color`; dark uses lighter raised surfaces instead of shadows |
| Text | `--sc-text`, `--sc-text-muted`, `--sc-text-on-accent` | from `--primary-text-color`, `--secondary-text-color`, `--text-primary-color` |
| Accent and status | `--sc-accent`, `--sc-ok`, `--sc-warn`, `--sc-error`, `--sc-info`, each with `-bg` (tint) and `-fg` | tints via `color-mix()` with a static fallback value first (older webviews) |
| Energy | `--sc-energy-pv`, `-grid-in`, `-grid-out`, `-bat-in`, `-bat-out`, `-house`, `-device` | from the `--energy-*` inputs; one palette for flow, cards and charts |
| Type scale | `--sc-font-xs` 12, `-sm` 14, `-md` 16, `-lg` 18, `-xl` 22, `-2xl` 28 px; weights 400/600; `--sc-leading-tight` 1.2, `-normal` 1.45; `font-variant-numeric: tabular-nums` for values | rem based, honours browser zoom |
| Spacing | `--sc-space-1` … `-8` = 4, 8, 12, 16, 24, 32, 48, 64 px | replaces `--sc-gap` (kept as alias until all views moved) |
| Radius | `--sc-radius-sm` 6, `-md` 12, `-lg` 16, `-pill` 999 px | `--sc-radius` alias kept |
| Elevation | `--sc-elev-0` none, `-1` card, `-2` dialog and bottom bar | light: soft shadow; dark: surface step + outline |
| Motion | `--sc-motion-fast` 120 ms, `-normal` 200 ms | zero under `prefers-reduced-motion` |
| Layout | `--sc-content-max` 1200 px, breakpoints 600 / 1024 px (CSS only) | phone < 600, tablet 600–1023, desktop ≥ 1024 |

**Components** (`frontend/src/lib/ui/`): `Card` (header with title, optional icon, status chip
and actions; body; optional footer; variants `default`, `attention`, `quiet`; density `regular` or
`compact`; collapsible body with a disclosure button), `Stat` (value, unit, label, quality state
from the existing `UnitBadge` rules), `Chip`, `Button` (primary, secondary, ghost, danger; 44 px
touch target), `SegmentedControl` (24/48 h, periods, tabs), `SectionHeader`, `EmptyState`,
`Disclosure` (for "Why?" and advanced fields), `Sheet` (dialog on desktop, bottom sheet on phones;
`ConfirmDialog` moves onto it), `Banner`. Existing global classes stay until their last user is
migrated, then they are removed in the last view PR.

**Shell and navigation:** app bar with the product name, the four destinations (decision 3),
a status cluster (mode chip, connection dot with text), and the emergency stop; on phones a fixed
bottom bar with the four destinations (icon + label) and the emergency stop and status in a
compact top bar. Banners (emergency stop, demo, stale data, island, §14a) share one `Banner`
component and stack in a fixed order of severity. The skip link and the focus move after navigation
stay. *Analysis* is a container route with tabs that maps to the existing `#/history`,
`#/decisions`, `#/whatif` hashes.

**Chart theme** (`frontend/src/lib/charts/theme.ts`): one function builds the ECharts option
defaults (text and muted colours, grid lines at low contrast, axis label size `--sc-font-xs`,
tooltip surface, radius and shadow, the energy palette, P10–P90 band opacity, legend at the bottom,
`hideOverlap` labels) from computed tokens; the plan and history builders take it instead of their
own colour objects; a theme change (bridge or `prefers-color-scheme`) re-applies it. Plain object,
no ECharts `registerTheme` import, so the chunks do not grow.

**Guards:** `frontend/scripts/check-tokens.mjs` (in `npm run verify`) fails on hex, `rgb()` or
`hsl()` literals outside `tokens.css` and `bridge.ts`; a Vitest contrast test parses
`tokens.css` and checks the pairs of criterion 2 with `luminance()` from `bridge.ts`.

**Screenshot harness:** `screenshots.spec.ts` gains the sizes phone 390×844 and desktop 1280×800
(tablet stays for the docs that use it), the dark scheme everywhere, the Phase 6 views
(EV, heat pump and program cards, grid badges, HA entities and notification settings) and the
Phase 5 tail views (expert mode, what-if). A `SCREENSHOT_SET=before|after` switch writes to a
scratch folder for PR comparisons; only the docs set is committed (question 18). The "before" set
is taken on the 7-D base commit and attached to 7-D.

### WP5 – Views · `frontend-engineer` (Sonnet)

**Now (7-E).** Order from top: (1) banners only when something is wrong; (2) *Energy now*: the
flow diagram with four `Stat` values (PV, house, grid, battery SoC and power) – on phones the
compact flow above a 2×2 value grid; the surplus figures (available, allocated, deficit) join this
card instead of a separate one; (3) *Needs you*: assisted proposals and confirm results, only when
there are any; (4) *Next up*: the next three planned actions with "Why?" and a link to the plan;
(5) *Devices*: a grid of uniform device cards (collapsed: name, state, power, mode chip and one
primary action; expanded: estimate, held/paused details, override form, last decision, "Why?");
the battery, EV, heat pump and program cards use the same `Card` with a kind-specific body;
(6) *Recent decisions*: the last three with a link to *Analysis → Decisions*. Device cards keep
`id="device-card-<id>"` and the focus behaviour for `#/?device=`.

**Plan and Analysis (7-F).** Plan: one header row (24/48 h `SegmentedControl`, replan button,
planner status chip), the three chart panels on the chart theme, the Gantt with the token palette,
the text alternative in a `Disclosure`; the forecast panel and the ML load model panel become
collapsible cards below. Analysis: tabs History, Decisions, What-if; history tiles become `Stat`
cards; the decision table and its phone cards, the what-if form and results restyled; filters in a
`Sheet` on phones.

**Settings and wizard (7-G).** Settings becomes an index with grouped rows and one sub-page per
group (two-pane on desktop): *Your system* (site and grid, PV and forecasts, battery, tariff – each
opens its wizard step in edit mode), *Devices* (list, add from the gallery, per-device fields),
*Goals and operating mode*, *Home Assistant* (entities and MQTT incl. the manual broker,
notifications), *Advanced* (expert mode, configuration history, backup and import, diagnostics
from 7-I, about/versions). The wizard keeps its ten step ids but shows four stages (Basics: region,
energy import; Your system: grid, PV, battery, tariff; Devices and goals: devices, priorities;
Finish: mode, summary) with a stage progress indicator, one sticky footer (Back, Skip where
allowed, Next), advanced fields behind `Disclosure`, the live preview in the same place on every
step. **Every step and every settings sub-page becomes a lazy chunk** (first-paint relief, 6-M
question 4). The Phase 6 panel fields land here: per-device `para14a` flag and `shed_rank`
(device editor, *Grid* section), the island keep list (`GridConfig` backup `keep_devices`, grid
step), evcc `loadpoint_id` and `topic_prefix` (evcc device editor), the manual broker
(`MqttConfig.broker = manual` with host, port, TLS, user, masked password). All fields exist in
`core` today; the PR changes no validation.

### WP6 – HA surface completion · `ha-integration` (Sonnet)

6-O already announced the read-only grid, battery, EV, heat pump and program entities and wired
the island, §14a and "EV target at risk" notifications; none of that is redone. What is left,
read-only and without a command path:

- **Five site sensors** that are in the catalogue (`ha/mqtt/catalogue.py`, names en/de in the
  backend catalogue) but not in `SUPPORTED`: `savings_today` and `autarky_today` from today's
  `DaySummaryJob.preview` (5-C/5-D, savings against the baseline the history view shows by
  default), `plan_cost_today` from the current plan's intervals of the local day,
  `pv_forecast_error` from the newest `accuracy_day` row of the PV source (MAE, unit per the
  catalogue entry), `next_action` from the plan's next planned action, rendered by the backend
  ICU renderer in the configured language. A missing source gives no value (HA shows
  "unknown"), as in 6-O. Cadence: the existing state publisher's deadbands; the day values at
  most every 5 min.
- **Event types** of the MQTT event entity: `island_start`/`_end`, `para14a_start`/`_end`,
  `program_*`, `cheap_window_*` and `ev_target_at_risk`, fired from the same observations that
  drive the notifications since 6-O (one source of truth; the event fires regardless of quiet
  hours and the push cap, which only govern pushes). The exact type names come from the
  existing catalogue entries; nothing new is invented.
- Golden discovery payloads, `SUPPORTED` updated, en/de names. The device classes and units that
  6-O left `UNVERIFIED` (`plug`, `battery`, `timestamp`, unit `K` without a device class) and
  those of the five sensors (`monetary`, `%`) are checked against the HA core source with the
  `verify-ha-api` skill first.

Depends on 7-A only: the data sources exist on the 6-O tip. If 7-B lands first, nothing changes.

### WP7 – Diagnostics, heat pump live values · `backend-engineer`, `frontend-engineer` (Sonnet)

- **Diagnostics export** (BRIEF §5, bug template): `GET /api/v1/diagnostics` returns a JSON
  document: versions (app, schemas, HA core from `get_config`), architecture, configuration with
  secrets masked and entity ids, device names and HA area names replaced by stable pseudonyms
  (salted hash per export), the last 200 decisions with the same pseudonyms, the connection and
  watchdog state, planner status and solver statistics, `timeseries.db` `size_report`, the
  too-new-`timeseries.db` state (closes the 4-B/4-H follow-up), the last 500 log lines of level
  warning and above with the same redaction. Never coordinates, tokens, passwords or MQTT
  credentials. Built from an allowlist of fields, not a denylist. Tests assert the absence of
  every secret and real id of the demo configuration. Panel: *Settings → Advanced → Diagnostics*
  with a download button and a preview.
- **Heat pump card:** the control state gains (additive) the COP at the current outdoor
  temperature from the device's COP curve (labelled "assumed" when it is the generic curve) and the
  thermal model quality (fit error and whether the planner uses it). OpenAPI and types
  regenerated; the card shows both.
- **Live `flex` feed:** not built by default (decision 9). Built only if the Now redesign shows
  visible lag with the 10 s polling (then: a `flex` block in the existing live snapshot, no new
  message type).

### WP8 – Inverter limit verification procedure · `control-safety` (Fable), `frontend-engineer`

Closes 6-G/6-M: without it `limit_verified` stays false and no limit is ever written. Design in
the ADR-0018 addendum (7-A); summary:

- A procedure object in `app/` (no new writer): it **proposes** `InverterLimitAction` intents with
  `Origin.USER` through the services layer; the gate judges them like any assisted proposal and
  the user confirms each write in the dialog. Precondition: `operation.inverter_mode` is
  assisted (the procedure never raises a mode; the dialog asks the user to set it).
- **Invariants:** X1, X2, X4, X5 and X6 hold unchanged. X2 (an unverified export limit is read as
  an AC limit and must leave house load + battery charging + 500 W) is never waived. Only X3
  ("below the current export only with an exhausted chain") is waived, and only while the gate
  holds an active **verification window**: a new additive `GateInputs` field set by the
  procedure (id, expiry ≤ 10 min, the lowest limit the window allows). Outside the window, or
  for any other origin, X3 applies as before. No change to `Plan`, `Intent`, `Decision` or
  `Reason` (ADR-0011).
- Steps: (1) preconditions – adapter built, limit entity readable, inputs fresh and `OK`, no
  emergency stop, no island, battery not held by SunCore, export ≥ 1 kW **and** ≥ house load +
  battery charging + 1.5 kW, stable for 2 min; (2) read and record the user's current limit
  (the baseline); (3) propose the test limit `max(house + battery charging + 700 W, export −
  1 kW)` (as a percentage of `nominal_ac_w` for `ac_limit`); export must follow within the
  adapter's settle time plus 60 s and the read-back must equal the written value; the procedure
  records whether export fell to about the limit (export semantics) or to about the limit minus
  house and battery (AC semantics) and fails when this contradicts the configured capability;
  (4) release – the baseline is restored and read back, export recovers; (5) result. A failed
  check, a timeout, a rising house load (X2 lease end), an emergency stop, a lost connection or
  closing the dialog releases at once through the gate's release path; a crash is covered by the
  existing restart release (6-G).
- Pass sets `inverter.limit_verified = true` together with the adapter identity token and a
  timestamp (additive fields in `InverterConfig`, config history author `user`); a changed
  identity resets it (existing rule). Fail stores the reason key for the panel; nothing else
  changes.
- Endpoints: `POST /api/v1/inverter/verification` (start, 409 when preconditions fail, with
  reason keys), `GET .../verification` (state machine view), `POST .../verification/abort`.
  Wizard step 5 replaces the disabled block of 6-M with the dialog; the same dialog is reachable
  from *Settings → Your system → Grid*.
- Simulator scenarios: pass (export and AC semantics), semantics mismatch, export does not
  follow, read-back mismatch, house load rises mid-step, connection lost mid-step, emergency stop
  mid-step, crash mid-step (restart releases), window expired, REST and modbus adapters.
  `control-safety` sign-off table in the PR.

### WP9 – Late-car target gap · `qa-engineer` then `optimizer-engineer` / `control-safety`

The scenario `ev_arrives_late` ends at about 77 % of an 80 % target while the plan reports no
shortfall (6-O), so the gap is in execution or in the plan's energy accounting. Step 1 (QA,
Sonnet): instrument the scenario, compare planned and delivered energy per interval, name the
cause (charging losses, the 6 A floor, phase pauses, band hysteresis, plan refresh timing). Step 2:
fix where the cause is – planner (`optimizer-engineer`, Fable) or controller (`control-safety`,
Fable, **CS**). Acceptance: the late car meets a feasible target by its deadline in the simulator
within 1 %-point, without violating G1 or E1–E9; if the target is infeasible the "EV target at
risk" notification (6-O) fires. Whether a second rule is needed for a target the plan meets and
the controller still misses (6-O left it out on purpose) is decided from the root cause and
recorded in §8. Built only if the maintainer confirms question 12 (default yes).

### WP10 – Documentation site · `docs-writer` (Sonnet), `backend-engineer` for CI

- **Layout spike first** (moved from 7-A): a throw-away `mkdocs build --strict` of the current
  `docs/user` with the pinned versions, to confirm the `mkdocs-static-i18n` folder structure
  (`en/`, `de/`), shared assets outside the language folders and the language switcher. Until
  it passes, the plugin behaviour with this layout is `UNVERIFIED`; if it fails, the ADR-0020
  fallback (suffix structure) applies.
- `mkdocs.yml` per ADR-0020: `docs_dir: docs/user`, `mkdocs-static-i18n` with the folder
  structure, Material theme with light/dark palettes from the ADR-0019 accent values, search,
  Mermaid, `navigation.instant` off (static hosting). Pinned versions in a `docs` dependency group
  of `pyproject.toml` (lockfile).
- **Links and assets:** screenshots move from `docs/assets/screenshots/` to
  `docs/user/assets/screenshots/` (one copy, both languages); links from the guides to files
  outside `docs/user` (ADRs, `templates/README.md`, `CONTRIBUTING.md`, `addon/suncore/DOCS.md`)
  become absolute links to the repository on GitHub, so `--strict` passes and the pages still
  read on GitHub.
- `scripts/gen_params.py` writes `docs/user/en/reference/parameters.md` and
  `docs/user/de/reference/parameters.md` (the old `docs/reference/` paths stay as redirect stubs
  for one release); `gen_compat.py` writes `docs/user/<lang>/compatibility.md` (the single
  `docs/user/compatibility.md` becomes a stub).
- New pages en/de: Concepts (planner, controller, safety, shadow/assisted/automatic), FAQ,
  Troubleshooting (incl. diagnostics export), Translate (Weblate), Dashboard recipe (WP11),
  Release notes and upgrade ("export before updating", supported upgrade paths), Security
  (link to `SECURITY.md`), the Phase 5 guides from the tail. Existing guides keep their file
  names; links fixed by `--strict`.
- CI: `docs-lint.yml` gains `mkdocs build --strict` on pull requests; the release
  workflow attaches the site as a ZIP and optionally syncs it to the maintainer's own server
  (changed after the first 7-L commit: no `mike`, no GitHub Pages; question 23). The hosted site
  cannot be opened from the session: the maintainer checks it.
- Screenshots: the final set (all views, phone and desktop, light and dark, en and de; long pages
  desktop only) is generated in 7-P after the design pass; each PNG under 300 kB.

### WP11 – HA dashboard recipe · `docs-writer` (Sonnet), `ha-integration` review

ADR-0021 option A: a page with a ready YAML dashboard (sections view) built only from cards that
ship with HA (`tile`, `entities`, `glance`, `button`, `heading`, `history-graph`; type names
checked in the HA frontend source, `create-card-element.ts`, branch `dev`, 2026-11-25) over the
SunCore MQTT entities: status and mode, energy numbers (the five site sensors of 7-H), next
action, emergency stop and "back to normal", per-device mode, the grid view (6-O), a compact
variant for small wall tablets. The page shows how to find the entity ids instead of guessing
them; card options are verified against the HA frontend source with the `verify-ha-api` skill.
Tested on the maintainer's HA (stage H4).

### WP12 – Weblate onboarding · `i18n-sync` (Haiku), maintainer

- Maintainer: create the Hosted Weblate project (libre plan; the free tier is still `UNVERIFIED`,
  STATUS), connect the GitHub repository, grant push to the `weblate` branch.
- Components (ADR-0020): `frontend` (monolingual JSON, `frontend/src/lib/i18n/locales/*.json`,
  source `en.json`) and `app-options` (HA YAML, `addon/suncore/translations/*.yaml`; the beta
  folder's copy is generated from it by a small sync step in `scripts/` when the option sets are
  equal, checked in CI; otherwise a second component). Checks: placeholders and the ICU
  MessageFormat check of Weblate (flag name `UNVERIFIED` against the Weblate source; verify
  before configuring). The YAML file format id for HA's translation layout is `UNVERIFIED` too.
- Repository: `.github/workflows/weblate-sync.yml` runs on pull requests from the `weblate`
  branch, re-runs `gen_backend_catalogue.py` and `check_reasons.py`, and pushes the regenerated
  files to the PR branch (so a translator cannot leave the backend catalogue stale); messages
  outside the backend renderer's ICU subset fail with a clear message. `CONTRIBUTING.md` and the
  docs page "Translate"; README badge. `.claude/skills/sync-translations` updated for the Weblate
  round trip.

### WP13 – Release readiness · `qa-engineer`, `ha-integration` (Sonnet)

- **Migration and upgrade tests:** frozen SQL dumps per released schema in
  `tests/fixtures/db/` (`suncore_v1.sql` … `suncore_v6.sql`, `timeseries_v1.sql` …
  `timeseries_v3.sql`) produced once from the tagged code with representative rows; tests migrate
  each to the current schema and read every table through the repositories; config documents of
  every section version (`v1` … current) load and migrate; an export from 0.2.0 imports into 1.0;
  newer-than-supported databases are refused with the documented message; a hypothesis test feeds
  random valid old documents through the section migrations.
- **0.2.0 → 1.0 upgrade test:** a CI job starts the `0.2.0` stable image (GHCR) with a seeded data
  directory, stops it, starts the candidate image on the same volume and checks `/health`, the
  configuration, the decision log and that the mode is still shadow. Seeding uses the API of
  0.2.0 only (no hand-made files).
- **Loaded smoke test:** `scripts/smoke_image.sh` gains a `LOADED=1` mode: a Mosquitto container
  (pinned digest) on the same network, the demo with `SUNCORE_DEMO_FLEX=1` and battery control,
  MQTT on (manual broker), a forced replan every minute for 10 min; the peak and the final memory
  must stay below 300 MiB; runs on both architectures on `main`. Because the HA entity service is
  not built in demo mode (§0.1), the demo gains a CI-only switch `SUNCORE_DEMO_MQTT=1` that
  builds it against the manual broker (off by default, logged at start; MQTT commands then act
  on the demo runtime only, which never touches `/data`).
- **aarch64 budgets:** a job on the arm runner the build matrix already uses runs
  `scripts/bench_planner.py` (reference house and full house) and `scripts/bench_load_ml.py`, and
  reports median, worst and the GIL test; fails above 10 s for the full house. A Pi 4 or HA Green
  run by the maintainer or a volunteer is recorded in STATUS (question 14).
- **Versioning:** `scripts/beta_version.py` takes an explicit next base from
  `release-please-config.json` (`release-as`) when it is set, so betas become `1.0.0-beta.<n>`;
  tests extended. The stable `config.yaml` loses `stage: experimental` at the release commit (the
  key's allowed values and default verified against the Supervisor source first);
  `breaking_versions` considered for the schema jumps.
- **Community and repository hygiene:** issue templates match the real diagnostics export,
  labels (`good first issue`, `device-template`, `translation`), Discussions categories,
  `CONTRIBUTING.md` (docs site, Weblate, design tokens), README (status 1.0, badges, docs link),
  `NOTICE` (icons, MkDocs theme if bundled assets are shipped), `addon/suncore/DOCS.md` and
  `CHANGELOG.md` copy rules from the `prepare-release` skill.

### WP14 – Security review · `reviewer` (Fable), `control-safety` for command paths

Output `docs/security/review-1.0.md` (findings table: id, area, severity, status, fix PR) and
`fix(...)` PRs. Scope:

| Area | What is checked |
| --- | --- |
| Exposure | ingress only, no `ports`; the peer check (`172.30.32.2` / loopback), `SUNCORE_ALLOW_ANY_PEER` only for development and logged loudly; `panel_admin` default |
| API | every state-changing route behind the same peer rule; body limits (`BODY_LIMITS`, the 6-M optional items); 422/409 never echo secrets; WebSocket origin |
| HA commands | MQTT command topics: who can publish (anyone with broker access), mode raise opt-in, emergency stop semantics, flood limits; notification action tokens single-use and expiring |
| Verification window | the X3 waiver of 7-J: only with an active window, only `Origin.USER`, expiry enforced, cleared on abort, restart and emergency stop |
| Secrets | Supervisor token never logged; MQTT password stored in clear in `suncore.db` (`REVEAL_SECRETS`) – acceptable with HA's backup encryption or not (question 19); masking in API, export, history, diagnostics; log redaction tests |
| Supply chain | hash-locked `uv.lock` from PyPI only, `npm ci` with lockfile, base and node images pinned by digest, Cosign signatures, Dependabot, CodeQL, a one-off `pip-audit` and `npm audit` with triage |
| App hardening | `homeassistant_api` justification, no `hassio_api`, AppArmor profile option (verify the Supervisor's handling first), read-only `homeassistant_config` map, the s6 service user |
| Data | `/data` contents, backup exclusions, diagnostics pseudonymisation, no telemetry (BRIEF §6) |

### WP15 – Final docs, screenshots, STATUS, final review, release · `docs-writer`, `reviewer`

Final screenshot set (Haiku runs the skill, Sonnet reviews the images), guides updated to the new
navigation names, STATUS, roadmap, architecture §9 (frontend structure, tokens), the release notes
(what is simulator-verified only, schema jumps, "export before updating"), final `reviewer` (Fable)
pass on the whole Phase 7 diff and the `control-safety` read of 7-J and 7-K tables, then the
`prepare-release` skill with the maintainer.

## 3. Pull requests and order

Small stacked PRs, one topic each, `phase-7/<letter>-<topic>`. Every PR gets the `reviewer` agent
before it is opened (findings as `fix(...)` commits); PRs marked **CS** need a documented
`control-safety` sign-off. Open questions go into each PR under "Offene Fragen an den Maintainer".
Frontend PRs attach before/after screenshots.

| PR | Content | Depends on | Agent(s) and model | CS |
| --- | --- | --- | --- | --- |
| 7-A `docs(plan,adr)` plan and ADRs | WP1: this plan, ADR-0019/0020/0021, ADR-0018 addendum | Phase 6 tip (`phase-6/o-gaps`) | `architect` (Fable) | – (the addendum is read by `control-safety` in 7-J) |
| 7-B `chore` integrate the Phase 5 tail | WP2 (skipped if `main` has both stacks) | 7-A | `backend-engineer`, `frontend-engineer` (Sonnet) | CS read of conflicts in `safety/` and the registry bounds |
| 7-C `feat(sim,app)` demo flex devices | WP3 | 7-B | `backend-engineer` (Sonnet) | – |
| 7-D `feat(frontend)` tokens, components, shell, chart theme | WP4; **review stop 1** | 7-C | `frontend-engineer` (Sonnet; token spec Fable) | – |
| 7-E `feat(frontend)` Now view and cards | WP5 Now | 7-D | `frontend-engineer` (Sonnet) | – |
| 7-F `feat(frontend)` Plan and Analysis | WP5 Plan, Analysis | 7-D | `frontend-engineer` (Sonnet) | – |
| 7-G `feat(frontend)` Settings, wizard, panel fields | WP5 Settings and wizard; **review stop 2** after it | 7-E, 7-F | `frontend-engineer` (Sonnet) | CS read (fields feeding G1–G6) |
| 7-H `feat(app,ha)` site sensors and event types | WP6 | 7-A | `ha-integration` (Sonnet) | – |
| 7-I `feat(api,app,frontend)` diagnostics, heat pump live values | WP7 | 7-E (cards), 7-G (settings page) | `backend-engineer`, `frontend-engineer` (Sonnet) | – |
| 7-J `feat(app,safety,frontend)` inverter verification | WP8 | 7-G | `control-safety` (Fable), `frontend-engineer` | **CS** |
| 7-K `fix(sim,planner/controller)` late-car gap | WP9 (if question 12 = yes) | 7-B | `qa-engineer`, then `optimizer-engineer` or `control-safety` (Fable) | **CS** if the controller changes |
| 7-L `docs(site)` MkDocs site and dashboard recipe | WP10 (spike first), WP11 | 7-A (skeleton), 7-B (reference), 7-H (recipe sensors) | `docs-writer` (Sonnet), `backend-engineer` (CI) | – |
| 7-M `chore(i18n)` Weblate | WP12 | 7-L, 7-G (catalogues settled) | `i18n-sync` (Haiku), maintainer | – |
| 7-N `test,ci` release readiness | WP13 | 7-C; final runs after 7-J | `qa-engineer`, `ha-integration` (Sonnet) | – |
| 7-O `docs(security)` security review and fixes | WP14 | 7-E … 7-N | `reviewer` (Fable), `control-safety` | **CS** for command-path fixes |
| 7-P `docs` screenshots, STATUS, final review, release | WP15 | all, acceptance §6 | `docs-writer`, `reviewer` (Fable), maintainer | final CS read of 7-J, 7-K |
| 7-Q `feat(frontend)` Phase-6 fields in Settings | WP5 follow-up (question 2 of review-7g) | 7-J | `frontend-engineer` (Sonnet) | CS read (fields feeding G1–G6) |

```text
7-A ─► 7-B ─► 7-C ─► 7-D ─┬► 7-E ─┐
                          └► 7-F ─┴► 7-G ─┬► 7-I
                                          └► 7-J
7-A ─► 7-H ─► (7-L recipe page)
7-B ─► 7-K
7-A ─► 7-L ─► 7-M (also needs 7-G)
7-C ─► 7-N (final runs after 7-J)
7-E … 7-N ─► 7-O ─► 7-P ─► release 1.0 (after §6)
```

Branch order A, B, C, D, E, F, G, H, I, J, K, L, M, N, O, P; the arrows say what a PR needs. The
design line (7-C … 7-G) and the backend line (7-H, 7-K, 7-N) may run in parallel (at most two
subagents); 7-H and 7-L can start right after 7-A. 7-N needs 7-C for the flex demo of the loaded
smoke test. After every WP: `./scripts/check.sh`, frontend `npm run verify` where touched,
`pytest -m simulator` for new scenarios, markdownlint for docs, commit and push.

**Review stops.** Stop 1 (after 7-D): the shell, the tokens and a sample card in light and dark on
phone and desktop; the maintainer answers within a few days or the default applies. Stop 2 (after
7-G): the full before/after gallery of every view; changes requested here are made in a `fix`
commit on 7-G before 7-I and 7-J build on it.

## 4. Tests and verification

| Layer | Tool | What |
| --- | --- | --- |
| Tokens | Vitest, `check-tokens.mjs` | contrast pairs in light and dark (criterion 2); no colour literals outside the token files; the chart theme reads tokens (snapshot of the option defaults) |
| Components | Vitest + Testing Library | `Card` collapse and ARIA (`aria-expanded`, heading levels), `Sheet` focus trap and Escape, `SegmentedControl` arrow keys, `Button` disabled and busy states |
| Views | Playwright against the demo (`SUNCORE_DEMO_FLEX=1`) | Now, Plan, Analysis tabs, Settings groups, wizard stages; deep links `#/decisions`, `#/whatif`, `#/?device=`; phone, tablet, desktop |
| Accessibility | axe in Playwright | every view and wizard step, light and dark, phone and desktop; keyboard walk-through of the emergency stop, a mode change, a proposal confirm, the wizard |
| Visual | screenshots skill | before/after sets per frontend PR; the final docs set |
| Bundle | `npm run size` | criterion 3 after every frontend PR |
| HA surface | pytest | golden discovery payloads for the five site sensors and the new event types; values from `day_summary` preview, `accuracy_day` and the plan; nothing announced without a producer; events fire once per observation edge |
| Diagnostics | pytest | no secret, token, coordinate, real entity id or name in the export of a configuration seeded with known values; pseudonyms stable within one export |
| Inverter verification | pytest, hypothesis, `-m simulator` | the procedure only proposes through the services layer (boundary test); X3 is waived only inside an active window for `Origin.USER`, X1/X2/X4–X6 never (property test); every abort path releases and reads back; `limit_verified` only after a pass; identity binding; scenarios of WP8 |
| Late car | `-m simulator` | the WP9 acceptance; no G1 or E-invariant violation |
| Migrations | pytest, hypothesis | WP13 fixtures and documents; refusal of newer schemas |
| Upgrade | CI job | 0.2.0 image → candidate image on one volume |
| Budgets | smoke test, benchmarks | loaded RSS on both architectures; planner on aarch64 |
| Docs | `mkdocs build --strict`, markdownlint, `gen_params.py --check`, `gen_compat.py --check`, Mermaid parse | every PR touching `docs/user` |
| i18n | `check_reasons.py`, `gen_backend_catalogue.py --check`, Vitest ICU parse | Weblate PRs and every PR with new keys |

No hardware in the session: the simulator stays the acceptance test for the control logic; the
maintainer's system is the acceptance test for everything in §6.

## 5. Risks

| # | Risk | Impact | Mitigation |
| --- | --- | --- | --- |
| R1 | The design pass becomes a rewrite and breaks behaviour | regressions in safety-relevant UI (emergency stop, mode switch, confirmations) | presentation only; stores, API calls and test ids unchanged; the existing Playwright suites must pass unchanged in every view PR |
| R2 | Taste disagreements late | rework | review stop 1 on the shell and tokens before the views; stop 2 before anything builds on 7-G |
| R3 | HA theme variables give low contrast in a user theme | unreadable panel | contrast is tested for our defaults only; document; the bridge already falls back when the parent is unreachable; no automatic override of user themes |
| R4 | First-paint budget breaks after the Phase 5 merge | CI red | lazy wizard steps and settings sub-pages in 7-G; 7-B records the merged figure; tokens add about 2 kB |
| R5 | `color-mix()` unsupported in an old companion-app webview | wrong tints | a static fallback declaration before every `color-mix()` |
| R6 | Phase 5 tail merge conflicts hide a safety change | unsafe bounds | CS read of the conflict resolutions; boundary and safety tests unchanged |
| R7 | MkDocs ecosystem end of maintenance | docs build breaks later | pinned versions and lockfile, Markdown sources stay portable, Zensical evaluation before 2027-05-05 (ADR-0020) |
| R8 | Weblate PRs break generated files or the backend ICU subset | red CI, lost translations | `weblate-sync` workflow regenerates; clear failure text; ICU check in Weblate |
| R9 | The verification procedure leaves a limit set or causes import | lost PV or import | X2 never waived; X3 waiver bound to a short window; gate release on every abort path, read-back, crash recovery releases, CS sign-off, assisted only |
| R10 | Hardware acceptance needs surplus (winter) | 1.0 slips to spring | stages H0–H6 run now; H7 decision in question 10; release candidates as betas meanwhile |
| R11 | Diagnostics export leaks personal data | privacy | pseudonyms, allowlist of fields (not a denylist), tests with seeded secrets, security review |
| R12 | Upgrade from 0.2.0 fails on a real installation | data loss | upgrade CI job, migration fixtures, release notes "export before updating", refusal instead of silent loss |
| R13 | aarch64 CI runner is much faster than a Pi 4 | budget looks met but is not | a Pi 4 / HA Green run requested (question 14); the planner keeps its 8 s budget and heuristic fallback |
| R14 | Sixteen stacked PRs drift while the maintainer reviews Phases 5 and 6 | rebase work | 7-B first; small PRs; the design line and the backend line touch different files |
| R15 | The docs layout spike fails (static-i18n folder mode with shared assets) | 7-L slips | ADR-0020 fallback: suffix structure (`page.de.md`) in one folder; decided in the first commit of 7-L |

## 6. Maintainer hardware acceptance (1.0 gate)

Everything `UNVERIFIED (hardware)` in STATUS and in phase 6 §9, as steps on the maintainer's
system (HA OS, amd64 KVM, Kostal Plenticore G3 L, BYD HVM, KSEM G2, BackUp Switch G3, Tibber,
Solcast, LG ThinQ). Report each step as **ok** or **Abweichung** with a screenshot or log excerpt
in one GitHub issue "1.0 acceptance" (the lead opens it from this list). **Blocking** steps must be
ok or have an accepted workaround before 1.0; the others are recorded and do not block.

### H0 – Preparation (blocking)

1. In SunCore: *Settings → Advanced → Backup* → export the configuration; keep the file.
2. Create a full HA backup (HA's backup page).
3. Install the beta `1.0.0-beta.<n>` (or the newest beta) from the SunCore repository; note the
   version and the HA core and OS versions in the issue.

### H1 – Install, panel and basics (blocking)

1. Note the exact HA menu path and labels you used to add the repository, install the app and
   show it in the sidebar (en and de); they replace the `UNVERIFIED` menu names in the docs.
2. Open the panel: it loads, follows your HA theme (switch HA between light and dark; the panel
   follows), the emergency stop is visible, the mode chip says *Shadow*.
3. After 24 h of running: the app's memory as shown by HA's app page (and, if possible, `docker
   stats` from the SSH app) – must be below 300 MB. Note CPU at idle.
4. Open *Settings → Advanced → Diagnostics*, download the export and check that it contains no
   entity ids, names, coordinates or passwords of yours.

### H2 – Shadow run, live data (blocking; Phase 3 stage A)

1. Keep everything in shadow for 2 days.
2. No "paused" or "stale data" banner appears for the battery SoC (SunSpec) or the LG power
   sensor; the system check in the wizard summary is green.
3. Without surplus the decision log stays (nearly) empty; note any entry you do not understand.
4. Note how often your plugs and power sensors report an unchanged value (Developer tools →
   States, `last_reported`); this resolves the cadence assumptions.

### H3 – Forecasts, tariff, planner (blocking; Phase 4)

1. Wizard step 4: Solcast found, its forecast appears in the plan view; if you also map the
   Workday and weather entities, the load forecast shows workday/weekend profiles.
2. In the app log after the first start: the history rebuild says it read the recorder
   statistics (the Supervisor proxy passes `recorder/statistics_during_period`), and the energy
   preferences were read (`energy/get_prefs`, `energy/solar_forecast`).
3. Wizard step 6: Tibber prices appear for today; note the local time tomorrow's prices arrive.
   Compare Tibber's price with your bill: does `total` include grid fees?
4. Plan view for 2 days: are the reasons, the evening target and the morning buffer plausible?
   Note the planner's run time from the status chip.
5. Weather integration: does it offer hourly forecasts (the load model asks for them)?

### H4 – Home Assistant entities and notifications (blocking; Phase 6 stage A)

1. With the Mosquitto broker app installed: *Settings → Home Assistant* shows "connected"; in HA
   the SunCore device appears with its entities, in your language, including the grid view
   (month peak, grid state, §14a, island), the battery device (action, lease) and the five site
   sensors (savings, autarky, planned cost, forecast error, next action) with values.
2. Restart Home Assistant: the entities come back (birth message). Stop the SunCore app: the
   entities turn unavailable within a minute (last will). Start it again.
3. Press the SunCore *Replan* button, set a device's boost duration number, toggle a device's
   auto switch **down** (automatic → shadow is allowed): the change appears in the panel and the
   decision log; raising from HA is refused while the opt-in is off.
4. Restart the Mosquitto app: SunCore reconnects without a restart.
5. *Settings → Home Assistant → Notifications*: pick your phone's `notify.mobile_app_…`, send the
   test message; it arrives in your language. Note whether the confirm/reject buttons appear on a
   proposal later (Supervisor token may subscribe to `mobile_app_notification_action`).
6. Quiet hours: a test during quiet hours is held back for non-critical categories.
7. Build the dashboard from the recipe page; all cards show values.

### H5 – Grid section (blocking; Phase 6)

1. Wizard step 3: your 13 500 W export limit is shown as static (enforced by the inverter);
   §14a stays "not active"; peak shaving off.
2. Backup switch: find the entity that shows island operation of the BackUp Switch G3 (if any)
   and note its states during normal operation; map it or skip. Do **not** cause an outage for
   the test.
3. *Analysis → History*: the month peak and grid events section shows data.

### H6 – Demo flex scenarios (blocking; Phase 6 exit)

1. Start the demo (`demo_mode: true` in the app options, restart; switch back afterwards). The
   demo never touches your data.
2. EV card: set mode *Target* 80 % by a time; follow the plan's charging windows; note whether
   the target is reached.
3. Washing machine card: arm "finished by" a time; the plan shows the start; the job starts once.
4. Heat pump card: SG-Ready state, lift, COP (marked "assumed") and model quality are shown.

### H7 – First live writes with real surplus (blocking unless question 10 decides otherwise)

1. On the first day with real surplus: are the "would have" entries plausible at noon?
2. Switch **only the LG climate** to automatic (confirmation dialog with the identity token).
   The first writes show `accepted`, not `failed`; the unit reaches the set-point.
3. Press the emergency stop: the climate returns to your own setting; "Back to normal" restores
   SunCore's control only after confirmation.
4. Change the climate by hand while SunCore controls it: SunCore detects the override and keeps
   its hands off until the configured time.
5. Note whether `lg_thinq` raises an error on `set_temperature` (the `step is None` case) and the
   push latency after a command.

### H8 – Battery (not blocking; Phase 4)

1. Enable the disabled Kostal `Battery:MinSoc` number entity, map it in step 5 ("Kostal
   Plenticore, minimum SoC"), compare the battery and grid power signs with the inverter display.
2. Battery to *assisted*; confirm the first proposal; watch the read-back (35 s settle assumed)
   and whether out-of-range values are clamped or rejected.
3. Optional, with the documented procedure only: enable external battery management via Modbus,
   add the modbus hub, measure the §3.5 fallback timer (Watchdog switch of the app off,
   `docker kill`, abort criteria as in the guide), then set `battery.fallback_measured`. Note the
   U32 word order of register 1288 and the modbus `scan_interval`.

### H9 – Inverter limit verification (not blocking; needs 7-J)

1. Prefer the REST limit (`Inverter:ActivePowerLimitation`): map it in step 5, set the inverter
   to *assisted*, start the verification dialog at midday with clearly more export than house
   load, confirm each step; the export follows the lower limit and returns after the release.
   The dialog reports whether the value limits export or AC power; note whether it survives an
   inverter restart (check after the next restart).
2. Only if you want the modbus path: create a modbus sensor on register 533 and check whether it
   shows the written value, and whether the inverter offers a communication timeout.
3. Watch whether curtailed PV is held exactly constant (it would trip the frozen-PV check).

### H10 – Later hardware (not blocking for 1.0)

Wallbox (generic template, phase switching, cloud polling), evcc (MQTT on your broker, `smart`
behaviour, publication interval, mode reset at unplugging), heat pump (SG-Ready contact mapping
from its manual), program plug (does the appliance resume after power returns), §14a control box,
Kostal REST/Modbus details listed in STATUS. These stay "simulator-verified" in the 1.0 release
notes, shadow by default and capped at assisted until `behaviour_confirmed`.

### Budget measurements outside the maintainer's system

- aarch64 planner and load model benchmarks and the loaded smoke test run in CI (7-N).
- A Pi 4 or HA Green run of `scripts/bench_planner.py` inside the container (question 14).

## 7. Out of scope for Phase 7

The companion integration and a custom Lovelace card (after 1.0, ADR-0021); HA commands for EV
mode/target, program arming, comfort band and battery settings (6-O, after 1.0); the standalone
container (roadmap "optional"); grid pre-heating execution, `generic.heat_pump_select`,
`button.press` remote start, evcc plan clear and mode reset; built-in PV/price fallbacks,
calibration charging, per-phase imbalance limits, V2H/V2G, several vehicles per charger, EEBus and
the certified §14a path; a docs site in other languages than en and de; a design for HA's own
dashboard look beyond the recipe; any change of the contracts `Plan`, `Intent`, `Decision`,
`Reason` (ADR-0011).

## 8. Deviations during implementation

(Filled in per PR, as in Phases 5 and 6.)

### 7-A

- The plan draft was written before 6-O was on the branch; this revision rebases it on
  `phase-6/o-gaps`. 6-O closed the island, §14a and "EV target at risk" notifications, the
  read-only grid, battery, EV, heat pump and program entities and the `notify.quiet_hint` text;
  WP6 now covers only the five site sensors and the event types, and 7-H depends on 7-A instead
  of 7-B because `day_summary`, its preview and `accuracy_day` are already on the 6-O tip.
- The Phase 6 stack contains Phase 5 up to 5-H; only 5-E and 5-I … 5-L are missing (the draft
  named ADR-0015 as missing; the ADR is in the tree, its implementation is not).
- Docs versions re-checked: Material 9.8.1 is the newest release (not 9.7), with end of life on
  2027-05-05; `mkdocs-static-i18n` 1.3.1. The draft's statement that MkDocs 1.x is closed to
  outside contributors was not found in the cited post and is dropped.
- ADR-0020 stays one ADR for the docs site and the translation workflow (the docs translation
  path ties them together); no second ADR number is used.
- The ADR-0018 addendum keeps X2 and waives only X3 inside a verification window (the draft's
  test limit `max(export − 1 kW, 0.5 × export)` would have been rejected by X2 and X3 on most
  days); preconditions and the test limit changed accordingly (WP8).
- The MkDocs layout spike moved to the first commit of 7-L (it needs a build).
- New in WP13: `SUNCORE_DEMO_MQTT=1` (CI only), because the HA entity service is not built in
  demo mode.

### 7-B

- Merged `origin/phase-5/l-docs` (an ancestor check confirmed it contains 5-E, 5-I, 5-J and 5-K).
  Conflicts were unions: `docs/STATUS.md` (Phase 5 entries 5-L, 5-K, 5-J inserted before 5-F; the
  maintainer questions of #38-#50 kept as their own section), the two app `DOCS.md`,
  `scripts/check.sh`
  and CI (both generator checks), `check_reasons.py`, the config section tables
  (`core/config.py`, `storage/config_store.py`, `sim/demo_config.py`: `expert` next to `mqtt`,
  `notifications`, `inverter`), `app/runtime.py` (expert overrides, backtest jobs, flex state and
  grid store side by side), `api/app.py` (params, backtests and flex routes) and three tests.
  `openapi.json` and `schema.d.ts` were regenerated, not merged. The i18n catalogues merged
  without conflict (2415 keys each, no duplicates).
- `frontend/scripts/bundle-size.mjs`: kept the Phase 6 form (`catalogue-*` chunks, one language
  counts); the Phase 5 variant only matched `catalogue-(en|de)`.
- No conflict in `suncore/safety/` or `suncore/controller/`. The merge adds `SAFETY_LIMITS` and
  `inputs_max_age_ticks_within` to `suncore/core/control.py` and the registry in
  `suncore/core/params.py` without touching Phase 6 code. The registry holds 32 parameters of the
  controller, planner, tariff and forecast groups; none of the Phase 6 settings (EV, heat pump,
  programs, grid limits, notifications, inverter) is a registry parameter yet (they are device or
  site configuration), so WP2 added none ("no new behaviour").
- Merged bundle, first count (one language, parameter catalogue not counted): first paint 128.3 kB
  against 125 kB, total 254.1 kB against 250 kB (R4). Follow-up in the same PR: `Setup` and
  `Settings` became lazy routes (dynamic `import()` with the `app.loading` state), which brings the
  first paint to 113.2 kB. `bundle-size.mjs` now counts what one user downloads: the larger main
  catalogue (`catalogue-en|de`) plus `catalogue-params` in full (one chunk with both languages,
  loaded by the expert area, and English is the fallback so both are needed). The total is 262.3 kB
  against 250 kB: lazy loading does not shrink a total that sums all chunks, so the 12.3 kB are
  content (what-if 12.7, expert 6.4, parameter catalogue 5.4, about 180 keys).
- Budget split pending maintainer decision; option A implemented: `bundle-size.mjs` reports the
  standard user path (limit 250 kB, everything except ECharts and the expert extras) and the
  expert extras (new limit 30 kB: the `ExpertArea` and `WhatIf` entries, `catalogue-params` and
  the chunks only they import). The extras are found from the Vite manifest by source file
  (`scripts/bundle-classify.mjs`, unit-tested), not by hashes. Numbers: first paint 113.2 kB,
  standard path 236.9 kB, expert extras 25.4 kB; ECharts chunks unchanged. Budgets for first
  paint and ECharts are unchanged.

### 7-N, part 1 (release readiness; branch `phase-7/n-release`, on 7-B)

Part 2 (community hygiene) is below; the final runs after 7-I and 7-J are still open.

- **Frozen dumps: one, not nine.** Only `v0.2.0` exists as a tag (`git tag`, `git ls-remote
  --tags`), and it ships `suncore.db` schema 1 and no `timeseries.db`. `suncore_v2.sql` …
  `suncore_v6.sql` and `timeseries_v1.sql` … `timeseries_v3.sql` were never released, so nothing
  was invented for them. `tests/fixtures/db/suncore_v1.sql` and
  `tests/fixtures/release/export_0.2.0.json` come from `scripts/gen_release_fixtures.py`: it
  extracts the tag with `git archive`, imports it in an isolated child interpreter and seeds a
  data directory through the released HTTP API (`PUT /api/v1/config/site`, the safety gate for
  three shadow decisions, `GET /api/v1/config/export`); the one `learned` row is a raw
  `INSERT` because 0.2.0 has no writer for that table. `updated_at` is fixed, so a re-run is
  byte-identical. `release/MANIFEST.json` pins the SHA-256 of the released
  `0001_initial.sql`, and a test fails if that file is ever edited. Each future release adds its
  dump with the same generator (`--tag vX.Y.Z`); the upgrade chain for the unreleased schemas
  stays covered by `test_phase5_storage.py` (built from the shipped migration files).
- **Config section documents of every version.** Only `site` v1 is a released document. The
  hypothesis tests build valid v1 documents of `site`, `forecast`, `tariff` and `goals` (the
  four sections that have migrations; a guard test fails when a fifth gains one) from the models'
  documented v1 shapes and push them through the migrations; the fixtures of Phases 3 and 4
  (`export_v1.json`, `export_phase3.json`) are hand-made and say so.
- **Newer than supported.** The message is `SchemaTooNewError`'s text ("database schema version N
  is newer than the supported M"); tests cover `Database.open`, `open_timeseries`, the import and
  the process (`python -m suncore` exits 1, file untouched). The process logs it as `app.crashed`
  with a traceback; a friendlier `app.schema_too_new` event is a possible follow-up for `app/`,
  not changed here.
- **Upgrade job.** `scripts/upgrade_test.sh` runs as steps of the `build` job (every event, both
  architectures on `main`), so it tests the image that was just built and needs no second build.
  Old image: `ghcr.io/pxljake/suncore@sha256:05641188…3b32`, the multi-arch index of tag `0.2.0`
  (looked up on GHCR 2026-11-25: anonymous pull works, `linux/amd64` and `linux/arm64`, image
  name and tag scheme match `build.yml`: `ghcr.io/<owner>/<arch>-<image>:<version>` per arch,
  `ghcr.io/<owner>/<image>:<version>` for the manifest). 0.2.0 is started on a Docker volume with
  `SUNCORE_HA_URL` pointing at a closed port (not supervised, so the API is loopback-only like in
  the smoke test; the app retries the connection), seeded through its API
  (`scripts/upgrade_probe.py seed`), stopped; the candidate starts on the same volume
  (`verify`: `/health`, mode shadow, site entities, export, decision log) and stops cleanly;
  finally 0.2.0 must refuse the upgraded database (downgrade). Two consequences: 0.2.0 writes no
  decisions (nothing submits to its gate), so the log is empty in the real run (rows are covered
  by the frozen dump test); and a downgrade from 1.0 to 0.2.0 is refused by design, which belongs
  in the release notes (question 26). Rehearsed locally without Docker: the real 0.2.0 code
  seeded a data directory over HTTP, the current code started on it and passed `verify`, and the
  0.2.0 code then exited 1 with the refusal.
- **Loaded smoke.** `LOADED=1 scripts/smoke_image.sh` (steps in the `build` job on `push` to
  `main` and manual runs, both architectures): Mosquitto `eclipse-mosquitto:2.0.23@sha256:6a332cc7…2ad9`
  (the multi-arch index; digest taken from Docker Hub's `docker-content-digest` and checked
  against the SHA-256 of the manifest body; 2.0.23 is the newest `2.x.y` tag on 2026-11-25),
  `SUNCORE_DEMO_FLEX=1` (arrives with 7-C; before that the variable is ignored),
  `SUNCORE_DEMO_BATTERY_CONTROL=1`, `SUNCORE_DEMO_MQTT=1`, the manual broker through
  `PUT /api/v1/config/mqtt`, `POST /api/v1/plan/replan` every 60 s for 600 s (the API debounces
  event-triggered runs to one per minute, so this is the most it takes), memory by `docker stats`
  every 15 s, limit 300 MiB for the peak and the final value, broker still connected at the end.
  The API contract of this phase (PUT, status `connected`, replan 202) was run locally against the
  real app with the test stub broker.
- **`SUNCORE_DEMO_MQTT=1`.** `Settings.demo_mqtt` (env only, no app option), logged as
  `app.demo_mqtt` at start; `build_ha_entities` builds the service in demo mode only with it.
  MQTT commands then act on the demo runtime, whose database is a throw-away one. `settings.py`
  conflicts textually with 7-C at the neighbouring `demo_flex` field (a union, tried in a scratch
  merge).
- **aarch64 job.** `.github/workflows/bench-arm.yml` on `ubuntu-24.04-arm` (the runner label comes
  from `home-assistant/builder` `prepare-multi-arch-matrix@2026.09.0`, which `build.yml` already
  uses; read from its `action.yml`): reference and full house (median and worst of 5; the full
  house fails above 10 s via the new `bench_planner.py --fail-above-s`), the load model (above its
  1 s budget the job only warns) and `tests/planner/test_gil.py`. The step summary carries the
  numbers; the first run fills the STATUS rows.
- **Versioning.** `beta_version.py` reads `release-as` of package `.` from
  `release-please-config.json` and uses it as the base when it is above the stable version (a
  stale value is ignored), so the betas become `1.0.0-beta.<n>`. The key is **not set yet**:
  release-please's schema marks `release-as` as deprecated in favour of a `Release-As:` commit
  footer (read 2026-11-25), and setting it also retargets the open release PR #17 (question 25).
  The Supervisor `stage` key was verified in `supervisor/apps/validate.py` (line 475,
  `vol.Optional(ATTR_STAGE, default=AppStage.STABLE)`) and `supervisor/const.py` (`AppStage`:
  `stable`, `experimental`, `deprecated`, read 2026-11-25): removing the key gives `stable`, and
  the app linter rejects an explicit default, so part 2 deletes the line rather than writing
  `stage: stable`. `breaking_versions` exists (`[version_tag]`, default `[]`, same file, line
  562); listing `1.0.0` would keep auto-update away from the schema jump. What the Supervisor does
  with it for the installed versus the store's `config.yaml` is not verified (`UNVERIFIED`, part 2).
- **Not run in the session** (no Docker daemon, `actionlint` and `shellcheck` not installed):
  the three CI jobs. Checked instead: YAML parses, `bash -n`, the rehearsals above.

### 7-N, part 2 (community hygiene; branch `phase-7/n-hygiene`, on 7-M with 7-N part 1 merged)

- **Merge:** `phase-7/n-release` into `phase-7/m-weblate`; conflicts only in STATUS and this plan
  (both sides kept). Both branches had added §10 questions 23 to 25 (7-L, 7-M and 7-N); the
  7-N ones are now **25, 26, 27** (betas as `1.0.0-beta.<n>`, no way back to 0.2.0, Mosquitto
  digest); 7-L's 23 (GitHub Pages) and 7-M's 24 (Weblate) are unchanged. References inside
  7-N's text and the STATUS table were renumbered. Question 27 has no reference elsewhere.
- **Existing, kept:** `CODE_OF_CONDUCT.md` (Contributor Covenant 2.1, full text, contact e-mail
  of the maintainer), `SECURITY.md`, the three issue forms and `config.yml` already existed.
  Changes: the bug form and `SECURITY.md` point to *Settings → Advanced → Diagnostics* and
  `GET /api/v1/diagnostics` as written in WP7. **That route and panel are not on this branch
  yet (7-I)**; the forms say to attach the log if the version has no panel. The device form's
  label is now `device-template` (was `template`). `config.yml` gains the docs site link
  (`site_url` of `mkdocs.yml`, not published yet). `.github/labels.yml` lists `bug`,
  `enhancement`, `triage`, `device-template`, `good first issue`, `translation`; nothing syncs
  it. The plan names Discussions categories: that is a repository setting (not done here).
- **README:** badges (CI, CodeQL, docs lint, licence, add-repository button of
  `my.home-assistant.io`), feature list, install steps, status text for 1.0. No
  `SUNCORE_DOCS_URL` exists in the repository; the docs link is the `site_url`. `UNVERIFIED`:
  the button's redirect URL (written from memory of the HA badge format, not fetched) and the
  site.
- **`NOTICE`:** nothing in the tree carries a third-party licence header or vendored file. Open
  point: the bundled `echarts` (Apache-2.0) and `intl-messageformat` are not named, and the
  closing sentence promises a generated third-party notice in each release image that no script
  or Dockerfile step produces. Left unchanged (no verifiable notice text offline); decision for
  the security review (7-O) or the maintainer.
- **`addon/suncore/config.yaml`:** `stage: experimental` deleted (Supervisor default `stable`,
  see part 1). `suncore_beta` keeps `stage: experimental` (generated by the bump script).
  `breaking_versions` not set (question 26).

### 7-C

- Built as specified: `SUNCORE_DEMO_FLEX=1` (default off; on in `frontend/playwright.config.ts`)
  adds `wallbox` (`generic.wallbox`), `washer` (`generic.program_plug`) and `heat_pump`
  (`generic.heat_pump_sg_ready`) from `SimWallbox`, `SimProgram` and `SimHeatPump`
  (`suncore/sim/demo_flex.py`); the configs come from `build_device_config`, like the scenarios.
  All three run in shadow; nothing in `controller/` or `safety/` changed.
- "Arrives late" is the *request*, not the arrival time: the car (60 kWh, 30 %) is plugged in at
  08:00 scenario time, so it is connected at every demo start time, and the runtime EV state asks
  for 80 % by the next 07:00 (numbers of `ev_arrives_late`). The washer is loaded at 10:30 with a
  job armed at start (through `Runtime.arm_program`, in the throw-away database) with the
  deadline six hours ahead. A one-shot job was gone after about 13:00 scenario time, so the
  tablet run (the last project, hours of demo time later) found no job card: the sim user now
  loads the machine again after each programme and `demo_flex_user` arms a job per load.
  The heat pump's store starts at 48.5 degrees with an evening-only draw profile; with
  the default morning draw it heated for hours before 09:30 and drained the demo battery.
- Effect on the existing demo: the plan now gives the battery the surplus first (a plan band), so
  the heating rod no longer shows "would run" at 09:30 and the e2e test of the site summary checks
  "running 0" and the shadow badge instead. The demo's flex entities have registry devices
  (`registry.*(flex=True)`) so the picker's "same device" rule keeps working.
- E2E: device cards 3 to 6, wizard review keeps 6 devices, decisions specs pick a device with a
  card, the Phase 6 spec's seeded washer became `dryer` (the demo owns `washer`); new spec
  "the demo shows the flexible loads". Registry accessors and `RecordingConnection` take `flex`.

### 7-D

- Based on `phase-7/b-phase5-tail`, not on 7-C (7-C runs in parallel on a sibling branch); the
  after screenshots therefore lack the EV, washing machine and heat pump demo devices.
- **Tints:** ADR-0019 asks for "a static fallback declaration in front of every use". That does
  not work for custom properties (an unsupported `color-mix()` inside `var()` makes the use
  invalid at computed-value time, it does not fall back to the previous declaration). The static
  tints are declared per scheme instead and the `color-mix()` versions replace them inside
  `@supports` (selector `:root:root:root` so it outranks the scheme blocks). The contrast test
  checks both.
- **Status tokens:** `--sc-<status>` is the base colour (text and icons on surfaces, text on its
  own tint), `-bg` the tint, `-fg` the text on the solid base colour.
- **Components:** `Card`, `SectionHeader`, `Stat`, `Chip`, `Button`, `FormRow`, `EmptyState`,
  `Loading`, `Banner`, `SegmentedControl`, `Disclosure`, `Icon`. `Sheet` (and `ConfirmDialog` on
  it) moves to 7-G, where the settings filters and the wizard need it; `ConfirmDialog` is restyled
  on the tokens meanwhile. The shell uses `Button`, `Chip`, `Banner`, `Icon` and `Loading`; the
  views keep the global classes, which are restyled on the tokens (cards, buttons, inputs,
  notices, chips).
- **Shell:** the top bar is sticky on every size, so the emergency stop is always in view. Phone:
  mark, mode chip, connection dot (text only when not live), expert switch as an icon (the text
  stays its accessible name) and the emergency stop with the short label "Stop"/"Not-Aus" (the
  accessible name stays "Emergency stop", WCAG 2.5.3). Tablet: destinations in a second row.
  The expert switch stays in the top bar until 7-G moves expert mode into *Settings → Advanced*.
  Sticky bars inside views (wizard actions, parameter save bar) sit above the bottom bar through
  `--sc-sticky-bottom`.
- **Chart theme:** the plan and history/what-if charts read their colours from the tokens. The
  house line is now the energy palette's slate (was the text colour) and the plan's device line
  the device green (was the info blue). The legend stays at the top (the plan chart computes its
  grid from the legend rows); moving it to the bottom belongs to 7-F.
- **Icons:** own line drawings (Apache-2.0, `NOTICE`) instead of a third-party set, so no licence
  question arises.
- **Screenshots:** `e2e/review-shots.spec.ts` (`REVIEW_SHOTS_DIR`) takes the review set (Now,
  Plan, Analysis, Settings, PV step; 390×844 and 1280×800; light and dark; English) at device
  scale 2. Before: `docs/assets/screenshots/before/` (taken on the base commit with only this spec
  added), after: `docs/assets/screenshots/after-7d/`; the PNGs are palette-quantised to keep the
  repository small. The `SCREENSHOT_SET` switch of `screenshots.spec.ts` was not added; the
  separate spec does the job without touching the docs set.
- **Budgets:** first paint 113.2 → 118.9 kB (tokens and shell CSS +2.2 kB, `Button`, `Chip`,
  `Banner`, `Icon`, `Loading` in the entry chunk), standard path 236.9 → 243.7 kB, expert extras
  25.4 kB, ECharts chunks unchanged. Within the budgets (125 / 250 / 30 kB); the 115 kB target of
  criterion 3 depends on the lazy wizard steps and settings sub-pages of 7-G.

### 7-E

- Based on `phase-7/d-design-shell` with `phase-7/c-demo-flex` merged, so the screenshots show
  the wallbox, washing machine and heat pump (`SUNCORE_DEMO_FLEX=1`).
- **Energy now:** the flow is HTML, not an SVG with text: the nodes are the list items of
  "Current power values" (values once; the separate tiles and the screen-reader-only list are
  gone), lines and arrows are CSS decoration. Node test ids are `flow-<id>` (the `node-<id>` ids
  are gone); quality is `data-quality`. `EnergyFlow` and `SiteSummary` are removed; `FlowList`
  stays because the wizard summary uses it.
- **Surplus** sits in the energy card (WP5); the "would run" hint is in a `Disclosure`.
- **Battery card** stays a card of its own next to "Next up" (desktop) rather than in the device
  grid; SoC and power appear both in the flow and, larger, on the card, as the maintainer asked
  for the card (question in `review-7e.md`).
- **Mode controls:** `ToggleGroup` with `aria-pressed` buttons, not `SegmentedControl` (a radio
  group selects on arrow keys, which would change a device's mode or open the confirmation
  while moving). Short visible labels (`mode.short.*`), the full name as accessible name
  (WCAG 2.5.3: the visible label is contained).
- **"Why?" and "Take over manually"** are disclosure buttons in a `CardFooter`; panels stay in the
  DOM (`hidden`). The planned actions are a timeline whose whole row is the `<details>` summary
  with a visible "Why?"; this applies to the Plan view's list too (same component).
- **Collapsed device cards** (WP5: only name, state, power, mode chip collapsed) were not built:
  the mode switch stays visible on every card because it is the main control; the secondary
  parts are collapsed instead.
- **Decisions:** four entries (WP5 said three; the maintainer's brief allowed 3-5); reasons all
  entries share (same key and arguments) are shown once (`splitSharedReasons`).
- `Card` gained `article`, `id` (tabindex -1) and `data-*` pass-through and is a flex column whose
  footer sits at the end, so cards in a row have equal heights.
- `review-shots.spec.ts` gained `REVIEW_SHOTS_VIEWS` and a device-cards crop for the Now view.
- **E2E order dependence (from 7-C, not changed here):** in a full three-project run, the 7-C
  test "the demo shows the flexible loads" fails on phone and tablet because the washer's armed
  job is gone after the desktop `phase6.spec.ts` reset the demo. Fixed on the 7-C branch
  (b2ca0c9: the demo washer keeps a job with a rolling deadline), merged here; the full suite
  (desktop, phone, tablet in project order) then ran 426 passed, 0 failed, 228 skipped.
- **Polish after the first review:**
  - Reasons render through `control/reasonText.ts` (`tReason`): the planner puts the device *id*
    into `args.device` (it has no display names), so the panel substitutes the configured name
    and capitalises the first letter in the active locale. Used by `ReasonList`, the planned
    actions, the decision list, table and "Why?" and the plan status; the catalogue is
    unchanged.
  - Free surplus is shown as `max(0, free_w)`: `free_w` is available minus reserve minus the
    committed draw, and below zero it only means "no surplus" (the gate clamps the same way,
    `SiteSample.gate_estimate`); import caused by the controlled devices is `deficit_w`.
  - `stateView` maps an adjustable load at level 0 to `off` (was "Level 0 W").
  - The battery and "Next up" cards keep their own height (`align-items: start`); device-card
    footers stay pinned to the card end (checked at 768 px, two columns).
- **E2E fix:** `shell.spec.ts` asserted `#/history$` right after the History tab click, but the
  history view writes its state into the URL with `router.replace` (`#/history?period=week`).
  The assertion only passed while the view's chunk loaded after the first poll; it now asserts
  the settled canonical URL.
- **Budgets:** first paint 118.9 → 120.5 kB, standard path 243.7 → 245.8 kB, expert extras
  25.4 kB, ECharts unchanged.

### 7-F

- Based on `phase-7/e-now` (7-E with 7-C and 7-D), not on 7-D alone as the table in section 3
  says, so Plan and Analysis share the 7-E cards, `ToggleGroup` and the planned-actions timeline.
- **Range switches** (plan 24/48 h/today, history periods) are `ToggleGroup` (`aria-pressed`),
  not `SegmentedControl` (WP5): the plan range can have no pressed option (a past time or day),
  and the E2E suites assert `aria-pressed`; same reasoning as the mode switches in 7-E.
- **Planner status** is a quiet line inside the toolbar card instead of a status chip in the
  header row: the last and next run times are the information, a chip would hide them.
- **Forecast panel:** two collapsible cards ("Forecasts and accuracy", "Machine-learning load
  model"), closed by default, each with a status chip; the Open-Meteo credit stays visible
  below them. `data-testid="forecast-panel"` moved to the wrapper of both cards. The E2E tests
  open the cards with the new helper `openCard` (no assertion changed).
- **Plan chart legend stays at the top** (7-D left the move to 7-F): four stacked panels and the
  Gantt's own legend at the bottom; question 2 in `review-7f.md`.
- **History:** the ten tiles became three group cards of `Stat` (energy with the energy palette
  dots, self-sufficiency, costs with the savings attribution); chart cards end in one row (table
  disclosure, PNG, CSV) instead of three stacked controls; one global `.data-table` style for
  all data tables of Plan and Analysis (and `.table-scroll`).
- **Decision log:** filters in a collapsible card with an active-filter count (`filterCount`),
  closed on phones unless the URL sets filters; `Sheet` is still 7-G. The note all listed
  decisions share is shown once above the table (`splitSharedReasons`, new `reasons` prop of
  `DecisionTable`); outcomes are tinted tags. E2E: `openCard` before the filter tests on phones.
- **What-if:** header and spacing only, the form keeps a 56 rem reading width; result cards
  unchanged.
- `Card` collapsible: the chevron now leads the title (pointing right while closed), like
  `Disclosure`. New icons prev, next, refresh, download, filter. The `no-hardcoded-text` lint
  rule allows the `density` and `layout` props (enums of `Card` and `Loading`).
- **Bundle:** once the lazy views import `lib/ui`, Rolldown split the components into a dozen
  tiny chunks (first paint 125.0 kB, standard path 253.1 kB). A `manualChunks` rule puts
  `src/lib/ui/` into one `ui` chunk: first paint 120.5 → 122.6 kB, standard path 245.8 →
  249.6 kB, expert extras 25.4 → 25.5 kB, ECharts unchanged. The standard path has 0.4 kB left
  until 7-G's lazy wizard steps and settings pages.
- **Phone overflow found by the full E2E run:** `Card`'s body and `Disclosure`'s content were
  grids with an implicit `auto` column, so a wide table (the forecast accuracy table, 30 rem)
  widened the card and the page on a 375 px phone (Chrome then zoomed out and the clicks missed).
  Both now use one `minmax(0, 1fr)` column; the plan spec checks for no sideways scroll with
  the forecast cards open.
- **After the coordinator's review:** the demo's stored plans came from the planner's reference
  house (`ac_living`, `ac_bedroom`), devices the demo does not configure, so the Gantt lanes,
  the schedule table and the tooltip showed raw ids. `seed_demo_plans` now replaces those two by
  the demo's own air conditioner (`living_room_ac`); the plan panel resolves names like
  `tReason` (configured name, then the live feed's name, then the id of a device no longer
  configured). "Look back and compare" starts collapsed and opens only for a link to a past
  day, a time or a comparison (today, also via the range switch, keeps it closed).
- Merged `origin/phase-7/e-now` at `1b2eeb4` (deterministic demo washer test) before the final
  checks.
- `review-shots.spec.ts` gained the views `plan-live`, `decisions` and `whatif` (expert mode via
  local storage). Before: `docs/assets/screenshots/before-7f/` (7-E tip with only this spec
  change), after: `docs/assets/screenshots/after-7f/`; palette-quantised like 7-D and 7-E.

### 7-G

- Based on `phase-7/f-plan-analysis` (7-F with 7-C, 7-D and 7-E). Presentation and structure
  only: stores, API calls, validation and the wizard step ids are unchanged.
- **Wizard:** four stages (Basics: region, energy; Your system: grid, PV, battery, tariff;
  Devices and goals: devices, priorities; Finish: mode, summary) in `wizard/steps.ts`
  (`STAGES`, `stageOf`), shown as a four-part stage bar above the step and as group headings in
  the step list (side column on desktop, behind "Show all steps" below 1024 px). The step
  heading carries a kicker "Your system · step 3 of 10" (`wizard-count`); the "3." before the
  title is gone. One sticky footer on every step: "Leave setup" (ghost) at the start, Back,
  Skip (ghost, where allowed) and Next at the end, spanning the card.
- **No card inside a card:** a `fieldset.card` or `section.card` inside a card is flat (a
  divider and a heading; global rule in `app.css`). This calms every wizard step, the device
  editor and the notification settings at once.
- **Advanced fields behind `Disclosure`:** only the grid step so far ("Peak shaving, export
  limits, §14a and backup power"; "Energy counters and house consumption (optional)"). Each
  opens by itself when something in it is set or has a server issue. The other steps keep their
  fields open; candidates for a follow-up are the battery model and the PV forecast sources.
  E2E helper `openDisclosure`.
- **Live preview "in the same place on every step"** (WP5) was not built: only the grid
  (sign check) and the summary (plan preview) have a preview, and both sit where the user acts
  on them. Moving them to a fixed slot would separate the check from its field.
- **Settings:** an index with five groups (`#/settings/system|devices|goals|ha|advanced`,
  `router.page`, `settingsHash`); desktop (≥ 1024 px) shows the index and the page side by side
  and opens "Your system" for `#/settings`; phones and tablets show the index, then the page
  alone with "‹ Settings" as the way back (the view's h2). Opening a page focuses its heading.
  Your system: setup assistant status and "Run setup again", rows region … tariff. Devices: the
  devices row and the configured devices (read-only). Goals and operating mode: priorities,
  mode, summary. Home Assistant: entities (MQTT) and notifications. Advanced: expert mode,
  (slot for the 7-I diagnostics panel), earlier versions, backup, about.
- **Expert mode** moved from the top bar into *Settings → Advanced* (as 7-D planned); the
  what-if hint links there. The top bar is now mark, destinations, status and the emergency
  stop.
- **About:** version from `/info`, demo or live data, licence and the project link
  (`addon/suncore/config.yaml` `url`). No backend change.
- **Phase 6 panel fields** (`para14a` and `shed_rank` per device, the island keep list, the
  manual MQTT broker): not added in this PR. The evcc `loadpoint_id` and `topic_prefix` fields
  exist already (6-x). Adding the others changes what feeds G1–G6 and needs the `control-safety`
  read; they follow in their own PR on top of 7-G so the design review is not blocked on it
  (question in `review-7g.md`).
- **Bundle (the important deviation):** the standard path is the sum of all chunks, so splitting
  more lazy chunks makes it *larger*: settings sub-pages as five lazy chunks took it from
  249.6 to 258.8 kB (each chunk brings its own import list, CSS file and gzip overhead). Measured
  instead:
  - Settings pages ride in the one lazy `Settings` chunk (it was lazy already; first paint is
    unaffected either way).
  - Wizard steps: one lazy chunk per **stage** (`views/steps/stages.ts`) instead of one per step:
    −8 kB on the standard path. The wizard was never part of the first paint.
  - The build leaves the backend-only messages out of the browser catalogues
    (`scripts/backend-only.mjs`: `mqtt.entity.*`, `mqtt.state.*` and the notification texts;
    the backend catalogue is still generated from the full files). A test checks that no
    frontend source uses one. −2.1 kB standard path, −2.0 kB first paint.
  - Result: first paint 122.6 → 121.4 kB, standard path 249.6 → 244.1 kB, expert
    extras 25.5 → 25.6 kB, ECharts unchanged.
- New icons `plug` (an appliance), `target`, `bell` for the settings groups.
- **Focus after navigation** (`App.svelte`): the shell moved the focus to `main` on every hash
  change, also when only the query or the settings page changed (the effect read the whole
  location). It now reacts to a change of the route only, so a settings page can focus its own
  heading; found by the new index test.
- E2E: settings specs open the sub-page they test (`#/settings/system`, `/ha`, `/advanced`); the
  overview count of ten rows became 6 + 1 + 3 over the three pages; new tests for the index and
  the way back, and for "about"; axe runs on the index and on every sub-page; the responsive
  check covers the index, two sub-pages and the grid step.
- `review-shots.spec.ts` gained the settings sub-pages and the wizard steps region, grid,
  devices and summary. Before: `docs/assets/screenshots/before-7g/` (7-F tip with only this spec
  change; the sub-pages did not exist), after: `docs/assets/screenshots/after-7g/`.

### 7-L

- **Spike result (`mkdocs build --strict`, MkDocs 1.6.1, Material 9.8.2, `mkdocs-static-i18n` 1.3.1,
  Python 3.13):** the folder layout (`en/` default, `de/`) works. Shared assets in
  `docs/user/assets/` are found from both languages (relative `../assets/...`; the German pages
  resolve to `/assets/...` at the site root), the language switcher is generated, German falls back
  to English for missing pages, and `mike deploy` with `latest` and `x.y` aliases worked with the
  plugin in a throw-away repository (mike was dropped later, see below). The ADR-0020 fallback
  (suffix structure) is **not** needed.
- **One layout rule found:** the plugin refuses a Markdown file in the root of `docs/user` that has
  the same name as a page in a language folder ("Conflicting files for the default language"), even
  when `exclude_docs` hides it. Consequence: the redirect stub `docs/user/compatibility.md` could
  not stay and was removed (the old path breaks for external links; README, both `DOCS.md` and
  `templates/README.md` point at the new paths). The stubs `docs/reference/parameters.md` and
  `parameters.de.md` stay (they are outside `docs_dir`).
- Default heading slugs drop umlauts, which broke German links such as `#5-zurückgeben-und-not-aus`
  (INFO only, but dead in the browser). `mkdocs.yml` uses `pymdownx.slugs.slugify(case: lower)`;
  `validation.anchors: warn` makes `--strict` fail on them from now on.
- `scripts/gen_compat.py` has no output argument any more and writes `docs/user/<lang>/
  compatibility.md` with a German header, German table head and German template names; the tests
  were adapted. `gen_params.py` writes `docs/user/<lang>/reference/parameters.md`.
- New pages en/de: index, concepts, FAQ, troubleshooting, translate, dashboard recipe, release
  notes and upgrade, security. The dashboard recipe is a **placeholder** (WP11 content does not
  exist yet; it links ADR-0021). Troubleshooting says the diagnostics export (7-I) is not in this
  base and marks its presence `UNVERIFIED`; "supported upgrade paths" is `UNVERIFIED` until the
  upgrade test of WP13 exists. The stale "island, §14a and EV entities not yet" sentence in both
  quick starts was corrected to the 6-O state.
- CI: `docs-lint.yml` gets a `site` job (`mkdocs build --strict`, `uv sync --only-group docs
  --frozen`) and more path triggers. The release trigger lives in `build.yml`, so the `docs-deploy`
  jobs are there (`release: published`, not for pre-releases): `docs-zip` attaches
  `suncore-docs-<version>.zip` to the release, the optional `docs-deploy` syncs it by rsync over SSH
  to the maintainer's Plesk server when the `DOCS_DEPLOY_*` secrets exist. The maintainer chose
  self-hosting over GitHub Pages after the first commit of 7-L, so `mike` and `gh-pages` are gone
  (version switching is not needed); `site_url` comes from `SUNCORE_DOCS_URL` (subpath
  `/docs/suncore/` verified: relative asset links, canonical and
  language switcher resolve under the subpath; `DOCS_DEPLOY_PATH` is the full target directory).
  Actions are pinned
  by SHA like on `phase-7/o-security`. Neither job has run: `UNVERIFIED` until the first stable
  release; `actionlint` is clean. Question 23 (§10).
- Screenshots moved with `git mv` to `docs/user/assets/screenshots/`; the spec, the skill, README
  and CONTRIBUTING use the new path. The final screenshot set stays with 7-P.
- Not done: a followed test of the how-tos on a real Home Assistant (docs only), the dashboard
  recipe content (WP11), the Weblate page content beyond the planned state (WP12).

### 7-M

- Built as planned: the repository side of WP12; the Hosted Weblate project is the maintainer's
  (question 24 has the steps in German). Component values with their sources are in
  `docs/i18n-weblate.md`.
- **Verified against the Weblate source** (`WeblateOrg/weblate`, `main`, 2026-11-25):
  - Format ids: `json` ("JSON file") and `json-nested` (`weblate/formats/ttkit.py`). Our
    catalogues are flat with dotted keys, so `json`; the docs say the two differ only in how a
    new string is inserted. The YAML formats are `yaml` ("YAML file", nested keys) and
    `ruby-yaml` (language code as root key, which Home Assistant's layout does not have), so
    `yaml`. This settles the two `UNVERIFIED` items of ADR-0020 decision 4 and the plan text.
  - ICU check: flag `icu-message-format` (check `icu_message_format`, `weblate/checks/icu.py`;
    the flag is the dashed check id; the check exists since Weblate 4.9). The built-in `formatjs`
    format sets it by default; ours is not that layout, so the flag is set on the component.
  - Format parameters (`weblate/trans/file_format_params.py`): `json_indent` defaults to 4 (the
    catalogues use 2), `yaml_line_wrap` defaults to 80 (choice 65535 = no wrapping; the option
    descriptions are single long lines).
  - The default language filter `^[^.]+$` leaves `params.en.json` out of the `frontend`
    component, so the parameter catalogue is a third component `frontend-params`
    (not in the original plan: 7-B added those files after it was written).
  - Pull requests: VCS `GitHub` with `Push branch` set pushes to that branch of the upstream
    repository and opens the pull request (`docs/admin/code-hosting.rst`); without it Weblate
    forks. Webhook path `hooks/github/` exists in `weblate/urls.py`.
- `scripts/sync_beta_translations.py` copies `addon/suncore/translations/*.yaml` byte for byte to
  the beta app when the option sets (`options` and `schema` keys) of both `config.yaml` are
  equal; differing sets fail with a message that names the second Weblate component. `--check`
  runs in `check.sh` and in `ci.yml`. `tests/test_app_packaging.py` already demanded identical
  files; the script is what makes that satisfiable after a Weblate pull request.
- `.github/workflows/weblate-sync.yml`: `pull_request` (not `pull_request_target`), only when
  the head branch is `weblate` and in this repository. Workflow permissions are empty, the one
  job has `contents: write`. Actions pinned by SHA with the pins of 7-O (`actions/checkout`
  `fbc6f399...` v5.1.0, `astral-sh/setup-uv` `d0cc045d...` v6.8.0). Order: regenerate backend
  catalogue (a message outside the ICU subset fails with the key list and an error annotation),
  sync the beta translations, commit and push if changed (the head ref goes through an
  environment variable, never into the script text), then `check_reasons.py`. The pushed commit
  does not start other workflows with the default token; the optional secret
  `WEBLATE_SYNC_TOKEN` is used when present (documented, question 24). The workflow runs the
  scripts of the pull request branch with a write token; the branch is writable only by people
  and the Weblate account that can push to the repository anyway. Never run yet: `UNVERIFIED`
  until the first Weblate pull request. `actionlint` is clean.
- README: the Weblate badge is a commented placeholder (the project does not exist). The
  sync-translations skill describes the Weblate round trip and corrects the catalogue paths
  (`frontend/src/lib/i18n/locales`, `suncore/i18n/catalogue`; `scripts/i18n_extract.py` does not
  exist, `check_reasons.py` is the check).
- Not done / `UNVERIFIED`: that Weblate writes the JSON catalogues without `\uXXXX` escapes and
  in file order for new keys; that its `yaml` round trip keeps Home Assistant's layout and passes
  `App lint`; the free Libre plan; the menu names on the live site. All are covered by the test
  pull request in question 24, step 5.
- Merge note: 7-M is built on `phase-7/g-settings` with `phase-7/l-docs-site` merged. The review
  screenshots of 7-E/F/G stay under `docs/assets/screenshots/{before,after}-*` (the review pages
  link them); 7-L's moved set is `docs/user/assets/screenshots/`. STATUS and plan section 8
  were merged from both sides.

### 7-J

- Based on `phase-7/g-settings`. Built as the ADR-0018 addendum says, with these deviations:
- **Four endpoints, not three:** `GET` and `POST /api/v1/inverter/verification` (view, start),
  `POST .../confirm` (the one write) and `POST .../abort`. None takes a body: the server alone
  computes the test limit, so the panel cannot choose a value. A refusal is 409
  `api.error.verification_refused` with reason keys.
- **The user confirms the write, not the release.** The addendum says "the user confirms each
  write"; the procedure writes once (the test limit, confirmed in the dialog within 2 min) and
  releases on its own (`gate.release_device` with `Origin.USER`). Asking to confirm the way
  back would keep a test limit in place while the user is away; the release only moves towards
  the user's own value. H9 step 1 ("confirm each step") reads accordingly.
- **Who fills the window field:** `GateInputs.verification_window` exists as the addendum
  says, but the gate overwrites it with the window it holds in memory (`open_verification_window`
  / `close_verification_window`); a value from the inputs provider is ignored. So no provider,
  test fixture or future code path can grant the waiver by putting a window into the inputs. The
  procedure calls the gate's window methods directly (it is in `app/`, next to the stack), not
  through `api/services.py`; the services layer only starts, confirms and aborts.
- **The waiver is narrower than the addendum:** besides an active window, `Origin.USER`, the
  inverter asset and `≥ lowest`, the intent id must be `verify:<window id>:...`, so a manual
  USER limit from elsewhere during the window is still judged by X3. The window opens only
  while the inverter is effectively assisted, without an emergency stop and with an actuator,
  and at most one at a time.
- **Expiry releases.** When the window closes or expires while a limit written under it is
  held, the gate's `poll` releases that limit (`safety.verification_window_closed`); the
  procedure's own deadline (settle + 60 s) is shorter, the window (≤ 600 s) is the backstop.
  The window is also cleared on connection loss, shutdown and handover (the addendum names
  pass, fail, abort, emergency stop, restart and expiry).
- **A fail with evidence resets the flag.** The addendum says "a fail stores a reason key;
  nothing else changes". Here a semantics mismatch, an export that does not follow, a read-back
  mismatch or a baseline that is not restored set `limit_verified = false` (an earlier pass is
  no longer trusted); interruptions (load rise, disconnect, emergency stop, abort, timeouts)
  leave it as it was. Aborts and runs that never wrote are not stored.
- **No author column:** the config history has no author field, so the pass is a normal
  `inverter` section version written by `ConfigStore.record_inverter_verification`. A `PUT
  /config/inverter` cannot raise `limit_verified` (`_guard_verification` keeps the stored
  value), an import resets it, and the effective `InverterConfig.verified` also needs
  `verified_identity` to equal the adapter's current identity token.
- **Fail records:** stored in `inverter.last_verification` (outcome, reason key, semantics,
  identity, time), shown in the card.
- **View model in `core/verification_view.py`** (pydantic, for the API and the OpenAPI types);
  `core/verification.py` imports only `core.decisions` and `core.inverter`, so `safety/` does
  not reach `core.config` through it.
- **Classification:** export semantics when the export settles at the limit; AC semantics when
  it settles at limit − house (DC-coupled battery) or limit − house − battery charging
  (AC-coupled); tolerance `max(150 W, 5 %)`, held 20 s; both near (small house load) =
  `verify.semantics_unclear` (failed without evidence, flag unchanged). `UNVERIFIED` on
  hardware (STATUS).
- **While the test runs** the export chain proposes nothing for the inverter
  (`verify.running`), so the controller cannot write over the test limit.
- **Panel:** no Grid page exists in Settings, so the card sits in setup step 5 (where the
  disabled Phase 6 block was) and under Settings, Your system. Without an adapter the card says
  so and the button is disabled. Closing the dialog or pressing Escape while the test runs
  aborts it.
- **Review fixes (CS, approved with conditions):** F1 the gate judges X2 as for an unverified
  limit while a window is open or a limit written under it is held (a re-test questions the
  stored semantics; write and lease); F2 `confirm` returns when the procedure was ended during
  the gate's await, and `_finish` is idempotent (one record, no spurious reset); F3 the export
  chain waits only from the write on (`holds_inverter`), not while checking or waiting for the
  confirmation; F4 a window cannot be re-opened, also not with the same id; F6 the behaviour
  change for stored flags without `verified_identity` is in STATUS for the release notes.
- **Simulator:** the limiter got physical semantics (an export limit caps export, an AC limit
  caps the AC output, so export = AC − house − AC-coupled charging) and an `inert` mode; the
  house model got timed load events. Two bundled scenarios, 14 scenario tests.

### 7-Q Phase-6 fields

- Based on `phase-7/j-inverter-verify`. Frontend only; answers question 2 of `review-7g.md`
  (7-G left these fields out because they feed G1-G6).
- **Fields exactly as the backend models them:** `DeviceConfig.para14a` (bool, default false),
  `DeviceConfig.shed_rank` (int 0-10,000 or none = reverse priority, ADR-0018 decision 2),
  `BackupConfig.keep_devices` (device ids, unique, not reference-checked by the backend) and
  `MqttConfig` (`broker` supervisor or manual, `host`, `port` 1-65,535 default 1883, `tls`,
  `username`, `password`). Nothing was added to the backend or the API.
- **Where the writes go:** devices and keep list through the existing `PUT` of the whole
  `devices` and `site` sections (the stored section with only these fields changed, so the
  config store validates and versions as always); MQTT through `PUT /config/mqtt`. A change of
  `para14a` or `shed_rank` is not part of the device identity: the mode of a device stays.
- **The island keep list belongs to `grid.backup`:** without a backup entity there is nothing to
  attach it to, so the card explains that and offers no save. Ids of devices that no longer exist
  stay in a stored list untouched (the card does not list them and cannot drop them).
- **Password is write-only:** the API returns the mask `**********`; the form never takes the
  stored value. Empty field = send the mask (the backend keeps the secret), typed = replace,
  "Remove the stored password" = send none. The page and the saved form hold no secret
  (e2e checks the page content).
- **Supervisor broker:** saving it sends no host, user or password (the backend refuses extras).
- **Dropped for the budget:** a live preview of the resulting shed order and the listing of
  unknown keep ids.
- **Bundle: over budget.** Standard path 247.5 -> 252.4 kB (budget 250), first paint 122.7 ->
  123.8 kB, expert extras 25.5 kB unchanged. The new code is about 3.4 kB gzip in the Settings
  chunk and 1.0 kB in the German catalogue; it cannot go into a lazy chunk because the standard
  path counts every chunk. Options for the maintainer: raise the standard budget by 5 kB, or
  free 2.4 kB elsewhere. The budget script is unchanged in this PR.
- **Safety review conditions (F1-F5, F7a):**
  - F1: one lock (`settings/mqttSave.svelte.ts`) for the broker save and the `allow_mode_raise`
    save; each `PUT` is built from a fresh `GET` of the section, so a broker save never writes an
    old `allow_mode_raise` back.
  - F2: the `shed_rank` help and the user pages now state what `shed_key` does (continuous, then
    ranked, then unranked in reverse priority; island sheds all but the keep list at once).
  - F3: `wizard.saveDevices` prunes the keep list (ids not in the device list before and after
    the change), and the keep card lists unknown ids with a remove button.
  - F4, F5: keep-list and `para14a` texts say what the controller does (held level, battery
    reserve; frozen on an unknown signal, held after it ends; no claim about grid charging).
  - F7a: a warning when switching from a manual broker with a stored password to the Supervisor.
- **UNVERIFIED:** nothing new; the §14a limit and signal convention stay as in 6-F.

### 7-I (backend half; branch `phase-7/i-diagnostics-backend`, on 7-B)

- The frontend half (the *Settings → Advanced → Diagnostics* panel, the heat pump card rows)
  waits for the Settings redesign (7-G); this PR changes `frontend/` only by the regenerated
  `openapi.json` and `schema.d.ts`.
- `GET /api/v1/diagnostics` is `DiagnosticsOut` (`suncore/api/diagnostics_models.py`), built by
  `suncore/app/diagnostics.py` from an allowlist. Where WP7 is loose, the choices are:
  - **Configuration:** numbers, flags and `null` keep their value (not coordinates keys); a string
    is kept only under an enum-like key (`kind`, `mode`, `template_id`, `adapter`, times, ...);
    `entity_id`, `id`, `name` and `*entry_id` values become pseudonyms; every other string is
    `<omitted>`. Keys that name a secret read `<masked>`, `host` and `username` read `<set>`.
    `timezone` is `<omitted>` (coarse location; the UTC offset is not exported either).
  - **Hidden is hidden everywhere:** every string the configuration allowlist drops or masks
    (a Tibber token in `action_params`, the MQTT host) is registered with the text scrubber, so a
    log line or a reason argument that repeats it is masked as well. The home location (HA
    `get_config`) is only used to mask coordinates in text; it is never exported.
  - **Pseudonyms:** HMAC-SHA-256 with a random per-export salt, 8 hex digits: `sensor.e_1a2b3c4d`
    (the domain stays), `device_...` (the id and the name of a device share one), `area_...`,
    `ha_device_...`. A configured device wins over an HA device of the same name. Text is scrubbed
    in one pass: known literals (ids, names, areas), then anything shaped like an entity id of a
    closed list of HA domains (a generic `a.b` pattern would also hit event names).
  - **Logs:** a new in-memory ring (`app/logbuffer.py`, 500 records of WARNING and above) is
    attached by `configure_logging`; it stores the event, the keyword fields and the last line of an
    exception, nothing is written to disk. Fields under secret or coordinate keys are masked.
  - **Decisions:** the newest 200 as an allowlisted projection (kind, mode, origin, asset, the
    numeric fields of the action, reasons with scrubbed arguments, expiry); asset ids `battery`,
    `inverter` and `site` stay literal.
  - **Too-new `timeseries.db`:** `probe_timeseries_file` reads `PRAGMA user_version` read-only
    (`ok`, `too_new`, `unreadable`, `absent`); the export reports `too_new` for the file this
    process left untouched. No change to `open_timeseries_or_recover`.
  - **Unavailable:** a source that cannot be read is `null` and its path is listed in
    `unavailable`. The planner view carries no MIP gap or objective, so they are not exported
    (`planner.solver.mip_gap` is named there, not invented).
- **Heat pump:** `DeviceControlState.heat_pump` (`HeatPumpLive`, additive) carries the outdoor
  temperature of the current hour, the COP from the device's curve (or the generic air/water curve)
  with `cop_assumed`, and `model` (`fit_error` = the learner's `nrmse`, history days, fit time,
  `used_by_planner` = `model_usable`). The outdoor value is the *forecast* of the current hour from
  the weather entity (`LoadForecastService.outdoor_forecast`), not a measurement; `null` without a
  weather entity. The values are added in `Runtime.control_state`, not in `ControlStack`, so
  `safety/` and `controller/` are untouched.
- No new reason or message keys, so no catalogue change. There is no troubleshooting page in
  `docs/user` on this base, so no troubleshooting note was added; the panel's help text belongs
  to the frontend half.

### 7-I (frontend half; branch `phase-7/i-diagnostics-frontend`, on 7-G)

- The panel sits in the slot 7-G left in *Settings > Advanced*, between expert mode and the
  configuration history, and is a lazy chunk (the standard path grew 3.9 kB to 247.6 kB, budget 250).
- The download saves the export that the preview loaded (one salt), so what a person read is what
  they post; "Create again" fetches a new export with new pseudonyms. Sections are rendered only
  while open (the log and decision lists are long).
- Heat pump card: `device.heat_pump` is preferred; without an outdoor temperature (no weather
  entity) the card keeps the 7-E curve range. The outdoor value is the forecast of the current hour
  (backend note above), not a measurement; the card does not call it one.
- No troubleshooting page exists in `docs/user` on this base, so no hint was added there.
- E2E note: the demo's simulated clock drifts when one server runs for hours; `plan.spec` ("jumps
  to a day") and `whatif.spec` (replay) then fail on the tablet project and pass on a fresh server.

### 7-H

- Branch `phase-7/h-ha-surface`, on `phase-7/b-phase5-tail` (7-B had landed on the line first; the
  plan said 7-H depends on 7-A only and nothing of 7-B is used).
- **Five site sensors announced** (`app/ha_site_values.py`, `app/ha_entities.py`):
  `plan_cost_today` sums `import_w * import_price - export_w * export_price` over the plan's
  intervals that start on the local day (the plan holds only the time from its creation on, so it
  is the rest of today); `savings_today` is `savings_vs_no_pv` of `DaySummaryJob.preview` for
  today, the first savings tile of the history view (the history view has no "default" baseline;
  the tile order was taken; `savings_vs_pv_only`, what SunCore adds, is not announced);
  `autarky_today` is its autarky times 100; `pv_forecast_error` is the `n`-weighted mean of
  `mae_w` over the horizon buckets of the newest day of the blended PV source (any PV source if
  the blend has no row), looked up over the last three days; `next_action` is the first reason of
  the first plan interval that has not ended and is not "balanced" (the same rule as the plan
  view's `plannedActions`), prefixed by `mqtt.next_action.value` (day, time) and cut at 255
  characters (Home Assistant drops longer states).
- **Deviation: `pv_forecast_error` is a power in W, not a percentage.** The catalogue said `%`,
  but `accuracy_day` stores `mae_w`; a percentage needs the actual energy, which the row does not
  hold, and an invented denominator would mislead. The entry is now `device_class power`, `W`,
  `measurement`; its name says "(mean absolute)". The unique id and topics are unchanged.
- The day values (`today_summary`, `recent_pv_accuracy` on the runtime) are read in a background
  task from the synchronous `values()` call at most every 300 s; a failing read keeps the last
  values. `savings_month` stays out of `SUPPORTED` (no month sum).
- **Event types** (`notify/signals.py`): `signal_for(NotifyEvent)` maps the notification text keys
  of the same observations to `island_*`, `para14a_*`, `program_start_now`, `program_done`,
  `cheap_window_start` and `ev_target_at_risk`; the rule engine adds `cheap_window_end` as an
  `Evaluation.signals` entry (a window ends once, when its end has passed; overlapping windows are
  closed by the first end). The service calls its signal listeners for every tick event and every
  posted event **before** the category switch, the quiet hours and the cap are consulted. The
  runtime hands them to a bounded, age-limited `SiteEventBuffer` (64 entries, 5 minutes) that the
  entity source drains with the decision-based events. Attributes: `name` (the device's display
  name, the notification reason carries no id), window times and price, EV need and planned kWh.
  A program that was missed or whose outcome is unknown has no type in the catalogue and stays a
  push; `proposal_expired` has no producer. No type name was invented.
- Reason keys: `mqtt.next_action.value` (en, de, in the frontend catalogue, regenerated backend
  catalogue and ICU golden file). Golden discovery payloads regenerated (`pv_forecast_error`,
  names); the other four sensors were already in the golden file.
- **Verified against the HA core source on 2026-11-25** (`research/mqtt-discovery.md`): `plug`,
  `battery` (unit `%`, state class `measurement`), `timestamp` (ISO 8601 **with** a time zone; the
  values are aware datetimes), unit `K` without a class, `monetary` (no state class, no unit
  list), `power`/`W`/`measurement`, the 255 character state limit, the abbreviations.
- Tests: `tests/notify/test_signals.py` (mapping, no invented type, cheap window end, listeners
  past quiet hours, the cap and a silenced category, a failing listener),
  `tests/app/test_ha_site_values.py` (pure values, runtime source, day refresh and failure,
  buffer, wiring, real time-series reads), discovery goldens, ICU golden.
- No change in `safety/` or `controller/`; nothing is written to a device or a setting, no
  command was added. No `config.yaml` or app translation changed.

#### UNVERIFIED (7-H)

- How a running Home Assistant and the Companion app show the five sensors, the one-line next
  action and the events (only the schema was verified, from source).
- The plan's `savings_today` choice (savings against a house without PV) is the maintainer's to
  confirm; in shadow mode it shows the plant's gain, not what SunCore changed.
- The ISO 4217 rule of `monetary` is documented in HA but not enforced; SunCore uses the
  region's currency code.

#### Offene Fragen an den Maintainer (7-H)

1. **Welche Ersparnis soll `savings_today` zeigen?** Jetzt: gegenüber einem Haus ohne PV (was
   die Anlage bringt). Alternative: gegenüber PV ohne Batterie und Steuerung (was SunCore
   bringt, im Schattenmodus etwa 0). **Empfehlung:** so lassen, die zweite Zahl später als
   eigene Entität.
2. **Soll der PV-Prognosefehler in W bleiben?** Ein Prozentwert braucht einen Nenner
   (mittlere Tagesleistung oder Tagesenergie), der in `accuracy_day` fehlt. **Empfehlung:** W.

### 7-O (security review; branch `phase-7/o-security`)

- Base: `phase-7/i-diagnostics-backend` with `phase-7/h-ha-surface` merged in (the two
  conflicts were the STATUS and plan entries of both PRs; both were kept). The plan's dependency
  "7-E … 7-N" is not met: the views, 7-J, 7-K, 7-L and 7-N are not on this base. The review
  covers what is here, and the verification window of 7-J is the row "pending 7-J" (SEC-24).
- Output: `docs/security/review-1.0.md`, which has 26 findings. Twelve are fixed here, three are
  "needs control-safety" (SEC-13 CSRF header, SEC-15 emergency-stop task coalescing, SEC-16
  refusal log throttling) with concrete proposals, and three are open for later PRs (SEC-12 CSP,
  SEC-17 non-root user, SEC-19 image digests). The rest are accepted or verified.
- Fixed without touching `safety/`, `controller/` or the effect of MQTT commands:
  - validation errors no longer echo the MQTT password (`storage/config_store.py`);
  - the broker password is registered with the log redaction;
  - the redaction covers password-like keys and URL user info;
  - `SUNCORE_ALLOW_ANY_PEER` logs a warning;
  - uvicorn `proxy_headers=False`;
  - body caps on every JSON route, with a guard test;
  - `nosniff` and `Referrer-Policy`;
  - the unused `homeassistant_config` map is removed;
  - actions are pinned by SHA;
  - CodeQL covers JavaScript/TypeScript;
  - Dependabot watches npm;
  - certifi and opentelemetry-api are bumped.
- **Deviation: the `homeassistant_config` map is removed.** The WP14 table listed it as "read-only
  map" to check. No code reads it, and it exposed `secrets.yaml` and `.storage/auth`. If a
  later feature needs a file from the HA config folder, it must bring its own justification
  (question 29).
- **Deviation: question 19's premise is corrected.** HA backups are encrypted only with a
  configured backup password (`create_backup.password` defaults to `None` in HA core). The
  recommendation stays "keep and document", with a different reason (question 28).
- Audits: `uvx pip-audit` 2.10.1 found two advisories, both fixed; the re-run is clean.
  `npm audit --omit=dev` reports echarts 5.6.0 (accepted for 1.0, SEC-21). The full audit adds
  dev-only vite, undici and eslint/minimatch, left to Dependabot.
- Numbering: 7-O's questions were 23 to 28 on its branch; 7-L, 7-M and 7-N took 23 to 27 first,
  so the integration branch `phase-7/p-release` renumbered them to 28 to 33. The 7-N question on
  the Mosquitto digest (27) and SEC-19 (33, base and `uv` image digests) belong to the same
  `prepare-release` step.
- Conflicts to expect on merge: the workflows and both `config.yaml` with 7-N (pins, map
  removal), and `docs/STATUS.md`.

#### SEC-13, SEC-15, SEC-16 (`control-safety`)

The three findings that touch a command path are fixed on this branch (`e6617d0`); the design
and the tests are in the review under each finding. Decisions:

- **SEC-13, emergency-stop exemption.** Only `POST /api/v1/control/emergency-stop` (exact method
  and path) works without `X-SunCore-Request: 1`. Setting the stop moves SunCore towards the
  safe state only, and it must work from any client, also one older than the check. Clearing
  it gives control back and is never exempt. The middleware covers every path, not only
  `/api/v1`, so a later write route outside the prefix fails closed.
- **SEC-15.** Messages during a run set `stop_again`, which runs the stop once more after the
  run, but only while the gate's stop flag is set. A valid press is never replaced by garbage.
- **SEC-16.** `RefusalLogThrottle`: the first refusal per entity and reason in full, then
  `mqtt.command_refused_summary` every 60 s; at most 64 pairs, the rest under `*`, and unknown
  object ids always under `*`.
- **Independent review of `e6617d0`: conditional approval, fixed in `7ee77ae`.**
  - F1 (Medium): a stop pressed after a clear waited behind the older run for up to
    `release_deadline_s`, with the gate not stopped meanwhile. Now coalescing needs the stop
    flag (`CommandPort.stored_emergency_active`, via `Runtime.emergency_stop_active`); with the
    flag cleared a new run starts at once. Backstop `MAX_STOP_TASKS` = 4.
  - F2 (Low): the session teardown cancelled a stop run and could drop its repeat. Now it waits
    for the runs, at most `STOP_DRAIN_S` = 65 s, then cancels with a warning.
  - F3 (Low): invented object ids could fill the 64-pair cap. `unknown_entity` now always
    counts under `*`.
  - F6 (wording): "never rate-limited or refused by policy" in code and review.
- **Deviation:** the service's `mqtt.command_refused` info line is removed; it duplicated the
  handler's `mqtt.command` warning, which is now the throttled line.
- **Deviation:** the e2e spec is a new file (`frontend/e2e/security.spec.ts`) and
  `playwright.config.ts` sends the header for the specs' own setup calls, so the parallel
  frontend PRs keep merging cleanly.

##### Safety self-review SEC-13/15/16 (control-safety)

| Invariant | Ergebnis | Nachweis |
| --- | --- | --- |
| Netzbezug nie über dem Limit | bestanden (unberührt) | kein Pfad in `controller/` oder `safety/` geändert; `tests/safety`, `tests/controller` grün |
| Batterie nie unter die Reserve | bestanden (unberührt) | wie oben |
| Min-Lauf-/Pausenzeiten, Schaltungen pro Stunde | bestanden (unberührt) | wie oben; ein wiederholter Not-Aus ruft nur das idempotente `gate.emergency_stop()` auf; Läufe überlappen nur nach einem Aufheben (F1) und tun dann dasselbe |
| Komfortgrenzen | bestanden (unberührt) | wie oben |
| Rate-Limits, Schreiben nur bei Änderung, Read-back | bestanden (unberührt) | MQTT-Rate-Limits unverändert (`test_the_throttle_changes_no_verdict`); Geräteschreibvorgänge nur im Gate |
| Veraltete/fehlende Eingaben -> sicherer Zustand | bestanden (unberührt) | wie oben |
| Shadow/assistiert/automatisch, manuelle Übersteuerung | bestanden | Hochstufen über HTTP braucht jetzt zusätzlich die Kopfzeile; über MQTT weiterhin `allow_mode_raise`; Verdikte gleich |
| Not-Aus "zurück auf normal" aus jedem Zustand | bestanden | HTTP: Setzen ohne Kopfzeile möglich (`test_a_stale_client_can_always_set_the_stop`, e2e `security.spec.ts`); Aufheben nie ausgenommen (`test_clearing_the_stop_is_never_exempt`). MQTT: erster Not-Aus sofort, nie verworfen (`test_a_stop_flood_runs_one_task_and_repeats_once`); ein Not-Aus nach dem Aufheben wartet nie auf einen älteren Lauf (`test_a_stop_after_a_clear_never_waits_behind_an_older_run`, F1); ein Fehler oder ein unlesbarer Zustand blockiert den nächsten nicht |
| Nur `safety/` ruft `apply()` | bestanden | kein neuer Aufruf; `tests/safety/test_boundary.py` grün |
| Fail-safe: Shutdown, Crash, Verbindungsverlust | bestanden | Session-Ende (Neukonfiguration, Shutdown) lässt einen laufenden Not-Aus samt Wiederholung zu Ende laufen (`test_a_session_restart_lets_a_stop_and_its_repeat_finish`, F2), höchstens 65 s, dann Abbruch (`test_stopping_the_service_waits_for_a_stop_then_gives_up`); der Gate-Flag ist im ersten Schritt gesetzt und persistiert |
| Keine Oszillation | nicht betroffen | keine Hysterese geändert |

Zusammenfassung: SEC-13 schützt jede schreibende Anfrage mit einer eigenen Kopfzeile, die eine
fremde Seite ohne CORS-Preflight nicht setzen kann. Ausgenommen ist nur das Auslösen des
Not-Aus, weil es SunCore ausschließlich in den sicheren Zustand bringt und von jedem, auch einem
veralteten Client, erreichbar bleiben muss; das Aufheben braucht die Kopfzeile immer. SEC-15
fasst MQTT-Not-Aus-Nachrichten nur zusammen, solange der Not-Aus wirkt: eine Flut kostet einen
Task und eine Wiederholung je Lauf, der erste Not-Aus und ein Not-Aus nach dem Aufheben starten
sofort, und das Ende einer Session bricht keinen Not-Aus mehr ab. Die bedingte Freigabe des
unabhängigen Reviews (F1 bis F3, F6) ist umgesetzt. SEC-16 drosselt nur das Log. Keine
Invariante wird geschwächt, jeder Geräteschreibvorgang läuft weiter über `safety/`. Nicht live
geprüft: die Weitergabe der Kopfzeile durch Ingress (nur Quelltext gelesen) und Reverse-Proxys
vor HA.

#### UNVERIFIED (7-O)

See the list at the end of `docs/security/review-1.0.md`. In short:

- spoofing of 172.30.32.2 on the `hassio` bridge;
- Docker's default AppArmor profile;
- the default backup encryption key of the HA onboarding;
- the ECharts advisory text;
- keyless Cosign in the HA builder;
- the SHA pins in a real CI run;
- the Mosquitto ACL default, which comes from its docs only.
- that both ingress hops forward `X-SunCore-Request` (source read, not run through a live
  ingress; SEC-13).

### 7-K

- Root cause (step 1, `qa-engineer`, `docs/research/late-car-gap.md`): every plan booked the
  whole first quarter, also when most of it had passed; at the harness cadence (870 s into the
  slot) the remaining EV energy sat in that dead slot, so no plan reported a shortfall.
- Fix in the planner only (`optimizer-engineer`): `planner/slots.py` and `PlannerInputs.hours`;
  every energy and cost term is `power * hours[t]` with the first slot counting only the time
  left after `now` (LP, heuristic, warm-start repair, feasibility check, "why" facts, the
  morning-buffer simulation). Thermal coefficients are per slot (`PlannerThermal.alpha` is a
  tuple); a program started in slot 0 and a running program are resampled onto the grid from
  `now` or their real start (exact in energy). A remainder below 1 s counts as 1 s (solver
  tolerance); the slot is never dropped, so the controller always has an interval covering
  `now`. **No change in `suncore/controller/` or `suncore/safety/`**, so no CS sign-off is
  needed for this PR (the final CS read of 7-K in 7-P stays).
- Deviation from the proposal: the first slot is not dropped below "minimum run time or one
  tick plus settle time". The planner does not know the controller's timings (dependency rule),
  and an interval that ends before `now` would leave the controller without a band. Residual at
  the late cadence: 0.06 points (the 6 A floor cannot place a remainder below 1035 Wh in a whole
  slot), bounded by `max_w * remaining` per plan.
- Harness: `tests/sim/test_ev_scenarios.py` ticks the planner every step (the service fires at
  quarter + 20 s); the late cadence is kept as a regression scenario. Late-car assertion raised
  from 75 % to 79 %; the `xfail` in `tests/sim/test_late_car_gap.py` is removed.
- Results: 81.15 % at the service cadence, 79.94 % with every plan 14.5 min late (before: 77.35
  %); nothing rejected or failed, no import above the limit, no battery into the car (G1, E1-E9).
  An infeasible target is still reported and announced once (new check with a late plan).
- **Decision: no second notification rule** ("plan meets, controller misses"). The gap had a
  planner cause; with it fixed the residual is either in a real slot or a reported shortfall,
  and the existing 6-O rule fires. Revisit only if a scenario shows a band the controller does
  not deliver.
- The program profile of a running job changed from "cut at the quarter boundary" to the exact
  resampling; `tests/planner/test_flex.py::test_jobs_running_ignored_and_without_job` was
  adjusted to the exact values.
- Review follow-ups (independent `control-safety` review of PR #72, approved):
  - F1: the late-plan property also draws grid limits (fuse, peak shaving, §14a), a program
    job armed at `now` (a start in slot 0 books the whole run, nothing before `now`) and a heat
    pump; a property test of `flex.profile_from` (energy exact, never above the profile's
    maximum, the whole run covered); the job-end check of
    `test_full_house_meets_deadlines_with_binaries` uses the production rule
    `max(now, starts[k]) + runtime`; the simulator SoC asserts have an upper bound (target + 2
    points).
  - F2: `profile_from` no longer drops trailing zero-power slots. A running job in a soak phase
    stays in the plan with PREFER_ON until its runtime is over, as before 7-K (test
    `test_a_running_job_in_a_zero_power_phase_stays_in_the_plan`).
  - F3: `app.planning.planned_soc_at` interpolates slot 0 from `plan.created_at` (clamped to
    the interval) to the interval's end, matching the planner's accounting. This is in `app/`,
    not in `controller/` or `safety/`.
  - I1: EV grid power carries a tie-breaker `1e-5 * t / n` per kWh (`EV_GRID_EARLY_PER_KWH`):
    at equal prices the earliest slots win, so replans keep their slots. In the flat night
    window of `ev_arrives_late` HiGHS already chose the same slots without it; the new test
    `test_ev_grid_slots_do_not_shift_between_replans_at_flat_prices` therefore guards the
    behaviour, it does not prove that the tie-breaker is needed.

### 7-P (integration and release preparation; branch `phase-7/p-release`)

- Built from `phase-7/n-hygiene` (7-A to 7-G, 7-L, 7-M, 7-N) by merging, in this order,
  `q-phase6-fields` (with 7-J), `i-diagnostics-frontend` (with the 7-I backend), `o-security`
  (with 7-H), `k-late-car` and `fix-mqtt-test-timing` (#79). Every conflict and its resolution
  is in the message of its merge commit; generated files were re-run with the generators after
  each merge (no change).
- Notable resolutions: `suncore/ha/mqtt/service.py` keeps the SEC-15 stop fields of 7-O and adds
  #79's announce lock and closing flag (the stop path never takes the lock; teardown drains the
  stops, then says goodbye under the lock); 7-O's questions 23 to 28 became **28 to 33**
  (references in this plan, STATUS and `docs/security/review-1.0.md` updated); the German entity
  page drops "no manual broker in the panel" (7-Q added it).
- Integration breakages fixed: the 7-J verification commands bypassed the SEC-13 header (403 on
  the integrated line; e2e could not see it because the Playwright context sets the header);
  `bench-arm.yml` pinned by SHA; troubleshooting and the guides' navigation names; the wizard
  screenshot spec (broken since 5-F).
- Deviation: the full pytest run used `pytest-xdist -n 4` (same selection, with coverage); the
  serial `check.sh` run was stopped after it projected hours.
- Not done here: the final `reviewer` pass over the whole Phase 7 diff and the final
  `control-safety` read of 7-J and 7-K (WP15 names them; they need their own agents), the
  dashboard recipe (WP11), tagging and releasing. The bundle budget is unchanged (question 34).
- Screenshots: regenerated with the `demo-screenshots` skill; images above 300 kB reduced to a
  128-colour palette. The tablet images the docs use are all below 300 kB; the phone captures of
  long pages (not referenced) stay at 0.5 to 1 MB.

## 9. Follow-ups per agent

- `architect`: architecture §9 after 7-G; record the 7-L spike outcome in ADR-0020 (update
  section) if the fallback applies.
- `frontend-engineer`: 7-D … 7-G, the frontend parts of 7-I and 7-J; the screenshot harness.
- `backend-engineer`: 7-B (with the frontend engineer), 7-C, 7-I backend, the docs CI of 7-L,
  `SUNCORE_DEMO_MQTT` in 7-N.
- `ha-integration`: 7-H, `verify-ha-api` runs for device classes, card options and the
  Supervisor `stage` key; parts of 7-N.
- `control-safety`: 7-J (Fable) including the verification window in `GateInputs` and the X3
  waiver; the CS reads of 7-B, 7-G and 7-K, the command paths in 7-O.
- `optimizer-engineer`: 7-K if the cause is in the planner.
- `qa-engineer`: 7-K root cause, 7-N fixtures, upgrade job, loaded smoke test, aarch64 benches.
- `docs-writer`: 7-L (spike first), the recipe, 7-P guides and release notes; close the STATUS
  row "Energy colour variable names" (verified in 7-A).
- `i18n-sync`: catalogue keys of every PR, 7-M.
- `reviewer`: every PR, 7-O security review, the final review in 7-P.

## 10. Questions for the maintainer (Fragen an den Maintainer)

**Bis zu deiner Antwort gilt jeweils die Empfehlung.**

1. **Phase-5-Rest zuerst zusammenführen.** Der Phase-6-Stapel enthält Phase 5 nur bis 5-H; es
   fehlen 5-E, 5-I, 5-J, 5-K und 5-L (Parameter-Register, Expertenmodus, Backtesting, What-if,
   Phase-5-Doku). **Empfehlung:** Phase 5 (5-A bis 5-L) zuerst nach `main` mergen, dann Phase 6
   (6-A bis 6-O); wenn das vor Phase 7 nicht passiert, führt PR 7-B beide Linien zusammen.
2. **Prüfstopps für das Design.** **Empfehlung:** zwei Stopps mit Screenshots (Handy und Desktop,
   hell und dunkel): nach 7-D (Grundgerüst, Farben, Schrift, eine Beispielkarte) und nach 7-G
   (alle Ansichten vorher/nachher). Ohne Antwort innerhalb einiger Tage geht es mit dem Stand
   weiter; Änderungswünsche kommen als Korrektur-Commit.
3. **Navigation.** **Empfehlung:** vier Hauptpunkte – Jetzt, Plan, Analyse (Reiter Verlauf,
   Entscheidungen, What-if), Einstellungen; auf dem Handy eine Leiste unten, der Not-Aus immer
   oben sichtbar. Alle bisherigen Links bleiben gültig.
4. **Aussehen: HA-Theme oder eigene Farben?** **Empfehlung:** weiter dem HA-Theme folgen (Akzent,
   Hell/Dunkel); unsere eigenen Werte gelten nur, wenn das HA-Theme nicht lesbar ist.
5. **Doku-Werkzeug.** MkDocs 2.0 hat keine Plugins mehr und passt nicht zu Material; Material
   for MkDocs bekommt nur noch kritische Korrekturen bis 5. Mai 2027. **Empfehlung:** MkDocs 1.6,
   Material 9.8 und `mkdocs-static-i18n` 1.3 fest gepinnt für 1.0, Nachfolger Zensical vor Mai
   2027 prüfen (ADR-0020).
6. **Was kommt auf die Doku-Seite?** **Empfehlung:** nur die Nutzer-Doku (en, de); Architektur,
   ADRs und Pläne bleiben auf GitHub und werden verlinkt.
7. **Weblate.** Das Projekt hängt an deinem Konto. **Empfehlung:** Hosted Weblate (Libre-Plan, ob
   kostenlos, bitte auf weblate.org bestätigen), nur Oberfläche und App-Optionen; die
   Nutzer-Doku wird für 1.0 per Pull Request übersetzt. Legst du das Projekt an?
8. **Lovelace-Karten.** **Empfehlung:** für 1.0 nur eine dokumentierte Dashboard-Vorlage aus
   HA-Bordmitteln (Kacheln, Buttons, Verlauf) auf den MQTT-Entitäten; eine eigene Karte (eigenes
   Repository, HACS) nach 1.0, wenn du sie für ein Wandtablet willst.
9. **Begleit-Integration** (native HA-Aktionen, Diagnose, Reparaturen; ADR-0005).
   **Empfehlung:** nach 1.0.
10. **Wann 1.0?** Die Abnahme mit echtem Überschuss (Stufe H7) geht frühestens am ersten sonnigen
    Tag im Frühjahr. **Empfehlung:** H0–H6 jetzt, Release-Kandidaten als Beta
    `1.0.0-beta.<n>`, 1.0 erst nach H7 (erster echter Schreibzugriff im Automatikmodus). Willst du
    1.0 früher, dann mit dem Hinweis „Automatikmodus noch nicht live erprobt“.
11. **Gerätefamilien ohne Hardware in 1.0.** Wallbox, evcc, Wärmepumpe, Programme und
    Wechselrichter-Limit sind nur im Simulator geprüft. **Empfehlung:** in 1.0 enthalten, in den
    Release-Notes als „im Simulator geprüft“ gekennzeichnet, Standard Schatten, höchstens
    Assistiert bis zur Bestätigung.
12. **Spätes Auto (77 % statt 80 %).** **Empfehlung:** Ursache in 7-K suchen und beheben; ein
    erreichbares Ziel muss bis zur Abfahrt erreicht werden.
13. **HA-Befehle für E-Auto, Programme, Komfort und Batterie-Einstellungen.** **Empfehlung:**
    nach 1.0 (eigener PR mit Sicherheitsprüfung), wie in 6-O vorgeschlagen.
14. **Messung auf echter Pi-4-Hardware.** Die CI misst auf einem ARM-Server, der deutlich
    schneller ist als ein Pi 4. Hast du einen Pi 4 oder HA Green? **Empfehlung:** falls ja, einmal
    `scripts/bench_planner.py` im Container laufen lassen (Anleitung in 7-N); sonst ein Aufruf in
    den Discussions.
15. **Versionssprung.** **Empfehlung:** die stabile App springt von 0.2.0 direkt auf 1.0.0 (den
    offenen Release-PR #17 nicht veröffentlichen); vorher Betas `1.0.0-beta.<n>`; der Upgrade-Test
    0.2.0 → 1.0 ist Pflicht. `stage: experimental` entfällt mit 1.0.
16. **Live-Feed für E-Auto/Programme.** **Empfehlung:** beim Abfragen alle 10 s bleiben, außer das
    neue Jetzt-Layout wirkt dadurch träge.
17. **GitHub-Einstellungen.** Bitte GitHub Discussions aktivieren (die Doku-Seite
    läuft auf deinem Server, siehe Frage 23); `main` muss für den Beta-Bump und den
    Weblate-Abgleich weiter erreichbar bleiben. **Empfehlung:** so einrichten.
18. **Screenshots im Repository.** **Empfehlung:** nur der finale Doku-Satz wird eingecheckt;
    Vorher/Nachher-Bilder hängen als Anhang an den PRs, damit das Repository klein bleibt.
19. **MQTT-Passwort im Klartext in `suncore.db`.** Es landet in HA-Backups. **Empfehlung:** so
    lassen und dokumentieren (HA-Backups sind verschlüsselt); der Sicherheits-Review (7-O)
    bestätigt oder empfiehlt eine Änderung.
20. **Modellwahl.** **Empfehlung:** Fable für Design-Spezifikation, Wechselrichter-Test, die
    Ursache „spätes Auto“ (falls Regler), Sicherheits- und Abschlussprüfung; Sonnet für Ansichten,
    Backend, Doku und Release-Technik; Haiku für Übersetzungen und Screenshot-Läufe.
21. **Wechselrichter-Test: Ausnahme von X3.** Für den Test muss SunCore die Einspeisung kurz unter
    den aktuellen Wert begrenzen, obwohl Geräte oder Akku den Strom noch aufnehmen könnten (das
    verbietet X3 sonst). Die Regel gegen Netzbezug (X2) bleibt immer in Kraft. **Empfehlung:**
    Ausnahme nur während eines vom Test geöffneten Fensters (höchstens 10 min), nur für deine
    bestätigten Schritte im Modus Assistiert (ADR-0018, Nachtrag vom 2026-11-25).
22. **Doku-Sprachen per Pull Request.** Die deutsche Nutzer-Doku wird für 1.0 weiter von uns per
    PR gepflegt, nicht in Weblate. **Empfehlung:** so lassen; Weblate für die Doku nach 1.0 prüfen,
    wenn Übersetzer für weitere Sprachen kommen.
23. **Doku-Seite auf deinem Plesk-Server (statt GitHub Pages).** Bei einem veröffentlichten, nicht
    als Vorabversion markierten Release baut die CI die Seite und hängt sie als
    `suncore-docs-<Version>.zip` an das Release; das geht ohne Einrichtung. Das automatische
    Hochladen auf deinen Server ist optional und bleibt aus, solange die Secrets fehlen.
    Einrichtung (alle Menünamen von Plesk sind `UNVERIFIED`, sie hängen von deiner Version ab):
    1. **Zielordner:** Auf derselben Domain liegt dein Portfolio, die SunCore-Doku liegt unter dem
       Unterpfad `/docs/suncore/`. Lege im Dokumentenstamm der Domain den Ordner `docs/suncore/`
       an (Plesk-Dateimanager). Den Dokumentenstamm findest du unter *Websites & Domains →
       Hosting-Einstellungen* (typisch `/var/www/vhosts/<domain>/httpdocs`; bei einer Shell mit
       chroot sieht der Benutzer einen anderen Pfad, dann den Pfad nehmen, den `pwd` nach dem
       SSH-Login zeigt). `DOCS_DEPLOY_PATH` ist das **vollständige Zielverzeichnis**, also
       `<Dokumentenstamm>/docs/suncore/`. Nur dieses Verzeichnis wird mit `--delete` bereinigt;
       der Job lehnt einen leeren Pfad, `/`, Pfade mit `..` und zu flache Pfade ab. Dein
       Portfolio im Dokumentenstamm bleibt unberührt, solange der Pfad stimmt.
    2. **SSH für den Abonnement-Benutzer erlauben:** *Websites & Domains → (Domain) →
       Webhosting-Zugriff*, Zugriff auf die Server-Shell erlauben. `rsync` muss auf dem Server
       installiert sein (`which rsync` nach dem Login prüfen).
    3. **Schlüssel erzeugen** (auf deinem Rechner, ohne Passphrase, nur für diesen Zweck):
       `ssh-keygen -t ed25519 -N "" -C suncore-docs-deploy -f docs_deploy`. Den Inhalt von
       `docs_deploy.pub` in `~/.ssh/authorized_keys` des Abonnement-Benutzers eintragen (per SSH
       oder über die Plesk-Erweiterung für SSH-Schlüssel, falls vorhanden).
    4. **Host-Schlüssel holen und prüfen:** `ssh-keyscan -t ed25519 <host>` ausführen und den
       Fingerabdruck mit dem Server vergleichen (`ssh-keygen -lf` auf dem Server auf
       `/etc/ssh/ssh_host_ed25519_key.pub`). Die Ausgabezeile ist `DOCS_DEPLOY_KNOWN_HOSTS`.
    5. **Repository-Secrets** (*Settings → Secrets and variables → Actions*): `DOCS_DEPLOY_HOST`
       (Servername), `DOCS_DEPLOY_USER` (Abonnement-Benutzer), `DOCS_DEPLOY_KEY` (Inhalt der
       privaten Datei `docs_deploy`), `DOCS_DEPLOY_PATH` (Zielverzeichnis aus Schritt 1),
       `DOCS_DEPLOY_KNOWN_HOSTS` (Zeile aus Schritt 4). Optional
       `DOCS_DEPLOY_URL` (Adresse der Seite, für Sitemap und kanonische Links, zum Beispiel
       `https://<domain>/docs/suncore/`; wird als `SUNCORE_DOCS_URL` gesetzt). Fehlt eines der vier
       ersten, wird der Upload übersprungen;
       fehlt nur `DOCS_DEPLOY_KNOWN_HOSTS`, bricht der Job ab (die Host-Prüfung wird nie
       abgeschaltet).
    6. Der Server liefert die statischen Dateien unter `/docs/suncore/` aus (TLS der Domain
       gilt schon). Das Portfolio darf diesen Pfad nicht mit eigenem Routing überschreiben. Der Job
       lief noch nie; bitte nach dem
       ersten stabilen Release prüfen. Von Hand geht es auch, ganz ohne Secrets: ZIP vom Release
       laden; darin liegt der Ordner `suncore/`, den du nach `<docroot>/docs/` kopierst. Er ist
       für den Unterpfad `/docs/suncore/` gebaut (`scripts/build_docs_zip.sh`).
    **Empfehlung:** so einrichten. Außerdem: Der alte Pfad `docs/user/compatibility.md` ist ohne
    Weiterleitung entfallen (siehe §8, 7-L); wenn du externe Links darauf kennst, melde es.
24. **Weblate-Projekt anlegen (Schritte von Hand, nur du kannst das).** Der Repository-Teil ist
    fertig (7-M); die Werte jeder Komponente stehen mit Begründung in
    [`docs/i18n-weblate.md`](../i18n-weblate.md). Bis zu deiner Antwort bleibt Weblate aus und
    Übersetzungen kommen per Pull Request. Reihenfolge:
    1. Auf `hosted.weblate.org` anmelden und ein Projekt anlegen (Name SunCore, Kurzname
       `suncore`) und Libre-Hosting beantragen. Ob der Libre-Plan kostenlos ist, ist
       `UNVERIFIED`; bitte auf `weblate.org` bestätigen. Weicht der Kurzname ab, die Adressen in
       README und den Translate-Seiten anpassen.
    2. GitHub verbinden: bei Hosted Weblate über *Connect GitHub account* die Hosted-Weblate-App
       für `pxljake/suncore` installieren (so beschreibt es `docs/vcs.rst` von Weblate). Danach
       als Versionsverwaltung **GitHub** (Pull Requests) und als *Push branch* `weblate` wählen;
       Weblate schiebt dann auf den Zweig `weblate` im Repository und öffnet den Pull Request. Die
       genauen Menüs sind `UNVERIFIED`.
    3. Drei Komponenten anlegen, jeweils mit den Werten aus `docs/i18n-weblate.md`:
       `frontend` (Dateiformat *JSON file*, Maske `frontend/src/lib/i18n/locales/*.json`, Quelle
       `en.json`, Flag `icu-message-format`, Einrückung 2), `frontend-params` (Maske
       `frontend/src/lib/i18n/locales/params.*.json`, Quelle `params.en.json`, Repository
       `weblate://<Projekt>/frontend`) und `app-options` (Dateiformat *YAML file*, Maske
       `addon/suncore/translations/*.yaml`, Quelle `en.yaml`, Einrückung 2, keine
       Zeilenumbrüche). Bei allen: neue Sprachen nur auf Anfrage („Contact maintainers").
    4. GitHub-Einstellungen: der Zweig `weblate` darf nicht geschützt sein, `main` bleibt
       geschützt. Optional ein fein abgestuftes Token (nur dieses Repository, *Contents:
       write*) als Secret `WEBLATE_SYNC_TOKEN` hinterlegen, damit CI auch auf dem Commit läuft,
       den der Workflow `weblate-sync` nachschiebt; ohne Secret den Pull Request nach dem
       Sync-Commit schließen und wieder öffnen.
    5. Probe: in Weblate einen deutschen Text ändern, den Pull Request abwarten und prüfen, dass
       `Weblate sync`, `CI` und `App lint` grün sind und die Dateien nur die gewollte Änderung
       enthalten (Einrückung, Umlaute, Reihenfolge der Schlüssel, Aufbau von `de.yaml`). Das ist
       der Test der drei `UNVERIFIED`-Punkte (Umlaute in JSON, YAML-Aufbau von Home Assistant,
       Reihenfolge neuer Schlüssel).
    6. Im README den auskommentierten Weblate-Hinweis (Badge) einschalten und in den beiden
       Translate-Seiten den Satz „Das Projekt ist noch nicht eingerichtet" durch den Link ersetzen.
    **Empfehlung:** so einrichten; die Doku-Übersetzung bleibt vorerst per Pull Request (Frage 22).
25. **Betas als `1.0.0-beta.<n>` (7-N).** `scripts/beta_version.py` kann den Sprung jetzt aus
    `release-please-config.json` lesen, der Schlüssel `release-as` ist dort aber noch nicht
    gesetzt. release-please markiert ihn als veraltet (Ersatz: ein Commit mit der Fußzeile
    `Release-As: 1.0.0`), und er stellt auch den offenen Release-PR #17 auf 1.0.0 um.
    **Empfehlung:** `"release-as": "1.0.0"` setzen, sobald 7-N auf `main` ist (ein Zweizeiler,
    passend zu Frage 15), und nach dem Release wieder entfernen.
26. **Zurück auf 0.2.0 ist nicht möglich (7-N).** Das veröffentlichte 0.2.0 verweigert eine
    Datenbank, die 1.0 angelegt hat (Exit-Code 1, Meldung „newer than the supported“). Das ist
    gewollt, gehört aber in die Release-Notes. **Empfehlung:** dort „vor dem Update eine
    HA-Sicherung machen, ein Zurück gibt es nur über die Sicherung“ vermerken; zusätzlich
    `breaking_versions: ["1.0.0"]` in der stabilen `config.yaml` erwägen, damit die automatische
    Aktualisierung den Sprung nicht von selbst macht (Verhalten beim Supervisor noch zu prüfen).
27. **Mosquitto im Rauchtest.** Das Image ist per Digest fixiert (2.0.23); Dependabot erneuert
    Digests in Skripten nicht. **Empfehlung:** beim Vorbereiten jedes Releases den Digest von
    Hand prüfen (Schritt in der Skill `prepare-release`), sonst läuft der Test mit dem alten Stand.
28. **Sicherheits-Review (7-O), Fragen 28 bis 33: MQTT-Passwort im Klartext (zu Frage 19,
    SEC-22).** Die Annahme „HA-Sicherungen sind verschlüsselt“ stimmt nur, wenn in HA ein
    Sicherungs-Passwort gesetzt ist. In HA Core ist `create_backup.password` ohne Einstellung
    leer. Ein Schlüssel in SunCore würde nichts nützen,
    denn er läge in derselben Sicherung. **Empfehlung:** Speicherung so lassen. In der Doku
    empfehlen wir den Supervisor-Broker (dann wird kein Passwort gespeichert), für einen
    manuellen Broker einen eigenen MQTT-Benutzer mit ACL, und die Verschlüsselung der
    HA-Sicherungen einzuschalten.
29. **Zugriff auf den HA-Konfigurationsordner entfernt (SEC-07).** Die App hatte
    `homeassistant_config` nur lesend eingebunden, benutzt hat ihn kein Code. Darüber waren
    `secrets.yaml` und die Anmelde-Tokens in `.storage/` im Container lesbar. **Empfehlung:**
    entfernt lassen. Braucht eine spätere Funktion eine Datei daraus, bekommt sie einen eigenen
    PR mit Begründung.
30. **Wer darf SunCore über MQTT steuern (SEC-14)?** Jeder, der sich am Mosquitto-Broker
    anmelden kann, darf SunCore steuern. Das sind alle HA-Benutzer, auch Nicht-Admins, und alle
    Apps über den Benutzer `addons`. Möglich sind Not-Aus, Modus senken, Pause, Boost und
    Neuplanung. Hochstufen geht nur mit `allow_mode_raise`. **Empfehlung:** so lassen, denn das
    entspricht dem Entitätsmodell von HA. In der Doku kommt ein ACL-Beispiel für `suncore/#`
    dazu.
31. **Schutz gegen fremde Webseiten (CSRF, SEC-13).** Heute schützen das Ingress-Cookie
    (`SameSite=Strict`), der zufällige Ingress-Pfad und der Admin-Zwang. Zusätzlich würde jede
    schreibende Anfrage eine eigene Kopfzeile verlangen (`X-SunCore-Request: 1`); die Oberfläche
    sendet sie. **Empfehlung:** vor 1.0 als kleiner eigener PR (Backend, Frontend, e2e-Test)
    mit Prüfung durch `control-safety`. Das Auslösen des Not-Aus bleibt ohne die Kopfzeile
    möglich, das Aufheben nicht. **Stand:** in 7-O umgesetzt (`e6617d0`, §8 7-O); steht als
    Verhaltensänderung in den Release-Notes. Offen ist nur dein Einverständnis.
32. **Härtung des Containers (SEC-17, SEC-18).** SunCore läuft im Container als root und ohne
    eigenes AppArmor-Profil; seccomp schaltet der Supervisor für alle Apps ab. **Empfehlung:**
    nach 1.0, denn eigener Benutzer und Profil müssen auf HA OS getestet werden (Rauchtest und
    Upgrade-Test). Ebenso das Update auf ECharts 6 (SEC-21).
33. **Basis-Images per Digest fixieren (SEC-19).** Das Python-Basis-Image und das `uv`-Image
    hängen an Tags. Dependabot erkennt das Basis-Image nicht, weil es über `ARG` kommt.
    **Empfehlung:** beide per Digest fixieren und den Digest im Skill `prepare-release` prüfen,
    zusammen mit dem Mosquitto-Digest des Rauchtests (Frage 27).
34. **Bundle-Budget (7-Q, 7-P).** Auf dem Integrationszweig `phase-7/p-release` misst der
    Standardpfad 256,9 kB gzip (Budget 250 kB), der erste Aufruf 124,9 kB (Budget 125 kB, nur
    0,1 kB Luft), die Experten-Extras 25,5 kB (Budget 30 kB). `npm run size` schlägt damit fehl,
    und CI ist rot, bis entschieden ist. Ursache: 7-Q (Phase-6-Felder) und 7-I (Diagnose) kamen
    nach dem Stand von 7-G (244,1 kB) dazu; jedes Kapitel zählt, auch die nachgeladenen.
    **Empfehlung:** das Budget für den Standardpfad auf 260 kB anheben (ein Einzeiler in
    `frontend/scripts/bundle-size.mjs`) und den ersten Aufruf bei 125 kB lassen; Alternative:
    rund 7 kB Code einsparen (eigener PR; das Messverfahren bleibt, wie es ist).
    **Entschieden (2026-11-25):** Budget für den Standardpfad auf 260 kB angehoben.
