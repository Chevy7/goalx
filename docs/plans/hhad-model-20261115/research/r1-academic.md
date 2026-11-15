# R1 学术文献：足球让球盘（handicap）结果建模谱系

- 票：`.scratch/hhad-model-20261115/issues/01-r1-academic-handicap-modeling.md`
- 日期：2026-11-15；调研人：ZCode（wayfinder R1）
- 方法：WebSearch + 一手来源核对（arXiv 摘要、期刊页、VU 开放获取全文、CEPR VoxEU 摘要）。
  关键论文尽量拿到摘要或全文级证据（Koopman & Lit 2019 拿到出版商全文）。

---

## 0. 术语对齐

- **European handicap / whole-goal handicap（EH）**：整数线让球、三向盘（让后胜/平/负），
  平局保留为独立结果——即票面 JC 整数线让球胜平负的结构。
- **Asian handicap（AH）**：半球/四分之一线为主、二向盘 + push/退款语义。
- **supremacy**：主队净胜球的期望/潜变量（Rue & Salvesen 2000 的术语）。
- 评估口径：RPS（三向概率质量）、校准（calibration / probability extraction）、
  EV/ROI（对市场基准的下注模拟）。

---

## 1. 直接建模让球修正后结果的模型族

### 1.1 比分分布聚合（score-distribution → 任意盘口聚合推导）

goalx 现有路径（DC 模型 + score matrix 聚合）的学术谱系：

