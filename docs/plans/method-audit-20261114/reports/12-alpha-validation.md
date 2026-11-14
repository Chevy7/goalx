# 12 调参 GBM α 存活验证报告（prereg-12 冻结执行：golden 复现门 fail-loud 停止）

- prereg 冻结 commit：`efd7379`（docs/plans/method-audit-20261114/research/12-alpha-validation/prereg.md，
  冻结先于任何结果计算）；实现：同目录 `validate.py`（只读 run 库，零新训练）。
- 数据：`.scratch/method-audit-20261114/run-artifacts/goalx-research-ma08.db`
  （run1=DC 臂 done / run3=调参 GBM 臂 done / run2 僵尸未用；只读 URI 打开）。
- 执行命令：`uv run python docs/plans/method-audit-20261114/research/12-alpha-validation/validate.py`
  （23 秒，预算「分钟级」兑现，未触发 nohup 门槛）。
- **修订 1（2026-11-14 人裁 A）后续**：首跑 fail-loud 后修面+确定性重跑，
  golden v2 四腿全过，两款判据皆过 ⇒ **方向 A**——终局读数见 §7
  （§1–§6 为首跑历史记录，零改写）。

## 1. 结局一句话

**golden 复现门 fail-loud 停止**：经 fusion.py 既有路径从保存预测行重算的两臂
全周面存活率为 **0.1684 / 0.4009**，未复现冻结金值 **13.70% / 26.56%**（1e-9 容差）；
按 prereg 冻结词「不能复现=立即停止上报协调者，禁止换设计自修」，两款主判据
**未计算**、判决词两向**未触及**、判据统计量**零产出**。根因＝保存面不含引擎
融合史的模型侧（prefused 三向），α 轨迹在存储面上不可重算（§2 证据链）。

## 2. 复现门读数与根因链（fail-loud 诊断，脚本可复现）

脚本原样输出：

```
[golden] run=1: FAIL n_weeks=3884 survival=0.1684 (golden=0.1370, tol=1e-09)
[golden] run=3: FAIL n_weeks=3881 survival=0.4009 (golden=0.2656, tol=1e-09)
[STOP] golden 复现门未过（prereg 冻结 fail-loud）：立即停止，不计算判据统计量。
run=1 核账：保存面：暖机行周 3884（可检 α>0 534 / had≡fair 3350）+ 冷启动行周 261
  （had≠fair 261）；引擎面：n_weeks=3906 存活 535 / α=0 3371 → 零行不可见暖机周 22
  （其中存活 1 / α=0 21）
run=3 核账：保存面：暖机行周 3881（可检 α>0 1029 / had≡fair 2852）+ 冷启动行周 254
  （had≠fair 254）；引擎面：n_weeks=3900 存活 1036 / α=0 2864 → 零行不可见暖机周 19
  （其中存活 7 / α=0 12）
```

（核账零残差：暖机行周 + 零行不可见暖机周 = 引擎 n_weeks；可检 α>0 + 不可见存活
= 引擎存活数；had≡fair + 不可见 α=0 = 引擎 α=0 数——两臂四组全吻合。）

### 证据一：had_probs 是融合后三向，融合史模型侧未持久化

引擎路径（run 时 sha `8e4cb8a` 与分支 HEAD `2ea10dc` 同语义，已逐行核对）：
`backtest.py::_record_week_predictions` 落库 `had_probs = had_out =
finalize(fuse(prefused, fair, α_w))`（residual=off ⇒ 即融合后三向）；而融合史
`layer_state.record(..., prefused(had), ...)` 入 `FusionState` 的模型侧是
**融合前（校准后）三向**（`fusion.py::_HistoryEntry.prefused`）——这一列从未落库。
实证：run1 30,602/38,119 行、run3 26,552/38,316 行 had≡fair（1e-9 判阈；抽样核验
为位级相同或归一化 1 ULP 内）——恰为 α=0 周的融合输出（fuse 在 α=0 归一化输出
fair），校准后模型三向不可能与市场 fair 位级重合，排除「存的是模型侧」的解释。

### 证据二：α=0 周在存储面上不可逆（信息论缺口）

重算 α_w 需要 w 前历史全部条目的模型侧；α=0 周的保存行=归一 fair，
`fuse(m, f, 0)` 对任意 m 输出相同——模型侧在该周被存储彻底丢弃，不可反解
（α>0 周虽可代数反解，但归纳链在首个 α=0 周即断；两臂 α=0 周占 86.3%/73.4%）。
故「逐周 α 经 fusion.py 既有路径从保存行重算」的输入在已存工件中**不存在**。

### 证据三：退路也不足——周级符号面缺口 + 零行不可见周

