# 策略研究字段字典

2026-11-21 本机只读盘点。研究者选字段时，先确定目标场次、玩法和决策时点，再看相应字段在这个交集里的非空场数。下表是数据供给；模型效果、下注资格与成交需要各自的验证。原始赔率、逐场数据与球员名单保存在本地 CorpusStore。

**质量复核**：Gold 中已定位到 427 场可用唯一正确对阵反证的 Understat xG 错配。另有四场 fdhist 技统错配。含滚动 xG、射门与半场等特征的策略应先核身份再使用。首发、伤停、Elo 和 HHAD 的实际时点与缺口见[特征加工审计](audit-features.md)。

## 一、比赛级 Gold 的 97 个字段

分母固定为 `gold/goalx/match_features/all/data.parquet` 的 **49,239 个不同 sid**。本版 2026-11-21 08:46 北京时间构建，样本开球从 2016-01-01 23:00 至 2026-11-10 02:00，北京墙钟，实有 14 项赛事。非空以 Parquet 列统计计，零值也计入。同一行并列的字段按名字顺序给出计数；写“各”的数适用于每列。字段含义、筛选条件与符号取自构建器。[Gold 构建与模式](../../../apps/backend/src/goalx_backend/data/gold.py) · [fdhist 解析](../../../apps/backend/src/goalx_backend/data/ingest/fdhist.py) · [时代与质量说明](../../adr/0007-euro-close-proxy-backtest-baseline.md)

