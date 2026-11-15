# R4 本地数据普查：hhad 相关未取面与特征可回补性

- 票：`.scratch/hhad-model-20261115/issues/04-r4-local-data-census.md`
- 日期：2026-11-15；调研人：ZCode（wayfinder R4）
- 库纪律：主库 `data/goalx.db` 与研究库 `data/goalx-research.db` 全程只读
  （sqlite `file:...?mode=ro` / duckdb `read_only=True`），零写入。
- 方法：真查库（行数/覆盖全部现算）+ 读 ingest 源码对照端点注册表 + 外部源
  WebFetch（学术中性词检索）。逐节增量落盘。

---

## 1. fdhist 让球侧未取面

**现状口径**（`data/ingest/fdhist.py` parse_csv + 主库 `hist_matches` 真查）：
38,991 行 / 11 联赛（E0,D1,SP1,I1,F1,N1,E1,P1,T1,B1,SC0）/ 1617–2627 季。
**已物化的让球侧面**（票 73 v20）：亚盘多书均值开/收——`ah_line`/`avg_ah_home|away`
（开盘 AHh+AvgAHH/AHA）与 `ahc_line`/`avgc_ah_home|away`（收盘 AHCh+AvgCAHH/CAHA），
主队视角线 + 两端水位。覆盖：**1920 季起 100%**（逐季 3,532–3,798 行全非空，
唯 2526 季 PSC 族回填滞后 1,750/3,761——`psc_mature` 成熟度门已知语义）；大小球
均值开/收（`avg_ou_*`/`avgc_ou_*`）同覆盖。即：**「大小球亚盘可取未取」的旧账已被
票 73 部分收口（多书均值面已取），现余未取面在单书维度与老季列族**：

| 未取面 | 列名（源 CSV 实测） | 回补深度 | PIT 性 |
|---|---|---|---|
| 单书亚盘开/收（含 sharp 锚） | `PAHH/PAHA`（Pinnacle 开）、`PCAHH/PCAHA`（**Pinnacle 亚盘收盘**）、`B365AHH(B365CAHH)`、`MaxAHH(MaxCAHH)`、`BFEAHH(BFECAHH)`（Betfair 交易所） | 1920 起 7 季 ×11 联赛 ≈ 27.7k 场；2425 实测 E0 380/380、B1 312/312、SC0 228/228 全非空 | 开/收盘时点定义（与已取 fd_ah_* 同款两端点语义），PIT 安全 |
| 1617–1819 老季亚盘（BetBrain 族） | `BbAHh`/`BbMxAHH`/`BbAvAHH`/`BbMxAHA`/`BbAvAHA` | 3 季 ≈ 11,292 行（现库 ah_* 覆盖=0，全未取）；1617 E0 实测 380/380 非空 | BetBrain 盘前单快照（无开/收区分），PIT 安全、语义=快照价 |
| 大小球单书开/收 | `P>2.5/P<2.5`、`PC>2.5/PC<2.5`（Pinnacle）、Max/B365/BFE 族 | 同 1920 起（`PC>2.5` 2425 E0 377/380） | 同上两端点 |
| 欧让（三向 EH 结果盘） | **无此列族**——notes.txt 全文与 2425 表头核对均无 EH 列 | 不可回补（fdhist 面内不存在） | — |

**结构限制**（fdhist.py 头注，票 46 已记）：美职/巴甲/墨超/日职不在 fd.co.uk 标准
季目录（404）——JC 混编联赛的 fd 侧基准缺口是源结构限制，本面内不可回补。

**hhad 建模读数**：`PCAHH/PCAHA + AHCh` = 免费可得的 sharp 亚盘收盘
线+水位（R2 推荐的 supremacy 代理首选），采集成本=改 parse_csv 列清单重跑
（幂等 upsert，源站免费 CSV），属**最高性价比未取面**。

## 2. 源T（srct）端点：让球/净胜球字段未物化面

