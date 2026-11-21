# 比赛特征质量审计

2026-11-21 在主检出库及本机 CorpusStore 只读复算。**最高优先级是 Gold 的 Understat 比赛身份错配。** 在 15,575 场取用 Understat 的 Gold 记录中，427 场同时找到所用数据的错误原场与同队、同比分的唯一正确候选，另 2 场须人工判定。用现有 GBM 特征入口做内存隔离实验，11 联赛 40,579 场中有 7,124 场滚动 xG 特征随之变化。随后应处理的是 678 场 Elo 断供和 24,979 场已采到、尚未进入 Silver 的完整首发。

### 证据版本

| 输入 | 已核定身份 |
|---|---|
| `~/goalx-data/gold/goalx/match_features/all/data.parquet` | SHA-256 `1df6d40bce670589cdf825fa2803fd4a9b00b6580994088f7c34e1711faf768d`。49,239 行、49,239 个 sid。按（赛事、主队、客队、开球时刻）分组重复 0 |
| `~/goalx-data/gold/goalx/jc_hhad_close/all/data.parquet` | SHA-256 `a52d1f54a26f9b17c9b4b6fbd6560ce736aa06f6872f4a7b8b7f90ca12cae43f`。22,442 行 |
| Silver xG / Elo 与运行库 | `silver/srct/xg_observation` 49,239 个不同 sid；`silver/elo/elo_self` 48,561 个不同 sid。Understat 取主检出 `data/goalx.db` 中 `understat_matches` 原始主客队、时间、比分和双侧 xG；研究表独立核 `data/goalx-research.db` |

## 1. 错配已经进入 Gold，影响能沿模型入口复现

反向查找的四元组是（实际主队进球、客队进球、主队 xG、客队 xG）。所有 15,575 场都只对应一条 Understat 原始记录。再用靠近开球时刻、已有足够样本的球队双语对应检查身份，得到 429 条**主客队同时冲突**的记录（西甲 130、意甲 108、英超 70、法甲 64、德甲 57）。对其中 427 条，原库另有一条双方身份、比分、36 小时时间窗均吻合的唯一记录，427 条的 xG 均与已赋入的值不同。另两条为 `1915276` 维罗纳对罗马（联赛行政比分与赛场结算比分有别，xG 归属需另核）和 `2995512` 雷恩对巴黎（主客顺序需核）。判定门槛偏保守，未检出者仍可能有单侧冲突、别名冲突或证据不足。

| Gold sid 与真实对阵 | Gold 使用的 Understat 原场、主/客 xG | 同队同比分的正确候选、主/客 xG |
|---|---|---|
| `1149437` 赫塔菲–塞尔塔，0–1 | `1657` Deportivo La Coruna–Granada，0.822359 / 1.841980 | `1651` Getafe–Celta Vigo，0.863924 / 1.602240 |
| `1585287` 国际米兰–桑普多利亚，2–1 | `9814` Roma–Bologna，1.755540 / 2.363820 | `9811` Inter–Sampdoria，1.925240 / 0.963167 |
| `2596616` 奥萨苏纳–莱加内斯，1–1 | `26989` Mallorca–Real Madrid，1.305610 / 0.608052 | `26986` Osasuna–Leganes，1.763100 / 1.339490 |

**原因。** Gold 取 Understat 时只带联赛、日期、比分及 xG，把 `HistRow.home` 和 `away` 均写成空串；匹配器按赛果和日期找唯一候选。相同联赛、近邻日期、相同比分的不同球队遂可通过。429 条中有 239 条所配原场的登记开球比 Gold 目标时间晚。球队相反或原观测来自未来场属真实谱系错误；这不足以计算某个下注时刻的前视收益。[Understat 投影与配对](../../../apps/backend/src/goalx_backend/data/gold.py) · [日期及比分配对逻辑](../../../apps/backend/src/goalx_backend/data/corpus_gate.py)

