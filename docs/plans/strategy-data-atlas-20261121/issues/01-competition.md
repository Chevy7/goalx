# 各数据源实际覆盖哪些赛事和赛季

Type: research
Label: wayfinder:research
Status: resolved
Assignee: competition
Parent: [策略模型如何查清可用数据与样本边界](../map.md)
Blocked by:

## Question

如何用当前实际持有的赛程、开球时间和赛季分区核对配置范围，区分不同源的赛事代码、缺席赛事、不完整赛季与跨源交集？给出可按赛事和赛季查的表格，含竞彩长尾。

## Answer

按实际原生键统计了各赛事及赛季。瑞超在源 T 为零；29,579 个竞彩银层 ID 能按同一官方 ID 接到源 T。跨源未配对及首尾残季分别保留。

[赛事、赛季与跨源样本](../competitions.md) · `research/atlas-competition` @ `5d011f91`。
