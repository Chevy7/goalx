# 源 T 采集、赛事映射与赔率质量审计

**2026-11-21 北京时间。** 想用瑞超做研究，能从本地已保存日页找回 **2,623 个完场 sid** 和比分，目前 Gold 中有 **0 场**。想用源 T 价格回放，09:37 的 Silver 有 **278,704,146 个事件**，其中 **1,262,852 行没有开球时间**。事件到开球的距离、当时本机是否已采到、赛事映射、玩法和价格有效性均会改变样本。本章逐层给出分母。先前[目录与工作簿](README.md)使用了同一天较早的一批文件。

| 优先级 | 已证结果 | 对策略研究的影响 |
| --- | --- | --- |
| 高 | 原始日页使用“瑞典超”，固定采集清单使用“瑞超”，精确字符串筛选排除了全部 2,623 场 | 可从本地日页恢复赛果候选。逐场逐庄历史轨迹与技统需另查来源；不能把 2,623 直接列为可训练场次 |
| 高 | 源页可赛前重建的报价，绝大多数在本机首次可证的时间上属于回填；未知赛事分区缺开球锚 | 研究历史源端价格与前向可交易性分开计数。单场没有锚时不能判为开球前，也不能给出 SaleStop |
| 高 | fdhist 与源 T 的当前比赛身份门为 38,389/38,578；价格门有 7 个选项偏差超过 100% | 命中场要继续检查价龄、选择、盘口与交易时点。联赛总匹配率不能给单场异常免检 |
| 中 | 赔率全量清单固定于 10-24；后续分区增量修改另记账。最新 Silver 哈希已与 08:46 Gold 输入哈希不同 | 指定精确的 Silver/Gold 版本以及各自水位，避免把同日先后两个样本拼成一张已冻结表 |
| 中 | 全量事件键无重复，但欧赔含 3,301 条至少一侧 ≤ 1 的行，亚洲盘有 122 条非正水位、3 条不可解线 | 需要完整、可用于计算的价格时按玩法逐行验证。可保留原始异常供追溯 |

## 瑞超在哪一步消失

从 checkpoint 枚举的 3,976 个日页覆盖 2016-01-01 至 2026-11-19 的全部自然日。本次逐个解压，原字节与 `raw_artifacts.sha256` 对账 **3,976/3,976**。用现有 GB18030 解码器和完赛行解析器查找两个确切标签，早至 2016-04-02，晚至 2026-11-08，967 天有“瑞典超”。从 11-10 至 11-19 的十个日页都在 Bronze，这十天的项目范围内完场列表均为空。[日页解析、过滤、Bronze 写入](../../../apps/backend/src/goalx_backend/data/ingest/srct.py) · [赛事清单](../../../apps/backend/src/goalx_backend/data/leagues.py)

| 层或入口 | 实际计数 | 筛选或证据 |
| --- | ---: | --- |
| Raw 日页已能解析的完赛行 | 瑞典超 2,623 行 / 2,623 sid；瑞超 0 行 | 2016 年 239，2017 至 2025 年每年 240，2026 年 224。按原页业务日年份；此分母独立于瑞典官方赛历 |
| Bronze 日页的最终版本 | 3,976 个不同日页、4,795 个追加版本；上述 2,623 个 sid 在对应日页保留数 **0** | `filter_scope` 做 `m.league in CORPUS_SCOPE`，清单仅有“瑞超”。同一筛选供日页 Bronze 和常规逐场抓取 |
| 源 T 逐场 Raw | 这批 sid 的 match_detail、match_analysis、match_stats、asian_odds、over_down 均为 **0**；odds_1x2d 有 **44** | 44 份均是另一路当期班的 `sid@open` 文件。逐份可解析且带 game 和 game_detail。该路 44 场全标 `league=瑞典超, in_scope=0`，开盘 raw 被保留，常规 Bronze 入口跳过 |
| Silver、Gold、官方历史桥 | 上述 sid 实际赔率事件 0；瑞超完场 Silver 和比赛级 Gold 0；JC 历史桥 2,053 个瑞超 ID 记为 `league_absent` | 官方 ID 与源 T sid 不是同一命名空间。2,053 个官方 ID 和 2,623 个源侧 sid 的可确定匹配交集尚未重新计算 |
| 独立来源 | 538 有瑞超 1,680 个排期、1,538 个有主队比分，历史变价银层有 2,037 个瑞超竞彩 ID，运行库有 16 个瑞超 fixture | 这些是分别实有的来源和分母，可用于独立核查，但都不能替代源 T 同场的赔率轨迹 |

