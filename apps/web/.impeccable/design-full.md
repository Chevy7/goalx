---
name: "GoalX Workstation v3"
description: "High-density OKLCH mineral-slate quantitative sports lottery analysis and dual-ledger workstation"
colors:
  primary: "oklch(0.205 0 0)"
  primary-dark: "oklch(0.922 0 0)"
  surface-0: "oklch(0.972 0.006 255)"
  surface-1: "oklch(1 0 0)"
  surface-2: "oklch(0.946 0.009 255)"
  surface-0-dark: "oklch(0.148 0.012 260)"
  surface-1-dark: "oklch(0.185 0.013 260)"
  surface-2-dark: "oklch(0.215 0.014 260)"
  foreground: "oklch(0.145 0 0)"
  foreground-dark: "oklch(0.985 0 0)"
  muted-foreground: "oklch(0.47 0 0)"
  border: "oklch(0.892 0.012 255)"
  profit-red: "oklch(0.535 0.235 27.325)"
  loss-green: "oklch(0.527 0.154 150.069)"
  warning-amber: "oklch(0.505 0.163 48.998)"
  info-blue: "oklch(0.488 0.217 264.376)"
  venue-polymarket: "oklch(0.49 0.15 275)"
  chart-blue: "oklch(0.546 0.245 262.881)"
  chart-orange: "oklch(0.646 0.222 41.116)"
  chart-teal: "oklch(0.6 0.118 184.704)"
  chart-violet: "oklch(0.541 0.281 293.009)"
typography:
  headline:
    fontFamily: '"Geist Variable", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "1.25rem"
    fontWeight: 600
    lineHeight: 1.3
    letterSpacing: "-0.01em"
  title:
    fontFamily: '"Geist Variable", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "1rem"
    fontWeight: 600
    lineHeight: 1.35
    letterSpacing: "-0.005em"
  body:
    fontFamily: '"Geist Variable", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.5
    letterSpacing: "0em"
  label:
    fontFamily: '"Geist Variable", "PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei", system-ui, sans-serif'
    fontSize: "0.75rem"
    fontWeight: 500
    lineHeight: 1.35
    letterSpacing: "0.01em"
rounded:
  sm: "4.8px"
  md: "6.4px"
  lg: "8px"
  xl: "11.2px"
  pill: "20.8px"
spacing:
  xs: "4px"
  sm: "8px"
  md: "12px"
  lg: "16px"
  xl: "24px"
components:
  button-primary:
    backgroundColor: "{colors.primary}"
    textColor: "{colors.surface-1}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "0px 10px"
    height: "32px"
  button-secondary:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.primary}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "0px 10px"
    height: "32px"
  button-outline:
    backgroundColor: "{colors.surface-0}"
    textColor: "{colors.foreground}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "0px 10px"
    height: "32px"
  button-destructive:
    backgroundColor: "{colors.surface-1}"
    textColor: "{colors.profit-red}"
    typography: "{typography.body}"
    rounded: "{rounded.lg}"
    padding: "0px 10px"
    height: "32px"
  badge-pill:
    backgroundColor: "{colors.surface-2}"
    textColor: "{colors.primary}"
    typography: "{typography.label}"
    rounded: "{rounded.pill}"
    padding: "2px 8px"
    height: "20px"
  card-surface:
    backgroundColor: "{colors.surface-1}"
    textColor: "{colors.foreground}"
    rounded: "{rounded.lg}"
    padding: "16px"
---

# Design System: GoalX Workstation v3

## Overview

**Creative North Star: "The Quantitative Slate Desk"**

GoalX Workstation v3 is a high-density, local-first quantitative sports lottery analysis and dual-ledger workstation built on pure OKLCH cool mineral-slate surfaces. The interface prioritizes precision, honest temporal labeling, traceable rejection reasons, and keyboard-first ergonomics over decorative flourish.

Every visual decision serves a calm, analytical reading rhythm: flat three-tier mineral-slate planes separate navigation, primary tables, and contextual overlays without heavy drop shadows, while a strict dual-layer color firewall keeps profit/loss signals isolated from chart series and unconfirmed estimates.

**Key Characteristics:**
- Pure OKLCH four-layer token hierarchy enforced mechanically by `tooling/quality/frontend_gates.mjs`.
- Flat three-tier cool mineral-slate surfaces (`--surface-0`, `--surface-1`, `--surface-2`) calibrated for both light and dark modes.
- Dual-layer semantic color firewall following CN money-layer convention (red-profit / green-loss paired with explicit `+/-` signs).
- Keyboard-first `4+1` workstation topology (`⌘K` palette, `j/k` triage focus, `Enter` deep dive) with zero mobile horizontal overflow.
- Real-time OKLCH-to-RGB Canvas/ECharts bridging for theme switching without visual flicker.

