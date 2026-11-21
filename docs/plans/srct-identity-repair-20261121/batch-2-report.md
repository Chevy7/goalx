# 批 2 报告：区分赛中、终场和官方玩法

日期：2026-11-21。Spec：[spec.md §二 批 2](spec.md)。票据：`.scratch/srct-identity-repair-20261121/issues/03`。
面版本：`jc_srct_catalog_v3`（终态闸口径变更递增）。

## 交付面

| 件 | 落点 | 说明 |
|---|---|---|
| 终态闸（结算证据谓词） | `data/jc_srct_identity.py` `jc_result_published` + `_score_check` | 数字比分**必须带开奖组合佐证**（matchResultList 任一 combination）才判 ok/mismatch；无佐证=赛中动态截面判 **unsettled**。无效场次/取消状态串仍 unavailable（终态-退款族不经比分） |
| h8/超抽面同门 | `evaluation/h8_drift.py` `_parse_jc_terminal` | 十年自包含面拒收赛中截面行，覆盖账新增 `n_unsettled`（h8 漂移周读与 jc_overround 同入口收敛） |
| 结算补拍 | `data/ingest/jc_shift.py`（settle 趟）+ checkpoint 列 `settled`/`settle_tries` | 收口拍 30min 抓的是赛中截面——开球+3h 起按日补拍终态版（`{mid}@settle-{date}` 键，一日一拍、≤10 次成功拍、≤14 天窗），见组合即停；网络态失败不烧次数（三轴 Spec 修正）；裸键已结算只读标记零请求 |
| 四节证据 | `data/jc_settlement.py` + CLI `jc-settlement-audit`；[evidence/settlement-batch2.json](evidence/settlement-batch2.json) | 170 复现 / 88 另表 / 24 真冲突 / 23 双挂（§一–§四） |
| GOALS4 治愈 | `ingest/zucai_official.py`（游戏号身份闸+face 键跳过判据+治愈通道）+ CLI `zucai-goals4-heal`；原证 22 份 [evidence/goals4-v2/](evidence/goals4-v2/) | 逐期核 game=94/期号/4 场/奖级；`_has_official_state` 改按本市场 face 键（jqc）判——22 期错键不再被永久绕开 |
| HTFT6 日精度 | migrations **v68**（`pool_states.published_date` 列 + 存量 CST 零点行治愈）+ 解析器 `_cst_publish_date_or_utc` | 开奖时刻只有日精度 → 不造时刻（published_at NULL + 北京日历日入 published_date） |
| 隔离登记 | migrations **v69** `pool_state_quarantine` + `data/pool.py` 登记口 | 「无法取得原证则隔离」的机器可读落点；resolved_at 留解除位（不直接关闭） |
| v3 面重跑 | CLI `srct-identity-reconcile`；[evidence/reconcile-batch2.json](evidence/reconcile-batch2.json) | 终态闸后的面终态与安全底线复验（§五） |

## 一、170 早收口冲突逐场有去向

**根因**（audit-controls）：收口拍在开球后 30 分钟抓响应（SP 冻结于停售故收口本身合法），但该响应的 `sectionsNo999` 是赛中动态比分、`matchResultList` 为空——把整个响应当终态即污染标签。

**复现口径**（`jc-settlement-audit` finalize 段，运行库 DrawResult × JC 末版 bronze）：审计冻结晨读 681→659→653→**170**；本批收口时现读 681→667（DrawResult 侧随运行库增长）→非作废可解析 662→与正式标签不一致 **108 例**（`audit_frozen_conflicts=170` 常量并排留档防漂移误读），108/108 缺开奖组合、108/108 开球后 ≤120 分钟抓取，去向全部 `in_play_snapshot`（赛中截面非终态——正式标签以 DrawResult/uniform 为准，身份侧以 unsettled 呈现）。作废 2 行与缺 bronze 证据 0 行分列（void/refund 终态不入冲突链）；退款/无效场次在证据行以 `terminal_status` 单列（spec「退款状态单列」）。逐场明细（快照比分/官方比分/抓取时距/结算佐证）在 evidence items。

170→108 的差 62 例**不是口径漂移**：本批代码进树后 serve 栈的当期班已开始跑结算补拍——62 场在审计后数小时内补拍到终态版（末版转 settled 且比分与 DrawResult 一致），冲突自然消解。审计冻结数 170 在批 1 报告与本报告注记双留档。

