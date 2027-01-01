# goalx 架构总览

一句话：个人大陆足彩分析与记录系统——外部数据采集 → 概率建模 → 资格/价值判定 → 纸面投注与结算复盘，FastAPI backend + React web，单机本地运行、人工下单。

本文是结构性导览。分工：**意图与边界**看 spec 各收官板（[docs/plans/](plans/)），**术语**看 [CONTEXT.md](../CONTEXT.md)，**不可逆决策及其理由**看 [ADR](adr/)，**运维手册**看 [RUNBOOK](RUNBOOK.md)，**产品使用手册**看 [USER-GUIDE](USER-GUIDE.md)。本文只回答"系统长什么样、东西在哪、为什么这样分"。

## 系统边界（spec §1 的工程投影）

- 个人、本地 Mac 运行；不做自动下单、多用户或 SaaS。纯分析 + 人工下单 + 真实票据回录。
- 先纸面验证再谈真金：整赛季、CLV ≥200 注且 beat ≥60%、skill ≥0、复核无系统性错误之前，不放行真钱推荐。
- 外部数据预算 ≤\$50/月；**五域三库 `v2` 存储架构（`PRAGMA user_version = 2`）**（`workstation.sqlite` RPO=0 含整数分 `*_cents` 账本与全五种固定赔率玩法内容寻址 `BetLeg`/`bet_price_timeline` 报价凭证、默认 `?mode=ro` 从库 `ATTACH` 与 `v2` `/readyz` 门禁，`reference.sqlite` RPO=0 含 `venues` 球场主表，`catalog.sqlite` 可重建并已清退僵尸表，`lake/` 单进程单 `libsqlite3` 构建隔离 + 无锁 DuckDB 视图桥 + `Polars` 历史日分区银层原子 Compaction + 银层双时态 `first_materialized_at` + 独立 `endogenous_match_features` 内生特征视图 + 支持 `srct`/`jc` 及辅助源多月分片按分片隔离流式自愈的铜层，`runtime/` 调度器心跳、`serve.lock` 与跨进程限流避让）。
- 单进程 `Granian --workers 1` + 内嵌 `APScheduler 3.11`（macOS `LaunchAgent` `org.goalx.workstation`）；多进程旧编排栈已彻底退役，由**外置三联心跳看门狗**（`LaunchAgent` `org.goalx.watchdog`，同时校验进程签名 + `/readyz` + `<corpus_root>/runtime/scheduler_heartbeat.json` 双面 `heartbeat_at`，输出 `WatchdogVerdict`: `healthy` / `dead` / `unresponsive_hang` / `foreign_or_held`，假死仅告警绝不盲拉双栈）守护。

## 数据流

```mermaid
flowchart LR
    subgraph 外部源
        A[体彩官方网关\n竞彩全玩法快照+赛果+彩池]
        T[源T 语料链\n书商赔率轨迹/xG/赛果/深度\nraw→silver→gold]
        P[PropLine Pinnacle\n1X2/AH/OU 独立哨兵]
        M[Polymarket/FotMob/气象\n只读公开辅助源]
        D[官方开奖比分]
    end
    subgraph data 域
        E[ingest 采集\nsporttery/srct/propline/polymarket/fotmob/weather]
        F[观测证据\nquote_observations\n+ 按月分片铜层原件]
    end
    G[(五域三库 v2\nworkstation + reference RPO=0\ncatalog 可重建 + lake/ Parquet)]
    subgraph modelling 域
        H[DC 分池训练\ndc_model + team_align]
        I[10×10 比分矩阵\nIPF 半全场闭合 + 解耦过离散]
        J[Forecast / PricingKernel\nALR 单纯形滤波]
    end
    subgraph evaluation 域
        K[资格判定 had-quote\n新鲜度/两源时差/校准工件]
        L[walk-forward 回测 / 影子回放\npolymarket_replay]
        M2[前瞻验证 / CLV\n源T 收盘锚 + 三轴哨兵]
    end
    subgraph betting 域
        N[Bet paper|live\n内容寻址凭证 + 共模 rho_stress]
        O[Settlement\n开奖结算/更正冲正]
        P2[Bankroll / Cost 台账]
    end
    subgraph 交付层
        Q[FastAPI api/\nPricingKernel 实时装配]
        R[Web Workstation v4\n4+1 路由]
        S[APScheduler 3.11 内嵌调度\n08:05 六段 DAG + 拓扑补跑]
    end
    A & T & P & M & D --> E --> F --> G
    G --> H --> I --> J
    J --> K --> N
    G --> L & M2
    D --> O
    N --> O --> P2
    G --> Q --> R
    S -.驱动.-> E & J & O
```

