# goalx 架构总览

一句话：个人大陆足彩分析与记录系统——外部数据采集 → 概率建模 → 资格/价值判定 → 纸面投注与结算复盘，FastAPI backend + React web，单机本地运行、人工下单。

本文是结构性导览。分工：**意图与边界**看 spec 各收官板（[docs/plans/](plans/)），**术语**看 [CONTEXT.md](../CONTEXT.md)，**不可逆决策及其理由**看 [ADR](adr/)，**运维手册**看 [RUNBOOK](RUNBOOK.md)，**产品使用手册**看 [USER-GUIDE](USER-GUIDE.md)。本文只回答"系统长什么样、东西在哪、为什么这样分"。

## 系统边界（spec §1 的工程投影）

- 个人、本地 Mac 运行；不做自动下单、多用户或 SaaS。纯分析 + 人工下单 + 真实票据回录。
- 先纸面验证再谈真金：整赛季、CLV ≥200 注且 beat ≥60%、skill ≥0、复核无系统性错误之前，不放行真钱推荐。
- 外部数据预算 ≤\$50/月；五域存储架构（`workstation` / `reference` RPO=0，`catalog` 可重建，`lake` 不可变原件，`runtime` 瞬态锁），单进程 `Granian --workers 1` + 内嵌 `APScheduler 3.11`（macOS `LaunchAgent` `org.goalx.workstation`），Prefect 4201 已彻底退役。

## 数据流

```mermaid
flowchart LR
    subgraph 外部源
        A[体彩官方网关\n竞彩全玩法快照+赛果+彩池]
        T[源T 语料链\n书商赔率轨迹/xG/赛果\nraw→silver→gold]
        C[football-data/Understat\n/Clubelo 历史与特征]
        D[官方开奖比分]
    end
    subgraph data 域
        E[ingest 采集\nsporttery/srct/fdhist/results]
        F[观测证据\nquote_observations\n+ data/observations 原始响应]
    end
    G[(SQLite WAL\ndata/goalx.db\nappend-only 快照)]
    subgraph modelling 域
        H[DC 分池训练\ndc_model + team_align]
        I[10×10 比分矩阵\nscore_matrix]
        J[Forecast\n哈希存证]
    end
    subgraph evaluation 域
        K[资格判定 had-quote\n新鲜度/两源时差]
        L[walk-forward 回测\nhaircut 校准]
        M[前瞻验证 / CLV\n源T 收盘锚]
    end
    subgraph betting 域
        N[Bet paper|live\n建议→回录→锁定\n意图指纹防重]
        O[Settlement\n开奖结算/更正冲正]
        P[Bankroll / Cost 台账]
    end
    subgraph 交付层
        Q[FastAPI api/\nPricingKernel 实时装配]
        R[Web Workstation v3\n4+1 路由]
        S[APScheduler 3.11 内嵌调度\nLaunchAgent 单进程]
    end
    A & T & C & D --> E --> F --> G
    G --> H --> I --> J
    J --> K --> N
    G --> L & M
    D --> O
    N --> O --> P
    G --> Q --> R
    S -.驱动.-> E & J & O
```

关键语义（各处详细规则见 spec §5-§7 与 ADR-0001/0002）：

- **开奖是唯一事实源**；赔率与预测都是 append-only 时点快照。时间区分 `source_updated_at` / `observed_at` / 入库时间，未知可空、不倒填。
- **paper 与 live 是同一个 Bet 实体**（mode 字段），只有已购 live 产生真钱流水；未购建议的反事实统计不混入正式成绩。
- **正式候选门槛**：同义市场、同公司完整三向、可信匹配、新鲜度与两源时差达标（默认各 5 分钟）；不合格只观察不推荐，拒绝原因要可见。

## 领域包（ADR-0008：表 SQL 归属其领域包，跨包访问走包内函数）

| 包 | 职责 | 要点 |
| --- | --- | --- |
| `data/` | 采集与证据 | `ingest/`（sporttery 竞彩、srct 语料链、fdhist/understat/clubelo 历史与特征、results 开奖）；fixtures/odds/results/pool 仓储；`quote_evidence`（报价证据与资格判定）；`today`（今日页聚合+六桶归因）；`mapping`（跨源身份映射，ADR-0012） |
| `modelling/` | 概率基座 | `pricing_kernel` 多市场联合定价核（1X2 Shin + AH/OU Power + 有界残差）、`dc_model` Dixon-Coles、`team_align`、`score_matrix` 10×10（ADR-0006）、`forecast` |
| `evaluation/` | 验证 | `live_pricing`（`/today` 与深研页实时定价核装配）、`corpus_pricing_confirmation`（`goalx pricing-confirm` 十年封存 `SaleStop` 前验证）、`backtest`（ADR-0007）、`clv`、`forward_validation` |
| `betting/` | 生命周期 | `store`/`bets` 建议、回录与实体店回执、`account`（含实票滑点与 CLV 四步归因）、`probes`（`auto-v2` 含税阶死区与逆向选择拦截）、`tax_cliff` |
| 根级共享 | — | `models.py`、`migrations.py`（v80 基线 + 幂等升级守卫）、`storage_schemas.py`（五域 STRICT 153 表）、`storage_backup.py`（RPO=0 热备含现役 legacy 桥）、`datasets.py`、`markets.py`、`odds_math.py`、`settlement.py`、`morning_check.py` |
| 交付层 | — | `api/`（契约优先）、`cli.py`（含 `pricing-confirm` / `srct-deep-silver`）、`flows.py`、`schedules.py`（内嵌 `APScheduler 3.11`）、`main.py`/`server.py` |