**消费者。** 十年回测通过 `fetch_decade_matches` 将 Gold 两侧 xG 送入按日滚动的 `LagRow`。同日先快照、后入窗；进攻/防守滚动均值只累计有效 xG，至少 3 场、最多 10 个观测。以内存置空全部 429 疑似错配双侧 xG 作诊断，运行同一 `build_lag_features`，在 11 联赛、已赛且非行政判赛的 40,579 场上，有 7,124 个 sid 的 `xg_for_diff` 或 `xg_against_diff` 改变，其中 8 场的 `xg_for_diff` 从有值变空。运行库留有四个完成的 GBM 回测（t02-gbm-full/fuse、m05-gbm-bare/fuse），时间在 10 月，其当时输入需按各自版本核查。本次没有重训，也没有把这些变动推作预测结果、收益或线上 DC 预测已受影响。[回测读取](../../../apps/backend/src/goalx_backend/evaluation/backtest.py) · [滚动器](../../../apps/backend/src/goalx_backend/modelling/lag_features.py) · [GBM 实际列](../../../apps/backend/src/goalx_backend/modelling/gbm_model.py)

**验收。** 保留 Understat match_id、源主客 team_id、匹配路径与弃配原因；唯一可信双方身份或显式经审定映射方可入 Gold。对上述三例核对正确源 ID，两项争议分别隔离或裁定，对全库重跑双侧矛盾检查。重建后记录覆盖得失、修复/撤销的配对、变动的滚动输入和受影响的回测版本。若修复后重新评估旧模型，单独建立新指纹和结果。

### fdhist 的同类路径也有真实错配

fdhist 把原始主客名传给 `_fetch_fdhists → _fd_pairing → match_fixtures`。其优先规则是已学习的球队名、比分与日期相匹配；找不到名字候选时，回到仅比分和日期。按生产顺序重放 38,396 对，38,366 对经过名字轮，30 对走兜底。有 fdhist 观测的 38,388 场，逐场用 35 个投影列中的全部非空值（欧赔、AH/OU、半场、裁判及主客技统）加联赛、全场比分、日期 ±3 天，38,388 场均能唯一反查其实际来源行。剩余 8 场在构建时被行政判赛规则排除，另行核查。[35 列投影与行政过滤](../../../apps/backend/src/goalx_backend/data/gold.py) · [名字轮与兜底](../../../apps/backend/src/goalx_backend/data/corpus_gate.py)

只去掉队名末尾的“(中)”中立场标记，以日差 ≤1 的唯一指纹对学习联赛内别名，至少五票、首选占比 ≥90% 时才判。38,366 场双侧与高信度别名一致，7 场至少一侧证据不足，11 场单侧冲突（如华斯兰德历年使用 Waasland-Beveren / Beveren，未核成错配）。另 **4 场**双侧冲突，均找到同队、同比分、日期 ±3 天的唯一正确原行，且从生产代码逐一追溯，4 场全部走比分/日期兜底。

| 源 T sid | 误用的 hist_matches.id | 正确原行 | 能直接观察到的差异 |
|---|---|---|---|
| 1557954，女王公园–诺丁汉森林 | 20882 Bolton–Brentford | 20888 QPR–Nott'm Forest | 半场比分从 NULL 变为 0–0，主客射门从 NULL 变为 21–7；Pinnacle 主胜收盘 5.89 应为 2.59 |
| 2233020，锡瓦斯–伊斯坦堡士邦 | 32142 Gaziantep–Umraniyespor | 32141 Sivasspor–Istanbulspor | 主客射门 5–18 应为 13–6；主胜收盘 1.82 应为 1.95 |
| 2233015，加斯安泰普(中)–尤姆尼耶士邦 | 32141 Sivasspor–Istanbulspor | 32142 Gaziantep–Umraniyespor | 与上一场成对互换；射门 13–6 应为 5–18，射正 5–4 应为 4–6 |
| 2800322，尼斯–梅斯 | 5253 Nantes–Toulouse | 5254 Nice–Metz | 主客射门 2–2 应为 22–16，AvgC 主胜 2.75 应为 1.27 |

