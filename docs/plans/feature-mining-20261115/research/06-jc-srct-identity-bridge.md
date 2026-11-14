# 06 JC SP↔源T sid 历史身份对齐件：对齐率账+失败模式档（2026-11-15）

票：`issues/06-jc-srct-identity-bridge.md`。读数来自 worktree
`feature-mining/06-identity-bridge` 对真实库的物化（corpus.duckdb 只读 +
bronze jc/sp_history 72,119 场 latest-per-matchId；物化件=研究库三表
（迁移链 v7——票 05 v2/票 07 v3/票 08 v4-v6 先占后顺延），模块
`data/jc_srct_identity.py`）。本票只建面不建假设。

## 键设计（先例 source_match_links 两步法+变体组 → 四步法适配历史面）

JC 侧无 kickoff（银面 137/71,521）——时间信号=五玩法变价末日（北京日）。
① name_day（tier1）主客全名+同日精确（联赛门定向→全域唯一兜底）；
② name_window（tier2）同键 [last, last+7] 唯一（窗口方向安全：真树
tier1 链上 last>开球日零例；位移>2 天的改期场存在故 +7）；③ derive
（tier3）联赛+窗口+**单侧全名精确唯一锚**推另一侧，变体侧双**当季**
词典门；④ variant 回放（tier4）JC teamId 锚定变体组（229 对真变体入
`jc_srct_name_variants`，如 巴黎圣日尔曼→巴黎圣日耳曼、赫塔费→赫塔菲、
埃尔沃斯堡→埃弗斯堡）再走①②键。收获快照在回放前冻结=序无关单轮。

## 对齐率账（按季覆盖率 + tier1 占比；验收面）

- 总面 72,119 JC 场：in-scope 32,648 / scope 外 39,471（日职/美职/巴甲
  等——源T 语料本无，结构外）/ 无变价日 0。
- **对齐率 91.71%（29,943/32,648）；tier1 占比 0.3248**；tiers:
  9,724 / 11,137 / 7,189 / 1,893；ambiguous 0。
- 按季（rate / tier1_share）：2015-16 0.935/0.317 → 2020-21 0.902/0.246
  （低谷=疫情空场+竞彩目录收缩）→ 2025-26 0.930/0.301。十年无断档，
  逐季 0.90–0.94 稳定。
- **剔除瑞超（源T 零行结构缺口）后 97.87%（29,943/30,595）**。
- 比分审计（report-only）：ok 29,838 / mismatch 88（0.29%）/ 缺 17。
  mismatch 簇=JC sectionsNo999 未结算占位（2026-10-17 全日 0:0 簇）+
  判负改比分（维罗纳 vs 罗马 2020 场上 0:0 判 3:0）——不能作门，键是门。
- 确定性：同输入两次全量重建 32,878 行（三表）逐字节一致（钉 built_at）；
  输入指纹不变重跑=noop 零写入。sids_multi_claimed=1（JC 改期重售，合法双挂）。

## 失败模式档（挂因队列 2,705 行，不硬凑）

| 挂因 | n | 语义 | 去向 |
| --- | --- | --- | --- |
| league_absent | 2,053 | 瑞超：词表内、源T 语料零行 | 结构缺口，语料扩域自然消 |
| league_day_empty | 314 | 联赛在、窗内零场（源T 比赛日洞；杯赛改道/浅覆盖） | 语料侧补采 |
| name_unresolved | 338 | 窗内有候选但无确定性键命中（双侧变体或词典门拦） | meta 留窗内候选，人工别名线（ADR-0013 供给） |
| ambiguous | 0 | 多候选 | —（真树全量零歧义：universe (pair,day) 全局唯一） |

已知残余风险（词典门不可见，比分审计是透镜）：JC 真场语料缺席且锚队
窗内恰有另一场时 derive 可错链（伯恩利型；真树暴露信号=double-claim/
比分 mismatch，当前账面 1+88）。derive 门当季口径（vs 联赛级全季）多放
行 1,767 场——跨季名复用是改名收获合法场景，联赛级过度拦（实测 86.2%
vs 91.7%，mismatch 率不变）。

## 性能坑（入档）

bronze ndjson.gz 是逐行 gzip member（74,028 member——append_bronze 每批
起 member）；`read_bronze` 的 `gzip.decompress` 全缓冲多 member 路径
py3.13 下近平方慢（真树 >6 分钟 vs 流式 3.1 秒）。本模块走
`iter_bronze_lines` 流式；后续任何全量读 bronze 的件沿用流式口。

## ④族消费口径

`jc_srct_identity.status='linked'` 行即 JC↔源T 拼接键（tier 列自选
信任度）；score_check='mismatch' 行慎用；变体词典件
`jc_srct_name_variants` 可作 ADR-0013 受控别名的语料侧供给源。
