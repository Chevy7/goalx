# 实现缝隙图笔记：票 12（D 线 E-48）/ 票 13（U11 E-49）

来源板：`.scratch/edge-deep-20261113/`（spec=`spec.md` D 线节 US16–19 / U11 节 US20–22；执行票 `issues/12-route-d-halfopen.md`、`issues/13-u11-monitoring.md`）。总账（已随账登记 E-45…E-49）=`docs/plans/edge-ledger.md`。

## §D 线（票 12）

### 1. prematch_standings 票 29 设计稿定位

- **票**：`.scratch/autoresearch-20261107/issues/29-dead-rubber-pit-check.md`（resolved 2026-11-10，结论「部分可」）。**设计稿全文**：`.scratch/autoresearch-20261107/reports/29-dead-rubber-pit.md:64-92`（§5-13 正式票设计稿六条）+ 脚本/raw `reports/29-dead-rubber-pit.py`、`29-raw-output.txt`。
- **内容 PIT 准入原则**（report 29 §设计稿条 3–4，L76–84）：特征值=**fixture_universe 已结算赛果的确定性重建**（构造性 PIT，永不前视）；match_analysis 快照列只作**构建期 cross-validation**（逐格逐队一致率 ≥0.90 断言，fail→quarantine 桶晨检可见）；**observed_at 不作准入键**（只证明抓取晚不证明内容晚），快照 observed_at 如实随行仅作 audit trail。
- **字段设计**（L72–75）：per (sid, team) 长表——sid/league/season/kickoff/srct team_id/team_name + pts_home_pre/pts_away_pre/pts_total_pre/played_pre/matchday_index（kickoff 聚类轮次号）/rank_total_pre（payload 无净胜球→tie-break 定长规则+tie_flag）。
- **owning 域**（L68–70）：**data 域、srct 包自有 SQL，ADR-0008**（`docs/adr/0008-domain-packages-own-their-tables.md`）；准入面=联赛 stage=league、2023-24 起三完整季+滚动 2026-27，**首版 9 联赛**（挪超按日历年重键、比甲口径诊断各挂前置小项）；杯赛小组腿**零数据弃**（票面删改为「仅联赛收官轮」，L85–88）。
- **n≥200 门**（L89–92）：9 联赛×3 季×收官两轮 ≈500–600 场，dead-rubber 命中子集是否过 n≥200 须**预注册前先跑计数**；不过则并三季/放宽末三轮并预注册写明。

### 2. 积分榜数据源

- `apps/backend/src/goalx_backend/data/pedigree.py:11`（模块 docstring）+ `derive_club_pedigree`（L580）：**库内无 standings 表**——近 5 季积分百分位从 `hist_matches` 逐场 3-1-0 派生（`_points_face`）；重建模式=DELETE+INSERT 全量、`atomic(conn)`（L615–616），状态落 `face_derive_state`（L689）。这是「无 standings 表、赛果重建」的直接先例。
- `apps/backend/src/goalx_backend/data/ingest/srct_market.py:491` `build_analysis_faces`：silver `match_analysis` 只落**行数摘要**（standings_home/away=homeScoreStr/guestScoreStr 数组长度，L525–526；schema L125–126）；积分榜 payload 原文在 bronze `srct/match_analysis`（数组键名映射 `ingest/srct.py:837-838`）。
- **「字面 observed_at 全库零行」验证方式**（report 29 §A/B，L9–36）：face 全量 48,561 行普查 `observed_at≤kickoff=0`、bronze 全量 97,802 捕获 `fetched_at≤kickoff=0`；captures-per-sid 分布 {1:677, 2:48,558, 3:3}、两捕获间隔分钟级且内容逐字节一致 ⇒ per-match 冻结快照非刷新流。
- **末轮判定**：matchday_index=kickoff 聚类轮次号（设计稿字段，非现成列）；出线状态=pts_total_pre+剩余轮次数学判定（提前夺冠/降级/欧战席位三 flag，L85）。**杯赛小组腿**：stage≠league 无 standings 行、fixture_universe 亦无组别标签（L16–20）——数据前提不可得已钉死。

### 3. E-40/EM-1 仪器与数据面