| 精确字段名 | 含义与来源 | 非空场数 | 最早合理用途及限制 |
|---|---|---:|---|
| `sid`、`league`、`season`、`home`、`away`、`stage` | 源 T 比赛身份、赛事、赛季、主客队与阶段（联赛、欧战资格赛或正赛） | 各 49,239 | 分组、桥接和分层；历史终版赛程的赛前版本须另核 |
| `kickoff` | 开球北京墙钟，无时区时间戳 | 49,239 | 与 UTC 来源连接时显式换时区；历史改期另核 |
| `era` | 基准取价时代，psc_proxy 34,440 场、trajectory 14,799 场 | 49,239 | 条件分层，可跨时代并存多种价格源 |
| `admin_excluded` | 已识别的行政判赛标记，true 8 场 | 49,239 | 训练和评估的样本卫生筛选 |
| `pit_max_ms` | 轨迹收盘、1h/24h 切片所用最大源页时间，epoch 毫秒 | 49,227 | 构建器断言 ≤ 开球，仅覆盖这几类价格的源时点 |
| `version` | Gold 模式版本 gold_features_v2 | 49,239 | 复现和校验 |
| `home_goals`、`away_goals` | 源 T 主、客全场进球 | 各 49,239 | 当场赛后标签；DC 等可用已结束的往场训练 |
| `elo_home_pre`、`elo_away_pre` | elo_self 根据历史赛果重建的主客赛前 Elo | 各 48,561 | 实力模型、GBM 的 elo_diff，缺任一侧则差值缺失 |
| `xg_home`、`xg_away`、`xg_source` | 当场主客 xG 以及取值源（Understat 15,575 场，源 T 4,274 场） | 各 19,849 | 赛后标签。Understat 至少 427 场有唯一对阵反证，核准身份后再滚动 |
| `psc_home`、`psc_draw`、`psc_away` | fdhist 的 Pinnacle 收盘主胜、平、客胜十进制价 | 各 35,310 | 收盘代理基准；早决策禁用，2025-07 后有上游陈旧风险 |
| `psh_home`、`psh_draw`、`psh_away` | fdhist 的 Pinnacle 早期主胜、平、客胜十进制价 | 各 35,201 | 早盘分析；CSV 缺逐笔发布和本地观察时间 |
| `avgc_home`、`avgc_draw`、`avgc_away` | fdhist 跨书商平均收盘三价，非去水概率 | 各 26,012 | 收盘代理、概率基准；另记录去水方法 |
| `fd_avg_ou_over`、`fd_avg_ou_under` | fdhist 总进球 2.5，早期平均大/小十进制价 | 各 26,010 | 开盘端点比较；缺决策时可见证据 |
| `fd_avgc_ou_over`、`fd_avgc_ou_under` | fdhist 总进球 2.5，平均收盘大/小十进制价 | 各 26,012 | 收盘比较 |
| `fd_ah_line`、`fd_avg_ah_home`、`fd_avg_ah_away` | fdhist 早期主队让球线与主客平均十进制价 | 26,004 / 26,010 / 26,010 | 亚盘端点比较；先核来源的让球正负约定 |
| `fd_ahc_line`、`fd_avgc_ah_home`、`fd_avgc_ah_away` | fdhist 收盘主队让球线与主客平均十进制价 | 26,011 / 26,012 / 26,012 | 收盘比较；前向回放从事件流档位取价 |
| `fd_hthg`、`fd_htag`、`fd_htr` | fdhist 半场主客进球、半场主胜/平/客胜结果 | 各 38,384 | 至少半场后可知；终版 CSV 作标签或前场滚动 |
| `fd_referee` | fdhist 赛后比赛记录的裁判姓名 | 11,671 | 裁判偏向研究；当场赛前采用需另证任命时间 |
| `fd_shots_home`、`fd_shots_away` | fdhist 主客射门总数 | 各 37,228 | 当场赛后；历史场进 GBM 滚动窗 |
| `fd_sot_home`、`fd_sot_away` | fdhist 主客射正总数 | 各 37,228 | 当场赛后；历史场进 GBM 滚动窗 |
| `fd_corners_home`、`fd_corners_away` | fdhist 主客角球 | 各 37,228 | 当场赛后、历史风格 |
| `fd_fouls_home`、`fd_fouls_away` | fdhist 主客犯规 | 各 36,748 | 当场赛后、纪律研究 |
| `fd_yellow_home`、`fd_yellow_away` | fdhist 主客黄牌 | 各 37,229 | 当场赛后、纪律研究 |
| `fd_red_home`、`fd_red_away` | fdhist 主客红牌 | 37,229 / 37,228 | 当场赛后、纪律研究 |
| `close1x2_books` | 源 T 逐书最后一笔三价均 >1、参与 Shin 去水的书商数 | 43,749 | 开球时点，可做样本质量筛选 |
| `close1x2_h`、`close1x2_d`、`close1x2_a` | 源 T 1x2 锚 cid177 末笔原始主/平/客十进制价 | 各 43,695 | 源页时点 ≤ 开球；收盘对照 |
| `close1x2_cons_h`、`close1x2_cons_d`、`close1x2_cons_a` | 逐书按最后源页合格价 Shin 去水后的跨书平均主/平/客概率 | 各 43,749 | 开球时的共识基准，早于开球的停售须重切 |
| `q1h1x2_h`、`q1h1x2_d`、`q1h1x2_a` | cid177 主/平/客的开球前 1h 切片 | 各 43,684 | 取 ≤ 指定时点的最后源页价；并列按 source_order |
| `q24h1x2_h`、`q24h1x2_d`、`q24h1x2_a` | cid177 主/平/客的开球前 24h 切片 | 各 43,290 | 同上；无该时点之前的报价则为空 |
| `q1hah_line`、`q1hah_home_water`、`q1hah_away_water` | 亚盘来源空间 cid8，开球前 1h 的盘线与两侧水位 | 各 49,195 | 源页 as-of 比较；水位与十进制价单位须统一 |
| `q24hah_line`、`q24hah_home_water`、`q24hah_away_water` | 同一亚盘锚，开球前 24h 的盘线与两侧水位 | 各 48,845 | 源页 as-of 比较 |
| `ah_n_books`、`ou_n_books` | 源 T 亚盘/大小球，盘1有终盘线的去重书商数 | 49,225 / 49,226 | 终盘面供给，不作为早期书商池 |
| `ah_open_line_med`、`ou_open_line_med` | 有终盘线的书商在盘1的初盘线中位数 | 49,225 / 49,226 | 回顾性开端；使用终盘筛过的书商集合，开盘截断研究需重建 |
| `ah_close_line_med`、`ou_close_line_med` | 盘1终盘线中位数 | 49,225 / 49,226 | 收盘比较，不能用来重放前一日决策 |
| `ah_line_drift`、`ou_line_drift` | 盘1终盘线中位数减初盘线中位数 | 49,225 / 49,226 | 终盘漂移、GBM 回测特征 |
| `ah_close_dispersion`、`ou_close_dispersion` | 盘1各书终盘线的样本标准差 | 49,223 / 49,224 | 终盘书商分歧，需足够书商 |
| `ah_close_home_water_med`、`ah_close_away_water_med` | 亚盘各书终盘主/客水位中位数 | 各 49,225 | 终盘价格基准 |
| `ou_close_over_water_med`、`ou_close_under_water_med` | 大小球各书终盘大/小水位中位数 | 各 49,226 | 终盘价格基准 |
| `ah_anchor_open_line`、`ah_anchor_close_line`、`ah_anchor_drift` | 亚盘 cid8 盘1初盘线、终盘线及终减初 | 各 49,219 | 同属有终盘条件的档案；漂移在终盘后可得 |
| `ah_anchor_close_home_water`、`ah_anchor_close_away_water` | 亚盘 cid8 终盘主客水位 | 各 49,219 | 终盘单书参照 |
| `ah_n_early`、`ah_n_pre`、`ou_n_early`、`ou_n_pre` | 亚盘/大小球标记为 early、pre 且 published_at 严格早于开球的变价事件数 | 各 49,229 | 截至开球的全阶段计数；更早时点按目标时间重新计 |
| `ah_n_inplay`、`ou_n_inplay` | 亚盘/大小球赛中变价事件数，含全程 | 各 49,229 | 赛中/赛后研究；整场最终计数仅适用于回顾 |