例如 2026-05-17 原页，源 T sid `2912167`，瑞典超、哈马比 4–1 马尔默。解压 SHA-256 为 `a3b74375792ef522239b03a9928150c9563bdcdafb2a48f072137c5d34b1e435`。原页另有“瑞典女超”“瑞典甲”等赛事，前缀匹配会混入其他级别。相邻的人物研究还存在独立映射问题，`tm_player_identity.CN_LEAGUE_TO_TM_COMP` 对“瑞超”给出 `C1`，而同文件将 C1 说明为瑞士；应以对应国家、赛季和球队核实后再连接。前述完场缺口在 TM 映射之前已发生。[当期班范围与开盘采样](../../../apps/backend/src/goalx_backend/data/ingest/srct_shift.py) · [身份桥挂因](../../../apps/backend/src/goalx_backend/data/jc_srct_identity.py) · [人物映射表](../../../apps/backend/src/goalx_backend/data/tm_player_identity.py)

## 2026 年秋季连续 18 天与多年日历空窗

按北京开球日，Gold 和完场 Silver 在 **2026-09-22 至 10-09 均为零场**。这 18 个源业务日全部有原始页面，checkpoint 均是 done。直接运行生产解析器得到 9,141 条完赛记录，解析器报告的完赛行形状跳过数为 0。其中 389 行为国际友谊、104 行为欧国联；运行库同窗有 99 个 fixture，其中 52 场欧国联、12 场国际赛，另外包含美职、日乙等。历史完场语料的 14 项赛事范围未覆盖这些比赛。

9 月 22 日至 10 月 8 日这 17 个原始业务日中，日页没有筛出目标赛事；10 月 9 日原页有 10 场进入过滤器，开球均在北京 **10 月 10 日** 01:00–03:15。fdhist 在 10 月 9 日当地日期的 **9 场全部实际配对到 10 月 10 日北京开球行**，另 1 场为未纳入 fdhist 的挪超。Understat 五大联赛按开球换算为北京日期，在 18 天内为 0。实物支持国家队赛事集中、现有历史采集范围与比赛日历共同形成的空窗；这些证据不能证明其他赛事停赛、或每个独占赛事的官方赛程完整。

全历史按相同的北京开球日轴，从首场到末场搜索**连续至少 6 个自然日**且 14 项赛事全部没有完场记录的区间，共 49 段。逐段再用 fdhist 的 11 联赛看源端比赛日，排除每段首尾两日以吸收日期转换后，内部有 fdhist 比赛的区间数为 0。其中 fdhist 自 2016-07-29 才有数据，更早区间没有这项独立验证；欧冠、欧联及挪超也无这项基准。阈值 6 天仅用于发现整段空窗，单日漏场仍由逐场门①检查。

| 开始年份 | 至少 6 天的段数 | 当年最长段（同长举一） | 天数 |
| --- | ---: | --- | ---: |
| 2016 | 4 | 05-31 至 06-27 | 28 |
| 2017 | 5 | 11-07 至 11-17 | 11 |
| 2018 | 6 | 11-13 至 11-23 | 11 |
| 2019 | 4 | 06-03 至 06-14 | 12 |
| 2020 | 4 | 03-19 至 05-15 | 58 |
| 2021 | 5 | 11-09 至 11-19 | 11 |
| 2022 | 5 | 05-31 至 06-17 | 18 |
| 2023 | 4 | 11-14 至 11-24 | 11 |
| 2024 | 5 | 06-04 至 06-27 | 24 |
| 2025 | 4 | 06-03 至 06-21 | 19 |
| 2026 | 3 | 06-01 至 07-07 | 37 |

## 赔率文件总数与增量写入

`srct_remat` 对受影响分区按全分区重写，显式传 `write_meta=False`。全量 `_meta.json` 由全量构建写；增量运行把水位、受影响分区及本批统计记入 `_incremental.json`。后者只描述最后一轮处理过的分区，其行数不能当作整树新增量或整树总量。下面三批计数解释同日数字为何变化。[增量写入和迁移规则](../../../apps/backend/src/goalx_backend/data/ingest/srct_remat.py) · [事件写入器](../../../apps/backend/src/goalx_backend/data/ingest/srct_odds.py)

