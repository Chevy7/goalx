# R3：JC 让球（hhad）机制考据——线的设定、分布、结算与变价行为

票：`03-r3-jc-mechanism.md`（wayfinder R3，本地实证为主 + 外部规则考据）
日期：2026-11-15。作者：R3 执行 agent。

## 数据面与库纪律（先读）

**勘误（票面数字 vs 实测）**：票内写「bronze jc_sp_history 70,226 行、2019-03 起」。实测（2026-11-15 查询）：

- bronze `~/goalx-data/bronze/jc/sp_history.ndjson.gz`：**74,062 行 / 72,125 个 matchId**（.sid）；
- silver `~/goalx-data/silver/jc/jc_sp_change_event/data.parquet`（`silver_jc_sp_v1`，构建于 **2026-10-06**，比 bronze 落后约 40 天）：**71,521 场**，事件 had 291,772 / hhad 299,427 / ttg 1,039,518；
- 事件 published_at 跨度 **2016-01-01 .. 2026-09-30**（不是 2019-03 起；官方 API 全量返回到 2016 年）。

**数据在 corpus 树，不在两个 sqlite 库**：`data/goalx.db`（93 张表）与 `data/goalx-research.db`（仅 backtest 五表）里都没有 jc 表；jc 官方层在 `~/goalx-data`（bronze NDJSON.gz + silver parquet + `duckdb/corpus.duckdb` 只读视图桥，ADR-0011 决策 6）。kickoff 台账在 `~/goalx-data/checkpoint.db` 的 `jc_shift_matches`（实时面，501 场，2026-09-25 起）。

**库纪律**：全程只读——duckdb `read_only=True` / `read_parquet` / sqlite `mode=ro`（goalx.db 为 WAL 且无旁文件，须加 `immutable=1`）；零写入、零迁移、零 COPY 入库。checkpoint.db 经 duckdb `ATTACH ... (TYPE SQLITE, READ_ONLY)`。

复现前置（下文各 SQL 公共头）：

```sql
-- duckdb（内存库，只读面）
ATTACH '/Users/chevy/goalx-data/duckdb/corpus.duckdb' AS corp (READ_ONLY);        -- fixture_universe / market_quote
ATTACH '/Users/chevy/goalx-data/checkpoint.db' AS ckpt (TYPE SQLITE, READ_ONLY); -- jc_shift_matches
CREATE VIEW ev AS SELECT * FROM read_parquet(
  '/Users/chevy/goalx-data/silver/jc/jc_sp_change_event/data.parquet');
CREATE VIEW br AS SELECT sid, fetched_at, payload FROM read_json(
  '/Users/chevy/goalx-data/bronze/jc/sp_history.ndjson.gz',
  format='newline_delimited',
  columns={sid:'VARCHAR', fetched_at:'VARCHAR', payload:'JSON'});
CREATE VIEW latest AS SELECT sid, payload FROM br
  QUALIFY row_number() OVER (PARTITION BY sid ORDER BY fetched_at DESC) = 1;
```

---

## Q1 体彩让球线谁定、何时定、何时可变（外部规则考据）

**结论：让球球队及数量由国家体育总局体育彩票管理中心（中体彩中心）根据实际比赛情况确定，与竞猜赛程一同公布（开售前）；规则层面没有任何销售中变更让球数的机制，规则文本明确「让球的数量确定后将维持不变」。**

外部原文（取得情况：国家体彩网规则页取得直接原文；中国竞彩网规则页编码乱码、关键句经搜索摘要与新浪收录版规则佐证，间接采信）：

