# method-audit-20261114 试验账（EM trial-ledger 最小件模式）

一行一试验：entry_id 幂等、追加不覆写。字段=entry_id / ts / ticket /
hypothesis / change / metric / value / verdict / prereg。

| entry_id | ts | ticket | hypothesis | change | metric | value | verdict | prereg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ma08-gbm-tuning-e19 | 2026-11-14 | 08 | GBM 超参经窗内验证 ES+9 格小网格调参后，融合 α 存活仍不活（E-19 关门更硬） | gbm_tuning=grid（prereg 冻结 9 格；默认路径不变） | GBM 调参臂 α 存活率（α≥0.05，十年）；p50；DC 同车差 | 0.2656；p50=0.0；Δ+12.86pp vs DC 0.1370 | 命中冻结判决词方向二「α≥0.05 存活过门」⇒ 不自动重开家族 C，按三窗纪律另开验证票走 L-30③ 读数 | research/08-gbm-tuning/prereg.md@cbd4b66 |
| ma12-alpha-validation | 2026-11-14 | 12 | 调参 GBM α 存活抬升（票 08 Δ12.86pp 触发 L-30③）在两臂共同周面回放中为真技能增益候选 vs 选择噪声/分区伪影 | 修订 1（人裁 A）：引擎 fusion weekly_log 持久化+两臂确定性重跑（golden v2 四腿全过：38,119/38,316 预测行逐位一致+存活率复现 0.1370/0.2656@1e-9）+共同面 3,898 周两款判据回放 | 现代窗（≥2019-03-01）Δ；置换 p（seed 20261114，10,000 次）；老窗 Δ（描述性） | +15.30pp（GBM 30.92% vs DC 15.62%）；p<0.0001（0/10,000，add-one ≤1/10001）；老窗 +4.12pp | 命中冻结判决词方向 A「调参增益为真技能增益候选」⇒ supported candidate+开第三窗前向确认票（票 13）；E-19 家族 C 维持 L-30 不自动重开 | research/12-alpha-validation/prereg.md@efd7379+修订 1@0e57225 |
