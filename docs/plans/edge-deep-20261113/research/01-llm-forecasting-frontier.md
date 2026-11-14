# 研究卡 01：LLM×预测/决策前沿扫荡（2024–2026）

Status: done（2026-11-13）
对应票：[../issues/01-llm-forecasting-frontier.md](../issues/01-llm-forecasting-frontier.md)
证据分级标注：**[过审+样本外]** = 过同行评审且评测量在训练截止之后（或动态无污染）；
**[预印本]** = arXiv/OpenReview 未过审或审中；**[厂商/业界]** = 公司博客、行业基准（方法可核但利益相关）。
纪律重申：以下全部只作先验，不作证据。

---

## A. LLM 作概率预测器 vs 高效市场（票问 a）

### 卡 A1：Halawi et al.《Approaching Human-Level Forecasting with LMs》

- **出处**：[arXiv:2402.18563](https://arxiv.org/abs/2402.18563)；NeurIPS 2024 正会
  [论文 PDF](https://proceedings.neurips.cc/paper_files/paper/2024/file/5a5acfd0876c940d81619c1dc60e7748-Paper-Conference.pdf)。**[过审+样本外]**（测试问题在模型知识截止后发布）
- **机制**：检索增强（新闻/论坛检索）→ 生成概率预测 → 多样本聚合，部分设置加微调；在
  Metaculus 等竞技预测平台问题上与人类竞争性预测者的**人群聚合**对比。
- **读数**：系统平均「接近人群聚合、部分设置超过之」（abstract 原话 "nears the crowd
  aggregate … and in some settings surpasses it"）。这是目前**过审文献里最强的相对声称**，
  但对照物是**人群聚合（crowd aggregate）而非市场价格**，且超线仅出现在部分设置。
- **适用边界**：开放式事件问题（政治/经济/科技），非体育；收益来自检索时效 + 聚合，
  不是模型参数知识。
- **对 goalx 可迁移性**：为候选②（LLM 判断器 vs 市场）给出天花板先验——LLM 系统对
  「人类人群聚合」的天花板是 ≈ 至部分 >，对「市场价格」尚无过审 > 声称。goalx 的基线
  （竞彩收盘价）比 Metaculus 人群更硬，预期读数应下修到 ≈ 或 <。
- **死法预警**：把「部分设置超过人群聚合」口耳相传成「LLM 赢了市场」——对照物换了。

### 卡 A2：ForecastBench（Karger/Bastani/Tetlock 等）

- **出处**：[arXiv:2409.19839](https://arxiv.org/abs/2409.19839)；ICLR 2025
  ([OpenReview](https://openreview.net/forum?id=lfPkGWXLLf))；[排行榜](https://www.forecastbench.org/docs)。**[过审+样本外]**（动态生成、答案未存在，天然无污染）
- **机制**：从时序数据自动生成 1,000 道实时更新的事件预测题（二选/多选/数值），对人机同题打分。
- **读数**：初始评测中**专家人类（superforecaster 级）仍胜过最强 LM；顶级 LM 胜过普通人群均值**。
  即：LLM 位于「人群均值之上、专家之下」。
- **适用边界**：题目为通用事件，不含体育盘口；排行榜持续更新（方法学修订见
  [updated methodology](https://www.forecastbench.org/assets/pdfs/forecastbench_updated_methodology.pdf)）。
- **对 goalx 可迁移性**：给候选②一个诚实的中位先验：LLM 判断器 ≈ 好人群、< 专家。
  若市场价 ≈ 专家级聚合，则 LLM 对竞彩收盘价的中位读数是负 edge。
- **死法预警**：引用一次性快照名次而不看动态榜——榜会随模型换代翻动。

### 卡 A3：Wisdom of the Silicon Crowd（Schoenegger 等）

- **出处**：[Science Advances](https://www.science.org/doi/10.1126/sciadv.adp1528)（2024，
  过审）；[arXiv:2402.19379](https://arxiv.org/abs/2402.19379)；[PMC 全文](https://pmc.ncbi.nlm.nih.gov/articles/PMC11800985)。**[过审+样本外]**
- **机制**：12 个 LLM 各自预测同一批真实预测问题，**简单聚合**成「硅基人群」，与人类
  预测锦标赛人群对比。
- **读数**：LLM 人群胜过无信息基准，与人类人群**统计不可区分（equivalence 检验）**。
- **适用边界**：聚合的是概率预测（Brier 类指标）；不涉及交易/赔率。
- **对 goalx 可迁移性**：这是 (c) 问的锚——「多模型简单平均」是当前唯一过审的多 LLM
  预测聚合增益来源，增益量级=追平人类人群，而非超过。
- **死法预警**：把「不可区分」读成「LLM 人群可替代市场」——市场价含资金/做市结构，
  人群均值不含。

### 卡 A4：「超人类 AI 预测」反驳帖 + 评测泄漏方法学

- **出处**：[Contra papers claiming superhuman AI forecasting（LessWrong/AF, 2024）](https://www.lesswrong.com/posts/uGkRcHqatmPkvpGLq/contra-papers-claiming-superhuman-ai-forecasting)
  （作者 FutureSearch，业界帖、利益声明在案）；配套方法学
  [Hindcast: Replaying Prediction Markets to Evaluate LLM Forecasters（arXiv:2607.14051）](https://arxiv.org/abs/2607.14051)
  **[预印本]**；[Consistency Checks for Language Model Forecasters（Paleka et al., OpenReview）](https://openreview.net/pdf?id=r5IXBlTCGc) **[预印本]**。
- **机制**：反驳帖指出「超人类」读数的两个泄漏通道——检索语料里已有事后报道（预测变查表）、
  新模型训练数据已覆盖事件。Hindcast 把 LLM 关进冻结的 t₀ 前语料（Reddit 快照）里对
  Polymarket 已解盘市场做回放，双打分：对真实结果 + 对市场 t₀ 价。
- **读数**：堵漏后检索仍有帮助，但**只在语料确有事前讨论时**；语料只有猜测时检索反而有害。
  Consistency Checks 记录了 LLM forecaster 输出逻辑不自洽的概率判断（如两党各 60% 胜）。
- **对 goalx 可迁移性**：直接给候选②的协议骨架上三道锁——①判断记录必须冻结在信息集内
  （goalx 已有的前瞻冻结设计与此一致）；②对照基线用「同信息集下的市场价」（Hindcast 的
  双打分设计可照抄）；③输出端强制一致性约束（互斥结局归一），不做裸 prompt。
- **死法预警**：候选②最大的死法不是 LLM 不准，而是**评测泄漏把查表当成先见**——
  尤其体育赛果是全网覆盖最高密度的事件类型。

### 卡 A5：Beyond Accuracy: Can LLM Forecasters Profit on Prediction Markets?

- **出处**：[OpenReview TSA5kRUKZv](https://openreview.net/pdf?id=TSA5kRUKZv)。**[预印本/审中]**
- **机制**：在真实预测市场（Metaculus 类问题 + 市场价格）上评估 LLM forecaster 的准确率
  与交易利润；回归检出** favourite-longshot bias（β₂=−6.30, p<10⁻⁹）**。
- **读数**：最强单一 LLM forecaster 准确率与市场**统计不可区分**，但利润显著高于市场基线——
  利润来自赔付结构中的系统性错价（冷门高估/热门低估），不来自更优的概率估计。
- **对 goalx 可迁移性**：**全场最关键的一张卡**。它把「准确率 ≈ 市场」与「利润 > 市场」
  解耦：edge 可以住在赔付结构×人群行为里，而非胜率模型里。goalx 两个月「模型≈市场」
  七面阴性与此完全同构——剩余 edge 更可能在彩池赔付结构（返奖率 65%、滚存、封顶、
  人群选场集中）而不在赛果概率。候选②的评价指标因此必须分开记：校准损失 vs 纸面利润，
  且利润面单独归因到结构错价。
- **死法预警**：预印本、平台是预测市场不是彩池，FLB 方向在彩池里对应人群偏好方向，
  不能照搬符号；只作「利润≠准确率」的结构先验。

---

## B. LLM 模拟人群 / 生成式 agent 群（票问 b）

### 卡 B1：Generative Agent Simulations of 1,000 People（Park 等）

- **出处**：[arXiv:2411.10109](https://huggingface.co/papers/2411.10109)（Stanford HAI/Notre
  Dame）；[Stanford HAI 政策简报](https://hai.stanford.edu/policy/simulating-human-behavior-with-ai-agents)；
  [Harvard BKC 评述](https://cyber.harvard.edu/story/2025-02/generative-agent-simulations-1000-people)。**[预印本，但获 best-paper 类表彰、复现面公开]**
- **机制**：以 2 小时深访为条件的 1,052 个真实个体 agent（非人口学 persona），在 GSS、
  大五、经济博弈上与本人复测对比。
- **读数**：深访条件 agent 复制 GSS 回答显著好于人口学 persona 基线，相关 r≈0.85，
  接近人类自身重测信度（~0.8）。
- **适用边界**：复制的是**问卷应答**；后续批判（Hullman 2026 "Validating LLM simulations
  as behavioral evidence" 等，见评述链）指出问卷复制 ≠ 信念结构/行为保真。
- **对 goalx 可迁移性**：参数化先验——「人口学 persona」是最弱条件，「访谈级个体条件」
  才达近信度。goalx 模拟任9/14场彩民时，靠几维人群画像 prompt 出来的 agent 群，
  按此卡读数基本注定落在弱条件档（崩塌风险见 B3）。
- **死法预警**：没有深访数据，个体级保真是买不到的；能争的只有分布级保真。

### 卡 B2：真实总量数据监督校准 LLM 人群——最近的先例群

- **出处**：
  - Matching-LLM（[arXiv:2411.01582](https://arxiv.org/abs/2411.01582)）**[预印本]**：
    LLM 合成应答 × **历史真实人类行为数据**加权融合，做 WVS/ANES 重建与选举预测。
  - SocioVerse（[arXiv:2504.10157](https://arxiv.org/abs/2504.10157)）**[预印本]**：
    1,000 万真实用户池 + 四重对齐组件，~20 万 agent 美国大选模拟，对民调/投票意向贴合；
    其按 census/民调边际 **raking** 对齐的做法由 [ALYAS（EMNLP 2026 demo）](https://aclanthology.org/2026.emnlp-demos.30.pdf) 转述。
  - OASIS（[arXiv:2411.11581](https://arxiv.org/abs/2411.11581)，[GitHub](https://github.com/camel-ai/oasis)）**[预印本]**：百万级社媒 agent，复现信息级联/极化等已知现象；
    AgentSociety（[arXiv:2502.08691](https://arxiv.org/html/2502.08691v1)，期刊版
    [Computational Social Networks 2026](https://www.sciopen.com/article/10.26599/IF.2026.9710004)）**[过审]**：~3 万 agent 城市社会模拟。
- **机制**：监督面全部是**低维总量/边际量**（历史选举结果、census 边际、平台级联统计），
  校准手段是加权/raking/对齐组件，不是端到端拟合。
- **读数**：Matching-LLM 12 项留出题中 11 项胜 LLM-only，但**并未稳定胜过 History-only
  基线**（2024 美国大选 310 vs 实际 312 选举人票）；SocioVerse 主打「贴合」而非「超越民调」。
- **对 goalx 可迁移性**：「真实总量数据监督校准 LLM 人群」**有近邻先例、无同构先例**——
  选举/民调域已把 raking+历史锚定的范式跑通；**博彩/彩池域（LLM 彩民群对官方注数校准）
  未检索到任何先例**。goalx 若做，方法学谱系应是 Matching-LLM 式「LLM 结构 × 官方注数
  边际锚定」，而非裸 agent 群。
- **死法预警**：Matching-LLM 的核心教训——**加了 LLM 也未必打得过纯历史基线**。goalx
  的对照组必须含「纯注数历史基线」，否则增益归因是自欺。

### 卡 B3：Distribution-First Population Simulation——崩塌/校准/记忆三诊断

- **出处**：[arXiv:2607.18310](https://arxiv.org/abs/2607.18310)。**[预印本，单作者，物理/社会计算类]**
- **机制**：对 2,414 个真实 WVS（土耳其，non-WEIRD）应答者的独立 LLM agent 群做三诊断：
  崩塌（分布收敛到众数）、校准（verbalized sampling 控离散度）、记忆（placebo 对照记忆检验）。
- **读数**：独立 agent 群**复现不了总体分布**——集中度 0.36→0.69、熵 1.46→0.77、TVD 0.44；
  verbalized sampling 修欠发散但结构性过冲（SD 比 ~1.26–1.37）；**子群/个体级声称被记忆
  污染**；问卷保真不迁移到行为（订票任务 80% 默认最便宜选项）。
- **对 goalx 可迁移性**：这是人群模拟器候选方向的**直接技术风险清单**：①独立 agent 采样
  天然崩塌——任9/14场「选场集中」恰是分布形状问题，崩塌的模拟器会把集中度直接模拟错；
  ②控离散度的现成工具（verbalized sampling）存在但需按官方注数边际重校；③「分布级贴
  合」与「个体票结构保真」是两回事——**复式票的联合结构住在文献明说最不可靠的那一层**。
- **死法预警**：三重死法——崩塌（集中度系统性错）、过冲（修崩塌又修过头）、记忆
  （模型背过历史开 奖/销量规律被当成模拟保真）。验证面必须含 placebo 与留出期。

### 卡 B4：合成受访者有效性的批判面（社会调查方法学界）

- **出处**：Bail《Can Generative AI improve social science?》
  ([PNAS 2024](https://www.pnas.org/doi/10.1073/pnas.2314021121))**[过审]**；
  [Pew「Silicon Samples」方法学（2026）](https://www.pewresearch.org/data-labs/2026/09/30/methodology-silicon-samples)（业界方法学）；
  [Validating LLM-Generated Synthetic Survey Samples（arXiv:2611.00256）](https://arxiv.org/html/2611.00256v1)
  与 [Partial pooling beats synthetic respondents（arXiv:2611.14526）](https://arxiv.org/html/2611.14526v1) **[预印本]**；
  AAPOR 2026 会议论文（[议程页](https://aapor.confex.com/aapor/2026/meetingapp.cgi/Paper/5035)，业界/审中）。
- **读数**：Bail 的限定结论——硅基样本短期**不能替代**人类样本，可用于问卷预试与插补；
  Pew/AAPOR/预印本链一致显示合成受访者即使加人口学条件也难贴合人类基准；partial pooling
  一文主张对人群分段估计，分层贝叶斯估计量优于合成受访者。
- **对 goalx 可迁移性**：给人群模拟器方向定调——**分布级可用性有限、分段级存疑、个体级
  不可用**是方法学界当前中位意见。goalx 已有「低维人群模型被三面检验拒绝」的在库事实，
  LLM 模拟器的增量论点必须写成「LLM 提供低维模型给不出的联合结构，且该结构过三面检验
  + 留出期」——这恰好是文献最悲观的一层（B1/B3 的行为保真缺口）。
- **死法预警**：把「LLM 比低维参数模型更灵活」当成「更保真」——灵活度和保真是两个
  证词，后者在文献里全是红灯。

---

## C. multi-LLM 聚合 / 辩论 / 自我校准（票问 c）

### 卡 C1：Should we be going MAD?（辩论的负面读数）

- **出处**：Smit 等（InstaDeep）[arXiv:2311.17371](https://arxiv.org/abs/2311.17371)，
  PMLR v235（AISTATS 2024）[PDF](https://raw.githubusercontent.com/mlresearch/v235/main/assets/smit24a/smit24a.pdf)。**[过审]**（注意：该文为 AI Scientist 生成的论文，本身也是话题）
- **读数**：多 agent 辩论（MAD）在多数设置**不优于便宜得多的 self-consistency 投票**；
  裁判 agent 有位置偏置；>2 辩论者无增益；已发表的 MAD 增益部分来自推理算力放大而非
  辩论机制。后续 [Debate or Vote（NeurIPS 2025）](https://neurips.cc/virtual/2025/poster/116557)
  **[过审]** 与 2025 年复访工作结论同向。
- **对 goalx 可迁移性**：候选②若想用「多 LLM 辩论」提升判断器，先验是**别指望**——
  预算优先给「多样本/多模型简单聚合」（A3 已过审的增益）而不是辩论编排。
- **死法预警**：辩论管线工程量大、算力贵，增益证据薄——典型的「建设先于读数」陷阱。

### 卡 C2：聚合增益的正读数（哪些过审有效）

- **出处**：见 A3（Silicon Crowd，简单平均，[Science Advances](https://www.science.org/doi/10.1126/sciadv.adp1528)）；
  sample-based 校准（[Calibrating LLMs with Sample-Based Methods, AAAI 2025](https://ojs.aaai.org/index.php/AAAI/article/view/34120/36275)）**[过审，通用 QA 域]**；
  BoN×self-consistency 组合（[Majority of the Bests, NeurIPS 2025](https://neurips.cc/virtual/2025/poster/117285)）**[过审，推理域]**；
  竞赛式多 agent 预测（[Can Competition Enhance the Proficiency of Agents, arXiv:2504.10210](https://www.alphaxiv.org/abs/2504.10210)）**[预印本]**。
- **读数**：过审且稳的增益=①跨模型/跨样本**平均或投票**（量级：追平人类人群）；②
  基于采样的置信度校准（选择性预测有效）。预测任务专用的「竞赛/进化」编排只有预印本级
  支持。
- **对 goalx 可迁移性**：候选②的工程形态先验：多模型 × 多样本 → 各自 verbalized 概率 →
  聚合（中位/均值）→ 采样校准做选择性输出。全部用已过审组件，编排层不发明新机制。
- **死法预警**：聚合增益的天花板是「≈ 好人群」（A2/A3），聚合救不了对市场的负 edge。

---

## D. LLM 直接预测体育赛果（票问 d，2024–26）

### 卡 D1：KellyBench——前沿模型对 EPL 收盘线全军覆没

- **出处**：General Reasoning（Grady 等）[arXiv:2604.27865](https://arxiv.org/abs/2604.27865)、
  [发布页](https://www.gr.inc/releases/introducing-kellybench)。**[厂商基准，奖励确定性可核]**
- **机制**：agent 在 2023–24 英超整个赛季逐轮对真实收盘价（Bet365 等，overround≈5.3%）
  下注（胜平负 + 大小球），奖励=对数财富变化（Kelly 式），沙箱无外网、无 LLM 裁判；
  5 前沿模型 × 5 种子。
- **读数**：**无一模型跑赢市场，平均全亏**：GPT-5.4 −7.9% ROI 最好，Kimi K2.5 −89.6%；
  25 个种子里 3 个正收益；根因=模型 log loss **劣于市场隐含概率** + 风险管理失败（讲
  Kelly 不执行 Kelly、不处理升班马、不复训、平局/冷门校准差）；人类量化 +5.1%，老
  Dixon-Coles（−15.4%）反胜 5 模型中的 3 个。
- **适用边界**：单赛季回测、知识污染风险（模型可能记得赛果）、仅单体 harness；厂商
  基准但有轨迹审计。
- **对 goalx 可迁移性**：直接复刻了 goalx 自己的「模型≈市场」结论并加重——**前沿 LLM
  对收盘线在交易口径下是明确负 edge**，且死法清单（执行脱节、非平稳处理缺失、冷门
  校准）与 goalx 逆向选择读数（吃陈价 −51%）同构。候选②若以「LLM 直接产概率」为
  路线，体育域先验是强负面。
- **死法预警**：单季样本薄、厂商自证——但方向上与 (a) 的学术读数一致，无需等复现
  就应下修预期；另外注意它测的是**固定赔率**不是彩池。

### 卡 D2：体育 LLM 基准群（污染感知的评测面）

- **出处**：WorldCupArena（[arXiv:2607.18084](https://arxiv.org/html/2607.18084v1)）；
  LLM-SoccerArena（[arXiv:2607.24573](https://arxiv.org/html/2607.24573v1)）；Exact-Score
  重排 harness（[ResearchGate 2025-26](https://www.researchgate.net/publication/411716056)；
  EPL 2025-26 前 150 场 Top-1 比分 10%、Top-3 26.7%）。**[均预印本]**
- **读数**：结果三分类准确 ~55–70%（WorldCupArena 基线 69.7%），精确比分 Top-1 ~10%
  量级；无一篇给出「校准概率输出优于赔率隐含」的声称；评测社区的主要创新在防污染
  （动态题/因子设计/审计 harness）。
- **对 goalx 可迁移性**：**「点预测」读数多、「校准概率」读数少**是 2024–26 体育 LLM
  文献的结构性缺口（票问 d 的直接答案）；goalx 若做候选②并强制全概率输出 + 校准
  评分（Brier/log loss vs 收盘隐含），本身就是对这缺口的小幅增量。
- **死法预警**：三分类准确率与「赢面」不可比（基准不平衡 + 无 vig 口径），跨文献
  汇总时严禁把 accuracy 当 probability skill。

### 卡 D3：业界噪声档

- **出处**：如 [sports-ai.dev「75–85% 准确率」类宣称](https://www.sports-ai.dev/blog/ai-sports-prediction-accuracy-2025)、
  [OutKick 人 vs ChatGPT 周赛系列](https://www.foxnews.com/outkick-sports/human-vs-chatgpt-nfl-week-10-betting-picks-ice-cold-human-seeks-rebound-ai-gains-ground)。**[厂商/媒体，全部不采信为证据]**
- **判读**：营销口径、无样本外协议、无赔率基准；仅登记为「业界叙事存在」的 anthropology，
  不进任何决策先验。
- **死法预警**：这类材料是搜索结果里的高噪声层，引用即污染。

---

## 总判读（四问各一句）

- **(a)** 无任何「LLM beat 市场聚合」的过审+样本外声称；过审天花板=「≈ 人类人群聚合、
  部分设置超过之」（Halawi）与「< 专家」（ForecastBench）；唯一「利润>市场」读数
  （预印本）把利润归因于赔付结构错价而非概率优越——**准确率与利润必须解耦记账**。
- **(b)** 方法谱系成熟于选举/民调域（深访个体 agent → 边际 raking → 历史锚定融合），
  「真实总量数据监督校准 LLM 人群」有近邻先例（Matching-LLM/SocioVerse）但**无博彩/
  彩池域先例**；同时崩塌/过冲/记忆/问卷≠行为四大风险已有系统诊断（Distribution-First、
  Hullman 批判、Pew/AAPOR）。
- **(c)** 过审增益只有「多样本/多模型简单聚合 + 采样校准」，量级=追平好人群；辩论编排
  对预测任务的增益未获过审支持（MAD ≤ 投票）。
- **(d)** 体育域 2024–26 读数集中为「**≈市场（准确率口径）且 <市场（对收盘线交易口径）**」；
  校准概率输出的读数是文献缺口；前沿模型输给市场隐含概率 + 输给自己讲过的 Kelly 纪律。

对两候选方向的净先验：
- **候选①（LLM 人群模拟器）**：域内无先例=新颖性真实，但方法学风险清单完整且严酷；
  设计必须「分布级锚定官方注数边际 + 联合结构过三面检验 + placebo/留出期防记忆」，
  对照组必含纯注数历史基线；文献先验认为个体级/复式票结构保真是最脆弱部分，恰是
  该方向的全部卖点所在——高风险高新颖，值得做但按可证伪最小实验做。
- **候选②（LLM 判断器 vs 市场）**：对市场（尤其收盘价）的准确率先验为 ≈ 至 <；
  协议价值在冻结纪律与一致性约束（Hindcast/Consistency Checks 是模板）；若追求正
  读数，评价面应预设「利润与校准分开记账」，让结构错价面（彩池赔付 × 人群行为）
  而非赛果概率面承载任何可能的 edge——与 goalx 两个月七面阴性的自我读数闭环。
