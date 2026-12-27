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

<!-- impeccable:design-map -->
Name: GoalX Workstation v3
Colors: primary: primary oklch(0.205 0 0); secondary: profit-red oklch(0.535 0.235 27.325); tertiary: chart-blue oklch(0.546 0.245 262.881); neutral: surface-0 oklch(0.972 0.006 255) (+10 more in the sidecar)
Fonts: Geist Variable (headline, title, body, label)
Type sizes: headline 1.25rem, title 1rem, body 0.875rem, label 0.75rem
Spacing: xs 4px, sm 8px, md 12px, lg 16px, xl 24px
Radius: sm 4.8px, md 6.4px, lg 8px, xl 11.2px, pill 20.8px
North Star: "The Quantitative Slate Desk"
Rules:
- The Four-Layer OKLCH Token Boundary Rule. Raw color literals are forbidden outside `src/styles/design-tokens/*.css` (and the runtime Canvas converter [`src/lib/oklch.ts`](src/lib/oklch.ts), paired with [`use-echarts.ts`](src/components/charts/use-echarts.ts) for ZRender 6.1 ...
- The Dual-Layer Semantic Color Firewall Rule. Profit emphasis (`--profit` / `--ev-positive`) is strictly reserved for options passing all three conditions simultaneously: eligible ∧ conservative lower bound `EV_lower > 0` ∧ no adverse-protection trap.
- The Honest Timezone Rule. User-facing business times and `SaleStop` cutoffs render in Beijing time (`Asia/Shanghai`, `+08:00`); cross-venue snapshots (such as Polymarket) explicitly display a `UTC` label.
- The Color-Plus-Sign Rule. Never encode profit, loss, eligibility, or warning state by color alone; always pair semantic color with explicit `+/-` signs, text labels, or icons.
- The Tonal-Layering-Over-Shadow Rule. At rest, cards, tables, and navigation panels use surface contrast and 1px `--border` hairlines rather than drop shadows.
Don't:
- Don't introduce raw hex/rgb/hsl/oklch color literals outside `src/styles/design-tokens/` (or `src/lib/oklch.ts`).
- Don't highlight point-positive bets with `--profit` when `EV_lower ≤ 0`, ineligible, or trapped by adverse protection.
- Don't rely on color alone to signal profit/loss, staleness, or validation errors — always pair with signs, labels, or icons.
- Don't render trading/order-placement controls inside read-only Polymarket orderbook views.
Components (14): Buttons, Chips & Badges, Tables, Navigation, Quantitative Domain Visualizations, Primary Button, Outline Button, Status Pill Badge, Slate Card Surface, Compact Data Table, EV Interval Bar, Desk Filter Ribbon, Cross-Venue Hedge Calculator, PIT Time-Machine Bar
Map: src/styles/design-tokens/tokens-base.css
Map: src/styles/design-tokens/tokens-semantic.css
Map: src/styles/design-tokens/tokens-domain.css
Map: src/styles/design-tokens/tokens-data-viz.css
Map: src/lib/oklch.ts
Map: src/components/charts/use-echarts.ts
Map: src/components/data/ev-interval-bar.tsx
Map: src/components/data/dual-trajectory-spark.tsx
Full: .impeccable/design-full.md (read a section when you need its detail)
