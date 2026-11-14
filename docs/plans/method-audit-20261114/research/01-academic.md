# 01 学术源对标——验证方法最佳实践 vs GoalX 现行验证栈

- 图：`.scratch/method-audit-20261114/`（E-50 票 01）。日期：2026-11-14。
- 方法：web 检索用英文学术词汇，逐条核到一手文献（DOI/arXiv/期刊页/作者页）；库内面逐条对照 `docs/plans/edge-ledger.md` §0/§3/§4、§2 家族 E（E-06/E-28…E-38/E-42…E-48）、`docs/plans/lessons/` L-01…L-30。新核实源 ≈24 个（预算 15–25 内）。
- 边界：**不重复调研** `docs/plans/goalx-quant/research/03-prediction-modeling.md`（建模谱系/去晦/池策略/CLV 定义）与 `14-edge-and-expected-returns.md`（市场效率证据地图）已覆盖的建模面——两文只做结论时效核对（§6）；本票验证轴专属：de Prado 回测方法论族、计量经济多重检验族、体育赛果预测验证规范、元科学（预注册/复制性）规范。
- 纪律：只对照不翻案——凡与库内人裁分叉处一律标注冲突并引裁定指针（§7 汇总）；差集归类 L-30 五类仅作建议，裁定权在票 07 人裁。

---

## 0. 文献最佳实践清单（四族）

### A. López de Prado 回测方法论族（量化回测过拟合治理）

| # | 实践 | 出处 |
|---|---|---|
| A1 | 回测过拟合理论：最小回测长度、选择性报告批判（"pseudo-mathematics"） | Bailey, Borwein, López de Prado & Zhu 2014, *Notices of the AMS* 61(5) 458–471 [源1] |
| A2 | **PBO/CSCV**：组合对称交叉验证估计「样本内最优配置样本外落入下半区的概率」；需**试验矩阵**（每个尝试配置的逐期时序） | Bailey, Borwein, López de Prado & Zhu 2017, *Journal of Computational Finance* 20(4) [源2] |
| A3 | **Deflated Sharpe Ratio**：按 N 次试验的期望最大 Sharpe（SR₀=√V[{SRₙ}]·[(1−γ)Z⁻¹(1−1/N)+γZ⁻¹(1−1/(N·e))]）折减观测值，含偏度/峰度/样本长度校正 | Bailey & López de Prado 2014, *JPM* 40(5) 94–107 [源3] |
| A4 | 试验留痕：全部试过的配置须留档（试验矩阵），否则任何后验过拟合校正无从谈起 | López de Prado 2018, *AFML* ch.11/13 [源4] |
| A5 | Purged K-fold CV + **embargo**（训练/测试边界防泄漏） | AFML ch.7 [源4] |
| A6 | 多重检验剪发（haircut）：t 统计量门槛 ≥3 而非 2（因搜索次数远超报告次数） | Harvey, Liu & Zhu 2016, *RFS* 29(1) 5–68 [源5]；Harvey & Liu 2015, *JPM* 42(1) [源6] |

### B. 计量经济多重检验族（数据窥探检验）

| # | 实践 | 出处 |
|---|---|---|
| B1 | **White Reality Check**：对「全族最优规则 vs 基准」做平稳自助法（stationary bootstrap）omnibus 检验 | White 2000, *Econometrica* 68(5) 1097–1126 [源7] |
| B2 | **Hansen SPA**：RC 的功效改进——学生化统计量、对劣质/无关候选稳健（增删极差候选不改变 p 值） | Hansen 2005, *JBES* 23(4) 365–380 [源8] |
| B3 | **Romano-Wolf stepdown**：逐步下降法族级 FWER 控制，允许检验统计量任意依赖；功效高于单步法 | Romano & Wolf 2005, *Econometrica* 73(4) [源9]；RW 2016 调整 p 值高效算法 [源10]；Clarke 2020 *Stata Journal* 实现 [源11] |
| B4 | 平稳自助法（依赖数据的重抽样零分布） | Politis & Romano 1994, *JASA* 89(428) [源12] |
| B5 | 应用范式：技术交易规则族（Sullivan, Timmermann & White 1999, *JF* 54(5) [源13]）；**体育投注直接应用**（网球市场效率 RC 检验：Lyócsa & Výrost 2018, *Applied Economics* 50(20) 2251–2272 [源14]） |

### C. 体育赛果预测与投注研究验证规范

