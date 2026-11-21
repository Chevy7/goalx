# 九种官方玩法的价格、可购性与结算数据

盘点日为 2026-11-21（北京）。主库取自运行目录 `data/goalx.db` 的 SQLite 只读事务，历史行情取自 `~/goalx-data`。下文日期采用各表注明的时钟。`fixture_id`（运行面）、`match_id`（竞彩历史）、`sid`（源T）和 `market_code + period_no`（期次）各有自己的样本总体。跨源研究需显式联接，单场/单期按业务键去重。

详见[官方玩法审计](audit-official.md)及[终场标签、停售时钟与原始响应核对](audit-controls.md)。

## 竞彩固定赔率

同场可以出现多个玩法。下表 Silver 事件统计来自同一件 `silver/jc/jc_sp_change_event/data.parquet`，其源发布时间覆盖 2016-01-01 至 2026-09-30 UTC，构建于 2026-10-06 21:18 UTC。三个已物化玩法各涉及 121 个非空原始赛事名称，包含杯赛和 CorpusScope 外赛事。竞彩 SP 对应选项的固定十进制赔率。[选项网格](../../../apps/backend/src/goalx_backend/markets.py) · [竞彩 Silver 字段和变化去重规则](../../../apps/backend/src/goalx_backend/data/ingest/jc_silver.py)

| 市场和选项 | 官方历史 SP 路径与事件粒度 | Silver 有价场 / 事件行 | 赛果判定所需 |
|---|---|---:|---|
| HAD 胜平负，`h/d/a` | `hadList`；一行三向价 | 69,269 / 291,772 | 90 分钟全场比分（含补时） |
| HHAD 让球胜平负，`h/d/a` | `hhadList`；一行主队整数让球线及三向价，线或价变化均成事件 | 71,521 / 299,427 | 全场比分及决策时锁定的 `goal_line` |
| TTG 总进球，`0…6,7+` 共 8 档 | `ttgList`；每个结果档分别存一行，`7` 含尾部 | 71,521 / 1,039,518 | 全场两队进球和 |
| CRS 全场比分，28 个精确比分及 `h_other/d_other/a_other` | `crsList`；31 格价存在 Bronze | 该 Silver 表未收录 | 全场主客比分，再按精确比分集合归档 |
| HAFU 半全场，`hh/hd/ha/dh/dd/da/ah/ad/aa` | `hafuList`；9 格价存在 Bronze | 该 Silver 表未收录 | 半场与全场各自胜平负；无半场须保留未知 |

CRS 的精确格按主队进球列举为 0、1、2 球各配客队 0–5 球，3 球配 0–3，4 或 5 球配 0–2。延期或取消按有证据的无效标记另行处理。[单腿判定](../../../apps/backend/src/goalx_backend/settlement.py) · [开奖事实与更正](../../adr/0001-draw-result-single-source-of-truth.md)

### 五玩法历史原始文件实测

2026-11-21 的 `bronze/jc/sp_history.ndjson.gz` 压缩内容 SHA-256 前 16 位 `69784c4bf9ef9d00`。74,282 份响应按 `sid` 取文件顺序最后一份，得到 72,196 个比赛 ID，最新份均未标 `isCancel`。抓取时间为 2026-09-25 17:14:58～11-21 00:00:59 UTC，属于历史回填和后续采集的观测时钟。

| 玩法 | 最新份该玩法变价列表非空的比赛 | 其中终态 `singleList=1` | 其中该玩法有非空开奖结果编码 |
|---|---:|---:|---:|
| HAD | 69,915 | 5,933 | 68,984 |
| HHAD | 72,196 | 503 | 71,240 |
| TTG | 72,196 | 71,468 | 71,240 |
| CRS | 72,193 | 72,193 | 71,237 |
| HAFU | 72,075 | 71,348 | 71,121 |

五行各有 112 个非空 `leagueId`。Silver 上述 121 统计原始赛事名，两种口径应分别保留。有开奖结果编码仅表示原始 `matchResultList` 内对应 `code` 有 `combination`。正式结算需再检查盘口线、退款、无效与更正状态，和应用的 DrawResult 对账。[历史原始响应解析](../edge-correct-20261118/research/06-jc-menu/run_06_jc_menu.py)

### 三种样本量对照