- **E-40 仪器**（H1/H3 打包复用）：`docs/plans/edge-research-20261112/research/10-feature-surface/build_face.py`（特征面：`load_fixtures` L132 读 corpus duckdb、`load_jc_bronze` L196 读 bronze JC SP 末笔锚、切片字典 L64–66=英伦合并/E1/E0/SC0、切片门槛 L576=搜索窗 JC SP 末笔+赛果 ≥200）+ 同目录 `fit_route_a.py`（`fit_map` L136、`monthly_folds` L176——τ∈{.05,.10,.20} 开发窗 CV、28 日 expanding、embargo、BH、两段式 holdout）+ `research/13-route-a-run/run_route_a.py`（两段式：validation 产物先落盘、confirmation 读 gate 才消费——**确认窗密封先例**，E-40 全阴结局下确认窗 1,084/422/662 场零触碰）。E-44 已示范「E-40 拟合器零改动 import 复用+冒烟」。
- **EM-1 管线**：`.scratch/autoresearch-20261107/reports/09-em1-protocol.md`（协议冻结文本）+ `09-em1-facet-a.py`/`10-em1-facet-bc.py`/`11-em1-facet-d.py`（facet 驱动）+ `09-em1-trial-ledger.csv`（append-only 试验账 196 条）。协议=E-32（`docs/plans/edge-ledger.md:401-407`）：三段切分各碰一次、晋升门 EV≥3% 且 z>2 过 BH、n 地板 200/200/100、**修订 C=BH 轮级单家族**（一轮 EM 全 facet 合并一个家族，防打包分母失真——票 12 点名的合并惯例）。
- **H5 数据面（π_1X2 去水−π_AH）**：欧赔与亚盘同在源T `odds_change_event`（corpus duckdb 视图，属主 `data/ingest/srct_odds.py`）——`bookmaker_id` 带端点族前缀 **`srct:1x2:{cid}`**（三价+三凯利）与 **`srct:ah:{8}`**（line_raw+双水+status），`market` 列分空间（srct_odds.py:9-16 值组定义、L361 `_values_1x2`）。**关键缝隙**：docstring 明记 1x2 与亚盘 changeDetail 两 cid 空间**不同构**（design-15 §零实证）——「同书 j」配对可能不成立，退场级共识口径须预注册写明。三窗 ~18k/6k/6k=§5-16 原文（`edge-ledger.md:589`）。
- **H3 非英伦切片=corpus 15 赛事面**：`apps/backend/src/goalx_backend/data/ingest/srct.py:98-114` `CORPUS_SCOPE`（11 联赛+瑞超+挪超+欧冠杯+欧罗巴杯）；fd 码映射 `data/leagues.py` `LEAGUE_TO_FD`（11 重叠）。扩法=build_face 切片字典加非 GB 联赛域条目（SLICES 模式 L64–66）。
- **SC0 断供先例检测方式**：E-40 前置数据（`edge-ledger.md:110-121`）——SC0 苏超 JC 2022/23 起零报价，搜索窗 466≥200 但留出窗锚断供 n=0 入族 p=1.0；检测=build_face 式**覆盖账逐窗核锚供给**（L576 门槛+E-40 复盘「切片注册时覆盖账只核了搜索窗」教训，E-44 已把「逐窗联合供给 ≥200」写进注册）。

### 4. 派生表生产惯例

- **migrations 编号当前到 62**：`apps/backend/src/goalx_backend/migrations.py:3303` `MIGRATIONS` 元组，最新 `(62, _apply_v62)`（L3253 定义、L3365 注册）——H13 新表=**v63**。研究库独立链 `RESEARCH_MIGRATIONS`（L3454，仅 v1）不相关。
- **BEGIN IMMEDIATE 惯例**：`db.py:144-147` `atomic()`（嵌套→SAVEPOINT，顶层 `BEGIN IMMEDIATE`）；迁移本身每版本 check+apply+记账包 BEGIN IMMEDIATE（`db.py:_apply_chain` L80-99 注记）。派生重建先例=v61 docstring「data/srct_tenure_silver.rebuild 全量重建（DELETE+INSERT 一事务，幂等），采集永不直写」（migrations.py:3182-3193）。
- **table_owners 归属闸**：`table_owners.py:5` `OWNERS`——新表加进 `OWNERS["data"]` 集合即登记（SQL 归属执法测试消费）；同文件已有 `club_pedigree`/`formation_family_facet`/`face_derive_state`（data 域派生面先例）与 `fixture_universe`（corpus silver 惯例条目）。注意：语料树 checkpoint 类表（news_pit_state 等）走 checkpoint 库 DDL 不进运行面 migrations——prematch_standings 按票 29 措辞（data 域、srct 包自有 SQL）应落运行面 v63+OWNERS["data"]，实现文件可在 `data/` 新模块或 srct 包（落账时钉死一个）。

## §U11（票 13）

### 5. H8 R1 同源扩展点

