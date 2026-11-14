# prereg-08 GBM 调参证据补强（E-19 证据链）——预注册冻结件

冻结于 run 之前（本 commit 即冻结点；冻结后网格/协议/判决词不可改，
偏差只许如实报告不许静默修正）。伞 spec：`.scratch/method-audit-20261114/spec.md` §票 08；
票：`.scratch/method-audit-20261114/issues/08-gbm-tuning-evidence.md`。
工作件副本：`.scratch/method-audit-20261114/prereg-08-gbm-tuning.md`（内容同本件）。

## 0. 目的与预期管理

审计票 03/G-1 判定「GBM 六超参全固定、无 early stopping、无搜索」为训练面唯一
实质低于常规项，对 E-19（模型线 α 存活证据）构成边际减弱。本票一次性补强：
walk-forward 窗内验证 early stopping + 预冻结小网格重跑 G3 α 存活判据。

**预期结果是关门更硬，不是翻案希望**（文献方向：赔率特征是转折点非超参；
历史两线对照 DC 17.1% / GBM 21.2%；八面同构）。价值=把「训练面唯一实质
缺口」变成「已补强」。

## 1. 搜索空间（网格终值）与算力预算（含测速依据）

### 1.1 网格终值（9 配置）

| 参数 | 取值 | 说明 |
| --- | --- | --- |
| learning_rate | {0.01, 0.05, 0.2} | 搜索轴，对数对称围轴心 0.05（×5↓/×4↑，半量级步） |
| num_leaves | {7, 15, 31} | 搜索轴，对数对称围轴心 15（×2.1↓/×2.07↑） |
| min_data_in_leaf | 20（固定） | **轴坍缩至轴心值**（预算裁格，见 1.3） |
| feature_fraction | 0.8（不动） | 沿用 gbm_model.py:131 现值 |
| bagging_fraction | 0.8（不动） | 沿用 gbm_model.py:132 现值 |
| bagging_freq | 1（不动） | 沿用 gbm_model.py:133 现值 |
| seed | 20261015（不动） | GBM_SEED，gbm_model.py:31 |
| num_boost_round | 上限 500 + early_stopping_rounds 50 | lightgbm 4.x `lgb.early_stopping` callbacks API |

票面默认 27 格（lr3×nl3×mdl3）为起点，按 ≤4 小时总算力硬预算裁格。
**裁格=粗化不挑点**：mdl 轴整体坍缩至其轴心值 20（对称粗化），lr/nl 两轴
全保留（各轴 3 点均对数对称围轴心）。轴心=(0.05, 15, 20)=历史固定超参
（gbm_model.py:128-133），即历史形态是网格点 (0.05,15) 所在列。

### 1.2 协议参数（全量冻结）

- **验证尾切分**：训练池（cutoff 前全部样本，按时间升序）尾部 20% 样本作
  窗内验证集（样本计数窗=引擎既有自然单位，fusion/calibration 层先例
  window=1000 样本）；前 80% 为 ES 训练子集。切分纯位置式（池天然时序）。
- **门槛**：训练池 ≥ 500 样本才开启调参（此时验证尾 ≥100、训练子集 ≥400，
  自动满足）；不足则该周**回退历史固定形态**（轴心超参、num_boost_round=100、
  无 ES——与 G3 原跑逐字节同形态），计入 `gbm_tuning_fallback_weeks`。
- **选择规则**：逐周逐配置在验证尾上取 ES 停点位 multi_logloss，最小者胜；
  **严格并列（圆到 1e-12 后相等）tie-break 按 (num_leaves, min_data_in_leaf,
  learning_rate) 字典序升**取首个。
- **复拟合（refit）**：胜出配置在**全训练池**（80%+20% 合并）上按其 ES
  best_iteration 定轮数复拟合，无 ES（验证数据已用于选择，不再进终拟合）；
  best_iteration <1 时取上限 500。终拟合只用 cutoff 前数据（无前视）。
