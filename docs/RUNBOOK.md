# goalx 运维手册

goalx 是本机单机运行的足彩量化研究系统：单进程 `Granian --workers 1`（FastAPI + 内嵌 `APScheduler 3.11`，由 macOS `LaunchAgent` `org.goalx.workstation` 托管）+ React Workstation v3（`4+1` 路由）。Prefect 4201 已彻底退役。
本手册覆盖常驻进程、全部定时/手工任务、数据源、运维端点、故障排查与兜底流程。
架构见 [ARCHITECTURE.md](ARCHITECTURE.md)；运行验收协议见 [plans/goalx-quant/run-protocol-v1.md](plans/goalx-quant/run-protocol-v1.md)（口径冻结，运行期不改）。

## 1. 常驻进程

| 进程 | 端口 | 启动 | 日志 |
|---|---|---|---|
| Workstation（`Granian --workers 1` + 内嵌 `APScheduler 3.11`） | 127.0.0.1:8000 | `LaunchAgent` `org.goalx.workstation`（开发可用 `task server`） | `~/goalx-data/logs/` / `.scratch/server.log` |
| Web dev server（vite，仅开发期） | 5173 | `task dev`（生产由 API 同源托管 `apps/web/dist`） | `.scratch/web.log` |

**五域存储与 RPO=0 热备**：目标布局为 `workstation.sqlite`（RPO=0）、`reference.sqlite`（RPO=0）、`catalog.sqlite`（可重建）、`lake/`（不可变原件）、`runtime/`（瞬态锁）。在未执行三库 `ATTACH` 切换前，`core-backup` 自动识别现役 `data/goalx.db` + `data/goalx-research.db` 并通过 SQLite Online Backup API 生成 SHA-256 校验归档与 GFS（7d + 4w）保留；DuckDB 构建内存帽为 `4GB`（`threads = 2`），运行读面为 `768MB`。

健康检查：

```bash
curl -sf http://127.0.0.1:8000/readyz                  # 就绪：业务库可读 + schema==v80 基线
curl -sf http://127.0.0.1:8000/api/v1/ops/sentinel     # 运维哨兵状态
curl -sf http://127.0.0.1:8000/api/v1/fixtures/today   # 作战台业务面（含 PricingKernel / HHAD 跨线）
curl -sf http://127.0.0.1:8000/api/v1/polymarket/shadow # Polymarket 只读影子盘口
```

**常用运维与验证命令**（统一从仓库根目录运行）：

```bash
uv run --no-sync python -m goalx_backend.cli srct-remat --full           # 源T Silver v4 全量自愈物化
uv run --no-sync python -m goalx_backend.cli srct-deep-silver            # 8 张深度 Silver 零网络物化
uv run --no-sync python -m goalx_backend.cli polymarket-shadow           # Polymarket 只读公共盘口影子采集
uv run --no-sync python -m goalx_backend.cli fotmob-sync                 # FotMob 预测首发/伤停/xG 同步
uv run --no-sync python -m goalx_backend.cli weather-sync                # 赛前 Open-Meteo 天气同步
uv run --no-sync python -m goalx_backend.cli gold-build                  # Gold 特征面重建（4GB DuckDB 帽）
uv run --no-sync python -m goalx_backend.cli pricing-confirm --out <p>   # 十年封存 SaleStop 前 PricingKernel 验证
```

**停泊与门控项**：`understat-sync` 默认停泊（`resume=False`）；`okooo_formation` 与 `news_pit_beat` 由配置旗标门控。启动时 `EmbeddedScheduler` 自动将异常退出遗留的 `running` 水位恢复为 `interrupted`。

**readyz 职责边界**：只证业务库存在可读 + schema 版本与部署迁移链一致（低/高都 503 拒服务）；不做 corpus 扫描、研究库或数据新鲜度检查——那由晨检（`uv run --no-sync python -m goalx_backend.cli morning-check` 十七项；09:05 由本机侧自动化定时执行，非 deployment，不入库）与页面降级表达。`/healthz` 只证进程活着并带运行指纹（git_sha/dirty/schema）。

重启顺序：先启 Prefect server（serve-schedules 自带），再启 API server；两者无依赖也可并行。Mac 睡眠会暂停进程，漏跑窗口如实计入分母（协议允许）；长期无人值守时改 `caffeinate -s task serve-schedules` 或迁 launchd/远端，flow 与 deployment 不用动。