## 二、竞彩让球胜平负的独立 Gold

`gold/goalx/jc_hhad_close` 在 11 月 15 日 23:58 北京时间构建。22,442 场占比赛级 Gold 的 **45.58%**。此百分比的分母仍是全部 49,239 个源 T sid，分子为跨源有桥且通过资格检查的场次。桥接接受 tier1/2/4、linked、非取消且比分无冲突的映射，一场只取整数让球及三个十进制赔率均大于 1 的最后一笔。[构建器](../../../apps/backend/src/goalx_backend/data/jc_hhad_features.py) · [单关资格与物化口径](../../../apps/backend/src/goalx_backend/data/jc_hhad_gold.py)

| 精确字段名 | 非空场数 | 含义与使用时点 |
|---|---:|---|
| `sid` | 22,442 | 源 T sid，可精确连接比赛级 Gold |
| `jc_hhad_line` | 22,442 | 竞彩让球胜平负的官方整数线。模型训练和结算要与同一笔三价配对 |
| `jc_hhad_qh`、`jc_hhad_qd`、`jc_hhad_qa` | 各 22,442 | 该笔让胜、让平、让负三项按倒数赔率简单归一，和为 1 |
| `jc_hhad_cover` | 22,442 | 排除让平后的条件概率 qh/(qh+qa) |
| `as_of_ms`、`kickoff_ms` | 各 22,442 | 末笔源价时间、开球时间，前者允许等于后者 |
| `hours_to_stop` | 22,442 | 构建公式为（开球−末笔）小时，实测 0 至 110.948；该列名中的 stop 指向的实际计算终点是开球 |
| `jc_single` | 22,442 | bronze singleList 有 HHAD 单关旗的 225 场为真，缺旗也写 false；静态旗不证明具体决策时刻在售 |

历史按停售时刻研究要从源事件重新截断。11 月 18 日的一份独立装配以“开球前一小时与该销售日 22:00 的较早者”为锚，另要求至少两笔合格竞彩变价，最终得到 24,499 行竞彩面；与亚盘和身份桥相交后只有 18,760 行腿面。这两个分母有不同的构建与准入规则。[停售装配机器账](../edge-correct-20261118/reports/01-faces-audit.json)

## 三、源 T 赛后技统的全部嵌套键

本机 `silver/srct/xg_observation` 共 49,239 个 sid，49,228 场的 `stats` 有元素。该表 11 月 11 日构建，顶层 `has_xg` 为真的 **7,135 场（14.49%）**。下表展开实物中全部 **58 种** `stats[].kind`，保留键的原拼写。计数要求同一元素的 `home_value`、`away_value` 去百分号后均可转数值；显式 0 有效。赛季范围取满足条件的首末季，赛事数为出现过该键的赛事数。同一范围内部分赛季、赛事或场次可能缺失。

输入是终版页中的本场统计。历史进攻/防守、纪律、风格或 xG 模型只可滚动使用早于目标时点的比赛；半场、加时、首末次事件还需限定相应比赛阶段。源把部分统计存为字符串，用原 `kind` 区分单位，缺失键保留未知，例如缺红牌键的场次无法仅凭本表判零。首末事件字段沿用源页定义，赛中模型另需逐事件分钟与实际接收时间。[解析与银层构建](../../../apps/backend/src/goalx_backend/data/ingest/srct_silver.py)