“官方销售样本”在历史区间按竞彩官方变价列表非空来识别。实际在市的前向观测见下一表。截止列先按 `jc_srct_identity` 的 linked 匹配源T sid，排除比分冲突、取消、无开球时刻，得到 29,855 个 JC 比赛 ID。此宽映射包括低置信匹配及缺比分核验的个案；对身份敏感的模型可采用下文 HHAD Gold 的更严口径。以项目 `sale_stop_ms` 为每场名义停售锚，取不晚于该锚的**最后一行**。要求该玩法所有选项价格同时大于 1，HHAD 另要求整数让球线绝对值不超过 20。[身份桥与价格全格校验](../edge-correct-20261118/research/06-jc-menu/run_06_jc_menu.py)

| 玩法 | 全语料（JC Bronze 唯一比赛） | 官方销售样本（该玩法有历史报价） | 截至名义停售可用（源页完整报价） | 截止样本中终态标单关 | 截止样本中有该玩法赛果编码 |
|---|---:|---:|---:|---:|---:|
| HAD | 72,196 | 69,915 | 28,584 | 3,088 | 28,391 |
| HHAD | 72,196 | 72,196 | 29,855 | 252 | 29,651 |
| TTG | 72,196 | 72,196 | 29,855 | 29,628 | 29,651 |
| CRS | 72,196 | 72,193 | 29,855 | 29,855 | 29,651 |
| HAFU | 72,196 | 72,075 | 29,839 | 29,613 | 29,635 |

同一时点是否实际可购以及是否成交，需要前向销售状态/购票凭证。赛果编码列包含来源给出的结局，遇退款、争议、更正须回到结算事实核对。

### 前向可见报价与可判定赛果

官方 `sporttery` 共 79,930 条选项报价，727 个 `fixture_id`。其中有本机观测时刻的为 77,845 行、706 场；有观测时刻且能与已验原文的批次关联的为 77,632 行、706 场。下表补列此项作为前向覆盖分母。各玩法 `observed_at` 日期均从 09-13 至 11-20 UTC。按场去重的“锚前整盘口在售”要求至少有一次发生在构造停售锚或之前的现场观测，同一 `observation_id` 内该玩法所有选项赔率 >1，HHAD 有盘线，且同场同玩法状态为 `on_sale`。这描述的是曾经拍到的可用菜单。成交、在指定锚点仍挂价、以及多腿同时可买各需要额外证据。[锚时钟](../../../apps/backend/src/goalx_backend/evaluation/replay_clock.py) · [官方采集与销售探针](../../../apps/backend/src/goalx_backend/data/ingest/sporttery.py)

| 玩法 | 全部在库报价行 / 场 | 有本机钟且可追溯的场 | 该玩法销售状态场（起始 UTC） | 有报价且有 DrawResult 的场 | 锚前整盘口在售场 | 其中同拍单关开放场 | 其中可按本玩法判赛果或退款的场 |
|---|---:|---:|---:|---:|---:|---:|---:|
| HAD | 5,553 / 685 | 667 | 690（09-13） | 634 | 615 | 82 | 568 |
| HHAD | 5,801 / 724 | 703 | 123（11-10） | 669 | 123 | 0 | 81 |
| TTG | 12,424 / 725 | 703 | 727（09-13） | 670 | 646 | 646 | 594 |
| CRS | 42,076 / 724 | 702 | 727（09-13） | 669 | 642 | 642 | 590 |
| HAFU | 14,076 / 721 | 699 | 121（11-10） | 666 | 121 | 121 | 79 |

“其中”两列均使用“锚前整盘口在售场”作分母，可判定赛果不要求该场开放单关。全主库 `draw_results` 有 681 场，其中 647 场有双方半场比分，2 场标无效，681 场的 `published_at` 均为空。主库存入来源为 sporttery.cn 540 场、500.com 109 场、源T 30 场、manual 2 场。以该表做事后标签时保留来源、更正、无效标志。需要开奖发布时刻的策略仍缺该字段。两笔已登记纸面 TTG 在查询时均为 open、`purchased=0`。[开奖载体及半场语义](../../adr/0001-draw-result-single-source-of-truth.md) · [开奖标签读取](../../../apps/backend/src/goalx_backend/data/results.py)

### 历史停售、每场末笔与实际销售

