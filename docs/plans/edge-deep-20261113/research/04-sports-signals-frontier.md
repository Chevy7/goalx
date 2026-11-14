# 研究卡 04：体育量化信号前沿扫荡（2015+ 文献）

票：`issues/04-sports-signals-frontier.md` · 日期：2026-11-13 · 方法：网络文献研究（学界检索词，一手来源优先）
纪律：**外部材料只作先验不作证据**；证据分两档——【A】过同行评审且含时序外/样本外验证；【B】预印本/学位论文/厂商口径/回测未校正/摘要级未核。多重检验与选择性报告是本领域重灾区，宁可标「存疑」。

**换算基准（判读靶，来自票背景）**：JC 胜平负/让球单关抽水 ≈13.4%——逐票 breakeven：@o=2.0 需概率修正约 6.7pp；@o=8.0（隐含 q≈12%）处 0.9pp 即翻正。文献效应常报「概率 pp」或「ROI%」，一律先按赔率换算再比较，不做「X pp < Y% 抽水」直比。低抽水市场（欧洲 sharp 书 ~2.5%、交易所 ~2%）里 +1~5% ROI 的策略，平移到 JC 等价于需要额外 ~11pp 概率优势——**绝大多数文献效应量直接判死**。

---

## 卡 1：收盘线范式与「beat the closing line」的证据基础