| 数据面及水位 | 1X2 | AH | OU | 三类合计 | 比全量清单 |
| --- | ---: | ---: | ---: | ---: | ---: |
| 10-24 01:31 UTC 全量清单 | 182,476,636 | 50,428,482 | 41,201,606 | 274,106,724 | 0 |
| 11-21 早批，目录和工作簿实测 | 185,452,729 | 51,168,448 | 42,069,937 | 278,691,114 | +4,584,390 |
| 11-21 09:37 北京时间增量完成后的 169 个文件，全行复核 | 185,465,761 | 51,168,448 | 42,069,937 | **278,704,146** | **+4,597,422** |

后一批较同日早批净加 **13,032 行**，全部为 1X2。按赛季对比 10 月全量清单，2015–16 至 2025–26 共 11 个分区季的总量差均为 0；2026–27 净加 **4,737,306**，未知分区从 **1,402,736** 降至 **1,262,852**，净减 **139,884**，两者相抵正好是 **4,597,422**。季汇总差为零不证明内容逐字相同。没有 10 月旧版的逐行镜像可供本次配对，未知分区的净减少也不能拆解成每个迁出 sid 的贡献。

本次全量清单与增量清单原字节 SHA-256 前 16 位分别为 `8186c13b613242d3`、`7f6c9c2f66261861`。运行日期的增量 watermark 是 01:32:02 UTC，checkpoint 更新在 01:37:44 UTC；其受影响清单含 6 项，实际发射 4 个分区。以项目标准 `dataset_digest` 对所有 Parquet 的路径与字节取摘要，09:37 后的赔率面为 `7bd91b4751ee3056`，同日 08:46 北京时间生成的 Gold 钉住 `90d2b789f8a2a530`。两次全分区核验的文件 inode、尺寸和纳秒修改时间逐件相同。[Silver 内容摘要](../../../apps/backend/src/goalx_backend/data/silver.py) · [Gold 输入指纹](../../../apps/backend/src/goalx_backend/data/gold.py)

## 身份、时间、重复及报价可用性

赔率覆盖 49,891 个不同 sid。与 49,239 个完场 sid 取交集得 **49,231**；赔率单侧多 **660**，完场单侧多 **8**。660 中有 637 个全在未知分区，与日页 sid 和当前当期班 sid 的交集都为零，剩余 23 个在有名赛事分区，可逐个接到当期班及分区记录。前向在售数据可以先于完场日页到达。8 个没有任何变价的完场中，Gold 标记行政判赛的有 6 个，其余为荷甲 sid `2025411`、土超 sid `2233252`。这和“排除 8 个行政判赛后剩 49,231 场”数字恰好相等，**成员不同**。[完场与当期班元数据合并](../../../apps/backend/src/goalx_backend/data/ingest/srct_silver.py)

| 实物筛选 | 欧洲 1X2 | 亚洲让球 AH | 大小球 OU |
| --- | ---: | ---: | ---: |
| 有事件的不同 sid | 44,409 | 49,234 | 49,234 |
| 与完场日页 sid 相交 | 43,749 | 49,229 | 49,229 |
| 有事件、未进入完场日页 | 660 | 5 | 5 |
| 无 kickoff 的事件行 | 1,262,852 | 0 | 0 |
| 源端发布时间 ≤ 开球的事件行 | 184,199,108 | 40,097,411 | 26,565,118 |
| 上行中，现存 Silver 的本机 observed_at 也 ≤ 开球 | 106,378 | 2,465 | 2,345 |
| 主键候选 sid、market、bookmaker_id、published_at、source_order 任一缺值 | 0 | 0 | 0 |

跨全部 169 个分区逐组检查上述五元组，重复键 **0**。另核同一 sid 跨分区出现数 **0**，排除了仅在分区内查重会漏报的情形。三市场 `observed_at < published_at` 行数各为零。有源端时间的历史回放与本机真实观测使用不同谓词；后者的 `observed_at` 来自当前银层所选 Bronze 信封，不能据缺少早期时点断言更早版本从未出现。以上都是事件行计数，不能拿来报告独立场次或可购买数。[事件时点与源序](../../../apps/backend/src/goalx_backend/data/ingest/srct_odds.py)