四场中另外三场的半场比分碰巧一致（均为 0–0）；不能用半场比分吻合作为身份校验。GBM 的滚动射门/射正、收盘价基准，以及任何直接取用这些半场值的研究都受这一绑定约束。实际训练与收益影响尚未在旧版本模型上重跑。

**行政判赛还会影响分母。** 8 场被标记的 Gold 中有 2 场的原始 fdhist 行实际属于其他双方。源 T 的正常土超比赛 `2233293` 加拉塔萨雷–费内巴切取到 `32419` Antalyaspor–Hatayspor 的判定并被排除；本应对应 `32425` Galatasaray–Fenerbahce，原行射门 13–2。另一起 `2233206` 哈塔斯堡–锡瓦斯取到 Gaziantep–Kasimpasa 的判定，双方错配但其目标队本身也在同期排除名单。反向检查时，`2233252` 开塞利–加斯安泰普处于原有退赛区间，却是 `admin_excluded=false`；fdhist 同名同比分原行 `32379` 的日期与源 T 记录相差 4 天，超出名字窗，当前重放未配到该 sid。这些错配/误排/漏排的计数有重叠，按 sid 和作用分别查。[既有卫生规则](../../../apps/backend/src/goalx_backend/data/hygiene.py) · [下游样本筛选](../../../apps/backend/src/goalx_backend/data/gold_reader.py)

**验收。** 全量复核 30 对兜底，遇已知双方冲突时拒绝回退，恢复上述 4 场的统计和对应价格。对每条行政排除分别核定原始球队、日期和目标双方身份；至少要使 2233293 恢复正常样本，2233252 按既有排除规则处理。对现有 11 条单侧别名分歧、7 条低证据记录单列，不自动并作错配。

## 2. 特征交集、断档和跨源偏差

表中 xG 为当场**赛后**字段，用来核资料；模拟赛前时只能使用往场或其他提前观测。下面的“四项齐备”同时要求 Gold 的 `xg_home`、`elo_home_pre`、`fd_shots_home`、`close1x2_cons_h` 非空。各项单独非空数无法替代此交集，模型有原生缺值处理时也不必把交集当作硬门。

| 赛季 | Gold 场次 | 有 xG | 其中源 T 补入 | 有 Elo | 四项齐备 |
|---|---:|---:|---:|---:|---:|
| 2015-16（自 1 月起） | 2,370 | 748 | 0 | 2,370 | 0 |
| 2016-17 | 4,690 | 1,454 | 0 | 4,690 | 478 |
| 2017-18 | 4,638 | 1,426 | 0 | 4,638 | 1,420 |
| 2018-19 | 4,740 | 1,466 | 0 | 4,740 | 1,452 |
| 2019-20 | 4,205 | 1,389 | 0 | 4,205 | 1,387 |
| 2020-21 | 4,851 | 1,490 | 0 | 4,851 | 1,480 |
| 2021-22 | 4,539 | 1,480 | 0 | 4,539 | 1,469 |
| 2022-23 | 4,407 | 1,435 | 0 | 4,407 | 1,430 |
| 2023-24 | 4,392 | 1,474 | 0 | 4,392 | 1,461 |
| 2024-25 | 4,492 | 2,465 | 1,038 | 4,492 | 2,107 |
| 2025-26 | 4,434 | 3,572 | 2,150 | 4,434 | 2,994 |
| 2026-27（进行中） | 1,481 | 1,450 | 1,086 | 803 | 629 |
| 全样本 | 49,239 | 19,849 | 4,274 | 48,561 | 16,307 |