| # | 实践 | 出处 |
|---|---|---|
| C1 | 市场基线优先：收盘赔率（去晦）是最强单点基准，模型先证 ≈ 市场再谈超越 | Berrar, Lopes & Dubitzky 2019, *Machine Learning* 108(1) 特刊导言（底稿 03 已录 [源15]）；Bunker & Sušnjak 2022, *JAIR* 系统综述（1996–2019，开放挑战含赔率基准问题）[源16] |
| C2 | 严格有序样本外：时间序列禁打乱 CV；数据泄漏（未来信息入特征，如收盘价、赛后 xG）是该领域最常见失效 | Berrar et al. 2019 [源15]；Bunker & Sušnjak 2022 [源16] |
| C3 | 评分规则：1X2 用 RPS；预测对比用配对 Diebold-Mariano | Constantinou & Fenton 2012, *JQAS* 8(1)（底稿 03 已录）[源17]；Diebold & Mariano 1995, *JBES* 13(3) [源18] |
| C4 | 收盘价有效性（closing > opening，信息随时间吸收）——CLV 方法的文献地基 | Kalaitzakis 2021, *Journal of Prediction Markets*（希腊 OPAP 垄断固定赔率开/收盘效率）[源19]；Albertsen, CBS 工作论文 [源20]；Kaunitz et al. 2017 arXiv:1710.02824（底稿 03/14 已录）[源21] |
| C5 | CLV=技能代理的**边界**：正 CLV 十分位多数仍亏损（NBA 三季 ~3.5 万报价，5 个正 CLV 十分位中 3 个平均亏损；仅最高十分位 +11.4%），须先跨过庄家边际 | Whelan（UCD 经济学家）专文 "The Truth about Closing Line Value" [源22] |
| C6 | 垄断/慢书市场开→收盘漂移可预测（OPAP 类比 JC） | Kalaitzakis 2021 [源19]（=底稿 14「OPAP 研究」引文钉正） |
| C7 | （领域现状而非规范）多重检验校正、全尝试披露、功效报告**不是**该领域常规——复制性危机、发表偏倚与 QRP 在体育科学全域被系统记录 | Mesquida et al. 2022, *Royal Society Open Science* 9(12):220946 [源23] |

### D. 元科学规范（预注册/注册报告/复制性）

| # | 实践 | 出处 |
|---|---|---|
| D1 | 预注册：假设/判据/分析计划先于数据触碰冻结 | Nosek et al. 2018, *PNAS* 115(11) 2600–2606 [源24] |
| D2 | 注册报告（审稿先于结果、负结果照发） | Chambers & Tzavella 2022, *Nature Human Behaviour* 6(1) 29–42 [源25]；体育科学域内建议：Mesquida et al. 2022 [源23] |
| D3 | 阴性结论措辞：「无证据 ≠ 不存在之证据」；阴性主张须附可排除效应带 | Altman & Bland 1995, *BMJ* 311:485 [源26] |
| D4 | 校准不确定度进判读：Venn-ABERS 概率区间（区间过宽→该族只可探针规模） | Vovk & Petej 2014 [源27]；Manokhin & Grønhaug 2026, arXiv:2601.19944（大规模校准实证：Venn-ABERS 平均 log-loss 降幅最大）[源28] |

---

## 1. 三栏对照表

判定记号：**对齐**=同门同形；**②**=我们更严（见 §3 过严清单）；**①**=真缺口（见 §2）；**③**=同形异门（见 §4）。

