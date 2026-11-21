# srct-identity-repair 批 4+5 报告：恢复已采数据及最近水位 + 切换并观测

2026-11-22。Spec [§二 批 4/批 5](spec.md) · 票据 [05](../../../.scratch/srct-identity-repair-20261121/issues/05-batch4-restore-watermarks.md)/[06](../../../.scratch/srct-identity-repair-20261121/issues/06-batch5-cutover-observe.md)。

## 交付面

| 件 | 落点 | 说明 |
|---|---|---|
| 五玩法 Silver 物化 | `data/ingest/jc_silver.py`（v2） | CRS 31 档/HAFU 9 档长格式并入 `jc_sp_change_event`（事件流语义不变，门④记账扩五玩法）；档位键单一事实源上移 `markets.py`（全仓词汇层） |
| 五玩法覆盖对账口 | `jc_silver.sp_coverage_report` + CLI `srct-restore-audit` | bronze 非空面 × silver 物化面逐组差（审计基线 646/675/675/72,193/72,075 引用锚随行） |
| Understat 离线具名 | `data/ingest/understat.py` + 迁移 v72 | `source_offline` 与 `fetch_failed` 分立记账（台账 seasons 逐联赛可甄别；failed 列语义不变） |
| 恢复对账证据件 | `data/restore_audit.py` + CLI `srct-restore-audit` | 四面只读复算（五玩法/首发/Elo/Understat），恢复前后各跑一次即前后差 |
| 在售发现接线 | `tasks.identity_reconcile_run` + DatasetSpec `identity-reconcile`（08:15/13:15） | day_catalog 重建→目录面物化→运行侧佐证核→一致性（spec story 6：新销售场当日进待核队列；指纹 noop 零写入；silver 构建锁让位 deferred） |
| 读口版本化切换 | `jc_hhad_features.load_bridge_links`（`jc_hhad_gold_v2`） | v1 桥冻结退役（面保留不再重建）；读口切 `jc_srct_catalog`（面 v4）：strict 闸+tier 惯例+终态闸，**manual_adjudicated 恒可（盖过 mismatch/unsettled/strict/岁组，仍剔 cancel）** |
| 运行侧佐证闸 | `mapping.srct_sid_for_fixture_strict` + `verify_link_evidence` | 单侧推导链（kickoff_exact）须结算比分佐证才入严格消费（CLV/今日页已切）；佐证核随定拍重核（链面被 sync 覆写） |
| 人工裁决通道 | 研究库 v9 `jc_identity_adjudications` + CLI `identity-adjudicate` | append-only（修订=新行 supersedes）；`catalog_link` 裁决随指纹重建入面（withdraw→miss / force_link→manual 恒 strict）；待裁队列出证在案 |
| 观测面（结案门） | `tasks.identity_observe_run` + DatasetSpec `identity-observe`（08:50）+ 晨检项 32 | 每日证据件 `reports/batch5-observe/{业务日}.json`：三道日门+队列账+连续绿窗计数 |

## 一、批 4 恢复账（spec 验收四线）

恢复序列（零网络，全部现有重建路径）：`jc-silver` → `srct-market` → `elo-build` → `gold-build`；Understat 活体诊断后按外部缺档具名。逐面对账（证据件 restore-before/after.json）：

| 面 | before（=审计基线+corpus 增量） | after | 判读 |
|---|---|---|---|
| HAD silver 缺口 | bronze_only **656**（审计 646+10 新增） | **0** | 新区间恢复 |
| HHAD/TTG silver 缺口 | 各 **686**（审计 675+11） | **0** | 同上 |
| CRS（原未物化） | silver **0** 场 / bronze_only **72,204**（审计 72,193） | **72,204 场全物化**（事件 3,155,470） | 整市接入 |
| HAFU（原未物化） | silver **0** 场 / bronze_only **72,086**（审计 72,075） | **72,086 场全物化**（事件 1,161,548） | 整市接入 |
| 完整首发差 | silver 完整 XI **19,044**（bronze 44,023，差 **24,979**） | **44,024**（差 4） | 恢复 24,975；残 4=重建窗口与夜班并发的晚完场行（§三注记） |
| Elo 断供 | 面行 48,561 / universe 缺 **678** | **49,239 / 缺 0** | 按时间顺序全量重算 |
| 双初始 1500 | 204 场 | 204 场 | 结构性双新队（非断供伪迹——恢复后维持，与水位无关） |