1. 《中国足球彩票单场竞猜让球胜平负游戏规则》（[国家体彩网 lottery.gov.cn](https://www.lottery.gov.cn/bzzx/yxgz/20191119/1060334.html)）第八条：
   > 「让球球队及数量由**国家体育总局体育彩票管理中心**根据实际比赛情况确定并**和竞猜赛程一同公布**。」
   第十二条允许官方调整的是投注方式、开售停售时间、拒绝特定投注——**不含让球数**，即规则未赋予变更机制。
2. 中国竞彩网规则页（[sporttery.cn/help/2968.html](https://www.sporttery.cn/help/2968.html?gid=9)，页面乱码，句文经搜索结果两处独立佐证）：
   > 「当两支球队实力悬殊较大时，采取让球的方式确定双方的胜平负关系。**让球的数量确定后将维持不变**。让球分为主队让球和客队让球：主队让1球，表示为『主队（-1）』；客队让2球，表示为『主队（+2）』。」
3. 单关资格：单场（单关）投注规则上允许（第七条「选择1场比赛投注为单场投注」、第十六条单注限额 10 万），但**可单关的场次由体彩中心逐场指定**，仅极少数重点场次（[上海体彩规则页](https://www.shsportslottery.com/wfjz/2105876620.html)；[500 彩票网单关场次页](https://trade.500.com/jczq/index.php?playid=312&g=1)）。本地实证见 Q2 单关旗。

**外部 × 本地互证**：外部「确定后维持不变」与本地「71,521 场全轨迹线值唯一、零变线」（Q4）完全一致——规则的字面与十年实践相合。sporttery 页乱码未取得直接可引用全文（诚实标注：该页原文未直接取得，采信度=搜索摘要+新浪收录规则双重佐证）；lottery.gov.cn 页为直接原文。

---

## Q2 本地线分布实证

### 2.1 覆盖：hhad 是全覆盖玩法，had 反而会缺席

71,521 场 JC 场**100% 开 hhad**（ttg 同样 100%）；had 仅 69,269 场（96.9%），**2,252 场 hhad-only**（3.1%，每年约 170-315 场）。

hhad-only 与线深强耦合——**|线|≥3 的场 100% 不开 had，|线|=2 约 49% 不开，|线|=1 几乎都开**：JC 对强弱悬殊场直接用 hhad 替代 had（对应官方「实力悬殊时采取让球方式」；样本：中国 vs 马尔代夫 线 -4，无 HAD 池）。

```sql
-- hhad-only 率按末线（silver）
WITH per AS (
  SELECT match_id,
         max(CASE WHEN playtype='hhad' THEN 1 ELSE 0 END) has_hhad,
         max(CASE WHEN playtype='had'  THEN 1 ELSE 0 END) has_had
  FROM ev GROUP BY 1),
hh AS (
  SELECT match_id, goal_line,
         row_number() OVER (PARTITION BY match_id ORDER BY published_at, source_order DESC) rn,
         count(*) OVER (PARTITION BY match_id) n
  FROM ev WHERE playtype='hhad'),
last AS (SELECT h.match_id, h.goal_line, p.has_had FROM hh h JOIN per p USING (match_id)
         WHERE h.rn = h.n)
SELECT goal_line, count(*) all_m,
       sum(CASE WHEN has_had=0 THEN 1 END) hhad_only,
       round(100.0*sum(CASE WHEN has_had=0 THEN 1 END)/count(*),1) pct_only
FROM last GROUP BY 1 ORDER BY all_m DESC;
-- 结果：-1: 46,294 场 / hhad_only 35 (0.1%)；+1: 21,007 / 4；
--      -2: 2,911 / 1,429 (49.1%)；+2: 812 / 287 (35.3%)；
--      -3: 340 / 340 (100%)；+3: 75 / 75；-4: 48 / 48；-5: 12 / 12；…（±3 以上全 100%）
```

### 2.2 线值分布：±1 之外几乎不存在，且 100% 整数线

末线（=首线=全轨迹唯一值，见 Q4）分布：**-1 占 64.7%、+1 占 29.4%、-2 占 4.1%、+2 占 1.1%、-3 占 0.5%、+3 占 0.1%**，±4..±7 合计 <0.1%。**无 0 线**（平衡对局也强制 ±1），**299,427 个事件 100% 整数线，半线/四分位线为零**。

```sql
-- 线分布与整数性（silver）
SELECT goal_line, count(*) n, round(100.0*count(*)/sum(count(*)) OVER (),2) pct
FROM (SELECT match_id, goal_line,
             row_number() OVER (PARTITION BY match_id ORDER BY published_at, source_order) rn,
             count(*) OVER (PARTITION BY match_id) n
      FROM ev WHERE playtype='hhad')
WHERE rn = n GROUP BY 1 ORDER BY n DESC;
-- 整数性：SELECT count(*) FILTER (WHERE goal_line != floor(goal_line)) FROM ev WHERE playtype='hhad';  → 0
```

### 2.3 线 vs 实际净胜球：E[margin] 系统性低于 |线|，模态净胜球压进平局格

按末线分层的实际净胜球（bronze 官方结算 CRS 比分，n≥30）：

| 线 | n | avg margin | H% | D% | A% |
|---|---|---|---|---|---|
| -1 | 46,104 | **+0.58** | 26.2 | **24.8** | 48.9 |
| +1 | 20,913 | -0.48 | 51.2 | 24.3 | 24.5 |
| -2 | 2,915 | +1.84 | 36.7 | 22.5 | 40.8 |
| +2 | 811 | -1.77 | 42.3 | 24.0 | 33.7 |
| -3 | 340 | +2.61 | 43.8 | 16.5 | 39.7 |
| -4 | 48 | +3.16 | 47.9 | 16.7 | 35.4 |

结构要点：整数线把**模态净胜球**（-1 线的 margin=1）整个压进 D 格——hhad 平局格质量 24-25%（与 had 平局同量级），且 -1 线的 E[margin]=0.58 < 1（线普遍「让不足」，赔率侧补偿）。**这是 hhad 与半线亚盘的本质差异：无 push，退「盘」质量变成平局格奖金质量。**

```sql
-- bronze 结算面：HHAD 结果 + CRS 比分（latest 行）
CREATE VIEW st AS
SELECT l.sid,
       max(CASE WHEN json_extract_string(t.r,'$.code')='HHAD'
                THEN json_extract_string(t.r,'$.combination') END) hhad_comb,
       max(CASE WHEN json_extract_string(t.r,'$.code')='HHAD'
                THEN json_extract_string(t.r,'$.goalLine') END) line_str,
       max(CASE WHEN json_extract_string(t.r,'$.code')='CRS'
                THEN json_extract_string(t.r,'$.combination') END) crs
FROM latest l, UNNEST(json_extract(l.payload,'$.matchResultList[*]')) AS t(r)
GROUP BY 1;

WITH x AS (
  SELECT sid, hhad_comb, try_cast(line_str AS DOUBLE) line,
         try_cast(split_part(crs,':',1) AS INT) hg, try_cast(split_part(crs,':',2) AS INT) ag
  FROM st WHERE crs IS NOT NULL AND hhad_comb IS NOT NULL AND line_str IS NOT NULL)
SELECT line, count(*) n, round(avg(hg-ag),2) avg_margin,
       round(100.0*sum(CASE WHEN hhad_comb='H' THEN 1 END)/count(*),1) pct_h,
       round(100.0*sum(CASE WHEN hhad_comb='D' THEN 1 END)/count(*),1) pct_d,
       round(100.0*sum(CASE WHEN hhad_comb='A' THEN 1 END)/count(*),1) pct_a
FROM x WHERE hg IS NOT NULL AND line IS NOT NULL
GROUP BY 1 HAVING count(*)>=30 ORDER BY n DESC;
```

### 2.4 线与亚盘（cid8）/市场 supremacy 的对齐

方法：kickoff 已知的 501 场（jc_shift，2026-09-25 后）× 源T fixture_universe **中文队名全等** join（唯一候选 147 场，全部有 cid8 亚盘）× `market_quote`（market='ah', cid='8', multi='盘1'）。147 场为五大联赛等 srct 宇宙子样本（srct 无亚洲联赛/国家队赛事，且 9/22-10/9 有摄取空洞），结论限该子样本。

**符号先钉死（两侧约定相反）**：

- 源T cid8 AH 线：**正=主让**（先例 cid8）。实证：按 cid8 收盘线分层，realized margin 均值 +1.00 线 → +1.12、-1.00 线 → -1.07，逐层单调穿过 0（market supremacy≈线，校准极好）。
- JC goalLine：**负=主让**（同 `ScoreMatrix.hhad` 约定「goal_line=-1 即让 1 球」）。实证见 Q3（69,614 场结算零违例）。
- 因此对齐式为 `jc_line ≈ -ah_line`。

**对齐结果（n=147）**：

- `median(jc_line + cid8_close_line) = 0.000` ——逐场对齐无系统偏；
- `jc_line = -round(close_line)` 命中 **64.6%**；`= -close_line`（亚盘恰整数）18.4%；**|gap|≤0.5 占 66.7%**（vs cid8 初盘：round 命中 59.9%、|gap|≤0.5 占 66.0%——初盘并不比终盘更贴合，说明 gap 主要不是亚盘漂移造成，而是 JC 整数格量化+定价选择）；
- gap=±1.00 有 18 场（12.2%）：JC 整线与市场四分位线的真实分歧面；
- 按线分组：jc -1 组 cid8 收盘中位 **+0.75**（0~1.75），jc +1 组中位 **-0.5**（-1.5~0）——**亚盘平手/浅盘（0~0.5）的场，JC 也强制 ±1**，与 2.2 无 0 线互证；
- 非整数亚盘收盘时 JC 的取整方向与收盘水位倾斜仅弱相关（home_hot → ceil 25:20；away_hot → 21:25；n 不足以下强结论）。

```sql
-- 对齐主查询（jcline 取 hhadList 末行；注意 unnest 后必须按 sid 去重回一行，否则行数爆炸污染 cand）
CREATE VIEW jcline AS
SELECT sid, jc_line FROM (
  SELECT l.sid, try_cast(json_extract_string(t.h,'$.goalLine') AS DOUBLE) jc_line,
         row_number() OVER (PARTITION BY l.sid ORDER BY i DESC) rn
  FROM latest l,
       UNNEST(json_extract(l.payload,'$.oddsHistory.hhadList[*]')) WITH ORDINALITY AS t(h, i)
) WHERE rn=1;

WITH jc AS (
  SELECT s.match_id, s.home jh, s.away ja, s.ko_utc, g.jc_line
  FROM ckpt.jc_shift_matches s JOIN jcline g ON s.match_id = g.sid
  WHERE g.jc_line IS NOT NULL AND s.kickoff_utc IS NOT NULL),
m AS (
  SELECT jc.*, fu.sid, count(*) OVER (PARTITION BY jc.match_id) cand
  FROM jc JOIN corp.fixture_universe fu
    ON fu.home = jc.jh AND fu.away = jc.ja
   AND fu.kickoff BETWEEN try_cast(replace(replace(jc.ko_utc,'T',' '),'Z','') AS TIMESTAMP)
                      - INTERVAL 16 HOUR
                   AND try_cast(replace(replace(jc.ko_utc,'T',' '),'Z','') AS TIMESTAMP)
                      + INTERVAL 40 HOUR),
u AS (SELECT * FROM m WHERE cand=1)
SELECT count(*) n,
       round(median(u.jc_line + ah.close_line),3) med_sum,
       round(100.0*sum(CASE WHEN u.jc_line = -round(ah.close_line) THEN 1 END)/count(*),1) pct_round
FROM u JOIN corp.market_quote ah USING (sid)
WHERE ah.market='ah' AND ah.cid='8' AND ah.multi='盘1' AND ah.close_line IS NOT NULL;
-- n=147, med_sum=0.000, pct_round=64.6

-- cid8 符号实证（supremacy 校准）
SELECT q.close_line, count(*) n, round(avg(f.home_goals-f.away_goals),2) avg_margin
FROM corp.market_quote q JOIN corp.fixture_universe f USING (sid)
WHERE q.market='ah' AND q.cid='8' AND q.multi='盘1'
  AND q.close_line IS NOT NULL AND f.home_goals IS NOT NULL
GROUP BY 1 HAVING count(*)>=100 ORDER BY 1;
```

### 2.5 开售覆盖与单关开关（bronze latest 的 singleList）

72,125 场最新面上（`oddsHistory.singleList`，逐池 single 旗）：

| 池 | 列出的场数 | 单关开 | 占比 |
|---|---|---|---|
| CRS | 72,122 | 72,122 | 100% |
| TTG | 72,125 | 71,397 | 99.0% |
| HAFU | 72,005 | 71,278 | 99.0% |
| HAD | 69,848 | 5,930 | **8.5%** |
| HHAD | 72,125 | 503 | **0.7%** |

**hhad 单关基本不可得**（十年 503 场），HAD 也仅 8.5%；真正的单关主力是 CRS/TTG/HAFU。另有 885 场最新行无任何结算结果（实时面为主，见 Q5 风险 10），isCancel=1 为 0 场。

```sql
WITH s AS (
  SELECT l.sid, json_extract_string(t.s,'$.poolCode') pool,
         json_extract_string(t.s,'$.single') single
  FROM latest l, UNNEST(json_extract(l.payload,'$.oddsHistory.singleList[*]')) AS t(s))
SELECT pool, count(*) n_listed,
       sum(CASE WHEN single='1' THEN 1 END) n_single_on,
       round(100.0*sum(CASE WHEN single='1' THEN 1 END)/count(*),1) pct_on
FROM s GROUP BY 1 ORDER BY n_listed DESC;
```

---

## Q3 结算语义本地核对：整数线三向无 push

**官方结算 100% 符合 `margin + goalLine > 0→H / =0→D / <0→A`，69,614 场零违例。** 样本：bronze latest 行 `matchResultList` 同时含 HHAD 官方结果（combination ∈ H/D/A + goalLine）与 CRS 官方比分（"h:a"）的场（历史回填面；72,125 场中 71,240 场有结算行，69,614 场两池齐全且线可解析）。

- 判例样本：中国 3:0 马尔代夫，goalLine=-4，官方 HHAD 结果 = A（负）——`3-4<0` ✓，同时钉死**负=主让**；
- 官方规则同式（lottery.gov.cn 第八条示例：主让 1 球时 胜=分差>1、平=分差=1、负=分差<1）；
- **无 push/退款概念**：分差恰等于让球数时结算为「平」选项（正常开奖）；退款仅出现在无效场次（规则第二十二条）。这与半线亚盘（胜负二分+走盘退款）本质不同。

**与 `ScoreMatrix.hhad(goal_line)` 口径核对**（`apps/backend/src/goalx_backend/modelling/score_matrix.py` L139-150）：

```python
probs[_outcome_sign(int(h + goal_line), a)] += self.grid[h][a]
```

- 同式同号：`goal_line` 语义「主队让球数，-1 即让 1 球」与 JC goalLine（负=主让）**同号直喂，无需翻号**；
- `int()` 截断仅对非整数线有隐患——JC 面永远整数线（Q2.2），此风险在 JC 输入下不存在；docstring 也已声明半线用 `cover_prob`；
- **需翻号的是 cid8/源T 亚盘侧**（正=主让，`srct_market` L246 归一注释 + 本地实证）：`score_matrix_goal_line = -ah_line`。

```sql
-- 结算规则全库核对（st 视图见 Q2.3）
WITH x AS (
  SELECT sid, hhad_comb, try_cast(line_str AS DOUBLE) line,
         try_cast(split_part(crs,':',1) AS INT) hg, try_cast(split_part(crs,':',2) AS INT) ag
  FROM st WHERE crs IS NOT NULL AND hhad_comb IS NOT NULL AND line_str IS NOT NULL),
y AS (
  SELECT *, CASE WHEN hg-ag+line > 0 THEN 'H' WHEN hg-ag+line = 0 THEN 'D' ELSE 'A' END rule
  FROM x WHERE hg IS NOT NULL AND ag IS NOT NULL AND line IS NOT NULL)
SELECT count(*) n_checked,
       sum(CASE WHEN rule = hhad_comb THEN 1 ELSE 0 END) n_match,
       sum(CASE WHEN rule != hhad_comb THEN 1 ELSE 0 END) n_violation
FROM y;   -- 69,614 / 69,614 / 0
```

---

## Q4 hhad 变价行为：线变 vs 价变、节奏 vs had

**线变频率 = 0。** 71,521 场（silver）每场全轨迹 distinct goalLine = 1；bronze 72,125 场最新面 hhadList 同核（count distinct line per sid ≡ 1）。299,427 个保留事件全部是**纯价变**（三价组变化）。silver 的「盘口变=事件」设计（jc_silver story 19）在 JC 面上至今是零命中路径。外部规则「维持不变」（Q1）与实践完全一致：**线开售即定死，之后只调 SP 不调线。**

**价变节奏：hhad ≈ had，临场重聚集。** 每场事件数 hhad 中位 4 / 均值 4.15 / 最大 44，had 中位 4 / 均值 4.21 / 最大 58（同场对比：had 更活跃 14,091 场 vs hhad 11,743 场，等量 43,435 场）。76.0% 的 hhad 事件落在最后一个事件日（had 75.8%），61.6% 在末笔前 6h 内（had 61.5%）。销售窗（首末事件跨度）中位 34h（p10=0h, p90=61h）；有 kickoff 的 137 场：首笔距开球中位 **38h**（9-66h，开售即带线）、**末笔距开球中位 277 分钟**（p10=14min, p90≈11h）、**零开赛后事件**（SP 终盘冻结，固定奖金售止即冻结）。

```sql
-- 线不变（silver）
WITH hh AS (SELECT match_id, count(DISTINCT goal_line) n_lines
            FROM ev WHERE playtype='hhad' GROUP BY 1)
SELECT n_lines, count(*) matches FROM hh GROUP BY 1;   -- 1 | 71,521

-- bronze 同核
WITH gl AS (SELECT l.sid, json_extract_string(t.h,'$.goalLine') line
            FROM latest l, UNNEST(json_extract(l.payload,'$.oddsHistory.hhadList[*]')) AS t(h))
SELECT n_lines, count(*) FROM (SELECT sid, count(DISTINCT line) n_lines FROM gl GROUP BY 1)
GROUP BY 1 ORDER BY 1;                                  -- 1 | 72,125

-- 节奏 vs had
WITH per AS (SELECT match_id,
                    count(CASE WHEN playtype='hhad' THEN 1 END) n_hhad,
                    count(CASE WHEN playtype='had' THEN 1 END) n_had
             FROM ev GROUP BY 1)
SELECT count(*) both, median(n_hhad), round(avg(n_hhad),2), max(n_hhad),
       median(n_had), round(avg(n_had),2), max(n_had),
       sum(CASE WHEN n_had>n_hhad THEN 1 END) had_more,
       sum(CASE WHEN n_hhad>n_had THEN 1 END) hhad_more
FROM per WHERE n_hhad>0 AND n_had>0;
-- 69,269 | 4.0 | 4.15 | 44 | 4.0 | 4.21 | 58 | 14,091 | 11,743

-- 末笔距开球（137 场 kickoff 已知）
WITH hh AS (SELECT match_id, kickoff, published_at,
                   row_number() OVER (PARTITION BY match_id
                     ORDER BY published_at DESC, source_order DESC) rn
            FROM ev WHERE playtype='hhad' AND kickoff IS NOT NULL)
SELECT count(*), round(median(date_diff('minute', published_at, kickoff)),1),
       round(quantile_cont(date_diff('minute', published_at, kickoff),0.1),1),
       sum(CASE WHEN published_at > kickoff THEN 1 END)
FROM hh WHERE rn=1;   -- 137 | 277.0 | 14.0 | 0
```

---

## Q5 输出建议

### 资格面（分母）定义建议

1. **线资格**：整数线 + 三价全 >1.0（票 33 `_hhad_face` 同滤，票 36 已实现）。本地实证整数性 100% 满足——保留为 guard 而非筛选器（防未来格式变化）；
2. **覆盖**：不必按「是否开 hhad」过滤（100% 覆盖）；但 had 侧特征在 3.1% 场缺失（|线|≥3 全缺 had），had/hhad 联合特征须显式处理缺失；
3. **时间资格（PIT）**：末笔 = published_at ≤ kickoff 的盘前末笔（票 36 机械断言）。注意 silver 里 **87.6% 场 kickoff 为空**（71,521 中仅 137 场有值，jc_shift 实时面 2026-09 才开始）——PIT 断言依赖 kickoff 回填；在 kickoff 缺失场可用「零开赛后事件」的经验事实（末笔天然是终盘）兜底，但应在面定义里显式标注口径；
4. **单关约束进成本模型**：hhad 单关 0.7%（十年 503 场）→ 回测若按单注执行会高估可执行性；建议资格面默认按 ≥2 串过关计约束，或单关子集单独成臂；
5. **结算资格**：结算核对/标签面用 bronze `matchResultList`（69,614 场已验证）；885 场无结算行的（实时面为主）不入历史标签面。

### 线作为特征的构造建议

- `jc_hhad_line` 直接用原始 goalLine（**负=主让**），与 `ScoreMatrix.hhad(goal_line)` 同号直喂；与亚盘特征族（cid8，正=主让）**拼接时必须翻号**——建议在特征层统一到 ScoreMatrix 约定（负=主让），把 cid8 侧翻号；
- 线是**开售即冻结的静态变量**（零变线），不含时间更新信息；价格侧信息全在 SP 轨迹——`jc_hhad_cover=qh/(qh+qa)`（票 36 已建）是价格主载体，`jc_hhad_line` 提供格位（D 格质量 ~25% 的结构位置）；
- 建议新增候选特征：**JC 线与亚盘中线偏差** `gap = jc_line + ah_close`（med=0，|gap|≥1 占 12%——市场间分歧/定价偏差候选）；hhad 平局格去水概率 `qd`（整数线模态质量载体，票 36 已含）；
- 建模面提示：hhad 三向概率必须由比分矩阵整线三向推导（`ScoreMatrix.hhad`），不可用半线二分（`cover_prob`）近似——D 格承载 24-25% 真实概率质量。

### 机制风险清单

1. **「线变」面为零**：silver 盘口变事件路径（story 19）在 JC 面十年零命中——勿在策略中假设线可跟踪调仓；线一经开售即死；
2. **规则未禁止 ≠ 永不发生**：外部规则无变更机制、十年实践零变线，但若未来官方对个别场改线重开，silver「每场单线」假设与 `hhad_close_from_events` 的末笔线语义会静默失真——建议 bronze 摄入层加 `n_lines>1` 告警（当前 0）；
3. **单关稀缺**（0.7%）：执行约束与回测成本模型不符的风险；
4. **kickoff 大面积缺失**（silver 87.6% 空）：PIT 断言与「盘前末笔」依赖 jc_shift/回填补齐，未补齐前的末笔口径要显式声明；
5. **结算链路差异**：历史回填场 `matchResultList` 齐全，**近期实时场（2026-09 后）matchResultList 为空**（885 场）——实时结算需另接赛果端点，勿假设 bronze 最新行总有结果；
6. **srct 对齐桥损耗与选择偏差**：队名全等 join 501→147（名称变体 + srct 宇宙无亚洲联赛/国家队 + 9/22-10/9 摄取空洞）；gap 特征只在该子样本可构造，外推需谨慎；正式桥仍应等 `jc_srct_identity`（研究库迁移尚未应用，goalx-research.db 目前只有 backtest 表）；
7. **符号约定双轨**：JC goalLine 负=主让；cid8 亚盘正=主让（先例 cid8；本次净胜球分层实证）。跨面拼接翻号遗漏是高频低级 bug 面——建议常量/工具函数统一；
8. **数据位置易混**：jc 数据在 `~/goalx-data` corpus 树（bronze NDJSON + silver parquet + corpus.duckdb 视图），**不在** `data/goalx.db` / `data/goalx-research.db`；goalx.db 只读打开需 `immutable=1`（WAL 无旁文件）；
9. **票面数字过期**：「70,226 行、2019-03 起」与实测（74,062 行/72,125 场，2016-01 起）不符——下游引用以本笔记实测数为准，注意 silver（2026-10-06 构建）比 bronze 落后约 40 天；
10. **hhad-only 场（|线|≥3 全无 had）**：任何以 had 面为锚的特征/模型在这些场系统性缺失，且这些场恰是线最深、hhad 与 had 结构差异最大的尾部。

---

## 附：本笔记全部数字的来源面

- silver：`jc_sp_change_event` parquet（`silver_jc_sp_v1`，built 2026-10-06，71,521 场；`_meta.json`：events hhad 299,427 / had 291,772 / ttg 1,039,518，unexplained_gap=0）；
- bronze：`sp_history.ndjson.gz`（74,062 行 / 72,125 sid，fetched 至 2026-11-15 仍在增长——实时采集运行中，数字为当日快照）；
- 结算：bronze payload `matchResultList`（官方开奖结果，HHAD combination+goalLine、CRS 比分）；
- 单关：bronze payload `oddsHistory.singleList`；
- 亚盘：corpus.duckdb `market_quote`（cid8，盘1，open/close line+water）× `fixture_universe`（kickoff、比分）；
- kickoff：silver 冗余列（来自 `checkpoint.db.jc_shift_matches` 台账，实时面 501 场）；
- 源码：`apps/backend/src/goalx_backend/modelling/score_matrix.py`（hhad/cover_prob）、`data/ingest/jc_silver.py`（银层语义）、`data/jc_hhad_features.py`（票 36 特征面）、`data/ingest/srct_market.py`（AH 线归一注释）。

外部来源：[国家体彩网·单场让球胜平负游戏规则](https://www.lottery.gov.cn/bzzx/yxgz/20191119/1060334.html)（直接原文）、[中国竞彩网规则页](https://www.sporttery.cn/help/2968.html?gid=9)（乱码，句文经搜索摘要佐证）、[上海体彩规则页](https://www.shsportslottery.com/wfjz/2105876620.html)、[500 彩票网单关场次](https://trade.500.com/jczq/index.php?playid=312&g=1)。