- `apps/backend/src/goalx_backend/evaluation/h8_drift.py`（722 行）：**bronze 十年面构建**=`load_bronze_jc_payloads`（L104，sp_history latest-per-sid、isCancel 剔除）+ `_parse_jc_terminal`（L121，**当前只解析 `oddsHistory.hadList` 末笔三价+`sectionsNo999` 比分**）+ `jc_face_from_payloads`（L144，窗/基线两列 ObsRow+覆盖账）。69,407 场 2016–2026 常量注记 L57-59（`BRONZE_JC_REL`）。
- **分玩法扩展点**：`_parse_jc_terminal` 的玩法列表泛化——bronze payload 备有 `hadList/hhadList/ttgList`（消费链）+`hafuList/crsList`（留档）（`data/ingest/jc.py:13-16`；ttg=`s0..s7` 八档长格式、`sNf` 封盘旗、hhad 带 `goalLine`，jc.py:18-20）。overround=逐玩法末笔 Σ(1/o)（had/hhad 三格、crs 31 格、ttg 8 格剔 sNf、hafu 9 格）；rolling 读数走 `compute_h8_week`（L513）/`_r1_reading`（L341）的窗-基线位移模式或平级新读数。留痕口=`edge_scan.record_observation`（`evaluation/edge_scan.py:542`，scanner 键另起勿复用 "h8"）。
- 先例史：3b40f9c（首建）→ 79204f9（三轴修 F1-F3）→ 028b10a（修订 1 改 bronze 十年自包含面）。

### 6. 公告页爬拍薄面

- **出网壳**：`data/ingest/shell.py`——`sporttery_json_headers()`（L62 区段，uniform/jc 实测同串）、`browser_ssl_context()`、`polite_client()`、UA 常量族；docstring 即 WAF/TLS 前科载体（「出网请求头逐字节不变（WAF 头校验+TLS 指纹断连教训）」）。**新采集薄面必须挂这壳**，不自抄客户端。sporttery 族 HTTP 先例=`ingest/sporttery.py:222` `fetch_calculator`。
- **最小快照+diff 该挂的模式**：`ingest/news_pit.py`（前向夜拍=**状态机 checkpoint 表+逐拍摘要+语料树 raw 落档**；`run_news_pit_beat` L281、PIT 准入 `pit_admitted` L95、幂等/预算/诚实停全套）——lottery.gov.cn 列表页快照 diff 与其同形（raw 字节贴源+新条目 diff），checkpoint 表可走 checkpoint 库（table_owners news_pit_state 注记「同 checkpoint 库」）零新增运行面迁移；也可全新 `ingest/lottery_gov.py`+v63。采集壳 commit d3eb04c。
- **URL 考据（已记）**：`.scratch/edge-deep-20261113/research/05-supply-side-census.md` §d（L123-164）——列表页 `lottery.gov.cn/xxgk/tzgg/index.html`（**75 页存档**）、足彩子栏 `/xxgk/tzgg/zctz/`；断点锚 URL：2020-10-23 `…/tzggz/20201023/2185866.html`（L145）、2026 休市 `…/tzggz/20260113/10051945.html`（L148）；2019-02-11 原文未核到（诚实边界 L175）。全部来源清单 L183。

### 7. 联赛构成漂移

- `data/fixtures.py:260` `jc_fixtures_by_competition_window`——fixtures×match_codes(kind='jingcai')×competitions 属主查询（ADR-0008），返回 DISTINCT fixture+联赛名投影，ISO 周桶在调用方（anchor_sentinel 同款注释 L271-272）；另 `find_fixture_by_source_match` L194、`jc_board_rows_in_horizon` L231。信号③读数=该查询按周/月桶的联赛构成分布（vs CorpusScope 15 基期），纯只读派生零新表。datasets.py 无 match_codes 直读面——派生读数惯例=evaluation 侧新模块直查 fixtures.py 属主函数。

### 8. 晨检与注册表

- `apps/backend/src/goalx_backend/morning_check.py`：头注「27 项只读红绿面」（L2）；**项 27 先例**=`check_h8_drift`（L618，读 `h8_drift.latest_h8_face`、红=漂移事件、黄=供给不足注记勿虚警、`week_gap_note` 缺周可见）。新读数项=新 `check_*` 函数返回 `CheckItem(name, DEGRADED/…, detail)` + 在 items 元组（L991 `check_h8_drift` 所在序列）追加。
- **edge_observations 惯例**：`evaluation/edge_scan.py`（L7-11 模块 docstring：observations=运行/观测留痕 INSERT OR REPLACE L369；findings=append-only 台账 L412）；表归属 evaluation 域（table_owners.py:137 区段）。U11 读数落 observations 不落 findings（红线：不产候选）。
- **周报/月读惯例**：周报=`evaluation/anchor_sentinel.py:450` `write_week_report`（md 落语料树 `reports/anchor-sentinel/<isowyear>-W<ww>.md`，append-only）；四信号账=`evaluation/monthly_read.py` `report_month_of`（L107）月读周期 + `contraction.record_rescan_signals`（monthly_read.py:502 调用，写 `rescan_signal_events` v55 UNIQUE(signal,period)）+ 晨检 `check_rescan_signals`（morning_check.py:995）——信号②③④读数挂进该账即「脱离纸面」。

