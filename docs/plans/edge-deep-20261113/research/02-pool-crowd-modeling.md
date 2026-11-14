# 研究卡 02：彩池/toto 人群建模文献扫荡

- 票：`issues/02-pool-crowd-modeling.md`（κ 选场集中维 + LLM 人群模拟器先验）
- 日期：2026-11-13。方法：WebSearch 多轮学术检索 + 一手来源核读（Snowberg–Wolfers NBER 全文、Compiani et al. 全文、Ziemba 2020 综述全文）。
- 证据分档（全卡统一标注）：**〔A 档〕过同行评审 + 多数据集/跨池稳健或样本外验证**；**〔B 档〕过同行评审（期刊/会议）但样本内为主**；**〔C 档〕预印本/工作论文/行业标称**。外部材料一律只作先验不作证据。
- 判读基准：本地市场为中国体彩 14 场/任 9（parimutuel 65% 返奖、单注 500 万封顶、>1 万奖金 20% 全额偶然所得税）；监督面=官方 prize_tiers 1,738 期（14 场 1,625 + 4 场进球 113，含逐期销量与中奖注数）；κ=选场集中参数（E-43 唯一未识别维，κ=4 时三面残差 MAE 0.623→0.464 但授权网格内不过门）。

## 总判读（TL;DR）

1. 文献中**没有 toto 选场集中度（κ）的直接参数化先例**——最接近的形态是 lotto「号码集中度/票数分布」模型（Simon 1999、Henze 1997、Stern–Cover 1989）与「未覆盖组合 20–40%」的 coverage 事实。这些形态的**全部可提取价值都是「避开人群以减少分享」而非提高命中率**，在 65% 返奖+税墙+封顶下不可直接迁移为正 EV 来源。κ 应定位为**注数面监督模型的分布参数**（用于校准票族/分享结构），不是选号信号。
2. 代表性 agent vs 异质类型之争有成熟方法论：**跨池/跨面一致性检验**（Snowberg–Wolfers 用 exacta/quinella/trifecta 价格区分两类 representative 模型）与**聚合数据识别个体分布**（Chiappori et al. 2019 Econometrica）——后者在计量上直接背书「官方注数面足以识别人群分布参数」。goalx 的三面样本外检验设计在文献中有直接方法论对应物。
3. 滚存经济学文献量级充足且方向一致：own-loss 弹性 1.5–1.7（Compiani et al.）、弹性随奖池**非线性**（低奖池 thrill 型人群、高奖池 money 型人群——滚存改变**人群构成**是结构机制）；但全部量级是**销量弹性**（供给侧），文献中滚存红利的单注可提取边际只在「买断奖池」（buying the pot，10–25% edge，返奖率与税制完全不同的彩票）出现，与本地 z=+1.36 未过门相容。
4. 复式票/系统票的跨腿相关：**无直接学术先例**（14 场/任 9 复式建模=空白），但有同构模板——exacta/trifecta 文献的 Harville 条件独立 → discounted Harville（α≈0.81）修正，即「用单腿份额预测复合分布、残差承载相关结构」；Ziemba 综述明确记录多腿池（pick 6）中 FLB **反转**（人群超买热门腿）——多腿池人群行为≠单池人群行为的直接证据，支持 E-43「出口在跨腿相关」的方向。
5. LLM 人群模拟器：persona 条件化生成人群分布的方法学已立（Horton homo silicus、Argyle algorithmic fidelity），但**没有任何「LLM 模拟购票人群 + 官方注数监督」的先例**（检索至 2026-11，最近的是 LLM 赛马决策评测 JockeyBench）。可行性判读：方法合法、域空白、须以 discounted-Harville 型参数化基线与结构化需求模型（Compiani 式）为对照基线，且第一死法是 LLM 输出分布的方差坍缩（mode collapse）导致复式票族尾部拟合失败。
6. 中文文献：预期稀缺**确认**。只有销量因素分析（李刚 2018）与问卷/动机类购彩行为研究，无彩池注数面/份额面建模——无本地人群参数先验可抄，也无竞争性先例。

---

## A. 问题 (a)：选号/选场集中度的既有参数化形态

### A1. Simon (1999) 票数分布模型