**看门狗在岗（launchd `com.goalx.watchdog`，每 30 分钟）**：栈全死、或**恰好只缺调度进程**（prefect server 与 API 在役）时自动 `task serve-schedules` 拉起并落账 `.scratch/watchdog.log`（晨检第 31 项读 24h 拉起次数）。

- **计划内停栈先建维护标记**：`touch .scratch/watchdog.hold`。标记在看门狗不拉起（两种形态都管），晨检第 31 项会点名提醒（栈还在役时亮黄；全停一直停到 09:05 晨检，该项本来就是红）；做完 `rm` 掉——残留的标记会让下一次夜间单死复现 2026-11-23 的断档（调度进程单死 2h50m、漏 7 拍）。
- **临时换栈（杀旧 → 起新）不必建标记**：调度进程入口自带单实例闸（`.scratch/serve.lock`）。看门狗抢在空档里先拉起时，人手那一下会以「serve 已在役」退出，不会出两个 Runner——看到这条报错，确认在役的 serve 是你要的那一版即可。
- **以非默认面启动的 serve**（`--only 子集` / `GOALX_SRCT_NIGHT_OFF`）若死亡，看门狗按默认面拉起（不回放原启动面）。跑这类面期间请建维护标记。

## 2. 定时调度（默认服务 32 个 deployment，Asia/Shanghai）

全量装配 38 项（手写组合 10 + 注册表 28），默认服务 32 项，其余 6 项默认停用（`eu-odds-closing` 欧赔聚合 / `srcb-collect` 源B——2026-09-25/26 裁决，国际赔率与欧指时序全走源T；`auto-paper-day` / `auto-paper-evening` / `weekly-agent`——2026-11-21 起须显式恢复；`clubelo-sync`——2026-11-23 停排，源 API 全网不可达、票 74 已判终局，Elo 唯一通路为票 78 `elo_self`；均保留 `--only` 显式注册入口）。清单由 `datasets.py` 注册表推导（`RESUME_DEPLOYMENTS`），不再手抄；停排面在 serve 重启后才从 Prefect 的注册清单里消失。

**下两表只列早期上线的一面**（手写 6/10、注册表 13/28），不是完整清单，勿据此数总数；完整清单以代码为准：`uv run --no-sync python -c "from goalx_backend import schedules; print('\n'.join(sorted(schedules.build_deployments())))"`。

组合任务（`schedules.py` 手写装配）：

| deployment | cron | 内容 | 成本 |
|---|---|---|---|
| daily-capture/protocol-v1 | `0 10,19 * * *` | 竞彩快照 → DC 预测 → 新鲜度双口径影子快照（欧赔聚合段已于 2026-09-25 撤除） | 0 |
| daily-capture/protocol-v1-window | `30 12,16 * * *` | 可购窗观测（on_sale 快照，计算器端点 1 请求/次） | 0 |
| draw-results-sync/protocol-v1 | `*/30 0-5,18-23 * * *` | 赛果自动同步（官方 uniform 主链）；无待出赛果零成本跳过 | 0 |
| draw-results-sync/protocol-v1-sweep | `0 8 * * *` | 同上，早场补扫收尾 | 0 |
| weekly-refresh/protocol-v1 | `10 6 * * 1` | fdhist 幂等重导（周末赛果）→ DC 周训练（五大+N1） | 0 |
| daily-wrap/protocol-v1 | `30 23 * * *` | 结算批跑 → 漏斗日快照 → M3 评测 → 冻结对账 → CLV 对账（源T cid177 收盘锚）→ 报价账本 sweep → 账务核查 → 冻结汇总（含税后面） | 0 |

注册表任务（`datasets.py` DatasetSpec 推导）：