- **确定性**：全部配置 `deterministic=True/force_row_wise=True/num_threads=1/
  seed=GBM_SEED`（与现行 fit 同纪律）；同种子重放逐字节一致。
- **参与对照的基线形态同协议同车**：轴心网格点 (0.05,15,20) 在搜索空间内
  （其轮数由 ES 产生，非历史 100 固定轮）；历史固定形态仅存在于回退周。
  DC 对照臂见 §4。

### 1.3 预算与测速依据（2026-11-14 实测，冻结前完成）

测速件：`.scratch/method-audit-20261114/bench-gbm-tuning.py`（合成面）+
`bench-gbm-real.py`（真实数据面，复用引擎取数管线构造 E0/E1/N1 真实池，
num_threads=1 与引擎一致）。真实数据面读数（ES 面 27 格/9 格全网格耗时）：

| 池 | 27 格 | 9 格（mdl=20） |
| --- | --- | --- |
| E0 前缀 n=1900 | 2.95 s/周 | 1.09 s/周 |
| E0 全池 n=3896 | 5.41 s/周 | 1.90 s/周 |
| E1 全池 n=5699 | 5.41 s/周 | — |
| N1 全池 n=3087 | 6.37 s/周 | — |

十年投影（11 联赛终池 39,940 样本、调参周 ≈3,835（run 13 n_weeks）、
池线性增长假设、+refit ≈0.4 s/周）：27 格 ≈ **3.6–3.9 h**（+DC 臂 ≈7 min
+引擎编排 ≈6 min → 贴近 4 h 硬上限，实测 N1 结构性方差 +18% 于池量外推
预期、E1 为最大池，尾部越限风险不可接受）；9 格 ≈ **1.6 h**（+DC 臂+编排
≈1.9 h，余量充足）。裁定：**mdl 轴对称坍缩至轴心值 20，网格终值 9 配置**。
科学面辅证：真实数据面上 mdl 轴三值的验证 logloss 边际 ≤0.005（二阶，
相对 lr/nl 的学习动力学×容量轴）；mdl 轴钉在审计时点值 20，故本轮回答的
问题是「lr/nl 调参 + ES 能否救活 α 存活」。

## 2. G3 判据逐字引用（α 网格/存活/tie-break 真源）

代码真源 `apps/backend/src/goalx_backend/modelling/fusion.py`（逐字）：

- :30-31
  > `ALPHA_STEP = 0.05  # 网格步长；存活判据（α≥步长）同用`
  > `ALPHA_GRID = tuple(round(i * ALPHA_STEP, 2) for i in range(21))  # 0.00..1.00`
- :129-170 `alpha_survival`
  > 「存活=α ≥ 一个网格步长（0.05）——模型权重被十年窗内 log-score 保留」
  > `survival_rate = round(sum(1 for a in alphas if a >= ALPHA_STEP) / len(alphas), 4)`
- :62 `fit_alpha` docstring
  > 「尾随窗上网格 α 最大化平均 log-score（向量化穷举；**并列取小 α**）」
- :81-82
  > `# 并列取首个=最小 α；先圆到 1e-12 防浮点噪声把 α=0.0 抬成 0.05`
  > `return float(ALPHA_GRID[int(np.argmax(np.round(scores, 12)))])`

判决文 `docs/plans/model-v2/issues/03-g3-gbm-verdict.md` 不变量节逐字：
> 「α 存活判据沿 K2（p50、存活率 α≥0.05、分时代）」

**调参轮 α 网格/存活判据/tie-break 逐字沿用上引 G3，fusion.py 零改动。**
存活率跨十年（per_year/per_era）报告，读数出自 `alpha_survival`（run summary
fusion_alpha 块）不经任何新加工。

## 3. 判决词（两向逐字写死，照抄票/spec）

- 方向一：**「调参后 α 存活仍不活」⇒ E-19 关门升级为「调参后仍不活」更强判决**；
- 方向二：**「α≥0.05 存活过门」⇒ 不自动重开家族 C，按三窗纪律另开验证票走
  L-30③ 读数**。