五玩法物化总账：72,207 场、事件 5,973,292（had 295,817/hhad 303,649/ttg 1,056,808/crs 3,155,470/hafu 1,161,548）、心跳 2,392,943、**门④ unexplained_gap=0**、坏时间行 0；Silver 版本 `silver_jc_sp_v2`（单 parquet 22.9MB）。

**Understat 连续 17 次失败逐个具名（外部缺档，不可重建）**：活体诊断坐实——getLeagueData 全五联赛返回 HTTP 200 首页维护页（`<!DOCTYPE html>`，正文 "We will come back soon"，暖会话无 PHPSESSID），源站 2026-11-02 起停机（run 30-46 共 17 次全此形态；批内补跑 run 47 起以 `source_offline` 逐联赛具名）。**最后成功日 2026-11-01**（run 29，1,752 场）；受影响=其后五大联赛已赛 **77 场**（源T 补位/留空如面）。恢复条件=源站复活（每日 09:20 定拍自愈重试，恢复即续采）——不降门槛、不换源（spec Out of Scope）。

**不可重建字段账**：understat 新增 xG（77 场五联赛）如上；match_analysis 面因全量重建内存约束未刷新（§三事故 2，非验收面、消费面窄）；其余各面全部按可用输入恢复。

## 二、批 5 切换与读口

- **读口版本化**：`load_bridge_links` 切 `jc_srct_catalog`（面 `jc_srct_catalog_v4`——v4=裁决通道消费并入口径）；hhad gold 版本 `jc_hhad_gold_v2`，meta 记 `bridge_face` 版本链。v1 桥（v7 三表）冻结退役：2026-11-15 面保留作历史物证，不再重建，`jc-srct-identity` CLI 转取证工具。
- **切换后 hhad 面**：准入 linked 67,862 → 入口 49,523（mismatch 24/unsettled 370/tier3 17,933/strict 12 剔除）→ 金面 **22,589 行**（v1 桥 22,442——全联赛身份恢复的覆盖增益 +147）；jc_single 225。
- **对平复算（隔离重跑，冻结基线对照）**：unchanged_linked **29,943**（基线链全保留）、newly_confirmed 37,919、reason_changed 9、撤回 0、sid 翻向 0；运行面一致性 **336/336 同 sid 零冲突**。
- **运行侧佐证闸同车**：现产 run 链 394 条全为双侧名直链（kickoff_exact 0 条）——闸为 fail-closed 前置（未来单侧链须 `meta.score_check=ok`——draw_results×fixture_universe 佐证，定拍重核）；CLV 锚与今日页 eu_basis 已切 strict 读口。
- **人工裁决通道**：研究库 v9 append-only 账（五族×四裁定，修订=supersedes 链）；**待裁队列出证**：结算真冲突 **24**（含行政判罚 1000832 维罗纳–罗马）、双挂 **23**（含 spec 钉 1130588=80817 无效/80932 3–1）、金侧 **3**（xG 1915276/2995512 + 漏排 2233252）——队列在 `identity-adjudicate --queue`，裁定落账即随指纹入面；发布负责人=用户。
- **观测面（结案门）**：每日 08:50 证据件（gold 08:40 后、晨检 09:05 前；晨检项 32 红绿挂三道日门）。**Day 0（2026-11-22）三门全绿**：新 ID 处置差额 **0**（分母=bronze 72,207 − 面 72,207 − skipped 0）、已结算未佐证单侧链 **0**、常规 Odds API 外呼 **0**；队列账 24/23/3。**7 连续完整自然日窗口自合并重启起算**（见 §四）。

