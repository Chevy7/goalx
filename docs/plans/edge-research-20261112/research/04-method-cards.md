# 04 研究卡：四外部方法核验（先验输入，不作 GoalX edge 证据）

外部结论一律只作先验，不作为 GoalX 存在 edge 的证据。核验日 2026-11-12。

## 卡 1：Wheatcroft 2020 COD（已核验，全文读过）

- 出处：Wheatcroft, "Profiting from overreaction in soccer betting odds"（COD 为文内
  统计量，非标题），JQAS 16(3):193–209, [doi:10.1515/jqas-2019-0009](https://doi.org/10.1515/jqas-2019-0009)；
  [LSE 摘要](https://researchonline.lse.ac.uk/id/eprint/115490)。
- 机制：COD = 球队相对「赔率隐含期望」的历史表现（当季全部已赛场次，≥6 场才纳入）；
  football-data.co.uk，20 个欧洲联赛 2005/06–2017/18 共 136,011 场。低 COD（低于赔率
  预期的近期低迷队）获更宽松赔率，押最低 3 个十分位（主）/2 个（客）全样本累积盈利；
  归因 hot-hand 式高估状态延续，12 年未见衰减。
- 收益价格条件：方法论 §7 明写用「所有 bookmaker 中的最高赔率」（跨公司择优）。
- 可迁移面：COD 式「表现 − 赔率预期」状态特征可进 DC 模型；「市场过度外推近期状态」
  是 A 线预期差假设的先验方向。
- 不可迁移面：盈利依赖跨公司最高价，JC 单一运营方固定赔率无择优，收益条件不可迁移；
  样本为 2005–2018 欧洲多书市场，抽水与盘口机制不同。
- 风险注记：特征有效 ≠ 单一运营方价格下可盈利；先验只支持把 COD 类特征放进预期差族。

## 卡 2：Unabated Line 参考线方法论（已核验，原文读过）

- 出处：[What Is The Unabated Line?](https://unabated.com/post/what-is-the-unabated-line)
  （配套 [market makers](https://unabated.com/post/who-sets-the-sports-betting-line-market-makers)、
  [工具页](https://unabated.com/tools/core/unabated-line)）。
- 机制：非简单平均——按运动项目精选做市商（点名 Circa、Bookmaker、Pinnacle 等），
  按「哪家最快最准到达收盘价」加权，去水（vig-free）合成参考线，充当公允价/收盘线
  代理；价格优于该线即当前时点大概率 +EV。权重与去水算法保密。
- 可迁移面：「按到达收盘价速度×准确度给价格来源定权重」可迁移到 GoalX 国际价锚
  （B 线先验：多来源国际价做来源可靠性加权，而非等权平均）。
- 不可迁移面：美国书商名单不可迁移；JC 单一运营方无多书做市结构，只能用于
  「JC vs 国际多书」外部锚层面，不能用于 JC 盘内定公允价。
- 风险注记：Unabated 线本身黑箱（权重保密）；来源权重需 GoalX 用自有回放数据估计，
  先验只给方法论形状。

## 卡 3：Buchdahl wisdom-of-crowd 入场 EV vs 收盘 EV（已核验，原文读过）

- 出处：[What is the true expected profit for the Wisdom of the Crowd betting system?](https://football-data.co.uk/blog/wisdom_of_crowd_betting_system_closing_odds.php)
  （方法全文 [PDF](https://football-data.co.uk/The_Wisdom_of_the_Crowd_updated.pdf)）。
- 机制：剥掉 Pinnacle 抽水得「真实概率」，他书赔率高于该公允价即 +EV 入场。26,960 注
  （2012/13 起，≥2% EV）：实际收益率 4.90%（均赔 3.83）vs 入场时 Pinnacle 价期望 4.13%
  vs 收盘价重估期望 2.88%——约 1/3 的 +EV 注到收盘清零。解释：系统注中 48.8% 存在涉
  Pinnacle 套利（3%/5% EV 门槛下 60.3%/73%），套利流扭曲收盘锚；实际 vs 入场期望
  p=0.47，实际 vs 收盘期望 p=0.05。
- 可迁移面：参考价格本身也要检验——入场锚与收盘锚可系统性分歧；GoalX 回放 EV 必须
  声明锚时点与锚种类，并对锚做敏感性检查（呼应回放 CLV=准绳的既有裁定）。
- 不可迁移面：Pinnacle 多书结构不可迁移（JC 单一运营方）；套利扭曲机制 JC 内不存在；
  具体 4.9%/2.9% 数字不可比。
- 风险注记：其「入场锚更可信」结论是样本特有，只作「锚需检验」先验。

## 卡 4：Clair–Letscher 彩池最优策略 + 任九/14 场官方支付结构（已核验）

- 出处：Clair & Letscher, "Optimal Strategies for Sports Betting Pools", Operations
  Research 55(6):1163–1177, doi 10.1287/opre.1070.0448；Aldous（Berkeley Stat 157）
  托管 [clair.pdf](https://www.stat.berkeley.edu/~aldous/157/Papers/clair.pdf)。
- 机制：参赛者份额与真实胜率脱钩（高估热门）；目标应是分池期望回报而非期望得分，
  大池多押冷门提高独中概率，期望回报可比得分最大化高数量级；对手用 Markov 过程建模。
- 官方规则（任九：[国家体彩中心](https://www.lottery.gov.cn/bzzx/yxgz/20191119/10046776.html) /
  [陕西体彩](https://www.sxtc.com.cn/wfgz/content/240520256309489751.html)）：返奖 65% =
  当期奖金 64% + 调节基金 1%；仅一级，一等奖 = 当期奖金额 100% 及奖池和调节基金转入
  部分；奖池 = 上期未中出 + 超封顶部分；单注封顶 500 万。14 场（[新浪规则](https://sports.sina.com.cn/l/rule/sfc)
  等多来源一致）：两级，一等奖 = 当期 70% + 奖池/调节基金转入，二等奖 = 30%。
- 可迁移面：C 线估值用分池期望回报框架，支付函数逐项 = 64% 当期 + 滚存奖池 + 调节
  基金转入 − 500 万截断（任九单级 / 14 场两级分开建模），绝非固定 0.65。
- 不可迁移面：样本为美国 NFL/NCAA 池，参与者行为与池规模差异大，份额模型须用中国彩池数据自估。
- 风险注记：14 场两级 70%/30% 已由官方规则文本双源原文引用核到（新浪规则页 +
  [搜狐 2008 规则原文](https://sports.sohu.com/20080714/n258138128.shtml)：一等奖 =
  当期 70% + 奖池/调节基金转入，二等奖 = 30%，均按注均分）；官方站规则页
  JS 空渲染未能直核。调节基金比例按玩法/年代有出入（任九 1% vs 胜负彩引文 2%），
  C 线建模以当期官方原文定版。