| 嵌套键 | 源页统计名 | 主客双侧数值齐全的场数 | 首末赛季 | 赛事数 |
|---|---|---:|---|---:|
| `ACCURATECROSSES` | 横传 | 4,809 | 2025-26 至 2026-27 | 14 |
| `AERIALDUELS_WON` | 争顶成功 | 7,134 | 2024-25 至 2026-27 | 14 |
| `ASSISTS` | 助攻 | 26,550 | 2015-16 至 2026-27 | 14 |
| `ATTACK` | 进攻 | 48,588 | 2015-16 至 2026-27 | 14 |
| `BIG_CHANCES` | 得分机会 | 11,820 | 2020-21 至 2026-27 | 14 |
| `BIG_CHANCES_MISSED` | 錯失得分機會 | 10,887 | 2020-21 至 2026-27 | 14 |
| `BLOCKED` | 射門被擋 | 41,880 | 2015-16 至 2026-27 | 14 |
| `CLEARANCES` | 解围 | 7,297 | 2023-24 至 2026-27 | 14 |
| `CONTROL_PERCENT` | 控球率 | 49,147 | 2015-16 至 2026-27 | 14 |
| `CORNER` | 角球 | 49,218 | 2015-16 至 2026-27 | 14 |
| `CORNER_OVER` | 角球(加时) | 172 | 2015-16 至 2026-27 | 13 |
| `DANGEROUS_ATTACK` | 危险进攻 | 48,608 | 2015-16 至 2026-27 | 14 |
| `DRIBBLES` | 过人 | 43,548 | 2015-16 至 2026-27 | 14 |
| `DUELS_WON` | 1对1成功 | 11,759 | 2020-21 至 2026-27 | 14 |
| `EXPECTED_GOALS` | 預期進球(xG) | 7,135 | 2024-25 至 2026-27 | 14 |
| `FIRST_CORNER` | 第一个角球 | 27 | 2015-16 至 2025-26 | 4 |
| `FIRST_OFFSIDE` | 第一个越位 | 28 | 2015-16 至 2025-26 | 5 |
| `FIRST_SUBST` | 第一个换人 | 9,803 | 2015-16 至 2026-27 | 7 |
| `FIRST_YELLOW` | 第一张黄牌 | 9,558 | 2015-16 至 2026-27 | 7 |
| `FOULS` | 犯規 | 47,957 | 2015-16 至 2026-27 | 14 |
| `FREEKICT` | 任意球 | 40,836 | 2015-16 至 2026-27 | 14 |
| `GROUNDDUELSWON` | 地面对抗成功 | 7,132 | 2024-25 至 2026-27 | 14 |
| `HALF_CONTROL_PERCENT` | 半场控球率 | 46,336 | 2016-17 至 2026-27 | 14 |
| `HALF_CORNER` | 半场角球 | 48,658 | 2015-16 至 2026-27 | 14 |
| `HEADER` | 头球 | 41,810 | 2015-16 至 2026-27 | 14 |
| `HEADER_SUCEESS` | 头球成功 | 42,596 | 2015-16 至 2026-27 | 14 |
| `HIT_WOODWORK` | 中柱 | 18,471 | 2015-16 至 2026-27 | 14 |
| `HOLDUP` | 阻截 | 32,949 | 2018-19 至 2026-27 | 14 |
| `KICK_OFF_FIRST` | 先开球 | 19,879 | 2015-16 至 2026-27 | 13 |
| `LAST_CORNER` | 最后一个角球 | 11 | 2015-16 至 2025-26 | 4 |
| `LAST_OFFSIDE` | 最后越位 | 12 | 2015-16 至 2025-26 | 5 |
| `LAST_SUBST` | 最后一个换人 | 9,790 | 2015-16 至 2026-27 | 7 |
| `LAST_YELLOW` | 最后一张黄牌 | 9,505 | 2015-16 至 2026-27 | 7 |
| `LONG_PASS` | 長傳 | 9,837 | 2024-25 至 2026-27 | 14 |
| `OFFSIDE` | 越位 | 45,090 | 2015-16 至 2026-27 | 14 |
| `OFFSIDE_OVER` | 越位(加时) | 26 | 2016-17 至 2026-27 | 2 |
| `OFFTARGET` | 射門不中 | 49,127 | 2015-16 至 2026-27 | 14 |
| `PASSBALL` | 传球 | 43,633 | 2015-16 至 2026-27 | 14 |
| `PASSBALL_SUCCESS_PERCENT` | 传球成功率 | 42,531 | 2015-16 至 2026-27 | 14 |
| `RED` | 紅牌 | 8,378 | 2015-16 至 2026-27 | 14 |
| `SAVE` | 救球 | 48,256 | 2015-16 至 2026-27 | 14 |
| `SHOOT` | 射門 | 49,188 | 2015-16 至 2026-27 | 14 |
| `SHOOT_INSIDE` | 禁区内射球 | 12,061 | 2020-21 至 2026-27 | 14 |
| `SHOOT_OUTSIDE` | 禁区外射球 | 12,058 | 2020-21 至 2026-27 | 14 |
| `STEAL_SUCCESS` | 成功抢断 | 31,983 | 2018-19 至 2026-27 | 14 |
| `SUBST` | 换人 | 10,393 | 2015-16 至 2026-27 | 7 |
| `SUBST_OVER` | 换人(加时) | 20 | 2015-16 至 2025-26 | 5 |
| `SUCCESS_CROSS` | 成功传中 | 7,811 | 2024-25 至 2026-27 | 14 |
| `TACKLE` | 鏟球 | 43,550 | 2015-16 至 2026-27 | 14 |
| `TARGET` | 射正 | 49,156 | 2015-16 至 2026-27 | 14 |
| `THROWINS` | 界外球 | 42,799 | 2015-16 至 2026-27 | 14 |
| `TIOBX` | 对方禁区触球 | 7,135 | 2024-25 至 2026-27 | 14 |
| `XGNON_PENAlTY` | 非点球预期进球 | 6,415 | 2024-25 至 2026-27 | 14 |
| `XGOPEN_PlAY` | 运动战预期进球 | 6,413 | 2024-25 至 2026-27 | 14 |
| `XGOT` | 射正預期進球 | 7,133 | 2024-25 至 2026-27 | 14 |
| `XGSET_PlAY` | 定位球預期進球 | 6,392 | 2024-25 至 2026-27 | 14 |
| `YELLOW` | 黃牌 | 47,580 | 2015-16 至 2026-27 | 14 |
| `YELLOW_OVER` | 黄牌(加时) | 88 | 2015-16 至 2026-27 | 2 |

