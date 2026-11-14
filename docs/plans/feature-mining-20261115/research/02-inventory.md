# 02 库内数据面盘点：七族×可得性×十年样本量（2026-11-15）

票：`issues/02-inventory.md`。所有读数来自对真实库的直查（查询与路径随条目附注），
探索性读数一条未跑（本票只盘点覆盖面，不分诊）。

## 0. 数据源与口径

| 源 | 位置 | 读法 | 现值规模 | 物化水位 |
| --- | --- | --- | --- | --- |
| 运行库 | `data/goalx.db`（2.16GB） | sqlite 只读 | 258 对象 | 实时（WAL 1.1MB；本票走 `immutable=1`，计数或滞后最后 checkpoint 数小时） |
| 语料树 | `~/goalx-data/` | bronze ndjson.gz / silver parquet / duckdb 桥只读 | bronze 源T odds 族 4.88GB 压缩、sp_history 108MB | 见各行 `_meta.json` built_at：market_quote 11-14、odds_change_event 10-24、match_detail/analysis 10-07、jc_sp 10-06；bronze 侧 odds 更新至 11-11、sp 至 11-15 |
| 桥 | `~/goalx-data/duckdb/corpus.duckdb` | 11 个 view 直读 parquet | — | — |
| 采集态 | `~/goalx-data/checkpoint.db` | sqlite 只读 | srct_season_depth：1516–1920 全标 full | — |

术语对齐：源T=titan007（ADR-0010）；fdhist=football-data.co.uk→主库 `hist_matches`
（`data/ingest/fdhist.py`，FD_COMPETITIONS 11 联赛、SEASONS 1617→2627）；票②「六联赛
v1.1+N1」按「五大+N1（荷甲）六模型线联赛」理解（"v1.1"疑为笔误，未见任何文档用此名）。

## ① 市场语言族 —— 判决：**在**（事件级变盘可重建；停售时刻缺）

**fdhist 亚盘/大小球（端点面，仅开/收两点，变盘不可重建）**
- `hist_matches` 11 联赛×11 季（1617→2627 进行中）共 **38,991 场**（sqlite：
  `SELECT competition,count(*) … GROUP BY 1`，逐联赛见⑦表）。
- AH 开/收列（ah_line/ahc_line+两端价）非空 **27,661 场（71%）**；OU 开/收
  （avg_ou_over/avgc_ou_*）同 **27,661（71%）**；PSC 收盘 33,876（87%）、PSH 早期
  33,664（86%）。缺口主因：AvgC 族 1920 季起才有列（fdhist.py 文档串）。
- 粒度=每场 2 个时间点（开/收均值），**中段轨迹无**——变盘事件只能靠源T。

**源T 轨迹（事件级，变盘可重建）** — silver `odds_change_event` + `market_quote`
- AH：51,165,983 事件 / **49,229 场（universe 100%）** / 11 书商；场均 1,039 事件
  （≈94/书），赛前事件 813/场，中位跨度 10.2 天（14,702min）。
- OU：42,067,592 事件 / 49,229 场 / 11 书商；场均 855（≈78/书），赛前 538/场。
- `market_quote`（silver）每书×每盘（盘1/盘2）开/最新/收三锚：AH 1,985,403 +
  OU 2,258,822 quotes，2015-16→2026-27（`_meta.json` 2026-11-14 build）。
- 联赛×赛季×每场时间点数：**15 项 CorpusScope×12 季全覆盖**，pre_kickoff_coverage
  ≈1.0（`odds_change_event/_meta.json` coverage_by_competition，土超 66.4 万轨迹
  →英冠 113.5 万轨迹）。

**SP 变价史（竞彩官方）** — bronze/jc/sp_history → silver `jc_sp_change_event`
- 银：had 291,772 + hhad 299,427 + ttg 1,039,518 事件，**71,521 场、121 联赛，
  2016-01-01→2026-09-30**（duckdb `GROUP BY playtype`、`year(published_at)`）；
  had/hhad 场均 4.2 事件、ttg 14.5（8 个 outcome 行）。