- 出处：Simon, J. (1999). "An Analysis of the Distribution of Combinations Chosen by UK National Lottery Players." *Journal of Risk and Uncertainty* 17(3)。链接：https://link.springer.com/article/10.1023/A:1007720506005（检索确认条目；亦见引文 https://www.journals.uchicago.edu/doi/10.1086/521847）
- 机制：对英国国家彩票玩家实际选择的组合分布建模——生日/幸运数字/图形模式使组合被选频率高度非均匀（最热组合可达均值数倍至数十倍），核心产出是**组合×被选次数的分布近似模型**，并推论期望派彩因分享而异。
- 适用边界：纯随机开奖 + 玩家自选号码的 lotto（luck-skill 象限中「中奖靠运气、派彩受技能影响」）；parimutuel 分享只影响派彩不影响中奖率。**不适用于赛果非等概率的 toto**——toto 的非均匀性来自赛果概率感知，不是号码心理。
- 可迁移性判读：这是文献中「ticket-count distribution」的标准形态。对 goalx 的直接启示是**监督面形态**：任 9/14 场的注数面本质是「组合×注数分布」，Simon 式建模目标（拟合分布而非均值）与 goalx 的注数三面检验同构；但 Simon 的集中度来源（号码心理）不能搬。
- 死法预警：把「号码不受欢迎→EV 提升」直接映射为「选冷门场次组合→EV 提升」——机制不同（后者受赛果概率与派彩结构支配），文献不背书。〔B 档〕

### A2. Henze (1997) 热门票统计画像 + 号码偏好系列

- 出处：Henze, N. (1997). "A statistical and probabilistic analysis of popular lottery tickets." *Statistica Neerlandica* 51(2):155–163。https://ideas.repec.org/a/bla/stanee/v51y1997i2p155-163.html；后续：Wang et al. (2016) https://www.sas.upenn.edu/~baron/journal/15/151103a/jdm151103a.html（7 号 4.19% vs 34 号 1.43%）；Polin et al. (2021) https://www.cambridge.org/core/journals/judgment-and-decision-making/article/patterns-in-manually-selected-numbers-in-the-israeli-lottery/F7167C1DD46E4876DAFCDDD6CE8F238C
- 机制：2,588 张高频票画像——往期中奖号、连号、低数字/幸运数字被超买；非均匀是系统性、跨彩种稳定（英国/以色列/尼日利亚/加拿大复现）。
- 适用边界：同 A1，仅 lotto 号码面。
- 可迁移性判读：非均匀的**跨市场稳定性**支持 goalx 假设「人群非均匀是结构性的、可跨期估计的」——即 κ 类参数应有跨期稳定性，值得估。但形态（低数字偏好）不可搬。
- 死法预警：无。〔B 档〕

### A3. ZBGS (1986) 不受欢迎号码 EV + MacLean–Ziemba–Blazenko (1992) 可行性反例

- 出处：Ziemba, Brumelle, Gautier & Schwartz (1986)，转引自 Ziemba (2020) 综述 https://www.systemicrisk.ac.uk/sites/default/files/2020-09/dp-103.pdf（全文核读）；MacLean, Ziemba & Blazenko (1992) *Management Science* 38(11)。
- 机制：加拿大 Lotto 6/49 上避开热门号码（高数字、尾数 0/9/8，比均值冷 15–30%）期望回报 $1.50/注，叠加深滚存可达 $2.25/注。但 MZB 1992 用 growth-vs-security 分析证明：中奖概率 ~10⁻⁸ 级的策略对有限资金者**长期不可执行**（以极小仓位可保安全但命中期望要百万年量级）。
- 适用边界：返奖率 ~45–50% 无封顶无税的北美 lotto；价值来源 100% 是「少分享」。
- 可迁移性判读：这是「集中度→正 EV」的唯一成体系量级，且同时是它的死刑判例——goalx 已自行得出单腿正 EV=0，文献侧证：即使 κ 完全识别，65% 返奖+20% 税+500 万封顶下「避人群」残值不足以开门。κ 的用途应转向注数面模型校准。
- 死法预警：任何「κ 识别成功→按冷门组合下注」的推理链直接踩 MZB 92 + 税墙双雷。〔A 档（MZB 92 期刊+多数据集复现）；ZBGS 量级标称档〕

### A4. coverage gap：20–40% 组合无人覆盖