端点注册表（`SPEC_ENDPOINTS`，票 59 规格表机器面）× raw 实存 × silver 现状
（corpus 树 + corpus.duckdb 只读真查）：

| 端点（raw 场次） | 让球/净胜球相关内容 | 银层现状 | 未物化面 |
|---|---|---|---|
| `asian_odds`（49,709） | 亚盘多庄页：初/即时/终三组线+水位 ×17 书 ×盘1/盘2 | `market_quote(market=ah)` 1,985,403 行全物化（open/latest/close line+waters、latest_phase、open_at） | 无实质缺口；多盘行（盘2）已含 |
| `over_down`（49,709） | 大小球多庄页（同构） | `market_quote(ou)` 2,258,822 行 | 无实质缺口 |
| `odds_1x2d`（54,375） | 欧赔 1x2 轨迹（逐变价） | `odds_change_event(market=1x2)` 185,359,383 行 / 44,386 场（2016-08→2026-11） | kelly_* 列已物化但 gold 未消费（特征面缺口非物化缺口） |
| `asian_handicap`（changeDetail，retired） | 单书亚盘逐笔轨迹 | `odds_change_event(market=ah)` **51,165,983 行 / 49,229 场（2015-12→2026-11）**——历史采集存量已物化；票 59 撤采后当期轨迹由当期班快照自建 | 2015-12 起全程在档；raw 树无该目录（撤采），silver 面为存量+对账口径 |
| `match_analysis`（49,239） | **亚盘比较/欧赔比较表**（逐书初/即/终）、积分表、h2h、未来赛程 | silver `match_analysis` 只物化**形状**（行数：odds_compare_asian/eu 等 13 列 int16）；48,561 行 | **语义内容全部 bronze-only 未物化**——亚盘比较表的逐书三组值（与 market_quote 互补的页面级汇总）与 standings/h2h 原文都在 bronze 页里躺着 |
| `match_detail`（49,239） | xG/阵容/事件/场地/裁判/阵型/教练 | silver 物化 venue/weather/referee/formation/coach/xg + 行数（events/starters/bench/tech_rows） | **referee 列全 NULL（2016-2026 全季 0 非空）——parser 未取，源页有无待核**；阵容/事件/技术统计明细只计数，内容 bronze-only |
| `match_stats`（49,239，票 66 retired） | 47 键技术统计（含 xG） | `xg_observation` silver 2015-16→2026-27 全季物化（48,239 行） | 其余 46 键（细粒度技统）bronze-only |
| `day_page`（3,970） | 完场清单 | `fixture_universe` | — |
| `shift_entry`（1,074） | 当期班在售发现（BaSID） | srct_shift_matches 建档（checkpoint.db） | — |
| `bfdata`（14）/`league_season`（24） | 联赛赛季页（**含竞彩编号直连键**） | JC↔源T 身份桥输入（jc_shift 票 05） | 编号键面未铺到全量（桥未落，见 §3） |
| `coach_page`/`coach_career`（117/115） | 教练页/履历 | `srct_coach_tenures` 仅 652 行 | 教练主源是 TM（10,950 履历），源T 面小 |
| `team_detail`（59） | 俱乐部页 | srct_club_seasons | — |
| `match_detail_prematch`（62） | **赛前 −30/−60/−90min detail 快照**（E-15 前向真值） | 刚起步（当期班，票 14 相位） | 仅 62 场——前向积累，历史不可回补 |

**supremacy 专项读数**：源T 没有任何端点提供显式 supremacy/期望净胜球字段——
supremacy 只能**派生**：亚盘线+水位联合反推（market_quote ah 收盘组 +
odds_change_event ah 轨迹，2015-12 起全程可算）或 1x2 共识反推。
**这够用**：R2 推荐的两条派生路径的输入都已在档且 99% 覆盖。

## 3. JC sp_history hhad 深度盘点

silver `jc_sp_change_event`（bronze jc/sp_history，raw 74,266 场文件）真查：