| deployment | cron | 内容 | 成本 |
|---|---|---|---|
| guardian-sync | `40 9 * * *` | 卫报新闻语料（500 请求/日预算，断点续跑） | 免费 |
| pool-snapshot | `20 10,16,22 * * *` | 彩池期次/对阵/官方上期彩果（2026-09 起官方源） | 0 |
| srct-night | `0 1 * * *` | 源T 夜间批量回填推进（预算/熔断/断点续传，摘要落语料台账） | 语料请求预算 |
| official-reconcile | `30 8 * * *` | 赛果日终审计（双参照源，不落事实；pending_manual 告警） | 0 |
| understat-sync | `20 9 * * *` | Understat xG 特征（五大当前季） | 0 |
| clubelo-sync | `10 9 * * *` | Clubelo Elo 每日快照（单请求全量）——**默认停排**（2026-11-23：`api.clubelo.com` 全网不可达，票 74 终局；接口恢复后翻回 `resume=True`） | 0 |
| odds-anchor-dense | `*/5 * * * *` | 双锚临场采样（零候选零请求；开售轮询带除外） | 0 |
| track2-snapshots | `*/10 * * * *` | track2 时点采样（开球前 24h/12h，零候选零请求） | 0 |
| anchor-sentinel-capture | `2-59/30 * * * *` | 欧赔哨兵抓取（propline 仅 pinnacle，票 34）：每小时 :02/:32，错开 daily-capture 10:00/12:30/16:30/19:00 等整半点大拍——同秒起跑曾撞对方持有的写锁、报 `database is locked`（2026-11-22/27 共 7 拍）；这一拍的落库等写锁最长 90 秒 | PropLine 请求额度 |
| intel-collect | `40 10,22 * * *` | 情报采集（内部推导 + 伤停源） | 0 |
| scout-line | `50 10,22 * * *` | scout（GLM）读情报出三项 → forecasts(track=llm) | GLM 订阅额度 |
| srct-shift | `*/30 8-23,0 * * *` | 源T 当期采集四类快照（在售清单发现+开售/每日/临场，快照键幂等，夜间让位） | 语料请求预算 |
| srct-remat | `10 8 * * *` | 源T silver 增量物化（rowid 水位+触及分区重写；护栏命中自动全量兜底） | 0 |
| gold-rebuild | `40 8 * * *` | market_quote 保鲜 + gold 全量重算（赶在 09:05 晨检 gold 新鲜度检查之前）。market/gold 两重段各起 spawn 子进程 + duckdb 资源帽（BuildGuards，见 CONTEXT.md）；余量不足/子进程硬死/撞锁 → deferred 让位明日自愈（2026-11-06 内存收口，全链 38min→~6min） | 0 |
| jc-silver-rebuild | `40 3 * * 2` | 五玩法 Silver 周重建（续修批 2d）：新 Bronze 进 `jc_sp_change_event`，spawn 子进程 + 同一把 silver_build_lock/内存护栏；发布账带逐玩法待同步场数与 Bronze 锚（具体 ID 清单见身份日账），让位/失败留账（手动路径仍走 `jc-silver`）。**开球覆写降级时让位不发布**（语料桥缺席 / 全集读不出、读空而库里有依赖它的链）：发布账 `deferred`、note `kickoff overrides degraded: <原因>`，银层与 `_meta` 不动，输入恢复后的下一次重建照常；手动路径 `jc-silver` 同样拒绝构建，`--allow-degraded-kickoff` 显式越过才按台账开球构建（越过的产物在 `_meta.json` 里带 `kickoff_overrides_degraded` 自称降级，下一次健康重建后消失）。HHAD Gold 随 `identity-reconcile` 每拍重建（同批桥版本） | 0 |

全部 flow 幂等、append-only（快照重复即去重计数）。Prefect UI：http://127.0.0.1:4201 。频率调整只改 `schedules.py`（组合任务）或 `datasets.py`（注册表任务）的 cron。

**M3 degraded 语义**：daily-wrap 内 M3 评测是独立异常边界——报告读 corpus 追加窗口可撞并发读 EOFError（写完重读正常，非永久损坏），降级只标记 `m3.degraded` 进返回体，不拖其后的冻结对账/CLV/账本回填/账务核查；**失败不得记成通过**。freshness_shadow 同款边界（挂采集流后拍快照，影子失败不拖采集）。

## 3. 手工 CLI 命令

**统一从仓库根目录跑**（`db_path=data/goalx.db`、`observations_dir=data/observations` 都是相对 cwd 的路径，从子目录跑会静默空跑/建错库）；或直接用 Taskfile 包装的同名 task。完整命令清单由 `datasets.py` 注册表推导，`uv run --no-sync python -m goalx_backend.cli --help` 为准（本节只列常用）。

**启动与迁移**（拉新代码后）：**建维护标记（§1，免得看门狗在空档里把旧栈拉起来）并按 PID 停掉旧调度栈** → `task db-migrate`（schema 到迁移链末版，readyz 低/高都拒服务）→ 按既有重启方式起新 serve 栈（自运行库 v73 起**先停后迁**：旧代码的链同步在已迁移的库上只换指向不动确认时刻、也不播版本事件——新代码会在下一拍识别这类行并按当前证据重新起算确认，但直接按此序就没有这个窗口；**按 PID 直杀全栈再起新栈**——`pkill task` 包装进程会留孤儿 Runner 抢 Prefect 领活，曾致多栈并存；新栈若报「serve 已在役」是单实例闸拦下了重复启动，见 §1）→ 重启后复核恰好一棵进程树（`pgrep -f goalx_backend.schedules` 全树列表）。计划内停机超过几分钟的，先建维护标记（§1）。