## Colors

All raw color primitives live exclusively inside four layered CSS files under `apps/web/src/styles/design-tokens/`: [`tokens-base.css`](src/styles/design-tokens/tokens-base.css), [`tokens-semantic.css`](src/styles/design-tokens/tokens-semantic.css), [`tokens-domain.css`](src/styles/design-tokens/tokens-domain.css), and [`tokens-data-viz.css`](src/styles/design-tokens/tokens-data-viz.css).

### Primary
- **Ink Slate Primary** (`oklch(0.205 0 0)` light / `oklch(0.922 0 0)` dark): High-contrast primary action buttons, active toggles, and key emphasis controls (`--primary`).

### Secondary
- **Polymarket Venue Indigo** (`oklch(0.49 0.15 275)` light / `oklch(0.68 0.14 275)` dark): Dedicated cross-venue identity color for Polymarket implied probability curves and orderbook ladders (`--venue-pm`).
- **Status & Semantic Feedback**: Calibrated for WCAG AA contrast on both light and dark slate surfaces — Warning Amber (`oklch(0.505 0.163 48.998)`), Info Blue (`oklch(0.488 0.217 264.376)`), Success / Loss Green (`oklch(0.527 0.154 150.069)`), and Destructive / Profit Red (`oklch(0.535 0.235 27.325)`).

### Tertiary
- **Data-Viz Series Palette** (`--chart-1..5`): Deliberately avoids red/green money-layer collision using Chart Blue (`oklch(0.546 0.245 262.881)`), Chart Orange (`oklch(0.646 0.222 41.116)`), Chart Teal (`oklch(0.6 0.118 184.704)`), Chart Violet (`oklch(0.541 0.281 293.009)`), and Amber (`oklch(0.505 0.163 48.998)`).

### Neutral
- **Three-Tier Mineral Slate Surfaces**:
  - `--surface-0` (`oklch(0.972 0.006 255)` light / `oklch(0.148 0.012 260)` dark): Application canvas background.
  - `--surface-1` (`oklch(1 0 0)` light / `oklch(0.185 0.013 260)` dark): Primary data tables and cards.
  - `--surface-2` (`oklch(0.946 0.009 255)` light / `oklch(0.215 0.014 260)` dark): Overlays, contextual dock, popovers, and table headers.
- **Typography & Hairlines**: Primary ink (`oklch(0.145 0 0)` light / `oklch(0.985 0 0)` dark), muted secondary labels (`oklch(0.47 0 0)` light / `oklch(0.708 0 0)` dark), and hairline border (`oklch(0.892 0.012 255)` light / `oklch(1 0 0 / 10%)` dark).

### Named Rules
**The Four-Layer OKLCH Token Boundary Rule.** Raw color literals are forbidden outside `src/styles/design-tokens/*.css` (and the runtime Canvas converter [`src/lib/oklch.ts`](src/lib/oklch.ts), paired with [`use-echarts.ts`](src/components/charts/use-echarts.ts) for ZRender 6.1 theme re-rendering).

**The Dual-Layer Semantic Color Firewall Rule.** Profit emphasis (`--profit` / `--ev-positive`) is strictly reserved for options passing all three conditions simultaneously: eligible ∧ conservative lower bound `EV_lower > 0` ∧ no adverse-protection trap. Point-positive options with `EV_lower ≤ 0` or ineligible status remain muted neutral.

## Typography

**Display & Body Font:** `Geist Variable` with Chinese sans fallback stack (`"PingFang SC", "HarmonyOS Sans SC", "MiSans", "Microsoft YaHei", system-ui, sans-serif`).
**Numeric Discipline:** Mandatory `tabular-nums` on every odds value, probability, handicap line, EV interval, stake, ticket count, hash, and timestamp.

**Character:** Compact, tabular, and utilitarian — tuned for high-density multi-column comparison tables without line jitter during live updates.

### Hierarchy
- **Headline** (`600`, `1.25rem` / `20px`, `1.3`): Workspace titles and major modal headings.
- **Title** (`600`, `1rem` / `16px`, `1.35`): Panel headers, fixture names, and card group titles.
- **Body** (`400`, `0.875rem` / `14px`, `1.5`): Default readable copy and comfortable table density (`13px` in `data-density="compact"` triage tables).
- **Label** (`500`, `0.75rem` / `12px`, `1.35`, `0.01em`): Pills, metadata badges, axis labels, and status indicators.

### Named Rules
**The Honest Timezone Rule.** User-facing business times and `SaleStop` cutoffs render in Beijing time (`Asia/Shanghai`, `+08:00`); cross-venue snapshots (such as Polymarket) explicitly display a `UTC` label.