## 三、运维与事故注记

- **无需重启即生效部分**：v72/v9 迁移、五玩法面、Elo/Gold 恢复、understat 具名——生产当日已应用；**identity-reconcile/identity-observe 两个新 deployment 需 serve 栈重启注册**（合并后执行）。
- **事故 1（v72 首跑半程）**：INSERT 搬迁引用 `league_name` 而生产 `source_coverage` 是 v14 前窄形（CREATE IF NOT EXISTS 未补列）——v72 未达账（bookkeeping 未写）即修：按现存列形适配（窄形落 NULL）+ 失败残表清场 + 回归测试（窄形/宽形/残表三态）。「未应用迁移可改、已应用永不回改」边界再证。
- **事故 2（srct-market 全量 OOM）**：`srct-market` 全量重建在 match_analysis 段被 SIGKILL（exit 137，内存余量耗尽——全量 remat 同族）；**批 4 验收面（market_quote/match_detail）在终止前已完整落盘**，match_analysis 维持 10-08 旧面（非验收面，消费面窄；下次全量或安静盒收敛）。死锁残局：silver_build_lock 留死 pid 行（过期判据纯时龄 6h），手工核验 pid 已死后释放——**坑留档：锁 takeover 无 pid 活性检查**。
- **事故 3（编辑竞态自噬）**：批 5 运维链与代码修正在同一工作树并发——reconcile 进程重导入中途态代码崩于 `kind=` 签名（serve 栈「每 flow run 重导工作树」坑的 CLI 版）；重跑收敛。教训：运维链起跑后冻结编辑，或链内进程隔离。
- 首发差残 4 行：重建读窗与 01:00 夜班并发的新完场行（night shift appends晚于构建读位）——诚实留档，下次 `srct-market` 收敛。

## 四、遗留与移交

- **7 自然日连续观测窗口未闭**（结案门）：自 serve 栈重启（两 deployment 注册）起算，需覆盖完整周末+至少一场新售赛事走完 发现→链接→合格数据→确认终场 全生命周期；期末隔离全量复算对齐（`srct-identity-reconcile --baseline` 重跑）后结案。逐日证据件在 `~/goalx-data/reports/batch5-observe/`。
- **待裁清单（用户裁定）**：24 真冲突族 + 23 双挂（8 例复核族在其中）+ 2 待裁 xG + 2233252 漏排——`identity-adjudicate --queue` 出证；裁定示例：`identity-adjudicate --subject 80817 --kind catalog_link --decision withdraw --reason … --evidence … --by chevy --apply`。
- Understat 源站复活即自愈（09:20 定拍）；复活前 77 场五联赛 xG 缺档具名。
- match_analysis 面水位（10-08）+ 首发残 4 行：下次 `srct-market` 全量收敛（内存约束建议安静盒或分面重建，独立小票可开）。

## 证据

| 件 | 定位 | SHA-256 前缀 |
|---|---|---|
| 恢复前后对账（四面） | [evidence/restore-before.json](evidence/restore-before.json) / [restore-after.json](evidence/restore-after.json) | `1d5de08f903749da…` / `526ae99e99968e70…` |
| 批 5 对平复算（面 v4） | [evidence/reconcile-batch45.json](evidence/reconcile-batch45.json) | `db7b6c31729fd4a0…` |
| 待裁队列出证 | [evidence/adjudication-queue-batch45.json](evidence/adjudication-queue-batch45.json) | `287ebb6ee91f3d25…` |
| 观测 Day 0 | `~/goalx-data/reports/batch5-observe/2026-11-22.json` | 三门全绿 |

## 评审记录

**内嵌 code-review（Spec + Standards 两轴，2026-11-22）**：