- **联赛偏差。** 英超四项齐备 3,072/4,090，西甲 3,126/4,130，荷甲 461/3,247，土超 207/3,622，苏超 129/2,270；挪超、欧冠和欧联分别为 0/2,608、0/2,435、0/3,609，三者 Gold 的 fdhist 射门列全空。逐联赛、逐窗报告进入训练的真实场数，并检验缺失标志是否在替代联赛与年份。
- **Elo 整段停更。** 赛前 Elo 最后一场在 2026-09-21 03:30 北京时间；Gold 下一场从 10-10 01:00 开始，直至 11-10 02:00 的 678 场全部无 Elo。逐 sid 从 `elo_self` 比 `match_features`，两侧值及 NULL 全吻合，问题位于 Elo 上游水位。其元数据 `warmup_rows=0`；现物里有 204 场双方均为初始 1500。验收同时看“最近已有赛果周的有效 Elo 场数”和首见球队，避免全历史 98.6% 掩盖近期 0%。
- **日期中断的层次。** 北京开球日期 2026-09-22 至 10-09 连续 18 天，源 T Silver `fixture_universe` 及 Gold 的实际覆盖均为 0。逐日核 checkpoint，18 天均为 done 且 18 份原始日页均在。Bronze 的 09-22 至 10-08 共 17 个日页在现行赛事范围筛完后为 0 场，10-09 日页有 10 场，开球标签全部为 10 日。Understat 五大联赛同一北京窗口也有 0 场已赛；fdhist 仅 10-09 当地日期记 9 场，生产映射的 9 场全对应北京 10-10。运行库 `fixtures` 在同一北京窗仍有 99 场。故研究序列须保留这 18 个空日，无法仅凭零场认定采集停机或全项目无比赛。核验时使用日页 `key`、源页场次日期及北京开球日期三套字段。[日页到赛事全集](../../../apps/backend/src/goalx_backend/data/ingest/srct_silver.py)
- **xG 空值与口径。** 49,239 场中，Gold 单侧空/另一侧有值为 0，负值为 0；明确一侧为数值零有 14 场。Silver 源 T 的 7,135 场有值全部在 Gold 有 xG，其中 4,274 场取源 T，两侧与 Silver 逐值相等；2,861 场按优先级取 Understat。双源重叠场主/客 xG 对应相关系数 0.907/0.913，绝对差均值 0.333/0.266；208 场至少一侧相差超过 1 个预期进球。该差值混有供应商定义和比赛身份问题。示例 `3018814` 主场 7–0，Understat 4.1308/0.471553，源 T 0.13/0.00。源 T 有 xG 的观测均至少在开球后 1,218 分钟抓取。先核球队身份、原页统计范围和单位，再决定能否合并评分；“数值偏离大”本身不判任一供应商错。[原字段与源选择](../../../apps/backend/src/goalx_backend/data/gold.py) · [Elo 规则](../../../apps/backend/src/goalx_backend/modelling/elo.py)

## 3. 收盘和历史终版能否用于停售前决策

决策锚采用项目函数 `sale_stop_ms`。这是“开球前一小时”和该销售日北京时间 22:00 中较早者；真实当场停售、可购和锁价各有独立证据。[决策钟](../../../apps/backend/src/goalx_backend/evaluation/replay_clock.py)

