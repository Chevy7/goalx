# 票 03 · 市场微观结构 + 逆向选择分类学扫荡（研究卡）

Label: wayfinder:research · 状态: 完成（2026-11-13）
对应票：`issues/03-microstructure-taxonomy.md`。纪律：外部材料一律**只作先验不
作证据**；判读对照库内权威清单（`docs/plans/edge-ledger.md` §4.1 十四缺口 +
E 条目边界注记 + 票 16/20–33 收口 + 背景 negative list）。检索词全部用学界/
业界通用词汇，无内部代号。每条出处标注【同行评审】/【预印本·未经评审】/
【业界标称】/【官方一手】。

## TL;DR

- **(a) 高抽水市场可利用表面文献全谱 = 七族**：margin 分配结构 / 定价者情绪
  与价格歧视 / 赔率生命周期时机 / 快慢定价者陈价 / 跨市场分歧套利 / 串关
  支付结构 / 促销返点限额面。其中**五族库内已有对应阴性读数**，真正的差集
  收敛到三面（见 §差集）。
- **(b) 「跟随快定价者吃慢定价者」的成立条件是文献可明确写出的四条**：慢方
  报价**生成机制上锚定**快方（衍生定价/抄价耦合）＋ 价差余量 > 慢方 vig ＋
  先于调整执行 ＋ 无限额反制。**关键调和**：库内「滞后 63.6% 物理存在但吃
  陈价 −51%」不矛盾——行业吃陈价的 +EV 全部来自「慢书抄 Pinnacle」的机械
  耦合市场，JC 是独立定价者（负债管理型而非抄价型，E-41 读数同向），滞后
  ≠ 收敛承诺；无耦合时吃「滞后」= 与运营商自己的人群定价对赌 = 逆向选择。
- **(c) 促销/返点量级**：同行评审文献几乎空白（只有一篇硕士论文级）；最优
  量级锚是官方/财报口径——HKJC 输注返点 10–12%（有效抽水 17.1%）、
  DraftKings 2025 销售费用 ≈ 营收 23%（促销净额法不出独立行）。**零售无
  账户市场结构性缺失此面**，与 05 供给侧普查联动。
- **(d) 「便宜价格为何便宜」五分类框架**（Glosten–Milgrom 映射）：逆向选择
  补偿 / 偏度溢价 / 需求不平衡歧视 / 陈价信息窗 / 套利限制维存。每类对
  goalx 市场有明确对应行（§C 表）。
- **(e) 差集三面**：①促销/返点/加价面（库内零登记，05 联动）②**同事件跨
  玩法「最优表达」/dutching 复制面**（文献近亲充分，库内零登记，票 16 只
  钉了分玩法 overround 未测跨玩法复制）③情绪/人气条件化定价（E-40 七面是
  战绩条件化，非人气条件化——弱先验、有争议，但确属未登记族）。
- 附带发现：**中文体彩竞彩效率的同行评审文献检索为空**（英文学界词检索无
  一篇直测 JC 定价效率）——库内十年实测本身就是该市场最好的一手证据，
  外部先验只能来自欧洲书商/交易所市场的迁移假设。

---

## 卡组 A：高抽水市场可利用表面分类学（问 a）

### 卡 A1 · margin 分配结构（vig 不是均匀贴在所有面上的）

- **出处**：
  - Shin (1993)【同行评审】<https://www.jstor.org/stable/2234240>
  - Cain, Law & Peel (2003)【同行评审】<https://ideas.repec.org/a/bla/buecrs/v55y2003i3p263-273.html>
  - Snowberg & Wolfers (2010, JPE)【同行评审】<https://www.journals.uchicago.edu/doi/10.1086/655844>（[NBER 版 PDF](https://www.nber.org/system/files/working_papers/w15923/w15923.pdf)）
  - Whelan (2023)【同行评审】<https://www.karlwhelan.com/Papers/EconomicaFinal.pdf>；Whelan (2024)【预印本】<https://www.karlwhelan.com/Papers/ShinzNov24.pdf>
  - 去水方法学综述（additive/multiplicative/power/Shin）：R `implied` 包【业界·可复现】<https://cran.r-project.org/web/packages/implied/vignettes/introduction.html>