| # | 业界/文献最佳实践 | GoalX 现行（库内指针） | 判定 |
|---|---|---|---|
| 1 | 试验矩阵：全部尝试配置留档并保逐期时序（A4） | append-only 试验账 196 条 + 总账（E-32/L-17）；**但窗口聚合串、逐期时序不可复原**（§4.2(9) 票 33 可行性核验） | ①（账本形态限制后验量化） |
| 2 | PBO/CSCV 后验过拟合概率估计（A2） | 无；条件采纳后以证据了结（§4.2(9)：账形态不支持，协议未动；重开条件已注册） | ①（已裁定了结，重开条件在账） |
| 3 | DSR 完整形：N 试验期望最大折减 + 试验间方差项（A3） | ⑥'=「DSR 式 max-z 折减**报告层**（N=注册总尝试数）」（E-28 修订留痕 2026-11-10）；无试验方差项可算（同 #1 根因） | ③+①（与 #2 同根） |
| 4 | 多重检验剪发：t≥3 / Sharpe haircut（A6） | 晋升门 EV≥3%+z>2+BH（E-32）；Holm delay 层；六步门⑥按注册总尝试数；RW 挂 S1（E-33/§4.2(6)，PR#301） | ③（同族不同校准：BH/RW 替代 haircut 表） |
| 5 | RC/SPA 平稳自助法 omnibus（B1/B2/B4） | BH/Holm/RW 参数 p 值族；按场/期聚类 SE、期层 cluster bootstrap（E-41/E-23/E-47）；无自助零分布 omnibus 仪器（当前无存活策略=无对象面） | ③（门功能同、零分布构造异；仪器位空置） |
| 6 | RW stepdown 生产化（B3） | S1 场级 null 已挂 RW（PR#301：合成校准世界 300 次，假阳率 18.7%→0.7%；RW 临界 z≈2.89 功效注记随报） | 对齐（实现深于文献常规） |
| 7 | 体育投注域应用（B5） | EM-1 晋升门=同职能（BH 族级门替代 RC/SPA omnibus）；E-48 m=41 轮级单家族实证 | ③ |
| 8 | 收盘市场基线（C1） | E-18 五面（RPS/Brier/EV 实现率/早锁/归因）+ E-40/E-41「条件在市场概率后还剩什么」门 | 对齐（底稿 03 结论现行有效） |
| 9 | 有序样本外+泄漏防治（C2；A5 embargo） | PIT/as-of 准入（L-02）+ 三窗 + 28 日 expanding refit + 窗界 embargo（E-32 修订 D）+ 两段式 holdout（E-40/E-41/E-48） | 对齐（金融收益重叠标签在赛果预测无对应，purging 需求弱于 AFML 场景） |
| 10 | RPS/配对 DM/log loss 分层（C3） | E-40 主读数=配对 log-loss 差（单侧 t 主判+DM(1)+RPS 共报）；log loss 已进 S2（§4.2(7) 票 32） | 对齐 |
| 11 | 收盘锚有效性（C4） | E-06 十年自证（107,262 选向观测偏差 <0.2pp）+ FD 断点隔离重算 + 断点哨兵（E-29 分段口径 C/L-21/L-24） | ②（文献默认信任，我们自证+断点治理） |
| 12 | CLV=技能代理（C4/C5） | E-29 外锚裁定（Pinnacle 主/共识副，钝终盘禁锚）+ E-30 σ 实测功效推导（快 364–1454 倍）+ §4.1#8 σ_CLV 待实测 | ③+②（Whelan 反例与 §4.1#8 互证，见 §4-D9） |
| 13 | 预注册（D1/D2） | 预注册+冻结人裁制（prereg-template；E-40/E-41/E-45/E-48/H8 门值 commit 6af154f 先于首读写死） | ②（量化金融界无此常规；体育科学仅建议层） |
| 14 | 负结果披露（D2/L-17） | 试验账 append-only 全阴入账 + 报告必附「试了 N 个切片、预期假阳性 m 个」（L-17）；判决词「已搜索空间内未发现」+边界清单（E-34/L-18） | ②（注册报告制度尚且不强制全尝试数披露） |
| 15 | 阴性措辞=排除带（D3） | 「无法识别（功效不足附 MDE₈₀）」与「无效」判决词分立（§1 口径行，02 号人裁）；CI 上界排除带随报（E-03/E-10/E-11 注记行） | ③（CI 排除带承担 TOST 职能，未做正式 TOST） |
| 16 | 校准不确定度门（D4） | ②'=Venn-ABERS 区间宽度门（E-28 修订）；⑤'=Kelly 按 edge 不确定度收缩（Baker & McHale） | 对齐（E-28②' 两引文核实有效，§6） |
| 17 | 对照装置（领域内非常规） | 安慰剂（E-15/L-06）、同接受率（E-03/L-07）、反事实基线（E-02/L-10）、同源恒等式内检（E-04/L-05、§3#31） | ②（装置性，不构成选择门） |
| 18 | 停止规则 | E-34 停机认识论 + E-36 收缩五级（CLV 主钟/探索钟）+ H8 漂移监测触发器（预注册 25 注册数） | ②（无文献对应物，见 §3-S6） |
| 19 | 重开/修订纪律 | L-30 五类重开 + append-only 修订人裁（E-41 主事件修订 1–4 先例） | ②（文献对应物只有「协议修正案」惯例，无类目化纪律） |
| 20 | 全成本判读 | 扣水（13%/35%）+税（20%）+执行摩擦三重口径；逐票 breakeven δ=(1−oq)/o（§1，02 号人裁） | ②（文献常规只净 vig；见 §3-S4） |

---

## 2. 差集清单（①业界有我们没有——真缺口）

### G1. PBO/CSCV 后验过拟合概率（真缺口，已被库内裁定了结，重开条件在账）

- **文献面**：Bailey et al. 2017 [源2]——CSCV 把样本做组合对称切分，度量「样本内最优在样本外落入下半区」的概率；这是 de Prado 族**唯一**能在不增加数据的前提下量化「全阴回测本身可信度」的仪器（即「我们的阴性是搜索充分的阴性还是过拟合噪声」的元判据）。
- **库内现状**：§4.2(9) 条件采纳 → 票 33 可行性核验=**不可**（试验账窗口聚合串+批量写入戳，逐期时序不可复原=账的形态设计非损坏）；协议未动；「未来轮次若落账持久化逐期观测可重开」（reports/33-pbo-feasibility.md）。
- **缺口性质**：真缺口（仪器位空置），非违约——库内裁定在先（2026-11-10 B 批，人裁 G-10 条件裁定以证据了结）。**不翻案**。
- **影响判读**：缺 PBO 不增加假阳性（我们不靠它放行）；代价是**全阴结论的元可信度无后验量化**，只能靠功效账（E-38 ③、03-power-audit）与覆盖账（§4.1）承担。当前主风险在覆盖不在统计（§4.3），与该缺口优先级一致=低。
- **归类建议（供票 07）**：不动（重开条件已注册）；若未来轮次按账形态重设计落账，走 L-30 类②（口径纠正）开票。

