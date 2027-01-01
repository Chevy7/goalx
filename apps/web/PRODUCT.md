# Product

<!-- impeccable:product-schema 1 -->

> GoalX Workstation v3 产品定位、边界与 `4+1` 路由规格（Ticket 09 · `UX-1 / UX-2 / UX-4`；Wave 2–6 逐票补齐 `/ops` 哨兵接口、统一计税组选注坞、`/desk` 定价核主表与 `/fixtures/$id` 五联深研室）。

## Platform

web

## Users

面向单个本地操作者的中国体育彩票（竞彩/传统足彩）量化分析与记录工作台用户。偏好高密度、键盘可达、时间口径诚实、可追溯拒绝原因与零噪声的决策终端。

## Product Purpose

单机本地优先的赛事数据采集、概率建模、市场隐含定价、纸面验证与人工实盘回录工作站。核心工作链路：

`Ingest → Identity → Price/Model → Decide (EV_lower & Eligibility) → Paper Lock / Manual Live Record → Settle → Review`

## Positioning

面向单个本地操作者、零自动出票的中国体育彩票量化定价与物理隔离双账本（`paper` / `live`）工作站；严格执行 `SaleStop`（22:00 CST）停售门禁、严格时点（PIT）截断、保守下界 `EV_lower > 0` 准入门控，以及可追溯的显式未知与拒绝原因。

## Operating Context

通过同源 `/api` 运行在单进程 `Granian --workers 1`（内嵌 `APScheduler 3.11`）之上，挂载五域存储（`workstation.sqlite` 与 `reference.sqlite` RPO=0、`catalog.sqlite`、`lake/`、`runtime/`）；按北京时间（`Asia/Shanghai`, `+08:00`）覆盖每日筛选分诊、五联单场深研、离散 `¥2 × 倍数` 计税组选注篮锁单或赛后人工实盘回录、结算与四步税后归因复盘。

## Hard Product Boundaries

- **无自动真实下单**：不连接真实出票渠道，不托管出票凭据；真金票据仅支持赛前建建议与赛后人工回录。
- **纸面与真金物理隔离**：`paper` 与 `live` 账本及资金池严格分离；顶栏提供全局视角切换，默认纸面优先。
- **竞彩物理约束**：离散 `¥2 × 倍数` 偶数元整数域、单注 `¥2` 基础票面舍入后再乘倍数、分玩法串关上限（`crs ≤ 4`、`ttg/hafu ≤ 6`、`had/hhad ≤ 8`）、单票赔付封顶（20万 / 50万 / 100万）及 `SaleStop`（22:00 CST）截止门禁。
- **诚实未知与零前视**：证据缺失、源过期、无情报或未确认身份均显式展示原因，严禁静默降级为空结果或硬编码假指标。
- **本地同源架构**：Web 通过同源 `/api` 访问单进程 `Granian --workers 1`（内嵌 `APScheduler 3.11`），生产态零 `VITE_API_BASE_URL`。

## Workstation v3 Shell (`4+1` Topology)

- **左侧可折叠导航轨**：5 个一级工作区（`作战台 /desk`、`单场深研 /fixtures/$id`、`票据与账本 /portfolio`、`量化实验室 /lab`、`语料与哨兵 /ops`）+ 次级入口 `词典 /glossary`。窄屏（`<lg`）自动退化为底部导航栏。
- **顶栏全局态势条**：页面标题 + 可折叠 `CaliberPill` 口径胶囊、哨兵健康灯、`SaleStop`（22:00 CST）倒计时胶囊、同步心跳读数（`r` 键立即重拍）与 `30s` 自动轮询开关、真实在售彩池期次胶囊（无在售期次自动隐藏）、`⌘K` 命令面板、全局账本视角切换、上下文坞开关与主题切换。PIT 回放态挂载全宽琥珀色警示横幅与一键退出按钮。
- **右侧双模上下文坞**（`xl:` 宽屏常驻，`b` 键显隐）：`速览`（`FixtureInspectorDock`，鼠标单击行与 `j/k` 同步五时钟、Top-5 尖锐书、公允锚与快捷选注；非空选注篮配票时不强行抢焦）与唯一持久化 `选注篮`（`UnifiedSlipDock`，自动聚合真金同计税组在途派彩敞口、非单固 `2串1` 低摩擦伴侣腿推荐、直开手机照单卡与打票口令复制；回放态硬锁建注）。
- **主工作面**：桌面扩展至流体 `max-w-[1680px]`，配微冷矿石板岩三阶表面（`--surface-0 / --surface-1 / --surface-2`）。

## Canonical Routes & 15 Lossless Legacy Redirects

权威清单一律以 [`src/config/route-manifest.json`](src/config/route-manifest.json)（22 条路由，100% 懒加载 + 100% `validateSearch`）为准：

| 规范路由 | 工作区 | 子切面（URL 参数） |
| --- | --- | --- |
| `/desk` | 作战台 | `?view=tape\|triage\|pool&venue=all\|sporttery\|single\|pool_listed\|polymarket\|dual&tier=all\|tier1\|corpus15&leagues=...&marketGroup=had_hhad\|goals&window=6h\|24h\|72h\|day&hideClosed&onlyEdge&sort&poolGame&asOf` |
| `/fixtures/$id` | 单场深研 | `?tab=summary\|odds\|matrix\|evidence\|notes&asOf=<ISO>`（支持键盘 `1..5` 秒切） |
| `/portfolio` | 票据与账本 | `?tab=lifecycle\|history\|ledger\|attribution&mode=paper\|live` |
| `/lab` | 量化实验室 | `?tab=lifecycle\|calibration\|review` |
| `/ops` | 语料与哨兵 | `?tab=sentinel\|anchors\|adjudication` |
| `/glossary` | 术语词典 | `?q=<term>` |

