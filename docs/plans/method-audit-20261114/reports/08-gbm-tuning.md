# 08 GBM 调参证据补强报告（E-19 证据链：预注册冻结在先，跑在后）

- prereg 冻结 commit：`cbd4b66`（docs/plans/method-audit-20261114/research/08-gbm-tuning/prereg.md，
  冻结先于 run）；实现 commit：`8e4cb8a`；run 执行于实现 commit 之后。
- 判读纪律：判决词两向预冻结（prereg §3 逐字），§5 只命中其一；
  预期管理=关门更硬不是翻案希望（伞 spec Further Notes）。

## 1. 协议回顾（prereg 冻结值）

- 网格 9 配置：lr∈{0.01,0.05,0.2}×num_leaves∈{7,15,31}×min_data_in_leaf=20
  （mdl 轴预算裁格对称坍缩至轴心值；feature_fraction/bagging/seed 不动）；
- 窗内验证尾=训练池尾 20% 样本；ES(50) 上限 500 轮；选择=验证尾
  multi_logloss 最小、并列 (num_leaves, min_data_in_leaf, lr) 字典序升；
  胜出配置按 best_iteration 全池复拟合；池 <500 回退历史固定形态并计数；
- G3 判据逐字沿用（fusion.py 零改动）：α 网格 0.00–1.00 步 0.05、存活=
  α≥0.05、并列取小 α、存活率跨十年（per_year/per_era）；
- 两臂同车：参数模板=历史 run 13（t02-gbm-fuse）逐字段复刻（haircut=
  0.112769853065198、start=2016-08-01、11 联赛、isotonic+era 融合），
  唯一差异=调参 GBM 臂 model=gbm+gbm_tuning=grid，DC 对照臂 model=dc。

## 2. Run 读数（worktree 本地研究库 data/goalx-research-ma08.db，2026-11-14 gold 面）

| 臂 | run | 时长 | 预测/注 | α 均值 | α p50 | α p95 | 存活率(α≥0.05) | n_weeks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| GBM 调参（grid） | 3 | 74 min | 38316 / 3146（had-only） | 0.0241 | 0.0 | 0.1 | **0.2656** | 3900 |
| DC 对照（同车） | 1 | 9 min | 38119 / 29656 | 0.0116 | 0.0 | 0.05 | **0.1370** | 3906 |

- 调参块：tuned_weeks 3533 / fallback_weeks 624（池 <500 回退历史固定
  形态，周不跳过）；mean best_iteration=92.2；
- 分时代（α 均值）：调参 GBM psc_proxy 0.0182 / trajectory 0.0348；
  DC 0.005 / 0.0238——两臂同构：两时代都不过市场；
- **偏差如实报告（prereg §7）**：GBM 臂首跑 run=2 在 74%（28206/38119
  预测）被本执行环境后台任务 60 分钟硬限 SIGKILL（引擎文档语义：僵尸
  running 行，读面按 created_at 陈旧度识别），部分数据零复用、不进判读；
  run=3 为 nohup 脱离重跑的读数 run。总算力 ≈2.35 h（DC 9 min + 废跑
  58 min + 读数跑 74 min）≤4 h 预算。另一偏差（correctness-review F2
  补记）：prereg §5 承诺的逐周调参日志本次 run 只落了聚合面
  （config_counts/per_era/per_year），逐周行在 summary 外丢弃——历史
  不可回补（正是教训）；前瞻修已并入本批 commit（run summary gbm_tuning
  块新增 weekly_log 键，测试钉形状）。

## 3. 逐 era 选中配置表（run 3 summary gbm_tuning 块）

| 桶 | n | top 配置 (lr/nl/mdl) |
| --- | --- | --- |
| psc_proxy | 2149 | 0.01/7/20 |
| trajectory | 1383 | 0.05/7/20 |
| 全十年计数前三 | — | 0.05/7/20（1227）、0.01/7/20（1223）、0.2/7/20（713） |

- num_leaves=7（最小容量角）被选 3163/3533=**89.6%**——验证尾 logloss 几乎
  一致偏好小容量；分年 top 在 0.01/0.05 间摆动（2021–2023 与 2026 偏
  0.01，其余偏 0.05），无单配置垄断。

## 4. 对照与历史读数

