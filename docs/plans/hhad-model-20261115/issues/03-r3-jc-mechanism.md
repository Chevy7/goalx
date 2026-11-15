# 03 R3 JC 机制考据：体彩让球线设定、分布与结算语义

Type: research
Status: resolved
Blocked by: —
Label: wayfinder:research

## Question

**JC 让球胜平负机制考据**（本地实证为主 + 外部规则考据）：

1. **体彩让球线谁定、何时定、何时可变**：公开规则文件 / 官方规则页考据
   （整数线规则、与亚盘/欧让的对应关系）；外部不可得时诚实标注「外部
   未取得，以本地实证为准」。
2. **本地线分布实证**：bronze `jc_sp_history`（70,226 行，2019-03 起逐条
   变价）里 hhad 的——线值分布（±1/±2/…占比）、线与亚盘线/市场 supremacy
   的对齐（线=round(亚盘)?）、线值分布 vs 实际净胜球分布、hhad 开售覆盖
   （多少场开 hhad、单关开关）。
3. **结算语义本地核对**：整数线三向无 push（与亚盘半线的本质差异）；
   `ScoreMatrix.hhad(goal_line)` 现实现口径核对（cid8 线正=主让先例）。
4. **hhad 变价行为**：线变 vs 价变的频率、调价节奏 vs had 面。
5. **输出**：资格面定义建议（哪些场/线进分母）、线作为特征的构造建议、
   机制风险清单。

**库纪律**：repo 根 `data/goalx.db` / `data/goalx-research.db` **只读**
（duckdb `read_only=True` / sqlite `mode=ro`），零写入零迁移。
产物落 `.scratch/hhad-model-20261115/research/r3-jc-mechanism.md`。

## Answer

笔记：[../research/r3-jc-mechanism.md](../research/r3-jc-mechanism.md)（全部结论附可复现 SQL；库纪律只读执行）。

1. 外部：让球数由中体彩中心确定、与竞猜赛程一同公布（开售前），规则无销售中变更机制，规则文本「让球数量确定后将维持不变」（lottery.gov.cn 直接原文；sporttery 页乱码，经搜索摘要佐证）。
2. 本地（silver 71,521 场 / bronze 72,125 sid，2016-01 起——勘误票内「70,226 行、2019-03 起」）：hhad 100% 覆盖 JC 场，had 缺 3.1%（|线|≥3 全无 had）；线 100% 整数、无 0 线，-1 占 64.7%、+1 占 29.4%；单关 HHAD 仅 0.7%、HAD 8.5%。
3. 结算：69,614 场官方 HHAD 结果×CRS 比分，`margin+goalLine>0→H/=0→D/<0→A` 零违例；整数线三向无 push；JC goalLine 负=主让，与 `ScoreMatrix.hhad(goal_line)` 同号直喂（cid8 亚盘正=主让，需翻号）。
4. 变价：线变频率=0（十年 71,521 场全轨迹单线）；299,427 事件全纯价变；每场中位 4 事件（had 同为 4，had 略活跃），76% 事件在末日内，末笔距开球中位 277 分钟、零开赛后事件。
5. 对齐：147 场桥接样本 `median(jc_line+cid8_close)=0`，round 命中 64.6%，|gap|≥1 占 12%；-1 线组 cid8 中位 +0.75（亚盘平手/浅盘也被强制 ±1）；E[margin] 系统低于 |线|（-1→+0.58），模态净胜球压进 D 格（24.8%）。
6. 输出：资格面（整数线 guard+三价>1、单关按 ≥2 串计、kickoff 缺失 87.6% 的 PIT 口径显式化、885 无结算实时场不入标签面）、特征（jc_hhad_line 原号直用、新增 JC-亚盘 gap 特征候选、三向必须整线推导）、风险 10 条（零线变面、实时场无 matchResultList、双符号约定、数据在 corpus 树非两 sqlite 库等）见笔记 Q5。
