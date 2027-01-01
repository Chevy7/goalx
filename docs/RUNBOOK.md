# goalx 运维手册

goalx 是本机单机运行的足彩量化研究系统：单进程 `Granian --workers 1`（FastAPI + 内嵌 `APScheduler 3.11`，由 macOS `LaunchAgent` `org.goalx.workstation` 托管）+ React Workstation v4（`4+1` 路由）。多进程旧编排栈已彻底退役，由**外置三联心跳看门狗**守护。
本手册覆盖常驻进程、全部定时/手工任务、五域三库 `v2` 存储与热备、校准工件哨兵、数据源状态、故障排查与兜底流程。
架构见 [ARCHITECTURE.md](ARCHITECTURE.md)；运行验收协议见 [plans/goalx-quant/run-protocol-v1.md](plans/goalx-quant/run-protocol-v1.md)（口径冻结，运行期不改）。

## 1. 常驻进程与外置三联看门狗

| 进程 | 端口 | 启动 | 日志 |
|---|---|---|---|
| Workstation（`Granian --workers 1` + 内嵌 `APScheduler 3.11`） | 127.0.0.1:8000 | `LaunchAgent` `org.goalx.workstation`（开发可用 `task server`） | `~/goalx-data/logs/` / `.scratch/server.log` |
| 外置三联看门狗（`goalx watchdog` 周期巡检） | — | `LaunchAgent` `org.goalx.watchdog`（`StartInterval=300` 每 5 分钟触发） | `.scratch/watchdog.log` |
| Web dev server（vite，仅开发期） | 5173 | `task dev`（生产由 API 同源托管 `apps/web/dist`） | `.scratch/web.log` |

**外置三联看门狗（替代已退役的进程内 `stack-watchdog`）**：由系统 `LaunchAgent` `org.goalx.watchdog` 定时调用 `uv run --no-sync python -m goalx_backend.cli watchdog`（或手工演练）。看门狗同时核验 **① venv 进程签名唯一在役 ② 本地 HTTP `/readyz` 返回 `200`（含 `v2` 五域内容寻址三列迁移门禁，缺列即返 `503`）③ `/readyz` 响应 `heartbeat_at` 与 `<corpus_root>/runtime/scheduler_heartbeat.json` 双面调度心跳新鲜度**（默认陈旧阈值 `600s`），输出四态 `WatchdogVerdict`：

| 判定 | 含义与动作 |
|---|---|
| `healthy` | 进程唯一在役 ∧ `/readyz` 200 ∧ `/readyz` 与 `runtime/scheduler_heartbeat.json` 心跳均新鲜（静默无动作） |
| `dead` | 无本栈进程 ∧ 无维护标记 ∧ 无异己栈（持 `.scratch/watchdog.lock` 锁内复核后拉起 `task server`） |
| `unresponsive_hang` | 进程在役但 `/readyz` 超时/503，或 `/readyz` / `runtime/scheduler_heartbeat.json` 心跳缺失、`stopped`、陈旧 `> 600s`（写 `.scratch/watchdog.log` `event=unresponsive-hang` 并触发告警；`morning-check` 巡检近 `24h` 假死记录，**绝不盲拉第二个服务实例**） |
| `foreign_or_held` | `.scratch/watchdog.hold` 维护标记存在或存在异己工作树进程（fail-closed 零动作） |

推荐 `~/Library/LaunchAgents/org.goalx.watchdog.plist` 守护模板（按实际仓库与语料路径替换 `/path/to/goalx` 与 `/Users/<user>/goalx-data` 后执行 `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/org.goalx.watchdog.plist`）：

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>org.goalx.watchdog</string>
  <key>ProgramArguments</key>
  <array>
    <string>/path/to/goalx/.venv/bin/python</string>
    <string>-m</string><string>goalx_backend.cli</string><string>watchdog</string>
  </array>
  <key>WorkingDirectory</key><string>/path/to/goalx</string>
  <key>EnvironmentVariables</key>
  <dict>
    <key>GOALX_CORPUS_ROOT</key><string>/Users/chevy/goalx-data</string>
    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/Users/chevy/.local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
    <key>TZ</key><string>Asia/Shanghai</string>
  </dict>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>/path/to/goalx/.scratch/watchdog-agent.log</string>
  <key>StandardErrorPath</key><string>/path/to/goalx/.scratch/watchdog-agent.err.log</string>