- 同车对照（一等比较子，同一 2026-11-14 gold 面）：DC 臂 13.7%（§2）；
- 历史 E-19 固定超参读数（跨 gold 面参考，非同车）：GBM 融合 21.2%
  （研究库 run 13，2026-10-15 面，α 均值 0.057/p95 0.415）/ DC 17.1%
  （run 8 t02-fuse-global，2026-10-14 面，global 融合臂）——G3 判决文
  引文对；
- 描述性注记（不改判读）：调参把 α 分布从「重尾偶发大权重」改形为
  「更常留小额权重」——存活率 21.2%→26.6% 抬升，但 α 均值 0.057→0.024、
  p95 0.415→0.1、直方图尾部（α≥0.3）从 ~230 周缩到 ~6 周。调参后的
  GBM 与市场公平概率更贴近，融合层更常保留小额模型权重、从不再给大额。

## 5. 判决（命中 prereg §3 冻结判决词其一，逐字引用）

prereg §3 冻结判读规则：判「过门」iff（调参臂 p50 ≥ 0.05）或（调参臂
存活率 − DC 同车臂存活率 ≥ 10pp，恰等取过门）。读数：p50=0.0（第一
款不满足）；0.2656 − 0.1370 = 0.1286 = 12.86pp ≥ 10pp（第二款满足）
⇒ 命中方向二，冻结判决词逐字：

> **「α≥0.05 存活过门」⇒ 不自动重开家族 C，按三窗纪律另开验证票走
> L-30③ 读数。**

- E-19 条目本体零改写；家族 C 不因本结果自动重开（红线）；
- 后续动作=按三窗纪律另开验证票（L-30③ 读数），不在本票范围。

## 6. 落账

- 试验账：`.scratch/method-audit-20261114/trial-ledger.md` 一行
  （ma08-gbm-tuning-e19）；
- E-50 复盘注记：docs/plans/edge-ledger.md E-50 条目尾后 append
  （2026-11-14 注（票 08 执行收口））；
- 本报告即对照报告（读数面=run summary fusion_alpha/gbm_tuning 块，
  G3 判据未经任何新加工）。

## 7. 更正与披露（correctness-review 批修 2026-11-14，判决词与读数不动）

**更正（F1，append-only——原句不改）**：§4「直方图尾部（α≥0.3）从
~230 周缩到 ~6 周」两个数字误用了两个阈值（~230=run 13 的 α≥0.35 计数
231，~6=run 3 的 α≥0.75 计数 6）。统一 α≥0.3 口径后正确读数为
**274 → 30**（run 13 直方图 43+18+21+28+21+11+18+11+14+6+5+7+4+3+64=274；
run 3 直方图 12+8+1×6+4=30）。方向与结论不变（尾部两数量级收缩）。

**更正（F4，append-only）**：§3 与 E-50 注「89.6%」为取整误差，正确值
**89.5%**（3163/3533=0.8952）。

**披露①（F3）——run 指纹 dirty 旗**：run 1（DC 臂）dirty=false；
run 2/run 3 dirty=true，来源=run 1 起跑（17:24）与 run 2 起跑（17:33）
之间树上出现的未提交 docs 类文件（本报告骨架），三 run 代码 sha 同为
`8e4cb8a`。缓解证据：run 2↔run 3 全部 28,206 行公共预测
（had_probs/fair_probs/model_fingerprint/train_window_end）逐位一致
（DB 复核 identical=common=28206）+ 后续两 commit 为行为保持重构
（kwargs 必填化/类型收窄，无逻辑改动）——dirty 旗未掩盖任何代码差异。

**披露②（F3）——两臂 α 面 n_weeks 差（3900 vs 3906）**：run 3
fit_failed_weeks=10（run 1 DC 臂=0）=各联赛首个走行周（2016-W31~W34，
E1/N1/SC0@W31、E0/F1/P1@W32、I1/SP1/T1@W33、D1@W34，共 48 场无预测）：
GBM 训练池 fair 侧样本不足（<MIN_GBM_SAMPLES=2）抛 ValueError 计
fit_failed 跳周，DC 只吃赛果行同周可拟合。其中 6 周落在融合热身后的
α 面（=两臂 n_weeks 差），其余 4 周两臂均为融合冷启动周（fusion_cold
261 vs 257）。定量注记：即便该 6 周全部计入 GBM 存活面，存活率区间
[1036/3906, 1042/3906]=[26.52%, 26.68%]，对 DC 535/3906=13.69% 的
Δ∈**[12.84, 12.99]pp**，全区间 ≥10pp 判决线不动。
