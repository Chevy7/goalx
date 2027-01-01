# 数据源与数据流

> 从"外部世界"到"页面上的数字"的完整路径：源 → 采集器 → 表 → 调度 → 消费端。
> 表结构与领域模型见 [db-and-domains.md](./db-and-domains.md)；术语见根 [CONTEXT.md](../CONTEXT.md)。
> 调度时刻表 = `schedules.py` 组合任务（13 项，10 启用 / 3 停排）+ `datasets.py` 注册表任务（36 项，23 启用 / 13 停排或已并入早间 DAG），共 **49 项任务 / 33 项默认启用 / 16 项停排或退役**（Asia/Shanghai，详见 [RUNBOOK](RUNBOOK.md) §2）。

## 总图

```mermaid
flowchart LR
    subgraph 外部源
        SP[体彩官方 竞彩/赛果/彩池]
        SRCT[源T 语料链\n书商赔率轨迹/赛果/xG/阵容/深度\nraw→silver→gold]
        PP[PropLine Pinnacle\n1X2/AH/OU 独立哨兵]
        PM[Polymarket / FotMob / Open-Meteo\n只读公开辅助源]
        FD[football-data / TM 教练]
        IN[情报源 伤停/内部推导]
        GLM[GLM 智谱]
    end

    subgraph 采集与物化["采集与物化（data.ingest / tasks 子包）"]
        C1[jingcai 快照解析\n10/19 + 12:30/16:30/21:00]
        C2[srct 夜班/当期班/临停售快车道\n08:05 六段顺序物化 DAG]
        C3[propline 1X2+AH+OU\n900/日免费预算护栏]
        C4[polymarket 只读 HTTP/WS\nfotmob / weather 无锁分片]
        C5[fdhist / 彩池 / 赛果 uniform]
        C6[情报采集]
        DC[DC 模型 / PricingKernel]
    end

    subgraph Storage["五域三库 v2 + ~/goalx-data 语料树"]
        T1[workstation.sqlite RPO=0\n整数分 *_cents 账本 + 内容寻址 BetLeg]
        T2[reference.sqlite RPO=0\n含 venues 球场主表]
        T3[catalog.sqlite 可重建\n含 player_impact，僵尸表已清退]
        T4[lake/ DuckDB+Polars Parquet\n历史日分区 Compaction + 月度铜层分片]
        T5[runtime/ 心跳、serve.lock 与限流避让]
    end

    subgraph 消费端
        API[FastAPI /api/v1]
        UI[React Workstation v4]
        AG[AG-UI 追问]
        EV[评测/影子回放/三轴哨兵]
    end

    SP --> C1 & C5
    SRCT --> C2
    PP --> C3
    PM --> C4
    FD --> C5
    IN --> C6
    C1 & C2 & C3 & C4 & C5 & C6 --> T1 & T2 & T3 & T4
    T1 & T2 & T3 & T4 --> DC
    T1 & T2 & T3 & T4 & T5 --> API --> UI
    T3 & T4 --> AG --> GLM
    T1 & T2 & T3 & T4 --> EV
```

## 逐源与注册表状态矩阵（现役 / 停排 / 退役）

### 外部数据源明细