### G2. DSR 完整形（试验方差项折减）——与 G1 同根

- **文献面**：Bailey & López de Prado 2014 [源3]——DSR 折减门槛 SR₀ 依赖**试验间方差** V[{SRₙ}]，与 G1 同样要求试验矩阵带时序。
- **库内现状**：E-28⑥' 已落「DSR 式 max-z 折减报告（N=注册总尝试数）」——报告层、EV/z 域适配版（Sharpe 非本项目主量纲）。缺的是 V[{SRₙ}] 项（同 G1 根因）与偏度/峰度校正（本项目注级 ROI/δ 量纲下不直接适用）。
- **缺口性质**：真缺口（弱）——⑥' 已覆盖 DSR 的主要机能（N 试验折减），缺项属精度层非门层。
- **归类建议**：与 G1 同处置（同账形态根因，不单开）。

### G3. RC/SPA 自助法 omnibus（平稳 bootstrap 零分布，策略收益族）

- **文献面**：White 2000 [源7] / Hansen 2005 [源8] / Politis & Romano 1994 [源12]；体育投注域应用先例=Lyócsa & Výrost 2018 网球 [源14]。
- **库内现状**：门职能已由 BH/Holm/RW 参数 p 值族承担（EM-1 晋升门、S1 RW、E-48 轮级单家族），且 RW stepdown 功效 ≥ SPA ≥ RC（B 族内序），实现含合成校准（PR#301）——**门功能无缺口**。真正空置的是「策略收益时序的依赖稳健自助检验」——当前零存活策略、零真金注（E-35 未触发），**无对象面**。
- **缺口性质**：仪器位空置（前瞻性），非现行缺口。SPA 的独有价值（对劣质候选稳健）在我们的结构里由「断供 p=1.0 入族、族定义钉死」（E-32 修订 C）承担同职能。
- **归类建议**：不动；E-35 触发（探针 CLV 双条件）后如需策略级收益检验，在真金阶梯票内按 Hansen 2005 协议补自助 omnibus（届时走 L-30 类①/③皆不通、按新票开）。

> ①合计 3 项：G1（已了结/低优先）、G2（G1 同根/弱）、G3（无对象面/前瞻）。**无 P0 级缺口**——与 E-38「方法栈无 P0 级缺口（五柱处前沿侧）」结论互证。

---

## 3. 过严清单（②我们有而业界常规没有——逐条假阴性风险判读）

### S1. 预注册+冻结（研究项目级、人裁制）

- **业界**：量化金融研究**无**预注册常规（de Prado 族最近似的只有试验矩阵留痕主张 [源4]）；体育科学在建议层（Mesquida 2022 [源23]；Registered Reports [源25]）；心理学/医学为主流实践 [源24]。
- **我们的严处**：判据/门值先于读数冻结且部分到代码级（H8 门值 commit `6af154f` 先于首读写死，E-42）。
- **假阴性风险判读**：**有，但已被机制吸收**——协议错配会结构性杀死真效应（实证：E-41 主事件规则与 JC 开售窗错配，首个达门事件中位早于开售 9.5–13 天）；吸收机制=覆盖账前置件 + append-only 修订人裁（E-41 修订 1–4 先例：不弃题、修订留痕后按修订规则复算再判）。残余风险：修订通道依赖人裁介入频率。**无翻案建议**。

### S2. 确认窗只碰一次、失败即死

- **业界**：计量族=多重校正后单次检验（同族）；de Prado 派会以 CSCV 复用数据估计过拟合概率来缓解单次切分脆弱性 [源2]。
- **我们的严处**：三窗各碰一次 + 确认窗密封（E-32/E-40/E-41/E-48 两段式 holdout 把「不消费」变成机械结果）。
- **假阴性风险判读**：**残余风险真实存在**——单次确认窗的抽样噪声可杀死边际真效应；缓解=确认窗只接 BH/RW 过门后的验证窗幸存者（前置过滤已压假阳），且停止条件触发即关门不重复消费（E-40 §6.3）。学术等价替代（CSCV）恰是 G1 缺口——两清单耦合。**判读：严而正当，残余风险已被「验证窗幸存前提」结构性压低；不构成调整项**（E-32 人裁冻结）。

### S3. BH 族=轮级全候选（含断供/零行者 p=1.0 入族）

