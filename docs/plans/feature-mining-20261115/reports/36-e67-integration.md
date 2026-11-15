# 36 E-67 JC 结算线定价特征面集成→下注层 EV（prereg-33 执行，2026-11-15）

票：`issues/36-e67-integration.md`。规格=冻结 prereg
`research/36-e67-integration-prereg.md`（2026-11-15 协调者冻结；三特征
定义/双臂/主读数/判决词 A/B/C 唯一来源）。执行=worktree
`feature-mining/36-e67-integrate`（实现 commit `a857a055` 先于 run，
冻结纪律；run 前 merge main `afca7eb3`）。**单次判定读数、一读不回头**：
读数=本报告 §3-§5 数字唯一来源 `36-e67-readings.json`（face parquet
随行 `36-artifacts/jc_hhad_face.parquet`，digest `22b9cc29c71d10e0`）。
主库 `data/goalx.db` 只读接入（haircut 校准值核对+指纹 db 面）；桥与
run 落 worktree 本地研究库 `data/goalx-research-fm36.db`。

## 1 执行链与 fail-loud 复现门（全过，读数前置）

1. **特征构造（三件，prereg 字面）**：`data/jc_hhad_features.py`——
   ①`jc_hhad_cover`=q_h/(q_h+q_a)（票 33 同式）②`jc_hhad_line`=末笔
   整数让球线③`jc_hhad_qh/qd/qa`=末笔三向简单归一（E-27 主锚，票 23
   §5 JC 基线同式）。源=JC 银层 `jc_sp_change_event`（hhad）**盘前末笔**
   （(published_at, source_order) 决胜）；资格行=整数盘口+三价全 >1.0+
   t≤kickoff（票 33 `_hhad_face` 同滤）。**PIT 机械断言** as_of≤kickoff
   违例即炸（`face_pit_violations`=0 入账）+金值单测钉死（16 项：
   派生金值/末笔决胜/资格过滤含 NaN 守卫/PIT/桥准入/双跑确定性 digest/
   双臂隔离 fail-loud/特征面身份分离）。
2. **桥确定性重建**：fm23 worktree（票 06 桥物化件原址）在执行中途被
   清理——桥经 `jc-srct-identity` 确定性重建于本 worktree 研究库，
   **门=票 33 门①金值 7 项逐位复现**（in-scope 32,648/linked 29,943/
   tiers 9,724·11,137·7,189·1,893/mismatch 88）✓——门=15 项全门的
   计数子集（率值/ambiguous/挂因三分支不在重建对账面），重建=同工具
   （jc-srct-identity 本体）确定性重建（终审 F4 注记）。桥准入=票 33
   主判面同滤（linked/非 mismatch/非 cancel/tier1·2·4；tier3 敏感性臂
   7,172 行不入）；同 sid 双挂 1 例取 as_of 较晚（确定性，审计入账）。
3. **face 双跑确定性**：digest 两跑逐位一致 `22b9cc29c71d10e0`
   （22,442 行；gold 40,579 行覆盖 **19,001=46.8%**）。
4. **DC 对照臂 off 路径逐位复现（ma12 golden 同款）**：run 1
   predictions=38,119/bets=29,656/staked=790,537.07/profit=−128,762.40/
   roi=−16.288% 与 ma08 run1 **逐数同值**，且 38,119 行预测
   （had_probs/fair_probs/model_fingerprint）**逐位一致**——引擎
   jc_features=off 行为逐字节同旧的实证。
5. **偏差如实报告（prereg §冻结纪律）**：①主库校准表现值
   0.11276985306519804 与模板（G3 原值 0.112769853065198，票 08/ma12
   run source=cli 同款实参）17 位尾差 3.6e-17——**模板不动**（冻结值），
   差值随档披露；②fm23 库清理（见 §1.2）；③gold 面=2026-11-15 构建
   （built_at 2026-11-15T00:45:17Z，40,579 行与 ma08 面同数）——历史
   读数为跨面参考（同票 08 §6 惯例）。

## 2 双臂同车（票 08/ma12 模板逐字段，唯一差异=model/gbm_tuning/jc_*）

| 臂 | run | 时长 | 预测/注 | staked | profit | ROI |
| --- | --- | --- | --- | --- | --- | --- |
| DC 对照（jc=off） | 1 | 7.1 min | 38,119 / 29,656 | 790,537.07 | −128,762.40 | **−16.29%** |
| GBM 调参+JC（jc=on） | 2 | 99.8 min | 38,316 / 3,107 | 140,627.79 | −18,520.09 | **−13.17%** |

- 参数=票 08/ma12 模板逐字段（haircut=G3 原值、start=2016-08-01、
  11 联赛、isotonic+era 融合、had/hhad/ttg、min_train=100、ev/kelly/
  stake 缺省）；**run params 自动入档新特征列**（`jc_gbm_features` 五列
  +`jc_hhad_face`（digest/审计）+`jc_hhad_coverage` 19,001/40,579）。
