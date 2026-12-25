---
name: goalx-pit-salestop
description: Use for GoalX point-in-time evaluation, backtest cutoffs, SaleStop (22:00 CST) gating, discrete Chinese Sports Lottery stakes, parlay limits, payout caps, and conservative EV pricing.
---

# GoalX PIT & SaleStop Safety

Every pricing, backtest, evaluation, and betting change in GoalX must prove zero look-ahead leakage past the tradable cutoff and obey physical Chinese Sports Lottery (竞彩) ticket constraints.

## Authoritative references

- Domain terms & rules: [CONTEXT.md](../../../CONTEXT.md)
- Settlement & unified bet entity: [ADR-0002](../../../docs/adr/0002-unified-bet-entity.md)
- Score matrix canonical probability: [ADR-0006](../../../docs/adr/0006-score-matrix-canonical-probability.md)
- Closing-odds baseline boundary: [ADR-0007](../../../docs/adr/0007-euro-close-proxy-backtest-baseline.md)

## Decision clock vs. kickoff

1. **`decision_clock` (tradable cutoff)** precedes `kickoff_utc` and respects **`SaleStop` (22:00 CST / Asia/Shanghai)**.
2. **Never read post-`SaleStop` closing odds** when simulating pre-match entry decisions or computing `ev_confirm` / backtest returns. Closing odds belong strictly to ex-post CLV reconciliation.
3. **Never substitute wall-clock `now()`** for a historical decision clock; pass explicit UTC timestamps and convert only for display/calendar cutoffs in `Asia/Shanghai`.
4. **No Jensen bias in consensus odds**: de-vig each bookmaker's full 3-way book (e.g., Shin) in probability space *before* aggregating across books — never average raw decimal odds and de-vig afterwards.
5. **Conservative pricing**: evaluate `ev_lower` against decision-time quotes rather than optimistic point estimates when ranking candidates.

## Chinese Sports Lottery discrete ticket invariants

- **Stake domain**: integer even RMB only (`¥2 × multiple`, multiple ≥ 1). Round payout on the single `¥2` base ticket *before* multiplying by `multiple`.
- **Per-play parlay leg caps**: `crs ≤ 4`, `ttg / hafu ≤ 6`, `had / hhad ≤ 8`.
- **Single-ticket payout caps**: enforce the 200,000 / 500,000 / 1,000,000 RMB tier limits based on leg count.
- **No synthetic rounding drift**: validate base-ticket payout caps against the official rule before summing across ticket groups.

## Verification checklist

- Add a future-sentinel row timestamped strictly *after* `SaleStop` (or `decision_clock`) and assert entry pricing, eligibility, and ticket selection remain unchanged.
- Verify boundary pairs around `decision_clock` (just before vs. exactly at vs. just after) and `¥2` / leg-cap / payout-cap thresholds.
- Run `task lint`, `task type`, and the affected pytest files (or `task check-changed`).