- **业界**：常规按论文/假设族校正；Harvey-Liu-Zhu 主张 t≥3 严格化 [源5]；体育 ML 文献普遍**不校正**[源16][源23]。
- **我们的严处**：族定义钉死为该轮进入验证窗的全部候选、一轮 EM 全 facet 合并单家族（E-32 修订 C；E-48 m=41 实证：名义最小 p=0.057→adj≈0.92）。
- **假阴性风险判读**：**有且已在库内显形**（E-48 ③h 案例即被 41 分母吞掉）——但这是 Harvey/de Prado 方向的正确行为（base-rate 防御：搜索越广、边际 p 越不可信）；RW 临界 z≈2.89 功效代价已随报（票 32）。缓解=重开通道 L-30③（功效改善）。**判读：严而同向于文献前沿；不构成调整项。**

### S4. 全成本判读（13% 抽水 + 35% 池水 + 20% 税 + 执行摩擦）

- **业界**：计量投注文献常规只净 vig；税与执行摩擦少见于判读门（多在敏感性段）。
- **我们的严处**：一切 EV 读数三重口径后才进判读（§1/E-01/E-25/E-31）。
- **假阴性风险判读**：**历史上真产生过假阴性型误伤**——「X pp < Y% 抽水」直比句式把结构面读数错杀了三处（E-32 EV≥3% 地板理由、§5-1 D-06、§5-16），已被 02 号人裁（2026-11-12，票 07）以逐票 breakeven δ=(1−oq)/o 量纲修正，追溯注记三行立指针、解锁由重判读数说话不自动重开。**判读：冲突已裁定，修正通道已在运行；本票不新增建议**（裁定指针=§1 口径行、L-30）。

### S5. MDE₈₀「无法识别」判决词分立

- **业界**：Altman & Bland 原则 [源26] 在多数应用文献未被制度化（小样本阴性照写 "no effect" 的现象见 [源23]）。
- **假阴性风险判读**：**无**——该装置是防假阴性装置（功效不足时禁写阴性、只写无法识别并附数）；它把 E-12 型误判（点估计恰为随机被判「先行不存在」→ 人裁降级）制度性排除。严而不伤。

### S6. 停止规则 + 收缩五级 + 漂移监测（E-34/E-36/E-42）

- **业界**：无对应物（学术研究项目不设停机/收缩预案；量化基金的风控停机属从业面=票 02 域）。
- **假阴性风险判读**：**间接、低**——停机压缩的是搜索覆盖而非单检验功效；阴性终局合法性（map.md 建图裁定）+ E-34「已搜索空间内未发现」措辞 + H8/E-42 漂移触发重扫（含修订 2 慢性趋势红态注记）构成覆盖侧的补偿回路。残余风险=「停止过早」的覆盖断言依赖 §4.1 边界表持续维护（机制在）。

### S7. 六步门多维连乘（E-28）与真金阶梯（E-35）

- **业界**：学术投注论文常规只有 ROI 显著性单门；多维门（来源声明/分族校准+Venn-ABERS 区间宽度/CLV 审计/全成本/分数 Kelly/总尝试数校正）无文献对应。
- **假阴性风险判读**：**真金面上有连乘通过率下降的数学事实**，但（a）门链已被人裁压缩（2026-11-11 裁 7：「EM 幸存者+历史回放 CLV 显著为正→短前向确认→人裁」）；（b）体系定位=验证场非利润中心（E-31 税墙人裁）——连乘的代价被真金量级（¥1000 级）匹配。**判读：严而与定位自洽；不构成调整项**（裁定指针=E-35 定位澄清行、E-31）。

### S8. 对照四装置（安慰剂/同接受率/反事实基线/同源恒等式内检）

- **业界**：安慰剂是医学/实验科学标准装置；同接受率对照、flat-k 反事实、恒等式内检（Σπ≡1/ΣΔ≡0/EV≤−haircut）在体育投注文献**非常规**（恒等式内检最近似的文献形态是去晦文献的结构分解 [源17][源15]）。
- **假阴性风险判读**：**≈0**——装置性仪器（抓伪迹/抓选择偏差/抓装载虫），不构成选择门、不参与连乘；只降低假阳性。E-15（安慰剂救线）、E-45（恒等式抓三尾格漏装）、E-46（钉值表抓结算虫）三例为实证效力。

### S9. 重开纪律五类（L-30）

- **业界**：无类目化对应物（临床试验有协议修正案/SAP 冻结惯例，无「重开理由枚举」制度）。
- **假阴性风险判读**：**无（该装置本身即反假阴性）**——L-30 的立法动机正是外部评审证明「冻结可被无效理由制造」（E-22 单腿外推、pp vs 抽水直比、功效不足误写阴性三实案）；五类枚举+重判读数说话=既防乱重开也防乱封死。

> ②合计 9 项。假阴性风险真实存在且未被完全吸收的：**S2（单次确认窗抽样噪声，与 G1 耦合）、S3（轮级大分母，E-48 已显形）**——两者都是文献前沿同向的严格（Harvey/de Prado 方向），缓解通道（验证窗前置过滤、L-30③ 功效改善重开）已在账。其余 7 项或被机制吸收（S1/S4/S7）、或无假阴性风险（S5/S6 间接/S8/S9）。

