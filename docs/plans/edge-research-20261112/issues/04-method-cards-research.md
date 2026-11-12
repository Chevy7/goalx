Status: resolved
Type: research
Blocked by: —

## Question

评审引用的四个外部方法/文献核验并落成研究卡（出处 / 机制 / 适用边界），
作为 A/B/C 三线预注册的先验输入：

1. Wheatcroft 2020 COD（Combined Odds Distribution，JQAS，
   doi:10.1515/jqas-2019-0009）——注意其收益用了跨公司最高价等条件，
   不可直接迁移竞彩。
2. Unabated line 方法论——按市场评估做市来源信息质量 + 到达最终价格速度
   构造参考线（B 线先验）。
3. Buchdahl wisdom-of-crowd（football-data.co.uk）——入场估计 EV 与收盘
   重估 EV 有明显差异 = 参考价格本身也需检验。
4. Aldous（Berkeley）sports pools 讲义 + 任九/14 场官方规则（sxtc 文件：
   当期奖金 / 调节基金 / 转入奖池——支付函数非固定 0.65）。

产出：四张研究卡落 `.scratch/edge-research-20261112/research/04-method-cards.md`
（后续随预注册票转正进总账 §5 灵感池格式），每卡标「可迁移面 / 不可迁移面 /
对 JC+彩池的适用边界」。外部结论一律不作为 GoalX 存在 edge 的证据，只作先验。

## Answer

四来源全部核验为真，研究卡见
[../research/04-method-cards.md](../research/04-method-cards.md)（每卡含出处/机制/迁移面/风险）：

- 卡 1 Wheatcroft 2020：真实存在，标题实为 "Profiting from overreaction in soccer
  betting odds"（COD 是文内统计量）；盈利检验用「所有 bookmaker 中最高赔率」——跨公司
  择优价，JC 单一运营方下收益条件不可迁移；可迁移的是 COD 式「表现 − 赔率预期」状态
  特征与过度外推先验（A 线输入）。
- 卡 2 Unabated Line：真实；参考线 = 按运动分项精选做市商（Circa/Bookmaker/Pinnacle
  等）按「最快最准到达收盘价」加权 + 去水合成，权重保密；可迁移的是来源可靠性加权
  构造国际价锚的思想（B 线先验），不可迁移其美国书商名单与 JC 盘内用法。
- 卡 3 Buchdahl wisdom-of-crowd：真实；26,960 注实测实际 4.90% vs 入场价期望 4.13%
  vs 收盘价重估 2.88%（约 1/3 的 +EV 注到收盘清零，套利流扭曲收盘锚）——教训是
  「参考价格本身也需检验、声明锚时点」，直接呼应回放 CLV 口径的锚敏感性要求。
- 卡 4 Clair–Letscher 2007（Aldous 157 页托管）+ 任九/14 场官方规则：真实；分池期望
  回报 ≠ 期望得分，支付函数逐项 = 当期奖金 64% + 滚存奖池 + 调节基金转入 − 500 万
  截断（任九单级 100%；14 场 70%/30%，后者待官方原文再复核）——C 线估值不得简化
  为固定 0.65。
