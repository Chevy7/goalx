# 01 学术源对标

Type: research
Status: resolved

## Question

学术文献中「体育赛果预测与投注研究」的**验证方法**最佳实践——含 López de Prado 回测方法论族（PBO/CSCV、deflated Sharpe、回测过拟合理论）与计量经济学多重检验族（White RC / Hansen SPA / Romano-Wolf stepdown）——清单化后逐项对照 GoalX 现行验证栈，产出三栏对照表+差集清单（每条附出处）：

1. **业界有我们没有**的仪器/协议（真缺口）；
2. **我们有而业界常规没有**的更严处——逐条判读是否有过严致假阴性的风险；
3. 同形但门/措辞不同处。

对照对象（现行栈）：预注册+冻结、PIT/as-of 准入、三段切分（搜索/验证/确认各碰一次）、BH/Holm/RW stepdown、安慰剂/同接受率/反事实对照、同源恒等式内检、CLV 锚（Pinnacle 主+共识副）+σ 实测功效推导（E-29/E-30）、MDE80「无法识别」分立、停止规则（E-34）、append-only 试验账与总账、重开纪律五类（L-30）。

## 上下文指针

- 底稿：`docs/plans/edge-ledger.md` §0/§3/§4（方法栈全貌）、`docs/plans/lessons/`（L-01…L-30 教训库）
- 方法论判决族：总账 §2 家族 E（E-06/E-28…E-38）
- 库内已有学术调研（勿重复调研，作交叉底稿）：`docs/plans/goalx-quant/research/03-prediction-modeling.md`、`14-edge-and-expected-returns.md`
- 产物落：`.scratch/method-audit-20261114/research/01-academic.md`

## Answer

学术源对标收官（24 新核实源，报告=`research/01-academic.md`，结构=三栏对照表 20 行/真缺口/过严清单/同形异门/源列表）：

1. **无 P0 级缺口**——与 E-38 对内审计结论互证；计量多重检验族库内处功效最优端（RW stepdown 生产化+合成校准 300 次假阳 18.7%→0.7%）。
2. **真缺口 3 项全低优先**：G1 PBO/CSCV（试验账无逐期时序，票 33 人裁已了结、重开条件在账）；G2 DSR 完整形（同 G1 根因，⑥' 报告层已覆盖主机能）；G3 RC/SPA 自助 omnibus（零存活策略=无对象面，仪器位空置）。
3. **更严 9 项**，假阴性风险真实未吸收的仅 2 项：单次确认窗抽样噪声（与 G1 耦合）、BH 轮级大分母（E-48 m=41 名义 0.057→adj 0.92 已显形）——均为 Harvey/de Prado 前沿同向严格，缓解通道在账（验证窗前置过滤、L-30③）。
4. **冲突 2 处只标注不翻案**：CSCV 数据复用哲学 vs 三窗各碰一次（§4.2(9) 票 33 裁定）；底稿 03「Shin 默认」vs §5-18 人裁简单归一主锚（E-45 触发条款兑现=裁定被验证）。
5. 底稿 03/14 结论全部现行有效，一处引文钉正：OPAP 研究=Kalaitzakis 2021, *Journal of Prediction Markets*；Whelan CLV 反例与 §4.1#8 待验项（σ_CLV）边界互证。
