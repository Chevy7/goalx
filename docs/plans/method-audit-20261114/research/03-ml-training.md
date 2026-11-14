# 03 ML/DS 训练最佳实践对标（票 03 研究报告）

- 票：`.scratch/method-audit-20261114/issues/03-ml-training-benchmark.md`
- 日期：2026-11-14。方法：技能 research（一手来源核验——外部论断追到论文/官方文档原文并引用；库内侧以源码+总账终审判决原文为准，逐条给出文件指针）。
- 外部源 19 个（预算 15–25 内），检索语言英文；库内交叉底稿 `docs/plans/goalx-quant/research/03-prediction-modeling.md`（预测建模文献谱系）不重复，仅在其覆盖域（模型族/去水/评估指标）按需回指。
- 核心问题（票面原文）：**训练方法本身是否给了模型线公平的表达机会**（特征族/模型族/验证协议是否达到业界常规）——不重跑模型、不翻 E-18~E-21 判决；本报告只产证据，重开走 L-30 人裁。

---

## 0. 结论速览

九个清单域对照结果：**六域达标或更严（时序验证、泄漏分类学、特征卫生、校准、集成/融合、样本加权/衰减），一域「验证协议更严 + 超参搜索低于常规」（模型选择与超参），一域更严（漂移监测/再训练触发），一域达标、工具面有轻缺口（可复现性）**。真缺口五条（§4），无一在证据力度上动摇家族 C 关门判决的方向，其中两条（GBM 超参固定、半衰期非 CV 选择）以「对 E-19 α 存活性证据力度的边际影响」如实登记（§6）。

---

## 1. 对照面清点（GoalX 估计器面与其训练/验证实践）

全部源码位于 `apps/backend/src/goalx_backend/`，下列文件均已通读：

| 估计器面 | 文件 | 训练/验证实践要点 |
|---|---|---|
| DC 进球模型 | `modelling/dc_model.py` | penaltyblog `DixonColesGoalModel`（时间衰减加权 MLE，w=exp(−ξ·age)，ξ=ln2/半衰期，缺省 365 天）；工件内容寻址（数据指纹 sha256+半衰期+bootstrap 数+seed+实现/依赖版本进身份，票 34）；bootstrap 行级重采样 CI（同种子可复现）；训练面行政判赛剔除 fail-closed（backtest-decade 票 14） |
| xG 版 DC | `modelling/xg_dc.py` | 浮点 npxG 响应加权双 Poisson GLM 自实现（Σattack=Σdefence=0 约束，L-BFGS-B，同式衰减）；`shrink_dc_params` 早赛季向本季 npxG 速率收缩（w=n/(n+k)，速率空间混合+重归零） |
| xG blend | `modelling/forecast.py` | goal-DC × xG-DC 矩阵 50/50 线性池（权重=票 45 实证对照后人裁钉死，非每周学习）；CI 口径诚实标注（goal bootstrap 池化 xG 点估计，注明低估 xG 侧不确定度） |
| GBM 线 | `modelling/gbm_model.py` | LightGBM 多分类；**超参固定常数**（lr 0.05/15 叶/min_data 20/ff 0.8/bagging 0.8/100 轮，无 early stopping 无调参）；deterministic=true+seed 20261015+单线程+特征定序（重放确定性）；缺值 NaN 原生处理；had-only 诚实范围 |
| 滞后特征面 | `modelling/lag_features.py` | 严格 lag（kickoff 严格早于该场；**同日批次互不可见**——先全体快照再全体入窗）；xG 配对观测不拆对不插补；场数不足诚实留空；乱序输入 fail-loud |
| 特征面①（A 线 z 变量） | `modelling/edge_features.py` | SP 锚 PIT 机械断言（末笔时刻严格早于 kickoff）；understat npxG 配对歧义即弃；衰减按场计龄（半衰期 10）+敏感性窗（6/20/当季）；置零 vs 留空语义预注册钉死 |
| 校准层 | `modelling/calibration.py` | 温度缩放（三向共享 T，黄金分割 NLL）+ h/d/a 分侧 isotonic（自实现 PAVA）+三向重归一；退化输出回退合法分布；walk-forward：尾随窗拟合、本周冻结、**历史只累积未校准三向**（防校准套校准，`evaluation/backtest.py` `_CalibrationState`） |
| 融合层 | `modelling/fusion.py` | log-linear pooling p∝p_model^α·p_fair^(1−α)；α 网格 0..1 步长 0.05 尾随窗 log-score 学习、**并列取小 α**；era 分层不足回落全局；α=0 显式报告+存活统计（survival=α≥0.05） |
| 判别层 | `modelling/residual_layer.py` | softmax 残差调整+L2 岭罚；零初始化定步长定迭代梯度下降（纯确定性）；**安慰剂模式**（互素大步长置换——破坏周内自相关，断关联保边际） |
| Elo | `modelling/elo.py` | 时间序折叠、PIT 天然正确（pre 值只由更早比赛决定）；era 桥=重叠期确定性配对投票（票数≥3 且唯一才映射）；参数文献值起步、校准后置（自述） |
| walk-forward 引擎 | `evaluation/backtest.py` | 联赛作用域周重估：cutoff=周最早日−1，`assert_no_lookahead` 常开；联赛逐个走全十年（跨联赛共享状态=时序泄漏，代码注释明示）；thin week 跳过计数 |
| market-λ（E-05） | `evaluation/market_lambda.py` | 1X2+OU 收盘联合 NLS 反推 (λh,λa)（Nelder-Mead 热启动）；era 分层 Brier 判据；零 refit 的市场信息用法 |
| 池面份额投影器（E-27） | `betting/pool_strategy.py` | P0=JC 隐含去水零参数先验（share_source=projected 显式标注+as-of PIT+实测优先）；P1=十年官方注数训练版（触发门制）；投影不确定性进降级标注，EV 门槛不因投影放宽 |
| γ 协议（总账 §5-23） | 总账 §5-23（2026-11-13 升级） | 事前留痕+等级先行（不收伪精确数字）+四问留痕+三臂对照；**Hindcast 三锁**（冻结信息集/同信息集市场价双打分/互斥归一）；校准损失与纸面利润分账；E-47 闸①=LLM 先验污染对抗探针（draw 维试金石+期层 cluster bootstrap） |
| 衰减敏感性栏 | `evaluation/xg_compare.py` | 臂集=主 goal-DC（当前半衰期）+衰减梯（2/2.5/3 季）+无衰减基准，臂级缺勤显式化（§4.2#8，PR#299） |