---

## 4. 同形异门（③同形但门/措辞不同处）

- **D1 多重校正实现**：计量族=平稳 bootstrap 零分布的 RC/SPA/RW [源7][源8][源9]；库内=参数 p 值（CLT/聚类 SE）上的 BH/Holm/RW + 合成世界校准（票 32：300 次重放，假阳率 18.7%→0.7%）。门职能同（族级假阳控制），零分布构造异；库内对 RW 的功效代价（临界 z≈2.89）有随报注记——文献实现常规不含自校准，库内更深。
- **D2 max-z 折减**：DSR=试验 Sharpe 方差解析式 [源3]；⑥'=N（注册总尝试数）报告层折减 [E-28 修订]。同族（N 试验期望最大折减思想），异实现（缺方差项=G2）。
- **D3 数据复用哲学**：CSCV 组合复用样本估计过拟合 [源2] vs 三窗各碰一次的选择纪律（E-32）。**形似冲突、目的不同**（过拟合量化 vs 选择纪律），且 PBO 可行性已人裁了结（§4.2(9)，票 33）——**已裁定的分叉，不翻案**。
- **D4 embargo/purging**：AFML purged K-fold+embargo [源4] vs 库内窗界两侧 14 日 embargo+expanding refit（E-32 修订 D、E-40）。同形；purging 在赛果预测（无重叠标签）需求弱，库内适配正确。
- **D5 等价性判读**：正式 TOST（临床/心理等价检验常规）vs 库内「无法识别/无效分立+CI 上界排除带」（§1、E-03/E-10/E-11 注记）。同推论职能、异门（未做正式 TOST、以排除带报告替代）；与 [源26] 原则一致。
- **D6 试验注册**：ClinicalTrials.gov/注册报告 [源24][源25] vs 库内 append-only 试验账+总账（L-17：全阴入账+预期假阳 m 行）。同形异门——注册库不强制负结果回填，库内账更强。
- **D7 去晦协议**：底稿 03 建议「Shin 默认无脑标配」（承 Štrumbelj 2014）；人裁（§5-18，票 27）裁「avgc 简单归一为协议主锚+门余量小于带位移参照值时强制 Shin 双读」。**冲突标注：人裁在后且有实测依据**（三法切换 gap 位移超门：Shin max 1.41pp），E-45 后续触发 Shin 条款兑现（21/22 头条格）=裁定被数据验证。**不翻案**（裁定指针=edge-ledger §5-18 人裁落定行）。
- **D8 收盘锚信任**：文献默认收盘=真值（C4 族）；库内 E-06 自证 + FD 断点隔离 + 断点哨兵 + E-29 分段口径 C。同形（收盘锚），库内多一层断点治理（L-21/L-24）。
- **D9 CLV 判读**：从业面「持续正 CLV=长期盈利」（Pinnacle 系，底稿 14 已录）；Whelan 反例（正 CLV 十分位多数仍亏、边际门槛 caveat）[源22]；库内 E-30 把 CLV 门建立在 σ 实测功效推导上且**自知**「CLV edge≈EV edge 假设未验证」（§4.1#8 σ_CLV 待探针实测后重跑 E-30）。**边界互证非冲突**——Whelan 与 §4.1#8 同向；裁定指针=E-30 复盘行、§4.1#8。
- **D10 评估指标栈**：RPS+配对 DM+log loss（C3）vs 库内 E-40/S2 完整复现。已对齐（含 Wheatcroft log-loss 主张，§4.2(7)）。

---

## 5. 结论摘要（供票 07 汇票）

1. **验证轴对外对标：无 P0 级缺口。** 计量多重检验族库内已在功效最优端（RW stepdown 生产化+合成校准）；de Prado 族的缺口集中在「试验矩阵无逐期时序 → PBO/DSR 完整形不可算」，已被人裁以证据了结且重开条件在账（G1/G2，低优先）。G3 为前瞻性仪器位空置（无对象面）。
2. **真缺口 3 项全部低优先**（G1 已了结/G2 同根弱/G3 前瞻），均不建议自动重开——归类建议：G1/G2 不动（重开条件已注册）、G3 挂 E-35 触发后按需。
3. **更严 9 项**中假阴性风险真实且未完全吸收的仅 S2/S3 两项，且均为文献前沿同向严格（Harvey-Liu-Zhu t≥3 / de Prado N 试验折减方向），缓解通道在账（验证窗前置过滤、L-30③）。其余 7 项或被机制吸收或无假阴性风险。
4. **与库内人裁的冲突 2 处**（§4-D3 CSCV 哲学、§4-D7 Shin 主锚），均已裁定且裁定被后续数据验证，本票只标注不翻案（§7）。

---

## 6. 底稿 03/14 结论时效核对

