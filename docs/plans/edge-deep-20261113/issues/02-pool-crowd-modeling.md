# 02 彩池/toto 人群建模文献扫荡

Type: research
Status: resolved

## Question

parimutuel / toto / 彩池人群建模文献扫荡，为池面 κ 维（选场集中，E-43 唯一
未识别维）与 LLM 人群模拟器提供文献先验：

(a) **选号/选场集中度**：toto/lotto 文献里的号码/赛项选择集中度建模——
    favourite-longshot in toto、number concentration、ticket-count
    distributions 的既有参数化形态。
(b) **人群份额模型**：representative agent vs heterogeneous bettor types、
    行为金融人群模型在 parimutuel 市场的验证方法（份额面/注数面/派彩面）。
(c) **滚存经济学**：rollover economics、dead money、滚存期人群行为变化的
    文献量级（对照 E-25 结构信号 +45% 一等奖贡献但不可用）。
(d) **复式票/系统票行为**：system tickets、double-selection 行为的建模
    先例——E-43 D1 发现双选期望中性、出口只能在同票多腿双选的跨腿相关。
(e) **中国体彩特例**：中文文献里 14 场胜负/任 9 的人群研究有无（预期稀缺，
    如实记边界）。

产出 = `research/02-pool-crowd-modeling.md` 研究卡。判读重点：任一建模形态
能否以官方注数+派彩（1,738 期在库）为监督面落地。

## Answer

研究卡：[../research/02-pool-crowd-modeling.md](../research/02-pool-crowd-modeling.md)（20+ 来源，A/B/C 三档证据分级，外部材料只作先验）。

五问要点：

- **(a) 选号/选场集中度**：toto 选场集中（κ）**无直接参数化先例**。最近邻：Simon (1999, JRU) / Henze (1997) 的 lotto 票数分布模型（号码心理来源，不可搬机制但可搬「拟合分布而非均值」的监督面形态）；ZBGS/Moffitt–Ziemba 的冷号 EV $1.50–2.25 是「集中度→正 EV」唯一量级，同时被 MacLean–Ziemba–Blazenko (1992, Mgmt Sci) 判死刑（10⁻⁸ 命中率策略不可执行）→ κ 应定位为**注数面监督模型的分布参数**（校准票族/分享结构），不是选号信号。
- **(b) 人群份额模型**：方法论双锚——Snowberg–Wolfers (2010, JPE) 的**跨池一致性检验**（representative 两类在单池观测等价、只有跨面外推才能判别；与 goalx 三面样本外检验同构，Prelec a=0.928 为最低维修估菜单）；Chiappori et al. (2019, Econometrica) 证明**聚合注数足以非参数识别个体分布**（κ 类参数识别的计量合法性）；Gandhi–Serrano-Padial (2015, REStud) 两类型（sharp+noisy）混合即内生 FLB（模拟器类型分布先验）。
- **(c) 滚存经济学**：量级充足但全在**销量面**——Cook–Clotfelter (1993, AER) 规模经济；Compiani et al. (2024 WP) own-loss 弹性 1.5–1.7 且弹性随奖池非线性=**滚存期人群构成变化**的结构证据（E-25 机制侧证）；dead money（滚存/未覆盖 20–40% 组合）只在无税无封顶 lotto 产生正 EV。文献不提供滚存单注可提取边际——本地 z=+1.36 未过门属文献预期内。
- **(d) 复式票/跨腿相关**：**学术空白**（14 场/任 9 复式建模为零）；可搬模板=exacta/trifecta 文献的 Harville 条件独立→discounted Harville（α≈0.81，Benter 香港实盘）低维修正——「单腿模型×相关乘子、官方注数监督残差」即 E-43 出口的最省自由度路径；Ziemba (2020) 综述明确记录多腿池（pick 6）FLB **反转**（超买热门）=多腿池人群行为≠单池的直接定性证据。
- **(e) 中文文献**：稀缺确认。李刚 (2018, 中国体育科技) 销量因素分析+问卷/动机类（TPB/感知价值）为全部可及面；**注数面/份额面/派彩面建模为零**——1,738 期监督面无先例可抄也无本地人群参数可借。
- **LLM 人群模拟器判读**：方法学有地基（Horton homo silicus；Argyle algorithmic fidelity 过评审；Park generative agents），但「LLM 生成票族分布+官方注数监督」**无任何先例**（最近邻 JockeyBench arXiv:2610.19589 是让 LLM 当 bettor 非模拟人群）。五道闸：persona 无本地数据源、方差坍缩（监督验收必须分布级+尾部，含任 9 注数与派彩面）、无域内先例、**信息泄漏**（须做本地 draw 高买维的欧式先验污染诊断——低成本前置实验）、双基线增量门（须同时打败 κ+乘子参数化基线与 Compiani 式结构均衡面预测，且能生成二者给不出的票族联合分布）。若参数化基线已达注数三面噪声底，按「发现优先于建设」关门不建。

一句话：κ 无文献先例但识别合法（Econometrica 背书），出路在注数面校准而非选号；跨腿相关是双空白维且有 discounted-Harville 模板可对标；LLM 模拟器可行但必须先过泄漏诊断与双基线增量门。