**最后一价距离开球多久？** 在完场 sid 集内，cid177 的 43,695 场 1X2 轨迹均存在严格早于开球的一笔。按场取最后发布时间，至开球间隔中位数 3 分钟，P95 为 93 分钟；2,999 场超过 1 小时，391 场超过 1 天，39 场超过 7 天。最长 3,224,220 秒，sid `1415169`。这些是源页的最后事件，未验证该报价持续可购。对固定决策时点，应分别重新选取截至该时点的最后一行、距该时点的价龄，以及当时销售资格。

| 实物异常谓词 | 事件行 / 场 / 书商 | 样例与可用边界 |
| --- | --- | --- |
| 1X2 三向至少一侧缺失、不有限或 ≤ 1 | **3,301 / 124 / 92** | 同数行有至少一侧 ≤ 1。sid `1414886`，`srct:1x2:1081`，源序 18，价为 1.00 / 14.00 / 45.00。要求有效三向十进制时排除该行 |
| AH 双边水位缺失、不有限或 ≤ 0 | **122 / 58 / 1** | 全部落在 2017-01-24 的 `srct:ah:14`，均至少一侧 ≤ 0；如 sid `1277497` 的平手盘为 −1.00 / 1.13。原页单位和特殊值含义须核清，不能用正水位规则直接计算 |
| AH 线值缺失或不有限 | **3 / 2 / 2** | 如 sid `1451613` 原串“受让七球”，归一 `line` 为 NULL。保留原文供检查，要求数值盘线的模型应剔除 |
| OU 线或双边水位触发上述范围 | **0 / 0 / 0** | 这检验可解析性和数值范围，未与各源当时的真实盘口逐行比价 |

Gold 中 cid177 的开球前 1h、24h、收盘锚，三项皆有数的场次分别为 43,684、43,290、43,695。分别检查相应的三价最小值，均无 ≤ 1 的行。这个结果仅针对该版 Gold 的指定书商及切片；使用全书商事件时仍需上述过滤。[Gold 切片与锚](../../../apps/backend/src/goalx_backend/data/gold.py) · [分母字典](features.md)

## 竞彩历史身份桥的 88 个比分冲突

在研究库读取全部 `status='linked' AND score_check='mismatch'` 的 88 个竞彩 ID。对每个 ID 核 `checkpoint.raw_artifacts` 的所有历史响应（含 `@open`、`@daily`、`@close` 等版本）、Bronze 的同 ID 信封、源 T 完场和运行面 DrawResult。490 个原始版本逐个解压验 SHA-256；按登记采集时间排序的最新 Raw 与按文件顺序取的最新 Bronze，在 **88/88** 个 ID 上 SHA 相同。该组均未在 11 月 15 日桥构建后收到新版本，现有任一版的 `sectionsNo999` 都没有与相应源 T 比分相等。HHAD Gold 的 `sid` 与这 88 个 sid 实物交集为 0。此结论适用于这 88 个被标记的 ID，不能外推所有映射行的准确率。[身份桥比分核验](../../../apps/backend/src/goalx_backend/data/jc_srct_identity.py) · [HHAD Gold 准入条件](../../../apps/backend/src/goalx_backend/data/jc_hhad_features.py)

| 子组 | 实测时间和原始内容 | 独立终场对照与解释 |
| --- | --- | --- |
| 2026-10-17 至 11-08 的 86 场 | 这 86 场合计 488 个响应，所有响应的 `matchResultList` 均为空列表。每场末版在开球后 30.0 至 62.6 分钟取得，54 场在开球后不超过 45 分钟。全部当时主队、客队进球各自不高于源 T 终场值 | 其中 61 场按竞彩官方 ID 经 `match_codes` 连接到 sporttery.cn 的非无效 DrawResult，61/61 与源 T 终场一致。另 25 场没有该项运行面佐证。已证其终态采集不足，直接把进行中截面当成终场会制造冲突 |
| 意甲历史两场 | 2016、2020 年比赛，均在 2026-09 赛后多年回填。每场五种玩法分别有官方结局，CRS 与 `sectionsNo999` 都一致 | 维罗纳–罗马为竞彩 0:0、源 T 3:0；萨索洛–佩斯卡拉为竞彩 2:1、源 T 0:3。两场均无运行库 DrawResult。需区分赛会判罚、场上比分和彩票实际结算，不能机械以一个来源覆盖另一个 |