采集与同步（与 flow 同一实现，共享证据契约）：

```bash
task ingest-jingcai                 # 竞彩全玩法快照（原始证据 gzip 落盘 + 入库）
uv run --no-sync python -m goalx_backend.cli ingest-odds    # 欧赔一次（走 credit 护栏）
uv run --no-sync python -m goalx_backend.cli closing-snapshot
uv run --no-sync python -m goalx_backend.cli sync-draw-results   # 赛果手动同步
uv run --no-sync python -m goalx_backend.cli pool-sync           # 彩池手动同步
uv run --no-sync python -m goalx_backend.cli ingest-hist         # 五大三季历史底座（幂等可重跑）
uv run --no-sync python -m goalx_backend.cli reprocess-sporttery # 重解析原始证据入库（幂等；解析逻辑升级后的存量修正）
```

ML 线：

```bash
uv run --no-sync python -m goalx_backend.cli train-models [--bootstrap N]
uv run --no-sync python -m goalx_backend.cli forecast [--date YYYY-MM-DD]
```

结算与评估：

```bash
task settle                         # 手动结算批跑
uv run --no-sync python -m goalx_backend.cli clv-reconcile     # CLV 对账+报表
uv run --no-sync python -m goalx_backend.cli calibrate-haircut # haircut 配对样本校准
uv run --no-sync python -m goalx_backend.cli backtest [...]    # walk-forward 回测
uv run --no-sync python -m goalx_backend.cli baseline-compare  # 基准分期质检+对照 run
```

维护：

```bash
task db-migrate                     # schema 迁移（拉新代码后先跑）
task audit-ledger                   # 只读账务核查（旧账与更正历史）
uv run --no-sync python -m goalx_backend.cli align-report      # hist 队名对齐覆盖率
uv run --no-sync python -m goalx_backend.cli set-alias <canonical> <alias>
uv run --no-sync python -m goalx_backend.cli seed-demo         # 演示种子（拒绝写主库）
```

身份（续修板，2026-11）——只读命令在前，三个写动作须人裁：

```bash
uv run --no-sync python -m goalx_backend.cli identity-at --jc <官方MatchCode> [--at <ISO时刻>]  # 时点身份：as-of（当时可得）与当前（事后可知）并列 + 该时刻可见的体彩报价
uv run --no-sync python -m goalx_backend.cli identity-closure                     # 七日结案窗：连续绿日/周末覆盖/完整生命周期/重起日
uv run --no-sync python -m goalx_backend.cli identity-audit [--out 报告.json]      # 存量逐链判定 + 非自身 srct 别名出证
uv run --no-sync python -m goalx_backend.cli identity-recompute [--out 报告.json]  # 库快照上强制全量重建，与生产逐 ID 对账（生产库零写入）
uv run --no-sync python -m goalx_backend.cli cutover-recompute --through <截至日> [--out 报告.json]  # 期末同输入隔离复算：固定输入指纹，逐键对平身份/价格/决策成员（只读 + query_only）
uv run --no-sync python -m goalx_backend.cli identity-adjudicate --queue            # 研究面人工裁决：待裁队列（只读；带足彩名单序 pool_order、方向候选 direction_candidates 与只读族 orientation_conflicts）
# 方向裁决（写）：先对外核实再落账；撤销=同 subject 同 kind 落 withdraw 并 --supersedes <旧行 id>
# 名字同向且非对称比分相符的行会被物化拒施（名字与赛果都否认换向，多为 subject 录错）：留在队列的 orientation_conflicts 族，核实后撤销那条裁决
uv run --no-sync python -m goalx_backend.cli identity-adjudicate --apply --subject <官方MatchCode> \
  --kind catalog_orientation --decision confirm --reason "<核实依据>" --evidence "<出处>" --by <人>
```