## 四、基本面、人物、情报与研究库

表中的“当前”指本次直查主检出 `data/goalx.db`、`data/goalx-research.db` 与本机 CorpusStore。表中注明日期的历史研究可用冻结范围与报告逐项对照。研究库的表即便同名、同模式，换路径也可能成为空表。数据库生产表的列类型、唯一键另见[运行库字典](../../db-and-domains.md)。

| 研究维度与字段 | 观察单位及实物覆盖 | 如何用于模型 |
|---|---|---|
| Understat 强弱与赛前累计。主客 `xg_*`、`npxg_*`、`prior_npxg_*`、`prior_npxga_*`、`prior_matches_*`、`forecast_w/d/l` | 主库 `understat_matches` 含五大联赛共 23,442 条比赛记录，22,020 场已赛，22,020 条 `npxg_home` 非空；2014-08 起。排期含未来场次。Gold 只接进可配对的 Understat xG 15,575 场 | 当场实际 xG、npxG 和已赛记录所带 W/D/L 预测不可直接用于早盘；按联赛和球队，仅以前一比赛日及更早数据构造 prior，检查 `prior_matches_*` 确定暴露量。[Understat 解析](../../../apps/backend/src/goalx_backend/data/ingest/understat.py) |
| 历史评级与概率。SPI 的 `spi1/2`、`prob1,prob2,probtie`、`proj_score1/2`、`xg1/2`、`nsxg1/2`、`adj_score1/2`；Elo 自算与 ClubElo 外部表 | Silver `538/spi_matches` 冻结于 2023-06-25，30,010 场，20,724 场有 xG；`elo/elo_self` 48,561 场。主库 `elo_ratings` 当前 0 行 | SPI 预测与赛后指标分列；终版存档的历史预测缺本机当时报价或历史版本保证。Elo 建模取赛前值，注明自算参数和版本。[存储约定](../../adr/0011-corpusstore-data-v2.md) |
| 场馆、天气、温度、裁判。`venue/weather/temperature/referee` | 源 T Silver `match_detail` 48,561 场；非空且去空串分别 45,089 / 43,832 / 43,829 / 0。另一来源 fdhist 的 Gold 裁判 11,671 场 | 天气、气温是比赛页面记录；做赛前天气信号需要当时预报及时间戳。裁判效应可按历史执法统计，按赛前任命证据连接当场 |
| 阵型、首发与替补。`home/away_formation`、`home/away_starters`、`home/away_bench`，bronze 球员 `pid/name/num/captain` | Silver `match_detail` 双方各 33,232 场有阵型，双方首发数各有 21,804 场大于零，其中恰好 11+11 为 19,044 场；双方替补数各 31,988 场大于零。该 Silver 水位 10 月 7 日，仅存计数；逐人名单读 bronze。前向专档 `bronze/srct/match_detail_prematch.ndjson.gz` 实有 103 拍/37 场，50 拍/31 场有 11+11，11 月 11 日至 21 日（北京时间） | 成员重合、轮换、首发身份与位置。用抓到 11+11 当拍的 `fetched_at` 和实际停售比，事后终版只可作事实标签。早版“验证窗零供给”已被回补覆盖，11 月 20 日英伦 XI、桥、时点和积分榜四项相交为搜索/验证/确认 1,324/314/340 场。[赛前拍定义](../../../apps/backend/src/goalx_backend/data/ingest/srct_prematch.py) · [已复核的重建交集](../edge-correct-20261118/reports/11-rotation-restore.md) |
| 球员身价、出场、转会及球员桥。`market_value_in_eur`、`date`、`minutes_played/goals/assists/yellow_cards/red_cards`、`position/team_captain`、`transfer_fee`、`srct_pid/tm_player_id/dob_verified` | 主检出研究库 `tm_snap_player_valuations/tm_snap_appearances/tm_snap_game_lineups/tm_snap_transfers/tm_player_links` 各 0 行。11 月 15 日另一个冻结工作树有估值 656,301 条、出场 1,894,350 条、阵容 3,179,016 条、身份桥 12,343 人；比赛、首发、桥、市场共识相交后 11,017 场 | 球员估值取决策前最近日期，分钟、疲劳和技术统计仅取已完成往场；历史 XI 还需公告时点。引用该研究须显式给研究库路径与快照指纹。[快照与分母审计](../feature-mining-20261115/reports/24-e57-replay.md) |
| 伤停、存疑及停赛。两队球员名、位置、类别、伤因、缺席场次、起止日；`source/collector/collected_at/raw_hash` | 主库 `intel_observations` 全类 923 条/520 场；其中新浪伤停 841 条/519 场（09-20 至 11-20 UTC）、澳客 13 条/12 场（09-19 至 09-24 UTC），跨源场次不可相加 | 供情报轨、伤停和阵容冲击研究；须逐条检查 `collected_at`、目标 fixture、当场截至决策的在售信息，缺报告不能当全员健康。[新浪字段](../../../apps/backend/src/goalx_backend/llm/sina_intel.py) · [澳客解析](../../../apps/backend/src/goalx_backend/llm/okooo_formation.py) |
| 教练及球队风格。`date_from/date_to/role/games`、`incoming/outgoing_coach` 与代理教练标记、`family/n_matches/n_known`、`top_flight_streak/points_pct_l5/tier1_titles/major_honours` | 主库 TM 任期 10,962 段、204 俱乐部、4,978 位教练，源 T 652 段，换帅事件 1,457，阵型族 1,250、球队底蕴 2,253 行。源 T 详情主/客教练非空 7,976/7,968 场 | 任期/换帅、阵型、球队历史分层。已经结束任期的终止日及最终总场数、全季阵型出现频率等不能直接用于任中回放；按比赛时点截断、验证俱乐部桥。[教练身份与取时审计](../edge-frontier-20261113/reports/03-coach-face.md) · [阵型](../../../apps/backend/src/goalx_backend/data/formations.py) · [底蕴](../../../apps/backend/src/goalx_backend/data/pedigree.py) |
| 积分榜、争冠和保级。`pts_home_pre/pts_away_pre/pts_total_pre/played_pre/rank_total_pre/tie_flag/matchday_index`；扩展研究有 `home/away_title_gap`、`bottom_gap`、`rank_from_bottom` | 主库 `prematch_standings` 71,352 队场、35,676 场、10 项赛事、2016-17 至 2026-27。源 T `match_analysis` 双侧积分榜源数组仅各 12,526 场大于零 | 主库以开球前 12 小时之前的已结算赛果逐场重建，区分同分名次、被隔离的联赛季和无交叉校验格。战意、目标距离及存活条件按联赛规则推，确认季末终端。[积分榜口径](../../../apps/backend/src/goalx_backend/data/prematch_standings.py) |
| 赛程密度、间隔与下一对手。`matches_prev_7d/14d/21d`、`days_since_prev`、`next_days_gap`、`next_opponent_elo_now`、`next_pairing_pit_safe`；Silver `future_home/away`、`next_home/away_gap_days` | 主检出研究库 `decade_match_context/decade_team_schedule` 都为 0 行；11 月 15 日独立历史快照为 49,239 场/98,478 队场。Silver 的后续赛程条目数 >0 主/客为 47,244/47,248 场，下一场间隔天数非空各 47,244 场 | 历史工作负荷可按目标时点构造，杯赛淘汰后的实际对手含未来信息；使用 `next_pairing_pit_safe` 并核对当时已发布的赛程版本。[赛程构建](../../../apps/backend/src/goalx_backend/data/decade_context.py) · [独立快照](../feature-mining-20261115/reports/25-e58-dissection.md) |
| 源 T 分析页及详情页的其他内容。`recent_home/away`、`recent_home/away_split`、`h2h`、`odds_compare_asian/eu`、`tech_rows/events` | Silver 分析页同一分母 48,561；相应条目数 >0 的主客近期各 48,560、主客拆分各 48,559、交锋 46,001、两种比价各 48,561。详情页有技统 37,932、有事件 37,922。Silver 保存数组长度，详情需回溯带 sid 和采集时间的 bronze | 近期战绩、交锋、事件、赛程和市场对比的原料；重新锚定历史比赛，检查终版是否已混入赛后数据。[源端数据与入库](../../data-flow.md) |
| 新闻事件及前向版本。`article_sid/sid/event_type/side/player/subtype/novelty/evidence_quote/confidence/pit_group/model/version`；文章 `webPublicationDate/lastModified` 与信封 `fetched_at` | Guardian Silver 只覆盖英超 2024-25 与 2025-26：1,011 事件/273 场/430 篇；`player` 非空 877，`subtype` 613。终版修改早于开球的 strict_pit 913 事件/254 场、unproven 98 事件/38 场，两组可能同场。前向独立 Bronze 240 拍/195 篇（11 月 10–20 日 UTC） | 伤停、停赛、换帅、轮换提示和 other。历史 strict_pit 的标准是文章版本修改早于开球；若目标是更早的停售，还需用该时刻重新比较。如果要求证明本机当时已见，还需核前向信封。[历史事件版本门](../../../apps/backend/src/goalx_backend/data/ingest/guardian_silver.py) · [前向采集门](../../../apps/backend/src/goalx_backend/data/ingest/news_pit.py) |
| 逐书对齐、逐场身份桥、前向可购样本。`bookmaker_id/odds_home/draw/away/published_at/observed_at`、`tier/status/score_check`、`target_instant/captured_at/late_flag/purchasable/jc_age_seconds` | 主检出研究库 `book_close_alignment` 0 行，`jc_srct_identity` 32,648 行（含未通过筛选行）；11 月 15 日冻结独立对齐件 8,470,926 行。运行库 `track2_snapshots` 有 149 拍/110 场，`purchasable=1` 有 116 拍 | 单书分歧、CLV、价差或交易候选的交集。收盘表只有收盘锚。历史“最后可见记录价”按源页发布时刻，若要重放本机实际可见则取当时已到的 bronze 信封；可购须再验玩法资格与报价新鲜度。[逐书历史规模](../feature-mining-20261115/reports/24-e57-replay.md) · [时点重放](../../../apps/backend/src/goalx_backend/data/ingest/srct_asof.py) |

