# 01 R1 学术文献：让球盘结果建模谱系

Type: research
Status: resolved
Blocked by: —
Label: wayfinder:research

## Question

学术文献里足球**让球盘（handicap）结果建模**的谱系全景——模型族、特征、
实证口径。要回答：

1. **直接建模让球修正后结果的模型族**有哪些：有序 logit/probit on
   supremacy（预期净胜球）、线条件三向/两向分类器、比分分布聚合的替代
   参数化、handicap line 分布建模等；各自代表文献与实证结论（RPS /
   校准 / EV 报告口径，赢没赢过市场基准）。
2. **「比分模型推导 vs 直接建模盘口结果」的学术对比结论**：什么条件下
   专用模型赢过推导面（样本量 / 线分布 / 平局处理）。
3. **让球线本身作为特征的用法**：线进特征 / 线条件化 / 线分布建模三种
   处理的文献先例。
4. **对 JC 整数线让球胜平负最相关的子支**：European handicap /
   whole-goal handicap（平局保留的三向让球盘）outcome modeling 文献，
   与亚盘（半线+push 语义）文献的分野。
5. **输出**：推荐进入设计 bake-off 的模型族清单（每族一句话理由 + 关键
   引文），供设计票（05）人裁圈定。

产物落 `.scratch/hhad-model-20261115/research/r1-academic.md`，引文带链接。
书商名可直书（2026-11-06 解禁裁定）。

## Answer

结论摘要（全文与引文链接见 `../research/r1-academic.md`）：

1. 模型族四支：比分分布聚合（Maher/DC/双泊松/Weibull-copula）、净胜球分布
   （Skellam：Karlis & Ntzoufras 2009、Koopman & Lit 2019）、有序 logit/probit
   三向（Koning 2000、Hvattum & Arntzen 2010）、盘口专用（Constantinou 2022，
   唯一 AH 建模文献）。EV 口径：纯历史数据模型无人赢市场（Koopman & Lit 2019
   下注模拟全负）；唯一有正收益证据的是赔率/线进特征或先验。
2. 推导 vs 直建：Goddard (2005) 两族相当；Koopman & Lit (2019) 信息压缩单调
   损失（比分 > 净胜球 > 符号），比分族 RPS 最优、动态 Skellam 下注最省；
   Egidi & Torelli (2021) 自述 inconclusive。直接盘口模型只在含市场特征时占优。
3. 线作特征：进特征（Hubáček 2019、Wunderlich & Memmert 2018、Egidi 2018）、
   线条件化（Rue & Salvesen 2000 lagged-odds prior；Hegarty & Whelan push 感知
   概率提取）、线分布建模（Skellam 族）；「预测挂牌线分布/线反推 supremacy」
   无同行评议文献（诚实标注空白）。
4. European handicap 无专属建模文献，折叠进 1X2 文献（FLB + 平局赔率反向偏差：
   Deschamps & Gergaud 2007）；亚盘文献以市场效率为主（AH 无 FLB、push/退款
   语义、低水位，Hegarty & Whelan 2023；不可退款整线损失更高，Hegarty-
   Whelan-Newall 2023）。
5. bake-off 建议：① DC/双泊松比分聚合（基线保留）② Skellam 净胜球族
   ③ 有序 logit/probit（线平移 cutpoint）④ 赔率/线增强（唯一 EV 正证据方向）
   ⑤ 可选 AH 专用 BN。