- **机制**：书商把 margin 非均匀分配——默认压在长赔端（Shin：margin 是对
  insider 的保险费，insider 专打长赔）。Snowberg–Wolfers 用 exacta 分离机制，
  结论偏向「小概率误估」而非风险偏好；Whelan 2023/24 反复指出竞争均衡下
  FLB 可以无 insider 生成（对 Shin z 参数解释打折扣）。**可利用方向**：若某
  市场/玩法把 margin 反常地压在热门端或平铺，去水后另一端系统性便宜。
- **适用边界**：需要跨结果去水的公允概率参照；单运营商无法从内部观测自己
  的分配（要外锚或结算频率自校准）。
- **可迁移性判读**：库内 **E-01 FLB 确认但扣水归零**（校准面成立、可交易
  面为零）＋票 27 去水敏感性（三法 gap 位移 0.5–2.5pp，协议已钉 avgc 主锚
  ＋Shin 双读）——「margin 分配结构」作为**单玩法内校准面**已搜索为阴性。
  未搜索的是**分配结构的跨玩法用法**（见差集 D2）。
- **死法预警**：文献里的 FLB「可利用」几乎全部是跨书择优后的毛边际
  （gross 1–2pp），Snowberg–Wolfers 自己的量级（平赔 EV≈85%、50/1≈55%）
  是**负 EV 的形状**而非策略；任何把「FLB 存在」直接读成「买热门可赢」的
  迁移都撞 13.4% 抽水墙（E-01 已示范）。

### 卡 A2 · 定价者行为惯性：情绪定价与价格歧视

