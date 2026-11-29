# GoalX 量化数据的行业参照

核验于 2026-11-28（北京时间）。下列资料分别说明时点版本、盘口、官方销售和足球技战术数据如何记录。每项验收取决于模型使用的赛事、赛季、决策时刻及所需字段。GoalX 的实有数据入口见[覆盖目录](README.md)及[子特征和模型用途](features.md)。

## 一、时点资格、版本与复算

| 一手资料说明的做法 | GoalX 可查的字段和验收条件 |
|---|---|
| Feast 以训练样本自身的时点向前查有效特征。默认只筛事件时间，同一事件的事后修订仍可能被选中。其文档示例另用创建时间约束可用版本。[Feast 时点连接](https://github.com/feast-dev/feast/blob/master/docs/getting-started/concepts/point-in-time-joins.md) | 将比赛或行情的业务时间、源端发布时间、原件抓取时间和策略读面发布时间分开。对前向样本，按决策时点检查读面已发布、身份版本已生效、报价仍在适用窗口。读到时间有证据时单独记录。报价版本、身份版本和销售状态使用同一个决策截止。 |
| ALFRED 保留观察值的历史修订，允许查询指定日期所知版本。Iceberg 表规格以快照 ID、时间和文件清单描述一版输入集合。[ALFRED 实时期间](https://fred.stlouisfed.org/docs/api/fred/realtime_period.html) · [Iceberg 快照规格](https://iceberg.apache.org/spec/#snapshots) | 沿用现有存储记录天然键、源版本/更正序号、原件哈希、身份证据及生效时刻、所用 Bronze/Silver/Gold 发布 ID 与文件指纹。发布完成时间另存。回读原决策时锁定这些版本，复算逐键核对准入原因和数值。另列按源发布时间的历史研究复算，便于评估源端曾提供的样本。 |
| 官方赛制可以改期或恢复中断赛事。欧冠规则分别规定改期和中断续赛。[UEFA 第 27 条](https://documents.uefa.com/r/Regulations-of-the-UEFA-Champions-League-2026/27/Article-27-Rescheduling-of-matches-Online) · [UEFA 第 28 条](https://documents.uefa.com/r/Regulations-of-the-UEFA-Champions-League-2026/27/Article-28-Completion-of-suspended-matches-Online) | 保留原、现计划开球、实际开球、赛程状态及变更证据。跨源配对核对赛事、阶段、双侧球队、方向及开球版本。已证改期沿用能核实的稳定 ID。赛果区分比赛比分、常规时间/加时口径、官方判赛和销售方正式结算版本。 |

覆盖统计按源 T 原始比赛、体彩官方销售单元、截止前可用单元保留各自分母。名单和盘口按比赛或比赛×玩法计。历史版本化天气看球场×有效时间×预报版本，传统足彩看期次×玩法及逐腿。模型用到多张表时再计算同截止、同身份的交集。每个比率同时输出期间、赛事、赛季、可用场次、应有数、未知数与更新时间。空值区分未采、已采未加工、来源未覆盖、该字段不适用、晚到和冲突隔离。

## 二、行情、可售和成交

| 量化用途 | 一手口径与项目验收 |
|---|---|
| 历史对照、共识价和 CLV | Football-Data 说明其两套价分别是开市后特定时点采样价和收盘价。GoalX 每条记录带来源、书商、盘口、选项、让球方向、采样类别、时点与价龄。同书、同盘、同选项比较，按研究的实际锚另算覆盖。某市场期末收盘覆盖可用于 CLV 核算，停售策略另取当时官方菜单。[Football-Data 数据说明](https://football-data.co.uk/downloadm.php) |
| 交易所摩擦和容量 | Betfair 历史数据按成交最后价、买卖报价、累计及分价成交量、市场定义和更新粒度分层，流协议另给发布时间及恢复订阅用的令牌。要做交易所容量或填单回放，补市场/选项稳定 ID、双方档位及可用金额、分价累计成交、暂停及变盘状态、序列和断流信息。成交评价另取订单提交、匹配、撤单及费用凭证。源 T 的赔率轨迹可用作价格信号。体彩按它自身的销售和票据证据评价容量。[Betfair 历史包字段](https://support.developer.betfair.com/hc/en-us/articles/360002407812-What-data-packages-are-available) · [Betfair 流协议](https://github.com/betfair/stream-api-sample-code/blob/master/ESASwaggerSchema.json) · [Betfair 匹配说明](https://support.developer.betfair.com/hc/en-us/articles/360017675098-How-do-I-improve-the-chances-of-my-bet-being-matched) |
| 体彩可售整票 | 体彩公开五类玩法。官方让球胜平负规则允许暂停或提前停止特定结果选项和过关组合，正式开奖按玩法和规则判定。GoalX 以官方场次 ID 接同锚玩法、盘线、各选项 SP、单关及过关组合许可、暂停/停售状态和实际观测时间。票据记录生成与购票时刻、选项与组合、倍数、计价、拒绝或接受、规则版本及更正链。营业窗口只用于安排观测及标注保守研究锚。[体彩玩法计算器](https://www.sporttery.cn/jc/jsq/zqspf/index.html) · [体彩让球胜平负规则](https://www.sporttery.cn/help/60334.html?gid=2) · [体彩销售时间](https://www.sporttery.cn/help/143831.html?gid=73) |
| 奖池和税后回款 | 《彩票管理条例》要求期次销售结束后公布销量和开奖结果。研究赛前彩池须另采当时可见的销量/各选项份额或带来源的估计。四部门公告以同一人同一期同游戏归集电脑彩票奖金，并以票内最晚比赛编号日期确定联网单场竞猜期次。整票回测保留票据组、期次、规则生效版本、应付、实际兑付、税费、取消及退款。个体归集可用匿名键。[《彩票管理条例》第 24 条](https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/bgt/art/2023/art_a76abb6a4f7445f883f7d2da0d52607d.html) · [四部门公告 2024 年第 12 号](https://www.sport.gov.cn/jjs/n5032/c28021033/content.html) |

## 三、球队、球员和比赛状态

| 数据层 | 一手口径与项目验收 |
|---|---|
| 球员可用性与身份 | Sportradar 把赛季级缺阵条目中的原因（伤病、停赛等）和状态（缺阵、存疑等）分开，另设逐场阵容。GoalX 可按球员稳定 ID 留来源、可适用的赛事/比赛、原因、状态、消息时刻、获取时刻、修订和证据。形成以赛季或日期为范围的伤停版本后再映射到具体比赛。未覆盖、暂未知和明确可出场分别计。阵容强弱研究再连接当时有效的球队归属、出场分钟和球员估值版本。[缺阵字段](https://developer.sportradar.com/soccer/reference/soccer-season-missing-players) · [逐场阵容接口](https://developer.sportradar.com/soccer/reference/soccer-sport-event-lineups) |
| 预测、已确认及实际阵容 | 欧冠 2026/27 要求最迟开球前 75 分钟提交名单，双方交换时点另规定为不早于开球前 75 分钟，交换后仍允许依规则变更。Sportradar 在具备赛前阵容覆盖的场次区分录入中和确认状态。GoalX 最小记录包括双方 XI、替补、球员 ID 与位置、阵型、预测或确认状态、赛前首次公开/采集/发布、最后修订、实际开球阵容。候选和已确认 XI 可做各自特征，覆盖以策略截止前双方完整且身份可核的场次计。[UEFA 第 55 条](https://documents.uefa.com/r/Regulations-of-the-UEFA-Champions-League-2026/27/Article-55-Match-sheet-Online?contentId=b~7dIlYMpynJEKHkuC5HwQ) · [UEFA 第 56 条](https://documents.uefa.com/r/Regulations-of-the-UEFA-Champions-League-2026/27/Article-56-Player-replacements-and-substitutions-Online?contentId=nLCQR6neZMes37ZVuTgnVg) · [覆盖和确认字段](https://developer.sportradar.com/soccer/reference/soccer-faq) |
| 逐事件及射门质量 | StatsBomb 公开数据分赛事/赛季、比赛、事件及阵容，事件规格包含比赛阶段、时间、事件类型、参与者、控球序列和位置。射门还可带 xG、落点、身体部位和射门瞬间的球员位置。GoalX 优先完整保留逐事件 ID、赛段和顺序、球队及球员、坐标方向、结果、源口径与修订。xG 研究再记录射门级值、供应源/模型版本、点球等定义及有效样本，训练只用目标决策前已结束且可读的比赛数据。赛后比赛合计另用于较低粒度的模型。[StatsBomb 公共目录](https://github.com/hudl/open-data/blob/master/README.md) · [StatsBomb 事件规格](https://raw.githubusercontent.com/statsbomb/open-data/master/doc/StatsBomb%20Open%20Data%20Specification%20v1.1.pdf) |
| 空间上下文及连续追踪 | StatsBomb 的公开 360 只覆盖部分比赛，按事件获得画面内球员位置。Metrica 提供同步事件与追踪的样本。压迫、空跑、空间占用等研究先明确需要事件瞬间还是连续位置，再核可视范围/遮挡、坐标单位及方向、时间同步、球与双方球员的帧覆盖和身份匹配。按比赛及有效事件/帧分别计数。[StatsBomb 360 公开示例](https://blogarchive.statsbomb.com/news/statsbomb-announce-the-release-of-free-statsbomb-360-data-euro-2020-available-now/) · [Metrica 同步样本](https://github.com/metrica-sports/sample-data) |
| 赛前天气 | NOAA GFS 的气象档案分运行批次和预报步长。GoalX 若使用赛前天气，保存球场坐标、预报模型批次、起报和可用时间、预测有效时间与温度/风/降水。赛后实况单列。以比赛开球附近的有效时间取值，再按策略截止限制所用预报版本。[NOAA GFS 档案](https://www.ncei.noaa.gov/products/weather-climate-models/global-forecast) |

扩展数据时，先复算收盘、停售及实际前向样本的三套证据。盘口深度、球员强度、逐事件和追踪分别在依赖该粒度的策略上验收。每项用同一官方母体比较数据可用后的覆盖与时间外表现，保留异常样本及重新运行所需的输入版本。