- **规模**：总 1,630,717 行；**hhad 299,427 行 / 71,521 场**（had 291,772/69,269；
  ttg 1,039,518/71,521）。
- **线+价完整度**：odds h/d/a 三价 299,427/299,427 **零空值**；`goal_line` 一场
  一线**从不移动**（>1 线的场=0）——JC 让球线发布后冻结，只有 SP 变。线分布：
  -1 占 46,294 场（64.7%）、+1 占 21,007（29.4%）、-2 占 2,911、+2 占 812、
  |线|≥3 合计约 497 场。raw 另含 `hafuList/crsList`（留档未消费）与
  `singleList` 单关旗（未消费——单关+过关同面裁定下它是面资格标记，建议顺手取）。
- **时序深度**：published_at 2016-01→2026-09 逐月连续，**断供窗 = 2020-02 与
  2020-04 整月零行**（COVID 停摆+回填洞），2020-03 仅 95 笔/28 场；2020-05 起恢复。
- **变价密度**：每场 SP 笔数中位 4（p10=1、p90=8、max=44）；单笔场 8,492
  （11.9%）；首→末变价跨度 p50=1.4 天、p90=2.6 天——JC 官方 SP 是稀疏重定价，
  非连续轨迹（与源T 书商轨迹完全不同密度量级）。
- **与 kickoff 对齐**：silver kickoff 冗余列仅 **137/71,521**（0.2%）非空（jc_shift
  台账注入的当期窗）；历史场 kickoff 空 → **末笔≤kickoff 的收盘 SP 切片在银面
  还切不出来**，堵点是身份桥：`jc_srct_identity` DDL 已进 migrations(63) 但
  **两库均未物化该表**（研究库无、主库无）。台账侧 jc_shift_matches 501 场全带
  kickoff 但仅 2026-09-25 起当期。
- **对齐读数（137 场有 kickoff 子集）**：末笔距开球 min=3min / p10=14min /
  **中位=277min（≈4.6h）** / p90=657min / max=3,945min（2.7 天）——末笔全部
  ≤kickoff（PIT 安全无前视），但 JC 停售早于开球（凌晨场停售提前 3-12h 已知），
  「收盘 SP」实为**停售价**，离场性滞后可达小时级到天级——hhad 特征切片必须
  显式带「距停售时长」而不是假装 kickoff 价。

## 4. match_features 特征清单 vs hhad 建模缺口

gold `match_features` 现况：**49,239 行**（票面写 48,561——语料自起草后已长
~678 场）、97 列、kickoff 2016-01→2026-11、era=psc_proxy 34,440 /
trajectory 14,799。非空覆盖（/49,239）：

| 特征族 | 覆盖 | 状态 |
|---|---|---|
| AH 面（srct）：`ah_n_books/ah_open_line_med/ah_close_line_med/ah_line_drift/ah_close_dispersion/ah_close_*_water_med/ah_anchor_*` | **99%**（2016 起全时代） | 已在 |
| AH 切片：`q1hah_*`/`q24hah_*` | 99% | 已在 |
| OU 面：`ou_*` 同族 | 99% | 已在 |
| AH 相位计数：`ah_n_early/pre/inplay` | 99% | 已在 |
| fd AH：`fd_ah_line/fd_ahc_line/fd_avgc_ah_*` | 52%（fd 覆盖=1920 后×11 联赛） | 已在（与 srct 面互补） |
| 1x2 收盘：`close1x2_books/cons_*`、切片 `q1h/q24h` | 87–88%（trajectory era 全、早季经桥接） | 已在 |
| Elo pre：`elo_home/away_pre` | 98% | 已在（差值在建模层派生） |
| xG（标签侧）：`xg_home/away` | 40%（understat 联赛面） | 已在 |
| fd 技统/半场：shots/sot/corners/fouls/cards/hthg | 75% | 已在 |
| fd referee | 23%（仅 E0/E1/SC0） | 已在但窄 |
| 建模层 lag（`modelling/lag_features.py`，滚动窗 10 场、严格 lag 同日互不可见） | elo_diff / **goal_diff_diff（近期净胜球差）** / points_diff / xg_for/against_diff / shots/sot diff | 已在（lag 层非 gold 列） |

