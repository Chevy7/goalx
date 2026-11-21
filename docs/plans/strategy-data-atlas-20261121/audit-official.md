# 官方竞彩、身份桥与传统足彩数据审计

审计日 2026-11-21（北京）。所有读数来自本机 SQLite 只读连接、Parquet、归档原文或现有源码。以下时间带 UTC 的均按协调世界时。竞彩历史 `match_id`、运行库 `fixture_id` 和传统彩池期号分别去重。[九种玩法及定价样本](markets.md)

## 从 72,196 场官方历史到 29,855 场可连接样本

先按 JC Bronze 文件顺序保留每个比赛 ID 的末次响应，再按项目的 `JC_LEAGUE_TO_SCOPE`、时间与球队身份规则筛选。快照中 `bronze/jc/sp_history.ndjson.gz` 共 74,282 次响应，压缩文件 SHA-256 前 16 位为 `69784c4bf9ef9d00`。下列七行互斥，合计 72,196。

| 去向 | 独立 JC 比赛数 | 核实原因与研究影响 |
|---|---:|---|
| 项目跨源身份桥的赛事范围外 | 39,514 | 例如日乙 3,076、美职 3,018、法乙 2,394、日职 2,320、巴甲 2,233。可用于本赛事自有的 JC 价格研究，跨源映射默认排除 |
| 范围内，尚未进入研究库身份桥 | 34 | 当前 32,682 个符合映射输入的 ID，桥表只存其中 32,648。差集为英超 8、德甲 8、意甲 7、西甲 5、法甲 3、荷甲 3。尚无匹配结论 |
| `league_absent` | 2,053 | 全部为瑞超；桥的源T基准场表缺该联赛。计入规则范围内的实物缺口 |
| `league_day_empty` | 314 | 该联赛存在，但最后变价日到其后 7 日的候选窗口没有场次。比甲 141、英冠 54、荷甲 38。原因为“当前窗口无候选”，还需逐场识别源页缺档、赛历或时间偏移 |
| `name_unresolved` | 338 | 窗内有候选、确定性实体键不能唯一命中；欧罗巴 88、欧冠 63。桥表另有 ambiguous 0 |
| 已连接但比分冲突 | 88 | 明确排除出回放锚；其中 68 个甚至为同名同日的 tier1。逐件复核见[比分冲突详查](audit-corpus.md)：86 场为早收口，另 2 场有行政判罚及竞彩结算口径差异 |
| 已连接、无比分冲突且可取得源T开球 | **29,855** | 含双方比分相符 29,838、缺比对比分 17。身份键为 JC 比赛 ID，另有一个源T sid 被两条 JC ID 共用。单场建模若改按源T sid 去重，应重新计数 |

桥最后构建为 2026-11-15 15:34:15 UTC。当时数据库 `jc_srct_identity_state.stats.jc_rows` 的原始/圈内/圈外为 **72,125 / 32,648 / 39,477**；同日较早研究纪要记 **72,119 / 32,648 / 39,471**。相对于实际物化输入，目前多 71 个 ID，即 34 个圈内及 37 个圈外；不能将较早文档至今日的 77 场差全部归于待补桥。29,943 条 linked 按 tier1/2/3/4 分为 9,724 / 11,137 / 7,189 / 1,893。采用剔除单侧推导 tier3 的 HHAD Gold 时，应使用对应的 22,442 场分母。[身份桥投影与匹配](../../../apps/backend/src/goalx_backend/data/jc_srct_identity.py) · [早期冻结记录](../feature-mining-20261115/research/06-jc-srct-identity-bridge.md)

## JC Silver 的剩余时间窗口与玩法范围

Silver 的三玩法来自 10-06 21:18 UTC 的构建，最大源发布时间 09-30 09:50:39 UTC。表中按每个玩法比较同一比赛 ID 集合。日期核对直接取原始 `updateDate`（北京时间），五行的 Silver 独有 ID 均为 0。

| 玩法 | 当前 Bronze 列表非空比赛 | Silver 比赛 | Bronze 独有 | 其中源末笔日期晚于 09-30 | 判读 |
|---|---:|---:|---:|---:|---|
| HAD | 69,915 | 69,269 | 646 | 646 | 当前三市历史表缺最新区间 |
| HHAD | 72,196 | 71,521 | 675 | 675 | 同上 |
| TTG | 72,196 | 71,521 | 675 | 675 | 同上 |
| CRS | 72,193 | 0 | 72,193 | 675 | Silver 实现只解析三市，比分历史须读 Bronze |
| HAFU | 72,075 | 0 | 72,075 | 673 | 半全场同属未物化面 |