（票 `.scratch/method-audit-20261114/issues/08-gbm-tuning-evidence.md` §Question 与
伞 spec §Implementation Decisions 票 08 节同文。）

**方向判读操作化（冻结，供判决词冻结审）**：读数面=调参 GBM 臂 run summary
fusion_alpha（p50、survival_rate）对同车 DC 臂（§4）。判「过门」iff
（调参臂 α p50 ≥ 0.05）或（调参臂 survival_rate − DC 同车臂 survival_rate
≥ 10 个百分点，恰等取过门——两向中「另开验证票」为保守向）；否则判
「仍不活」。该操作化只是把两向判决词映射到数字的预冻结读法，不改判决词
本体；边界情形如实呈报人裁。

## 4. DC 对照臂（同车声明）

- 同一数据面（同一 gold 快照/corpus 桥）、同一引擎代码 commit、同一参数
  面（competitions=11 联赛、start=2016-08-01、end=None、haircut=
  0.112769853065198（G3 原值，现行校准表同值）、fair_source=auto、
  calibration=isotonic（200/1000）、fusion=era（200/1000）、residual=off、
  markets=had/hhad/ttg、min_train=100、ev/kelly/stake 缺省）；
- 唯一差异=调参 GBM 臂 model=gbm + gbm_tuning=grid，DC 臂 model=dc；
- 参数模板=历史 run 13（t02-gbm-fuse，G3 GBM+era 融合读数 21.15% 即引文
  21.2% 的 run）逐字段复刻（新增 gbm_tuning 键除外）。

## 5. 工件身份记录计划（L-19 版本纪律）

- 不同超参形态 ⇒ 不同 run 身份：run params 记 `gbm_tuning`（off/grid），
  两臂及任何重放按 params JSON 区分（票 11 指纹+run params 判别）；
- GBM 数据指纹=训练样本行内容哈希（票 11 已升级），**只锚数据身份不掺
  超参**——超参身份由 run params+逐周调参日志承载；
- 逐周调参日志入 run summary `gbm_tuning` 块：week/competition/era/
  n_pool/选中配置 (lr,nl,mdl)/best_iteration/val_logloss/是否回退，
  及 per-era、per-year 选中配置汇总（判决报告的逐 era 选中配置表由此出）；
- 回测 run 落 worktree 本地新研究库（不碰共享 research 库），run 内
  gold 版本/构建戳/input digest 照常入档（重放差异可解释）。

## 6. 数据面

- 语料/金面：主语料树（`~/goalx-data`，corpus.duckdb 只读桥 + 运行面库
  只读 ATTACH）as-of run 日（2026-11-14）快照；gold 版本/成熟度基准由
  run params 入档。主库 `data/goalx.db` 只读使用（haircut 校准值核对），
  不写主仓任何文件；
- 切片说明：无切片——两臂全量十年窗（11 联赛 2016-08-01→数据尾）同车；
  历史读数 21.2%（run 13，2026-10-15 gold 面）/17.1%（run 8，2026-10-14
  gold 面）与本次读数**不同 gold 面**，对照以同车 DC 臂为一等比较子，
  历史数为跨面参考（报告如实标注）；
- walk-forward cutoff/embargo/三窗纪律零改动（backtest.py:1395 附近引擎
  口径原样）；选择与 early stopping 只用窗内（cutoff 前）数据，无前视。

## 7. 预注册纪律

- 本文件 commit 后才准开跑（冻结 commit 先于 run）；
- 网格/协议/判决词冻结后不可改；跑出的任何偏差（如引擎异常、预算越限、
  数据面漂移）如实报告不静默修正；
- 结果无论方向：报告+试验账（`.scratch/method-audit-20261114/trial-ledger.md`
  最小件）+E-50 复盘注记（docs/plans/edge-ledger.md E-50 条目尾后 append，
  不改 E-19 条目本体）；
- 红线：α 存活判据/tie-break 不许任何「顺手优化」；不调参默认路径行为
  不变（不调参引擎路径逐字节同旧）；家族 C 不因任何结果自动重开。