**hhad 建模缺口清单**（按伤害排序）：

1. **JC hhad 面 0 列**——目标玩法自身的线/SP/变价轨迹完全没接进 gold（堵点=
   §3 身份桥未物化）。E-56 谱系评估、JC 面资格特征、停售时长特征全依赖它。
2. **EH（三向欧让）市场特征 0**——全语料唯一 EH 面就是 JC hhad 本身（fd 无列、
   源T 无端点）；对照臂只能用「亚盘线折叠到整数线」派生。
3. **implied supremacy 无显式列**——输入全在（`ah_close_line_med`+收盘水位、
   `close1x2_cons_*`），但线+水位联合去水的连续 supremacy 派生列没做（设计票
   可决定在 gold 还是模型内做）。
4. **kelly_* 未消费**——odds_change_event 有逐笔 kelly（1x2），gold 零使用。
5. **六轴 L2 全缺**（见 §5）。
6. 小项：`singleList` 单关旗、JC 联赛受控词表（121 联赛 vs CorpusScope 15+）的
   出圈场（日职/美职/巴甲——JC 面大头）在 gold 语料之外，hhad 建模面若要全
   JC 覆盖需扩 scope（源T 无这些联赛，结构缺口同 fd）。

## 5. 六轴特征 PIT 可回补性速查

| 轴 | 一句话可回补深度 |
|---|---|
| 裁判 | fd 列仅 3 联赛（E0/E1/SC0，11,643/38,991=30%，1617 起）；源T detail referee 列全 NULL（parser 未取，49,239 场源页在 bronze 可补解析）→ 全联赛面可回补到 2016 起但需补 parser；PIT=裁判委派赛前 1-2 天才公布，历史列是赛后观测，决策面只能用「已公布裁判」档或裁判长期先验，不能当日提前知。 |
| 教练 | TM 履历层 10,950 行全史（date_from/to）+ coach_change_events 1,450 → 任期/换帅间隔特征可回补到 2016 起全语料；PIT 近似安全（以 kickoff∈tenure 判定；TM 回溯编纂的官宣滞后风险用保守滞后档兜底）；源T coach 仅 2023+（当期互补）。 |
| 阵型 | srct detail formation：2016-19 约 75%、**2020-22 死区（9-26%）**、2023+ 约 97%——死区场无免费回补源（lineup 历史付费域）；PIT=首发公布约赛前 1h，历史阵型列是赛后观测，决策面需 match_detail_prematch（−30/−60/−90 档，现仅 62 场当期积累，历史不可回补）。 |
| 战意 | prematch_standings 现物化仅 2023-24 起（11,091 sids）；但积分形势可从 hist/results **全时代自构**（纯过去函数，PIT 安全），回补到 2016 起成本中等（自建聚合，无新源采集）。 |
| 底蕴 | club_pedigree 2,253 team×season（顶级联赛 streak/近 5 季积分率/冠军数）已在库——历史累积量，天然 PIT，直接可接；缺的只是进 gold 的接线。 |
| 人情 | LLM 域只标接口：intel_observations 839 行 + rag_embeddings + guardian news_event silver（news_pit 分面准入机制已有）——回补深度=新闻语料覆盖年（guardian 2004+ 存档在 raw），产出语义特征的成本在 LLM 调用不在采集。 |

## 6. 免费开放体育数据集扫描

**football-data.co.uk**（站方 data.php + notes.txt + 逐季表头实测）：

- **联赛覆盖**：22 个欧洲分区（英 4 级+Conference、苏 4 级、德西意法西 2 级、
  荷比葡土希）+ 世界 extras（阿根廷/奥地利/巴西/中国/丹麦/芬兰/爱尔兰/日本/
  墨西哥/挪威/波兰/罗马尼亚/俄国/瑞典/瑞士/美职）。