</dict>
</plist>
```

**五域三库 `v2` 存储与 RPO=0 增量热备（`PRAGMA user_version = 2`）**：

- `workstation.sqlite`（**RPO=0**，STRICT，`synchronous=FULL`）：整数分 `*_cents` 真金账本与成本账、注单、全五种固定赔率玩法内容寻址 `BetLeg`/`bet_price_timeline` 报价凭证、研判笔记；写连接默认以 `file:...?mode=ro` 挂载 `reference` 与 `catalog` 从库，`/readyz` 校验 Schema 版本与内容寻址列。
- `reference.sqlite`（**RPO=0**，STRICT，`synchronous=FULL`）：参考字典、别名、球队/赛事与 `venues` 球场主表。
- `catalog.sqlite`（**可重建**，STRICT）：`odds_snapshots`、`srct_player_impact`、比赛与目录缓存（已清退僵尸表）。
- `lake/`：不可变 `raw/` 原件 + 铜层（`polymarket`/`fotmob`/`weather` 及 `jc`/`srct` 新写入按 `YYYY-MM` 月度分片，存量单文件保持只读零改动，`heal_corrupt_bronze` 流式按分片隔离修复）+ 银层 Parquet（`Polars` 历史日分区原子 Compaction 为 `compact.parquet`、双时态 `first_materialized_at` 与独立 `endogenous_match_features` 内生特征视图）+ 金层 Parquet；统一经 `corpus_duckdb` 无锁内存视图桥查询（同进程构建全程强制 `attach_sqlite=False` 单 `libsqlite3` 隔离）。
- `runtime/`：瞬态进程锁（含 `serve.lock`，CLI 检测到活跃锁时将源T 令牌桶折半至 `15/min`）与内嵌调度器 `<corpus_root>/runtime/scheduler_heartbeat.json` 心跳文件。
- 每日 `23:45` `core-backup`（或手工 `backup-core`）通过 SQLite Online Backup API 归档双 RPO=0 库，并增量拷贝观测原件与签名校准工件（SHA-256 校验与 GFS 7d+4w 保留）；当备份目录与 `state_root` 位于同一物理磁盘卷时，`morning-check` 与 `/api/v1/ops/sentinel` 输出 `same_volume_backup_risk` 黄色预警。

健康检查：

```bash
curl -sf http://127.0.0.1:8000/readyz                  # 就绪：业务库可读 + schema==v80 基线
curl -sf http://127.0.0.1:8000/api/v1/ops/sentinel     # 运维哨兵（含折外校准工件临期倒计时）
curl -sf http://127.0.0.1:8000/api/v1/fixtures/today   # 作战台业务面（含 PricingKernel / HHAD 跨线）
curl -sf http://127.0.0.1:8000/api/v1/polymarket/shadow # Polymarket 只读影子盘口
```

**常用运维与校准命令**（统一从仓库根目录运行）：

```bash
uv run --no-sync python -m goalx_backend.cli srct-remat --full           # 源T Silver 全量自愈物化
uv run --no-sync python -m goalx_backend.cli srct-deep-silver            # 8 张深度 Silver 零网络物化
uv run --no-sync python -m goalx_backend.cli polymarket-shadow           # Polymarket 只读公共盘口影子采集
uv run --no-sync python -m goalx_backend.cli fotmob-sync                 # FotMob 预测首发/伤停/xG 同步
uv run --no-sync python -m goalx_backend.cli weather-sync                # 赛前 Open-Meteo 天气同步
uv run --no-sync python -m goalx_backend.cli gold-build                  # Gold 特征面重建（4GB DuckDB 帽）
uv run --no-sync python -m goalx_backend.cli backup-core                 # 立即执行 RPO=0 核心热备
uv run --no-sync python -m goalx_backend.cli verify-backup               # 校验热备归档 SHA-256 与完整性
uv run --no-sync python -m goalx_backend.cli watchdog                    # 外置三联心跳看门狗单次巡检
uv run --no-sync python -m goalx_backend.cli pricing-confirm --ledger "$JOURNAL" --out "$REPORT"
uv run --no-sync python -m goalx_backend.cli calibration-refresh \
  --samples "$DEV_SAMPLES" --output "$CANDIDATE_JSON" \
  --touch-id "$TOUCH_ID" --train-until "$TRAIN_UNTIL_UTC" \
  --report-output "$REPORT_JSON"                                         # 开发集滚动校准候选生成（硬拒越界封存窗）