Web（`apps/web/`）：Workstation v3 **4+1 路由**——作战台 `/desk`、单场深研 `/fixtures/$id`、票据与账本 `/portfolio`、语料与哨兵 `/ops`、量化实验室 `/lab`（含只读 Polymarket 影子面板）；`<xl` 屏幕提供悬浮 `UnifiedSlipDock` 抽屉。契约驱动：`contracts/openapi/v1.json` 单一事实源 → `openapi-typescript`（via `@typescript/typescript6` 兼容加载器）生成 TS 类型，CI 校验零漂移。

## 运行形态

- **开发**：`task server`（`Granian --workers 1`）+ `task dev`（Vite `/api` 同源代理）。
- **连续运行（Mac mini）**：macOS `LaunchAgent`（`org.goalx.workstation`）托管单进程 `Granian --workers 1` + 内嵌 `APScheduler 3.11`；核心调度含 `srct-remat`（Silver `v4` 增量自愈）、`srct-deep-silver`（8 表深度 Silver）、`srct-shift`、`polymarket-shadow`（只读公共盘口影子）、`fotmob-sync`、`weather-sync`、`gold-build`（`BUILD_MEMORY_LIMIT = "4GB"`）及每日 `core-backup`（SQLite Online Backup API + SHA-256 清单 + GFS 保留）；`understat-sync` 已停泊，`okooo_formation` / `news_pit_beat` 由配置旗标门控。

## 决策索引

| ADR | 一句话 |
| --- | --- |
| [0001](adr/0001-draw-result-single-source-of-truth.md) | 开奖为唯一事实源；赔率/预测 append-only 时点快照 |
| [0002](adr/0002-unified-bet-entity.md) | 纸面与真金统一为单一 Bet 实体（mode: paper \| live） |
| [0003](adr/0003-sqlite-single-node-storage.md) | SQLite 单机存储（WAL） |
| [0004](adr/0004-openai-agents-for-llm-orchestration.md) | LLM 编排用 OpenAI Agents SDK |
| [0005](adr/0005-prefect-task-orchestration.md) | Prefect 统一任务编排 |
| [0006](adr/0006-score-matrix-canonical-probability.md) | 比分矩阵 10×10 为规范概率表示 |
| [0007](adr/0007-euro-close-proxy-backtest-baseline.md) | 回测以有质量标记的欧赔为基准，合成价仅用于模型实验 |
| [0008](adr/0008-domain-packages-own-their-tables.md) | 领域包拥有其表 SQL；跨包访问走包内函数 |
| [0009](adr/0009-llm-track-three-way-and-fusion-level.md) | LLM 线三项概率与融合层级（ml/llm/fused；真钱资格只读 ml 轨） |
| [0010](adr/0010-srct-trajectory-corpus.md) | 源T 轨迹语料回填——范围解耦、双源 xG 互补、数据集不入库 |
| [0011](adr/0011-corpusstore-data-v2.md) | 数据层 V2——CorpusStore 混合底座（repo 外资产树，只读桥互通） |
| [0012](adr/0012-cross-source-entity-mapping.md) | 跨源实体映射——确定性键物化（两步法+人工覆写） |
| [0013](adr/0013-team-name-identity-supply.md) | 队名身份机制——别名供给不灭与英文域确定性互通 |

## 质量门禁

`task check` 本地全量：harness 校验 → ruff（strict）+ `tach check`（ADR-0008）→ Astral `ty`（`src` + `tests`）→ pytest（覆盖率 ≥90%）→ Biome / TypeScript 7（`tsgo`）/ `dependency-cruiser` FSD / OKLCH token 门禁 → vitest + Playwright + axe → 契约零漂移（Redocly + codegen）。`main` 受 `no-commit-to-branch` 与 `CI gate` / `Deep CI gate` / `base-must-be-main` 保护。API 变更流程：改 FastAPI → `task contract-export` → 审 diff → `task contract-codegen` → 一并提交。
