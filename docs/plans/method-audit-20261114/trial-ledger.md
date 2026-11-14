# method-audit-20261114 试验账（EM trial-ledger 最小件模式）

一行一试验：entry_id 幂等、追加不覆写。字段=entry_id / ts / ticket /
hypothesis / change / metric / value / verdict / prereg。

| entry_id | ts | ticket | hypothesis | change | metric | value | verdict | prereg |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| ma08-gbm-tuning-e19 | 2026-11-14 | 08 | GBM 超参经窗内验证 ES+9 格小网格调参后，融合 α 存活仍不活（E-19 关门更硬） | gbm_tuning=grid（prereg 冻结 9 格；默认路径不变） | GBM 调参臂 α 存活率（α≥0.05，十年）；p50；DC 同车差 | 0.2656；p50=0.0；Δ+12.86pp vs DC 0.1370 | 命中冻结判决词方向二「α≥0.05 存活过门」⇒ 不自动重开家族 C，按三窗纪律另开验证票走 L-30③ 读数 | research/08-gbm-tuning/prereg.md@cbd4b66 |