历史判决输入（终审报告原文）：`docs/plans/model-v2/issues/03-g3-gbm-verdict.md`（E-19 主证）、`docs/plans/model-iterate/issues/02-k2-market-fusion-layer.md`（K2 α 不存活）、`docs/plans/model-v2/spec.md` / `docs/plans/model-iterate/spec.md`（两图范围与 Out of Scope）、总账 §2 家族 C（E-18/E-19/E-20/E-21）、E-40/E-41/E-48（市场条件化增量八面）。

---

## 2. 九域对照表（我们的实践 / 业界常规 / 判定）

判定词三态：**达标**（等价于常规）、**缺口**（低于常规，登记 §4）、**更严**（超出常规）。

| # | 域 | 我们的实践 | 业界常规（出处） | 判定 |
|---|---|---|---|---|
| 1 | 时序验证协议 | 联赛周级 walk-forward（expanding 池+cutoff 断言）；E-32 三窗各只碰一次+边界 embargo（修订 D：丢弃特征窗半宽场次）；E-40/E-41 路线跑 28 日 expanding refit+窗界两侧 14 日 embargo+两段式 holdout（验证产物先行落盘、确认窗 gate 才消费） | walk-forward/rolling origin 是时序验证标准（[Hyndman & Athanasopoulos fpp3 §5.10](https://otexts.com/fpp3/tscv.html)，术语溯 [Tashman 2000]）；金融 ML 升级版=purged K-fold+embargo、CPCV 多路径（[López de Prado, AFML 2018](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4686376)；[CPCV 解说](https://stats.stackexchange.com/questions/443159/what-is-combinatorial-purged-cross-validation-for-time-series-data)） | **达标+更严**（注 2.1） |
| 2 | 泄漏面分类学 | L-02 PIT/as-of 纪律（每个价格观测过有效观测时刻准入）；xG 赛后值禁入特征（E-11）；严格 lag+同日互不可见；SP 末笔时刻断言；E-15 安慰剂对照；tz 契约（L-29）；E-47 LLM 泄漏对抗探针；γ hindcast 三锁 | [Kapoor & Narayanan 2023](https://arxiv.org/abs/2207.07048)（Patterns）八类泄漏分类学（L1 无测试集/L2 全量预处理/L3 全量特征选择/L4 重复/L5 时序/L6 非独立/L7 结果代理特征/L8 模型自证标签）+model info sheets 建议 | **更严**（注 2.2：八类逐一有机 械防线） |
| 3 | 特征工程卫生 | 特征时刻语义=严格 lag+快照先于入窗；缺失=诚实留空（配对观测不拆对、不插补、不冒充 0；MIN_XG_SAMPLES 门槛）；类别编码面不存在（模型线全数值特征，队名身份走 canonical/别名/确定性桥，歧义不硬配） | point-in-time correctness：as-of join 按事件时刻、禁 ingestion 时刻（[Tecton/feature store 实践](https://www.tecton.io/)、[AWS ML blog 2021](https://aws.amazon.com/blogs/machine-learning/)）；缺失处理显式化；target/类别编码泄漏警示 | **达标+**（缺失语义更严） |
| 4 | 校准实践 | 温度缩放+分侧 isotonic（自实现 PAVA）+重归一，walk-forward 窗内拟合赛前冻结（=时间上与训练数据不相交）；E-19 实证 ECE 0.0393→0.0141 但排序/判别不动；六步门②'再叠 Venn-ABERS 区间宽度 | 校准器必须在与分类器训练不相交的数据上拟合（[scikit-learn 校准文档](https://scikit-learn.org/stable/modules/calibration.html)原文："using the classifier output of training data to fit the calibrator would result in a biased calibrator"）；isotonic 需 ≳1000 样本否则过拟合（[同上](https://scikit-learn.org/stable/modules/calibration.html)、[Niculescu-Mizil & Caruana 2005](https://www.cs.cornell.edu/~alexn/papers/calibration.icml05.crc.rev3.pdf)）；温度缩放=[Guo et al. 2017](https://arxiv.org/abs/1706.04599) | **达标+**（注 2.4：含 isotonic-ties 排序警示的外部互证） |
| 5 | 模型选择与超参协议 | 三窗一次性消费+预注册冻结+BH/RW stepdown（族=轮内全部候选，E-32 修订 C）；α/τ 网格尾随窗学习、并列取保守端；L-19 版本纪律（禁结果导向调参后不换版本重跑）；确认窗机械密封（E-40/E-41） | 嵌套 CV 分离选择与评估（[Cawley & Talbot, JMLR 2010](https://www.jmlr.org/papers/volume11/cawley10a/cawley10a.pdf)）；GBM 实践=验证集 early stopping 定 num_boost_round+小数据正则强化（[LightGBM docs](https://lightgbm.readthedocs.io/en/v3.3.0/pythonapi/lightgbm.train.html)、[CV 实践讨论](https://stats.stackexchange.com/questions/570158/how-to-get-the-best-num-boost-round-on-the-full-training-data)） | **验证协议更严；超参搜索=缺口**（G-1/G-2，注 2.5） |
| 6 | 集成/融合实践 | log-linear pooling+α 学习（时间上 out-of-sample）+存活审计（α≥0.05 存活率跨十年报告）；xG blend 50/50 人裁固定（实证对照兜底）；GBM「残差修正」形态（fair 概率进特征）而非独立 stacking 层 | meta-learner 只能吃 out-of-fold 预测（[Naimi et al. 2018 Super Learner](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6511710/)、[Kaggle stacking 实践](http://blog.kaggle.com/2016/12/27/a-kagglers-guide-to-model-stacking-in-practice/)）；时序 stacking 须换 walk-forward OOF（[Gastinger et al. 2021](https://www.semanticscholar.org/paper/d70889d)）；log-linear opinion pooling=标准组合形态 | **达标+更严**（α 存活判据+α=0 诚实报告；注 2.6） |
| 7 | 可复现性 | seed 全链（GBM_SEED/bootstrap seed）；LightGBM deterministic+单线程；工件内容寻址（数据指纹+配置+seed+依赖版本进身份）；原子写+冻结身份防篡改校验；重放确定性测试；试验账 append-only（196 条）；预注册文档；uv/Python 版本钉死 | [Pineau et al. 2021, JMLR](https://www.jmlr.org/papers/volume22/20-303/20-303.pdf) ML 可复现性清单（报告切分/种子/运行次数+方差/超参）；工具链惯例=DVC 数据版本+MLflow/W&B 实验追踪 | **达标+（方法面更严）；工具面轻缺口**（G-3） |
| 8 | 分布漂移监测与再训练触发 | E-36 收缩五级四信号；E-42/H8 漂移监测轨：三读数面（S1 桶位移/收盘校准/FLB 带宽）、**漂移门先于读数冻结**（门值 commit 先于首读）、触发=按冻结协议原口径重扫一次+90 日冷却+机械无裁量；S2 模型校准扫描；E-49 供给面监测（overround/联赛构成/公告爬拍） | 漂移检测=PSI/KS/MMD/DDM/ADWIN（[Evidently AI](https://www.evidentlyai.com/ml-in-production/concept-drift)、[Rabanser et al., NeurIPS 2019](https://arxiv.org/abs/1810.11953)：简单法常胜复杂法）；再训练触发=漂移信号+性能退化证据结合、忌盲目重训（[Snowflake 监测指南](https://www.snowflake.com/en/artificial-intelligence/observability/model-monitoring)、[MLflow](https://mlflow.org/articles/why-monitor-model-drift-production)） | **更严**（注 2.8；轻缺口 G-4=特征分布面无正式 PSI/MMD 检验） |
| 9 | 样本加权/时间衰减 | DC 指数衰减（w=exp(−ξ·age)，半衰期参数化缺省 365 天）；**衰减敏感性栏随车**（2/2.5/3 季梯+无衰减基准+配对差+5 种子稳定，`xg_compare.py`/§4.2#8）；特征面衰减按场计龄+敏感性窗（6/20/当季）；早赛季收缩 w=n/(n+k) | 指数衰减加权拟合=非平稳域标准（[Boyd et al., EWMM 2024](https://web.stanford.edu/~boyd/papers/pdf/ewmm.pdf)）；Dixon-Coles 原文即时间衰减 MLE（库内底稿 §1.1）；半衰期选择=CV 或敏感性分析 | **达标+**（敏感性栏高于常规） |

### 注 2.1（时序验证）
业界常规即 walk-forward（fpp3 称 evaluation on a rolling forecasting origin）；AFML 的 purging 针对**事件标签重叠**（多期横跨标签）——本域逐场结算、标签无重叠期，purge 的动机弱；embargo 针对序列相关泄漏，E-32 修订 D（特征窗半宽）与 E-40/E-41（14 日）正是此物。CPCV 多路径回测方差分析属金融级增强：本库 §4.2(9) 已评估并裁定不可行（试验台账形态不可复原逐期时序），且已留重开条件（未来轮次持久化逐期观测）。故判「达标+更严」——更严项=三窗一次性消费+预注册+两段式机械密封，超出常规 walk-forward 报告实践（Cawley & Talbot 的选择偏差警告以制度而非自觉执行）。

### 注 2.2（泄漏分类学）
Kapoor & Narayanan 八类逐一对照：L1 三窗在；L2 预处理均为逐行确定性 PIT 变换（去水法协议钉死 avgc 简单归一+Shin 双读纪律，非数据拟合量）；L3 特征面预注册+消融序冻结（E-48 H1 超参在开发窗内选）；L4 sid 唯一性断言+恒等式内检（Σπ≡1，§3#31）；L5 assert_no_lookahead+embargo；L6 同日批次互不可见+聚类 SE（E-41 按场聚类 5 倍夸大实例在案）+期层 cluster bootstrap（E-47）；L7 xG 赛后值禁入、SP 末笔严格赛前断言、E-06 早价选择效应警戒；L8 份额投影 share_source=projected 显式标注禁入判读（E-27）。**防线形态是机械断言 fail-loud 而非文档自查**（model info sheets 是 Kapoor & Narayanan 的建议级方案）——判「更严」。

### 注 2.4（校准）
三法中实现两法（温度+isotonic；温度≈单参数 Platt 的 logit 版，[Guo 2017]），家族覆盖达常规。拟合数据时间不相交=满足 sklearn「disjoint data」要求的时序版。外部互证一条：sklearn 文档明示 isotonic 引入并列概率、改变排序敏感指标——与 E-19「校准能动 ECE 动不了排序/判别」的库内实证同向。Venn-ABERS 区间宽度进门（E-28②'）超出常规实践。样本量面：isotonic 侧引擎热身门（calibration_min_samples）+联赛全史门槛控制有效样本，MIN_FIT_SAMPLES=2 只是模块下界。

### 注 2.5（模型选择与超参）
防选择偏差的制度（预注册+一次性消费+BH/RW 族定义+判决词分立+MDE 随报）显著严于常规（嵌套 CV 是分析级方案，这里是流程级）。**但超参搜索本身低于常规**：GBM 六个超参+轮数全部固定常数、无验证集 early stopping（LightGBM 标准实践）、无任何嵌套/网格搜索；DC 半衰期 365 天=用户裁决常数，以敏感性栏（而非 CV 选择）兜底；LAG_WINDOW=10、收缩 k=6.0 同为钉死常数。见缺口 G-1/G-2。

### 注 2.6（融合）
α 学习的样本=尾随窗历史（时间上的 out-of-sample 预测史），等价于时序版 OOF stacking 纪律（meta-learner 不吃 in-sample 预测）；tie-break 取小 α=防模型权重侥幸存活。「α 存活率」作为一级判据跨 3,842 拟合周报告——业界 stacking 文献无此强度的存活审计。xG blend 权重 50/50 为人裁固定（票 45 实证全桶一致改善后裁决），非常规的「学出来的权重」，但有对照实验兜底且方向保守（多模型 blender 在 model-v2 spec 明确 out of scope：先答单 GBM 够不够）。

### 注 2.8（漂移）
「监测不作为搜索手段」（E-34 停机规则）+「判据先于读数冻结」+「触发=原口径重扫至多一次+冷却期」的组合，比业界 dashboard-alert-人看-想改就改 的常规（Evidently/Snowflake/MLflow 指南的建议级）严格一个数量级；H8 修订 2（慢性趋势红态注记）还处理了滚动窗对十年基线的结构性偏红。Rabanser「简单法常胜」在库内的对应=S1 桶读数+收盘校准面这类朴素统计量作主读数。

---

## 3. 「我们更严」清单（超出业界常规项，供票 04/05 假阴性专项交叉）

1. 三窗一次性消费+预注册冻结+确认窗机械密封（两段式 holdout 使「不消费确认窗」成为机械结果而非裁量——E-40/E-41）。
2. 泄漏防线机械化（断言 fail-loud、恒等式内检、安慰剂对照、互素步长置换安慰剂、同接受率对照）vs 业界 checklist/documentation 级。
3. α=0 显式报告+α 存活率十年审计；「校准改进≠选择改进」以 E-19/E-21 实证钉死。
4. 判决词分立（无效 vs 无法识别）+MDE₈₀ 功效数字随报（02 号裁决）；点估计恰为零不得单独定罪（L-23）。
5. 漂移门预注册+重扫协议冻结+90 日冷却+「监测不作搜索手段」。
6. 工件内容寻址身份（数据指纹+配置+seed+实现/依赖版本）——版本纪律做到文件名层。
7. Venn-ABERS 区间宽度进六步门（校准不确定度约束下注规模）。
8. 时间衰减敏感性栏随车（衰减梯+无衰减基准+配对差+5 种子稳定）。
9. LLM/人工判断的 Hindcast 三锁+试金石对抗探针（E-47 draw 维拽回检验，¥28/640 调用一票否决）——超出任何业界 LLM 评测常规。

---

## 4. 真缺口清单（低于业界常规项，每条附出处与影响面）

| # | 缺口 | 业界参照 | 库内现状与出处 | 影响面 |
|---|---|---|---|---|
| G-1 | GBM 超参全固定、无验证集 early stopping、无嵌套/网格搜索 | [LightGBM 官方 early stopping](https://lightgbm.readthedocs.io/en/v3.3.0/pythonapi/lightgbm.train.html)；[CV 定轮数实践](https://stats.stackexchange.com/questions/570158/how-to-get-the-best-num-boost-round-on-the-full-training-data)；小数据正则应调（[GitHub #4996](https://github.com/microsoft/LightGBM/issues/4996)） | `modelling/gbm_model.py` L120-137：lr/叶数/min_data/ff/bagging/100 轮全为常数；model-v2 spec 把「下注面参数调优」列 out of scope，但 GBM 自身超参未调 | E-19/G3（GBM skill −0.0672 裸跑）；对 α 存活判据影响有限（§6 分析） |
| G-2 | DC 半衰期/衰减 ξ 非数据选择（365 天人裁常数），敏感性栏替代 CV 选择 | EWMM/时变拟合文献以数据定衰减（[Boyd 2024](https://web.stanford.edu/~boyd/papers/pdf/ewmm.pdf)）；DC 文献 ξ 常调（库内底稿 §1.1「半周期 1–2 年起步调参」） | `dc_model.py` DEFAULT_HALF_LIFE_DAYS=365（用户裁决 2026-09-13）；敏感性栏 2/2.5/3 季随车（`xg_compare.py`）缓解 | E-18 主面（RPS skill）；敏感性栏在案=结论对半衰期稳健性有证据 |
| G-3 | 无集中实验追踪/数据版本工具（MLflow/W&B/DVC 类）；跨 run 参数-指标检索面弱 | [Pineau 2021](https://www.jmlr.org/papers/volume22/20-303/20-303.pdf) 清单建议工具链配套 | 内容寻址工件+run 指纹+append-only 试验账+run summary（alpha_log/weights_log）实质等价但分散 | 工具面非方法面；不影响判决证据力度 |
| G-4 | 模型特征侧 covariate drift 无正式 PSI/MMD/KS 检验（漂移监测面=市场校准/供给面/份额，特征分布面靠覆盖账） | [Evidently](https://www.evidentlyai.com/ml-in-production/concept-drift)/[Rabanser 2019](https://arxiv.org/abs/1810.11953) 以特征分布检验为标配 | E-42 三读数面均为市场/锚侧；S2=模型校准面；E-49=供给面；特征分布（如 npxG 覆盖漂移）以覆盖账呈现（edge_features 覆盖计数、E-44 覆盖账） | 轻：特征面主要服务 A 线判读（已关门），生产模型线特征=lag 面+fair 概率 |
| G-5 | Elo 参数（K=20/HFA=80/ν=0.55）文献值起步、校准后置未兑现 | Elo 系参数应本校准（库内底稿 §1.1：Elo 做特征很好、单独做生成模型不够） | `elo.py` 模块头自述「校准后置不阻塞 v1」，ELO_VERSION 戳在案 | 极轻：Elo 只作 GBM 特征不作概率源（1X2 近似仅报告用） |

CPCV 多路径回测不列缺口：§4.2(9) 已裁定不可行（台账形态设计非损坏），条件重开已留档（未来轮次持久化逐期观测即可），属已闭合项非欠账。

---

## 5. 特征族/模型族覆盖公平性（对票面「公平表达机会」的直接回答）

**特征族**：模型线先后吃过——比分（DC）、真 npxG（xG-DC+blend，understat 去点球口径）、滞后技统（xG/射门/射正/净胜/积分）、自算 Elo、市场公平概率（fair 三向进特征）、错价桶 7 维（赛前 PIT 子集）、表现意外 z（E-40 ②）、对手调整 npxG（E-40 ③a）、教练履历（E-44 覆盖账）、非线性/交互/树族（E-48 H1）、多书联合事件（E-41）。对照业界足球预测文献的标准特征集（库内底稿 §1：pi-rating/xG/赔率/赛程密度），**库内特征族覆盖已达文献常规及以上**；文献级「深度模型无稳定优势」（底稿引 Bunker 2024）意味着未跑深度网络不构成公平性缺口。已登记的边界：E-20 修正注记（H9 用的是含点球 xG，真 npxG 滚动速率未测）——但真 npxG 后经 xG-DC/blend 线与 A 线特征面①进入系统，该边界实际已被后续面覆盖（仍在账，如实注记）。

**模型族**：DC（生成）、xG-DC（blend）、Elo（特征）、LightGBM（判别）、线性 log-odds 条件化（E-40）、非线性/交互/树族修正（E-48 H1）、market-λ（E-05，市场结构反推）、融合层（log-linear pooling）。未跑：BVP（双变量 Poisson）、深度网络。BVP 的主要动机（平局低估/欠分散）在库内由两条独立路径处理：DC ρ 修正（生成侧）+ E-05 market-λ 联合反推（欠分散 −2.5pp→−0.1pp，实证修好）；深度网络按底稿文献共识（数据/特征驱动、网络结构无稳定增益、赔率基线难过）不构成公平性缺口。**判读：模型族覆盖达业界常规**。

**验证协议公平性**：所有估计器面（含 E-40/E-41/E-48 研究线）在同一套 walk-forward+embargo+预注册+BH 框架下受审；MDE 功效账随报（E-40 MDE₈₀=0.0024–0.0043 < E-05 参照 0.0087——阴性是「已搜索未发现」非「看不见」）。这意味着关门前自问过「是不是功效不够」——验证协议对模型线是公平的。

---

## 6. 「关门公平性」判读（只产证据；重开走 L-30 人裁）

家族 C 判决结构：E-18（五面模型≈市场）、E-19（α 不存活跨 DC/GBM 两线）、E-20（分族建模 refuted）、E-21（校准动不了排序/判别→模型线关闭）；后经 E-40/E-41/E-48 扩到「市场条件化增量八面」同构。逐缺口评估对判决证据力度的影响：

1. **G-1（GBM 超参固定）→ E-19/G3 的证据力度：边际减弱、方向不动**。理论上调参 GBM skill 可能改善，α 存活率可能上移。三个缓解事实：① G3 的决定性判据是 α 存活（3,842 周十年窗 log-score），该判据对模型侧质量的一阶差分已被两线对比锚定——GBM（超参固定的弱模型）存活率 21.2% vs DC 17.1%，模型强度提升未使 α 越过噪声带；② 库内底稿文献共识（Hubáček 2019 companion、Berrar 2019）：加赔率特征后才稳定接近基线，模型类/超参不是转折点；③ 融合 α 由尾随窗学习，若市场侧信息饱和（E-05 后市场结构已被吃透），更强的 GBM 主要学到的还是 fair 概率本身。**证据姿态：G-1 是真缺口且方向上唯一可能利好模型线的缺口，但量级证据（三窗/MDE/两线 α 对照）指向不动摇——是否足以 L-30 重开由人裁。**
2. **G-2（半衰期人裁）→ E-18 证据力度：不减弱**。衰减敏感性栏（2/2.5/3 季+无衰减基准+5 种子）在案=主结论对衰减假设的稳健性已有直接证据；无衰减基准臂同时排除了「衰减选择制造结论」的反向怀疑。
3. **G-3/G-4/G-5 → 判决证据力度：不影响**（工具面/监测面/特征-only 组件）。
4. **反向证据（支持关门公平性的外部互证）**：① E-19「校准改进≠选择改进」与 sklearn isotonic-ties 排序警示同向，非库内伪读数；② 「模型≈市场」与足球预测文献主流结论（收盘赔率是最强单点估计，底稿 §1.2）一致——训练方法若系统性不公，更可能出现「模型显著劣于市场」而非「≈」；实测形态恰是 ≈（融合-only skill −0.0060），这是「模型线被公平表达后收敛于市场」的典型形态而非「被压制」的形态。③ 八个独立面（五面+EM-1+A 线+B 线+H1/H3）同构阴性，任何单面训练方法缺陷难以解释全部。

**判读结论**：训练方法在验证协议、泄漏控制、校准、融合、可复现性、漂移、加权七个维度达业界常规或更严；唯一实质低于常规的 G-1（GBM 超参未调）对家族 C 关门判决构成边际性、方向单一的证据力度减弱，其余缺口不触及判决链。**未发现训练方法层面的系统性不公平**；G-1 若按 L-30 五类归类，最接近「功效改善」（③）——重开与否由人裁，本票不推进。

---

## 7. 引用清单

外部（19 源）：

1. López de Prado (2018), *Advances Financial Machine Learning* ch.7/12（purged K-fold/embargo/CPCV）；综述见 [Backtest Overfitting in the Machine Learning Era (SSRN)](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4686376)、[CPCV 解说 (stats.stackexchange)](https://stats.stackexchange.com/questions/443159/what-is-combinatorial-purged-cross-validation-for-time-series-data)
2. [Kapoor & Narayanan (2023), Leakage and the Reproducibility Crisis in ML-based Science, Patterns / arXiv:2207.07048](https://arxiv.org/abs/2207.07048)（八类泄漏分类学）
3. [Hyndman & Athanasopoulos, fpp3 §5.10 Time series cross-validation](https://otexts.com/fpp3/tscv.html)（rolling forecasting origin，溯 Tashman 2000）
4. Feature store/生产 ML 的 point-in-time correctness 惯例（as-of join、train/serve 一致）：[Tecton](https://www.tecton.io/)（Point-in-Time Correctness in Real-Time ML, 2021）与 [AWS ML Blog](https://aws.amazon.com/blogs/machine-learning/)（Build accurate ML training datasets using point-in-time queries, 2021）——站点级引用（检索结果经重定向，未逐字核到深层 URL）
5. [Guo et al. (2017), On Calibration of Modern Neural Networks](https://arxiv.org/abs/1706.04599)（温度缩放）
6. [Niculescu-Mizil & Caruana (2005), Predicting Good Probabilities with Supervised Learning, ICML](https://www.cs.cornell.edu/~alexn/papers/calibration.icml05.crc.rev3.pdf)（isotonic ≳1000 样本；树系宜 isotonic）
7. [scikit-learn: Probability Calibration](https://scikit-learn.org/stable/modules/calibration.html)（校准器须 disjoint data 拟合；isotonic 过拟合与 ties 排序警示——本票直接引语）
8. [Cawley & Talbot (2010), JMLR 11](https://www.jmlr.org/papers/volume11/cawley10a/cawley10a.pdf)（模型选择过拟合与选择偏差；嵌套 CV）
9. [Naimi et al. (2018), Stacked Generalization: An Introduction to Super Learner](https://www.ncbi.nlm.nih.gov/pmc/articles/PMC6511710/)（meta-learner OOF 纪律）
10. [Gastinger et al. (2021), A study on Ensemble Learning for Time Series Forecasting](https://www.semanticscholar.org/paper/d70889d)（时序 stacking 须 walk-forward OOF）
11. [Kaggle: A Kaggler's Guide to Model Stacking in Practice](http://blog.kaggle.com/2016/12/27/a-kagglers-guide-to-model-stacking-in-practice/)（OOF 实践）
12. [LightGBM lgb.train 官方文档](https://lightgbm.readthedocs.io/en/v3.3.0/pythonapi/lightgbm.train.html)（early stopping 需验证集；确定性参数）+ [GitHub Issue #4996](https://github.com/microsoft/LightGBM/issues/4996)（小数据正则）
13. [Pineau et al. (2021), Improving Reproducibility in Machine Learning Research, JMLR 22](https://www.jmlr.org/papers/volume22/20-303/20-303.pdf)（可复现清单：切分/种子/运行次数+方差）
14. [Rabanser, Li & Shalit (2019), Failing Loudly, NeurIPS](https://arxiv.org/abs/1810.11953)（漂移检测方法实证）
15. [Evidently AI: What is Concept Drift and How to Detect and Address It](https://www.evidentlyai.com/ml-in-production/concept-drift)（漂移响应与再训练触发）
16. [Snowflake: Guide to ML Model Monitoring](https://www.snowflake.com/en/artificial-intelligence/observability/model-monitoring)（证据驱动再训练触发）
17. [MLflow: Why Monitor Model Drift in Production](https://mlflow.org/articles/why-monitor-model-drift-production)（生产漂移监测惯例）
18. [Boyd et al. (2024), Exponentially Weighted Moving Models (Stanford)](https://web.stanford.edu/~boyd/papers/pdf/ewmm.pdf)（非平稳指数衰减加权拟合）
19. [stats.stackexchange: best num_boost_round via CV+early stopping](https://stats.stackexchange.com/questions/570158/how-to-get-the-best-num-boost-round-on-the-full-training-data)（GBM 轮数选择惯例）

库内（一手源码/文档）：

- 源码：`apps/backend/src/goalx_backend/modelling/{dc_model,xg_dc,lag_features,edge_features,calibration,fusion,residual_layer,gbm_model,score_matrix,elo,forecast}.py`、`evaluation/{backtest,xg_compare,market_lambda}.py`、`betting/pool_strategy.py`
- 总账：`docs/plans/edge-ledger.md` §2 家族 C（E-18/E-19/E-20/E-21）、E-05、E-27、E-40/E-41/E-48、E-47、E-42、§3（L 系教训）、§4.2（6/7/8/9 落地）、§5-23（γ 协议+Hindcast 三锁）、§5-8/E-22 修正
- 模型史：`docs/plans/model-v2/spec.md` + `issues/03-g3-gbm-verdict.md`、`docs/plans/model-iterate/spec.md` + `issues/02-k2-market-fusion-layer.md`
- 交叉底稿（不重复）：`docs/plans/goalx-quant/research/03-prediction-modeling.md`（模型族谱系/去水/评估协议文献）
