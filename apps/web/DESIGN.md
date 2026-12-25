# Design System

> GoalX Workstation v3 视觉设计系统权威定稿（Ticket 18 · `UX-4`）。本文件严格提炼自已落盘并构建验证的令牌、组件、FSD 架构与无障碍门禁源码。

## 1. Pure OKLCH Token Hierarchy & 3-Tier Mineral Slate Surfaces

所有原始颜色字面量仅允许出现在 `apps/web/src/styles/design-tokens/` 下的四层 CSS 文件中，由 `tooling/quality/frontend_gates.mjs` 机器强制守卫：

1. [`tokens-base.css`](src/styles/design-tokens/tokens-base.css)：原子 OKLCH 色阶与圆角基础（`--radius: 0.5rem`）——包含 `neutral`、`slate`（矿石冷板岩：`50/100/200` 与 `800/850/900`）、`indigo`、`red`、`green`、`amber`、`blue`、`orange`、`teal`、`violet` 及半透明白描边（`white-alpha-10/15`）。
2. [`tokens-semantic.css`](src/styles/design-tokens/tokens-semantic.css)：浅色（`:root`）与暗色（`.dark`）**三阶中性表面层级**与语义反馈令牌：
   - `--surface-0`（应用底画布：`slate-50` / `slate-900`）
   - `--surface-1`（主表与卡片：`neutral-0` / `slate-850`）
   - `--surface-2`（浮层、侧坞、表头：`slate-100` / `slate-800`）
   - 对比度校准：`--warning`（`amber-700` / `amber-400`）、`--info`（`blue-700` / `blue-400`）、`--success`（`green-700` / `green-400`）、`--destructive`（`red-600` / `red-400`）。
3. [`tokens-domain.css`](src/styles/design-tokens/tokens-domain.css)：业务金钱层与场域令牌（遵循国内红盈绿亏配显式正负号约定）：
   - `--profit` / `--ev-positive`（`red-600` / `red-400`）、`--loss` / `--ev-negative`（`green-700` / `green-400`）
   - `--tax-cliff-warn`（`amber-700` / `amber-400`）、`--tax-cliff-danger`（`red-600` / `red-400`）
   - `--sale-open`（`blue-700` / `blue-400`）、`--sale-closing`（`amber-700` / `amber-400`）、`--sale-stopped`（`neutral-600` / `neutral-400`）
   - `--venue-pm`（`indigo-600` / `indigo-400`，Polymarket 跨场域曲线专属身份色）
4. [`tokens-data-viz.css`](src/styles/design-tokens/tokens-data-viz.css)：图表序列配色令牌（`--chart-1..5`：蓝/橙/青/紫/琥珀，刻意避开红绿金钱层冲突），辅以 `--chart-grid` 与 `--chart-axis`。

### Dual-Layer Semantic Color Firewall

- **金钱与正边际层**：盘面与研究页中仅当选项同时满足「可投资格通过 ∧ 保守下界 `EV_lower > 0` ∧ 未命中逆向保护陷阱」时，才允许使用 `--profit` 强调色；点估计为正但 `EV_lower ≤ 0` 或不可投选项一律保持中性次级色。
- **Canvas / ECharts 实时桥接**：[`src/lib/oklch.ts`](src/lib/oklch.ts) 在运行时读取当前 DOM 主题的 CSS 自定义属性并将 `oklch()` 转换为 `rgb()` / `rgba()`（兼容 ZRender 6.1 色彩辅助函数），配合 [`use-echarts.ts`](src/components/charts/use-echarts.ts) 监听浅/暗切换事件实时重绘。

## 2. Typography, Density & Timezone Rules

- **等宽数字**：一切赔率、概率、盘线、EV、金额、注数、哈希与时间戳强制启用 `tabular-nums`。
- **可访问性**：禁止以颜色作为唯一状态编码，须配明确正负号、文字标签或图标；键盘焦点环清晰可见；所有路由与交互控件满足 `axe` 零严重违例（light/dark × desktop/mobile）。
- **时区规范**：面向用户的业务时间与停售时刻统一显示北京时间（`Asia/Shanghai`, `+08:00`）；Polymarket 快照等跨场域 UTC 时间显式带 `UTC` 标签。

## 3. `4+1` Workstation Topology & Responsive Breakpoints