```

**readyz 职责边界**：只证业务库存在可读 + schema 版本与部署迁移链一致（低/高都 503 拒服务）；不做 corpus 扫描、研究库或数据新鲜度检查——那由晨检（`uv run --no-sync python -m goalx_backend.cli morning-check`）与 `/api/v1/ops/sentinel` 表达。校准工件距 `expires` `≤ 7` 天亮黄灯 `expiring_soon`，过期或缺失显式标 `expired_fail_closed` / `diagnostic_only` 并保持估值 Fail-Closed `Unpriced`。

启动时 `EmbeddedScheduler` 自动将异常退出遗留的 `running` 水位恢复为 `interrupted`，并在睡眠唤醒后按 `catchup_after` 执行确定性 **Kahn 拓扑排序**补跑（绝不让下游观测/封账抢先于上游物化执行）。

## 2. 定时调度（Asia/Shanghai，49 项装配 / 33 启用 / 16 停排或退役）

查看现役启用项：`uv run --no-sync python -c "from goalx_backend.schedules import select_jobs; print([(j.key, j.cron) for j in select_jobs()])"`。

### 组合任务（`schedules.py`，13 项：10 启用 / 3 停排）

| key | cron | 状态 | 内容 | 成本 |
|---|---|---|---|---|
| `morning-materialize` | `5 8 * * *` | **启用**（`catchup_after=('draw-results-sweep',)`） | 单把构建锁内顺序执行 **6 段早间物化 DAG**：`srct-remat → srct-deep-silver → player-impact-remat → identity-reconcile → gold-rebuild → identity-observe`；上游让位则下游记 `deferred_upstream` 不覆写旧好产物 | 0 |
| `daily-capture` | `0 10,19 * * *` | **启用** | 竞彩快照 → DC 预测 → 新鲜度双口径影子快照 | 0 |
| `daily-capture-window` | `30 12,16 * * *` | **启用** | 日间可购窗官方竞彩全玩法定拍快照（calculator 端点） | 0 |
| `daily-capture-window-evening` | `0 21 * * *` | **启用** | 晚间黄金锚前官方竞彩全玩法定拍快照（与 `21:03` 晚锚冻结配对） | 0 |
| `baseline-freeze` | `33 12,16 * * *` | **启用** | 日间基准冻结（`12:30`、`16:30` 锚后 3 分钟准点读数） | 0 |
| `baseline-freeze-evening` | `3 21 * * *` | **启用** | 晚间黄金锚基准冻结（`21:00` 锚后 `21:03` 准点读数，零越界截断） | 0 |
| `draw-results-sync` | `*/30 0-5,18-23 * * *` | **启用** | 赛果自动同步（官方 uniform 主链）；无待出赛果零成本跳过 | 0 |
| `draw-results-sweep` | `0 8 * * *` | **启用** | 早场赛果补扫收尾 | 0 |
| `weekly-refresh` | `10 6 * * 1` | **启用** | fdhist 幂等重导 → DC 周训练（五大+N1） | 0 |
| `daily-wrap` | `30 23 * * *` | **启用** | 结算批跑 → 漏斗日快照 → M3 评测 → 冻结对账 → CLV 对账（源T cid177 收盘锚）→ 报价账本 sweep → 账务核查 → 冻结汇总 | 0 |
| `auto-paper-day` / `auto-paper-evening` | `31 12,16 * * *` / `1 21 * * *` | **停排** | 自动纸面探针（默认关闭） | 0 |
| `stack-watchdog` | `*/30 * * * *` | **退役** | 进程内自指看门狗已摘除，改由外置三联看门狗执行 | 0 |

### 注册表任务（`datasets.py`，36 项：23 启用 / 13 停排或并入 DAG）

| key | cron | 状态 | 内容 | 成本 |
|---|---|---|---|---|
| `pool-snapshot` | `20 10,16,22 * * *` | **启用** | 彩池期次/对阵/官方上期彩果（含 `90`/`pick9`/`94`/`98` 与自动 `rollover_in` 滚存结转） | 0 |
| `srct-night` | `0 1 * * *` | **启用** | 源T 夜间批量回填 + **亚太早场五赛事滚动 `120` 天近窗及日常新完场 `match_stats + match_analysis` 两页原件补采**（`--apac-lookback-days 120`，共享 `NightBudget` 与 `30/min` `PriorityTokenBucket`，零赔率页请求，欧洲 15 项 `CorpusScope` 分母零改动） | 语料预算 |
| `official-reconcile` | `30 8 * * *` | **启用** | 赛果日终审计（双参照源，不落事实） | 0 |
| `tm-coach-sync` | `20 3 * * 1` | **启用** | Transfermarkt 教练任期同步 | 0 |
| `odds-anchor-dense` | `*/5 * * * *` | **启用** | 检查停售/开售与决策前后拍取官方整页（`19:30–22:05` 黄金窗加密至 `*/2` 配 `360s` 确认门禁） | 官方预算 |
| `track2-snapshots` | `*/10 * * * *` | **启用** | track2 时点采样（开球前 24h/12h，零候选零请求） | 0 |
| `intel-collect` | `40 10,22 * * *` | **启用** | 情报采集（内部推导 + 伤停源） | 0 |
| `srct-shift` | `*/15 * * * *` | **启用** | 当期班常规巡检，先在售主线，再按余量取其他档位 | 语料预算 |
| `srct-pre-salestop-fastlane` | `5,10,20,25,35,40,50,55 * * * *` | **启用** | 临 `SaleStop` `≤ 60m` 非整刻 5 分钟错峰快车道（避开 `srct-shift` 整刻双抓；核心三市场 `1x2/ah/ou` 未全齐或最老收件 `≥ 4m` 即以 `PRIORITY_LIVE` 刷新，零候选零请求） | 语料预算 |
| `identity-reconcile` | `15 13 * * *` | **启用**（`catchup_after=('morning-materialize', 'srct-remat', 'srct-deep-silver')`） | 午间跨源身份与开售对账（早拍已并入 `08:05` `morning-materialize`，唤醒补跑严格排在早间 DAG 之后） | 0 |
| `srct-tenure-sync` | `5 8 * * 1` | **启用** | 源T 教练/任期周同步 | 语料预算 |
| `jc-silver-rebuild` | `40 3 * * 2` | **启用** | 五玩法 Silver 周重建（`spawn` 子进程 + `silver_build_lock`） | 0 |
| `anchor-sentinel-capture` | `2-59/30 * * * *` | **启用** | PropLine Pinnacle `1X2 + AH + OU` 抓拍（错开整半点大拍，写锁等待 `90s`，`900/日` 预算护栏） | PropLine 额度 |
| `anchor-sentinel-weekly` | `50 8 * * 1` | **启用**（`catchup_after=('morning-materialize',)`） | 周级 `1X2 / AH / OU` 三轴断点哨兵报告（偏差超限触发告警） | 0 |
| `h8-drift-weekly` | `10 9 * * 1` | **启用**（`catchup_after=('morning-materialize',)`） | 周级 H8 漂移监测 | 0 |
| `lottery-ann-weekly` | `30 9 * * 2` | **启用** | 官方彩票公告周检 | 0 |
| `quarterly-sweep` | `30 9 1 1,4,7,10 *` | **启用** | 季度轻量扫尾 | 0 |
| `monthly-read` | `35 9 1 * *` | **启用** | 月度定量读数 | 0 |
| `shadow-retrain` | `35 10 * * *` | **停排** | 旧 DC 周/日影子重训已停排（`resume=False`），全面切换至 `PricingKernel (track='canonical')` 定拍快照与完场自动计分 | 0 |
| `core-backup` | `45 23 * * *` | **启用** | 每日 RPO=0 核心数据库在线热备 + SHA-256 清单 + GFS（7d+4w）保留 | 0 |
| `polymarket-shadow` | `*/15 * * * *` | **启用** | Polymarket 公开只读盘口/订单簿/成交分片追加（无锁不建持久化分析库） | 0 |
| `fotmob-sync` | `25 11,17,21 * * *` | **启用** | FotMob 赛前首发/伤停/xG 分片追加（无锁） | 0 |
| `weather-sync` | `20 11,17,21 * * *` | **启用** | Open-Meteo 赛前球场气象分片追加（无锁） | 0 |
| `srct-remat` / `srct-deep-silver` / `player-impact-remat` / `gold-rebuild` / `identity-observe` | `5 8 * * *`（`identity-observe` `50 8 * * *`） | **并入 DAG** | 独立 Cron 已停排（`resume=False`），统一由 `08:05` `morning-materialize` 串行驱动；`身份日账` `REQUIRED_RUNS` 中 `srct-remat` 与 `gold-rebuild` 计划拍均对齐为 `5 8 * * *`（`player-impact-remat` 同步刷写独立 `endogenous_match_features` 视图） | 0 |
| `guardian-sync` / `understat-sync` / `clubelo-sync` | `40/20/10 9 * * *` | **停排** | 默认 `resume=False`（按需手工触发或待上游恢复） | 0 |
| `srcb-collect` / `eu-odds-closing` / `scout-line` / `weekly-agent` | — | **退役/停排** | 默认 `resume=False`，不发外部请求 | 0 |

**M3 degraded 语义**：`daily-wrap` 内 M3 评测是独立异常边界——降级只标记 `m3.degraded` 进返回体，不拖其后的冻结对账/CLV/账本回填/账务核查；**失败不得记成通过**。

## 3. 手工 CLI 命令

### 量化研究与独立窗

研究命令以隔离副本为输入。首次用 `quant-audit register --help` 核对接触账、历史隔离库、尝试清单、既有研究和菜单路径。

```bash
uv run --no-sync python -m goalx_backend.cli quant-audit inventory --root "$SNAPSHOT_ROOT"
uv run --no-sync python -m goalx_backend.cli quant-audit queue --database "$ARCHIVE_DB"
uv run --no-sync python -m goalx_backend.cli quant-audit menu-capacity --journal "$JOURNAL" --menu "$MENU"
uv run --no-sync python -m goalx_backend.cli pricing-confirm --ledger "$JOURNAL" --source-clock-research
```

- `pricing-confirm` 只做开发诊断。外盘签认先用 `propline-verify-bind --fixture <id> --event <id>` 预览，写绑定还须 `--apply --by` 与 `--evidence`。
- `calibration-refresh` 强制校验 `--train-until` 严格早于封存确认窗起点（默认或 `--sealed-start`），仅写出候选签名工件与 ECE/LogLoss 审计报告，**不自动覆写生产配置**。
- `evaluation.confirmation` 是受控调用入口；操作人须独立核验 G1 主机与身份、G2 准入政策、G3 唯一候选及窗口后再放行。

**统一从仓库根目录跑**（或直接用 Taskfile 包装的同名 task）。完整命令清单以 `uv run --no-sync python -m goalx_backend.cli --help` 为准。

采集与同步：

```bash
task ingest-jingcai                                           # 竞彩全玩法快照
uv run --no-sync python -m goalx_backend.cli sync-draw-results
uv run --no-sync python -m goalx_backend.cli pool-sync
uv run --no-sync python -m goalx_backend.cli ingest-hist
uv run --no-sync python -m goalx_backend.cli reprocess-sporttery
```

ML、结算与维护：

```bash
uv run --no-sync python -m goalx_backend.cli train-models [--bootstrap N]
uv run --no-sync python -m goalx_backend.cli forecast [--date YYYY-MM-DD]
task settle
uv run --no-sync python -m goalx_backend.cli clv-reconcile
uv run --no-sync python -m goalx_backend.cli calibrate-haircut
uv run --no-sync python -m goalx_backend.cli backtest [...]
task db-migrate
task audit-ledger
```

身份与审计：

```bash
uv run --no-sync python -m goalx_backend.cli identity-at --jc <官方MatchCode> [--at <ISO时刻>]
uv run --no-sync python -m goalx_backend.cli identity-closure
uv run --no-sync python -m goalx_backend.cli identity-audit [--out 报告.json]
uv run --no-sync python -m goalx_backend.cli identity-recompute [--out 报告.json]
uv run --no-sync python -m goalx_backend.cli cutover-recompute --through <截至日> [--out 报告.json]
uv run --no-sync python -m goalx_backend.cli identity-adjudicate --queue
```

- 日账证据件 `<语料根>/reports/batch5-observe/<封账日>.json` 由 `08:05` `morning-materialize` 第 6 阶段 `identity-observe` 在五项构建段完成后如实生成。
- `cutover-recompute` 对携带 `observation_sha256` 的新注单优先走内容寻址核验原始报价存证，仅对早期无哈希历史行回退 `snapshot_id`，确保 `catalog.sqlite` 全量重建后历史锁单审计链仍零断链。
- 方向裁决 `identity-adjudicate --apply --kind catalog_orientation` 须先对外核实再落账；`identity-recompute --isolate` 仅在静默窗内执行。

## 4. 数据源状态汇总

| 源 | 用途 | 状态 |
|---|---|---|
| sporttery calculator/uniform 族 | 竞彩报价/销售状态/单固 + 赛果主链 | **现役自动**（含 `21:00` 晚锚拍） |
| **源T 六端点** | 国际书商赔率轨迹/赛果/xG/阵容/深度/球员冲击 | **现役自动**（`01:00` 夜班含亚太 `120d` 赛后两页补采 + `*/15` 当期班 + 非整刻错峰快车道 + `08:05` 六段 DAG） |
| **PropLine Pinnacle** | `1X2 + AH + OU` 独立三轴哨兵（源T 缺失或盘中陈旧断流时经原文重验切换灰阶只读参考，主估值保持 `Unpriced`） | **现役自动**（`900/日` 免费预算护栏） |
| Polymarket / FotMob / Open-Meteo | 只读公共盘口影子、预测首发/伤停、赛前气象 | **现役自动**（无锁 Parquet 分片） |
| 体彩官方（传统足彩） | 彩池期次/对阵/上期彩果（销量/滚存走 §8 AI 代采） | **现役自动** |
| football-data.co.uk / TM 教练 | 历史底座与教练任期 | **现役周频** |
| 伤停情报源 / GLM（智谱） | 情报采集 / 按需追问 | **现役**（熔断 60/80/95%） |
| 卫报 / Understat / Clubelo | 新闻语料 / xG / Elo | **停排**（`resume=False`） |
| The Odds API / 源B | 旧欧赔聚合 / 旧欧指变化 | **退役**（`resume=False`，仅历史只读留档） |

## 5. 运维 API 端点（127.0.0.1:8000，前缀 `/api/v1`）

| 端点 | 方法 | 用途 |
|---|---|---|
| `/ops/sentinel` | GET | 运维哨兵（含折外校准工件临期与 SHA-256 健康项） |
| `/draw-sync/run` · `/draw-sync/status` | POST/GET | 赛果手动触发与状态 |
| `/pool-sync/run` · `/pool-sync/status` | POST/GET | 彩池手动触发与状态 |
| `/draw-results` · `/draw-results/preview` | POST | 开奖人工录入 / 改动前影响预览 |
| `/settlements/run` | POST | 手动触发结算批跑 |
| `/pool-states` | POST | AI 代采导入：官方彩池销量/滚存 |
| `/fixtures/{id}/join` | POST | 人工映射欧赔事件 |
| `/stake-advice` | POST | 仓位建议 |
| `/bankroll` · `/bankroll/deposits` | GET/POST | 资金池状态 / 入金登记 |
| `/fixtures/today` · `/fixtures/{id}/research` | GET | 作战台 / 单场深研 |
| `/polymarket/shadow` | GET | Polymarket 只读影子盘口 |

完整契约：`contracts/openapi/v1.json`（单一事实源，改 API 后走 `task contract-export` → `contract-codegen`）。

## 6. 日常操作（UI 视角）

Workstation v4 提供 `4+1` 路由：作战台 `/desk`、单场深研 `/fixtures/$id`、票据与账本 `/portfolio`、语料与哨兵 `/ops`、量化实验室 `/lab`（含只读 Polymarket 影子面板）。

## 7. 故障排查与已知坑

| 症状 | 原因与处置 |
|---|---|
| 定时任务 0 触发 | 运行 `goalx watchdog` 核查 `org.goalx.watchdog` 与三联探针；排查进程、`/readyz` 与 `<corpus_root>/runtime/scheduler_heartbeat.json` 双面心跳、`.scratch/watchdog.hold` 维护标记。 |
| 早间物化某段 `deferred_upstream` | 检查磁盘余量与 `silver_build_lock`；上游让位时下游保留上一版健康产物，待空间恢复后补跑。 |
| 校准工件亮黄/红灯 | 查 `/api/v1/ops/sentinel` 剩余小时数；用 `goalx calibration-refresh` 在开发集生成候选工件并人工核验报告后显式切换配置。 |
| CLI 空跑 | 从子目录跑了；统一从仓库根目录跑。 |
| API 500 `no such table` | 拉新代码后未迁移；执行 `task db-migrate`。 |
| 欧赔/PropLine 触及预算护栏 | `900/日` 或 `X-Daily-Remaining <= 20` 预期优雅停步；等待次日窗口重置。 |
| 彩池/赛果源不可达 | 赛果链分级降级：源T silver → uniform 官方族 → AI 代采（§8）→ 页面骨架态。 |

## 8. AI 代采（最差情况兜底）

适用：源直连不可达，或无自动源的数据（官方彩池销量/滚存）。由用户发令发起：

- 官方彩池销量/滚存 → `POST /api/v1/pool-states`。
- 赛果兜底 → `POST /api/v1/draw-results`（来源字段如实标注）。
- 原则：不改源时间、不用演示数据冒充实采；原始页面快照归档至 `data/observations/`。

## 9. 数据与备份

| 路径 | 领域 / 属性 | 备份策略 |
|---|---|---|
| `workstation.sqlite`（旧布局 `data/goalx.db`） | **RPO=0**（44 表） | 每日 `23:45` `core-backup` 在线热备 + SHA-256 + GFS（7d+4w） |
| `reference.sqlite` | **RPO=0**（29 表） | 同上 `core-backup` 在线热备 |
| `catalog.sqlite` | 可重建（82 表） | 可由铜层原件与运行库重建；重建后 `BetLeg` 内容寻址凭证保持锁单审计链零断链 |
| `lake/`（`~/goalx-data/raw/`、`bronze/`、`silver/`、`gold/`） | 不可变原件 + 铜层 + 派生 Parquet | 全量冷拷贝（外置盘/异地优先）；`polymarket`/`fotmob`/`weather` 按 `YYYY-MM` 月度分片，`jc`/`srct` 存量单文件兼容多文件零网络流式自愈 |
| `data/observations/` / `data/models/` | 原始响应与冻结模型工件 | 随核心备份归档，丢失不可再生成 |
| `runtime/` | 瞬态锁与心跳 | 无需备份 |

**恢复演练记录**：2026-11-04 空目录演练一次全过，记录页 [report-audit-20261104/run-acceptance.md](plans/report-audit-20261104/run-acceptance.md)。

关键不变量：开奖结果唯一事实源、更正原子重算+冲正、快照/运行记录 append-only（库内触发器强制）、`workstation` 与 `reference` 全表 `STRICT` + `synchronous=FULL`。

## 10. 验收与监控

- 合格销售日按 run-protocol-v1 口径累计，人工介入记录在 [plans/goalx-quant/run37-report.md](plans/goalx-quant/run37-report.md)。
- 日常看三处：语料与哨兵 `/ops`（任务水位、心跳、校准临期、逐拍覆盖）、量化实验室 `/lab`（前瞻 skill 与影子对比）、票据与账本 `/portfolio`（真金流水）。
- 改口径前先读协议 v1："启动后不因结果改口径"。