| 研究问题 | 可用样本与证据 | 使用条件 |
|---|---|---|
| 比较官方 SP 的历史发布顺序 | 三市场共 71,521 个历史比赛 ID；Silver 自带非空 kickoff 的分别只有 HAD 128、HHAD 137、TTG 137 场 | 其余应按场映射至源T kickoff；留未映射、比分冲突、取消、低质量匹配的剔除数 |
| 让球报价与赛前市场比较 | `gold/goalx/jc_hhad_close/_meta.json` 的 11-15 冻结件：29,943 个 linked，88 个比分冲突、7,172 个低档映射剔除后 22,683，另有 240 场无事件、1 场重复 sid，最终 22,442 行；225 行带终态单关标记 | 核对 Gold 的 close 截点；若策略要求固定停售锚，重新选取不晚于该锚的合格报价并检验资格 |
| 五玩法在同一截止下比较 | 已有研究按 `min(开球−1h, 北京销售日22:00)` 取各玩法最后已发布报价，止售臂 30,623 次快照，去重 29,855 场；各玩法独立末笔臂 74,150 次快照 | 名义停售锚可早于或晚于真实停售。Bronze `singleList` 只记录采集终态。独立末笔跨玩法可不同刻 |
| 对比每玩法单关开放率 | 上述冻结研究按“玩法在场”计 HAD 8.6%、HHAD 0.7%、TTG 99.0%、CRS 100.0%、HAFU 99.0% | 终态比例仅描述该冻结样本；前向逐场、逐玩法、逐观测资格查 `sale_statuses` |
| 对比前向竞彩与欧洲共识 | `market_baseline_snapshots` 在 11-07～11-20 北京业务日仅 HAD：JC 352 次/139 场，欧洲共识 98 次/47 场 | 两者为各自覆盖，须联 `fixture_id + anchor_label + business_date` 再报告同锚交集 |

历史源发布时间 `published_at`、本机 `observed_at` 以及本地落库时间分别保留。研究回填十年前的源页时，`published_at ≤ t` 支持按源页重建，`observed_at ≤ t` 才能佐证本机当时已观察。真正下注还要匹配同刻可售状态、玩法资格和整票约束。[停售口径及样本去重的修订](../edge-correct-20261118/reports/06-jc-menu.md) · [跨源映射与冲突处理](../../adr/0012-cross-source-entity-mapping.md) · [官方 SP 的时点字段](../../../apps/backend/src/goalx_backend/data/ingest/jc_silver.py)

## 传统足彩奖池

奖池数据按期登记。期间销量、滚存、奖级注数与金额构成开奖侧观测；赛前逐腿公众份额记录在独立表。以下起止取主库非空 `sales_deadline` 的 UTC 日期，未来截止、待开奖期保留。

| 市场与选号 | 在库期次 / 含截止 | 含名单的期 / 满腿期 | 奖级、金额与可用范围 |
|---|---:|---:|---|
| TTT14 十四场，14 场各选 `3/1/0`（胜/平/负） | 1,630 / 1,628，2017-01-02～2026-11-21 | 1,496 / 1,487 | 1,628 期 `sfc`，包含一、二等奖；名单总计 20,930 场次，`euro_odds_h` 非空仅 14 行 |
| PICK9 任选九，同期同 14 场池，选其中 9 场，每场 `3/1/0` | 共用 TTT14 期次 | 共用 14 场名单 | 28 期有 `rj` 奖级对象，1,600 期有 `rj_amounts` 金额对象，合并 1,628 个独立期。后者仅金额与池后余额，官方中奖注数/单注金额须另证。已有政策估值排除缺陷后 1,626 期，要求全 14 腿有身份和 SP 时仅 178 期 |
| GOALS4 四场进球，每场主客分别选 0/1/2/3+，共 8 个进球位置 | 136 / 136，2026-05-25～2026-11-21 | 136 / 136 | 106 期 `jqc`、22 期（26112…26133）已确认受旧导入器错写 `sfc` 键影响、8 期无状态行。受影响期的奖级口径需查原档；名单上的欧价非空 0 行 |
| HTFT6 六场半全场，每场选半场与全场的 9 种方向组合 | 3,629 / 3,629，2006-06-14～2026-11-12 | 3,143 / 3,140 | 3,629 期 `bqc`；18,854 条名单行，名单上的欧价非空 0 行；若逐腿还原，另需半场结果 |