- 出处：Ziemba (2020) 综述（同上）引 Moffitt & Ziemba (2019a,b, *Wilmott*)：「即使数百万组合的 lotto，典型有 20–40% 组合未被任何票覆盖」+ buying-the-pot 正 EV 条件 a+(t+c)(1−x)E[1/(1+X)]>1，syndicate edge 典型 10–25%。
- 机制：人群自选+随机票的组合覆盖呈稀疏非均匀——大量组合零覆盖、热组合多重覆盖，分享分布因此重尾。
- 适用边界：组合空间 10⁵–10⁷ 的大 lotto/pick-6；对组合空间更小的池（任 9 ≈ 3⁹ 单式当量级、复式后更密）覆盖率高得多。
- 可迁移性判读：为「官方注数面可识别非均匀结构」提供直觉：中奖注数的方差/尾部由覆盖结构决定，goalx 派彩面（逐期中奖注数）正是这个统计量的实现——κ 单调改善残差的观察与此一致。
- 死法预警：10–25% edge 量级属于返奖率/税制/竞争结构完全不同的买断场景，禁止外推到本地。〔C 档〕

### A5. toto 池的 FLB 形态与跨市场差异

- 出处：Cain, Law & Peel (2000) UK 足球票 https://www.researchgate.net/publication/4920285_The_Favourite-Longshot_Bias_and_Market_Efficiency_in_UK_Football_Betting；Chung & Hwang (2010) *Southern Economic Journal* 76(4):884（韩国 parimutuel 体育彩票 vs 庄家赔率）https://onlinelibrary.wiley.com/doi/abs/10.4284/sej.2010.76.4.884；Woodland & Woodland (1994) *JFE* 反向 FLB；Busche & Hall (1988)/Busche (1994) 香港/日本 FLB 缺席（转引 Snowberg–Wolfers 注 1 https://www.nber.org/system/files/working_papers/w15923/w15923.pdf）；Andrikogiannopoulou (2011) 会议论文（draw 偏向放大 FLB）https://crete.aueb.gr/2012/papers/papers%20more%20recent/Andrikogiannopoulou.pdf
- 机制：单腿频率面的人群形态（热门 vs 冷门相对公允的偏离）在 toto/足球池普遍存在但**方向与强度按市场分化**：英国 pools 有 FLB；韩国 toto 人群相对庄家赔率**超买热门**；日本/香港赛马无 FLB；棒球反 FLB。
- 适用边界：全部是「单腿份额 vs 某基准」的形态学，不是选场集中参数。
- 可迁移性判读：**跨市场分化直接解释本地 draw aversion 反向（平局高买 +6.7pp）不构成异常**——toto 人群形态本来就不是普适常数，本地必须自估，这也正是 E-43 拒绝全部低维人群设定的文献侧证。
- 死法预警：把任何单一市场的 FLB 方向/斜率当本地先验强加。〔A 档（Chung–Hwang/Cain–Law–Peel 均期刊+数据集）〕

---

## B. 问题 (b)：representative agent vs heterogeneous types 的验证方法

### B1. Snowberg & Wolfers (2010)：跨池一致性检验范式

- 出处：*JPE* 118(4):723–746。https://www.journals.uchicago.edu/doi/abs/10.1086/655844；NBER 全文（本卡核读）https://www.nber.org/system/files/working_papers/w15923/w15923.pdf
- 机制：representative bettor 的两类解释（risk-love 效用 vs 概率错估）在 win 池数据**观测等价**；作者把同一模型外推到 exacta/quinella/trifecta 复合池定价，比较谁同时解释多池价格——错估类（Prelec 权重函数，拟合 a=0.928）显著胜出（exacta 价格误差改进 18.4%，trifecta 42.9%）。数据 640 万马次（1992–2001）。
- 适用边界：赛马 parimutuel；「复合池」是同场比赛的复合事件，不是跨场次多腿。
- 可迁移性判读：**本票最可迁移的方法论**——「同一人群模型必须同时定价所有官方面（14 场注数/派彩 + 任 9 注数），跨面残差一致才算模型成立」与 goalx 三面样本外检验完全同构；且给出了参数化菜单（Prelec 权重 a 单参数是最低维的错估形态，可作 κ 之外的第二维候选）。
- 死法预警：S–W 的判别依赖「复合池价格=单池价格×条件独立结构」这一桥梁；跨场次无此桥梁，判别力来源要重新论证。〔A 档〕

### B2. Gandhi & Serrano-Padial (2015)：两类型信念异质均衡