| # | 源 | 接口/页面 | 采集器 | 落点 | 调度状态 | 失败语义 |
| --- | --- | --- | --- | --- | --- | --- |
| 1 | sporttery 官方 | 竞彩在售 JSON（五玩法）+ calculator | `data/ingest/sporttery.py` | `fixtures`/`odds_snapshots`/`sale_statuses` + `quote_observations` | **现役**（`10:00/19:00` + `12:30/16:30/21:00` + `*/5` 密集锚） | 解析失败抛错，保留原文引用 |
| 2 | 官方 uniform 族 | 赛果/开奖 | `data/ingest/results.py` | `draw_results`(+revisions) / `draw_sync_runs` | **现役**（`*/30 0-5,18-23` + `08:00` 早扫 + `08:30` 日终审计） | `pending_manual` 人工清单 |
| 3 | **源T 六端点**（语料主链） | 轨迹/赛果/xG/阵容/深度页 | `data/ingest/srct_*` + CorpusStore | `lake/` `raw/` + `bronze/`（流式自愈）→ `silver/`（`first_materialized_at` + 独立 `endogenous_match_features`）→ `gold/` + `catalog.srct_player_impact` | **现役**（`01:00` 夜班含亚太五赛事 `120d` 赛后 `match_stats + match_analysis` 补采、`*/15` 当期班、`5,10,20,25,35,40,50,55 * * * *` 非整刻错峰三市场快车道、`08:05` 六段 DAG、`13:15` 午间对账、`Mon 08:05` tenure） | `PriorityTokenBucket` `30/min` 硬顶与 `NightBudget` 护栏；让位记 `deferred` |
| 4 | 体彩官方（传统足彩） | 期次页 | `data/ingest/zucai.py` | `pool_periods`/`pool_matches`/`pool_sync_runs` | **现役**（`10:20/16:20/22:20`，含 `90`/`pick9`/`94`/`98` 及自动 `rollover_in` 滚存结转与 `SalesVolumePrior`） | 502/单游戏异常局部黄灯不中断其余玩法 |
| 5 | **PropLine Pinnacle** | `h2h` + `spreads` + `totals`（`1X2/AH/OU`） | `data/ingest/propline.py` | `quote_observations` + 三轴哨兵报告 | **现役**（`:02/:32` 抓拍 + 周一 `08:50` 三轴周报） | `900/日` 预算护栏与 `X-Daily-Remaining <= 20` 停步；源T 缺失或盘中陈旧超龄断流时经归档原文 SHA-256 重验切换 `DiagnosticMarketReference` 灰阶参考（主估值保持 `Unpriced`） |
| 6 | Polymarket 公开盘口 | Gamma/CLOB 只读 GET & WS | `data/ingest/polymarket.py` | `lake/` `polymarket_markets`/`orderbooks`/`trades` 分片（纯回放/VWAP 在 `evaluation/polymarket_replay.py`） | **现役**（`*/15` 无锁写分片） | 语义锁隔离非 `90m_3way`；零私钥零写请求 |
| 7 | FotMob | 预测首发/伤停/xG | `data/ingest/fotmob.py` | `lake/` 分片（无锁内存视图桥读取） | **现役**（`11:25/17:25/21:25`） | 单场失败跳过并计数 |
| 8 | Open-Meteo | 赛前球场气象 | `data/ingest/weather.py` | `lake/` 分片（无锁内存视图桥读取） | **现役**（`11:20/17:20/21:20`） | 单场失败跳过并计数 |
| 9 | football-data.co.uk | CSV（五大+N1） | `data/ingest/fdhist.py` | `hist_matches` | **现役**（周一 `06:10` `weekly-refresh`） | 单文件失败跳过并计数 |
| 10 | Transfermarkt 教练 | 教练任期页 | `data/ingest/tm_coach.py` | `catalog` 教练表 | **现役**（周一 `03:20`） | 失败留账不阻塞主链 |
| 11 | 情报源 | 内部推导 + 伤停页 | `llm/collect.py` 等 | `intel_observations` | **现役**（`10:40/22:40`） | 单源故障不阻塞其余源 |
| 12 | GLM（智谱） | OpenAI 兼容端面 | `llm/client.py` + ask/report | `forecasts`(llm/fused) + `cost_ledger` | **现役**（按需追问；`weekly-agent` 停排） | 熔断三级 60/80/95% |
| 13 | 人工录入 | UI/API（开奖/真金/复核/裁决） | API 端点 | `draw_results`/`bankroll_events`/`jc_identity_adjudications` | **现役** | 服务器校验唯一权威 |
| 14 | 卫报 open platform | 新闻 JSON | `data/ingest/guardian.py` | 语料树（football 段） | **停排**（`guardian-sync` `resume=False`） | 按需手工触发 |
| 15 | Understat | xG 页 | `data/ingest/understat.py` | `understat_matches` | **停排**（`understat-sync` `resume=False`） | 按需手工触发 |
| 16 | Clubelo | Elo 页 | `data/ingest/clubelo.py` | `elo_ratings` | **停排**（`clubelo-sync` `resume=False`，上游不可达） | 接口恢复后重开 |
| 17 | The Odds API | 旧欧赔聚合 | — | 历史行 `odds_api:%` 只读 | **退役**（`eu-odds-closing` `resume=False`） | 任务不服务 |
| 18 | 源B 欧指 | 旧欧指变化 | — | 历史语料留档 | **退役**（`srcb-collect` `resume=False`） | 任务不服务 |