全部 15 条旧路由（`/` 之外的 `/today`、`/fixtures`、`/markets`、`/markets/had`、`/markets/goals`、`/markets/pool`、`/markets/pool4`、`/bets`、`/paper-account`、`/bankroll`、`/history`、`/validation`、`/accuracy`、`/review`、`/settings`）均保留无损重定向（`all/had/goals/polymarket` 归一化至 `view=tape` 配对应 `venue`/`marketGroup`，`pool4` 映射至 `view=pool&poolGame=goals4`），不丢失本地选注篮草稿或账本视角。

## Cross-Venue Fixture Universe & Read-Only Polymarket Boundary (`M-1 ~ M-4`)

- **受控高信噪比母体**：`Fixture` 主盘面解耦竞彩 `MatchCode` 硬耦合，统一覆盖 `CorpusScope 15 ∪ 国彩在售（竞彩 + 传统足彩）∪ Polymarket 已确认关联赛事`；六桶归因与正式前瞻验证分母严格限定于国彩正式母体。
- **Polymarket 严格只读**：零密钥、零钱包、零签名、零写请求，不混入国彩 `Bet` / `Bankroll` / `计税组`；提供 `90m_3way` 三向合成 Overround、`Yes/No` 等价省点、尖锐领先滞后 `lag_seconds`、多市场 `--venue-pm` 时序叠加与需显式汇率的只读跨场域对冲/锁利试算器。
- **异方差 `σ_p` 与防假阳性防火墙**：定价核不确定度按赛事流动性层级（`Tier 1 ×1.00 / Corpus 15 ×1.25 / 非核心 ×1.50`）缩放；非核心无尖锐锚强制 `non_core_missing_sharp_anchor`（`仅观察` 中性色防火墙）。

## Four Trading Discipline Loops (v4)

- **作战台 `/desk` 空仓双态与高滚存战役横幅**：区分「工程阻断零单（琥珀提示 + 一键跳 `/ops`）」与「精算有效空仓（绿色显示已定价场数、最高 `EV_lower` 与距出手门槛最近差值）」；当 14 场在售期次 `rollover_in ≥ ¥1,500 万`（或派奖期）时展示高亮横幅一键切入彩池优化器；临 `SaleStop` 快车道新刷出 `admitted=True` 候选时发送冷却去重的 macOS 原生桌面通知。
- **百场虚拟滚动与 `6` 场半全场 (`98`)**：`/desk` 盘面与 `/portfolio` 历史/注单长列表启用 `@tanstack/react-virtual` 虚拟滚动（保持 `j / k / Enter` 键盘流且配票时不抢夺选注坞页签）；彩池构票新增 `六场半全场 (98)` 入口。
- **打票红线口令与滑点损耗卡**：`UnifiedSlipDock` 线下打票口令与照单卡默认携带精确拒打红线（`低于 @X.XX 停打`）；`/portfolio` 基于 `bet_execution_receipts` 展示实打笔数、平均赔率/EV 滑点与跌破红线纪律弃单次数。
- **量化实验室 `/lab` 四维体检面**：默认主视图切换至现役 `PricingKernel (canonical)` 四维体检面（五玩法折外可靠性校准与 ECE、`EV_lower` 保守区间覆盖率、相对尖锐收盘 CLV 分布、校准工件版本与到期倒计时）。

## Evidence on Hand

- 已落盘权威契约与源码构件：[`src/config/route-manifest.json`](src/config/route-manifest.json)、[`../../contracts/openapi/v1.json`](../../contracts/openapi/v1.json)、[`src/styles/design-tokens/tokens-base.css`](src/styles/design-tokens/tokens-base.css)。
- 不存在外部客户证言、真实出票渠道集成或未经验证的盈利承诺，后续工作严禁虚构。

## Product Principles

- **时间与证据诚实**：严守严格时点（PIT）与 `SaleStop`（22:00 CST）口径，缺失、过期或未确认状态显式呈现，零静默兜底。
- **保守边际与物理约束**：仅放行通过 `EV_lower > 0` 与可投资格检查的方案，始终遵守 `¥2` 偶数元注额、分玩法串关上限与赔付封顶。
- **纸面优先与双账隔离**：默认以纸面验证先行，`paper` 与 `live` 账本及资金池物理隔离、人工实盘回录可追溯。
- **高密度键盘可达**：以决策效率为先，提供 `⌘K` 命令面板、`j/k` 列表速览与低噪声三阶表面排版。

## Accessibility & Inclusion

- 覆盖桌面（`1440×900`）与移动（`390×844`）× 浅色/暗色四象限 `axe` 零严重违例门禁。
- 禁止仅依赖颜色表达状态或盈亏（国内红盈绿亏须搭配显式 `+/-` 正负号、文字标签或图标）。
- 所有交互控件具备清晰可见的键盘焦点环，赔率、概率、金额、注数、哈希与时间戳强制启用 `tabular-nums`。