| 实测条件 | 本次观察 | 消费与验收 |
|---|---|---|
| Gold 的 `pit_max_ms` 对开球 vs 对停售锚 | 晚于开球 0；恰在开球 6,157；晚于构造停售 46,768。该戳为若干轨迹输入的最大值 | 全行不能直接搬进停售回放。逐消费字段留源时戳或在目标锚重切。不能据该最大值判每个字段均晚到 |
| JC HHAD 最后一笔 | 22,442 场中有 9,630 笔 `as_of_ms > t_stop`，0 笔晚于开球；例如 `1561158` 的末笔恰在开球 | 末笔数据通过收盘审计。需要停售价时按同一玩法/盘线重切；带销售状态、可购性或“未知” |
| 开球前一小时切片 | 27,221 场有 `q1h1x2_h` 且名义 1h 切点比停售锚晚；某些场最后一次实际变价可能仍早于停售 | 对受影响场次按事件时间确认后才能判越窗；24h 切片同理按源时点和实际观察时点区分 |
| 当前回测的特征使用 | 回测传入 `ah_n_pre`、收盘漂移和终盘水位；GBM 白名单不含 `ah_n_inplay`，当场赛后 xG 先入滚动历史 | 在其收盘基准定义下未观察到直接读取赛中计数或当前 xG 预测当前赛果。早于收盘的决策需截断现有字段 |
| 前向首发 | 最新 bronze 103 拍/37 场，双方完整 50 拍/31 场；以抓取时刻 ≤ 该场构造停售筛后 **11 拍/11 场** | 11 场还要核同场竞彩关联、销售状态与可用价格。不能用历史首发名单扩大这项前向分母。[拍点](../../../apps/backend/src/goalx_backend/data/ingest/srct_prematch.py) |
| 伤停与新闻 | 伤停 854 条/519 场；按同一锚保留 614 条/427 场。一条 `intel_observations.id=113` 的采集晚于所链开球逾 13 天，需核场次或迟到。Guardian 历史 strict_pit 913 事件按发表时间 ≤ 停售只剩 908；unproven 98 事件中 95 条满足发表时刻 | 对伤停先核 fixture+collector+collected_at；对新闻还要核版本修改时刻与本地首次抓取时间。908 是发表时间合格上限，不能当作可购时已发现的事件。[新闻版本规则](../../../apps/backend/src/goalx_backend/data/ingest/guardian_silver.py) · [前向新闻](../../../apps/backend/src/goalx_backend/data/ingest/news_pit.py) |

## 4. 已采未加工、身份覆盖与没有观测

| 问题 | 证据与所在层 | 修复或研究验收 |
|---|---|---|
| 大量完整 XI 留在 bronze | 将 `bronze/srct/match_detail.ndjson.gz` 每个裸 sid 选择最新 `fetched_at`，两侧首发数组都恰好 11 人的有 **44,023 场**。Silver `match_detail` 相同规则仅 19,044；另外 24,302 场在 Silver 双方人数尚未齐、677 场尚无 Silver 行，共差 24,979。例 `2592467`。没有发起新采集 | 只需用已归档终版独立复算，列出 49,239 个 sid 的新旧覆盖差、双侧完整与源摘要。历史回填只推进终版数据；“截止前已知”仍以专拍或其他真实时点证据计 |
| 教练任期时间约束 | TM 10,962 段中 12 段有 `date_to < date_from`，其中 2 段起始于 2016 年以后。10,961 段的 `date_from` 早于本地首次观察日；1,457 条换帅事件有 444 条无本地 `team_id`。区间筛选 `date_from <= day <= date_to` 会把倒置段完全排除 | 异常任期按原始来源重核或隔离，保留教练和俱乐部 ID、正确的比赛侧与映射状态。回顾性任期长度、结束日期及整段胜率须限制到预测时点。[教练区间选择](../../../apps/backend/src/goalx_backend/data/coach_changes.py) |
| 主检出没有当前可直接训练的球员表 | 研究库球员估值、出场、首发、转会、球员身份桥、逐书对齐与十年赛程表均为空；同库仍有 23 个回测记录、529,638 条预测和 32,648 个竞彩身份桥行。历史球员实验在另一工作树做过冻结验证 | 在实验配置中记录实际 SQLite 路径、输入表行数、桥接后 sid 数与摘要，零输入直接记缺；若需重建，先核现有快照与原文件。当前表空不能推作从未采过。[历史冻结快照](../feature-mining-20261115/reports/24-e57-replay.md) |

## 5. 复核入口

