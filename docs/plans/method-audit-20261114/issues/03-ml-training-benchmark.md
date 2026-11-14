# 03 ML/DS 训练最佳实践对标

Type: research
Status: resolved

## Question

数据科学与机器学习的**训练最佳实践**清单化后，逐项对照 GoalX 的一切估计器面，产出三栏对照表+差集清单（每条附出处）。清单域至少覆盖：

- 时间序列验证协议（walk-forward / purged+embargoed CV / 前滚切分）
- 泄漏面分类学（目标泄漏/时间泄漏/特征预览泄漏——对照我们的 PIT 纪律）
- 特征工程卫生（特征时刻语义、缺失处理、类别编码）
- 校准实践（isotonic/Platt/temperature——对照我们的 pava）
- 模型选择与超参协议（嵌套 CV、测试集复用纪律）
- 集成/融合实践（对照 GBM 融合线与 α 存活检验）
- 可复现性（种子、数据版本、实验追踪、环境钉版）
- 分布漂移监测与再训练触发（对照 H8 漂移轨与 vision 票 04 自学习面）
- 样本加权/时间衰减（对照 E-33 衰减敏感性栏）

对照对象（估计器面）：模型线（`fit_xg_dc`/`build_lag_features`/`feature_row`/`fuse`/`pava_fit`）、market-λ 联合反推（E-05）、池面份额投影器 P0/P1（E-27）、γ 协议 LLM 判断（总账 §5-23）。注意：家族 C（模型线 vs 市场）已关门（E-18~E-21）——本票审的是**训练方法本身**是否给了模型线公平的表达机会（特征族/模型族/验证协议是否业界常规），不重跑模型。

## 上下文指针

- 底稿：`docs/plans/edge-ledger.md` §2 家族 C（E-18/E-19/E-20/E-21 关门判决全文）、§4.2（方法待优化 6/7/8 已落项）
- 模型线史：`docs/plans/model-v2/`、`docs/plans/model-iterate/`（K 相/N 相终审）
- 库内已有调研（交叉底稿）：`docs/plans/goalx-quant/research/03-prediction-modeling.md`
- 产物落：`.scratch/method-audit-20261114/research/03-ml-training.md`

## Answer

九域对照：时序验证/泄漏/特征卫生/校准/融合/加权六域达标或更严，漂移监测更严，可复现性方法面达标（工具面轻缺口）；验证协议（预注册+三窗一次性消费+BH/RW）显著严于业界，**超参搜索低于常规**是真缺口主项。真缺口五条：G-1 GBM 超参全固定无 early stopping/调参（LightGBM 官方惯例 vs `gbm_model.py` 常数）；G-2 DC 半衰期 365 天人裁常数（敏感性栏兜底）；G-3 无 MLflow/DVC 类集中追踪（内容寻址工件实质等价）；G-4 特征侧 covariate drift 无正式 PSI/MMD 检验；G-5 Elo 参数文献值未校准（仅作特征）。特征族/模型族覆盖达文献常规及以上（真 npxG/Elo/技统/fair 概率/错价桶/z 变量/非线性树族全吃过；BVP 动机已被 ρ 修正+E-05 market-λ 两条路径覆盖）。**关门公平性判读**：G-1 是唯一方向上可能利好模型线的缺口，对 E-19 α 存活性证据力度构成边际减弱（缓解证据：DC 17.1% vs GBM 21.2% 两线 α 对照+MDE 功效账+文献共识「赔率特征是转折点非超参」）；G-2 由衰减敏感性栏对冲；其余不触及判决链；「融合-only skill −0.0060≈市场」的收敛形态+八面同构阴性支持「模型线被公平表达后收敛于市场」——未发现训练方法层面的系统性不公平，G-1 按 L-30 归类最近「功效改善③」，重开由人裁。外部源 19 个（Kapoor & Narayanan 泄漏八类/López de Prado purged+embargo/sklearn 校准 disjoint-data 与 isotonic-ties 警示/Cawley & Talbot 选择偏差/fpp3 rolling origin 等）。全文：`../research/03-ml-training.md`