**The Color-Plus-Sign Rule.** Never encode profit, loss, eligibility, or warning state by color alone; always pair semantic color with explicit `+/-` signs, text labels, or icons.

## Layout

- **`4+1` Workstation Topology**: Five core workspaces — 作战台 `/desk` (converged 3-mode `tape | triage | pool` with URL-synced orthogonal `DeskFilterRibbon` and 3 dynamic Venue Lenses: `cross_venue`, `sporttery`, `polymarket`), 单场深研 `/fixtures/$id` (sticky header + URL-synced 5-panel `?tab=summary|odds|matrix|evidence|notes` with `1..5` shortcuts), 票据与账本 `/portfolio` (isolated `paper` vs `live` ledgers + lazy read-only cross-venue hedge calculator on open Jingcai singles), 量化实验室 `/lab` (`lifecycle | calibration | review`), and 语料与哨兵 `/ops`, plus secondary `/glossary`.
- **Legacy Redirect Compatibility**: All 16 redirect routes (15 historical routes plus `/`) preserve local basket drafts and ledger mode without loss (`all/had/goals/polymarket` normalize into `view=tape`, `pool4` into `view=pool&poolGame=goals4`).
- **Desktop (`1440×900`, fluid `max-w-[1680px]`)**: Collapsible left navigation rail + high-density central workspace + persistent right dual-mode dock (`FixtureInspectorDock` 速览 & sole `UnifiedSlipDock`, toggled via `b`; `j/k` and row clicks never steal focus from non-empty slip).
- **Mobile (`390×844`)**: Collapses to bottom navigation and compact ticket/slip drawer with zero horizontal overflow across core routes.
- **Keyboard First**: `⌘K` / `Ctrl+K` command palette; `j` / `k` row focus syncing preview dock; `1..5` research tabs; `r` manual board refresh (paused in PIT replay); `Enter` opens fixture deep dive.
- **PIT Replay & Matchday Telemetry**: Global top bar displays live board sync heartbeat, `30s` auto-poll toggle, and real active pool period capsule (hidden when none); active `?asOf=` displays an amber replay banner and hard-locks slip submission and note creation.

## Elevation & Depth

This system is flat and relies on tonal surface layering plus hairline 1px borders rather than ambient drop shadows. Depth hierarchy flows strictly from canvas (`--surface-0`) to primary work surface (`--surface-1`) to elevated overlays, headers, and docks (`--surface-2`).

### Named Rules
**The Tonal-Layering-Over-Shadow Rule.** At rest, cards, tables, and navigation panels use surface contrast and 1px `--border` hairlines rather than drop shadows. Visible elevation rings appear exclusively for keyboard focus (`focus-visible:ring-3`) and floating overlays.

## Shapes

- **Base Radius (`--radius: 0.5rem` / `8px`)**: Standard buttons, cards, and containers.
- **Compact Controls (`6.4px` / `4.8px`)**: `sm` and `xs` button variants for high-density toolbars.
- **Pill Capsules (`20.8px` / `rounded-4xl`)**: Badges, `CaliberPill`, `SaleStop` countdown, and venue status indicators.
- **Borders**: Crisp 1px hairlines (`--border`, `--input`), shifting to high-visibility focus rings (`--ring`) on keyboard navigation.

## Components

### Buttons
- **Shape:** Gently rounded (`8px`, compact `6.4px` / `4.8px`).
- **Primary:** Ink Slate fill (`--primary`), contrasting label (`--primary-foreground`), `32px` default height, `10px` horizontal padding.
- **Outline / Secondary / Ghost / Destructive:** Surface-matched hairline or tonal fills; destructive actions use translucent `--destructive/10` with `--destructive` text; active press shifts `translate-y-px`.

### Chips & Badges
- **Style:** Pill capsule (`20.8px` radius, `20px` height, `12px` medium text) with `1px` border on `outline` variant and subtle translucent fill on `destructive`.

### Cards / Containers
- **Corner Style:** `8px` (`--radius`).
- **Background:** `--surface-1` resting over `--surface-0` canvas.
- **Border & Padding:** `1px` `--border` hairline, `16px` standard internal padding, zero ambient shadow.

### Tables
- **Density Variants:** Default comfortable (`14px`, `40px` header) and compact (`data-density="compact"`, `13px`, `py-1.5` ~36px row height) wrapped in keyboard-focusable horizontal scroll containers (`tabIndex={0}`).

### Navigation
- **Style:** Collapsible left rail on desktop (`lg+`), bottom navigation bar on mobile (`<lg`), and global top态势条 with `CaliberPill`, sentinel dot, `SaleStop` countdown, `⌘K` trigger, ledger mode switcher, dock toggle, and theme switcher.

### Quantitative Domain Visualizations