字段联合覆盖可直接用 DuckDB 的 `read_parquet`。下面传入 Gold 路径绑定 `?`；将 `league` 改为 `season` 可复核赛季表。对赔率和伤停统一把开球先换 UTC 毫秒，再逐行调用项目 `sale_stop_ms(kickoff_ms)`。

```sql
SELECT league, count(*) AS fixtures, count(xg_home) AS xg,
       count(*) FILTER (WHERE xg_source = 'srct') AS from_srct,
       count(elo_home_pre) AS elo,
       count(*) FILTER (WHERE xg_home IS NOT NULL AND elo_home_pre IS NOT NULL
          AND fd_shots_home IS NOT NULL AND close1x2_cons_h IS NOT NULL) AS joint
FROM read_parquet(?) GROUP BY league ORDER BY league;
```

以下脚本在主检出用仓库 Python 只读复核 429 条双侧冲突与 427 条唯一替代行；`sid`、原始 xG、原场 ID 和备选 ID 可直接拿去查两种数据源。近时阈值用于学习双语别名，最终确认还要求第二条独立候选比赛，不能拿比分唯一性单独判定身份。

```python
import sqlite3
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

import duckdb

g = str(Path.home() / "goalx-data/gold/goalx/match_features/all/data.parquet")
db = sqlite3.connect("file:data/goalx.db?mode=ro", uri=True)
by_value = defaultdict(list)
by_team = defaultdict(list)
for row in db.execute("""
    SELECT match_id, home_team, away_team, datetime_utc, goals_home, goals_away,
           xg_home, xg_away FROM understat_matches WHERE xg_home IS NOT NULL
"""):
    by_value[row[4:8]].append(row)
    by_team[row[1:3]].append(row)

pairs, votes = [], defaultdict(Counter)
gold_rows = duckdb.connect().execute("""
    SELECT sid, home, away, kickoff, home_goals, away_goals, xg_home, xg_away
    FROM read_parquet(?) WHERE xg_source='understat'
""", [g]).fetchall()

def hours_apart(source_row, kickoff):
    utc_naive = datetime.fromisoformat(source_row[3])
    return abs((utc_naive + timedelta(hours=8) - kickoff).total_seconds()) / 3600

for sid, h, a, kickoff, gh, ga, xh, xa in gold_rows:
    candidates = by_value[gh, ga, xh, xa]
    if len(candidates) != 1:
        continue
    origin = candidates[0]
    pairs.append((sid, h, a, kickoff, origin))
    if hours_apart(origin, kickoff) <= 2:
        votes[h][origin[1]] += 1
        votes[a][origin[2]] += 1

def accepted_name(team):
    ranking = votes[team].most_common(1)
    if ranking and ranking[0][1] >= 5 and ranking[0][1] >= 0.9 * votes[team].total():
        return ranking[0][0]

suspect, confirmed = [], []
for sid, h, a, kickoff, origin in pairs:
    hh, aa = accepted_name(h), accepted_name(a)
    if not hh or not aa or hh == origin[1] or aa == origin[2]:
        continue
    suspect.append(sid)
    correct = [u for u in by_team[hh, aa]
               if hours_apart(u, kickoff) < 36 and u[4:6] == origin[4:6]]
    if len(correct) == 1 and correct[0][6:8] != origin[6:8]:
        confirmed.append((sid, origin[0], correct[0][0]))

print(len(pairs), len(suspect), len(confirmed))  # 15575, 429, 427
```

要复核传播范围，用 `data.gold_reader.fetch_decade_rows` 取 11 联赛、已赛、非行政判赛的 Gold 行，通过 `evaluation.backtest.fetch_decade_matches` 取得 `LagRow`；保持 `(kickoff,sid)` 升序运行 `build_lag_features` 两次，第二次仅对 `suspect` 内行将 `xg_home/xg_away` 同置 NULL，按 sid 对比两项滚动差。该检验只测这组错配进入特征的敏感性。其他特征语义和单字段基数可查[逐字段字典](features.md)。