### 注册表其余内部作业状态（`datasets.py` `DATASETS`，共 36 项：23 现役 / 13 停排）

- **现役（23）**：`pool-snapshot`、`srct-night`、`official-reconcile`、`tm-coach-sync`、`odds-anchor-dense`（含 `19:30–22:05` `*/2` 黄金窗菜单采样与 `360s` 确认门禁）、`track2-snapshots`、`intel-collect`、`srct-shift`、`srct-pre-salestop-fastlane`（`5,10,20,25,35,40,50,55 * * * *` 非整刻错峰；新准入候选发冷却去重 macOS 通知）、`identity-reconcile`（`13:15` 午拍）、`srct-tenure-sync`、`jc-silver-rebuild`、`anchor-sentinel-capture`、`anchor-sentinel-weekly`、`h8-drift-weekly`、`lottery-ann-weekly`、`quarterly-sweep`、`monthly-read`、`core-backup`（`23:45` 增量热备观测原件与校准工件 + 同盘预警）、`polymarket-shadow`、`fotmob-sync`（按日赛程英文名+开球 `±10m` 自动绑定）、`weather-sync` 等。
- **已并入 `08:05` `morning-materialize` DAG（单独 Cron 停排，5）**：`srct-remat`（`5 8 * * *`）、`srct-deep-silver`（`5 8 * * *`）、`player-impact-remat`（`5 8 * * *`）、`gold-rebuild`（`5 8 * * *`）、`identity-observe`（`50 8 * * *`），统一由 `morning-materialize` 按逐段独立 `spawn` worker 顺序编排并与 `身份日账` `REQUIRED_RUNS` 计划拍对齐；午间 `13:15` `identity-reconcile` 通过 `catchup_after=('morning-materialize', 'srct-remat', 'srct-deep-silver')` 保证睡眠唤醒拓扑顺序。
- **停排或退役（8）**：`shadow-retrain`（旧 DC 重训已停排，全面切换至 `PricingKernel (track='canonical')` 定拍快照与完场自动计分）、`guardian-sync`、`understat-sync`、`clubelo-sync`、`srcb-collect`、`eu-odds-closing`、`scout-line`、`weekly-agent`。
- 组合任务另有 3 项默认停排：`auto-paper-day`、`auto-paper-evening`、`stack-watchdog`（已由外置三联看门狗替代）。

## 临场数据、双时态水位与决策时点

单进程内嵌 `APScheduler 3.11`，时区 `Asia/Shanghai`。由 `schedules.build_jobs()` 装配，默认启用项见 `schedules.select_jobs()`。

- **双时态银层防穿越**：银层赔率变价事件与深度比赛统计新增不可回退的 `first_materialized_at`（UTC ISO-8601）；增量重写保留旧记录首次物化时刻，支持 `observed_at <= T AND first_materialized_at <= T` 双时态过滤；历史缺失分区显式映射为 `None`，不伪造倒填。
- **铜层按月分片与流式自愈**：高频辅助源（`polymarket`、`fotmob`、`weather`）及 `jc`/`srct` 新写入默认按抓取 UTC 月份 `YYYY-MM` 滚动分片（存量单文件保持只读零改动）；读取器与零网络流式自愈器（`heal_corrupt_bronze`）透明串联「存量单文件 → 按月排序分片序列」，损坏时仅按分片隔离至 `quarantine/` 并从本地 `raw/` 补齐缺行。同进程构建全程保持 `attach_sqlite=False` 单 `libsqlite3` 隔离。
- **无锁并发读写与 `Polars` 银层 Compaction**：`polymarket-shadow`、`fotmob-sync`、`weather-sync` 追加分片后不再无锁重建磁盘持久化分析库；读写统一经由 `corpus_duckdb` 无锁内存 Parquet 视图桥；已完结历史日分区由 `Polars` 原子合并为单一排序 Zstd `compact.parquet`（不触碰当日活跃分区或 `raw/bronze` 原件）。
- **跨进程限流网关与本地 FTS5 检索**：外部请求限流由 `pyrate-limiter` 单调时钟网关统一封装（Ruff `TID251` 封禁 `limits`），CLI 在检测到活跃 `serve.lock` 时自动将源T 令牌桶折半至 `15/min`；单场问答 `POST /api/v1/fixtures/{id}/ask` 已收敛为原生 `openai` 异步 SSE 流式响应，本地教训与新闻检索切换至 SQLite `FTS5` BM25（安全短语转义）。
- **亚太早场 `120d` 赛后补采与独立内生特征视图**：欧洲 15 项 `CorpusScope`、`LEAGUE_TO_FD` 11 联赛对账门与 `bronze/srct/day_page` 保持零变动；夜班 `srct-night`（`--apac-lookback-days 120`）对亚太早场五赛事（日职联、日职乙、韩K联、澳超、亚冠精英）滚动 `120` 天近窗及日常新完场仅经 `30/min` `PriorityTokenBucket` 与 `NightBudget` 补采 `match_stats + match_analysis` 原件落入 `raw/`（`0` 次历史赔率页请求），激活次晨 `90d` 球员冲击基线，并独立物化 `endogenous_match_features` 银层视图（不改动 `gold_features_v5` Schema）。