- Standards：一条硬伤——jc_overround（evaluation）import data.ingest.jc 违反 importlinter 分层（ingest 在 evaluation 之上）——修：档位键上移 `markets.py`（词汇层，全仓可 import），jc.py 再出口，lint-imports 复核绿。判断项修四：观测证据路径双写出点收敛 `batch5_observe_path` 单一出处、裁决词汇常量化（CLI choices 同源）、`verify_link_evidence` 逐行 sid 重复点查并入首查、`load_active_adjudications` 魔法列位常量（既有 `_face_row` 契约注记沿用）。不修记档：三类 parquet+meta 读形微重复（各面列集不同）、`XG_PENDING_SUBJECTS` 行数据在码（冻结基线惯例）。
- Spec：三条实质修正已落——① **manual 裁决优先级**：`force_link` 行携原 mismatch 分歧时被旧排除序挡在金面外（「人工裁决恒可」不达）——修：manual_adjudicated 前置盖过 mismatch/unsettled/strict/岁组（仍剔 cancel），测试钉死；② **日门 2 误红**：未佐证计数把未结算场也算进去（常态红）——修：只计已结算而佐证未达 ok 的链，pending 单列；③ **日门 1 分母**：bronze 全量 − 面行未扣装载器合法跳过行——修：`catalog_disposal_counts`（面行+skipped 构建账）为分母。记档不修：批 4「恢复」本体是运维序列（CLI 重物化）非 diff 可见——报告 §一 即恢复证据；7 日窗口/期末复算是时间门非代码面（§四）。
- correctness-review（第三轴，2026-11-22）：一 error 四 warning 一 info **全修+回归钉死**——
  - **F1（error，佐证被覆写）**：`_record_linked` 每轮 sync 整体重写 meta，`verify_link_evidence` 的 `score_check` 只在 08:15/13:15 落——晚间 draw_results_sync 每 30 分钟重解在售窗场次会抹掉已核标注，strict 读口（今日页 eu_basis/CLV 锚）整夜返 None 而日门照绿。修：`_carry_score_check`——同 sid 重解保留佐证（sid 变更才作废），回归钉死「verify 后重跑 sync 同链 strict 仍放行」。
  - **F2（队列跨命名空间摘除）**：金侧 sid 与 JC 场号数字撞号时，一族裁定静默摘掉他族复核项。修：`decided(subject, *kinds)` 同族（或 catalog_link 共解）才摘除。
  - **F3（修订链良构）**：`supersedes` 不校验目标行 subject/kind——跨族取代可无声摘除生效覆写。修：落账时校验同 subject 同 kind，违例 ValueError。
  - **F4（NULL meta 崩读口）**：`str(None)` 假 `"{}"` 守卫对 SQL NULL 失效。修：真值判后再 loads（strict 读口/核验两处）。
  - **F5（视图刷新无护栏）**：gold correctness F3 同族复发——API 只读连接持锁时写开库 IOException 丢整个定拍槽。修：同款三重试+跳过记账（`duckdb_views` 字段留痕），面物化照跑。
  - **F6（负差额读绿）**：bronze 缺席时处置差额为负而晨检只红 `>0`——恰在数据丢失灾难上读绿。修：晨检改 `!=0`，负差额红。
  - **F7（info，no-op 计数）**：无 sid 的 force_link 计入 `adjudicated_rows` 且 CLI 静默落账。修：只计实际改行 + CLI 拒绝无 sid 的 force_link。
  - 探针干净面：v72 窄形搬迁/门④记账/空面守卫、目录 DELETE+INSERT 单事务+降级保面、裁决锚先取（宁重建不陈旧 noop）、append-only 触发器、北京日回扫无 DST。

复算命令（repo 根）：`uv run --project apps/backend python -m goalx_backend.cli srct-restore-audit [--out …]`；`… srct-identity-reconcile --baseline .scratch/srct-identity-repair-20261121/evidence/official-identity-baseline.jsonl.gz --out …`；`… identity-adjudicate --queue`；`… identity-observe`。