## 二、88 桥冲突按 86 中途截面 + 2 行政判罚另表核对

冻结基线 88 例（linked×mismatch）逐例另表（bridge 段），族分布：

| 族 | 数 | 判读 |
|---|---:|---|
| in_play_mid_capture | **62** | 终态仍未采集——**非身份冲突**。抓取时距 30.0→60.6 分钟（审计窗 30.0→62.6 的现存子集）；终态闸后 new_score_check=unsettled |
| settled_agree | **24** | 结算补拍落地后与源T 终场一致（score_check=ok）——中途截面已被证为真 |
| admin_judgment | **2** | 维罗纳–罗马（JC 1000832，竞彩 0:0 vs 判罚 3:0）与萨索洛–佩斯卡拉（JC 83809，2:1 vs 0:3）——竞彩结算与体育判罚**各自为真**（CONI/FIGC 裁决可溯源，见 audit-corpus） |
| settled_conflict_review | 0 | —— |

**86=62+24 恰等**；交叉账 DrawResult×源T 终场 **61/61 一致**（audit-corpus 口径复现）。行政判罚两例按 spec「保留各自事实」保留 mismatch（有结算佐证的真分歧），不做任何一侧覆盖。

## 三、终态闸后的真冲突 24 例（单列复核面）

有开奖佐证且与源T 终场不一致 = 真分歧（settled_mismatches 段）：**2 行政判罚 + 22 复核族**。22 例形态：杯赛/友谊赛为主（日天皇杯 3、解放者杯 2、俱乐部赛 3、各国杯赛 4、美职 2、世预赛 2、女足奥运 1、意甲行政 1 之外余量），与「竞彩 90 分钟结算 vs 源T 含加时/判罚终场」的口径差家族一致；其中 **8 例是双挂首售**（§四的 settlement_differs/pairing_differs 首链）。逐例带 JC 结算比分+源T 终场+双挂标记，移交批 5 人工裁决通道。

## 四、双挂 23 sid 逐对重售凭证（spec story 5）

| 族 | 数 | 证据规则（机器判定，规则固定） |
|---|---:|---|
| void_resale | **14** | 首售「无效场次」（无组合无数字比分）+ 重售结算 ok + 变价窗前后相接——含 spec 钉 sid 1130588（80817 无效/80932 3–1，`pin_check` 过） |
| duplicate_resale | 1 | 两售均结算同分（阿森纳–曼城 0:3/0:3，改期或更正重售） |
| settlement_differs_review | 5 | 同对阵两售结算不同分（含 77366 利物浦–曼城 1:1/3:0 等）——进复核 |
| pairing_differs_review | 3 | **首售对阵与重售不同**（西雅图/堪萨斯城互换、日本女足/澳大利亚女足）——首链经单侧推导挂上被更正场次，疑错链进复核（批 5 通道；本批不自动撤——批 1 安全底线纪律） |

两套官方菜单分别留存、按 sid 计一次比赛的口径不变；全部 23 对逐对证据（变价窗/结算/源T 目录 first_day·appearances）在 evidence dual_claims.items。

## 五、v3 面重跑与安全底线

| 项 | v2（批 1） | v3（本批） | 判读 |
|---|---:|---:|---|
| linked | 67,853 | 67,853 | 不动 |
| strict | 67,749 | **67,720**（−29） | 派生链佐证原来自赛中同分截面（假佐证）——闸后降候选 |
| candidate | 104 | 133 | 同上 +29，历史链保留、严格消费禁入 |
| score_check ok / mismatch / unsettled / unavailable | 67,576 / 220 / — / 57 | 67,403 / **24** / **370** / 56 | mismatch 220→24：196 赛中截面归 unsettled；24=真分歧（§三） |
| 基线撤回 / sid 翻向 | 0 / 0 | **0 / 0** | 安全底线不动 |
| 2025-08 复现窗 | 65/124 | **65/124** | 终态闸零波及（窗口内全部回填后置采集，均已结算） |
| 日职三钉 / 瑞典超 | 全中 / 2,044 | 全中 / 2,044 | 不动 |
| 运行面一致性 | 336/336 | **336/336** | 零冲突 |

注：unsettled 370 会随结算补拍与批 4 区间恢复持续收敛；bronze 增长不回缩已结算佐证。

## 六、GOALS4 22 期与 HTFT6 3,629 期