| 底稿结论 | 核对结果 |
|---|---|
| 03：DC 1997 仍为行业标准、模型≈收盘赔率难以稳定超越 | 仍有效（Bunker & Sušnjak 2022 综述 [源16]、Berrar et al. 2019 [源15]、Bunker-Yeung-Fujii 2024 综述 [源29] 一致确认；后者至今仍为 arXiv 2403.07669/书章形态，未出期刊版——03 引用未过期） |
| 03：penaltyblog MIT 活跃（1.12.1, 2026-09-10 核实） | 库内 2026-09-12 核实在先，间隔 2 个月无失效信号；如需再核归票 02（从业者面） |
| 03：「直接用 Shin，默认无脑标配」 | **与 §5-18 人裁（avgc 简单归一主锚+Shin 强制双读）分叉**——裁定在后且有位移实测依据，E-45 触发条款兑现=裁定被验证。底稿该行读作历史建议，现行口径以 §5-18 为准（冲突标注，不翻案） |
| 14：Pinnacle 收盘线效率、+1~3% CLV 即强表现 | 仍有效；Whelan 反例 [源22] 补充边界（正 CLV≠盈利，边际门槛）——与库内 §4.1#8 待验项同向，无冲突 |
| 14：「OPAP 研究」（引文原为 ResearchGate 泛指） | **引文钉正**：Kalaitzakis 2021, *Journal of Prediction Markets*（开/收盘四年样本）[源19]；结论（垄断慢书开→收盘漂移）仍有效 |
| 14：Kaunitz 2017「赔率滞后+市场 rigged」 | 仍有效（arXiv:1710.02824）；库内 E-09/E-13/E-41 已把「滞后可交易」面在 JC 语境独立否定——底稿结论与账本不冲突（底稿当时即标注「触发频率与幅度需回测校准」） |
| E-28②' 引文 Vovk & Petej 2014、Manokhin & Grønhaug 2026 | **核实为真且现势**：后者=arXiv:2601.19944（2026-01-19，「Classifier Calibration at Scale」，Venn-ABERS 平均 log-loss 降幅最大）[源28]——E-28②' 区间宽度门的文献支撑现行有效 |

---

## 7. 冲突汇总（与库内人裁分叉——只标注，不翻案）

| # | 分叉 | 裁定指针 | 本票处置 |
|---|---|---|---|
| 1 | CSCV 数据复用哲学 vs 三窗各碰一次（D3） | edge-ledger §4.2(9)（票 33 人裁 G-10 条件裁定以证据了结）；E-32 冻结 | 标注；G1 按已了结口径登记 |
| 2 | Shin 默认（底稿 03）vs 简单归一主锚+Shin 双读（D7） | edge-ledger §5-18 人裁落定（票 27，2026-11-10）；E-45 Shin 触发条款兑现 | 标注；底稿行读作历史建议 |
| 3 | CLV 门唯一准绳 vs Whelan「正 CLV≠盈利」（D9） | 非冲突：E-30 复盘「σ_CLV 待实测后重跑」+ §4.1#8 | 边界互证；Whelan 归入 §4.1#8 待验项的外部佐证 |

---

## 8. 源列表

**de Prado 回测方法论族**
1. Bailey, D.H., Borwein, J.M., López de Prado, M. & Zhu, Q.J. (2014). "Pseudo-Mathematics and Financial Charlatanism: The Effects of Backtest Overfitting on Out-of-Sample Performance." *Notices of the AMS* 61(5) 458–471.
2. Bailey, D.H., Borwein, J.M., López de Prado, M. & Zhu, Q.J. (2017). "The Probability of Backtest Overfitting." *Journal of Computational Finance* 20(4). https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf
3. Bailey, D.H. & López de Prado, M. (2014). "The Deflated Sharpe Ratio: Correcting for Selection Bias, Backtest Overfitting, and Non-Normality." *Journal of Portfolio Management* 40(5) 94–107. https://www.davidhbailey.com/dhbpapers/deflated-sharpe.pdf
4. López de Prado, M. (2018). *Advances in Financial Machine Learning*. Wiley.（ch.7 purged K-fold/embargo；ch.11/13/14 回测与试验留痕）
5. Harvey, C.R., Liu, Y. & Zhu, H. (2016). "…and the Cross-Section of Expected Returns." *Review of Financial Studies* 29(1) 5–68.
6. Harvey, C.R. & Liu, Y. (2015). "Backtesting." *Journal of Portfolio Management* 42(1) 13–28.