- 出处：*Review of Economic Studies* 82(1):156–186。https://ideas.repec.org/a/oup/restud/v82y2015i1p156-186.html
- 机制：均衡中少量「噪声信念」bettor + 「准确信念」bettor 的混合即内生产生 FLB——异质性不是 representative 模型的补充而是 FLB 的充分生成机制；equilibrium 映射到需求系统。
- 适用边界：理论+赛马数据校准。
- 可迁移性判读：给 LLM 人群模拟器**类型分布先验**：人群=少量 sharp + 大量 noisy 的混合是最小可识别设定（两类即可匹配一阶池面形态）；比连续分布假设更省监督面自由度。
- 死法预警：类型数与监督面信息量须匹配——1,738 期×三面撑不起多于 2–3 个自由类型的识别。〔A 档〕

### B3. Chiappori, Salanié, Salanié & Gandhi (2019)：聚合注数→个体偏好分布

- 出处：*Econometrica* 87(1):1–36。https://onlinelibrary.wiley.com/doi/abs/10.3982/ECTA11165；WP 全文 https://www.tse-fr.eu/sites/default/files/TSE/documents/doc/by/salanie/aggregate.pdf
- 机制：不用个体投注数据，仅用聚合注数（池份额）即可**非参数识别** bettor 风险偏好分布（纵向差异化需求框架，承 Jullien–Salanié 2000 的 ML 框架）。
- 适用边界：parimutuel 赛马池（价格=份额内生）。
- 可迁移性判读：直接背书 goalx 用官方注数面识别人群分布参数的**计量合法性**——κ 类参数不是「凑拟合的自由度」而是可识别结构对象。三面（注数/派彩/中奖注数）比单池份额信息更多，识别条件更有利。
- 死法预警：识别的是分布的受限特征（set/partial identification 边界），不是完整票族分布——复式票族的联合分布识别仍需额外结构（见 D 节）。〔A 档〕

### B4. 结构化替代基准：Compiani–Magnolfi–Smith 滚存彩票均衡模型

- 出处："An Equilibrium Model of Rollover Lotteries"（2024-03 工作论文，本卡全文核读）https://cris.web.unc.edu/wp-content/uploads/sites/16302/2024/03/Lotteries.pdf
- 机制：不用微观模拟——需求曲线（thrill 异质性的简约式）× 供给曲线（=彩票规则的确定性函数，无需估计）交点定均衡；用滚存机制的外生随机性做工具变量，非参数（Bernstein 多项式 sieve-GMM）估需求；**样本外预测 2015–2017（含 Powerball 改规则）表现良好**。
- 适用边界：号码型 rollover lotto（销售面/期望损失面）；不含票族分布面。
- 可迁移性判读：给 LLM 模拟器定义了**必须打败的结构基线**：若一个「无微观行为假设」的均衡模型已能以官方销量+奖池数据样本外预测，则模拟器的增量必须来自它做不到的面——即复式票族分布与派彩面（κ 与跨腿相关所在的维度）。这把「建模拟器」的必要性收窄为可证伪命题。
- 死法预警：工作论文档，结论可能随评审修订；勿引为定论。〔C 档（样本外验证自报良好）〕

---

## C. 问题 (c)：滚存经济学量级

### C1. Cook & Clotfelter (1993)：滚存的规模经济

- 出处：*AER* 83(3):634–643。https://www.jstor.org/stable/2117538
- 机制：lotto 吸引力依赖「有人中头奖的频率」→ 奖池规模须与参与人口成比例；滚存把小市场无法支持的头部奖池变成可实现——滚存是需求侧的「补贴」（后由 Compiani et al. 形式化为 inverse supply 下移）。
- 适用边界：国家/州级 lotto 设计面。
- 可迁移性判读：滚存期结构信号真实（E-25 +45% 一等奖贡献）的机制侧证：滚存改变期望损失→改变边际参与者的参与决策，是结构效应不是噪声。
- 死法预警：无直接单注边际含义。〔A 档〕

### C2. 弹性量级锚点