项目有单独的 `jc-silver` 重物化 CLI，常规定时注册中未找到调用 `build_sp_change_events` 的入口。此处验证的是两层场次和日期的差集；没有逐价对账所有老场的历史修订。对 10 月以后的策略研究，价格、竞彩是否销售及玩法是否有报价都不能依据当前 Silver 的空结果归零。[Silver 处理的三个玩法](../../../apps/backend/src/goalx_backend/data/ingest/jc_silver.py) · [CLI 入口](../../../apps/backend/src/goalx_backend/cli.py) · [定时注册](../../../apps/backend/src/goalx_backend/datasets.py)

## 前向报价的证据分母

`odds_snapshots.source='sporttery'` 共有 **79,930 条价格记录、727 场**。其中 **77,845 行、706 场**带本机观察时刻，**77,632 行、706 场**还带 `observation_id`。2,085 行/39 场的观察时刻、观测链接均缺，均于 09-12 17:53:30 UTC 入库。另有 213 行/4 场有观察时刻而无观测链接。组间按场有重叠。只读有原文及观察时钟的前向研究应使用对应列；[市场表](markets.md)中的“锚前整盘口在售”已经要求同一观测及截止时钟。

| 场次口径 | HAD | HHAD | TTG | CRS | HAFU |
|---|---:|---:|---:|---:|---:|
| 任一在库官方选项报价 | 685 | 724 | 725 | 724 | 721 |
| 至少一条报价同时带观察时刻、观测 ID | 667 | 703 | 703 | 702 | 699 |
| 有观察时刻的价格行 | 5,457 | 5,684 | 12,112 | 40,867 | 13,725 |
| 同时有观察时刻、可解 FK、SHA 验过原文的价格行 | 5,448 | 5,672 | 12,080 | 40,743 | 13,689 |

另对 1,415 次 `sporttery` 登记观测的 926 个不同 `raw_ref` 全数读取本地 gzip，解压 SHA-256 全部匹配。仅要求 `observed_at`、同时要求同来源可解 FK、进一步要求原文验哈希，三种条件去重场次数在每个玩法上均相同。行数不同的原因是有些场次另外还有带时钟却没有观测链接的价格。验哈希仅证明已留档的响应内容与登记相符，不能补足缺失的观测身份。

### 为什么逐玩法销售状态仅有 HHAD 123 场，HAFU 121 场

代码在提交 `83b16b48` 将两个玩法纳入 `sale_statuses`。第一条真实观测为 11-10 02:00:02 UTC，此前 HHAD 有带观察钟的报价 584 场、HAFU 582 场。新路径在该玩法块可解析时写入比赛级 `sale_state` 和玩法级 `single_eligible`，按设计前向生效。记录的是该次响应有该玩法、比赛显示在售及该玩法单关标记，单个渠道的物理成交状态仍需单独凭证。[销售状态入库逻辑](../../../apps/backend/src/goalx_backend/data/ingest/sporttery.py)

新路径上线后的两场差集已核对原文。芬兰对圣马力诺（JC 2042785，fixture 664）的 133 个 HHAD 观测、新加坡对巴西（JC 2042828，fixture 676）的 39 个 HHAD 观测，官方 `hafu` 块都为空、`poolList` 都无 HAFU 项。两场属于已观测的官方玩法供给差异。

上线前共有 380 次官方计算器观测，可定位至 321 份不同 gzip 原文。全部解压内容与登记的 SHA-256 相符。用当前纯解析器重读，并逐次要求原文有明确玩法单关旗、显式在售、该市所有格赔率均 >1、HHAD 含让球线，及 `observed_at ≤ sale_stop_ms(该次记录的开球时刻)`。资格和赔率在同一份真实响应内核对。

| 上线前原始响应重读 | HHAD | HAFU |
|---|---:|---:|
| 原文有该玩法报价及显式单关旗的 JC 比赛 ID | 608 | 607 |
| 锚前观察到完整盘口、在售及显式旗的“场×拍” | 8,594 | 8,593 |
| 上行按 JC 比赛 ID 去重 | **590** | **589** |
| 去重样本中曾明确开放单关 | 1 | 589 |
| 可由当下 `match_codes.source_match_id` 唯一连到 fixture | 565 | 564 |
| 上述样本中没有该身份链接 | 25 | 25 |