| 读面 | 使用条件 | 缺失处理 |
| --- | --- | --- |
| 体彩菜单 | 同一次完整回应、同一场次和开球版本，收到和发布均不晚于决策。核对编号、双方、玩法开关、价格、串关公式及有效停售 | 同一时刻冲突、撤下、缺玩法或过期均停用。保留原文引用 |
| 源 T 决策页 | 每个比赛版本、截止时刻、市场分别调度；临 `SaleStop` `60m` 内由非整刻错峰（`5,10,20,25,35,40,50,55 * * * *`）`srct-pre-salestop-fastlane` 对 `1x2/ah/ou` 三市场任一缺失或陈旧 `≥ 4m` 的场次以 `PRIORITY_LIVE`（全局 `30/min`）加速 | 30 分钟以外的收件失效。新页撤盘不沿用旧价。同书跨通道不增加书商数 |
| PropLine 三轴哨兵 | 双方独立名称、方向和开球一致，人工签认有效，`1X2/AH/OU` 同拍同版本，归档原文 SHA-256 与签认签名核验通过，整场和内容组均未被隔离 | 源 T 缺失或盘中陈旧超龄断流时主定价核 Fail-Closed 保持 `Unpriced`，仅作 `DiagnosticMarketReference` 灰阶只读参考（`outage_alert=True`） |
| 固定锚 | `jc_official`（`12:30/16:30/21:00`）与 `eu_consensus` 各存原始证据；基准冻结 `12:33/16:33/21:03` 落盘 | 单侧缺失只报该侧缺口；重试不将晚到页配入早拍 |

## 消费端

- **API/UI**（`contracts/openapi/v1.json` 契约先行）：作战台 `/desk`、单场深研 `/fixtures/$id`、票据与账本 `/portfolio`、语料与哨兵 `/ops`、量化实验室 `/lab`（含只读 Polymarket 影子面板与 `DiagnosticMarketReference` 灰阶参考）。
- **原生 SSE 追问**（`POST /api/v1/fixtures/{id}/ask`）：prompt 只注入该场 `intel_observations`，经原生 `openai` 异步客户端流式推送 `delta` 与 `done` 事件；无情报不调模型（零成本）；usage 记 `cost_ledger(ask)`（整数分 `*_cents` 账本）。
- **评测协议**（`/validation/m3-protocol`）：三轨前瞻评分 + 配对 RPS/DM + Tier A/B 冻结阈值状态行——LLM/Fused 永远参考列，真钱资格只读 ML 轨（口径已冻结）。

## 不变量（跨表）

- append-only 触发器：`odds_snapshots`、`intel_observations` 禁 UPDATE/DELETE。
- 内容寻址凭证：`BetLeg` 与 `bet_price_timeline` 固化 `(observation_sha256, quote_source, quote_observed_at)`，使 `catalog.sqlite` 全量重建后历史锁单审计链仍零断链。
- 只读从库 `ATTACH`：写 `workstation.sqlite` 时默认以 `file:...?mode=ro` 挂载 `reference.sqlite` 与 `catalog.sqlite`。
- 开奖/结算更正必须走 revision 留痕（`draw_result_revisions` / `settlement_revisions`）。
- 表 SQL 只出现在归属包（ADR-0008，`tach check` + `test_sql_ownership` 执法）。
- 语料树发布 = 台账先行（`BEGIN IMMEDIATE`），官方字节零触碰。