- 出处：Compiani–Magnolfi–Smith（2024，同 B4）：own-loss 弹性均值 **1.5–1.7**，两彩种间替代≈0，且**弹性随奖池非线性**（低奖池 thrill 型低弹性、高奖池 money 型高弹性=滚存期人群构成变化的结构证据）；Forrest, Gulley & Simmons (2000) *National Tax Journal* 53:853–863（UK 需求弹性）；Forrest, Simmons & Chesterton (2002) *Economic Inquiry* 40(3):485–496 "Buying a Dream" https://onlinelibrary.wiley.com/doi/pdf/10.1093/ei/40.3.485（滚存驱动的销量响应，替代模型对比）。
- 机制：见上；销量对滚存/期望损失的响应是文献里最稳的量级（弹性 >1 = 滚存「补贴」在 Laffer 峰值外对发行方有利）。
- 适用边界：全部是**总销量面**（aggregated demand），不是票族/份额面。
- 可迁移性判读：goalx 已观察的滚存期人群行为变化可挂靠该机制（构成变化：money 型边际进入者），但文献不提供「滚存期单注可提取边际」的任何正量级——与本地税后 z=+1.36 未过门一致：滚存红利被 65% 返奖+税墙吸收是文献预期内的结果。
- 死法预警：把销量弹性>1 误读为「滚存期存在正 EV」——弹性是发行方收入概念，不是 bettor 边际。〔B 档（FSC 2002/FGS 2000 期刊样本内）；Compiani 弹性 C 档〕

### C3. dead money 的两个语义

- 出处：Ziemba (2020) 综述（同 A3/A4）：①lotto 语义=滚存池/未派发奖金滚入下期（ZBGS：carryover 使冷号 EV 至 $2.25）；②赛马多腿池语义=无人命中的池整体滚存（Rainbow Pick 6 实例：carryover $3.1M 时买断策略正 EV）。
- 机制：滚存资金对新注是「外部钱」——不稀释当期派彩池但当期可赢，机械性降低期望损失。
- 适用边界：见 A4；本地 14 场滚存+调节基金同构于语义①。
- 可迁移性判读：本地滚存结构信号真实（E-25）与文献机制吻合；但 pick-6 买断正 EV 依赖「覆盖稀疏+无税+高滚存」，三者本地全不满足。
- 死法预警：同 A3。〔C 档（量级）／机制 A 档〕

### C4. 滚存期人群构成变化

- 出处：Compiani et al.（B4）弹性-奖池非线性；Guryan & Kearney (2008) *AER* "Gambling at lucky stores"（中奖事件对本地后续销量的局部拉动，转引 Compiani）。
- 机制：滚存不是同质人群加量，而是**边际人群构成改变**（thrill→money 型）——均衡框架下这是弹性变化的来源。
- 适用边界：国家 lotto 证据；toto 池无直接对应研究（空白）。
- 可迁移性判读：这是 κ 维的一条文献级支持线：滚存期的人群应被建模为**构成变化**（类型混合权重漂移）而非固定人群加注——LLM 模拟器的类型权重应允许滚存状态条件化。
- 死法预警：量级来自 lotto，toto 池参与成本/信息结构不同。〔B/C 档〕

---

## D. 问题 (d)：复式票/系统票与跨腿相关

### D1. 复合池定价的条件独立模板（Harville → discounted Harville）

- 出处：Harville (1973) *JASA*；Snowberg–Wolfers (2010)（同 B1）显示 Harville 条件独立系统性有偏但预测力强（R²≈赢/放回归的 4/5）；Ziemba (2020) 综述：实务修正 **discounted Harville q*ᵢ=qᵢ^α/Σq^α，α≈0.81（第二位）、α²≈0.64（第三位）**，Benter (1994) 香港实盘使用。
- 机制：复合事件概率=单事件概率×条件概率；条件独立性可检验可修正，残差=相关结构，且修正参数少（1 个 α）。
- 适用边界：同场名次间（exacta/trifecta）——**不是跨场次**。
- 可迁移性判读：E-43 出口（同票多腿双选的跨腿相关）没有直接文献先例，但有可移植模板：用单腿份额模型（κ 类）预测复式票族分布，跨腿相关以低维修正参数承载，官方注数监督残差。这是「更高维」的最省自由度路径，且 α 型修正在实战系（Benter）被验证过。
- 死法预警：α≈0.81 是名次依赖（同场强耦合），跨场次耦合机制完全不同（人群心理/信息相关），数值不可搬、只有「低维乘子修正」的形式可搬。〔A 档（S–W 判别）；α 数值 C 档（实务标称）〕

### D2. 多腿池中 FLB 反转