## 五、模型读取哪些特征

| 模型或研究问题 | 实际字段与读取方式 | 对应分母及研究边界 |
|---|---|---|
| 比分矩阵、Dixon–Coles、xG 混合 | 目标赛前已结束的历史主客进球、时间衰减权重、球队身份；有独立 xG 模型时融合两张比分矩阵 | 拟合时记录赛季、窗口、映射与历史对手。同场 xG 是最终观测，只允许进入后续比赛历史。具体派生玩法还须有相应标签，例如半全场依赖半场结果。[DC](../../../apps/backend/src/goalx_backend/modelling/dc_model.py) · [预报与融合](../../../apps/backend/src/goalx_backend/modelling/forecast.py) |
| 回测 GBM 胜平负 | 19 个默认标量。9 个强弱/滚动差 `elo_diff,xg_for_diff,xg_against_diff,shots_for_diff,shots_against_diff,sot_for_diff,sot_against_diff,goal_diff_diff,points_diff`；3 个市场公允概率 `fair_h,fair_d,fair_a`；7 个市场特征 `ah_line_drift,ou_line_drift,ah_phase_pre,late_move_h,late_move24_h,ah_home_water,ou_over_water`。开启 JC 配置时另加第二节的 5 列 | 默认滚动窗 10 场，xG 每侧至少 3 个有效样本，同开球批先快照再统一吸收赛果。缺值交给 GBM；含收盘输入的实验面要改做早截断时须重建特征。[滚动构建](../../../apps/backend/src/goalx_backend/modelling/lag_features.py) · [模型列白名单](../../../apps/backend/src/goalx_backend/modelling/gbm_model.py) |
| 队强变化、结果意外与对手调整 | `surprise_diff_hl6/hl10/hl20/season` 追踪实际积分和赛前期望的偏差；`npxg_adj_for_short_diff/npxg_adj_against_short_diff/npxg_adj_for_long_diff/npxg_adj_against_long_diff` 为主客双方对手校正后 npxG 进攻/防守差 | 结果意外所需历史锚不足会退回零，对手调整输入无覆盖留空。英伦报告中的 2022-23 至 2023-24 验证窗 2,249 场中 ② 短窗可派 2,220、置零 29，③a 短层可派 1,041、留空 1,208。按联赛、时代检查可派分母。[派生定义](../../../apps/backend/src/goalx_backend/modelling/edge_features.py) · [分窗覆盖](../edge-research-20261112/reports/10-feature-surface-1.md) |
| 竞彩、亚洲盘、大小球价格结构 | 竞彩主平客或让球三向价格与整数线、海外 1x2 与 AH/OU 的指定书商/盘线/方向，按目标时点逐书截断和去水 | 同名赔率要对玩法、半全场、线、是否含加时、样本选择与结算逐项对齐。主队平手、整数走盘和半输赢不能与普通二项直接共用标签。[让球研究输入](../../../apps/backend/src/goalx_backend/modelling/hhad_arms.py) · [停售装配审计](../edge-correct-20261118/reports/01-faces-audit.json) |
| 文本情报、阵容、轮换 | 使用经核实版本的文章、伤停、当拍 XI；为每条判断保留来源、文证、发表/修改/采集时间、对应 fixture 与发布侧别 | 唯有相关报告进样本后才能讨论“有消息/无消息”，球员覆盖要同时满足来源、识别、身份桥、比赛时间、决策前可见。按验证窗列覆盖；历史终版、前向专拍及研究推定公布窗各用独立证据。[情报采集](../../../apps/backend/src/goalx_backend/llm/collect.py) |
| 传统足彩参与份额、票面与奖金 | `public_shares` 的 `pool_period_id/match_seq/selection_code/share/origin/source/captured_at` 供人群选择研究，运行库本次有 849 行；期次、开奖、销量、注数和奖级用于赛后回放 | 份额先按真实采集或代理来源拆分，必须与同一期对阵和停售时点连接。赛后奖池公告不作该期赛前特征。玩法和结算数据详见同目录盘口专题。[运行库表定义](../../db-and-domains.md) |