- **出处**：Pinnacle 教育页 [What is Closing Line Value](https://www.pinnacle.com/betting-resources/en/educational/what-is-closing-line-value-clv-in-sports-betting)（厂商口径）；Stekler, Sendor & Verlander (2010, IJF，经 [Hubáček et al. 2019 文献综述](http://ida.felk.cvut.cz/zelezny/pubs/ijf.2019.pdf)转引)：收盘赔率优于开盘赔率、无统计模型/专家能稳定跑赢市场；Forrest, Goddard & Simmons (2005, IJF)（同上转引）：bookmaker 与统计模型平手；Franck, Verbeek & Nüesch (2010, IJF)（同上转引）：交易所赔率预测力优于 bookmaker。质疑方：[David Sinclair, Medium](https://medium.com/@Bet_Sinclair/closing-line-to-test-your-skill-in-betting-171e298f0abf)（CLV→盈利的因果链主要出自书商自营宣传，缺独立验证）。
- **机制**：收盘价是全市场信息聚合后的最有效公开概率；持续击败去水收盘线 ≈ 长期盈利的最佳代理。
- **适用边界**：适用于有连续做市、收盘前可反复下单的市场（Pinnacle/交易所）。JC 停售即收盘、单时点零售下单，无「开盘→收盘」套利窗口。
- **可迁移性判读**：**结构不可迁移**（无 CLV 交易窗口）；但「收盘线=真值锚」的方法论已隐含在库内「模型≈市场五面一致」结论中。文献侧没有过审研究直接验证「CLV⇒盈利」因果（A 档缺失，B 档厂商声称）。
- **死法预警**：把 Pinnacle CLV 读数当作 JC 上的技能证据——不同人群、不同定价者（体彩中心 vs sharp book），方向可完全不同（见卡 2/卡 3 同文献内的方向反转）。

## 卡 2：平局系统性低估（draw underpricing / splitting bias）——跨文献收敛最强的一条

- **出处**：① Angelini, De Angelis & Singleton (2022, IJF 38(1):282-299, [Reading 全文](https://centaur.reading.ac.uk/98329/1/information_efficiency_angelini_de_angelis_singleton.pdf))【A】：Betfair 交易所 1,004 场 EPL（2009/10–2013/14）赛前错价呈「正截距+负斜率」——参与者系统性偏向胜负两侧、离开平局；押冷门（主胜 o>4.16 / 客胜 o>7.14）样本内毛 ROI 40%/56%，2019/20 赛季样本外复验仍约 +50%（毛、未扣 2-5% 佣金）。② 同文引 Na, Su & Kunkel (2019, ESMQ) 实验【A】：个体系统性低估平局。③ Mendes-Neves et al. (2025, [arXiv:2501.05873](https://arxiv.org/html/2501.05873v1))【B】：射门分布模型自认系统性低估平局，将平局概率上调 27% 改善校准，正确比分玩法投注策略 +1.1% ROI（庄家基线 -5.6%）。
- **机制**：人群「非黑即白」偏好（splitting bias）+ 平局是三面中最难直觉定价的一面；交易所人群与 bookmaker 人群的风险偏好结构不同，但两侧文献都指向平局一侧的错价。
- **适用边界**：① 是交易所（低抽水、专业人群），② 是实验室，③ 是预印本+低抽分市场。三者均非 JC。
- **可迁移性判读**：**逻辑可迁移（JC 胜平负单关平局面可购），必须用 JC 自身历史回放检验**。量级判读：若 JC 平局错价为 2–4pp（文献侧量级），在平局 o≈3.3 处逐票 breakeven 需 ~4.4pp 修正（13.4% 抽水摊三面）——接近但不必然过线；这条是本轮唯一「效应方向跨三个人群收敛」的赛前信号族，够格进差集矩阵优先级顶部。
- **死法预警**：① 的策略是「押高赔率冷门胜」，依赖交易所人群风险厌恶；JC 是固定赔付、无 lay、定价方是体彩中心——错价方向可能反转或被 13.4% 抽水吞掉。库内若开检验票，预注册必须锁定「平局 pp 修正 vs 停售赔率」单一假设，防多重比较后验挑选。

## 卡 3：in-play / 进球后过度反应

- **出处**：① Wheatcroft (2020, [JQAS 16(3):193-209](https://www.degruyterbrill.com/document/doi/10.1515/jqas-2019-0009/html))【A】：in-play 赔率对进球过度反应，事件后反向投注在扣除佣金后仍正收益（公平概率来自进球强度统计模型）。② Angelini, De Angelis & Singleton (2022, IJF)【A】（同卡 2 全文）：首球后 20 秒–5 分钟持续错价；冷门队晚段首球后其获胜概率被低估（样本内毛 ROI 35–70%，h=2 tick 情形）；预期内新闻（热门早进球）不修正错价（确认偏误）。
- **机制**：惊喜事件后人群更新不足/过度；做市商短暂失衡。
- **适用边界**：全部依赖 in-play 连续交易与秒级数据。
- **可迁移性判读**：**结构不可迁移**（JC 无 in-play、无对冲）。残余价值仅有时序类比：JC 赛前停售分钟级——若体彩中心对赛前新闻（伤停/官宣）调价慢，存在「新闻冲击→停售前错价窗口」，但这属于卡 5 球员级新闻面的变体，不是独立信号族。
- **死法预警**：把 in-play ROI（毛 35–70%）当作任何赛前策略的量级先验——那是秒级窗口、交易所深度流动性下的读数，与 JC 玩法结构正交。

## 卡 4：小联赛 / 低流动性 / 非顶联切片

- **出处**：① Hegarty & Whelan (2023, [CEPR DP17949 / VoxEU 专栏](https://cepr.org/voxeu/columns/forecasting-soccer-matches-betting-odds-tale-two-markets))【B+（工作论文，84,230 场欧洲比赛 2011–2022）】：传统 1X2 市场显著 favourite-longshot bias 且实际亏损率高于名义抽水；同概率区间内亚洲让球盘无偏、平均亏损更低——偏差来自市场结构与人群，非信息。② Angelini & De Angelis (2019, [IJF 35(2):712-721](https://ideas.repec.org/a/eee/intfor/v35y2019i2p712-721.html))【A】：11 联赛 11 年 41 家 bookmaker，取最优价时 8 个市场有效、3 个低效（阈值策略可盈利）。③ Deutscher, Frick & Ötting (2018, Applied Economics，经 Angelini 2022 参考文献转引)【A】：德国足球市场低效「短命」。④ 低级别/小联赛佐证（Tier B）：[Estonian league 研究](https://www.sseriga.edu/sites/default/files/2024-05/8Paper_Gabor_Paju.pdf)、[FLB 综述性研究 2021](https://www.researchgate.net/publication/351985837_Favorite-Longshot_Bias_and_Market_Efficiency_in_the_Soccer_Betting_Market)（顶级联赛更有效、低级联赛更弱）。
- **机制**：低流动性+零售人群 → 定价偏差更少被套利修正；1X2 高抽水结构放大 FLB。
- **适用边界**：全部是欧洲多书竞争市场；「低效」读数都是 2–5% ROI 量级（低抽水市场）。
- **可迁移性判读**：**逻辑部分可迁移，结构不可迁移**。JC 本身就是「无 sharp 修正压力的垄断定价市场」——文献说的低效条件 JC 全都满足，但 JC 抽水 13.4% 远超文献低效空间（2–5% ROI @低抽水 ≈ 需 11pp+ 概率优势 @JC）。非英伦联赛切片（库内半开面）：①全欧样本未给逐联赛盈利清单，仅按概率区间给偏差 → **不支持「换联赛即过 breakeven」的先验**。
- **死法预警**：把「低级联赛更无效」读成「低级联赛可盈利」——无效 ≠ 无效幅度 > 抽水；JC 在售小联赛场次少、停售早，容量与执行另算。

## 卡 5：球员级微观信号（缺阵/评分/参与度）

- **出处**：① Holmes & McHale (2024, [IJF 40(1):302-312](https://ideas.repec.org/a/eee/intfor/v40y2024i1p302-312.html))【A】：基于球员评分的 Skellam 回归模型，赛前胜平负市场 Kelly 型投注「显著正回报」（摘要级；增益条件与量级在付费墙内，未核）。② Hubáček, Šourek & Železný (2019, [IJF 35(2):783-796](http://ida.felk.cvut.cz/zelezny/pubs/ijf.2019.pdf))【A，注意：**NBA 数据非足球**，早前检索摘要有误】：球员级统计经 CNN 聚合 + **与 bookmaker 模型主动去相关**（损失函数加去相关项）+ 组合理论下注，2006–2014 逐季时序外累计正利润（每轮 ~+1–3%，Pinnacle 收盘赔率）；去相关比单纯提精度更决定盈利。③ Wang et al. (2025, KDD，经 [Van Haaren 2025 年度综述](https://janvanhaaren.be/posts/soccer-analytics-review-2025)索引)【A-会议】：player-team 异构图 transformer 预测赛果（基准与增益未核）。④ Fischer (2025, [Economic Inquiry](https://onlinelibrary.wiley.com/doi/full/10.1111/ecin.13258))【存疑：付费墙未核，检索摘要称研究球员缺阵公告后预测市场反应】。
- **机制**：球队实力 = 球员能力聚合；阵容变化（伤停/轮换/转会）先于团队统计反映到真实实力；去相关论点：与庄家模型同向的精度毫无价值，盈利来自「庄家错而我队不错」的交集。
- **适用边界**：①③增益来自低抽水市场+专业评分数据（FIFA/游戏评分或商业评分）；②是 NBA；④未核。
- **可迁移性判读**：**逻辑可迁移 + 需前向数据**。库内特征面③（全赛程负荷+球员参与）正是半开面——文献方向为正（球员级信息含团队统计外增量，②的机制论证最强），但量级在 JC 口径下未知。**②的去相关思想可零成本并入库内模型面**：EV 实现与早锁已建，去相关是模型训练侧的免费改版候选（不是新信号族，是现有面的修正形式——恰属库内「非线性/交互修正形式」半开面）。
- **死法预警**：①「significant positive returns」在低抽水市场 ≈ JC 上大概率不够 13.4%；②NBA 的赔率结构（两点分布、无平局）与足球三面不同，量级不可直接平移；记忆中的「Strnad et al. 2020 球员评分 IJF 论文」经两轮检索未能核实存在，**存疑不引**。

## 卡 6：xG / 射门分布建模前沿

- **出处**：① Robberechts & Davis（[KU Leuven Lirias 全文](https://lirias.kuleuven.be/retrieve/592366)、[ML-KULeuven/soccer_xg](https://github.com/ML-KULeuven/soccer_xg)）【A（Machine Learning 期刊发表版）】：xG 模型质量受射门级数据可得性强约束——结论是「缩小与庄家的差距」，非击败。② Mendes-Neves et al. (2025, [arXiv:2501.05873](https://arxiv.org/html/2501.05873v1))【B】：ELO+射门数/质量分布（均值+方差）蒙特卡洛：RPS 0.201 vs 市场 0.198（**仍略逊市场**），但配合投注策略 +1.1% ROI（基线 -5.6%）；自认低估平局 27%。③ Hudl 行业博客 fatigue-penalty xG（经 Van Haaren 2025 索引）【B】：xG×疲劳交互的业界尝试。
- **机制**：进球是射门过程的高噪声实现；建模射门分布（而非比分）降低噪声；方差项与平局校准是增益来源。
- **适用边界**：需要射门级事件数据；①②的基准都是低抽水市场庄家。
- **可迁移性判读**：库内 xG 特征（含点球口径）已 refuted——文献前沿与库内结论**一致**（xG 难胜市场）。唯一增量是「**方差/分布建模 + 平局校正**」这一非线性修正形式（库内只搜过线性 log-odds 族）→ 判「需前向数据」，先验量级 +1% ROI（低抽水）→ JC 不够，但作为差集矩阵候选项登记合理。
- **死法预警**：把 ② 的 +1.1% ROI 当可购信号——它是预印本、单数据集、低抽分市场、且模型 RPS 输给市场（盈利可能来自策略层而非概率层，多重检验风险高）。

## 卡 7：模型聚合 / 集合预报

- **出处**：① Bayesian outcome-specific ensemble ([Frontiers Appl. Math. Stat. 2026](https://www.frontiersin.org/journals/applied-mathematics-and-statistics/articles/10.3389/fams.2026.1754408/full))【B-新刊】：aleatoric 不确定性主导，集合提升有限。② Oxford ensemble（[fatih.ai](https://fatih.ai/worldcup2026/models/ensemble)）【B】：RPS 0.1891 vs 去水市场 0.1905——3 届赛事样本不显著。③ LLM-SoccerArena ([arXiv 2607.24573](https://arxiv.org/html/2607.24573v1))【B 预印本】：7 个前沿 LLM × 2026 世界杯 104 场前瞻实时基准：模型间 Brier 差异 Holm 校正后全不显著、预测相关 0.943、集成增益 0.005 级；开卷 Gemini 赛前 2 小时 Brier 0.497 ≈ 市场共识 0.498（**平手**）；网页检索带来 ~0.023 Brier 改善（p=0.045，Holm 后）。
- **机制**：集合降低 epistemic 分量；足球赛果 aleatoric 主导 → 集合天花板低。
- **适用边界**：全部对比去水市场共识；增益量级=Brier/RPS 第三位小数。
- **可迁移性判读**：**结构不可迁移为盈利来源**（0.005 级 Brier 增益 ↔ JC 需 6.7pp@o=2.0，差三个数量级）。LLM 判断器线索（开卷≈市场、检索有效但贵）供图 01/02 LLM 线参考，本卡只登记结论。
- **死法预警**：LLM-SoccerArena 单届赛事、预印本；「LLM≈市场」是平手不是击败；且其成本（每预测 $0.11 检索成本）在 JC 零售注额下不可摊。

## 卡 8：赛程拥挤 / 旅途 / 天气

- **出处**：① Julian et al. (2020, [Sports Med. meta 分析, PMC7846542](https://pmc.ncbi.nlm.nih.gov/articles/PMC7846542))【A-运动科学】：拥挤对总跑动距离无显著影响（部分指标有负效应）——物理输出侧基本无效。② 拥挤与球队表现（[ResearchGate 2025](https://www.researchgate.net/publication/394801374)）【B】：拥挤主队进攻强度↓、防守强度↑——方向性存在，非博彩文献。③ Constantinou, Fenton & Neil (2013, [Knowledge-Based Systems](https://www.sciencedirect.com/science/article/pii/S095070511300169X))【A】：pi-football 贝叶斯网络在 EPL/Championship 2006–2012 击败 bookmaker 盈利；**「疲劳」节点（主观特征）是最大增益组件之一**。④ Wong (2025, [ScienceDirect](https://www.sciencedirect.com/science/article/pii/S2772662224001413))【存疑：付费墙，检索摘要称天气+疲劳+动量特征提升预测精度，幅度未核】。⑤ 天气侧仅行业口径（[Pinnacle](https://www.pinnacle.com/betting-resources/en/soccer/what-effect-does-weather-have-on-soccer-betting/7my2vmuvp98snpc8)）【B】；旅途×博彩直接文献**检索未命中=研究空白**。
- **机制**：拥挤/旅途改变体能与轮换 → 进攻输出与进球数；天气影响技术执行；是否未被庄家定价是另一问题。
- **适用边界**：③是唯一把疲劳做成盈利特征并过同行评审的（低抽水市场）；其余是表现侧或行业口径。
- **可迁移性判读**：**需前向数据**（库内特征面③半开面）。效应方向：拥挤→进攻/进球市场更相关——但 JC 总进球/比分抽水 28–45% 直接判死进球侧；胜平负侧的拥挤效应文献无量级。③给「疲劳特征值得纳入库内特征面派生」的正先验（A 档、模型内组件级证据）。
- **死法预警**：③的疲劳节点是**专家主观编码**，不是赛程序列特征——复现时换成程序化负荷特征后增益未必保真；①与②结论方向并不一致（物理输出 null vs 战术输出有向），引用时不得混同。

## 卡 9：转会窗

- **出处**：表现侧学术读数一致偏 null/负：[Bhatia (2020, Harvard 学位论文)](https://dash.harvard.edu/bitstreams/954f6e49-9ac7-478e-8af1-353ff49d9cd9/download)【B】（转会支出对球员/俱乐部表现无影响或负向）；[Short- and long-term effects of transfers (2022, RG)](https://www.researchgate.net/publication/360811726_Short-_and_long-term_effects_of_transfers_on_football_clubs'_sport_performance)【B】（无总体效应）；[The Athletic 2025](https://www.nytimes.com/athletic/6450705/2025/07/01/transfer-fees-correlate-success)【C 新闻】（支出-成绩相关 46%）。**「转会窗公告后赔率反应」的过审文献检索未命中=研究空白**。
- **机制**：纸面实力变化 → 市场即时重定价 → 残余错价空间取决于化学反应/融入时滞。
- **可迁移性判读**：**低先验，不进首批**。表现侧效应本身弱 → 赔率错价空间更弱；JC 侧定价方（体彩中心）对转会新闻的反应速度亦未研究。若将来做，属卡 5 球员级新闻面的子问题，不单列。
- **死法预警**：46% 相关是「支出-赛季成绩」聚合相关，不是「单场概率修正 pp」，两者不可换算；样本内后验挑选（哪笔转会重要）风险极高。

## 卡 10：动量 / 近期新闻过度反应（赛前侧）

- **出处**：Ötting et al. (2022) "Gambling on Momentum"（经 Wheatcroft 2020 引文链检索提及）【存疑：未核细节】；赛前侧过审直接证据本卡未找到（Wheatcroft 2020 JQAS 是 in-play，见卡 3）。
- **可迁移性判读**：库内「近期表现 z 变量」市场条件化已七面阴性——外部材料不足以推翻（卡 3 的过度反应在 in-play 时序，非赛前横截面）。**不重开**；在差集矩阵中标记为已搜索面。
- **死法预警**：in-play 过度反应（A 档）常被引申成「市场对近期状态过度反应」的赛前命题——时点不同，证据不通用。

## 卡 11：正确比分 / 半全场锚带（库内半开面 crs/hafu 外部锚）

- **出处**：① Cain, Law & Peel (2000, [SJPE 47(1)](https://onlinelibrary.wiley.com/doi/abs/10.1111/1467-9485.00151))【A 经典】：UK 固定赔率 match result **与 correct score** 市场均呈 FLB，部分交易规则可盈利。② Newall & Cortis (2021, Risks, 经 Angelini 2022 转引)【A 综述】：少结果市场偏 favourite bias、**多结果市场偏 longshot bias** → 比分/半全场这类多面市场系统性高估长shot。③ Arscott (2022, [SSRN](https://papers.ssrn.com/sol3/papers.cfm?abstract_id=4197428))【B】：censoring bias（比分不能<0）使 score 市场半强无效（college football）。④ Dmochowski (2023, [PLOS ONE, PMC10306238](https://pmc.ncbi.nlm.nih.gov/articles/PMC10306238))【A，NFL 分差/总分】：sportsbook 线通常落在真中位数 0.476–0.524 分位区间（定价极准），线偏 1/2/3 点对应单位期望利润 0.022/0.090/0.15——**小偏差即可正 EV，但偏差本身稀缺**；方法论主张分位数回归。
- **可迁移性判读**：**结构不可迁移**（正面进攻）：JC crs/hafu 抽水 28–45% 远超文献 CS 市场错价幅度（Mendes-Neves CS 策略 +1.1% @低抽水，见卡 6）。可迁移的是**反向使用**：②③意味着押极端比分/冷门半全场是系统性负 EV 的重灾区——差集矩阵里作为「排除面」登记；④的分位数框架可作为库内 crs/hafu 外锚带的方法论先验（若做，锚定中位数附近而非尾部分位）。
- **死法预警**：①是 2000 年前后的 UK 市场，FLB 幅度与现代亚洲盘时代不同（Hegarty & Whelan：亚洲盘无偏）；「CS 有 FLB」≠「CS 有可购正 EV @28–45% 抽水」。

## 卡 12：2024–26 新方法、综述与竞赛读数

- **出处**：① Rico-González et al. (2022, [ML in soccer 系统综述, PMC9806754](https://pmc.ncbi.nlm.nih.gov/articles/PMC9806754))【A】：32 项研究（伤病 7/表现 21/天赋 5）——主要结论：数据集私有不可复现、无「最小数据量」研究、**无一与赔率基准对比**。② [Van Haaren 2025 年度综述](https://janvanhaaren.be/posts/soccer-analytics-review-2025)【B-一手索引】：2025 年 forecasting 前沿=分布预测、贝叶斯动态模型、时变主场优势、图 transformer；**全年无 model-vs-bookmaker 论文**（该命题已从学界热点退潮）。③ Kaggle [Football Match Probability Prediction](https://www.kaggle.com/competitions/football-match-probability-prediction)（2022 社区赛）【B】：150k+ 场、10 场历史序列、无赔率特征入模，无冠军方案详帖——**不构成 beat-the-market 证据**，只证明序列特征可学。④ [AI World Cup 2026 benchmark](https://arxiv.org/html/2608.03416v1)、[LLM-SoccerArena](https://arxiv.org/html/2607.24573v1)【B 预印本】。⑤ Winkelmann (2024, JSE) 模拟研究（检索命中，细节未核）【存疑】。⑥ 中国体彩直接研究极稀缺：gfarr 2026「足球彩票信息扩散」论文（[PDF](https://gfarr.org/index.php/home/article/download/145/167)）抓取失败**未核**；其余中国彩票文献是产业分析非效率检验 → **JC 自身数据是独有资产**。
- **可迁移性判读**：①②合并读数：学界在该命题上的可信增量已边际化（复现危机+无赔率基准）；竞赛（③）验证的是特征工程不是市场击败。**对 goalx 的含义：外部文献不会再送来现成 edge，边际在库内数据独占性（JC 停售赔率+官方注数）**。
- **死法预警**：MDPI/Frontiers 新刊与 arXiv 的「新 SOTA」论文普遍无赔率基准、无时序外验证——引用前先查两档标注。

---

## 汇总 A：问题 (a) 「beat the closing line / 过审盈利声称」清单（2015+，全部为低抽水市场）

| 信号族 | 过审盈利声称 | 档 | JC 判定 |
|---|---|---|---|
| 平局/冷门低估（交易所赛前） | Angelini et al. 2022（样本外一季复验 +50% 毛） | A | 逻辑可迁移，需 JC 回放 |
| in-play 进球后过度反应 | Wheatcroft 2020；Angelini et al. 2022 | A | 结构不可迁移 |
| 球员级评分模型 | Holmes & McHale 2024（显著正回报，细节未核） | A | 需前向数据 |
| 球员级特征+去相关（NBA） | Hubáček et al. 2019（时序外累计正利润） | A（非足球） | 机制可迁移（去相关思想） |
| 疲劳主观节点（贝叶斯网络） | Constantinou et al. 2013 | A（2013，略早于窗口） | 需前向数据 |
| 比赛统计量预测（射门/角球） | Wheatcroft 2021（JSA，+1.85% level / +5.01% Kelly，后期衰减） | A | 需前向数据（先验不足） |
| 多书阈值策略 | Angelini & De Angelis 2019（3/11 市场） | A | 结构不可迁移（无多书） |
| 射门分布+平局校正 | Mendes-Neves 2025（+1.1% ROI） | B | 需前向数据（先验不足） |
| 天气/旅途/转会窗/动量赛前侧 | 无过审盈利声称 | — | 不进首批 |

## 汇总 B：问题 (b) 可迁移性逐族判定

- **逻辑可迁移**：平局低估（卡 2）；球员级信息含团队统计外增量（卡 5 方向）。
- **结构不可迁移**：in-play 全族（卡 3）；多书/交易所结构套利（卡 4）；CLV 交易窗口（卡 1）；集合预报作为盈利来源（卡 7）；crs/hafu 正面进攻（卡 11，抽水 28–45%）。
- **需前向数据（历史回放可检验）**：平局 pp 修正 vs JC 停售赔率（最高优先）；特征面③负荷/球员参与派生特征（卡 5+8）；方差/分布非线性修正形式（卡 6）；分位数锚带方法论（卡 11④）。
- **低先验不进首批**：转会窗（卡 9）；动量赛前侧（卡 10，库内已阴性）；天气（卡 8④ 存疑档）。

## 汇总 C：问题 (c) 库内半开面的文献量级读数（够不够逐票 breakeven 先验）

1. **特征面③（全赛程负荷+球员参与）**：方向正但量级弱——疲劳节点是 Constantinou 2013 模型内最大增益组件之一（A 档、主观编码）；拥挤→进攻↓仅 B 档方向性；球员评分正回报是 A 档但低抽水市场。换算结论：**先验 < JC breakeven（差一个数量级），值得派生特征做回放但不值得直接开注**。
2. **非线性/交互修正形式**：唯一带量级的读数是射门分布方差建模 +1% ROI 级（B 档）+「与庄家去相关」训练目标（A 档机制、无量级）。**先验 < breakeven**；去相关属零成本改版可并入。
3. **crs/hafu 外部锚带**：多结果市场 longshot 系统性高估（A 档综述）+ censoring bias（B 档）→ 反向排除面成立，正面锚带无可购先验（抽水 28–45%）。
4. **非英伦联赛切片**：全欧 84k 场 1X2 FLB 稳健（B+）但无逐联赛盈利清单；德国低效短命（A，2018）。**不支持「换联赛过线」先验**。

## 死法总表（本卡最重要的一节）

1. **人群反转死**：同一时点同一联赛，bookmaker 市场 FLB、交易所市场 reverse-FLB（Angelini 2019 vs 2022）——任何欧洲读数平移到 JC 前必须假设人群结构不同。
2. **量级换算死**：低抽水市场 +1~5% ROI ≈ JC 需 11pp+ 概率优势；本卡所有 A 档盈利声称都死在这一步，除卡 2 外。
3. **时序错配死**：in-play 证据（A 档、ROI 35–70%）不能给赛前策略借量级。
4. **复现危机死**：Rico-González 2022 指出该领域私有数据集+无赔率基准是常态；预印本「新 SOTA」默认 B 档。
5. **选择性报告死**：Angelini 2022 的策略区间是样本内选定后样本外一季复验——单一复验季，幸存者风险仍在；任何 JC 侧复刻必须预注册区间。
6. **检索勘误**：Hubáček 2019 是 NBA 论文（部分检索摘要误称为足球 xG）；「Strnad et al. 2020 球员评分 IJF」未能核实存在；Wheatcroft arXiv:2001.09097 与 Robberechts & Davis 是两回事（前者=比赛统计量预测，后者=xG 数据可得性）。