- **五个核心工作区**：作战台 `/desk`（`triage | all | had | goals | pool | pool4 | polymarket`）、单场深研 `/fixtures/$id`、票据与账本 `/portfolio`（双账本物理隔离：`paper` vs `live`）、量化实验室 `/lab`（`lifecycle | calibration | review`）、语料与哨兵 `/ops`。
- **旧路由兼容**：全部 16 条重定向路由（15 条历史旧路由 + `/` 根路径）无损重定向至对应工作区子视图，不丢失选注篮草稿与账本视角。
- **键盘优先**：`⌘K` / `Ctrl+K` 全局命令面板；`/desk` 列表焦点态支持 `j` / `k` 切换速览、`Enter` 进入单场深研室。
- **响应式拓扑**：桌面宽屏（`1440×900`）呈现左侧可折叠导航轨 + 中间高密度数据主面 + 右侧常驻速览/计税组选注双模坞；移动端（`390×844`）收敛为紧凑导航与底部唤出浮条/大字打票照单卡，核心工作区零横向溢出。

## 4. Shipped Quantitative Components & Visualizations

| 组件 | 路径 | 职责与核心不变量 |
| --- | --- | --- |
| `EvIntervalBar` | [`ev-interval-bar.tsx`](src/components/data/ev-interval-bar.tsx) | `[EV_lower, EV_upper]` 相对 `0%` 轴区间条，严格执行 U2 双层语义色防火墙 |
| `DualTrajectorySpark` | [`dual-trajectory-spark.tsx`](src/components/data/dual-trajectory-spark.tsx) | 平博尖锐锚 vs 竞彩官方隐含概率火花线，保留各自时间轴 |
| `ScoreMatrixHeatmap` | [`score-matrix-heatmap.tsx`](src/components/data/score-matrix-heatmap.tsx) | 7×7 比分热力矩阵、Skellam 净胜球分布、`ln λ` 强度瀑布 |
| `MultiMarketTimelineChart` | [`multi-market-timeline-chart.tsx`](src/components/charts/multi-market-timeline-chart.tsx) | ECharts 多市场去水隐含概率时序图，含 `-75m` 与 `SaleStop` 锚线 |
| `SemanticOrderbookLadder` | [`semantic-orderbook-ladder.tsx`](src/components/data/semantic-orderbook-ladder.tsx) | Polymarket 只读 L2 Top-5 深度梯、三档 VWAP 与 `contract_semantics` 硬锁（零下单控件） |
| `StrategyStateMachine` | [`strategy-state-machine.tsx`](src/components/data/strategy-state-machine.tsx) | 策略六级状态机（晋升恒人审锁定、三大回滚熔断器全自动） |
| `PortfolioAttributionChart` | [`portfolio-attribution-chart.tsx`](src/components/charts/portfolio-attribution-chart.tsx) | ECharts 四步税后利润归因桥接图（`±¥0.01` 闭合）与税前/税后双净值曲线 |
| `LabCalibrationCharts` | [`lab-calibration-charts.tsx`](src/components/charts/lab-calibration-charts.tsx) | ECharts 校准可靠性对角线曲线与 `±2SE` 误差棒森林图 |

## 5. Architecture, Performance Budgets & Verification Gates

- **FSD 分层**：`src/lib` / `src/components`（纯展示、零 TanStack Query）→ `src/features/*/index.ts` → `src/workflows` → `src/pages` / `src/router.tsx`，由 [`dependency-cruiser.config.mjs`](dependency-cruiser.config.mjs) 与 `task web-arch` 强制守卫。
- **单源路由清单**：全部 22 条路由 100% `validateSearch` 与懒加载，由 `apps/web/scripts/audit-route-manifest.mjs` 守卫。
- **包体积预算**（`apps/web/scripts/check-build-budget.mjs`）：首屏 JS gzip `≤ 300 KiB`、首屏 CSS gzip `≤ 120 KiB`、单块 raw `≤ 500 KiB`、核心字体 raw `≤ 300 KiB`。
- **端到端与覆盖率门禁**：Vitest 分支覆盖率 `≥ 85%`（`task web-coverage`）；Playwright 覆盖桌面（`1440×900`）与移动（`390×844`）× 浅色/暗色四象限 `axe` 零严重违例及真实全栈闭环（`task web-e2e`、`task web-e2e-loop`）。