- 日账证据件 `<语料根>/reports/batch5-observe/<封账日>.json`：08:50 出北京**昨日**的账；五道日门任一非零或缺证据即不绿，晨检项 32 读它（项 33 读供应链水位）。
- 日账 `runs` 段（v4）逐拍列出：计划时刻、实际时刻、结果类别（`success_zero_new` / `built_with_new` / `built` / `deferred` / `failed` / `missed`，定拍级另有 `recovered`）、读/新增计数、`reads_unknown`。**成功零新增须有读有证**（建成 ∧ 零新增 ∧ 读数 > 0）；建成而读数未知或为 0 的只记 `built` 并标 `reads_unknown`——绿/非绿判定不变。计数取自发布账 `inputs` 的 `reads`/`new`（约定前的旧行按未知读）。版本升级后旧版日账照常读回但**不计绿**，结案窗从首个新版日重新起算。
- `cutover-recompute`（**只读**）：截至 `--through`（北京时须已结束）取决策成员——基准冻结行、冻结决策、已购纸面注——按各自决策时刻重取身份、价格、可购状态与结算，逐键与账上比；同时钉住此刻各输入版本（发布账、运行库 schema、盘上 `_meta`、冻结规则版本），键记录的输入版本与之不同即 `drifted_inputs`。三层（身份/价格/决策）各有 对平/不符/无法复算 计数，不符键两侧值并列。`members_matched`=三层无不符无无法复算且无漂移无降级；`status` 另要求 `not_recomputed` 为空——策略查询、训练/回测、特征/标签版本、漏斗估值目前没有可复用的隔离重建入口，常驻缺口，所以**生产上 `status` 恒为 `unresolved`**，看 `members_matched` 与逐层计数。身份面的隔离重建复用最近一份 `identity-recompute` 报告（先跑它）。**结案门未接入本报告**。
- `identity-audit --apply`（**写**）：先按当前可信别名全量重解析 + 独立结算核验，再出报告。本板上线后跑一次——旧的自动 `srct` 别名不再参与匹配，别名依赖的链降为候选；按报告 `disputed` / `unverified` 清单人工裁决，核实无误的经 `set-alias` 晋升为 manual 别名。**2026-11-27 已跑**：445 链 = 340 确认 / 97 别名依赖 / 8 无比分 / 0 冲突；43 条非自身 `srct` 别名里 17 条有链在用且独立结算相符，已晋升，其余 26 条当前无链使用、未晋升（报告：`docs/plans/srct-identity-followup-20261126/identity-audit-20261127.json`）。读数注意：上面那份报告出在审计修复之前——97 条里有 25 条是**在售场**（库里证据是字面双侧），当时审计的重解析只看已物化的历史全集、看不到当期班，把它们记进了「别名依赖」桶，真正的别名依赖是 72 条。现在 `identity-audit`（只读路径也是）与生产同步读同一份当期班行、用同一份在售判据：在售窗内（竞彩业务日=当期 ±1 天）且开球差 ≤10 分钟的在售链重解析成功、归「确认」；库里按字面名确认、但按当前输入复现不出的已确认链单列 `live_unresolved`（当期班查不到 / 另指 / 开球越界，或已物化全集里出现了同名场——另指 `other_sid`、多候选 `ambiguous_candidates`；**不以在售窗为条件**，业务日滑出当期 ±1 天的也在内）——只读路径的过渡读数：按当前输入，下一拍 `mapping_sync` 或 `--apply` 就会撤链、改指或落歧义候选，不用人工处置，也不进「别名依赖」桶；`corroborated` 只剩别名依赖的链。当期班读不到时 `degraded=1`，在售链的读数（「确认」与 `live_unresolved` 两桶）不作数。`manual` 桶只含人工链（`method='manual'`）：歧义行（`sid` 为空）归 `ambiguous`；语料桥缺席时、或桥在而已物化全集读成空而库里有依赖它的链时（与 `mapping_sync` 同一判据：这种空读不可信，同步那一拍整次零动作，不撤链不改指；同样 `degraded=1`）没重解析的非人工链单列 `not_rechecked`——只表示没复核，不是待人工裁决的 `unverified`，整份读数不作数。同一次 `--apply` 里随车的独立结算核验对全集读空同样只报数不写（`applied.evidence.degraded` 与 `applied.sync.degraded` 是同一条原因）：已存的核对与拒绝标记原样保留，不拿一次空读刷成「无比分」，等全集回来后的下一次核验再核。生产的 `draw-results-sync` 同此：结果里 `links.degraded` 与 `link_evidence.degraded` 是同一条原因（核验那头桥缺席时是 `duck_con unavailable`，与全集读空可区分）。
- `identity-recompute --isolate`（**写**，显式运维动作）：把「发布为已确认、复算不再确认或另指」的运行面链降回候选并留版本事件；研究面差异只在报告里具名。复算里有任何一面没真算（降级：如 universe 读空、Bronze 缺席、当期班库/表缺席——复算对语料树只读，不再建库建表，读不到时当期班按未知处理，**只有快照里真有在售窗内（竞彩业务日=当期 ±1 天）、全集零命中的场**时才具名 `run_face: live_rows unavailable`，那一拍对这些场零动作；没有这样的场就不降级、照常对账）时既不判对平也不隔离，报告与 CLI 摘要的 `degraded` 具名原因，结案门同样不开。**只在静默窗内跑 `--isolate`**：复算读的是**当下**的语料输入——输入在生产的上一拍（`mapping_sync` 每 30 分钟）之后又变了，正确的生产链也会显示成差异并被降回候选（下一拍才重新确认）。所以等 `mapping_sync` 那一拍跑完、且没有 silver/gold 重建在跑时再执行；报告未对平而 `degraded` 为空时，先看差异是不是输入漂移。
报告落同目录 `recompute-<截至日>.json`，**最近一份未对平则结案门不开**（修正后连续窗重新起算）；降回的链在下一拍全量同步时按当前证据重新解析。
- 方向裁决 `identity-adjudicate --apply --kind catalog_orientation`（**写**，研究库 v12）：竞彩官方载荷里名字字段偶与赔率/赛果帧反序的场，名字判不出换向，只显形为「名字同向 × 比分反向」的冲突——在 `--queue` 的结算冲突族里带 `mirrored_score` 旗。它也可能是**行政改判**（场上结果 vs 判罚结果），所以**先对外核实**再落账。**足彩官方名单序 = 竞彩帧序，是方向裁决的第一来源**：`--queue` 的结算冲突族每条带 `pool_order`（`same` / `reversed` / `ambiguous` / `other` / `absent`），`reversed` 且未裁的已链场另列 `direction_candidates`（比分对称、只有名单序才显形的场也在内）——这是只读证据，不自动换向；不在名单或名字比不上的场仍无此证据。对象须是身份面里已链的官方 ID；名字同向且同比分相符的行，裁决与行自身证据矛盾、不施加（留 `orientation_conflict`）——这类行留在 `--queue` 的只读族 `orientation_conflicts` 里，不会「裁了就消失」，核实后撤销那条裁决。下一拍身份定拍随指纹重建并按换向归一。**已落账（2026-11-27，账行 1423–1427，`decided_by=agent-corrective`，用户批准）**：1024339、1026099、1027027、1027133、1026306（依据：`docs/plans/srct-identity-followup-20261126/offline-recompute-20261127.md`「裁决取证」；这 5 场不进 HHAD Gold 面，落账的作用是恢复研究面标注、清掉待裁队列里的假冲突）。83544（2016 亚冠）是**行政改判**冲突，不落方向裁决。
- **部署前只读核对**（研究库 v12 要重建裁决表 `jc_identity_adjudications`；任一不满足时 v12 在任何 DDL 之前具名报错并回滚，但之后每次打开研究库都会重试失败）：

  ```bash
  sqlite3 "file:data/goalx-research.db?mode=ro&immutable=1" "PRAGMA foreign_key_check(jc_identity_adjudications); SELECT type, name FROM sqlite_master WHERE tbl_name='jc_identity_adjudications' AND type IN ('index','trigger'); SELECT name FROM sqlite_master WHERE type='view' AND sql LIKE '%jc_identity_adjudications%';"
  ```

  期望：外键检查为空；对象恰为 `idx_adjudications_subject` 与 `jc_identity_adjudications_no_update` / `jc_identity_adjudications_no_delete`；视图为空。（2026-11-27 生产实测即此状态，账 1,422 行；同日 v12 已落，账 1,427 行。）`immutable=1` 不读 WAL：库没被任何进程打开（无 `-wal`/`-shm`）时，裸 `mode=ro` 会报 `unable to open database file (14)`——本核对在停栈后跑，正是没有写入者的场景。