- **GOALS4**：22 期（26112…26133）逐期实拉 game=94 V2 原证（20/min 礼貌间隔，22 份 JSON 归档 evidence/goals4-v2/），**22/22 核验通过**（游戏号/期号/4 场对阵/jqc 奖级），治愈后 goals4 状态 **128/128 jqc 面**、错键清零、隔离表 0 行（全部取得原证，无需隔离）。入口防线：`parse_draw_info` 游戏号身份闸（game=98 响应喂 goals4 直接 ValueError——审计实证旧入口会静默吃）；`_has_official_state` 按 face 键判跳过，错键期不再被永久绕开。
- **HTFT6**：v68 治愈存量 5,357 行（三玩法全部）CST 零点假时刻 → `published_date`（北京日历日）+ `published_at` NULL；**伪赛前开奖时点（published_at ≤ sales_deadline）533 → 0**（生产库验收查询）。解析器日期精度两态分列；`settled_state_rows` 日期过滤改 COALESCE 不丢日精度行。奖级/赛果照常作事后标签，逐分逐秒可见性不再由假时刻冒充。

## 七、遗留（移交批 3-5）

- 24 真冲突的 22 例复核族 + 双挂 5+3 例复核族 → 批 5 人工裁决通道（证据齐备在 settlement-batch2.json）。
- unsettled 370：62 例 86-族残部等结算补拍次日键重试自然收敛；批 4 区间恢复补新场。
- 结算补拍当日 143 拍读回 ext bug（代码在树上先跑了一轮）：raw+bronze 已落地（面已吃到），行级 settled 旗次日首拍自愈——无数据损失，记事故注记。
- v1 桥（jc_srct_identity 三表）未重建（批 5 版本化切换前原样保留）；其 score_check 语义随共享 `_score_check` 已变，重建时自然对齐。

## 评审记录

- **三轴 review（2026-11-21）**：Standards 零硬伤（ADR-0008 属主/迁移纪律全过），判断项六处去重收口（错键推导与跳过判据共用 face 键助手、真冲突双查合一、基线位置常量、h8 赛中截面谓词单点、补拍趟闭包化、缺省列命名）；Spec 轴 S1（170 冻结常量并排留档+去向族白名单验收闸）、S2（退款/无效终态 terminal_status 单列）、C1（void 与缺 bronze 证据分列）已修。
- **correctness 轴三项**：F1（error）v1 桥 gold 准入 `load_bridge_links` 只剔 mismatch——unsettled 重分类行会穿闸入 jc_hhad_close/hhad_replay 标签面，已改 `mismatch`+`unsettled` 双剔并钉回归；F2（warning）170 验收闸三值相等是定时炸弹（已结算真冲突合法存在会让 conflicts>missing 永久红），闸改族分解语义（缺佐证族三值自洽+白名单+分解完备），within_120 只数缺佐证行；F3（info）补拍日键 has()-then-fetch 与既有四类拍同构竞态（预算串行+次数帽兜底，≤1 次重复拍/日），记档不改。
- 生产注记：批内代码进树后 serve 栈当期班即跑结算补拍（143 拍落地，62 例 170 族冲突当日消解）；首拍读回 ext 缺陷（已修）致行级 settled 旗延后一日自愈，raw/bronze 无损。

## 复算与证据

| 件 | 定位 | SHA-256 |
|---|---|---|
| v3 对平报告 | [evidence/reconcile-batch2.json](evidence/reconcile-batch2.json) | `457dae9131db2048…` |
| 四节证据（170/88/24/23 逐例） | [evidence/settlement-batch2.json](evidence/settlement-batch2.json) | `b68cb23f8315f05f…` |
| GOALS4 game=94 原证（22 份） | [evidence/goals4-v2/](evidence/goals4-v2/) | 26112 例 `e0b984f03c82e22e…` |
| 冻结基线 | evidence/official-identity-baseline.jsonl.gz（批 0） | `31b7730e…`（spec 钉值） |

复算命令（repo 根）：`uv run --project apps/backend python -m goalx_backend.cli srct-identity-reconcile --baseline … --out …`；`… jc-settlement-audit --baseline … --out …`（判读非零退出：170 三值不等/未知去向族/钉例失守/基线 88 缺失）；`… zucai-goals4-heal --evidence-dir … [--apply]`。HTFT6 验收 SQL：`SELECT count(*) FROM pool_states s JOIN pool_periods p ON p.id=s.pool_period_id WHERE s.published_at IS NOT NULL AND s.published_at<=p.sales_deadline` = 0。