例如 09-23 11:00:02 UTC 的观测 256 记录 JC 2041656，HHAD 让球 −4、明确开放单关、市场在售，原文 SHA-256 为 `e608baf09b038f3f74fe472c26cad651f47f29aaa5ce743abaec8e536b589996`。由此可复核“后段 HHAD 同拍样本的单关数为 0”仅适用于该段。前段原始证据可供离线研究，主库既有状态行此次未作回填。切勿把 590 与 123 或 589 与 121 直接相加，前者按源 ID，后者按 fixture，且场次可跨上线边界。

## 传统彩池的错键和开奖精度

| 发现 | 独立证据 | 对策略的影响 |
|---|---|---|
| GOALS4 有 22 期旧数据被写成 `sfc` 键 | 连续期 26112…26133，每期只有一档“一等奖”，22/22 的注数×单注奖额等于该档奖金、金额等于主状态表。10-22 系统备份、11-01 备份与现库三者均保留相同 22 个错键。初版提交 `d1d3acb7` 的 `_game_state` 对所有玩法硬写 `sfc`；`638a62fa` 修为 GOALS4 用 `jqc`。09-25 17:07:47 UTC 的官方历史同步账含这 22 个期号（账上不含逐期 game 参数） | 当前 `_has_official_state` 以奖级非空跳过，重跑常规历史回填仍会绕开这 22 期。应将其列为错键隔离。按规范 `jqc` 键可用的是 106 期 |
| GOALS4 奖金数值尚需 game=94 原证 | 在已检查的 CorpusStore raw、项目运行归档与研究缓存中，没有定位到这 22 期的 **game=94** V2 原文。本机同号 `.scratch/edge-deep-20261113/research/b-line/cache/26112.json` 等属于 game=98，不能作为 GOALS4 对账证据。以 game=98 的 26112 缓存离线调用 `parse_draw_info("goals4", value)`，当前解析器会给出 GOALS4、6 场、`jqc`；它没有核对响应游戏号。此实验只证实入口缺少身份校验，实际 22 期没有错取 game=98 的证据 | 内部金额可自洽，不能由此认定与官方开奖逐期一致。核验应要求响应游戏号、期号、4 场名单及奖级均一致 |
| HTFT6 的 **3,629 期**开奖字段均只有日期精度 | 已将主库期号逐一匹配 3,629 份本地官方 V2 响应，每份 `lotteryGameNum=98`，`lotteryDrawTime` 全部为 10 字符日期。导入器展开为北京 00:00。533 期的转换值**严格早于**销售截止，余 3,096 期虽排在截止以后仍只有日期精度。533 期从 06001 至 15116，UTC 时分秒均为前一日 16:00:00 | 奖级/赛果可作事后标签；逐分逐秒的模型可见性无法由此字段证明。06001 期原文 `2006-06-14`、截止 `2006-06-14 19:00:00`，两者均为北京时钟 |

[官方 V2 解析、跳过条件与日期处理](../../../apps/backend/src/goalx_backend/data/ingest/zucai_official.py) · [Game 98 原始缓存采集方法](../edge-deep-20261113/research/b-line/v2_draw_cache_driver.py) · [旧回填范围与运行记录](../edge-deep-20261113/research/b-line/htft6-coverage-account.md)

## 欧洲报价与源 B 的前向场次身份

审计截点 2026-11-21 01:31:46 UTC。此时主库 738 个 fixture，59 个挂 The Odds API 事件 ID，16 个挂 PropLine ID，两个子集交集为 0。逐来源未发现同一事件 ID 被两个 fixture 共用。按观测登记定位原文、验 SHA-256、用对应解析器重读每家书商每个选项，进一步将原始队名与竞彩原文/异源别名核对。事件 ID 单一和价格重放一致只证明取到了绑定的那场价格，还需要核对绑定对象。[The Odds API 绑定与报价写入](../../../apps/backend/src/goalx_backend/data/ingest/oddsapi.py) · [PropLine 绑定与报价写入](../../../apps/backend/src/goalx_backend/data/ingest/propline.py)