**计量经济多重检验族**
7. White, H. (2000). "A Reality Check for Data Snooping." *Econometrica* 68(5) 1097–1126. https://onlinelibrary.wiley.com/doi/abs/10.1111/1468-0262.00152
8. Hansen, P.R. (2005). "A Test for Superior Predictive Ability." *Journal of Business & Economic Statistics* 23(4) 365–380.
9. Romano, J.P. & Wolf, M. (2005). "Stepwise Multiple Testing as Formalized Data Snooping." *Econometrica* 73(4) 1237–1282.
10. Romano, J.P. & Wolf, M. (2016). "Efficient computation of adjusted p-values for resampling-based stepdown multiple testing." *Statistics and Probability Letters* 113 38–40.
11. Clarke, D. (2020). "The Romano–Wolf multiple-hypothesis correction in Stata." *Stata Journal* 20(4)（rwolf/rwolf2 实现）. https://www.damianclarke.net/computation/rwolf2.pdf
12. Politis, D.N. & Romano, J.P. (1994). "The Stationary Bootstrap." *JASA* 89(428) 1303–1313.
13. Sullivan, R., Timmermann, A. & White, H. (1999). "Data-Snooping, Technical Trading Rule Performance, and the Bootstrap." *Journal of Finance* 54(5) 1647–1691.
14. Lyócsa, Š. & Výrost, T. (2018). "To bet or not to bet: A reality check for tennis betting market efficiency." *Applied Economics* 50(20) 2251–2272. https://doi.org/10.1080/00036846.2017.1394973

**体育赛果预测与投注验证**
15. Berrar, D., Lopes, P. & Dubitzky, W. (2019). "Incorporating domain knowledge in machine learning for soccer outcome prediction." *Machine Learning* 108(1)（特刊导言；底稿 03 已录，交叉核对）.
16. Bunker, R. & Sušnjak, Ž. (2022). "The Application of Machine Learning Techniques for Predicting Match Results in Team Sport: A Review." *Journal of Artificial Intelligence Research* 74. https://www.jair.org/index.php/jair/article/view/13509
17. Constantinou, A. & Fenton, N. (2012). "Solving the Problem of Inadequate Scoring Rules for Assessing Probabilistic Football Forecast Models." *JQAS* 8(1)（底稿 03 已录）.
18. Diebold, F.X. & Mariano, R.S. (1995). "Comparing Predictive Accuracy." *JBES* 13(3) 253–263.
19. Kalaitzakis, E. (2021). "Market efficiency and the Greek fixed-odds betting market." *Journal of Prediction Markets*. https://www.sciencedirect.com/science/article/abs/pii/S1450219421000281
20. Albertsen, J. "Efficiency of the Football Betting Market." CBS 工作论文. https://research-api.cbs.dk/ws/portalfiles/portal/60750333/237159_final_digital.pdf
21. Kaunitz, L., Zhong, S. & Kreinovich, V. (2017). "Beating the bookies with their own numbers — and how the online sports betting market is rigged." arXiv:1710.02824（底稿 03/14 已录，交叉核对）.
22. Whelan, K. "The Truth about Closing Line Value." https://www.karlwhelan.com/sportsbetting/the-truth-about-closing-line-value（NBA 三季 ~3.5 万条报价的 CLV 十分位分析；作者为 UCD 经济学家）.

**元科学规范**
23. Mesquida, C. et al. (2022). "Replication concerns in sports and exercise science: a narrative review of selected methodological issues in the field." *Royal Society Open Science* 9(12) 220946. https://royalsocietypublishing.org/rsos/article/9/12/220946/96379/
24. Nosek, B.A., Ebersole, C.R., DeHaven, A.C. & Mellor, D.T. (2018). "The preregistration revolution." *PNAS* 115(11) 2600–2606.
25. Chambers, C.D. & Tzavella, L. (2022). "The past, present and future of Registered Reports." *Nature Human Behaviour* 6(1) 29–42. https://www.nature.com/articles/s41562-021-01193-7
26. Altman, D.G. & Bland, J.M. (1995). "Absence of evidence: evidence of absence?" *BMJ* 311 485.
27. Vovk, V. & Petej, I. (2014). "Venn-Abers Predictors." arXiv:1211.0025.
28. Manokhin, V. & Grønhaug, N. (2026). "Classifier Calibration at Scale: An Empirical Study of Model Calibration Methods." arXiv:2601.19944.

**时效核对补充源**
29. Bunker, R., Yeung, C. & Fujii, K. (2024). "Machine Learning for Soccer Match Result Prediction." arXiv:2403.07669（书章/preprint；底稿 03 已录，核对未过期）.

**库内指针**（对照对象，全部已读）：`docs/plans/edge-ledger.md` §0/§1/§3/§4、§2 家族 E（E-06/E-28/E-29/E-30/E-32/E-33/E-34/E-35/E-36/E-37/E-38/E-42/E-45/E-48）；`docs/plans/lessons/L-01…L-30`；`docs/plans/goalx-quant/research/03-prediction-modeling.md`、`14-edge-and-expected-returns.md`；`.scratch/autoresearch-20261107/reports/32-rw-stepdown-first-week.md`、`33-pbo-feasibility.md`（经总账 §4.2 转引）。