可核示例：埃弗顿–切尔西，竞彩 ID `2042024`、源 T sid `3003912`，2026-10-17 11:30 UTC 开球，最新版本 12:02 UTC 的 `sectionsNo999=0:0`，尚无开奖条目；双方终场证据均为 0:2。该 raw 内容 SHA-256 前缀为 `1f67e9e5029e83bf`。另一例维罗纳–罗马，竞彩 `1000832`、源 T `1915276`，raw 前缀 `14019d8285405b2f`，CRS=0:0、HAD=D、TTG=0。按运行面联接时，使用 `match_codes.kind='jingcai' AND source_match_id=jc_match_id` 找 fixture，再查 `draw_results` 的来源和无效标记。

两场历史意甲的行政判比分别有体育裁决可查。2016 年萨索洛赛场 2–1，后判 0–3；2020 年罗马被判 0–3 负于维罗纳。分列竞技裁定和实际竞彩结算可以保留这两种真实结果。[意大利奥委会裁决](https://www.coni.it/images/collegiodigaranzia/2017/Decisione_n._6-2017_-_ric._67-2016_-_Sassuolo-FIGC-Pescara.pdf) · [意足协上诉结果](https://www.figc.it/it/federazione/news/respinto-il-ricorso-della-roma-confermata-la-sconfitta-per-3-0-a-tavolino-con-il-verona-ha0usqwf)

## fdhist 赛程与收盘代理的独立复算

复用生产函数的**只读部分**。门①以 checkpoint 已判定日期面及项目既有“范围外”和“行政判赛”规则为准；日期允许 ±1 天吸收跨时区差。门②固定成熟度参考日为 2026-11-21。旧报告落在 10-16，同日之后新增的比赛单独解释。[门①、门②实现与阈值](../../../apps/backend/src/goalx_backend/data/corpus_gate.py)

| 样本筛选 | 此次结果 |
| --- | ---: |
| fdhist 日期面内 11 联赛、有双方比分；源 T 同范围候选 | 39,092；40,587 |
| 先去行政判赛；再去项目规则定义的范围外 | 30；484 |
| 实际应对账的 fdhist 场次 | **38,578** |
| 匹配 / 缺口 / 多候选歧义 | **38,389 / 45 / 144** |
| 项目门①率 / 阈值 | **99.5101% / 99%** |
| 源 T 单侧额外行 | 2,198，包含 fdhist 一侧已排除的可能对应项 |
| 门②从已匹配出发；未达 PSC 成熟期；两源齐全可比较 | 38,389；1,188；**32,670 场** |
| 按主、平、客选项比较 | **98,010 次**；相对偏差中位数 0.2315%，均值 1.0846%，P95 4.8544%，最大 1,630.67% |
| 偏差超 100% 的选项 / 项目门②中位数阈值 | 7 / 1% |

| 联赛 | 门①分母 | 匹配 | 缺口 | 歧义 |
| --- | ---: | ---: | ---: | ---: |
| 英冠 | 5,700 | 5,699 | 1 | 0 |
| 英超 | 3,900 | 3,893 | 0 | 7 |
| 西甲 | 3,919 | 3,883 | 0 | 36 |
| 意甲 | 3,910 | 3,866 | 1 | 43 |
| 法甲 | 3,567 | 3,548 | 2 | 17 |
| 土超 | 3,463 | 3,456 | 1 | 6 |
| 葡超 | 3,158 | 3,151 | 1 | 6 |
| 德甲 | 3,141 | 3,125 | 1 | 15 |
| 荷甲 | 3,094 | 3,092 | 0 | 2 |
| 比甲 | 2,619 | 2,596 | 15 | 8 |
| 苏超 | 2,107 | 2,080 | 23 | 4 |

与 10-16 归档比，已匹配增加 523 场、缺口仍 45 场、歧义从 137 增至 144。门②最大偏差样例为 2021-11-27 土超 `2054128` 的客胜，cid177 源页末记录 56.42，fdhist PSC 3.26。两数差异已证，其源头是报价时点、源站差异还是记录异常仍待逐场核对。门①与门②的结果只约束各自的分母；也没有覆盖瑞典联赛，因为它不在 fdhist 的 11 个导入码中。

## 可复核的读取方法

在持有本机语料的主工作区，用项目 Python 与内存 DuckDB。以下日页复核代码顺序扫描已持有的文件，无需外部配额。精确标签只用于检验本章的两个拼写；其他同义词需单独举证。

```python
from collections import Counter
import gzip
import hashlib
from pathlib import Path
import sqlite3
from goalx_backend.data.ingest import srct

root = Path.home() / "goalx-data"
c = sqlite3.connect((root / "checkpoint.db").as_uri() + "?mode=ro", uri=True)
labels, ids, days = Counter(), set(), set()
for day, path, digest in c.execute("""
    SELECT key,path,sha256 FROM raw_artifacts
    WHERE provider='srct' AND dataset='day_page'
"""):
    body = gzip.decompress(Path(path).read_bytes())
    assert hashlib.sha256(body).hexdigest() == digest
    for chunk in srct.decode_day_page(body).split("<tr"):
        if "瑞典超" in chunk or "瑞超" in chunk:
            for m in srct.parse_over_page("<tr" + chunk):
                if m.league in {"瑞典超", "瑞超"}:
                    labels[m.league] += 1
                    ids.add(m.sid)
                    days.add(day)
print(labels, len(ids), len(days), min(days), max(days))
```

```sql
-- DuckDB 内存连接。读取时记录构建批次；若后台更新，以新水位重算。
CREATE VIEW ev AS SELECT * FROM read_parquet(
  '~/goalx-data/silver/srct/odds_change_event/*/*/*.parquet',hive_partitioning=true);
CREATE VIEW fu AS SELECT * FROM read_parquet(
  '~/goalx-data/silver/srct/fixture_universe/*/*/*.parquet',hive_partitioning=true);
SELECT season, market, COUNT(*), COUNT(DISTINCT sid),
       COUNT(*) FILTER(WHERE kickoff IS NULL) AS missing_kickoff,
       COUNT(*) FILTER(WHERE published_at <= kickoff) AS source_by_kickoff,
       COUNT(*) FILTER(WHERE published_at <= kickoff AND observed_at <= kickoff) AS both_by_kickoff
FROM ev GROUP BY season,market;
SELECT market, COUNT(DISTINCT ev.sid) AS ids,
       COUNT(DISTINCT ev.sid) FILTER (WHERE fu.sid IS NOT NULL) AS historical_ids
FROM ev LEFT JOIN fu USING(sid) GROUP BY market;

-- 找到日历空窗。首尾相邻的两个观测日期之差超出一天，其间就是没有覆盖的连续日。
WITH seen AS (SELECT DISTINCT kickoff::DATE AS day FROM fu),
edges AS (SELECT day, lag(day) OVER (ORDER BY day) AS prev FROM seen)
SELECT prev + 1 AS first_missing, day - 1 AS last_missing, day-prev-1 AS missing_days
FROM edges WHERE day-prev-1>=6 ORDER BY first_missing;

-- 可按每个文件分别运行以约束内存，再单独验每个 sid 只落一个分区。
SELECT sid,market,bookmaker_id,published_at,source_order,COUNT(*) AS n
FROM ev GROUP BY ALL HAVING COUNT(*)>1;
SELECT sid FROM ev GROUP BY sid HAVING COUNT(DISTINCT (season,competition))>1;
SELECT market, count(*) FILTER(WHERE market='1x2' AND least(odds_home,odds_draw,odds_away)<=1)
    AS low_euro, count(*) FILTER(WHERE market IN ('ah','ou') AND least(home_water,away_water)<=0)
    AS low_water, count(*) FILTER(WHERE market IN ('ah','ou') AND line IS NULL) AS unknown_line
FROM ev GROUP BY market;
```

复算项目门时将运行库以只读方式暴露为内存 DuckDB 中的 `goalx.hist_matches`，将前述 `fu`、`ev` 分别命名为 `fixture_universe`、`odds_change_event`。依次执行 `corpus_gate._fetch_fixtures`、`_fetch_hists(done ∪ not_found)`、`admin_exclusions` 配合 `is_admin_excluded`、`match_fixtures`、`gate1_fixture_reconciliation` 与 `gate2_psc_anchor(today=date(2026,11,21))`。完整报告生成入口会重建查询库，本次走的是这些独立读取函数。数量、时间和哈希都对应本次水位；新的调盘、回补或转换会改变这些结果。
