# 01 LLM×预测/决策前沿扫荡

Type: research
Status: resolved

## Question

2024–2026 LLM×预测/决策前沿文献扫荡，为两个候选方向（LLM 人群模拟器 / LLM
判断器 vs 市场）提供先验判读：

(a) **LLM 作概率预测器**：LLM forecaster（前沿模型级、开放式聚合、
    superforecasting 复演）对高效市场（体育收盘线、预测市场、选举）的相对
    表现——有无任何「beat 市场聚合」的过审声称？作用条件是什么？
(b) **LLM 模拟人群/生成式 agent 群**：simulated crowds、synthetic survey、
    generative agents 方法学现状——参数化/监督面/验证面的既有范式；
    「用真实总量数据监督校准 LLM 人群」有无先例。
(c) **LLM 聚合方法**：multi-LLM 聚合、辩论、自我校准在预测任务上的增益读数。
(d) **体育特例**：LLM 直接预测赛果/赔率的 2024–26 论文与竞赛读数，结论集中
    在「≈市场」还是「>市场」？有无区分「点预测」与「校准概率输出」的读数。

产出 = `research/01-llm-forecasting-frontier.md` 研究卡（每卡：出处/机制/
适用边界/对 goalx 两候选方向的可迁移性判读 + 死法预警）。

## Answer

研究卡：[../research/01-llm-forecasting-frontier.md](../research/01-llm-forecasting-frontier.md)（14 卡，全部链接可溯、分「过审+样本外 / 预印本 / 厂商」三档标注）。要点：

- **(a)** 无任何「LLM beat 市场聚合」的过审+样本外声称。过审天花板：Halawi et al.
  (NeurIPS 2024)「≈ 人类人群聚合、部分设置超过之」（对照物是人群不是价格）；
  ForecastBench (ICLR 2025)：顶级 LM 胜人群均值、仍输 superforecaster。唯一
  「利润 > 市场」读数是预印本（OpenReview "Beyond Accuracy"），机制=赔付结构
  错价（favourite-longshot bias），非概率优越——**准确率与利润必须解耦记账**。
- **(b)** 选举/民调域谱系成熟：深访个体 agent（Park 1,000 人，r≈0.85 近重测信度）
  → census/民调边际 raking（SocioVerse 千万用户池）→ 历史行为数据锚定融合
  （Matching-LLM，胜 LLM-only 11/12 但**未稳定胜纯历史基线**）。「真实总量数据
  监督校准 LLM 人群」有近邻先例，**博彩/彩池域无先例**。风险清单完整：独立
  agent 崩塌（集中度 0.36→0.69）、verbalized sampling 修欠发散但过冲、记忆
  污染子群级声称、问卷保真≠行为保真（Distribution-First + Hullman/Pew/AAPOR
  批判链）。
- **(c)** 过审增益仅「多样本/多模型简单聚合（Silicon Crowd, Science Advances：
  与人类人群不可区分）+ 采样校准」；辩论（MAD）在过审读数里 ≤ 便宜投票
  （Smit et al., AISTATS 2024；Debate or Vote, NeurIPS 2025 同向）。
- **(d)** 体育域 2024–26 集中读数=「准确率 ≈ 市场、对收盘线交易口径 < 市场」：
  KellyBench（EPL 全季、收盘价、确定性奖励）前沿模型平均全亏（最好 −7.9%
  ROI），根因是 log loss 劣于市场隐含概率；校准概率输出读数是文献结构性
  缺口（三分类 accuracy 多、概率校准少）。
- **净判读**：候选①（人群模拟器）域内无先例=新颖性真实，但卖点（复式票联合
  结构）恰是文献最不可靠层——须按「注数边际锚定 + 三面检验 + placebo/留出期
  + 纯历史基线对照」的最小可证伪实验做。候选②（判断器 vs 市场）对收盘价
  先验为 ≈ 至 <，协议价值在冻结纪律与一致性约束（Hindcast 双打分、Consistency
  Checks 是模板）；正 edge 若存在更可能住在赔付结构×人群行为面（与七面阴性
  自我读数闭环）。
