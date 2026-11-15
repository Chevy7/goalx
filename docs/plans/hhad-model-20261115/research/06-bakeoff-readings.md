# 06 bake-off 读数：三臂 fixture 面族间对照（2026-11-15）

票：`issues/06-prototype-bakeoff.md`。单次读数、确定性可重放：脚本
`bakeoff/run_bakeoff.py`（预测件）+ `bakeoff/metrics.py`（聚合件）；
逐场预测 `bakeoff/preds.parquet`（1.7MB 过大文件门，**留 .scratch 本地
不随转正**，可由脚本确定性重放）、汇总 `bakeoff/readings.json`（本笔记
数字唯一来源）。全输入只读（gold match_features parquet + E-67 遗留
jc_hhad_face parquet——桥表落地非前置的原因即此件已在）。

## 装置

- **面**：jc_hhad_face（22,442 sid，桥 tier1/2/4，PIT 断言随车）∩
  match_features（49,239 行 97 列）→ **21,051 场**（整数线 100%、比分
  全、admin 过滤）。walk-forward 按季 2016-17→2026-27（cutoff=当季最早
  kickoff−1 日，引擎 assert_no_lookahead 同款断言逐季通过）。
- **臂 A（incumbent）**：引擎 `fit_dc_model` 原件按联赛×季拟合（训练面
  =全量 gold 49,239 行非 admin，半衰期 365）→ `ScoreMatrix.hhad(JC 线)`。
  覆盖 83.0%（17,482/21,051；跳过=联赛冷启动 <100 池/球队不在池/rho
  越界 ValueError——引擎 L1051 同款跳过语义）。按季重估是对引擎周重估
  的粗化（bake-off 保真度口径，非回放验证）。
- **臂 B（市场线增强）**：引擎 `fit_gbm_model` 原件（lr 0.05/leaves 15/
  min_child 20/100 轮/deterministic/固定 seed），全联赛池，74 特征 =
  match_features 赛前 PIT 安全列 65（**赛后观测列剔除**：xG 标签侧、
  fd 技统/半场——PIT 纪律）+ JC 五特征（cover/line/qh/qd/qa）+ 派生 4
  （supremacy=srct `ah_close_line_med`、gap=jc_line+同、fd 侧
  supremacy/gap）。目标=JC 线三向（线条件）。
- **臂 C（Skellam 净胜球）**：train 期 OLS 校准 E[margin]~
  ah_close_line_med+jc_line、E[total]~ou_close_line_med → λ± →
  Skellam margin pmf（格 26）→ JC 整数线三向聚合。**supremacy 源用
  srct 中位收盘线（99.996% 覆盖）非票面点名的 fdhist avg AH close**
  ——后者在本面覆盖仅 44%（fd 宇宙=11 联赛 1920 后），fd 列作为 B 臂
  附加特征保留。符号均已实证：srct 正=主让、fd 负=主让（对 realized
  margin 分层单调核验，与 R3 cid8 实证同族）。
- **市场参照**：JC hhad 收盘三向 qh/qd/qa（E-56 谱系对照锚）。

## 主读数（n=21,051；成对 vs A 用共同行 17,482）

| 臂 | RPS | log-score | ΔRPS vs A（成对） | ΔLL vs A | ΔLL vs JC 收盘 |
| --- | --- | --- | --- | --- | --- |
| JC 收盘（参照） | **0.21334** | **−1.0193** | −0.01353 | +0.0467 | — |
| C Skellam | 0.21337 | −1.0197 | **−0.01335** | +0.0457 | −0.0004 |
| B 线条件 GBM | 0.21931 | −1.0472 | −0.00807 | +0.0215 | −0.0280 |
| A DC-derived | 0.22665 | −1.0665 | — | — | −0.0467 |

**era 分层 RPS**（match_features era 列）：

| era | JC | C | B | A |
| --- | --- | --- | --- | --- |
| psc_proxy (n=15,185/…) | 0.21358 | 0.21359 | 0.22163 | 0.22876 |
| trajectory (n=5,866) | 0.21274 | 0.21281 | **0.21332** | 0.22158 |

**校准面**（预测均值 H/D/A vs 实证频率）：

| 臂 | pred D | emp D | 注 |
| --- | --- | --- | --- |
| JC | 0.2424 | 0.2446 | 最近 |
| C | 0.2287 | 0.2446 | 分布族 D 格仍欠 1.6pp |
| B | 0.2352 | 0.2446 | — |
| A | 0.2162 | 0.2465 | DC 平局格欠 3pp（R1 已知短板复现） |

逐季表在 `readings.json` by_season（要点：C 在 4/11 季 RPS ≤ JC；
B 仅 2017-18 一季劣于 A——训练池 ~6k 冷启动）。

## 设计置信度注记（→ spec 07 输入）

1. **资格门方向成立**：B、C 对 A（incumbent）RPS 全面占优（C −0.0134
   ≈ 市场参照自身的差距 −0.0135）——专用模型有真实空间，非噪声级。
2. **主推族排序：C > B > A**。C 不用 JC 价格即把 incumbent-市场缺口
   几乎全部收回（RPS/log-score 双口径与 JC 收盘打平：0.21337 vs
   0.21334、ΔLL −0.0004），且机制与 R3「线恒超调压 D 格」直接对口；
   B 全面胜 A 但停在市场与 A 之间，trajectory era 追近市场（0.21332）
   ——era 感知特征面有效。
3. **E-56 谱系方向读数**：无臂在平均口径上定价胜过 JC 收盘（B −0.0280
   /C −0.0004/A −0.0467）→ 主指标必须钉在**条件定价增益**口径
   （E-56 谱系设计被 bake-off 直接支持）：平均定价信息已在市场特征面
   里，增量只可能出现在条件切片（线组×特征族）。A_vs_JC ΔLL=−0.0467
   与 E-56 首读 +0.0466 互为镜像（同一信息缺口的两侧）。
4. **平局格**：分布族与 GBM 都仍欠 D 格质量（1.6-1.9pp）；D 格 isotonic
   校准档作为实施板候选通道进 spec（frozen，非缺省）。
5. **B 冷启动门槛**：min-pool 门槛进实施板（2017-18 反例实证）。
6. **面局限（如实）**：桥面=srct 宇宙∩JC（in-scope 91.71%），无亚洲/
   美洲出圈联赛场；主验证面即此面，出圈场二期（桥扩域后）。A 按季
   重估粗化、B/C 同池同窗——bake-off 是设计保真读数，**非预冻结门
   回放**（那是实施板的事）。