关键语义（各处详细规则见 spec §5-§7 与 ADR-0001/0002）：

- **开奖是唯一事实源**；赔率与预测都是 append-only 时点快照。时间区分 `source_updated_at` / `observed_at` / `first_materialized_at` / 入库时间，未知可空、不倒填。
- **paper 与 live 是同一个 Bet 实体**（mode 字段），只有已购 live 产生真钱流水；新锁定的 `BetLeg` 与 `bet_price_timeline` 同步固化内容寻址凭证（`observation_sha256`、`quote_source`、`quote_observed_at`），不依赖可重建 `catalog` 自增行号。
- **正式候选门槛**：同义市场、同公司完整三向、可信匹配、新鲜度与两源时差达标（默认各 5 分钟）；不合格只观察不推荐，拒绝原因要可见。

## 领域包（ADR-0008：表 SQL 归属其领域包，跨包访问走包内函数）

| 包 | 职责 | 要点 |
| --- | --- | --- |
| `data/` | 采集与证据 | `ingest/`（sporttery 竞彩、srct 语料链含亚太五赛事 `120d` 赛后 `match_stats + match_analysis` 原件补采、propline 三市场哨兵与陈旧断流原文重验灰阶参考、polymarket 只读 HTTP/WS 分片落盘、fotmob/weather/results/zucai）；`corpus_duckdb` 无锁内存 Parquet 视图桥；`endogenous_features`（独立 `endogenous_match_features` 银层视图）；`quote_evidence`；`today`；`mapping`（ADR-0012） |
| `modelling/` | 概率基座 | `pricing_kernel` 多市场联合定价核（含双维非对称半场拆分 `alpha_ht_home/away`）、`dc_model`、`team_align`、`score_matrix` 10×10（ADR-0006，含 `hafu()` IPF 边际闭合与双分量过离散核）、`forecast` |
| `evaluation/` | 验证与回放 | `live_pricing`、`corpus_pricing_confirmation`、`polymarket_replay`（L2 VWAP 滑点模拟、领先-滞后影子回放与三向合成纯计算）、`polymarket_markout`（Maker/Taker Markout 回放）、`anchor_sentinel`（`1X2/AH/OU` 三轴哨兵）、`backtest`（ADR-0007）、`clv`、`forward_validation` |
| `betting/` | 生命周期 | `store`/`bets`（全五玩法 + `auto-v2`/`live` 内容寻址凭证 + 只读从库 `ATTACH`）、`account`、`probes`、`parlay_optimizer`（在线三大串关接口自动注入共模相关性分层 `rho_stress`）、`tax_cliff` |
| `tasks/` | 共享任务子包 | 按域拆分：`__init__.py`（全量重导出兼容门面）、`_shared.py`（连接/锚/子进程隔离/发布账/monkeypatch 解析）、`ingest.py`（外部采集同步）、`materialize.py`（银金层/球员冲击与 `08:05` 六段早间物化 DAG）、`identity.py`（身份对账/日账/隔离复算）、`evaluation.py`（定量评估/基准冻结/周月治理）、`ops.py`（`core_backup`） |
| 根级共享 | — | `models.py`、`migrations.py`、`storage_layout.py`（五域路由）、`storage_schemas.py`（五域 STRICT Schema `v2`，`PRAGMA user_version = 2`，`130` 项生成表块，整数分 `*_cents` 真金账本与 `reference.venues`）、`storage_backup.py`（RPO=0 增量观测原件与校准工件热备 + 同盘风险预警 + GFS 保留）、`rate_limit.py`（`pyrate-limiter` 单调时钟限流网关 + `serve.lock` CLI 折半避让）、`datasets.py`（36 项 `DatasetSpec`，23 启用）、`watchdog.py`（外置三联探活）、`markets.py`、`odds_math.py`、`settlement.py`、`morning_check.py` |
| 交付层 | — | `api/`（平铺拆解 `fixtures`/`bets` 子模块，契约优先）、`cli/`（13 文件平铺子包，含 `pricing-confirm` / `calibration-refresh` / `backup-core` / `watchdog`）、`flows.py`、`schedules.py`（内嵌 `APScheduler 3.11`，49 项任务 / 33 启用 / 16 停排或退役 + `catchup_after` Kahn 拓扑补跑）、`main.py`/`server.py` |