## 4. 数据源（2026-11-06 现状）

| 源 | 用途 | 配置（`GOALX_` 前缀 env / .env） | 状态 |
|---|---|---|---|
| sporttery calculator/uniform 族 | 竞彩报价/销售状态/单固 + 赛果落事实主链（官方 void 兜底） | `sporttery_calculator_url` 等 | 常规自动 |
| **源T 六端点**（语料主链） | 国际书商赔率轨迹/赛果/xG/阵容：夜间批量回填+当期采集+silver 物化+gold；欧赔共识与 CLV 收盘锚（cid177）全走此链 | 语料树 `GOALX_CORPUS_ROOT`（repo 外 `~/goalx-data/`） | srct-night/srct-shift/srct-remat/gold-rebuild 四项自动 |
| 官方开奖 | 唯一事实源 | — | UI/API 人工录入，更正必带原因 |
| 体彩官方（传统足彩） | 彩池期次/对阵/上期彩果（2026-09 起官方源） | — | 每日三次快照，自动 |
| 官方彩池销量/滚存 | 无自动源 | — | AI 代采（见 §8） |
| 卫报 open platform | 新闻语料（football 段 ~20 万篇） | `guardian_api_key`（免费 500 请求/日） | 每日 09:40 快照 |
| Understat | xG 特征（五大当前季） | — | 每日 09:20 快照 |
| Clubelo | Elo 评级 | — | 每日 09:10 快照 |
| football-data.co.uk | 五大+N1 历史底座（PSC/AvgC 收盘价） | `fd_base_url` | 周一 06:10 幂等重导 |
| 伤停情报源（formation 页族） | 情报采集（伤停） | — | 每日两次 |
| GLM（智谱） | scout 三项/追问/融合 | LLM 订阅 | 熔断三级 60/80/95% |
| The Odds API | ~~欧赔聚合~~ **停采备用**（2026-09-25 裁决：国际赔率全走源T；读侧旧命名空间仅历史行） | `odds_api_key` | 已停用任务 `eu-odds-closing`，不服务 |
| 源B（欧指变化）/PropLine | ~~时序/互备~~ **停采备用**（2026-09-26 终局） | — | 已停用任务 `srcb-collect`，历史语料留档 |