即便退而用「周内 had≠fair ⇔ 引擎周 α>0」做符号面检测（暖机周判定与引擎
暖门槛逐周对齐后）：可检存活周 534/1029 < 引擎 535/1036——差值来自 **22/19 个
零预测行暖机周**（引擎 `prepare_week` 记了 α、但该周全部场次被跳过，面上不可见），
其 α 无从得知；对应速率 534/3906=0.1367、1029/3900=0.2638，同样过不了 1e-9 门。

### 机制保真（失败是数据面缺陷，不是实现缺陷）

单测 `test_replay_walk_exact_when_model_side_saved`（apps/backend/tests/unit/
test_alpha_validation.py）用合成面证明：**当保存行的 had 列就是融合史模型侧时，
本脚本 replay walk 与引擎 `FusionState` 路径产出的逐周 α 逐位一致**（含 era
分支/暖门槛/周序）。即重算机制本身无偏差，门的失败完全由存储缺口造成。

## 3. 两款主判据与判决词：未计算（prereg 冻结停止条款）

现代窗一致性（≥2019-03-01 共同面 Δ≥10.0pp）与置换零校准（种子 20261114、
10,000 次成对符号翻转、p≤0.05）均**未在未过门的重算面上计算**——在未复现的
α 面上出判据读数即「换设计自修」，prereg 明令禁止。判据实现与四面测试
（分区边界恰界落现代窗/置换同种子同 p/golden 门两向/共同面空交集 fail-loud）
已随脚本入库，门过后即可直跑。

## 4. 三诚实性注脚（票面移交，随行）

1. **判决裕度依赖 DC 同车实现值**：跨面历史 DC=17.1%；若 DC 臂实现走高至
   ≥16.6%，Δ 判决会翻——本票停止不影响该注脚效力，重发验证时双臂同车不变量
   仍须成立。
2. **存活构成**：65.4%（678/1036）存活周恰在 α=0.05 门槛线上（run3 全周直方图
   0.05 桶=678）；「小额权重更常存活」与「大权重真 edge」是两个不同主张，
   重发判读须区分。
3. 票 08 报告/E-50 描述性数字更正注（α≥0.3 尾部 274→30 / 89.5% / DC p95=0.05）
   在案——本票引用读数（26.56%/13.70/直方图）均以更正后文本为准，本票零改写。

## 5. 处置（按 prereg 升级，不越权）

- **已停**：判据零计算、试验账/总账/E-50 注记/票 13 占位**均未动**（无方向
  可写；判决词两向的落账动作均以过门为前提）。
- **解锁选项（供协调者裁，本票不执行）**：
  a) 前向修后重跑：run summary 落逐周 alpha_log 轨迹，或预测行增落 prefused
     三向列——属新训练，须另票另裁（票 08 F2 的 weekly_log 前瞻修已并入
     gbm_tuning 块，fusion alpha_log 仍不进 summary，本票证实该缺口的判读代价）；
  b) 若维持保存面回放约束：需协调者改门（如周级符号面门＋容忍带）——冻结词
     管辖，本票零改写；
  c) E-19 家族 C 维持 L-30 管辖不自动重开（不变量，与本票结局无关）。

## 6. 复现

```bash
uv run python docs/plans/method-audit-20261114/research/12-alpha-validation/validate.py
# 退出码 2＝golden 门 fail-loud（prereg 冻结语义）；0＝门过出全套判据读数
uv run pytest apps/backend/tests/unit/test_alpha_validation.py -q
```

---

## 7. 修订 1（2026-11-14 人裁 A）：修面+重跑——确定性门全过，方向 A

- 修订链：prereg 冻结 `efd7379`（§1–§6 首跑记录，零改写）→ 引擎前瞻修
  `6fc30a6`（fusion 逐周 alpha_log 落 summary weekly_log，含 α=0 周；预测
  行为零改动）→ 修订 1 append `0e57225`（先于重跑）→ 重跑 → 本节读数。
- 重跑纪律：worktree 本地库 `data/goalx-research-ma12.db`；nohup+PID 落盘
  （`run-artifacts/ma12-dc.pid`=77510 / `ma12-gbm.pid`=78082）+对库轮询；
  DC 8m53s、调参 86min，总算力 ≈1.6h ≤3h 预算（一次重跑余量未动用）。
  数据面=与票 08 run 同一 gold 构建（built_at 2026-11-14T00:45:19、五源
  input_digests 全同、引擎过滤行集 40,579 逐数同）。

### 7.1 确定性门（golden v2，修订 1 冻结，fail-loud）——四腿全过