- **出处**：
  - Levitt (2004, EJ)【同行评审】[PDF](https://pricetheory.uchicago.edu/levitt/Papers/LevittWhyAreGamblingMarkets2004.pdf)——书商不做市、主动持仓、按人群偏差定价（价格歧视模型）
  - Forrest & Simmons (2008)【同行评审】<https://www.tandfonline.com/doi/abs/10.1080/00036840701522895>——西甲球迷基数差显著影响赔率（人气方被压价）
  - Flepp et al. (2016, JSE)【同行评审】[PDF](https://www.unifr.ch/tim/en/assets/public/uploads/Publication%20list/2016/Journal%20of%20Sports%20Economics-2016-Flepp-3-11.pdf)——**有条件的支持**：情绪化下注量够大时才扭曲价格
  - Štrumbelj (2016, JSE 评论)【同行评审】——对「照顾人气方」结论提出反证
- **机制**：书商利润最大化≠ balanced book——在人群偏好的方向上故意偏离公允
  （收「错误意见税」）。可利用方向=站在**人群的对面**（不受欢迎方系统性
  便宜），条件是偏差 > vig。
- **适用边界**：需要「人群偏好」的可观测代理（球迷基数、下注份额）；效应
  量级文献口径 1–3pp 级（Forrest–Simmons 显著但小）。
- **可迁移性判读**：库内 E-40 七面=**战绩/表现**条件化修正（阴性）；E-06
  收盘自校准 h/d/a 偏差 <0.2pp 是**无条件边际**校准——两者都不排除
  「人气条件化」的条件偏差（校准边际不排除条件化条件偏差）。JC 零售人群
  有强人气结构（强队/国家队方），此族**未登记**（差集 D3）。
- **死法预警**：学术先验量级 1–3pp，对照逐票 breakeven δ 口径（总账 §1）
  大概率不过下注面门——按 D-06/D-07 惯例应写「只测不押」进预注册；且
  Štrumbelj 反证提醒该族在部分市场不成立，不能默认迁移。

### 卡 A3 · 赔率生命周期与 CLV 锚

- **出处**：
  - Gandar et al. (1998)【同行评审】（收盘线更准=知情资金活动，JSTOR，见 <https://www.jstor.org/action/showPublication?journalCode=journals20> 转引）
  - Pinnacle 教育栏【业界标称】<https://www.pinnacle.com/betting-resources/en/betting-strategy/what-distinguishes-winning-from-losing-bettors/6bt2g5bmd43myskt>——收盘价是长期盈利的最佳预测子（CLV 信条出处）
  - Lahtinen (Aalto 硕士论文)【学界·未评审】<https://aaltodoc.aalto.fi/server/api/core/bitstreams/670d744b-68ff-4443-91d6-392f7c3aa321/content>——生命周期各时点 margin 分配不均
  - Walsh et al. (2024)【同行评审】<https://www.sciencedirect.com/science/article/pii/S266682702400015X>
- **机制**：开盘价错价最大、收盘最准（信息逐步注入）；早下注拿错价、晚
  下注拿公允——行业因此把「beat the closing line」当盈利性代理。
- **适用边界**：前提是**市场内部有价格发现过程**（多轮调价、知情流参与）。
- **可迁移性判读**：库内 **E-17 早锁 beat 率 27–38%<50%**＋票 16 钉数
  **open≈close**（五玩法开盘≈收盘，JC 无生命周期价格发现）——文献机制在
  JC 上**结构性不成立**，库内读数直接封死。此族属「文献支持、库内已覆盖
  且已死」。
- **死法预警**：把 CLV 信条迁移到无价格发现过程的市场=把锚本身当机会；
  E-29 已裁定 JC 钝终盘不可当锚（同族教训）。

### 卡 A4 · 跨市场分歧与套利族

- **出处**：
  - Franck, Verbeek & Nüesch (2013, Economica)【同行评审】[PDF](https://www.wiwi.uni-muenster.de/uf/sites/uf/files/PublikationenNuuesch/2013franck_verbeek_nueesch_2013.pdf)——书商×交易所组合在五大联赛 **19.2% 场次**存在保证正收益
  - Franck, Verbeek & Nüesch (2010, IJoF)【同行评审】[PDF](https://www.unifr.ch/tim/en/assets/public/uploads/Publication%20list/2010/IJoF_Franck_Verbeek_Nuesch.pdf)——书商价高于交易所价时下注书商侧收益高于均值
  - Goto (2023)【同行评审】<https://www.sciencedirect.com/science/article/abs/pii/S105905602300059X>——交易所可做空/书商嵌入人群偏好的机制解释
  - Deschamps & Gergaud (2007)【同行评审·出处页仅表格】<https://www.researchgate.net/figure/BEST-AVAILABLE-ODDS-AND-RETURN_tbl3_291191792>
- **机制**：不同市场结构（做市 vs 撮合 vs 彩池）定价误差方向不同，跨结构
  择边/套利。**这是高 vig 市场文献里最接近「结构性正 EV」的一族**——但
  全部要求**多场所**。
- **适用边界**：同一事件在 ≥2 个可独立下注的场所挂牌。
- **可迁移性判读**：JC 单运营商零售=跨场所面结构性缺失（背景事实）；库内
  E-04（1744/5929 非套利）、E-41（多源确认后 JC 跟随更快、无方向增量）
  已把可达变体搜过。**唯一活着的变体是「同一运营商内部跨玩法」**——文献
  近亲是 correlated parlay 与 dutching（差集 D2）。
- **死法预警**：Franck 19.2% 是 2000s 多书竞争市场的数字，市场成熟后已
  收窄（同文与后续综述口径）；单运营商市场连「收窄前的窗口」都不存在。

### 卡 A5 · 串关/parlay 支付结构

- **出处**：
  - Hegarty & Whelan【工作论文】[串关 margin 复利](https://researchrepository.ucd.ie/server/api/core/bitstreams/f9fb82f4-ae29-40a4-8ca4-fb1a33ccbfee/content)、[overround 与期望损失](https://www.karlwhelan.com/Papers/Overround.pdf)
  - Correlated parlay 例外（美式大学橄榄球）【同行评审】<https://ircommons.uwf.edu/esploro/outputs/journalArticle/Correlated-parlay-betting-An-analysis-of/99380090298406600>
  - Andrikogiannopoulou & Papakonstantinou (2019)【同行评审】[历史依赖风险偏好](https://kclpure.kcl.ac.uk/ws/files/118075901/History_Dependent_Risk_Preferences_ANDRIKOGIANNOPOULOU_Publishedonline22October2019_GREEN_AAM.pdf)
- **机制**：串关 EV 随腿数**复利恶化**（每腿 margin 相乘）——反面是：若
  腿间相关性未被定价（correlated parlay），书商按独立假设计算的组合价会
  系统性错。
- **适用边界**：需要「同场相关性腿」可组且书商按独立定价；美式书商后来
  对明显相关腿直接拒单（业界共识）。
- **可迁移性判读**：库内 E-22/票 31 已把**彩池票族**面钉死；票 22 把
  **TTG 等支付结构**做成结构面 supported 但两口径深度为负。固定赔率串关
  的「相关腿例外」在 JC 规则下需核实同场跨玩法组串是否可组（背景口径：
  不可跨玩法套利、可挑最优表达）——若只能跨场组串，相关性腿不存在，该
  面不可达。
- **死法预警**：margin 复利是这族的默认引力（5 腿 5% → 期望损失 ~23%
  级）；任何「串关提升 EV」主张必须先过「相关性未被定价」这一前提，而这
  个前提在成熟规则集里通常已被运营商用拒单规则关闭。

### 卡 A6 · 促销/返点/加价 +EV 面（问 c 主卡）

- **出处**：
  - HKJC 输注返点【官方一手】<https://special.hkjc.com/e-win/en-US/betting-info/racing/beginners-guide/rebate>、IRD 2006 批复 <https://www.ird.gov.hk/eng/ppr/archives/06040702.htm>、IFHA 报告（有效抽水降至 17.1%）<https://www.ifhaonline.org/resources/worldmedia/icha_2007/chang_2007e.pdf>、SCMP <https://www.scmp.com/sport/racing/article/3088586/jockey-club-boosts-rebate-help-combat-illegal-bookmakers>
  - DraftKings 2025 10-K【财报一手】<https://www.sec.gov/Archives/edgar/data/1883685/000188368526000013/dkng-20251231.htm>——营收 $6.05B、销售费用 ≈$1.38B（≈23%）；促销按净额法直接冲减营收（无独立行披露）
  - BOG（最优价保证）成本叙事【业界标称】<https://vaughanlewis.substack.com/p/why-racing-needs-bookies>、<https://igamingbusiness.com/sports-betting/horse-racing/metric-gaming-horse-racing-revival>
  - 加价/boost 生态判读【业界标称】<https://www.oddsshopper.com/articles/betting-101/odds-boosts-strategy>、<https://www.rulesofsport.com/betting/articles/are-bet-boosts-worth-it>、Whelan margin vs 实际损失率 <https://www.karlwhelan.com/sports-betting-margin-versus-loss-rate>
  - matched betting 唯一接近学术的处理【学界·硕士论文】<https://thesis.unipd.it/retrieve/35ab2376-7ffc-47b4-a1f4-78a93bd63925/Turchetto_Davide.pdf>
- **机制**：促销是**负 margin 的获客支出**（loss leader）——开户奖一次性、
  加价票单张负 margin 但限额、返点按流水/亏损比例回流。职业玩家生态（含
  matched betting）的 +EV 全部以「促销条款 × 对冲场所存在」为前提。
- **量级判读（占流水口径）**：同行评审**没有**可引数字（这是本卡最重要
  的发现之一）；可引的只有官方/财报锚——HKJC 返点=合格输注的 10–12%
  （池面）、DKNG 销售费用/营收 ≈23%（但促销≠销售费用，净额法下真实促销
  率不可见）。**「促销占流水 %」这一问在公开文献里无定数**，只能区间
  先验：成熟市场持续促销个位数 %、获客期两位数 %（业界标称）。
- **适用边界**：要求账户体系+促销条款+（多数策略）对冲出口。
- **可迁移性判读**：中国体彩零售**无账户体系、无开户奖、无加价票、无
  返点**（背景事实；05 供给侧普查按事实矩阵记）——此面在 goalx 市场
  **结构性缺失**。唯一形态近亲=官方临时促销（返奖率上调）与滚存，后者
  E-25 已 refuted。
- **死法预警**：文献/业界的 +EV 量级全部产自**有对冲出口**的多场所生态；
  把「促销 EV」读进无对冲市场=只继承了条款劣势没继承对冲腿。map 裁决⑤
  （返点/合规面只记事实矩阵不产策略）与此判读一致。

### 卡 A7 · 限额/限赢——表面维存的执法臂

- **出处**：
  - Kaunitz, Zhong & Kreiner (2017)【预印本·未经评审】<https://arxiv.org/pdf/1710.02824>——模拟+实盘盈利后被限额封户（「rigged」章节）
  - UKGC 数据转引【监管数据·业界转述】（Smart Betting Club 2025）：被限制账户 46.78% 盈利 vs 全体 25.42%
  - The Economist (2025-12)【业界标称】"The battle to stop clever people betting"；ESPN (2024) 书商公开承认按「有更好模型」限人
- **机制**：书商用 CLV 式画像识别聪明钱→限额/封户，使纸面 +EV 的**可复
  制性**（非存在性）归零——这是 Kyle/Glosten 逆向选择在博彩市场的运营化。
- **可迁移性判读（反转）**：JC 零售匿名纸票、**无限赢家画像能力**——文献
  里杀死 edge 的执法臂在本市场缺失；本市场的对应执法臂是 **vig+税墙**
  （E-31）。含义：若未来任何面在 JC 转正，其衰减动力学将是「赔率结构
  调整/规则变更」而非「账户限制」——监测对象应是官方规则与返奖率变更
  （与 05 普查同源），不是账户状态。
- **死法预警**：从多书市场迁移「+EV 策略生命周期」直觉（先盈利后被限）
  到 JC 会错估风险面——JC 的对应风险是政策/规则突变（如 2026 停售新规，
  E-14 已有先例），死亡形态不同。

---

## 卡组 B：「跟随快定价者吃慢定价者」判读（问 b）

### 卡 B1 · 学术侧：领先-滞后与吃陈价的真实条件

- **出处**：
  - Croxson & Reade (2014, EJ)【同行评审】<https://academic.oup.com/ej/article-abstract/124/575/62/5076978>——交易所秒级吸收进球信息、存在亚分钟知情流
  - Croxson & Reade "Exchange vs Dealers"【同行评审·工作论文版】<https://www.researchgate.net/publication/228720836_Exchange_vs_Dealers_A_High-Frequency_Analysis_of_In-Play_Betting_Prices>——**交易所领先价格发现、书商滞后跟随；书商 in-play 宽价差吃掉绝大多数套食窗口**
  - Bizzozzero, Ginestet & Muniente (2018)【同行评审】<https://www.sciencedirect.com/science/article/abs/pii/S0167268118302683>——Betfair 引入 5 秒下单延迟=监管直接承认「快吃慢」逆向选择存在并动手关闭
  - Kaunitz et al. (2017)【预印本】<https://arxiv.org/pdf/1710/02824>——共识收盘价做真值、对错价书下注的模拟盈利+实盘限额结局；回测口径（时点对齐/书集合）在社区复算中被质疑（[讨论](https://www.reddit.com/r/MachineLearning/comments/apglej/p_beating_the_bookmaker_with_machine_learning/)）

### 卡 B2 · 业界侧：吃陈价生态的成立样貌

- **出处**【业界标称，案例级】：
  - 慢书跟随延迟量化：1xBet 跟随 Pinnacle 中位 ~6 分钟 <https://oddspapi.io/blog/soft-book-lag-pinnacle>；跟随速度分层 <https://pinnapi.com/blog/how-fast-do-books-follow-pinnacle>
  - Pinnacle Odds Dropper 方法页（吃未跟上调价的软书）<https://www.pinnacleoddsdropper.com/blog/how-weekend-bettors-are-beating-slow-sportsbooks>
  - 谁在定线（market maker vs follower）<https://unabated.com/post/who-sets-the-sports-betting-line-market-makers>
- **机制（业界共识）**：Pinnacle 低 margin 高限额价被当「真值」；软书抄价
  有分钟-小时级延迟；跟随者=机械耦合（derivative pricing），价差余量>
  软书 vig 时出现 +EV 窗口。

### 卡 B3 · 判读框架：edge 的四条件 + 库内三角调和

- **「跟随快定价者」是 edge 的四个必要条件**（综合 B1/B2）：
  1. **耦合**：慢方报价生成机制锚定快方（抄价/衍生定价），滞后才会收敛；
  2. **余量**：快方变幅 − 慢方 vig > 0（Pinnacle 生态 2–3% 门槛 vs JC
     13.4–45% 门槛，差一个数量级）；
  3. **执行**：先于慢方调整下单（JC 开赛前分钟级停售+零售通道，E-14
     已测可购面结构性出局）；
  4. **无限额反制**（多书生态的死亡条件，见卡 A7）。
- **库内三角的调和读法**：滞后 63.6%（E-08 supported）＋吃陈价 −51%
  z=−3.12（E-09）＋多源确认后 JC 反而更快（E-41）＝ **JC 不满足条件 1**。
  「滞后存在」只证明 JC 调价慢，不证明 JC 调价「向欧洲共识收敛」——JC 是
  负债管理型独立定价者（自己的零售人群流决定何时动、动多少）。**吃无耦合
  市场的「滞后」= 与运营商的人群均衡定价对赌**：你看到的「便宜」正是
  人群不要的那一侧（卡组 C 分类 3/1），−51% 是教科书式逆向选择读数。
  E-41（跟随更快、联合吸收更慢）进一步排除了「确认后跟随」变体。
- **可迁移性判读**：本族在 goalx 市场**已关门且有理论解释**——下次重开
  的唯一合法触发是「JC 定价机制变更」（如改为锚定欧盘的抄价模式），
  属 H8 漂移监测轨的结构漂移触发器语义（E-42 同向）。
- **死法预警**：行业吃陈价叙事（B2）的隐含前提（软书抄 Pinnacle）在
  话术里从不明说；文献迁移时必须先验证「耦合」这一条，否则把 −51% 的
  面再死一次。

---

## 卡组 C：「便宜价格为何便宜」五分类框架（问 d）

映射源：Glosten & Milgrom (1985)【同行评审】<https://www.sciencedirect.com/science/article/abs/pii/0304405X85900443>（价差=逆向选择保险）、Glosten & Harris (1988)【同行评审】（价差分解）[PDF](https://www.acsu.buffalo.edu/~keechung/MGF743/Readings/B3%20Glosten%20and%20Harris,%201988%20JFE.pdf)、Kyle (1985) 知情流框架（转引自 [Cambridge 讲义](https://www.cambridge.org/gb/download_file/204411)）、Shin (1993) 博彩映射（卡 A1）。

| # | 类别 | 便宜的真实原因 | goalx 对应 | 库内读数 |
|---|------|--------------|-----------|---------|
| C1 | 逆向选择补偿 | 知情流集中在此侧，便宜=你对更好信息持有者的退出费 | 陈价面（快慢差） | E-09 −51% 教科书阳性 |
| C2 | 偏度/彩票溢价 | 高赔「看起来便宜」实为小概率误估+偏好（Snowberg–Wolfers；池面 Ottaviani–Sørensen 时机+意外 <https://www.aeaweb.org/articles?id=10.1257/aer.99.5.2129>） | 长赔端/crs 深水区 | E-01/E-07/E-22 阴性一致 |
| C3 | 需求不平衡歧视 | 人群偏爱侧被压价，对面便宜=错误意见税的补贴 | 强队/人气方对面 | **未登记（差集 D3）** |
| C4 | 陈价信息窗 | 信息在别处已动，此处未动；有耦合才可食 | 对欧盘滞后 | E-08/E-09/E-41 三角封死 |
| C5 | 套利限制维存 | 便宜持续存在不是因为没人看见，而是出口被封（无做空/限额/税） | 零售无 lay 侧+E-31 税墙 | E-31 结构性；A7 反转注记 |

- **用途**：任何「发现便宜价」先过此表归类——归 C1/C2/C4 的面在 JC 已有
  对应阴性；**C3 是唯一文献支持且库内无登记的条件化族**；C5 解释为何
  JC 的阴性会持续（好消息不便宜，坏消息不封盘——税墙使任何小边际都无法
  复利）。

---

## 差集（问 e）：文献支持、库内从未登记的表面类别

对照基准：背景 negative list + `docs/plans/edge-ledger.md` §4.1（十四缺口）
+ §5 灵感池 + 票 16/20–33 收口 + E-40/E-41/E-42。

- **D1 促销/返点/加价面**（卡 A6）：文献近邻充分（HKJC 10–12% 官方返点、
  财报口径促销支出、BOG/boost 生态），库内零登记。判读=goalx 市场
  结构性缺失（无账户/无促销/无对冲），**不产策略**，按 map 裁决⑤与 05
  供给侧普查联动记事实矩阵；唯一前向监测点=官方临时促销与返奖率变更。
- **D2 同事件跨玩法「最优表达」/dutching 复制面**：票 16 已钉分玩法
  overround（had 1.1339 / hhad 1.1345 / ttg 1.2786 / crs 1.4544 /
  hafu 1.2784）但「用低抽水玩法的组合**复制**高抽水玩法的支付」（如
  had+ttg 组合逼近 crs 支付形状，价差 32pp 的结构性空间）**从未登记**
  ——文献近亲：Franck 跨市场套利（卡 A4）、correlated parlay 例外
  （卡 A5）、margin 分配结构（卡 A1）。这是本票**增量最大**的差集项：
  完全可回放（在库 odds+结算即可）、零新数据、可证伪口径现成
  （复制篮 vs 原玩法配对 EV 差，票 22 配对法直接复用）。死法预警：
  复制只在部分状态吻合（覆盖不全的形状残差）、组合 margin 也叠加
  （2 串 1 → 1.134² ≈ 1.28，恰好吃掉对 ttg 的差、剩对 crs/hafu 的
  理论空间需逐格算）；预注册必须带「复制完备率」列。
- **D3 情绪/人气条件化定价**（卡 A2）：文献有支持有反证（Flepp 条件支持、
  Štrumbelj 反对），量级先验 1–3pp；E-40 七面是战绩条件化非人气条件化，
  本族未登记。判读=弱先验、大概率不过下注面门，按 D-06 惯例「只测不押」
  进预注册；若测，代理变量用联赛人气分层（大赛期 vs 常规期人群结构），
  与 05 普查的注数结构联动。
- **澄清两条「文献有但库内已覆盖」防误报**：
  - 低关注度市场梯度（AEA 业余体育 <https://www.aeaweb.org/conference/2010/retrieve.php?pdfid=406>、NHL totals <https://ideas.repec.org/a/ebl/ecbull/eb-10-00729.html>）——库内 EM-1 联赛族（F1 全负）已覆盖 JC 挂牌集合内的梯度；JC 未挂牌联赛不可交易。
  - 平局恐惧/特定结果面（SAGE 2026 <https://journals.sagepub.com/doi/10.1177/15270025261438385>、Hegarty–Whelan 两市场比较 <https://www.ucd.ie/economics/t4media/WP23_05.pdf>）——库内 E-06 收盘 d 偏差 <0.2pp + E-24 池面平局低买 refuted + J1/J2 民间排平钉死，固定赔线已覆盖；文献结论与库内实测冲突时以库内为准。

---

## 对下周期 spec 的输入（每条一句话）

1. D2（跨玩法最优表达/dutching 复制）是唯一「文献先验×库内零登记×零新
   数据×可证伪口径现成」四项全满足的新面——建议进 06 表面穷举票的差集
   矩阵优先格，预注册复用票 22 配对法。
2. D3（人气条件化）登记为「只测不押」观察面，与 05 注数结构联动。
3. D1 归 05 事实矩阵（map 裁决⑤），本票不产策略。
4. B 族（快吃慢）重开触发器=JC 定价机制变更（抄价化），挂 H8/E-42 结构
   漂移语义，不作为独立路线。
5. C 五分类表收进教训库种子（§4.2(5) 落地时引用）：任何新「便宜价」先
   归类再开票。