- 出处：Ziemba (2020) 综述（同上）：pick 6 等低概率高派彩多腿池中**偏差反转为超买热门**（"in complex low probability high payoff exotic wagers such as the Pick 6, the bias reverses to overbet the favorite"）；小资金玩家普遍热门贯穿票，导致赢家多、分享重。
- 机制：多腿池的人群策略行为（保守贯穿）与单池（博冷）系统性不同。
- 适用边界：赛马 pick-N；定性机制。
- 可迁移性判读：**多腿池人群行为≠单腿人群行为的直接文献证据**——支持 E-43 把出口放在跨腿相关维的判断；同时预警：本地复式票（双选）人群的相关结构可能与单选人群不同向，须单独估计。
- 死法预警：仅定性，无量级。〔B 档（综述转引多源）〕

### D3. correlated parlay（跨腿相关定价）的学术现状

- 出处：University of West Florida institutional repository "Correlated parlay betting" https://ircommons.uwf.edu/esploro/outputs/journalArticle/Correlated-parlay-betting-An-analysis-of/99380090298406600；行业定价实践（same-game parlay 相关腿重定价）https://www.caesars.com/sportsbook-and-casino/betting-guide/same-game-parlay
- 机制：同一比赛多腿（favorite/over）统计相关→复合真实赔率≠独立乘积；庄家主动检测并重定价。
- 适用边界：固定赔率 same-game parlay；**跨场次** accumulator 的相关在学术上基本空白。
- 可迁移性判读：确认空白：跨场次复式相关的可提取低效无成体系证据——goalx 若在该维发现信号属文献空白区，须完全依赖官方注数监督自证（这也与验证介质硬门一致）。
- 死法预警：行业「相关腿会被重定价」说明该类低效在固定赔率市场被收割快；parimutuel 池无庄家重定价，但同样可能被 syndicate 收割——本地无此证据面，只能靠历史注数回放。〔C 档〕

### D4. 香港多腿池（Double/Triple Trio、Six Up）研究面

- 出处：Ziemba (2020) 综述（同上，HKJC 奖池结构：多腿池 22–25% take、无人命中整体滚存）；Gramm (2006) *Financial Review* 跨池型效率 https://www.jstor.org/stable/20111861；Bacon-Shone/Lo/Henery 系列（载 Hausch, Lo & Ziemba 1994/2008《Efficiency of Racetrack Betting Markets》）。
- 机制：香港巨池+深流动性下各池型效率差异与条件概率修正（D1 的 α 即出自此系）。
- 适用边界：赛马多腿池。
- 可迁移性判读：方法学上最成熟的「多腿池人群建模+残差修正」案例库；Ziemba 自述曾为加拿大 National Sports Pool（15 场 1X2 足球池）建模并在联邦法院案中击败该池设计——**toto 型池可被概率模型击败**的实例存在（标称，无论文细节）。
- 死法预警：Ziemba 体育池案例是咨询/法庭证词（2017 回忆录），无同行评审细节，只作存在性证明。〔B/C 档〕

---

## E. 问题 (e)：中文文献边界（如实记稀缺）

### E1. 竞猜型彩票的中文研究面

- 出处：李刚 (2018)《中国竞猜型体育彩票发展对策的研究》《中国体育科技》http://tykx.xml-journal.net/cn/article/pdf/preview/10.16469/j.css.201809003.pdf（销量影响因素定量分析）；问卷/动机类：《基于计划行为理论的体育彩票购彩行为研究》https://www.researchgate.net/publication/380693558、《多维感知价值对竞猜型体育彩票消费者购彩行为的影响研究》（天津体育学院学报，CNKI）；综述入口：清华大学彩票研究结题报告（2018）https://www.cideg.tsinghua.edu.cn/upload_files/file/20180518/1526615247581026875.pdf
- 机制：中文文献集中在①销量/宏观因素 ②购彩动机-态度-行为的问卷模型（TPB/感知价值/人格）③责任彩票/病理性购彩。**没有任何彩池注数面、份额面、派彩面的人群建模研究**；14 场/任 9 的具体玩法级研究在可及检索中为零。
- 适用边界：检索基于公开 web（知网页面零星可见），不排除 CNKI 内有未被索引的硕士论文做玩法级分析——按「可及性=无」如实记边界。
- 可迁移性判读：双面：(正) goalx 的 1,738 期官方注数监督面在中文文献无竞争先例、无先验可抄——独占面；(负) 无本地人群参数（类型混合比、κ 量级、draw 偏向）可借，全部自估，文献先验只能取自欧美/东亚 toto 且已知跨市场分化（A5）。
- 死法预警：把问卷面结论（动机、非理性）当作池面行为参数——测量对象不同层。〔B 档（李刚 2018 等）；边界结论本身为检索事实〕