| 来源 | 已核范围 | 结论和边界 |
|---|---|---|
| The Odds API | 191 次观测、189 份不同原文；175 个源事件有可解析价格；59 个已绑定事件中 33 个能在登记原文找到，26 个未找到。能联到观测的 22,875/22,875 行，事件 ID、书商、选项、价格全部复现 | 33 个均至少一拍的开球完全吻合；2 场另有小幅漂移，各拍均在 20 分钟内。以当前其他来源别名归一化，两队同向精确匹配 26/33，未见主客倒置。余 7 场别名证据不足，26 场更早绑定缺少本次原文复核。全表 30,753 行中 7,878 行无观测链接 |
| PropLine | 521 次观测、497 份不同原文；原始 321 个事件，310 个可解析价格；16 个绑定均可找到同刻开球，2,301/2,301 条价格可复现 | 两队均能由其他来源别名匹配的 11/16；发现 **1 场确定错配**，直接污染 135 条价格。其余仅有关键词差异的记录未据此判错 |
| 源 B（okooo 变化页） | 2,745 行、8 个 mid、17 个 pid，采集 09-21 至 09-25。逐个比对现库及三份历史备份中 `pool_matches.source_match_id`，8 个 mid 均未能直连；`source_match_links` 现存来源仅有 srct | 原始变化表的键是 mid/pid/变价记录，不含 fixture。采集器明确将 mid↔fixture 绑定留在消费侧；历史有变化记录不能推出这 8 场的规范身份。当前直接可对账 fixture 为 0；未定位到含双方球队的相应源 B 原档。[源 B 采集及 ID 范围](../../../apps/backend/src/goalx_backend/data/ingest/srcb.py) |

原文仍有可追查的缺链。把赛前已经出现在原文的报价事件与**今日**未绑定该源的 fixture 作保守匹配，要求同联赛、开球误差≤20分钟、两队名字分别命中非本源当前别名（去音标、忽略大小写及标点）。Odds API 有 41 个 fixture、PropLine 有 37 个满足，例如 Odds API 未链的埃弗顿–伊普斯维奇（fixture 92，源事件 `88519a51012811476c9b4724eafc96c5`）两队和开球完全相同。异源别名可能晚于原始观测才建成，部分欧洲赛事也可能先于竞彩场入库；这些是**离线补证候选**，不能归为当班采集失败，也不能自动合并。

### 确认错配：摩纳哥–欧塞尔读到了朗斯–图卢兹的价格

- 竞彩 `2042923`（fixture 722）有 126 次官方观测、79 份不同原文，确认主客为摩纳哥、欧塞尔，开球为北京时间 11-22 03:45。主库却挂了 PropLine 的 `683463`。82 份 PropLine 原文中该 ID 始终表示 Racing Club de Lens 对 Toulouse FC，主客队 ID 稳定为 `espn.soccer:175/179`。其中可直接看到真正的摩纳哥场 `683467`（AS Monaco–AJ Auxerre）与另外三场在同联赛、同分钟开赛。
- 首次写价的观测 1734（11-20 03:30 UTC，原文 SHA-256 `cd8163de42ebcf29de84ed0bef1e47c749c0747d7e5755a72d1a7bc9d085727d`）含四个同刻事件。真正的 `683467` 给出的 outcome 名为 Monaco、Auxerre 和 Draw，事件队名却是 AS Monaco、AJ Auxerre。现解析器无法确认两侧，因而剔除整场。同刻四场经 `parse_events` 后只剩可以解码报价的朗斯场。`join_fixtures` 仅在双方都有它认可的英语别名时强制名字匹配，冷启动允许时间窗唯一候选入库。该别名查询只访问 odds_api/propline 来源，既有 manual/srct_en 不参与这一分支；当时别名精确内容缺少独立版本快照。[选项映射与候选集顺序](../../../apps/backend/src/goalx_backend/data/ingest/propline.py) · [使用的别名来源](../../../apps/backend/src/goalx_backend/modelling/team_align.py)
- 核实影响为 fixture 722 下 **45 次观测、135 条 `propline:pinnacle` 价格**，以及两条污染的 `team_aliases`（摩纳哥队 ID 129 → Racing Club de Lens；欧塞尔队 ID 402 → Toulouse FC）。最新观测 2123 存主/平/客 2.08/3.90/3.40，均系朗斯场。至截点该场的 `bet_legs`、`track2_snapshots`、`market_baseline_snapshots`、`frozen_decisions` 均为 0；`price_deviation_ledger` 3 行为竞彩价、sharp 锚均空，不能由错价行推断已经下单或影响收益。该场模型/报价研究须排除受污染身份和价格，恢复需同时核对事件身份、历史行情和别名。

### 赔率的源时间与本机观察