从 `public_shares` 读得 849 行，全部是 2026-09-18 至 09-25 UTC 间 4 期 TTT14 的 okooo.com 估计票数份额（origin=estimated），每一行对应期、场序、选项、采集时点。持有多年官方期后奖级仍无法据此回填每位参与者的历史赛前选择。产品能判定单腿，live 池票入口当前拒绝缺少奖金实现的票。[四种池面的解析](../../../apps/backend/src/goalx_backend/data/ingest/zucai_official.py) · [份额与投影来源](../../../apps/backend/src/goalx_backend/data/pool.py) · [任九覆盖损耗](../edge-correct-20261118/reports/05-renjiu-policy-valuation.md) · [池票入口](../../../apps/backend/src/goalx_backend/api/bets.py)

彩池的销售分母按该玩法奖项对象中 `total_sale > 0` 的独立期数计算，表示期后可核实曾有销量。截止可用样本随策略所需的份额、名单或价格变化。

| 玩法 | 全语料期次 | 官方销售样本（销量正且玩法键相符） | 截至停售可用样本 |
|---|---:|---:|---|
| TTT14 | 1,630 | 1,628 | 4 期有截止前采到的第三方份额估计，共 849 行；逐腿同刻完整且官方公布的份额覆盖未知 |
| PICK9 | 1,630 个共用期号 | 1,628 | 178 期为冻结研究中全 14 腿可还原且有停售 SP 的子集；官方赛前公众选择分布覆盖未知 |
| GOALS4 | 136 | 106；另 22 期旧键错误，其官方数值待核 | 同期全腿赛前价格/公众份额覆盖未知 |
| HTFT6 | 3,629 | 2,026 | 同期全腿赛前价格/公众份额覆盖未知 |

**HTFT6 有 533 期 `pool_states.published_at ≤ pool_periods.sales_deadline`。** 例如 06001 的发布时间换算为 2006-06-14 北京 00:00、截止为同日 19:00。采集器允许只有日历日期的开奖时间按北京 00:00 展开。按该字段过滤会让期后派彩进入部分赛前样本；这些记录限作事后标签。[日期精度处理](../../../apps/backend/src/goalx_backend/data/ingest/zucai_official.py)

## 外部盘口与价格基准

| 数据面 | 粒度、覆盖和字段 | 可支持的研究及限制 |
|---|---|---|
| 源T `odds_change_event`，欧洲 1X2 | 185,452,729 事件、44,406 场、766 个书商 ID（含未映射 sid）；三向十进制价、逐庄标识、源页发布时间、采到时间与并列顺序 | 可重建逐庄走势。2015/16 无 1X2、2016/17 不齐、2017/18 起才有较完整深度。末笔须排除赛中价，并在目标锚前截断 |
| 源T `odds_change_event`，亚洲让球/大小球 | AH 51,168,448、OU 42,069,937 个事件，各 49,234 场、11 个书商 ID（含未映射 sid）；每笔含盘口和双边水位，按市场与书商 ID 联接；`market_quote` 另有 AH 1,985,639 / OU 2,259,117 条开盘、最新、收盘汇总行（11-21 重建） | 大小球 2.5 盘口与 TTG 八档的赔率空间不同；两向水位的赔率制式需转换。亚洲四分之一球线需按对应规则处理，不可直接代入 HHAD 三向整数盘 |
| football-data.co.uk `hist_matches` | 39,092 场、11 个赛事码、11 个赛季，比赛日 2016-07-29～2026-11-08；Pinnacle 三项收盘齐全 35,876 场，AvgC 三项齐全 27,771；均值 AH 双边带线开收齐全 27,760、固定 2.5 OU 双边开收齐全 27,768 | 只有端点可做开收漂移，对中间任意时点的报价没有记录。Pinnacle 2025-07-23 后需额外时效质量校验；合成折价只用于实验 |
| 运行库备用或互证报价 | The Odds API 有 191 次 live 观测（09-16～09-25 UTC）；Propline 有 515 次 live 观测（09-21～11-21），其中 `propline:pinnacle` 有 2,139 条选项价、16 个 fixture，最新 11-21 01:00 UTC | 逐笔 `quote_observations` 记录来源、端点、源更新时间和本机观察；窄化哨兵不可代替历史全市场面 |
| 模型概率及竞彩官方价 | 比分矩阵可映射 HAD、HHAD、TTG、CRS；官方历史 SP 从 JC Bronze/Silver，官方现场价从 `sporttery` | 模型概率、欧洲公平概率、官方单项 SP 应各存独立列。赔率模型的比较或 CLV 不能替代开奖标签与成交证明 |

