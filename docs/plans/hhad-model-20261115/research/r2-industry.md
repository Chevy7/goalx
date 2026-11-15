# R2 业界定价实践：让球盘价格编译与线生成

票：`.scratch/hhad-model-20261115/issues/02-r2-industry-pricing-practice.md`
日期：2026-11-15。调研范围：书商/机构对让球盘（欧让 handicap-WDL 三向 + 亚盘让球）的定价实务。
来源类型：书商官方材料（Pinnacle）、从业者数据站（Football-Data/Buchdahl）、模型公司公开材料（Starlizard）、学术论文（Hegarty & Whelan、Constantinou、Marttinen）、实务博客（TradeMate、Smarkets、中文换算材料）。
可用性说明：Pinnacle 官网 2025 年改版后旧 betting-resources 链接大面积死链（302 → rebrand.ly → 空壳域名 raftiscold.store），两篇关键文章正文经 Wayback 抓取失败（ECONNRESET / 只返回存档壳），文中关键数字以多个独立搜索摘要交叉确认，均已标注。

---

## Q1 让球线从何而来：supremacy 编译 → 线生成 → 价格编译流水线

**共识流水线（多源交叉）**：

1. **评级/参数层**：攻防强度评级（进球/失球或 xG）→ 得出两队期望进球 λ_home、λ_away（[Football-Data 评级体系页](https://betting.football-data.co.uk/ratings.php) 的 goals superiority 评级即此思路；实务综述见 [Soccerwidow: How do bookmakers tick](https://www.soccerwidow.com/football-gambling/betting-basics/how-do-bookmakers-tick/)（经搜索摘要））。
2. **supremacy / 期望净胜球层**：λ_home − λ_away = 期望净胜球（supremacy），λ_home + λ_away = 期望总进球。英国价差公司（Sporting Index 等）的 supremacy 市场直接以点差报价这一期望值，如 supremacy 报 1.4–1.6，点差宽度即公司边际（[Sportmonks 足球价差投注词条](https://sportmonks.com/glossary/spread-betting-football)、[Sporting Index 术语表](https://www.sportingindex.com/help-support/spread-betting-glossary)）；结算值即 make-up（实际净胜球），公司靠「期望值 ± 点差」赚钱。
3. **分布/比分矩阵层**：用泊松类模型把两个 λ 展开为比分概率矩阵，所有市场（1X2、亚盘、欧让、大小球、波胆）都从同一矩阵聚合派生（[HackerEarth: Poisson 与赔率](https://www.hackerearth.com/blog/football-betting-odds-work-using-poisson-distribution)、[Smarkets 泊松教程](https://help.smarkets.com/hc/en-gb/articles/115001457989-How-to-calculate-Poisson-distribution-for-football-betting)、[impliedscore 比分矩阵计算器](https://impliedscore.com/poisson-football)）。
4. **tissue（底价）→ 加水**：编译员先估「真概率」（tissue prices），再叠 overround（[Football-Data 投注指南](https://football-data.co.uk/betting.php)、[Buchdahl: Principles of Value Betting](https://betting.football-data.co.uk/value.php)："well-established bookmakers are very good at setting prices, estimating the true chance of sporting outcomes"）。
5. **挂牌后随流调价**：开盘后价格随信息与资金流持续移动至收盘（见 Q3）。

**线是谁定的**：Marttinen（2002，Trinity College Dublin 硕士论文 [*Creating a Profitable Betting Strategy for Football by Using Statistical Modelling*](https://www.researchgate.net/publication/228432057)）pp.65–71 访谈某大书商编译员：编译以 3–4 人小组运作，**由一名 head odds compiler 最终拍板对外价格**（本条经二手引用确认：[Scribd 存档](https://www.scribd.com/doc/58307386/Creating-a-Profitable-Betting-Strategy-for-Football-by-Using-Statistical-Modelling) 及后续论文转引；原文全文未能直接读取，见文末缺口清单）。现代 sharp 书商（Pinnacle）则是「模型 + 交易员 + 跟随聪明钱」的半自动流程，其交易总监 Marco Blume 在多次公开访谈/AMA 中描述过该流程（[Pinnacle Betting Podcast AMA，2020](https://www.pinnacle.com/en/betting-resources/)，经搜索摘要；节目源已随改版漂移）。

**模型公司侧**：Starlizard（Tony Bloom 的投注咨询/辛迪加，公开资料最多的一家）官网自述为「数据采集 → world leading match predictions → 高频交易执行」（[starlizard.com](https://starlizard.com)）；媒体深挖称其用统计模型产出「比书商更锐」的赔率并主要打亚盘（[The Athletic: Tony Bloom, his £600m syndicate…](https://www.nytimes.com/athletic/6865054/2025/12/06/tony-bloom-brighton-betting-starlizard-court-case)，2025-12；Reddit 社区讨论其以亚盘为主战场、门槛约 £2m）。官网 insights/perspectives 板块已 404，未见公开方法论长文——机构细节主要靠媒体/法庭报道。

**何时冻结、能否变动**：不冻结、一直能动。市场制造者（Pinnacle/Circa 类）对大赛约提前一周开盘，软书商或更早（Buchdahl 抽样 50 场中 48 场 bet365 先于 Pinnacle 开盘，且 Pinnacle 开盘前 bet365 的极端价格已被打掉，[Opening Price Wisdom, 2017](https://football-data.co.uk/blog/opening_price_wisdom.php)）；开赛后市场于开球时停止、转 in-play，收盘价（closing line）就此锁定。

## Q2 三向让球盘（含平局）与亚盘的定价差异

| 维度 | 欧让 handicap-WDL（三向） | 亚盘（两向） |
|---|---|---|
| 结果集 | 让分后仍保留 home/draw/away 三结果，无 push | 消灭平局票：整数线 push 退款，半线无平局，四分之一线拆两注 |
| 线粒度 | 仅整数线（-1、-2…） | 整数/半/四分之一线 |
| 平局语义 | Draw -1 = 恰好净胜 1 球，可单独下注 | 平局质量走 push/半赢/半输（[Pinnacle 帮助中心](https://support.pinnacle.bet/hc/en-us/articles/45192816682769-What-is-an-Asian-Handicap-in-soccer-betting)：四分之一线 "splits your stake between two handicap or total lines"，-1.25 = 一半 -1.0 + 一半 -1.5） |
| 边际 | 三结果摊水，典型 5–8% | 两结果摊水，典型 2–4%（[asian-handicap-bet.com 对比](https://asian-handicap-bet.com/)（经搜索摘要）；Pinnacle 亚盘 overround 通常 < 2%） |
| 客群/锐度 | 娱乐向软盘为主 | 职业玩家主战场："Professional bettors often prefer Asian Handicap betting because pricing tends to be sharper and margins lower than traditional 1X2 markets"（[Pinnacle: 最佳市场](https://www.pinnacle.com/betting-resources/en/soccer/what-are-the-best-markets-to-bet-on-at-the-world-soccer-cup)） |

- 欧让无 push：让分后比分落在平局，「平局票」赢、另两票输；这是 bettor 最常踩的坑（[TradeMate: Handicap Betting Explained](https://www.tradematesports.com/en/blog/handicap-betting-explained-how-it-works-in-sports)："EH 0:1 下主队恰好净胜一球 not a push — it pays the draw ticket and loses the home ticket"）。
- **价格一致性**：两类盘共享同一 supremacy/比分矩阵底价，理论无套利；实务换算链为「欧赔隐含概率 → 净胜球期望 → 理论让球线 + 水位平衡」，中文实务圈有成表的欧亚换算法（欧赔 1.70–1.75 ↔ 平半/半球盘水位对照，见百度文库/CSDN 换算材料（经搜索摘要）；泊松概率→盘口水位的 Excel 教程亦公开流传）。
- 线选择规则：亚盘主线取在隐含概率≈50/50 附近；**中心附近 0.1 球的线移动 ≈ 3.4 个百分点的隐含概率变化**（[Buchdahl: How good are Pinnacle's Asian Handicap markets?, Pinnacle, 2020-11-06](https://www.pinnacle.com/betting-resources/en/betting-strategy/how-good-are-pinnacles-asian-handicap-markets/zm62p4gdr62ngx8n)；正文已死链，数字经两个独立搜索摘要确认）。

## Q3 让球盘价格的信息含量：领先滞后 + closing line 有效性

**closing line 有效性（1X2 面）**：Buchdahl 用 4 季 87,960 对 Pinnacle 价格对验证「下注价/收盘价」比率与实际收益率呈**近似 1:1 关系**，证实收盘价是最有效的真值代理；Football-Data 因此把 Pinnacle 收盘价当作公平概率基准发布（[The Efficiency of the Pinnacle.com Closing Line, 2016](https://football-data.co.uk/blog/pinnacle_efficiency.php)）。开盘价已「efficient enough」但弱于收盘价（[Opening Price Wisdom](https://football-data.co.uk/blog/opening_price_wisdom.php)）。

**handicap 面（亚盘）读数**：
- Buchdahl（2019，22 个欧洲联赛 27,954 场 + Pinnacle 亚盘 10,431 场/52,155 个盘口）：主客方向无显著偏差（p=0.63）、盘口大小无显著偏差（p=0.51），去水后「fairly close to efficient」，边际两侧对称施加（[Are their any biases in the Football Asian Handicap Market?](https://football-data.co.uk/blog/asian_handicap_bias.php)）。
- Buchdahl（2020，Pinnacle 亚盘）：隐含概率对实际结果校准良好，无系统性错价（同上文 Pinnacle 文章）。
- Hegarty & Whelan（*Forecasting Soccer Matches With Betting Odds: A Tale of Two Markets*, [International Journal of Forecasting 41(2), 2025](https://ideas.repec.org/a/eee/intfor/v41y2025i2c803-820.html)；[MPRA 116925](https://mpra.ub.uni-muenchen.de/116925)）：11 季 22 联赛，**1X2 面有显著 favourite-longshot bias，亚盘面（低边际、两结果结构）无 FLB、可生成有效预测**——即同为市场共识，亚盘导出的概率质量优于 1X2 导出。
- Constantinou（*Investigating the efficiency of the Asian handicap football betting market with ratings and Bayesian networks*, [JSA 2022 / arXiv:2003.09384](https://arxiv.org/abs/2003.09384)）：AH 市场与传统市场「share the inefficiencies」——评级+贝叶斯网络仍能找到弱式无效的证据；亚盘并非完全有效，只是更有效。
- Hegarty & Whelan（*Do Gamblers Understand Complex Bets?*，[UCD WP23/13 / EconStor PDF](https://www.econstor.eu/bitstream/10419/296687/1/WP23_13.pdf)）：单一在线书商亚盘数据显示四分之一线等复杂注并不给玩家更好回报，长打一侧仍有 FLB——散户书商的亚盘面仍带娱乐性偏差，与 sharp 书商（Pinnacle）读数形成对照。

**领先滞后 / 线移动的信息**：
- 书商间：软书商跟随 sharp 书商定价（sharp-vs-soft 结构，[Punter2Pro: Sharp vs Soft Bookmakers](https://punter2pro.com/sharp-vs-soft-bookmakers)）；bet365 早开但极端价在 Pinnacle 开盘前即被打掉（Opening Price Wisdom）——不同书商开价时点差异会制造虚假「价值」。
- 移动方向本身含信息：Buchdahl steamers/drifters 研究（4,069 场英格兰职业比赛）：重 steamers（隐含胜率升 >2%）在早期价上理论收益 +6.74%，drifters 约亏 20%（p=0.00002）；即便按收盘价跟买，steamers 仍近乎不亏（-4.29% vs 盲投 -7.24%）→ 市场对信息**欠反应**，"the direction in which a win-draw-win football betting market is moving can be a useful indicator, even on its own, for result prediction"（[Sports Trading Network 转载](https://sportstradingnetwork.com/article/steamers-provide-edge-analysis-english-1x2-football-betting-market)，原文经 Wayback 抓取）。
- 亚盘 vs 1X2 的面间速度差：Pinnacle 官方文章《Why Asian Handicap markets move faster than match odds》指出小赔率位移对应更大的盘口线位移（例：水位 2.05→1.98 ≈ 线 −0.25→−0.5），亚盘对信息反应在「线维」上更快（[死链前 URL](https://www.pinnacle.com/betting-resources/en/betting-strategy/why-asian-handicap-markets-move-faster-than-match-odds/)，内容经搜索摘要确认；正文已不可直取）。
- **缺口**：未找到公开研究在 tick 级直接测「亚盘线领先/滞后 1X2 隐含 supremacy」；只能以上述面间结构差异 + steamers 证据间接推论。

## Q4 机构对让球盘中平局侧的已知做法

- **亚盘：结构性消灭，而非定价**。平局不走第三张票：整数线 push（退款）、半线分胜负、四分之一线拆注半赢半输（Pinnacle 帮助中心、TradeMate）。机构控制平局敏感度的工具是**线粒度（0.25 步进）**而非平局赔率本身。
- **欧让：平局 = 比分矩阵聚合**。Draw -h 即 P(净胜恰为 h)，从同一 λ/比分矩阵的次对角线聚合而来——与波胆、1X2 同源派生（派生管线见 Q1 第 3 层；语义见 [Oddschecker 亚盘词条](https://www.oddschecker.com/betting-terms/asian-handicap)："draw if they win by exactly one"）。三向摊水方式与 1X2 相同（overround 摊进三个价格）。
- **价差市场：直接分布定价**。supremacy 点差 = 期望净胜球 ± 点差宽度，结算看 make-up；学术建模即「枚举排列得每种 make-up 的概率分布再定宽度」（[Altmann 2015, City University London 硕士论文](https://openaccess.city.ac.uk/id/eprint/8431/1/A_statistical_approach_to_sports_betting.pdf)）。
- **未见公开证据**表明机构对欧让平局侧做独立的经验调整（如对 -1 平局单独 shave）：Buchdahl 亚盘研究显示边际「equally applied to each side」；欧让平局侧的机构级定价细节无第一手材料（搜过 "European handicap draw pricing bookmaker"、"price the draw handicap compiler" 等，见缺口清单）。

## Q5 对特征设计可借鉴的实践清单 + 推荐

1. **线生成先验**：业界软书商并不硬开纯模型价——以模型 tissue 为底、以 sharp 市场为锚对齐再挂牌。goalx 的 DC 模型输出 supremacy 时，应把市场共识（欧赔去水 / 亚盘线+水位反推）作为先验/正则锚，而非仅当评估基准。
2. **锚选择**：以 **Pinnacle（或等价 sharp 书商）收盘价**为公平值锚（1:1 EV 验证过）；开盘价可作辅助特征但必须记录快照时点——bet365 早开价 vs Pinnacle 开盘价不可比（Opening Price Wisdom 的虚假价值教训）。多书商取「平均」会掺入软书商滞后噪声，锐度排序：Pinnacle 收盘 > Pinnacle 开盘 > 软书商。
3. **收盘纪律**：评估一切信号用「信号价 / 去水收盘价」的 CLV 口径；steam 方向（开→收盘的线/水位移动方向与幅度）是已验证的欠反应特征，可做成 open→close 线位移特征。
4. **亚盘线作为 supremacy 代理**：把亚盘主线连续化（整数+半线+四分之一线，中心附近 0.1 球 ≈ 3.4 个百分点隐含概率），可得市场对 E[净胜球] 的连续估计；亚盘导出概率无 FLB、优于 1X2 导出（Hegarty & Whelan 2025），HHAD 特征优先级：`ah_closing_line`（连续 supremacy 代理）> `ah_implied_supremacy`（线+水位联合反推）> `eh_prices`（三向、高边际、娱乐面）。跨面一致性特征（亚盘隐含 supremacy − 1X2 隐含 supremacy）可捕捉面间错位。
5. **欧让平局侧（本票主题）**：机构做法 = 同一比分矩阵对角线聚合 + 三向摊水；无独立经验调整的公开证据。goalx 若用 HHAD 三向做目标，平局侧概率应从 score matrix 直接聚合，并把「恰好净胜 h」的分布质量（而非仅 E[净胜球]）纳入——亚盘线只锚住均值/中位附近，尾部质量靠模型。
6. **推荐落地顺序**：(a) 先建亚盘收盘线连续化特征 + CLV 评估框架；(b) 加 open→close 位移（steam）特征；(c) 欧让面仅作对照/套利检查特征，不作为主信号面（高边际、娱乐盘证据）。

---

## 未找到/未能直取的子项（诚实记录）

- **书商第一手的欧让平局侧定价细节**（是否有经验 shave、残差分布选择）：搜过 `European handicap draw pricing bookmaker`、`price the draw handicap compiler`、`spread betting supremacy make-up distribution`，只有语义说明与学术分布建模（Altmann），无机构一手材料。
- **亚盘线 vs 1X2 共识 supremacy 的 tick 级领先滞后公开研究**：搜过 `Asian handicap line movement lead lag informed trading` 等变体，未命中；最接近证据是 steamers/drifters（1X2）与 Pinnacle「亚盘动得更快」文章。
- **Pinnacle 两篇关键文章正文**（AH 质量分析、亚盘移动更快）：官网改版后 302 至死链，Wayback id_ 抓取 ECONNRESET，PDF 版无；关键数字（3.4%/0.1 球；2.05→1.98 ↔ −0.25→−0.5）以多个独立搜索摘要交叉确认。
- **Marttinen (2002) 编译员访谈全文**：Scribd/academia.edu 需登录，web_reader 对 PDF 触发内容过滤；「3–4 人编译组 + head compiler 拍板」细节转引二手。
- **Starlizard 公开方法论**：官网 insights/perspectives 均 404，仅官网自述 + 媒体报道（The Athletic 2025）可用。

## 来源索引

- [Football-Data 投注指南（tissue/编译）](https://football-data.co.uk/betting.php) · [价值投注原理](https://betting.football-data.co.uk/value.php) · [评级体系](https://betting.football-data.co.uk/ratings.php)
- [Buchdahl: Pinnacle 收盘线有效性（2016）](https://football-data.co.uk/blog/pinnacle_efficiency.php) · [开盘价智慧（2017）](https://football-data.co.uk/blog/opening_price_wisdom.php) · [亚盘偏差检验（2019）](https://football-data.co.uk/blog/asian_handicap_bias.php)
- [Buchdahl: How good are Pinnacle's Asian Handicap markets?（Pinnacle, 2020，死链）](https://www.pinnacle.com/betting-resources/en/betting-strategy/how-good-are-pinnacles-asian-handicap-markets/zm62p4gdr62ngx8n) · [Why Asian Handicap markets move faster than match odds（死链）](https://www.pinnacle.com/betting-resources/en/betting-strategy/why-asian-handicap-markets-move-faster-than-match-odds/)
- [Pinnacle 帮助中心：什么是亚盘](https://support.pinnacle.bet/hc/en-us/articles/45192816682769-What-is-an-Asian-Handicap-in-soccer-betting) · [Pinnacle: 世界杯最佳市场（AH 更锐）](https://www.pinnacle.com/betting-resources/en/soccer/what-are-the-best-markets-to-bet-on-at-the-world-soccer-cup)
- [Hegarty & Whelan 2025, IJF：A Tale of Two Markets](https://ideas.repec.org/a/eee/intfor/v41y2025i2c803-820.html)（[MPRA 116925](https://mpra.ub.uni-muenchen.de/116925)） · [Hegarty & Whelan 2023, UCD WP23/13](https://www.econstor.eu/bitstream/10419/296687/1/WP23_13.pdf)
- [Constantinou 2022, JSA / arXiv:2003.09384](https://arxiv.org/abs/2003.09384)
- [Marttinen 2002, Trinity 硕士论文（ResearchGate 条目）](https://www.researchgate.net/publication/228432057)（[Scribd 存档](https://www.scribd.com/doc/58307386/Creating-a-Profitable-Betting-Strategy-for-Football-by-Using-Statistical-Modelling)）
- [TradeMate: Handicap Betting Explained](https://www.tradematesports.com/en/blog/handicap-betting-explained-how-it-works-in-sports) · [Oddschecker 亚盘词条](https://www.oddschecker.com/betting-terms/asian-handicap) · [Sportmonks: 价差投注/supremacy 例](https://sportmonks.com/glossary/spread-betting-football) · [Sporting Index 术语表](https://www.sportingindex.com/help-support/spread-betting-glossary)
- [Altmann 2015, City University London：A Statistical Approach to Sports Betting](https://openaccess.city.ac.uk/id/eprint/8431/1/A_statistical_approach_to_sports_betting.pdf)
- [Buchdahl: steamers/drifters（Sports Trading Network 转载）](https://sportstradingnetwork.com/article/steamers-provide-edge-analysis-english-1x2-football-betting-market)
- [Punter2Pro: Sharp vs Soft Bookmakers](https://punter2pro.com/sharp-vs-soft-bookmakers) · [How Bookmakers Make Money](https://punter2pro.com/how-bookmakers-earn-edge-overround)
- [HackerEarth: Poisson 与赔率](https://www.hackerearth.com/blog/football-betting-odds-work-using-poisson-distribution) · [Smarkets 泊松教程](https://help.smarkets.com/hc/en-gb/articles/115001457989-How-to-calculate-Poisson-distribution-for-football-betting) · [impliedscore 比分矩阵计算器](https://impliedscore.com/poisson-football)
- [Starlizard 官网](https://starlizard.com) · [The Athletic: Tony Bloom/Starlizard 深挖（2025-12）](https://www.nytimes.com/athletic/6865054/2025/12/06/tony-bloom-brighton-betting-starlizard-court-case)
- 中文换算材料（经搜索摘要，未直取原文）：百度文库《一文搞懂亚洲让球盘与欧洲赔率的区别》、CSDN 亚盘水位问答、《足球财富：欧赔与亚盘足彩研究》。
