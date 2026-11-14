# 07 十年积分/轮次/赛程重算物化件（基建：解锁③族）

Type: task
Status: resolved（合 main b596368；correctness 1E+4W+5I 批修随车：挪超重键/final 护栏/边界旗标/幻影 rank 清零）

## Question

从 fixture_universe 49,239 场重算十年「积分榜快照（PIT）/轮次/赛程密集度（过去 N 日场次/休赛间歇）/未来赛程（重要程度=赛事阶段+争冠保级利害；难度=对手强度）」物化件，逐场 as-of 快照（决策时点可知）。含杯赛轮次语义处理。产出=③战意族全特征面。验收=PIT 断言（快照只用该场开球前结果）+与 prematch_standings 2023+ 段交叉对账+幂等。