- **The Odds API** 的 30,753 行 `source_updated_at` 全空。逐条核对有原文的 22,875 行，每行对应的书商都有 `bookmaker.last_update` 且其 h2h 对象也有 `last_update`，事件顶层却没有。当前解析只读事件顶层，造成**已采时间字段在规范表丢失**。例如观测 12 的 winamax_de 原始书商时刻 09-17 10:59:09 UTC、本机 11:00:05。其余 7,878 条缺观测链接，本次未能对它们还原书商钟。
- **PropLine** 的 66 条未来源时钟行都来自观测 303（西雅图–皇家盐湖城，fixture 146），覆盖 22 家书商×3 项。比赛开球 09-24 01:30 UTC；批次 `observed_at` 02:00:13，事件 `last_update` 取整后 02:00:53，比登记观察晚 40 秒，而原文登记与入库为 02:01:15。采集循环将同一批 `moment` 传给各请求，且每家书商沿用事件更新时间，所以记录不是逐请求完成时钟、也不是逐书商价格变更时钟。该批确实已经开球，不得用作赛前观测。Odds API 中亦有 6 场共 495 条带观测的赛中/赛后价格，回测需按开球过滤。

复测路径：先查 `fixtures.*_event_id`、`team_aliases` 与 `match_codes`，对每条报价联 `quote_observations` 的 `raw_ref`，按源事件 ID 从原文取 `sport_key, home_team, away_team, commence_time, bookmakers`。将事件身份（队名、时刻）、选项价格和书商自身更新时间分别核对。错配案例可使用观测 1732（竞彩）及 1734（PropLine，同一场次首次挂价）；仅按赔率数值或联赛/分钟做对账会漏掉这次跨场污染。

## 复测

在含真实数据的主 checkout 执行。SQLite 使用 `mode=ro` 并在同一读事务查询。不要用开发机时间或文件修改时间替代源页发布时间。

```sql
-- data/goalx-research.db：持久桥的真实输入水位、失败分类与比分交叉。
SELECT last_build_at, json_extract(stats,'$.jc_rows') FROM jc_srct_identity_state;
SELECT status, cause, score_check, count(*) FROM jc_srct_identity GROUP BY 1,2,3;

-- data/goalx.db：存在报价不保证能追溯其观察。
SELECT market_code, count(*), count(DISTINCT fixture_id) AS all_games,
       count(DISTINCT CASE WHEN observed_at IS NOT NULL AND observation_id IS NOT NULL
                           THEN fixture_id END) AS observable_games
FROM odds_snapshots WHERE source='sporttery' GROUP BY 1;

SELECT s.market_code, count(DISTINCT s.fixture_id), min(s.observed_at)
FROM sale_statuses s WHERE s.market_code IN ('hhad','hafu') GROUP BY 1;
SELECT p.market_code,j.key,count(*),min(p.period_no),max(p.period_no)
FROM pool_periods p JOIN pool_states s ON s.pool_period_id=p.id,
     json_each(s.prize_tiers) j GROUP BY 1,2;
SELECT p.period_no,p.sales_deadline,s.published_at
FROM pool_periods p JOIN pool_states s ON s.pool_period_id=p.id
WHERE p.market_code='htft6' AND s.published_at<=p.sales_deadline;
```

- **当前桥差额**。将 `bronze/jc/sp_history.ndjson.gz` 按 `sid` 取最新响应，依据 `jc_srct_identity.load_jc_face` 对 `leagueAbbName`、最后变价日期、双方 ID 的校验筛出圈内比赛 ID 集合，与研究库 `SELECT jc_match_id FROM jc_srct_identity` 比较。对每条最新响应读取各玩法 `…List` 的 `updateDate`，与 Silver 中 `SELECT DISTINCT playtype, match_id` 做差集和日期核验。[身份投影](../../../apps/backend/src/goalx_backend/data/jc_srct_identity.py)
- **历史真实观测**。选取 `quote_observations` 内 `source='sporttery' AND observed_at<'2026-11-10T02:00:02+00:00'`。按 `raw_ref` 找 `data/observations/` 下 gzip，核验解压 SHA-256，调用 `parse_matches`。每个市场取市场块显式 `single` 或同玩法 `poolList.single`，匹配完整赔率、`sellStatus`、上述时钟。按 JC ID 去重，再与 `match_codes` 唯一映射核对。[官方解析器](../../../apps/backend/src/goalx_backend/data/ingest/sporttery.py) · [名义停售时钟](../../../apps/backend/src/goalx_backend/evaluation/replay_clock.py)
- **期号核对**。离线读取 `.scratch/edge-deep-20261113/research/b-line/cache/<期号>.json` 中的 `value`。先验 `lotteryGameNum` 和 `lotteryDrawNum`，再比较 `lotteryDrawTime`、`lotterySaleEndtime` 与奖级。审计旧修正可运行 `git show 638a62fa -- apps/backend/src/goalx_backend/data/ingest/zucai_official.py`。本次未向供应商发起请求，未修改数据库。
