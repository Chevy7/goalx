# Product

> GoalX Workstation v3 产品定位、边界与 `4+1` 路由规格（Ticket 09 · `UX-1 / UX-2 / UX-4`；Wave 2–6 逐票补齐 `/ops` 哨兵接口、统一计税组选注坞、`/desk` 定价核主表与 `/fixtures/$id` 五联深研室）。

## Users

面向单个本地操作者的中国体育彩票（竞彩/传统足彩）量化分析与记录工作台用户。偏好高密度、键盘可达、时间口径诚实、可追溯拒绝原因与零噪声的决策终端。

## Product Purpose

单机本地优先的赛事数据采集、概率建模、市场隐含定价、纸面验证与人工实盘回录工作站。核心工作链路：

`Ingest → Identity → Price/Model → Decide (EV_lower & Eligibility) → Paper Lock / Manual Live Record → Settle → Review`

## Hard Product Boundaries

- **无自动真实下单**：不连接真实出票渠道，不托管出票凭据；真金票据仅支持赛前建建议与赛后人工回录。
- **纸面与真金物理隔离**：`paper` 与 `live` 账本及资金池严格分离；顶栏提供全局视角切换，默认纸面优先。
- **竞彩物理约束**：离散 `¥2 × 倍数` 偶数元整数域、单注 `¥2` 基础票面舍入后再乘倍数、分玩法串关上限（`crs ≤ 4`、`ttg/hafu ≤ 6`、`had/hhad ≤ 8`）、单票赔付封顶（20万 / 50万 / 100万）及 `SaleStop`（22:00 CST）截止门禁。
- **诚实未知与零前视**：证据缺失、源过期、无情报或未确认身份均显式展示原因，严禁静默降级为空结果或硬编码假指标。
- **本地同源架构**：Web 通过同源 `/api` 访问单进程 `Granian --workers 1`（内嵌 `APScheduler 3.11`），生产态零 `VITE_API_BASE_URL`。

## Workstation v3 Shell (`4+1` Topology)

- **左侧可折叠导航轨**：5 个一级工作区（`作战台 /desk`、`单场深研 /fixtures/$id`、`票据与账本 /portfolio`、`量化实验室 /lab`、`语料与哨兵 /ops`）+ 次级入口 `词典 /glossary`。窄屏（`<lg`）自动退化为底部导航栏。
- **顶栏全局态势条**：页面标题 + 可折叠 `CaliberPill` 口径胶囊、哨兵健康灯、`SaleStop`（22:00 CST）倒计时胶囊、彩池状态胶囊、`⌘K` 命令面板、全局账本视角切换、上下文坞开关与主题切换。
- **右侧双模上下文坞**（`xl:` 宽屏常驻，`b` 键显隐）：`速览`（配合 `j/k` 行焦点零跳转同步单场摘要）与 `选注篮`（跨路由保留草稿并直达锁单）。
- **主工作面**：桌面扩展至流体 `max-w-[1680px]`，配微冷矿石板岩三阶表面（`--surface-0 / --surface-1 / --surface-2`）。

## Canonical Routes & 15 Lossless Legacy Redirects

权威清单一律以 [`src/config/route-manifest.json`](src/config/route-manifest.json)（22 条路由，100% 懒加载 + 100% `validateSearch`）为准：

| 规范路由 | 工作区 | 子切面（URL 参数） |
| --- | --- | --- |
| `/desk` | 作战台 | `?view=triage\|all\|had\|goals\|pool\|pool4` |
| `/fixtures/$id` | 单场深研 | `?tab=summary\|odds\|matrix\|evidence\|notes` |
| `/portfolio` | 票据与账本 | `?tab=lifecycle\|history\|ledger\|attribution&mode=paper\|live` |
| `/lab` | 量化实验室 | `?tab=lifecycle\|calibration\|review` |
| `/ops` | 语料与哨兵 | `?tab=sentinel\|anchors\|adjudication` |
| `/glossary` | 术语词典 | `?q=<term>` |

全部 15 条旧路由（`/` 之外的 `/today`、`/fixtures`、`/markets`、`/markets/had`、`/markets/goals`、`/markets/pool`、`/markets/pool4`、`/bets`、`/paper-account`、`/bankroll`、`/history`、`/validation`、`/accuracy`、`/review`、`/settings`）均保留无损重定向，不丢失本地选注篮草稿或账本视角。