- 原始面（raw 74,229 文件 + bronze ndjson 108MB，更新至 11-15）**含五玩法全量**：
  `oddsHistory` 键有 hadList/hhadList/ttgList/**crsList/hafuList** + singleList
  （单关旗）+ matchResultList（开奖）；每条变价带 updateDate+updateTime（秒级）
  （采样 raw/jc/sp_history/100000.json.gz）。
- 银 build 停在 2026-10-06、事件至 09-30：**增量物化落后 bronze ~6 周**。

**5 分钟桶**：无常设物化件。可派生——源T published_at 与 SP updateTime 均秒级，
任意桶宽可重建（先例：lineup 审计的赛前分钟桶、bucket-reaudit 的 late_move_h/
ah_phase_pre 特征桶，均在 reports/ 下一次性生成）。

**停售锚**：足彩 `pool_periods.sales_deadline` 5,386/5,388 期在（2006→今）；**竞彩
单场停售时刻表不存在**——`sale_statuses` 83,300 行（2026-09-13 起）只有状态枚举，
lineup 审计明言「真实停售时点表不存在（票 47 探针 `*/5` 至今零候选）」；
`track2_snapshots` 仅 24h/12h 双锚 137 场快照。

**十年可分析 n**：AH/OU 变盘事件 49,229 场（12 季全）；SP 三玩法 71,521 场
（10.75 年）；fdhist 端点漂移 27,661 场。

**物化缺口**：竞彩停售时刻采集；jc crs/hafu 银物化（同④）；jc sp 银增量追平；
5 分钟桶若定形为特征需常设件。

## ② 书商分歧族 —— 判决：**在**（766 书商×15 联赛近满覆盖；欧赔仅 9.5 季满）

- 欧赔（1x2）轨迹：**185,359,383 事件 / 44,386 场 / 766 书商**（549 家 ≥1,000 场；
  duckdb `GROUP BY market`）。书商名表 silver `bookmaker` 878 行（name_en/zh、
  first/last_seen）。
- 书商×联赛交叉（1x2，top-8 书 Bet365/Pinnacle/William Hill/Ladbrokes/Crown/
  Interwetten/1xBet/Betfair）：14 联赛全部 **98.7%–100% 场次覆盖**（含六模型线：
  英超 3,643/西甲 3,681/意甲 3,649/德甲 2,943/法甲 3,297/荷甲 2,869 场）。
- 赛季纵深：**2017-18 起满季**（4,637），2016-17 仅 34%（1,585），**2015-16 零**
  ——欧赔书商面 ≈9.5 个完整季（AH/OU 才是 12 季全，见①）。
- 分歧可计算面：gold `match_features` 已有 close1x2_cons_*（共识收盘）+ close1x2_books
  （43,695/49,239 场非空）；任意时点跨书商分歧可从 odds_change_event 逐书商序列算；
  bronze match_analysis Vs_eOdds 每场 ~775 行书商欧赔快照（2.33GB 语料在）。
- 主库 `divergences`（js_had_ml_llm 5,132 行）与 `price_deviation_ledger` 是前向
  运行面（2026-09 起），非历史研究面。

**十年可分析 n**：44,386 场×场均 192 书商（1x2）；近十年窗口 2017-18→2026-27。

**物化缺口**：每场×每书商「收盘对齐件」（last pre-kickoff per book，需扫 295M 事件）
未物化——分歧指标的第一计算成本在此；`_unknown` 竞赛 637 场待归因；书商存活期
（书商进出场年代结构）未成表。

## ③ 赔率序列特征族 —— 判决：**在**（第一代派生件已在 gold）

玩法×联赛×时间粒度矩阵（序列作模型特征视角）：

| 面 | 玩法 | 粒度 | 覆盖 | 十年 n |
| --- | --- | --- | --- | --- |
| 源T 轨迹 | 1x2 | 事件级（秒）×766 书 | 15 联赛，1718 起满 | 44,386 场，场均 4,176 事件 |
| 源T 轨迹 | AH | 事件级×11 书 | 15 联赛，1516 起 | 49,229 场，场均 1,039 |
| 源T 轨迹 | OU | 事件级×11 书 | 15 联赛，1516 起 | 49,229 场，场均 855 |
| JC SP | had/hhad/ttg | 事件级（秒） | 121 联赛（**含 corpus 15 项外的日职/美职/巴甲竞彩面**） | 71,521 场，2016 起 |
| JC SP | crs/hafu | 事件级 | 同上 | 原始面在，银未物化 |
| JC 前向 | 五玩法 | 日 4 拍+live | 661 fixtures（2026-09-13 起） | 前向积累中 |
| fdhist | 1x2/OU/AH | 开+收两点 | 11 联赛 | 27,661–38,991 场 |

- 已有派生件：gold `match_features` **49,239 行×~80 列**——q1h/q24h 报价、ah/ou
  open-close drift、close_dispersion、anchor drift、n_early/pre/inplay 分段事件数、
  close1x2 共识（duckdb DESCRIBE + 覆盖计数；ah_line_drift 非空 49,225）。
  即序列特征第一代已物化，且 t19-decade-full 回测（33,883 样本）已消费过。

**物化缺口**：高频（5min/分钟）桶特征未物化；1x2 逐书商特征（分歧/领先滞后结构）
未物化；JC SP match_id ↔ 源T sid 的历史身份对齐件（主库 source_match_links 仅前向）
未建——跨源时序拼接的最大缺口。

## ④ 玩法分型族 —— 判决：**半在**（had/hhad/ttg 十年在；crs/hafu 在原始未物化）

- JC 单场十年（SP 银面）：had **69,269 场** / hhad **71,521** / ttg **71,521**
  （2016-01→2026-09）。**无整年断供**；体量换挡而非中断：2016-18 年均 11.6K 场
  →2019 7.4K→2020-23 3.7–5.1K→2024-26 4.2–5.0K（竞彩单场目录收缩期）。
- hhad 让球线 13 档（−7…+6）；ttg outcome 0–7（8 档）；had/hhad 行内含三向 odds。
- crs（比分）/hafu（半全场）：**原始面全量在**（raw sp_history crsList/hafuList，
  同 71.5K 场全集），银 `jc_sp_change_event` 只物化了三玩法——**本族最大物化缺口**。
- 前向快照（odds_snapshots，2026-09-13 起 661 fixtures）：crs 35,659 行/647 场、
  hafu 12,141/646、ttg 10,376/648、had 18,864/620、hhad 4,862/647（hhad 仅让球局）。
- 足彩池玩法：ttt14 自 2017（1,628 期）、htft6 自 2006（3,629 期）、goals4 自 2026
  （131 期）、pick9 无期次行——goals4（四场进球）池深仅一季。
- fdhist 侧 had/OU/AH 十年开收面在（27.7K/33.9K 场），但非 JC 口径，可作特征不可作
  分型分母。

**十年可分析 n**：had 69.3K / hhad 71.5K / ttg 71.5K /（crs+hafu 原始 71.5K 待物化）。

**物化缺口**：crs/hafu 银物化；SP 银增量到当前（停 10-06 build）；goals4 池深浅注记
入分母设计。

## ⑤ 球员画像族 —— 判决：**半在**（阵容+进球助攻事件在；统计/身价/打法不在库）

- 阵容：bronze `match_detail` payload.lineup（home/away starters+bench，每球员
  **pid/num/name/captain**），48,561 场；XI 行合计 523,425 + 替补 561,787。
  全 XI（双方 11 人）**19,044 场（39.2%）**，U 形覆盖：2015-19 68–82% /
  **2019-24 ≈0%（源侧存档无名单，死区非采集缺）** / 2024-25 23% / 2025-27 100%
  （lineup-edge-01 审计 + silver match_detail 计数复算）。**银只存计数列**，
  pid 级名单仅存 bronze payload——108K 行所指即此族数据（审计口径 19,044 全 XI 场）。
- 球员级统计：**无**——`match_stats` 42 键全队级（含 xG 运动战/定位球/非点球/XGOT
  拆分），无任何 per-player 行。
- 身价：**无**——TM 采集只到教练（tm_club_seasons 俱乐部注册表、tm_coach_tenures），
  无球员价值表。
- 打法/位置：**无**（match_detail 阵容无位置字段；formation 有队形无个人角色）。
- 对位：半可拼——阵容+events 字符串（进球/助攻/换人含球员名，如「9' 埃利奥特
  (助攻:C.布拉德利)」）可解析个人参与，但无每场个人统计底座。

**十年可分析 n**：全 XI 可用窗=2016-19+2024-27 两段 ≈19,044 场（38,088 队 XI）；
球员统计/身价 n=0（库内）。

**物化缺口**：lineup pid 级银物化；球员统计/身价/打法须外部源（免费候选→票 03）；
events 球员名解析件未建。

## ⑥ 战意族 —— 判决：**在**（现成派生件 2023+；十年原料全在、重算即得）

- 现成派生件：主库 `prematch_standings`——rank_total_pre / pts_home/away/total_pre /
  played_pre / **matchday_index（1–53）** / tie_flag，**10 联赛×2023-24→2026-27，
  22,182 行（≈11,091 场×主客两行）**。无比甲/挪超/欧冠/欧罗巴。
- 十年重算原料：corpus `fixture_universe` 49,239 场全含比分+日期+联赛+赛季→积分榜/
  轮次/保级语境可纯重算；bronze `match_analysis`（48,561 场）另带 homeScoreStr/
  guestScoreStr（当轮积分榜行「[排名,队id,队名,积分,…]」）、h_data 每场 tooltip 排名、
  h2h 交锋、future_fixtures（下轮对手+间隔天数）；silver match_analysis 有
  standings/h2h/future 计数列与 next_home/away_gap_days。
- 杯赛语境：fixture_universe.stage 仅 league/main/qualifier 三档粗粒度——欧冠/欧联
  淘汰轮次语义需另建映射（战意族若要含杯赛为最大口径缺口）。
- 赛季边界规则件已有先例：corpus_gate 的比甲 playoff/苏超 split `scope_excluded`
  月份表可直接复用。

**十年可分析 n**：49,239 场可推积分/轮次语境（14 联赛×12 季）。

**物化缺口**：十年 prematch_standings 重算物化（从 fixture_universe 或 bronze
match_analysis）；杯赛 stage 细粒度轮次映射；比甲/挪超/两杯补进 standings 面。

## ⑦ 联赛分层族 —— 判决：**在**（强）

fdhist 11 联赛（hist_matches，1617→2627 各 11 季、2627 进行中）：

| 联赛 | 码 | 场次 | 赛季 | 每季量级 |
| --- | --- | --- | --- | --- |
| 英冠 | E1 | 5,688 | 11 | 552 |
| 西甲 | SP1 | 3,909 | 11 | 380 |
| 意甲 | I1 | 3,900 | 11 | 380 |
| 英超 | E0 | 3,890 | 11 | 380 |
| 法甲 | F1 | 3,558 | 11 | 306–380 |
| 土超 | T1 | 3,484 | 11 | 306–420 |
| 葡超 | P1 | 3,150 | 11 | 306 |
| 德甲 | D1 | 3,132 | 11 | 306 |
| 荷甲 | N1 | 3,085 | 11 | 232–306 |
| 比甲 | B1 | 2,895 | 11 | 240–312 |
| 苏超 | SC0 | 2,300 | 11 | 179–228 |

（合计 38,991。11 联赛全部自 1617 季起在库，无缺季。）

corpus 14 联赛（fixture_universe，1516→2627 各 12 季，49,239 场）：英冠 5,964 /
西甲 4,130 / 意甲 4,121 / 英超 4,090 / 法甲 3,755 / 土超 3,622 / 欧罗巴 3,609 /
葡超 3,337 / 德甲 3,294 / 荷甲 3,247 / 比甲 2,757 / 挪超 2,608 / 欧冠 2,435 /
苏超 2,270。JC SP 面 121 联赛十年（竞彩全目录，含日乙 3,067/美职 3,008/巴甲 2,202
等 corpus 外联赛）。

**物化缺口**：corpus 独有 3 项（欧冠/欧罗巴/挪超）无 fdhist 收盘对账基准
（FD_COMPETITIONS 扩列「待人追认」，fdhist.py 注）；JC 2019-2023 体量收缩期入分层
分母时须标注（防把目录收缩误读为信号衰减）。

## 附：物化缺口汇总（供 04 分诊排产）

1. **jc crs/hafu 银物化**（④①，原始全量在，纯物化活）——本票最大单件。
2. **1x2 每书商收盘对齐件**（②，扫 295M 事件一次）。
3. **十年 prematch_standings 重算**（⑥，fixture_universe 自足）。
4. **lineup pid 级银物化 + events 球员名解析**（⑤，bronze 自足）。
5. **JC SP ↔ 源T sid 历史身份对齐**（③，跨源拼接前置）。
6. **5 分钟桶/高频序列特征常设件**（①③，按需）。
7. **竞彩停售时刻采集**（①，前向小件；足彩 deadline 已在）。
8. **jc sp 银增量追平**（①④，build 停 10-06）。
9. 库外项（→票 03）：球员统计/身价/打法；TM 球员页。