---

## F. LLM 人群模拟器可行性判读（候选方向核心）

### F1. 方法学地基：persona 条件化人群生成

- 出处：Horton (2023) "Large Language Models as Simulated Economic Agents: What Can We Learn from Homo Silicus?" NBER w31122 / EC'24 https://www.nber.org/papers/w31122（LLM=隐式人类行为计算模型，persona+情景→行为，硅采样实验）；Argyle et al. (2023) "Out of One, Many" *Political Analysis* https://www.cambridge.org/core/journals/political-analysis/article/out-of-one-many-using-language-models-to-simulate-human-samples/035D7C8A55B237942FB6DBAD7CAA4E49（**algorithmic fidelity**：GPT-3 按 ANES 社会人口 backstory 条件化后响应分布对齐人类子群体）；Park et al. (2023) Generative Agents（UIST 2023）https://arxiv.org/abs/2304.03442（记忆-反思-规划的 agent 架构）。
- 机制：以 persona 条件化驱动 LLM 生成「人类样本」的分布性质，已被验证于意见分布/简单经济博弈/社会模拟。
- 适用边界：验证域=调查题、low-stakes 博弈、25-agent 小镇行为学；**没有任何高频金融/投注分布的对齐验证**。
- 可迁移性判读：goalx 候选「LLM 模拟购票人群生成票族分布，官方注数监督」在方法学上有地基（persona→分布生成），且监督面设计（1,738 期注数三面）恰好是 Argyle 式 fidelity 检验的强化版（分布级而非均值级对齐）。可行性判读：**合法但无域内先例**，属空白区自证。
- 死法预警：algorithmic fidelity 对 conditioning 细节（措辞/温度/persona 粒度）高度敏感（Argyle 自证）；购彩人群的 persona 描述本身无本地数据源（E1 空白），persona 集合的设计自由度会反噬「无自由度吹嘘」。〔B 档（Argyle/Park 过评审）；Horton C/B 档〕

### F2. 第一死法：方差坍缩与尾部失配

- 出处：Argyle et al.（同上，fidelity 条件化敏感）；Schoenegger et al. (2024) "Wisdom of the Silicon Crowd" https://pmc.ncbi.nlm.nih.gov/articles/PMC11800985（12 个 LLM 集成的二元预测接近人群智慧——**但这是均值/众数层面**的对齐）。
- 机制：LLM 输出分布系统性集中（mode collapse 倾向），而注数面的可利用信息恰在**复式票族的尾部与联合分布**（κ 与跨腿相关所在）。
- 可迁移性判读：模拟器若只在边缘分布（单腿份额）对齐注数面，不构成对 E-43 未识别维的任何推进——监督面必须含任 9 注数与派彩（联合/尾部）且用分布级指标（如 CRPS/尾部分位）而非均值误差验收。
- 死法预警：用「平均注数拟合良好」宣告模拟器有效。〔B 档〕

### F3. 域内空白与最近邻

- 出处：JockeyBench（arXiv:2610.19589，LLM agent 在（日）赛马 parimutuel 决策上的评测）https://arxiv.org/abs/2610.19589；PolySwarm 多 agent LLM 预测市场交易（arXiv:2604.03888）https://arxiv.org/html/2604.03888v1；Alympics（COLING 2025，LLM agent 博弈论模拟含 parimutuel 式竞赛）；persona 条件风险行为实验（arXiv:2603.15831）。
- 机制：现有 LLM×parimutuel 工作全部是「**让 LLM 当 bettor 挣钱/决策**」或「LLM 集成预测」，没有「**模拟整个人群的票族分布并用官方注数监督校准**」的先例。
- 可迁移性判读：goalx 候选方向的定位因此清晰：不是又一个「LLM 选号器」，而是**人群分布生成器**——与 JockeyBench 类工作正交，无先例可对标也无先例可借力；成功标准只能自定（对齐注数三面+打败 D1 式参数化基线）。
- 死法预警：范围蔓延成「LLM 预测赛果」（已有大量失败/可疑先例，且 γ 主观线另有其票）；模拟器票只评估分布对齐，禁止混入预测能力叙事。〔C 档〕

### F4. 信息泄漏风险