数据资产与备份见 §9（语料树/研究库/模型工件的配对关系）。

## 5. 运维 API 端点（127.0.0.1:8000，前缀 `/api/v1`）

| 端点 | 方法 | 用途 |
|---|---|---|
| `/draw-sync/run` · `/draw-sync/status` | POST/GET | 赛果手动触发与状态（UI=投注页"立即同步"按钮） |
| `/pool-sync/run` · `/pool-sync/status` | POST/GET | 彩池手动触发与状态 |
| `/draw-results` · `/draw-results/preview` | POST | 开奖人工录入 / 改动前影响预览（更正必填原因，原子重算+冲正） |
| `/settlements/run` | POST | 手动触发结算批跑 |
| `/pool-states` | POST | AI 代采导入：官方彩池销量/滚存 |
| `/fixtures/{id}/join` | POST | 人工映射欧赔事件（自动 join 失配时兜底） |
| `/stake-advice` | POST | 仓位建议（纸面 flat / 真金 ¼Kelly 封顶 1–5%） |
| `/bankroll` · `/bankroll/deposits` | GET/POST | 资金池状态 / 入金登记 |
| `/fixtures/today` · `/fixtures/{id}/research` 等 | GET | 今日/研究/玩法/池数据查询 |

完整契约：`contracts/openapi/v1.json`（单一事实源，改 API 后走 `task contract-export` → `contract-codegen`）。

## 6. 日常操作（UI 视角，http://localhost:5173）

纸面闭环的详细步骤见 [plans/goalx-quant/run37-runbook.md](plans/goalx-quant/run37-runbook.md)。摘要：

1. **总览页** `/`：分诊台，看今日待办与资金快照。
2. **场次页** `/fixtures`（今天起 3 天）→ 点进**单场研究页**：多 book 赔率、我方概率、资格判定与拒绝原因。
3. **玩法页** `/markets/had`（胜平负，EV×置信排序）、`/markets/goals`（进球，比分矩阵推导）、`/markets/pool`（14场/任9，期次切换+三档额度）、`/markets/pool4`（四场进球）。
4. **投注页** `/bets`：建议→锁定→开奖导入→结算→复盘。赛果同步面板可"立即同步"兜底；异常场次进待人工清单，人工录入保留。
5. **历史/验证/资金**：已结算统计、前瞻验证口径、真金账。

指标判读提示：EV 是市场共识的诊断量不是机会信号；红涨绿跌；|EV|≥5% 标偏差。术语见页面内词典 tooltip（`lib/glossary.ts`）。

## 7. 故障排查与已知坑

