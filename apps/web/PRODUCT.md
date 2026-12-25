# Product

> GoalX Workstation v3 产品定位、边界与路由规格骨架（Ticket 08 · `D-7.3` / `D-8.2`；Wave 2 起逐页补齐 `4+1` 壳层、`/ops`、统一选注坞、`/desk`、`/portfolio`、`/lab` 终态细节）。

## Users

面向单个本地操作者的中国体育彩票（竞彩/传统足彩）量化分析与记录工作台用户。偏好高密度、键盘可达、时间口径诚实、可追溯拒绝原因与零噪声的决策终端。

## Product Purpose

单机本地优先的赛事数据采集、概率建模、市场隐含定价、纸面验证与人工实盘回录工作站。核心工作链路：

`Ingest → Identity → Price/Model → Decide (EV_lower & Eligibility) → Paper Lock / Manual Live Record → Settle → Review`

## Hard Product Boundaries

- **无自动真实下单**：不连接真实出票渠道，不托管出票凭据；真金票据仅支持赛前建建议与赛后人工回录。
- **纸面与真金物理隔离**：`paper` 与 `live` 账本及资金池严格分离；默认纸面优先。
- **竞彩物理约束**：离散 `¥2 × 倍数` 偶数元整数域、单注 `¥2` 基础票面舍入后再乘倍数、分玩法串关上限（`crs ≤ 4`、`ttg/hafu ≤ 6`、`had/hhad ≤ 8`）、单票赔付封顶（20万 / 50万 / 100万）及 `SaleStop`（22:00 CST）截止门禁。
- **诚实未知与零前视**：证据缺失、源过期、无情报或未确认身份均显式展示原因，严禁静默降级为空结果或调用大模型强猜。
- **本地同源架构**：Web 通过同源 `/api` 访问单进程 `Granian --workers 1`（内嵌 `APScheduler 3.11`），生产态零 `VITE_API_BASE_URL`。

## Route Architecture

当前路由清单一律以 [`src/config/route-manifest.json`](src/config/route-manifest.json)（18 条懒加载且 100% 带 `validateSearch` 的路由）为基准；Wave 2（Ticket 09）将收敛至 Workstation v3 **`4+1` 主导航壳层**（含 15 条旧路由重定向与全局 `⌘K` 面板）。