| Component | Path | Responsibility & Key Invariant |
| --- | --- | --- |
| `EvIntervalBar` | [`ev-interval-bar.tsx`](src/components/data/ev-interval-bar.tsx) | `[EV_lower, EV_upper]` bar relative to `0%`, enforcing Dual-Layer Semantic Color Firewall |
| `DualTrajectorySpark` | [`dual-trajectory-spark.tsx`](src/components/data/dual-trajectory-spark.tsx) | Pinnacle sharp anchor vs official implied probability sparkline preserving distinct timelines |
| `ScoreMatrixHeatmap` | [`score-matrix-heatmap.tsx`](src/components/data/score-matrix-heatmap.tsx) | 7×7 scoreline heatmap, Skellam goal-diff distribution, `ln λ` strength waterfall |
| `MultiMarketTimelineChart` | [`multi-market-timeline-chart.tsx`](src/components/charts/multi-market-timeline-chart.tsx) | ECharts multi-market devigged probability timeline with `-75m` and `SaleStop` anchor lines |
| `SemanticOrderbookLadder` | [`semantic-orderbook-ladder.tsx`](src/components/data/semantic-orderbook-ladder.tsx) | Read-only Polymarket L2 Top-5 depth ladder, 3-tier VWAP, `contract_semantics` lock, `PolymarketSynthesisPanel` 3-way overround/Yes-No savings & lag badge (zero trade controls) |
| `DeskFilterRibbon` | [`desk-filter-ribbon.tsx`](src/components/data/desk-filter-ribbon.tsx) | Orthogonal URL-synced filter ribbon (`venue`, `tier`, bilingual multi-select `leagues` with facet counts, `marketGroup`, `window`, `hideClosed`, `onlyEdge`, `sort`, `q`) |
| `CrossVenueHedgeCalculator` | [`cross-venue-hedge-calculator.tsx`](src/components/data/cross-venue-hedge-calculator.tsx) | Read-only L2 hedge/lock-profit calculator with hard `90m_3way` semantic lock and explicit user-entered FX rate |
| `PitTimeMachineBar` | [`pit-time-machine-bar.tsx`](src/components/data/pit-time-machine-bar.tsx) | Collapsible Beijing-time PIT replay bar (`T-24h`, `T-75m`, `SaleStop`, `T-1m`) pairing with amber banner and hard submit lock |
| `StrategyStateMachine` | [`strategy-state-machine.tsx`](src/components/data/strategy-state-machine.tsx) | 6-stage strategy state machine (human-gated promotion, automatic rollback circuit breakers) |
| `PortfolioAttributionChart` | [`portfolio-attribution-chart.tsx`](src/components/charts/portfolio-attribution-chart.tsx) | ECharts 4-step after-tax profit attribution bridge (`±¥0.01` closed) and pre/post-tax equity curves |
| `LabCalibrationCharts` | [`lab-calibration-charts.tsx`](src/components/charts/lab-calibration-charts.tsx) | ECharts reliability calibration curve and `±2SE` error-bar forest plot |

## Do's and Don'ts

### Do:
- **Do** declare all colors as OKLCH tokens inside `src/styles/design-tokens/*.css` and bridge Canvas/ECharts via [`src/lib/oklch.ts`](src/lib/oklch.ts).
- **Do** preserve strict FSD layering (`src/lib` / `src/components` zero TanStack Query → `src/features/*/index.ts` → `src/workflows` → `src/pages` / `src/router.tsx`) enforced by [`dependency-cruiser.config.mjs`](dependency-cruiser.config.mjs) and `task web-arch`.
- **Do** keep all 22 routes 100% lazy-loaded with `validateSearch` guarded by `apps/web/scripts/audit-route-manifest.mjs`.
- **Do** satisfy build budgets (`apps/web/scripts/check-build-budget.mjs`): initial JS gzip `≤ 300 KiB`, initial CSS gzip `≤ 120 KiB`, single chunk raw `≤ 500 KiB`, core fonts raw `≤ 300 KiB`.
- **Do** maintain Vitest branch coverage `≥ 85%` (`task web-coverage`) and Playwright 4-quadrant (`1440×900` / `390×844` × light / dark) `axe` zero-serious-violation gates (`task web-e2e`, `task web-e2e-loop`).

### Don't:
- **Don't** introduce raw hex/rgb/hsl/oklch color literals outside `src/styles/design-tokens/` (or `src/lib/oklch.ts`).
- **Don't** highlight point-positive bets with `--profit` when `EV_lower ≤ 0`, ineligible, or trapped by adverse protection.
- **Don't** rely on color alone to signal profit/loss, staleness, or validation errors — always pair with signs, labels, or icons.
- **Don't** render trading/order-placement controls inside read-only Polymarket orderbook views.
