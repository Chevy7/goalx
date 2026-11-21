# 原站、运行库与模型消费的交叉核验

审计于 2026-11-21 北京上午进行。SQLite 各次使用本机只读事务，历史 Bronze 使用文件末版，开球与本机到达时间转 UTC 比较。本文覆盖独立源文件对账、赛果状态、销售时间、报价证据和评分入口。比赛身份及逐分区检验另见[特征审计](audit-features.md)、[源 T 审计](audit-corpus.md)与[官方及外部报价映射审计](audit-official.md)。

## Football-Data 的入库与源值质量

从供应方公开季档重新取得 2016/17 至 2026/27 的 11 个 ZIP。每季用生产配置的 11 个联赛码选 CSV，合计 121 份。逐份运行 `parse_csv`，以联赛、赛季、日期、主队、客队为复合键，与当前 `hist_matches` 逐字段比较。39,092 行全部双向命中，使用的 59 个解析字段（含 5 个键）完全一致，0 跳行、0 重键、0 单侧余行。这核验了项目选择的字段、解析和持久化的一致性。文件中的其他书商列、未配置联赛和当年的首次发布时间均在该检验范围之外。[官方数据与范围](https://football-data.co.uk/data) · [2026/27 季档](https://football-data.co.uk/mmz4281/2627/data.zip) · [生产解析器](../../../apps/backend/src/goalx_backend/data/ingest/fdhist.py) · [持久化入口](../../../apps/backend/src/goalx_backend/data/results.py)

| 赛季目录码 | 对平行数 | ZIP 的 SHA-256 前 12 位 |
|---|---:|---|
| 1617 | 3,764 | 08b2243da794 |
| 1718 | 3,764 | 86000f657b8e |
| 1819 | 3,764 | 39f29ed74b74 |
| 1920 | 3,532 | 97dae86444f2 |
| 2021 | 3,944 | e7852023136a |
| 2122 | 3,904 | 8a633f9e6340 |
| 2223 | 3,866 | 64797eeba5a2 |
| 2324 | 3,836 | f86ac89c3df5 |
| 2425 | 3,798 | 4dc3abfdc48a |
| 2526 | 3,761 | 0cf572edf718 |
| 2627 | 1,159 | 9d253d5681ae |

单独检查含义后，终场正负与 H/D/A 矛盾 0 场，半场单侧进球大于同侧终场 0 场，有半场判定值但与半场比分不符 0 场。射正超过射门有 **3 场**，相同原字段可从同季 CSV 重现。2021-08-15 Newcastle–West Ham 客队 9 次射正、8 次射门，2024-11-10 Burnley–Swansea 主队 7 次射正、2 次射门，2026-10-29 Fiorentina–Atalanta 客队 5 次射正、2 次射门。建射门转化率时隔离对应一侧的计数并保留原值，终场赛果可独立使用。原站到本地通过也不保证 Gold 把同一行挂在正确球队名下。[Gold 实际错配与行政判赛标记](audit-features.md)

供应方明确说明，自 2025-07-23 起 Pinnacle 公共接口的赛前及收盘价相对其他书商系统性滞后，已从供应方自己的市场均值、最大值中剔除。仓内基准注释简写为“换源”。策略报告应按书商、日期与价龄解释该界点；如使用市场均值，应另列实测分母。该公告没有判定具体哪一笔价格错误。[原站口径](https://football-data.co.uk/data) · [项目基准](../../../apps/backend/src/goalx_backend/evaluation/baseline.py)

## 价格收口和正式赛果是两个状态

以运行库 681 场 DrawResult 为起点，659 场有竞彩源 ID，可逐场找到同一 ID 的最新 `sp_history` Bronze。653 场非作废且 `sectionsNo999` 可解析为数值比分，**170 场与正式标签不一致**。这 170 份全部在开球后 120 分钟以内抓取，全部缺少官方玩法结算列表。170/170 份末版的 SHA 与各自的裸键原件登记一致，170/170 场在当期班表均已标记 finalized。例 JC `2041706` 中国亚–泰国亚，06:00 UTC 开球，07:00:32 收口时为 0–0，最终为 3–0。JC `2041708` 开球约 30 分钟时为 0–0，最终为 3–3。其余比分相同的中途观测也不能据此标成终场。

生产逻辑开球 **30 分钟**后便可将固定赔率历史收口；已有裸键或成功抓取会记 `finalized=1`。这个条件服务于停变的赛前 SP。该响应还有动态比分与结算列表，将整个响应解释成终态会污染标签、比分一致性核验和跨源配对。旧原文按比赛 ID 取最新后，72,196 个 ID 中 71,240 个有非空 `matchResultList`，956 个为空；没有发现某个旧版本已有结算列表、末版却为空。空列表的最终结局需要用开奖源或后续终态观测补齐。[收口时点](../../../apps/backend/src/goalx_backend/data/ingest/jc_shift.py) · [缓存及 Bronze 语义](../../../apps/backend/src/goalx_backend/data/ingest/jc.py) · [正式开奖状态](../../../apps/backend/src/goalx_backend/data/ingest/uniform.py)

| 对照条件 | 比较数 | 不一致 |
|---|---:|---:|
| 独立表有非作废终场，原件有结算列表且全场比分可读 | 200 场 | 0 |
| 以上按原件确实返回的玩法判定，胜平负 | 179 场 | 0 |
| 让球胜平负，按原件对应整数盘线 | 200 场 | 0 |
| 总进球，7 球及以上同档 | 200 场 | 0 |
| 比分，含 7 个胜/负其他原码 | 200 场 | 0 |
| 半全场，同时要求有双方半场进球 | 197 场 | 0 |

这组业务标签对账来自同一官方生态和本机多源 DrawResult，按 ID 与真实开奖代码比对。681 场中 647 场两侧半场非空，2 场无效，正式发布时间 `published_at` 填写数为 0。事后结算测试可使用符合条件的子样本；要研究“何时获知赛果”仍须找发布时间或首次观察到终态的时刻。[正式开奖结果契约](../../adr/0001-draw-result-single-source-of-truth.md)

## 名义停售与原文观测

项目将北京时间 11:30 作为销售日界线，以“开球前一小时、销售日 22:00”中较早者定决策锚。按这一函数推销售日，与 713 条现有竞彩场次码的业务日逐条一致。体彩公布的一般窗口为工作日 11:00–22:00，周末 11:00–23:00，特殊安排另行公告；2026 世界杯公告亦明确采用该时段。店端营业窗口不能推出每场每玩法的精确停售秒。[回放时钟](../../../apps/backend/src/goalx_backend/evaluation/replay_clock.py) · [体育总局销售规则说明](https://www.sport.gov.cn/n20001280/n20067608/n20067637/c20504174/content.html) · [世界杯期间官方公告](https://www.sporttery.cn/jczx/jczq/jcdj/20260609/10054070.html)

- 逐条筛本机有观测 ID 的分玩法 `on_sale` 状态，**142 个不同 fixture** 在名义锚后、开球前仍至少有一次在售观察。进一步只取观测本地日等于该场销售业务日、周末北京时间 22:00–22:59，得到 **51 场**，分布在 11 月 7、8、14、15 日。按市场去重为 HAD 49、HHAD 16、TTG 51、CRS 51、HAFU 15。单场可有多市。状态仅描述该次公开响应，不提供购彩回执。
- 在 Silver 独立按北京时间 2026-06-01 至 07-21（含）筛 `league='世界杯'`，三市变价合并得到 **104 个不同竞彩 ID**，变价日从 6 月 8 日到 7 月 19 日。该数量与当届官方公布的决赛圈 104 场相符。聚合相符不能证明每场身份、五个市场同时齐备、每分钟价格或逐场停售。[当届官方公告](https://www.sporttery.cn/jczx/jczq/jcdj/20260609/10054070.html)

## 运行库与前向证据

| 核验对象 | 结果 | 能支持的用途 |
|---|---|---|
| 三库结构 | 运行库、研究库、checkpoint 的 SQLite `quick_check(8)` 均为 ok。已声明的外键列分别为 62、3、0，外键检查均无违规 | 通过上述结构检验。错误球队、错误玩法或缺少逻辑关联仍可满足物理约束 |
| 具名原文 | 一个只读快照有 2,127 行 `quote_observations`。按来源、路径与摘要去重，Sporttery 926、Odds API 189、PropLine 497 份 gzip 全部存在，解压后的 SHA-256 全数匹配 | 已存响应可以逐份重放，未登记的早期报价另行处理 |
| 报价与批次 | 102,808 条报价能连接批次，同来源及本机时间吻合。Sporttery 77,632/79,930 行、Odds API 22,875/30,753 行、PropLine 2,301/2,301 行具备该证据；互相重复的市场选项不计为新场 | 支持定位当时收到的内容。其属于哪一场还须用原始双侧身份核对，[前向错配实例](audit-official.md) |
| 两个时钟顺序 | PropLine 有 66 行集中在 1 场 1 个批次，源端更新时间比本机采集戳晚 40 秒。Sporttery 可比双时钟行未见倒挂。Odds API 的 30,753 行源端时钟全空，无法比较 | 把倒挂留作待核的时钟异常。不能把该 40 秒解释成所有采集的精度或直接断为伪造 |
| 预测发布与评分 | 按 `issued_at ≥ kickoff_utc` 数行，ML 15/179、LLM 532/1,154、融合 278/444、shadow 0/3。当前 710 条落库评分皆为 ML，所连预测在开球前，晚发混入为 0 | 原始 Forecast 保有多版本。统计表现须重用时间过滤、固定预测 ID；若要评价停售前表现，门槛还应提前到对应锚。[前向评分实现](../../../apps/backend/src/goalx_backend/evaluation/forward_validation.py) |
| Understat 最新度 | 五大联赛 11-01 最后一次成功；11-05 到 11-21 的 17 个登记批次逐次五联赛均失败，新增行数均为 0。11-18 本地采集日志的具体异常是 JSON 解码失败，原始错误响应或 HTTP 证据不足以判是地址、上游变动或访问限制 | 当季状态标记为缺新鲜数据，最后完赛水位 10-31。应按“成功解析且有新赛果”的时间告警，补回缺季段后再恢复当季模型。[Understat 采集与运行状态](../../../apps/backend/src/goalx_backend/data/ingest/understat.py) |

以下两个项目可以直接在仓库根目录复核。价格时钟校验使用 SQLite 的 `julianday`；访问原始响应时由 `quote_observations.raw_ref` 定位到 `data/observations/` 下的 gzip，以解压内容计算 SHA-256。

```sql
-- sqlite3 -readonly data/goalx.db
SELECT market_code, count(*) AS stored_rows, count(DISTINCT o.fixture_id) AS fixtures,
       count(q.id) AS evidenced_rows,
       count(DISTINCT CASE WHEN q.id IS NOT NULL THEN o.fixture_id END) AS evidenced_fixtures
FROM odds_snapshots o
LEFT JOIN quote_observations q
  ON q.id=o.observation_id AND q.source='sporttery' AND q.observed_at=o.observed_at
WHERE o.source='sporttery' GROUP BY market_code;

SELECT competition, season, match_date, home_team, away_team,
       shots_home, shots_on_target_home, shots_away, shots_on_target_away
FROM hist_matches
WHERE shots_on_target_home > shots_home OR shots_on_target_away > shots_away;
```