Web（`apps/web/`）：Workstation v4 **4+1 路由**——作战台 `/desk`、单场深研 `/fixtures/$id`、票据与账本 `/portfolio`、语料与哨兵 `/ops`、量化实验室 `/lab`（含只读 Polymarket 影子面板）；`<xl` 屏幕提供悬浮 `UnifiedSlipDock` 抽屉。契约驱动：`contracts/openapi/v1.json` 单一事实源 → `openapi-typescript`（via `@typescript/typescript6` 兼容加载器）生成 TS 类型，CI 校验零漂移。

## 运行形态

- **开发**：`task server`（`Granian --workers 1`）+ `task dev`（Vite `/api` 同源代理）。
- **连续运行（Mac mini）**：macOS `LaunchAgent` `org.goalx.workstation` 托管单进程 `Granian --workers 1` + 内嵌 `APScheduler 3.11`，配对 `org.goalx.watchdog` 外置三联看门狗周期校验 `/readyz` 与 `runtime/scheduler_heartbeat.json`；核心调度含 `01:00` `srct-night`（含亚太 `120d` 赛后两页原件补采）、`19:30–22:05` 黄金窗 `*/2` 官方菜单探针（`360s` 确认门禁）、`21:00/21:03` 晚间黄金锚配对（冻结 `PricingKernel` `track='canonical'` 规范估值快照；旧 DC `shadow-retrain` 已停排）、非整刻错峰（`5,10,20,25,35,40,50,55 * * * *`）临 `SaleStop` `60m` 三市场快车道（`srct-pre-salestop-fastlane`，新刷出 `admitted=True` 触发冷却去重 macOS 通知）、`08:05` `morning-materialize` 六段逐段独立 `spawn` worker DAG（与 `身份日账` `5 8 * * *` `REQUIRED_RUNS` 对齐）、`13:15` 午间 `identity-reconcile`（`catchup_after` 依赖 `morning-materialize`）、`srct-shift`、`polymarket-shadow`、`fotmob-sync`（按日赛程确定性自动绑定）、`weather-sync` 与 `23:45` `core-backup`（含观测原件与校准工件增量热备及同盘风险预警）。

## 决策索引

| ADR | 一句话 |
| --- | --- |
| [0001](adr/0001-draw-result-single-source-of-truth.md) | 开奖为唯一事实源；赔率/预测 append-only 时点快照 |
| [0002](adr/0002-unified-bet-entity.md) | 纸面与真金统一为单一 Bet 实体（mode: paper \| live） |
| [0003](adr/0003-sqlite-single-node-storage.md) | SQLite 单机存储（WAL） |
| [0004](adr/0004-openai-agents-for-llm-orchestration.md) | LLM 编排用 OpenAI Agents SDK |
| [0005](adr/0005-prefect-task-orchestration.md) | （历史决策，已由单进程内嵌 APScheduler 3.11 替代）任务编排统一入口 |
| [0006](adr/0006-score-matrix-canonical-probability.md) | 比分矩阵 10×10 为规范概率表示 |
| [0007](adr/0007-euro-close-proxy-backtest-baseline.md) | 回测以有质量标记的欧赔为基准，合成价仅用于模型实验 |
| [0008](adr/0008-domain-packages-own-their-tables.md) | 领域包拥有其表 SQL；跨包访问走包内函数 |
| [0009](adr/0009-llm-track-three-way-and-fusion-level.md) | LLM 线三项概率与融合层级（ml/llm/fused；真钱资格只读 ml 轨） |
| [0010](adr/0010-srct-trajectory-corpus.md) | 源T 轨迹语料回填——范围解耦、双源 xG 互补、数据集不入库 |
| [0011](adr/0011-corpusstore-data-v2.md) | 数据层 V2——CorpusStore 混合底座（repo 外资产树，只读桥互通） |
| [0012](adr/0012-cross-source-entity-mapping.md) | 跨源实体映射——确定性键物化（两步法+人工覆写） |
| [0013](adr/0013-team-name-identity-supply.md) | 队名身份机制——别名供给不灭与英文域确定性互通 |

## 质量门禁

`task check` 本地全量：harness 校验 → ruff（strict）+ `tach check`（ADR-0008，`exact = true`）→ Astral `ty`（`src` + `tests`）→ pytest（覆盖率 ≥90%，`tasks/*` 按编排层豁免）→ Biome / TypeScript 7（`tsgo`）/ `dependency-cruiser` FSD / OKLCH token 门禁 → vitest + Playwright + axe → 契约零漂移（Redocly + codegen）。`main` 受 `no-commit-to-branch` 与 `CI gate` / `Deep CI gate` / `base-must-be-main` 保护。API 变更流程：改 FastAPI → `task contract-export` → 审 diff → `task contract-codegen` → 一并提交。
