# Design System

> GoalX Workstation v3 视觉设计系统骨架（Ticket 08 · `D-7.2` / `D-8.2`；Wave 6 Ticket 18 定稿全量组件与四象限 E2E 视觉验收规范）。

## Color Token Hierarchy (Pure OKLCH)

所有原始颜色字面量仅允许出现在 `apps/web/src/styles/design-tokens/` 下的四层 CSS 文件中，由 `tooling/quality/frontend_gates.mjs` 机器强制守卫：

1. [`tokens-base.css`](src/styles/design-tokens/tokens-base.css)：原子 OKLCH 色阶（neutral / red / green / amber / blue / orange / teal / violet / white-alpha）与基础圆角。
2. [`tokens-semantic.css`](src/styles/design-tokens/tokens-semantic.css)：浅色（`:root`）与暗色（`.dark`）语义表面、前景、边框与反馈令牌；`--success` 校准为 `--primitive-green-700`（满足 WCAG AA 正文对比度）。
3. [`tokens-domain.css`](src/styles/design-tokens/tokens-domain.css)：业务域色彩（资格判定、EV 涨跌、纸面/真金区分）。
4. [`tokens-data-viz.css`](src/styles/design-tokens/tokens-data-viz.css)：图表序列配色令牌。

Canvas / ECharts 运行时统一通过 [`src/lib/oklch.ts`](src/lib/oklch.ts) 读取实时主题 CSS 变量并转换为 `rgb()` / `rgba()`，确保兼容 ZRender 6.1 色彩辅助函数并响应主题切换。

## Typography & Layout Discipline

- 数值列、赔率、EV、金额与时间戳统一启用等宽数字（`tabular-nums`）。
- 界面默认高密度、低装饰、语义化 ARIA 角色与键盘焦点环清晰可见；禁止用颜色作为唯一状态编码（需配合文字标签/图标）。
- 时间戳面向用户统一显示北京时间（`Asia/Shanghai`, `+08:00`）。

## Architecture & Performance Budgets

- **FSD 分层**：`src/lib` / `src/components`（纯展示、零 TanStack Query） → `src/features/*/index.ts` → `src/workflows` → `src/pages` / `src/router.tsx`，由 [`dependency-cruiser.config.mjs`](dependency-cruiser.config.mjs) 与 `task web-arch` 强制守卫。
- **包体积预算**（`apps/web/scripts/check-build-budget.mjs`）：首屏 JS gzip `≤ 300 KiB`、首屏 CSS gzip `≤ 120 KiB`、单块 raw `≤ 500 KiB`、核心字体 raw `≤ 300 KiB`，且所有路由必须动态懒加载。