- 出处：F1 各文（LLM 训练语料含公开博彩研究/赔率数据）。
- 机制：LLM 可能「背出」公开文献中的池面规律（如 FLB 方向），使模拟器在回放监督面上虚高——这不是学到了本地人群，而是记忆了别的市场。
- 可迁移性判读：验收设计须含「文献先验隔离检验」：若模拟器在本地反常维（draw 高买）上被欧式先验拽回（生成 draw 低买），即为泄漏/先验污染的直接证据——这本身可当作一个诊断实验，成本极低、先于建全量模拟器执行。
- 死法预警：跳过泄漏检验直接上全量对齐。〔方法论推演，C 档〕

### F5. 必须打败的两条基线

- 出处：B4（Compiani 结构均衡：官方销量+奖池→样本外预测）与 D1（discounted-Harville 型低维修正：单腿模型→复合分布）。
- 可迁移性判读（综合）：LLM 人群模拟器立项的必要条件=在注数三面上同时打败 ①κ 型低维份额模型+跨腿乘子修正 ②结构化均衡面预测；充分条件=能生成两者都给不出的**票族联合分布**（复式票族的跨腿结构）。二者都可在 1,738 期监督面上回放检验，与验证介质硬门一致。
- 死法预警：若 ①② 已达注数三面噪声底，模拟器无存在必要——按「发现优先于建设」直接关门不建。〔判读〕

---

## G. 对 κ 维与监督面落地的综合判读

1. **κ 的文献定位**：无直接参数化先例（toto 选场集中=空白）；最近邻是 lotto 票数分布模型（A1/A2）与复合定价低维修正（D1）。κ 单调改善注数面残差但不过门的现象与文献量级判断一致：低维人群参数在净池层面解释力天然有限（S–W 显示即使 640 万样本，representative 参数也只在跨池检验下才有判别力）。
2. **κ 的正确用途**：作注数面监督模型的分布参数（校准票族/分享结构，服务派彩面预测），不作选号信号（A3 死刑判例 + 本地正 EV=0 事实）。
3. **识别合法性**：聚合注数→人群分布的识别有 Econometrica 级方法论背书（B3）；三面信息量优于单池份额。
4. **跨腿相关（E-43 出口）**：唯一可用模板是「单腿模型×低维相关乘子、残差监督」（D1 形式），且多腿池人群行为异于单池有定性证据（D2）；该维在学术与中文文献双双空白，只能靠官方注数回放自证。
5. **LLM 模拟器**：可行但有五道闸——persona 无本地数据源（E1）、方差坍缩（F2）、无域内先例（F3）、信息泄漏（F4）、双基线增量门（F5）。建议的最小前置实验=泄漏诊断 + κ+乘子基线的注数三面残差基线，两者都不需要建模拟器本体。
6. **滚存**：文献只给机制与销量弹性（C 节），不给单注边际——E-25 不可用的结论不受文献挑战；滚存期人群构成变化（C4）值得作为模拟器/份额模型的类型权重条件变量。

## 证据分档汇总

| 卡 | 来源 | 档 |
|---|---|---|
| A1/A2 | Simon 1999 JRU; Henze 1997 Stat.Neerl. | B |
| A3 | MZB 1992 Mgmt Sci（+ZBGS 量级标称） | A（量级 C） |
| A5 | Cain–Law–Peel 2000; Chung–Hwang 2010 SEJ; Woodland² 1994; Busche | A |
| B1 | Snowberg–Wolfers 2010 JPE | A |
| B2 | Gandhi–Serrano-Padial 2015 REStud | A |
| B3 | Chiappori et al 2019 Econometrica | A |
| B4 | Compiani et al 2024 WP（样本外自报） | C |
| C1 | Cook–Clotfelter 1993 AER | A |
| C2 | Forrest et al 2000/2002（B）；Compiani 弹性（C） | B/C |
| C3/C4 | Ziemba 2020 综述；Guryan–Kearney 2008 AER | B/C |
| D1 | S–W 2010（A）；α 实务标称（C） | A/C |
| D2/D4 | Ziemba 2020 综述转引 | B/C |
| D3 | UWF repository + 行业 | C |
| E1 | 李刚 2018 等 | B（边界=检索事实） |
| F1 | Argyle 2023 PA; Park 2023 UIST; Horton NBER | B/C |
| F2 | Schoenegger 2024 | B |
| F3 | JockeyBench 等	arXiv | C |