```
[identity] arm=DC new_run=1 vs ref run=1: PASS new=38119 ref=38119 仅新键 0 仅旧键 0 共同键不符 0
[identity] arm=GBM new_run=2 vs ref run=3: PASS new=38316 ref=38316 仅新键 0 仅旧键 0 共同键不符 0
[golden-v2] arm=1: PASS n_weeks=3906 survival=0.1370 (golden=0.1370, tol=1e-09)
[golden-v2] arm=3: PASS n_weeks=3900 survival=0.2656 (golden=0.2656, tol=1e-09)
```

- 76,435 行预测（model_fingerprint/had_probs/fair_probs）与 run1/run3
  **逐位一致**——同 commit 语义+行为保持重构下确定性成立，weekly_log
  前瞻修对预测行为零扰动由此实证；run summary 头部计数（predictions/
  bets/staked/profit/roi）两臂亦逐数复刻票 08。

### 7.2 两款主判据（共同周交集面 3,898 周=modern 3,072 / old 826）

```
[face] 共同周 3898（modern 3072 / old 826；零行周 19 其中现代窗 15）
[criterion-1] 现代窗（≥2019-03-01）：GBM 0.3092 vs DC 0.1562，Δ=+15.30pp
              （门 ≥10.0pp，恰等取过）⇒ PASS
[criterion-2] 置换（seed=20261114, 10000 次）：Δ_obs(共同面)=+12.93pp，
              p<0.0001（0/10,000，add-one ≤1/10001）（门 ≤0.05）⇒ PASS
[verdict] 方向 A：「调参增益为真技能增益候选」
```

（correctness 批修 F2，表述层：p 表述统一为 p<0.0001（0/10,000，
add-one ≤1/10001）——0/10,000 次越线的经验 p 截断显示「0.0000」有歧义；
统计量与判据比较零改动。）

判决词命中方向 A，**逐字引用**（prereg 冻结原文）：

> A ⇒ 「调参增益为真技能增益候选」：总账 §6 登记 supported candidate；
> 开第三窗前向确认票（前向只确认不找机会，2026-10-10 裁定）；E-19 家族
> C 维持 L-30 管辖不自动重开。

### 7.3 描述性（不进门，逐数）

- league 级 Δ 同向 **10/11=90.9%**（B1 +15.22 / D1 +30.23 / E0 +10.16 /
  E1 +2.57 / F1 +11.94 / I1 +25.58 / N1 +3.02 / P1 +21.29 / SC0 +8.42 /
  **SP1 −19.18（唯一反向）** / T1 +33.52pp）；
- 老窗（<2019-03-01，n=826）：GBM 10.41% vs DC 6.30%，**Δ=+4.12pp**——
  增益集中于现代窗（+15.30pp），分区差为描述性线索不进门；
- 门槛线构成（共同面）：GBM 存活 1,036 周=恰在 0.05 线 678（65.4%）/
  线上 358；DC 存活 532 周=348 恰在线/184 线上；分位 GBM p05/p50/p95=
  0.00/0.00/0.10、DC=0.00/0.00/0.05。

### 7.4 注记与落账

- **三诚实性注脚随行**（§4 原文仍效）：①判决裕度依赖 DC 同车实现值——
  本轮 DC 重跑逐位复刻 run1（13.70% 原样）结构不变；②「小额权重更常
  存活」成立（65.4% 恰在 0.05 线）、「大权重真 edge」未被本判据证实；
  ③票 08 更正注后读数为引用基准。
- 零行周注记：共同面 19 周两臂均无预测行（全周场次被跳过的国际比赛周
  类，weekly_log 面合法成员），窗口归属回退 ISO 周一（确定性、臂对称；
  其中 12 周落现代窗）——实现细节，非冻结门槛。
  **更正注（correctness 批修 F1，append-only——原句不改）**：零行周现代窗
  计数「12」有误，正确为 **15**（B1×10+SC0×5，独立复算一致；脚本 `[face]`
  行现直引该计数）。敏感性：剔除该 15 周后现代面 n=3,057，GBM 30.85% vs
  DC 15.70%，Δ=**+15.15pp**，仍 ≥10.0pp 过门——判据一结论不动。
- 落账：试验账 `ma12-alpha-validation` 一行；总账 **E-51**（supported
  candidate）+§3 教训 #35；**票 13 占位已开**（worktree
  `.scratch/method-audit-20261114/issues/13-third-window-forward-confirmation.md`
  ——主仓 .scratch 待协调者收录）；E-19 条目与家族 C 管辖零改写。

### 7.5 复现（修订 1 路径）

```bash
uv run python docs/plans/method-audit-20261114/research/12-alpha-validation/validate.py --v2
# 退出码 0=确定性门+判据全过（本节读数）；2=任一腿 fail-loud 停止
uv run pytest apps/backend/tests/unit/test_alpha_validation.py apps/backend/tests/unit/test_fusion.py -q
```