- Maher (1982) 独立泊松攻防强度框架的开创：
  [Statistica Neerlandica 36(3):109–118, doi:10.1111/j.1467-9574.1982.tb00782.x](https://doi.org/10.1111/j.1467-9574.1982.tb00782.x)
- Dixon & Coles (1997)：低比分相关性修正 + 时间衰减权重；直接动机就是检查对
  fixed-odds 市场的可利用低效（论文标题即 "…and Inefficiencies in the Football
  Betting Market"）：
  [JRSS-C 46(2):265–280, doi:10.1111/1467-9876.00065](https://rss.onlinelibrary.wiley.com/doi/abs/10.1111/1467-9876.00065)
  （~934 引用）
- Karlis & Ntzoufras (2003)：双变量泊松，共享分量 λ3 提高平局拟合/预测——
  独立泊松的已知弱点是低估平局：
  [The Statistician 52(3):381–393](http://www2.stat-athens.aueb.gr/~jbn/papers2/08_Karlis_Ntzoufras_2003_RSSD.pdf)
- McHale & Scarf (2007)：copula（Poisson/负二项边际，一般依赖结构）：
  [Statistica Neerlandica 61(4):432–445, doi:10.1111/j.1467-9574.2007.00368.x](https://onlinelibrary.wiley.com/doi/abs/10.1111/j.1467-9574.2007.00368.x)
- Boshnakov, Kharrat & McHale (2017)：双变量 Weibull 计数 + Frank copula，
  显著优于泊松类基准：
  [IJF 33(2):458–466](https://ideas.repec.org/a/eee/intfor/v33y2017i2c458-466.html)
- Koopman & Lit (2015)：状态空间动态双泊松，优于静态：
  [JRSS-A 178(1):167–189](https://academic.oup.com/jrsssa/article-abstract/178/1/167/7058470)

**实证口径与市场基准**：Koopman & Lit (2019) 的下注模拟（最高正 EV 下 1 单位，
10–20 家书商平均赔率）中，**所有**纯历史数据模型（含动态双泊松）都未能战胜
书商（六联赛合计单位损益全为负）——结论原文："none of the models considered are
able to beat the bookmaker"。即：该族在 RPS 口径最强，EV 口径（不含市场信息时）
不赢市场。

### 1.2 净胜球 / supremacy 分布建模（margin 分布 → 任意线的三向+push 概率）

这是与让球盘结构**最同构**的族：goal-difference pmf 在任意整数线上天然给出
胜/push（平局保留）/负三格概率。

- Karlis & Ntzoufras (2009)：贝叶斯 Skellam（泊松差分布）直接建模 goal
  difference，且证明不必依赖泊松原假设：
  [IMA J. Management Mathematics 20(2):133–145, doi:10.1093/imaman/dpn026](https://doi.org/10.1093/imaman/dpn026)
- Koopman & Lit (2019)：score-driven 动态 Skellam。六联赛、17 季、约 1.5 万次
  预测的系统对比（RPS + Diebold–Mariano 检验 + 下注模拟）：
  [IJF 35(2):797–809, doi:10.1016/j.ijforecast.2018.10.011](https://doi.org/10.1016/j.ijforecast.2018.10.011)
  （开放全文：[VU repository PDF](https://research.vu.nl/ws/portalfiles/portal/151597369/Forecasting_football_match_results_in_national_league_competitions_using_scoredriven_time_series_models.pdf)）
  结论（原文）：**双泊松（比分对）预测精度最高；动态 Skellam（净胜球）在下注
  模拟中最省钱（六联赛合计损失最少）；两者都胜过基准与其他对手**。
- Rue & Salvesen (2000)：supremacy 参数化的经典（修改泊松 + MCMC 时变攻防），
  英超 1997–98：
  [The Statistician 49(3):399–418](https://www.jstor.org/stable/2681065)（~420 引用）

### 1.3 有序 logit/probit（三向直接分类器；潜变量即 supremacy）

- Koning (2000)：有序 probit（荷甲，竞争平衡研究）：
  [The Statistician 49(3):419–431](https://pure.rug.nl/ws/files/3135190/2801.pdf)
- Goddard & Asimakopoulos (2004)：带协变量的有序 probit + fixed-odds 市场效率：
  [Journal of Forecasting 23(1):51–66](https://doi.org/10.1002/for.877)
- Hvattum & Arntzen (2010)：ELO + 有序 logit，后续文献的标准基准之一：
  [IJF 26(3):460–470, doi:10.1016/j.ijforecast.2009.10.002](https://ideas.repec.org/a/eee/intfor/v26yi3dp460-470.html)（527+ 引用）
- Koopman & Lit (2019) 同框架下：score-driven 有序 probit **几乎从不**比
  双泊松/Skellam 更准（ARPS ~0.194–0.217，各联赛均非最优），下注模拟也最差。
  动态前身：Fahrmeir & Tutz (1994)、Knorr-Held (2000)、Cattelan, Varin & Firth
  (2013) 动态 Bradley–Terry。

**实证总结**：有序族便宜、可解释，但在所有已发表的系统对比中未胜过比分/净胜球
族；其 cutpoint 结构可平移到任意让球线（κ 随线移动），但**未找到**以「线条件
有序模型预测让球胜平负」为主题的专门论文（见 §4 稀缺说明）。

### 1.4 盘口专用模型（线条件二向 / AH 直接建模）

- Constantinou (2020/2022)：**第一篇专门为预测与检验 AH 市场而建的模型**——
  球队评级 + 混合贝叶斯网络，13 个英超赛季，按「预测概率 vs 挂牌赔率」全阈值
  扫描做 ROI/总利润与等目标利润下的方差比较；结论：AH 市场**与 1X2 市场共享
  同样的低效**（既有差异也有相似）：
  [arXiv:2003.09384](https://arxiv.org/abs/2003.09384)；
  期刊版 Journal of Sports Analytics (2022), doi:10.3233/JSA-200588。

### 1.5 赔率/线信息增强族（odds-informed）

- Hubáček, Šourek & Železný (2019)：系统性特征工程对比，赔率类特征信息量最大，
  部分设置下盈利：
  [IJF 35(2):783–796, doi:10.1016/j.ijforecast.2019.01.001](https://www.sciencedirect.com/science/article/abs/pii/S016920701930007X)
- Wunderlich & Memmert (2018)：赔率驱动的 ELO（"The Betting Odds Rating
  System"）击败经典 ELO：
  [PLOS ONE 13(6):e0198668](https://journals.plos.org/plosone/article?id=10.1371/journal.pone.0198668)
- Egidi, Pauli & Torelli (2018)：贝叶斯融合历史比分与赔率，优于任一单源：
  [Statistical Modelling 18(5–6):436–459](https://arxiv.org/abs/1802.08848)
- Wilkens (2021) 综述：ML 时代体育预测与下注模型，准确率天花板 ~70%：
  [arXiv:2112.07721](https://arxiv.org/abs/2112.07721)

### 1.6 评估方法论锚点

- RPS 引入足球概率评估：Constantinou & Fenton (2012), JQAS 8(1)
  （[PDF](http://constantinou.info/downloads/papers/solvingtheproblem.pdf)；
  Epstein 1969 为 RPS 原始出处）。
- 赔率去水 → 校准概率：Štrumbelj (2014), IJF 30(4):934–943
  （赔率隐含概率经去水后即为校准良好的预测）。
- 「为盈利而非准确率训练」：Walsh et al. (2023), Machine learning for sports
  betting: should forecasting models be trained to minimize accuracy?（Bath）。

---

## 2. 「比分模型推导 vs 直接建模盘口结果」的对比结论

已发表的正面碰撞只有三组，且都在**三向结果**层面（无让球线条件下）：

1. **Goddard (2005)**，[IJF 21(2):331–340](https://www.sciencedirect.com/science/article/abs/pii/S0169207004000676)：
   有序 probit（结果直建）vs 双泊松（比分推导）在预测表现上**大体相当**——
   「两族预测表现相似」是被广泛引用的结论。
2. **Koopman & Lit (2019)**（证据最硬）：信息逐级压缩（比分对 → 净胜球 →
   胜平负符号）**单调损失预测信息**：RPS 上双泊松最优、Skellam 次之、有序
   probit 几乎从不最优；但**下注模拟中动态 Skellam 反而最好**（少输钱）。
   两种「直接建模」（符号或净胜球）都没有在概率质量上赢过比分模型。
3. **Egidi & Torelli (2021)**，[Social Indicators Research 156(2):801–813,
   doi:10.1007/s11205-020-02293-z](https://doi.org/10.1007/s11205-020-02293-z)：
   四个贝叶斯模型（goal-based vs result-based）的比较**"inconclusive"**
   （作者自述），贡献在校准/诊断工具而非分出胜负。

**什么条件下直接/专用模型有优势**（文献拼图）：

- **EV/下注口径、且特征含市场信息时**：纯历史数据的直接模型不赢市场
  （Koopman & Lit 2019 下注模拟）；唯一有正收益证据的方向是把赔率/线信息放进
  特征或先验（Hubáček 2019；Egidi-Pauli-Torelli 2018；Rue & Salvesen 2000 的
  lagged-odds prior；Constantinou 2022 对 AH）。Koopman & Lit 2019 明文建议：
  「改进应指向更多更好的解释变量，而不是从噪声数据里榨信息的更好模型」。
- **平局格（= EH/整数线的 push 格）**：比分族的已知短板是平局校准，双泊松/
  DC 修正专门改善它（Karlis & Ntzoufras 2003；Dixon & Coles 1997）——对 JC
  整数线让球平局格的建模质量，这是最直接相关的证据。
- **样本量**：Koopman & Lit 2019 用 1.5 万场外样本才稳定排序；小样本下更省
  参数的直接模型（有序/ELO）未必吃亏（Hvattum & Arntzen 2010 是低成本强基准）。
- **未找到**：在「给定让球线的条件三向分类 vs 比分聚合」这一精确对比上，没有
  找到任何直接对撞的论文——这是文献空白（见 §4）。

---

## 3. 让球线作为特征的三种处理先例

### 3a. 线/赔率进特征（feature）

- Hubáček et al. (2019)：赔率特征在特征工程对比中信息量最大、下注最有利
  （上文链接）。
- Wunderlich & Memmert (2018)：赔率（含隐含信息）转成 ELO 评级特征（上文链接）。
- Egidi, Pauli & Torelli (2018)：赔率作为数据源进入贝叶斯似然/先验（上文链接）。

### 3b. 线条件化（conditioning：模型输出或先验以挂出的线为条件）

- Rue & Salvesen (2000)：**lagged-odds prior**——以书商赔率信息对 supremacy
  参数设先验，是「市场线条件化模型」的最早学术先例
  （[JSTOR](https://www.jstor.org/stable/2681065)）。
- Constantinou (2020/2022)：模型对挂牌 AH 赔率/线做全阈值 EV 扫描决策——
  预测与决策都以市场线为条件（上文链接）。
- Hegarty & Whelan (2023)：提出**考虑退款（push）质量的 AH 概率提取法**——
  整线/半线/四分之一线分别条件化处理，是「线类型条件化」的方法论先例：
  [UCD WP / EconStor](https://www.econstor.eu/handle/10419/296679)、
  [CEPR VoxEU 摘要](https://cepr.org/voxeu/columns/forecasting-soccer-matches-betting-odds-tale-two-markets)。

### 3c. 线分布建模（modelling the distribution over lines / margins）

- Karlis & Ntzoufras (2009) + Koopman & Lit (2019)：直接对 goal difference
  （= 让球线对应的净胜球量）建分布，Skellam 族（上文链接）。这是学术上存在
  的「线分布建模」实体。
- **未找到**：以「书商挂牌线的分布」为预测目标的论文（如预测开市线/收市线的
  分布）；也**未找到**「从 AH 线+赔率反推 supremacy 分布」的同行评议论文——
  已搜：`"Asian handicap" odds implied distribution supremacy margin devig
  converting line probability`（只命中从业者工具：ImpliedScore 计算器、
  Unabated 论坛、R `implied` 包）。此子问题诚实标注为文献空白，从业者方法
  存在但无学术锚。

---

## 4. European handicap（整数线三向让球）子支 vs 亚盘文献分野

**结论：学术文献里不存在以 "European handicap outcome modelling" 为名的建模
子支。** 三向让球在数学上是「调整比分后的 1X2」，其建模与效率证据全部折叠进
1X2/fixed-odds 文献；让球盘自身的文献几乎全部围绕亚盘（AH）。搜索过的查询：
`"European handicap" OR "three-way handicap" football betting market efficiency
academic study`、`"European handicap" odds market efficiency draw bias football
betting research paper`（命中者皆为投注指南或转述 1X2 结论）。

**EH/三向侧（实际是 1X2 文献）**：

- Cain, Law & Peel (2000)，"The Favourite-Longshot Bias and Market Efficiency in
  UK Football Betting"，Scottish Journal of Political Economy（2,855 场；UK
  固定赔率市场存在经典 favourite-longshot bias）：
  [ResearchGate](https://www.researchgate.net/publication/4920285_The_Favourite-Longshot_Bias_and_Market_Efficiency_in_UK_Football_Betting)
- Deschamps & Gergaud (2007)，"Efficiency in Betting Markets: Evidence From
  English Football"，Journal of Prediction Markets：主/客胜赔率正 FLB，**平局
  赔率呈反向（negative）偏差**——对 JC「让球平局格」定价最相关的异象：
  [ResearchGate](https://www.researchgate.net/publication/291191792_Efficiency_in_Betting_Markets_Evidence_From_English_Football)
- Direr (2013)，Applied Economics 45(3):343–356（12 家书商、21 个欧洲联赛，
  三向赔率 FLB）：[RePEc](https://ideas.repec.org/a/taf/applec/45y2013i3p343-356.html)
- Goddard & Asimakopoulos (2004)：fixed-odds 效率检验 + 有序 probit 工具箱（上文链接）。

**AH 侧（经济学/效率为主，建模仅一篇）**：

- Hegarty & Whelan (2023)，"Forecasting Soccer Matches with Betting Odds: A Tale
  of Two Markets"：252,690 笔投注、84,230 场（2011–2022）——**1X2 有显著
  FLB；AH 去水后无 FLB、是更有效的预测器**；四分之一线下约 3/4 的 AH 注单可能
  退款，其概率提取法显式处理 push；AH（如 Pinnacle 等低水位书商）损失率更低：
  [EconStor WP](https://www.econstor.eu/handle/10419/296679)、
  [VoxEU](https://cepr.org/voxeu/columns/forecasting-soccer-matches-betting-odds-tale-two-markets)
- Buhagiar, Cortis & Newall (2018)，"Why do some soccer bettors lose more money
  than others?"（AH 市场损失结构），J. Economic Psychology：
  [ScienceDirect](https://www.sciencedirect.com/science/journal/journal-of-economic-psychology)
- Hegarty, Whelan & Newall (2023)，"Do Gamblers Understand Complex Bets?
  Evidence from Asian Handicap Betting on Soccer"：**不可退款（整数/半线）注单
  损失更高**——整数线 push 语义对行为的影响：
  [MPRA 117244](https://mpra.ub.uni-muenchen.de/117244)
- Constantinou (2020/2022)：唯一 AH 专用**建模**文献（上文链接）。

**分野小结**：AH 文献焦点是市场效率与行为（push/退款语义、低水位、无 FLB）；
EH 没有自己的建模文献，工具箱由 1X2 有序模型 + 比分聚合构成，平局格校准是
它独有的技术难点（Deschamps & Gergaud 的平局偏差异象 + Karlis & Ntzoufras
的平局修正证据在此交汇）。

---

## 5. 推荐进入设计 bake-off 的模型族清单

给设计票（05）人裁的建议候选，按证据强度排序：

1. **DC/双泊松比分矩阵聚合（现有 goalx 路径，保留为基线）**——系统对比中
   RPS 最优的族，任意线（含整数线 push 格）由聚合天然给出；关键引文
   Dixon & Coles (1997)、Karlis & Ntzoufras (2003)、Koopman & Lit (2019)。
2. **Skellam 净胜球分布族（静态或动态）**——与让球结构同构度最高（净胜球
   分布 = 线分布），Koopman & Lit (2019) 下注模拟中最省钱，参数比双泊松更
   省；关键引文 Karlis & Ntzoufras (2009)、Koopman & Lit (2019)。
3. **有序 logit/probit 三向分类器（cutpoint 随让球线平移）**——最便宜的强
   基线（ELO/评级可作特征），虽未在对比中胜过比分族，但作为 sanity 对照与
   小样本备选值得进 bake-off；关键引文 Koning (2000)、Hvattum & Arntzen
   (2010)、Goddard (2005)。
4. **赔率/线信息增强（odds-informed）族：市场线进特征或先验，叠加在 1–2
   之上**——文献中唯一有 EV 口径正收益证据的方向，且 Koopman & Lit (2019)
   明示增量应来自解释变量；对 JC 盘口即把 JC 挂牌赔率/线作为特征或先验；
   关键引文 Rue & Salvesen (2000)、Hubáček et al. (2019)、Egidi-Pauli-Torelli
   (2018)、Wunderlich & Memmert (2018)。
5. **（可选，若未来打 AH 二向市场才需进）评级+贝叶斯网络盘口专用模型**——
   现存唯一 AH 专用建模先例；关键引文 Constantinou (2020/2022)。

评估口径建议随清单带入：RPS（Constantinou & Fenton 2012）、校准（Štrumbelj
2014 的赔率去水概率作为市场基准）、EV/ROI 下注模拟（Koopman & Lit 2019 设计）。

---

## 附：检索记录（未找到项）

- 「线条件三向分类器（整数线让球胜平负）专门建模论文」：未找到。最近邻是有序
  probit 三向模型（无条件化线）与 Constantinou 的 AH 二向 BN。
- 「预测挂牌线分布 / 从线+赔率反推 supremacy 分布」同行评议论文：未找到
  （仅从业者工具：ImpliedScore、Unabated、R `implied` 包）。
- "European handicap" 专属建模/效率文献：未找到；已被折叠进 1X2 文献（见 §4）。