- 调参块：tuned 3,533/fallback 624（与 ma08 run3 同值）；mean
  best_iteration 93.9（ma08 92.2——特征面扩容后 ES 停点位正常漂移）；
  fit_failed 10 周同 ma08。融合 α 存活 0.2879（3,900 周；ma08 无 JC
  调参臂 0.2656，跨面参考）。
- 双臂隔离：jc_features=on 仅 model=gbm 合法（开跑前 fail-loud，
  单测钉死）；DC 臂不消费任何价格特征（引擎结构即隔离）。

## 3 主读数：下注层 ROI Bootstrap CI 对抽水线带（prereg 字面）

Bootstrap=注级重采样 percentile 95%（B=10,000、seed=20261115——实现
先于 run 冻结于脚本头注）；周簇（placed_week，160 簇）重采样共报。

| 臂 | ROI 点估计 | 注级 CI 95% | 周簇 CI 95% |
| --- | --- | --- | --- |
| **GBM+JC（主读数）** | **−13.17%** | **[−19.34%, −6.68%]** | [−18.03%, −8.19%] |
| DC 对照 | −16.29% | [−19.85%, −12.65%] | — |

对抽水线带（−11%~−13%）双报：①CI 上界 −6.68% **不>0**——判决词 A
的第一条件不满足；②点估计 −13.17% 落带内（带下缘 −13% 恰下 0.17pp），
但注级 CI 上界越出带顶（−6.68%>−11%）——即数据**不能排除** ROI 优于
抽水线带（3,107 注的注量下 CI 宽）；该关系如实披露，fork 判读不依赖
它（见 §5）。GBM 臂注级 ROI 比 DC 同车臂高 +3.12pp（点估计，CI 相交）；
比 ma08 无 JC 调参臂（−10.78%，跨面参考）低 2.39pp。

## 4 副读数：概率面 log-loss（读法先于 run 冻结于脚本头注 §4）

共同预测面（两臂 match_key 交集）n=38,071；逐场 d=LL_DC−LL_GBM
（正=GBM 更优）；JC 归因=覆盖分域差中差（jc 特征在场 17,566/缺席
20,505——双臂同车下 JC 特征唯一在场差）。

| 量 | 读数 |
| --- | --- |
| Δ 全域（DC−GBM） | **−0.012739**（GBM 概率面全域劣于 DC） |
| Δ 覆盖域 / 缺席域 | −0.018574 / −0.007740 |
| **DiD（覆盖−缺席）** | **−0.010834**（**负号**——JC 在场处 GBM 改善更小） |
| Welch 单侧 p | 0.9858 |
| 票 33 参照 | +0.046571103（DiD/参照=−0.23） |

**概率面改善不复现**：方向为负（DiD<0、p 单侧 0.9858 离「改善」极
远）——票 33 的 +0.0466（hhad 二值覆盖结局 vs 源T AH 基线）在引擎
1x2 概率面（GBM 唯一输出空间，fair 收盘已是最强特征）经 GBM 消费后
未复现方向；量级带更无从谈起（负号）。判读注记（如实）：①目标空间
不同（hhad 覆盖二值 vs 1x2 三向）——prereg 副读数即设计为该跨面
「复现」检验，阴性读数属本判据管辖；②DiD 的分域对照假设「GBM−DC
差异在两域同基线」，覆盖域=tier1/2/4 桥面结构性偏选（更早 era 占比
高），该设计先于 run 冻结、其阴性按字面入判。

**更正注（2026-11-15 终审 F1/F2，append-only——原句不改）**：上文
「负号——JC 在场处 GBM 改善更小」的**归因**被终审探针证伪——**负号
与 JC 特征无关，系 2016 热身层域结构**（该层占共同面 4.6%、JC 覆盖率
72.5%〔全域 46.1%〕、GBM 热身期预测质量最差，负差经覆盖分域被结构性
放大）。四件事入账：①**零 JC 对照同读负号**——同 DiD 读数在 JC 特征
缺席的对照上几乎同值：DC vs GBM-off（探针 run 3，jc=off）
DiD=−0.0122、ma08 DC vs GBM-tuned（无 JC）DiD=−0.0121（vs 主读数
−0.0108）——负号在 JC 缺席下原样出现；②**剔 2016 后归零**——主对照
剔 2016 热身层（n=36,327）后 DiD=+0.0015（单侧 p=0.24，n.s.）；
③**JC 特征对 GBM 边际非负**——探针 run 3/run 4（调参同 off、唯一差异
=jc_features）对照 DiD=+0.0007（p=0.46，n.s.）——JC 在场处边际改善
（不显著），**「JC 特征伤害模型」这一错误信念从账面杜绝**；④**C 触发
不变式全分解成立**——主读数/零 JC 探针/ma08 对照/剔 2016/剔尾五路下
「概率面改善」均不显著，判决 C 不动。**尾敏感性（F2 共报）**：共同面
任一臂 LL>5 共 25 行、1e-12 钳制（LL=27.63）9 行——trimmed（双侧
LL≤5）口径 DiD=−0.0036（p=0.056）/再剔 2016 −0.0002（p=0.85）——尾
钳制行驱动约三分之二的负 DiD，C 不变式同立。**矛盾解剖结论随账**：
三择一=真不泛化（非 bug——四层证据〔复现门/确定性/off 逐位/探针对照〕；
非吸收——边际 +0.0007 非负零吸收；**线条件 estimand 差异**——票 33
的 +0.0466 是 hhad 覆盖结局对弱 AH 基线的条件增量，1x2 概率面对强
fair 基线是另一 estimand）——C 的留门条件（hhad 专用目标模型/选择层
消费/非线性形态）正是线条件信息的正确去向。探针 run 3/4
（fm36-probe-gbm-off / fm36-probe-gbm-jc-notune，params 区分 jc 档）
保留研究库备查。