[源T 事件字段](../../../apps/backend/src/goalx_backend/data/ingest/srct_odds.py) · [跨市场盘口](../../../apps/backend/src/goalx_backend/data/ingest/srct_market.py) · [历史开收列定义](../../../apps/backend/src/goalx_backend/data/ingest/fdhist.py) · [欧洲收盘基准的限制](../../adr/0007-euro-close-proxy-backtest-baseline.md) · [窄化哨兵注册](../../../apps/backend/src/goalx_backend/datasets.py)

## 复算入口

在带运行数据的主 checkout 根目录执行查询。SQLite 用 `.venv/bin/python` 的 `sqlite3.connect("file:data/goalx.db?mode=ro", uri=True)`，再执行 `BEGIN` 固定本次读视图。DuckDB 从独立内存连接以只读方式查询 Parquet。运行中新增的数据会改变复算值。

### 官方历史报价与出处

DuckDB 直接查 Silver。每个赛季根据需要再按 kickoff 和联赛切片。

```sql
SET TimeZone = 'UTC';
SELECT playtype, count(*) AS change_rows, count(DISTINCT match_id) AS games,
       count(DISTINCT league) AS league_names, min(published_at), max(published_at),
       count(DISTINCT CASE WHEN kickoff IS NOT NULL THEN match_id END) AS games_with_ko
FROM read_parquet('~/goalx-data/silver/jc/jc_sp_change_event/data.parquet')
GROUP BY playtype;
```

Bronze 全量复核只保留每场的末次摘要。历史建表有意拆分源页变价日期与回填抓取时刻。

```python
import gzip
import json
from pathlib import Path

markets = ("had", "hhad", "ttg", "crs", "hafu")
latest = {}
source = Path.home() / "goalx-data/bronze/jc/sp_history.ndjson.gz"
with gzip.open(source, "rt") as stream:
    for line in stream:
        row = json.loads(line)
        payload = row["payload"]
        history = payload.get("oddsHistory") or {}
        singles = {e["poolCode"].lower(): int(e.get("single") or 0)
                   for e in history.get("singleList") or []}
        results = {e["code"].lower() for e in payload.get("matchResultList") or []
                   if e.get("combination")}
        latest[row["sid"]] = {
            market: (singles.get(market) == 1, market in results)
            for market in markets
            if not payload.get("isCancel") and history.get(market + "List")
        }
for market in markets:
    values = [row[market] for row in latest.values() if market in row]
    print(market, len(values), sum(s for s, r in values), sum(r for s, r in values))
```

### 历史截止复算

下面复用已有研究的身份桥、各玩法格码和判断函数。传入全玩法开启的字典先读取整盘价格，另用原始 `singleList` 标记终态单关。程序在模块载入时以源码所在 checkout 下的 `data/goalx-research.db` 查桥，因此在有运行数据的主 checkout 执行。

```python
import runpy
from pathlib import Path

audit = runpy.run_path(str(Path("docs/plans/edge-correct-20261118/research/06-jc-menu/run_06_jc_menu.py")))
cutoffs = {mid: audit["rc"].sale_stop_ms(ko) for mid, ko in audit["load_kickoffs"]().items()}
latest = {}
plays = ("had", "hhad", "ttg", "crs", "hafu")
for mid, odds, results in audit["iter_bronze"]():
    if mid not in cutoffs:
        continue
    singles = audit["parse_singles"](odds)
    prices, _, _ = audit["snapshot_contracts"](audit["parse_lists"](odds), dict.fromkeys(plays, 1), cutoffs[mid])
    labels = {str(item.get("code", "")).lower() for item in results or [] if item.get("combination")}
    latest[mid] = (set(prices), singles, labels)
print("bridge", len(cutoffs), "bronze", len(latest))
for play in plays:
    cases = [(s, r) for p, s, r in latest.values() if play in p]
    print(play, len(cases), sum(s.get(play) == 1 for s, r in cases), sum(play in r for s, r in cases))
```

### 同拍在售价格和开奖交集

下段 SQL 的 `t_stop` 使用仓库函数。先在同一 Python SQLite 连接注册 `t_stop`，再执行 SQL。主库当前时间列均以 UTC ISO 8601 写入。单盘要满足选项全数有效；终端仅采到部分格的观测因此剔除。若只看三向某一选项，可用分母与本表不同。