- **年代深度**：结果回 1993/94（32 季）；赔率回 2000/01（27 季，≤10 书）；
  技统 2000/01 主要联赛 / 2017/18 起全部 22 分区；**开/收两套赔率 2019/20 起**。
- **让球收盘列**（HHAD/supremacy 代理的核心资产，列名实测）：
  `AHCh`+`AvgCAHH/CAHA`（收盘均值线+水位，已取）、**`PCAHH/PCAHA`（Pinnacle
  收盘，未取）**、`B365CAHH/CAHA`、`MaxCAHH/CAHA`、`BFECAHH/CAHA`（Betfair
  交易所）；开盘族 `AHh/PAHH/B365AHH/MaxAHH/AvgAHH/BFEAHH`；老季 BetBrain 族
  `BbAHh/BbMxAHH/BbAvAHH`（**2005/06 起**，实测 0405 前零覆盖）；大小球族
  `P>2.5/PC>2.5/MaxC>2.5/AvgC>2.5` 同构。
- **无欧让三向列**（notes 全文+表头核对）。
- **质量警示（站方自述）**：**2025-07 起 Pinnacle 列因上游 API 故障过期、已被
  剔出均值**——2526/2627 季的 `PSCH/PCAHH` 族可靠性存疑，扩列时须把该季
  Pinnacle 列标注降级、以 Max/B365/BFE 兜底。
- **extras 联赛**：站方称有结果+收盘 1X2（2012/13 起）但实测 `/new/*.csv` 为
  40 行当季 fixture 无赔率列、mmz4281 季目录 404（票 46 已记）——**JC 混编
  美洲/日职的 AH 收盘仍无免费源**；1x2 收盘可取与否需再验真实路径。

**其他免费源**（学术中性检索，二级信息标注）：

| 源 | 形态 | 让球/AH 收盘 | 备注 |
|---|---|---|---|
| Kaggle「Closing Odds and Results」「Football Odds Movements 2018–2026」等 | CSV 下载 | 多为 fd.co.uk 清洗衍生（+变价扩展） | 衍生层，接入不如直连源站；检索摘要级信息 |
| Kaggle xgabora/Club-Football-Match-Data | CSV，238,858 场/38 联赛 | 以结果+基础盘为主 | 无独占 AH 收盘面（检索摘要） |
| footballcsv.github.io / 国际赛 results | CSV | **无赔率** | 仅结果，对 hhad 无增量 |
| 已接免费源：Understat（xG）、ClubElo、538 SPI、openfootball、guardian | — | 无 | 已在语料，不重复 |

**免费但非 CSV/需爬（记名，接入=爬虫成本+ToS 风险）**：OddsPortal 历史页
（AH+收盘，联赛广）、BetExplorer（同族，AH/收盘页面）。**付费源（只记名不
评估，按 map 裁定 5 单独人裁）**：Sportradar、Stats Perform(Opta)、StatsBomb、
Genius Sports、Betradar/BetGenius、The Odds API 付费档、Betfair Historical
Data（交易所历史档）。

## 7. 数据补充清单草案（喂设计票 05）