## 5 判决（prereg 判决词逐字，fork：A=CI 上界>0；C=概率面不复现）

> **(C) 概率面也不复现 ⇒ 特征不泛化，归档留门（重开=特征工程新形态）。**

- fork 走向：CI 上界 −6.68%≤0（A 不触发）；概率面 DiD=−0.0108
  p=0.9858（B 的前提「概率面改善」不成立）⇒ C 逐字命中。
- **红线兑现**：判决词 A 未触发，无 CLV 验证票动作；即便 A 曾触发
  也不自动开票（转验证票待人裁）。
- 毕业去向：E-56 改判候选「JC 结算线收盘定价水平进特征面」经本票
  变现检验**不毕业**——票 33 的信息层增量（+0.0466，弱 AH 基线条件
  增量）在强基线（fair 收盘特征在场）+1x2 目标空间下不泛化。
- 重开=特征工程新形态（prereg 字面）：如 hhad 覆盖结局直接作目标
  的专用模型、非线性/交互形式、或 hhad 下注选择层消费（现行 paper
  bet 策略的 hhad 市场侧=market-λ 矩阵，JC 线信息不进市场侧定价）。

## 6 复盘与构件

- 复盘：①执行环境两起非读数事件（fm23 桥库被清理→确定性重建逐位
  复现；预提交钩子 newline 冲突）均在读数前处置；②haircut 冻结门
  首跑 fail-loud（主库现值 17 位尾差≠模板）——按票 08 先例模板=G3
  原值字面不动，差值披露；③长跑纪律兑现：nohup+PID 落盘
  （`36-arms.pid`=22397）+对库轮询（DC 7.1 min+GBM 99.8 min，总
  ≈1.8h ≤ ma12 预算带）；④`face_pit_violations=0` 系**构造性恒真**
  （资格过滤器 t≤kickoff 即保证该计数恒 0——断言是防线不是测量；
  实质验证=3 sid 端到端抽验〔终审 F3〕）——未来票审计字段应改实质
  计数（如「过滤器截走行数」），一句备案。
- 经验（候选）：**信息层增量≠特征面增量**——条件增量读数（vs 弱
  基线）对「强基线特征在场的模型消费」不可外推，毕业门槛应区分
  「对弱基线显著」与「对生产基线有残差」（与 E-56 F2 判别臂
  「源特异」结论互补：JC 收盘水平携带源特异信息，但该信息的
  可加价值在生产特征面上为负）。
- 构件：读数 `36-e67-readings.json`（判决唯一来源，一读不回头）+
  face 审计 `36-jc-face-audit.json`+面 parquet `36-artifacts/
  jc_hhad_face.parquet`+跑数日志 `36-arms.log`/`36-arms.pid`；引擎
  改动=`data/jc_hhad_features.py`+`gbm_model.py`（特征集参数化）+
  `backtest.py`（jc_features/jc_bridge_db 档位，off 逐字节同旧）；
  金值单测 16 项（test_jc_hhad_features.py 9+test_jc_features_engine.py
  7）；复算=研究库 run 1/2+`run_e67_integration.py --stage readout`。

## 7 复现

```bash
uv run python docs/plans/feature-mining-20261115/research/36-e67-integration/run_e67_integration.py --stage face    # 桥金值门+双跑 digest
uv run python docs/plans/feature-mining-20261115/research/36-e67-integration/run_e67_integration.py --stage arms    # 双臂同车（~1.8h）
uv run python docs/plans/feature-mining-20261115/research/36-e67-integration/run_e67_integration.py --stage readout # 一读不回头（JSON 在即拒）
uv run pytest apps/backend/tests/unit/test_jc_hhad_features.py apps/backend/tests/unit/test_jc_features_engine.py -q
```