## 六、复查方法

从主检出运行以下只读示例。DuckDB 连接内存，Parquet 仅读。把目标赛季、赛事和决策时点放入分母后重新统计，尤其注意 NULL、空字符串、数值 0 以及双侧都满足与分别满足的区别。

```python
from pathlib import Path
import duckdb
import pyarrow.parquet as pq

corpus = Path.home() / "goalx-data"
gold = pq.ParquetFile(corpus / "gold/goalx/match_features/all/data.parquet")
for i, name in enumerate(gold.schema_arrow.names):
    groups = [gold.metadata.row_group(g) for g in range(gold.num_row_groups)]
    print(name, sum(g.num_rows - g.column(i).statistics.null_count for g in groups))

con = duckdb.connect()
stats = str(corpus / "silver/srct/xg_observation/**/*.parquet")
print(con.execute("""
    SELECT u.kind, min(u.name), count(DISTINCT f.sid),
           min(f.season), max(f.season), count(DISTINCT f.competition)
    FROM read_parquet(?, hive_partitioning=true) f, unnest(f.stats) t(u)
    WHERE try_cast(replace(u.home_value, '%', '') AS double) IS NOT NULL
      AND try_cast(replace(u.away_value, '%', '') AS double) IS NOT NULL
    GROUP BY u.kind ORDER BY u.kind
""", [stats]).fetchall())
```

例如要确认某份研究快照有无实际球员、赛程、逐书物化行，可先在相应检出运行 `sqlite3 -readonly data/goalx-research.db`，然后执行以下查询。先核数据库文件、物化日期与构建摘要，再比对历史报告。

```sql
SELECT count(*) FROM tm_snap_player_valuations
UNION ALL SELECT count(*) FROM tm_snap_appearances
UNION ALL SELECT count(*) FROM tm_snap_game_lineups
UNION ALL SELECT count(*) FROM tm_player_links
UNION ALL SELECT count(*) FROM decade_match_context
UNION ALL SELECT count(*) FROM decade_team_schedule
UNION ALL SELECT count(*) FROM book_close_alignment;
```