### 9. E-36 四信号定义

- `docs/plans/edge-ledger.md:421-425` **E-36 收缩五级**：L0 全速→L4 全停只留漂移监测；触发=CLV 主钟+探索钟；**重扫唤醒四信号=①赔率结构 PSI②JC 规则抽水变化③联赛分布变化④季度定拍轻扫**（内容实体出处=`.scratch/vision-20261108/issues/06-contraction-plan.md` 人裁原文；「附录未落地」审计更正在案）。
- 精确缺口对照（信号语义逐条）=census §d 表（`research/05-supply-side-census.md:156-163`）：①已建（H8 三读数）；②无自动腿=缺口 A（分玩法 overround rolling）+B（tzgg/zctz 列表页最小爬拍 diff）+C（2026 新规原文补核）；③无自动腿=CorpusScope 固定 15 赛事、缺口 D=联赛构成漂移读数；④**「轻扫执行载体」=文档化日历节奏无执行载体**（缺口 E，E-36 决议载体断裂前科 §3#44——**注意**：现总账该教训编号为 **§3#25/L-25**（`edge-ledger.md:509`），票面 §3#44 与现账不符，落账时以 #25 为准）；附加缺口 F=停售 lead 与单关开放率周期读数（不属本票）。
- **E-14 open 项**：`edge-ledger.md:204-211`——2026 停售新规官方公告原文未逐字核到（feed 实证 2026-06 vs 媒体 2026-08 未裁决）；U11 爬拍随车补核。

### 10. deployment 注册

- **注册面**：`apps/backend/src/goalx_backend/datasets.py:517` `DATASETS` 元组（现 23 条，`_H8_DRIFT_WEEKLY`=L436-455：`DatasetSpec(name="h8-drift-weekly", cron="10 9 * * 1", task=tasks.h8_drift_weekly, cli_command="h8-drift", cli_help/flow_help/cli_args)`）——单 cron 定拍即加一条 DatasetSpec；`build_flow(spec)`（L580）自动产 prefect deployment，`schedules.py` main 统一 serve，Taskfile `serve-schedules`（`Taskfile.yml:210`）拉起 4201 专端口 server+serve。组合面/双 cron 走 flows.py 手写。
- **U11 爬拍定拍建议**：lottery 列表页 diff=事件驱动低频源，注册成**新 DatasetSpec 周拍**（如 `lottery-ann-weekly`，cron 避开周一 09 点晨检拥挤带）最合 h8-drift-weekly 先例；overround/联赛漂移读数可并入 h8_drift_weekly 同拍或紧邻新 spec。零新增 cron 的替代=news_pit 先例（挂 daily-wrap 23:30 既有 deployment）。task 实现先例=`tasks.py:1782` `h8_drift_weekly`（注入口只服务测试接缝、deferred 不落行语义）。

### 11. 坑清单

- **WAF/TLS 前科**（对 lottery.gov.cn 直接适用）：05d0499（源T vip/zq 按 Python 默认 TLS 指纹断连→Chrome 套件立通）、c0cdef0（vip/zq 缺 Referer 被拒）、d3eb04c（采集壳收所）；shell.py 头注「请求头逐字节不变」。gov 站大概率同类防御——首拍必须 polite_client+浏览器 TLS 画像，失败模式先按指纹/头归因。
- **path.join 前科**：运行面读 bronze 统一 `corpus_root.joinpath(*REL)` 元组惯（h8_drift.BRONZE_JC_REL + tasks.py:1809），勿字符串拼 `/`；E-38 审计抓过「E-14 路径漂移」（账本记脚本实路径 `apps/backend/src/goalx_backend/data/delay_survival.py`，`edge-ledger.md:209`）——新票落账路径一律写真实全路径。
- **PIT/tz 前科**：kickoff=CST naive vs published_at=timestamptz 混比泄 in-play（L-29）；「sporttery 倒填调盘戳」（L-02）——公告页 diff 的时间戳按页面发布钟面贴源。采集节奏护栏=2.4s±0.8s 抖动+30/min 滑窗（srct.py:116-118）与 20/min 礼貌护栏惯例。
- **红线复述**：监测读数不当搜索手段（E-34/L-18）、不进三窗不产候选（observations 不进 findings）；行为变更（新表/新采集/定拍）走三轴 review+PR base=main；研究判读面以预注册+报告交付不进生产测试（spec Testing Decisions）。