```python
from datetime import datetime, timezone
import sqlite3
from goalx_backend.evaluation.replay_clock import sale_stop_ms

conn = sqlite3.connect("file:data/goalx.db?mode=ro", uri=True)
conn.execute("BEGIN")

def stop_iso(kickoff):
    ms = int(datetime.fromisoformat(kickoff).timestamp() * 1000)
    return datetime.fromtimestamp(sale_stop_ms(ms) / 1000, timezone.utc).isoformat()

conn.create_function("t_stop", 1, stop_iso, deterministic=True)
```

```sql
WITH f AS MATERIALIZED (
  SELECT id, t_stop(kickoff_utc) AS cutoff FROM fixtures
), obs AS (
  SELECT q.fixture_id, q.market_code, q.observation_id, count(DISTINCT q.selection_code) AS n
  FROM odds_snapshots q JOIN f ON f.id = q.fixture_id
  WHERE q.source = 'sporttery' AND q.odds > 1 AND q.observed_at <= f.cutoff
    AND (q.market_code <> 'hhad' OR json_extract(q.meta,'$.goal_line') IS NOT NULL)
  GROUP BY 1,2,3
), qualified AS (
  SELECT DISTINCT o.fixture_id, o.market_code, s.single_eligible
  FROM obs o JOIN sale_statuses s USING (fixture_id, market_code, observation_id)
  WHERE s.sale_state = 'on_sale'
    AND o.n = CASE o.market_code WHEN 'crs' THEN 31 WHEN 'hafu' THEN 9 WHEN 'ttg' THEN 8 ELSE 3 END
)
SELECT q.market_code, count(DISTINCT q.fixture_id) AS markets_seen,
       count(DISTINCT CASE WHEN q.single_eligible=1 THEN q.fixture_id END) AS singles_seen,
       count(DISTINCT CASE WHEN d.void=1 OR (d.home_goals IS NOT NULL AND d.away_goals IS NOT NULL
         AND (q.market_code <> 'hafu' OR (d.half_away_goals IS NOT NULL AND d.half_home_goals IS NOT NULL)))
         THEN q.fixture_id END) AS markets_with_label
FROM qualified q LEFT JOIN draw_results d USING (fixture_id)
GROUP BY 1;
```

### 彩池、欧赔和二级市场

```sql
-- SQLite：完整名单、截止与状态的适用分母；每期最多一条 pool_states。
WITH lists AS (SELECT pool_period_id, count(*) AS n FROM pool_matches GROUP BY 1)
SELECT p.market_code, count(*) AS periods, count(p.sales_deadline) AS with_deadline,
       min(p.sales_deadline), max(p.sales_deadline), count(l.n) AS with_list,
       sum(l.n = CASE p.market_code WHEN 'ttt14' THEN 14 WHEN 'htft6' THEN 6 ELSE 4 END) AS full_list
FROM pool_periods p LEFT JOIN lists l ON l.pool_period_id = p.id GROUP BY 1;

SELECT p.market_code, j.key, count(DISTINCT p.id) AS periods,
       min(p.period_no), max(p.period_no)
FROM pool_periods p JOIN pool_states s ON s.pool_period_id = p.id,
     json_each(s.prize_tiers) j GROUP BY 1,2;

SELECT count(*), min(match_date), max(match_date), count(DISTINCT competition),
       count(DISTINCT season), sum(psc_home>0 AND psc_draw>0 AND psc_away>0),
       sum(avgc_home>0 AND avgc_draw>0 AND avgc_away>0),
       sum(ah_line IS NOT NULL AND ahc_line IS NOT NULL AND
           avg_ah_home>0 AND avg_ah_away>0 AND avgc_ah_home>0 AND avgc_ah_away>0),
       sum(avg_ou_over>0 AND avg_ou_under>0 AND avgc_ou_over>0 AND avgc_ou_under>0)
FROM hist_matches;
```

```sql
-- DuckDB：扫全量行情分区时包含 _unknown；去重场次并不承诺场场可对应主库结果。
SELECT market, count(*) AS events, count(DISTINCT sid) AS games,
       count(DISTINCT bookmaker_id) AS books
FROM read_parquet('~/goalx-data/silver/srct/odds_change_event/season=*/competition=*/*.parquet')
GROUP BY 1;
```