| 症状 | 原因与处置 |
|---|---|
| 定时任务 0 触发 | serve 单进程无 scheduler。必须 `task serve-schedules`（server+serve 两进程）。 |
| CLI 空跑（如 reprocess 全 0） | 从子目录跑了；`data/` 路径相对 cwd。从仓库根跑。 |
| API 500 `no such table` | 拉新代码后没迁移；`task db-migrate`。 |
| 欧赔采集抛 CreditBudgetExceeded | 日/月 credit 护栏生效，属预期；等窗口或核对 `cost_ledger`。 |
| pre-push 钩子 BlockingIOError | pre-commit 大文件 I/O bug；`git push --no-verify` 后靠 CI 同样扫描兜底。 |
| e2e "死后端降级"用例失败 | 该用例要求本机 8000 端口无后端；跑全门禁前停 API server。 |
| playwright 报浏览器不存在 | 版本错配；仓库用 1.62（浏览器 build 1234），脚本指定 `executablePath` 或 `bun x playwright install chromium`。 |
| 彩池/赛果源不可达 | 赛果链三级降级：源T silver 缺席→uniform 官方族兜底→AI 代采（§8）→页面骨架态（如实呈现，不伪造）。 |
| 页面数据与调度日志不一致 | 先看同步状态端点（`/draw-sync/status`、`/pool-sync/status`）再下结论；快照 append-only，重跑幂等。 |

## 8. AI 代采（最差情况兜底）

适用：源直连不可达，或无自动源的数据（官方彩池销量/滚存）。由用户发令发起，agent 用浏览器读取后结构化入库：

- 官方彩池销量/滚存 → `POST /api/v1/pool-states`（唯一为代采暴露的写入口）。
- 赛果兜底 → `POST /api/v1/draw-results`（与人工录入同通道，来源字段如实标注）。
- 原则：不改源时间、不用演示数据冒充实采；原始页面快照随证据归档到 `data/observations/`。

## 9. 数据与备份

| 路径 | 内容 | 备份策略 |
|---|---|---|
| `data/goalx.db` | 全部业务数据（SQLite WAL） | 定期冷拷贝：`sqlite3 data/goalx.db ".backup '<目标>'"`（在线一致性快照，不停写） |
| `data/goalx-research.db` | 研究库（backtest runs/predictions/metrics，2026-10 起 23 run / 53 万 predictions） | 同上 `.backup`；run 不可重取（对应代码版本已演进），随库备份 |
| `data/observations/` | 原始响应 gzip + 哈希（append-only 证据，可重放） | 随库备份；丢失后不可再生成 |
| `data/models/` | DC 模型工件（基准+bootstrap）——**对应历史研究 run 的冻结模型产物**：run 重放要求与 predictions 配对的当时模型工件 | 冷拷贝归档；重建（`train-models`）产出的是新工件，不能替代历史 run 的配对证据 |
| `~/goalx-data/checkpoint.db` | corpus 台账（raw_artifacts sha 索引 + 夜间批量/采集状态） | 冷拷贝（128M+）；与 raw 树配对——台账在而文件缺=对账面破洞 |
| `~/goalx-data/raw/` | corpus 原始证据树（7.6G+，gzip per-artifact） | 全量冷拷贝（外置盘/异地优先——语料积累数月，采集成本不可重取）；最小集=checkpoint.db + 所需数据集目录 |

**恢复演练记录**：2026-11-04 空目录演练一次全过（备份快照→空目录恢复→三读验证：账目可开 v41 / 研究 run #23 可读 / bfdata 原始证据 gzip 解压+sha 对账 PASS），记录页 [report-audit-20261104/run-acceptance.md](plans/report-audit-20261104/run-acceptance.md)。
演练脚注：`read_raw/verify_raw` 的 `ext` 参数须与采集时写入的扩展名一致（如 bfdata 是 `.js`）——台账不存 ext，恢复读取按数据集约定传参。

关键不变量：开奖结果唯一事实源、更正原子重算+冲正、快照/运行记录 append-only（库内触发器强制）、金额为浮点元记账（真金流水以账务核查兜底）。

## 10. 验收与监控

- 合格销售日按 run-protocol-v1 口径累计，人工介入记录在 [plans/goalx-quant/run37-report.md](plans/goalx-quant/run37-report.md)。
- 日常看三处：Prefect UI（run 成功/失败）、验证页（前瞻 skill 曲线）、资金页（真金流水）。
- 改口径前先读协议 v1："启动后不因结果改口径"。