| # | 补充项 | 源 | 可回补深度 | PIT 性 | 采集成本 | 优先级建议 |
|---|---|---|---|---|---|---|
| 1 | **JC↔源T 身份桥物化**（jc_srct_identity 建面，DDL 已在 migrations 63） | 本仓 bronze（jc 74,266 场 × 源T 49,239 场） | ~33k 确定链（票 06 口径） | 身份纯链接，PIT 中性 | 低（秒级确定性重建，零采集） | **P0** |
| 2 | **JC hhad 面 gold 接线**：线（一场一线）+SP 变价时序+距停售时长+`singleList` 单关旗 | jc sp_history（silver 已在） | 2016-01–今 / 71,521 场（2020-02/04 断供窗如实留空） | published_at 全 PIT；末笔=停售价≠kickoff 价（中位早 4.6h） | 中（依赖 #1；silver→gold 列） | **P0** |
| 3 | **fdhist 单书亚盘开/收扩列**（PCAHH/PAHA 优先，B365/Max/BFE 顺带；O/U 单书 P/PC 族可选） | fd.co.uk CSV | 2019/20–当季 ×11 联赛 ≈27.7k 场（2425 实测全非空） | 开/收盘两端点定义，PIT 安全 | 低（parse_csv 加列幂等重跑） | **P0**（sharp AH 收盘锚=supremacy 代理首选） |
| 4 | fdhist Bb 族老季回填（BbAHh/BbAvAHH/BbMx*）+季窗前推 | fd.co.uk CSV | **2005/06–2015/16** ×11 联赛（+11 季；0405 前无列） | 盘前单快照，PIT 安全 | 低（同上扩 SEASONS 元组） | P1（AH 特征面从 1920 前推 14 季） |
| 5 | implied supremacy 派生列（线+水位联合去水；1x2 共识对照列） | silver 已在（market_quote/odds_change_event） | 全语料 2015-12 起 | 派生面（输入全 PIT） | 低（gold v3 或模型内，设计票定落点） | P1 |
| 6 | kelly_* 消费（1x2 逐笔 kelly → 变价强度特征） | silver 已在 | 全语料 | 逐笔 PIT | 低 | P1 |
| 7 | 战意面全时代自构（赛前积分形势/轮次/欧战日程密度） | hist+results 自建 | 2016 起全语料（现 prematch_standings 仅 2023+） | 纯过去函数，PIT 安全 | 中（聚合构建+对账） | P1 |
| 8 | 教练任期特征接线（换帅间隔/任期长度/新帅首战） | TM tenures 已在库（10,950 行全史） | 2016 起全语料 | 近似 PIT（TM 回溯编纂，保守滞后档） | 低-中 | P1（六轴唯一全史已在库） |
| 9 | 源T detail referee parser 补取（现列全 NULL） | raw bronze 存量 | 2016 起全语料（源页含裁判与否需先核样本） | 赛后观测→标签/长期先验面；决策面需委派公布时点 | 低（解析存量零采集） | P2 |
| 10 | match_analysis 亚盘/欧赔比较表语义化 | raw bronze 存量 | 2016 起 | 抓取时点混合相位，需逐场判定 | 中 | P2（与 market_quote 重叠，先对账再定） |
| 11 | 底蕴 pedigree 接线进 gold | club_pedigree 已在库（2,253） | team×season 全史 | 天然 PIT | 低 | P2 |
| 12 | JC raw hafu/crs 消费裁决 | jc raw 已留档 | 同 sp 面 | 同 sp | 低 | P3 |
| 13 | JC 混编联赛（日职/美职/巴甲/墨超）收盘基准 | fd extras（仅站方自述 1x2 收盘）/无 AH 源 | 部分（1x2 收盘待验路径；AH 无免费源） | 同 fd 口径 | 中 | P2（先验路径，AH 缺口留付费需求清单） |
| — | 付费需求清单（单独人裁）：Sportradar / Opta / StatsBomb / Genius / Betfair 历史 / The Odds API 付费档；以及 lineup 历史死区（2020-22）与 JC 混编联赛 AH 收盘的商业源 | — | — | — | 付费 | 记名 |

**排序逻辑**：P0 三项=hhad 专用模型的硬前提（目标面自身数据 + sharp supremacy
代理，缺任何一项资格门/E-56 谱系都跑不起来）；P1=训练窗与特征面扩展（全部
零新采集或低采集）；P2/P3=对照面与长尾。**注意 fd 2025-07 后 Pinnacle 列
质量降级**（§6）——#3 扩列时当季 Pinnacle 列须带降级标注。
