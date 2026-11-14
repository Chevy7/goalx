# 研究 03：球员画像族免费外部数据源现实性 + 七族缺口免费替代源

> 调研日期 2026-11-15。库内读数全部只读查询（corpus.duckdb / bronze ndjson / sqlite），未跑任何采集；
> 外部可达性本机家宽 curl/httpx 实测（UA Chrome/129，与仓内 ingest 客户端同型）。
> 代称纪律：全部 web 检索用中性学术词（如 "football expected goals statistics website offline"），
> 具体源名未入任何检索词；源名只出现在直连 URL 与本档正文。

## 〇、结论速览

1. **球员画像族分诊不必付费**：身价轴免费面（TM 冻结快照 2000→2026-06）完整够十年回放；统计轴免费面
   双源（库内事件聚合 × 快照 appearances）；打法/对位轴只有粗粒度免费面（首发率/阵型/事件聚合），
   **事件级细粒度免费无连续源**——该粒度若为毕业前提才触发付费评估。
2. **最值得先接的免费源 = dcaribou 冻结快照**（CC0、DuckDB 直查、无 WAF、无登录、
   12 表：身价 65.6 万行+出场 189 万行+阵容 317 万行+转会+身份字段全），CorpusScope 15 联赛覆盖 14/15（独缺英冠）。
3. **两个在库免费源的现实性警报**：Understat 全站停机中（"We will come back soon"，库内数据断在 2026-11-01）；
   TM 出现 Contentpass consent 层新信号（数据中心 IP 已不可达致社区管道停更——与仓内 EdgeOne-567 教训同构，家宽仍通）。
4. FBref 维持出局（403 墙今日复测仍在 + 人裁否决档在案），墙外截戳 2026-11-15：FBref/WhoScored/Sofascore/SOFIFA/
   footballxg/footystats 全 403。

## 一、库内基线（球员画像族已有面，全部只读实测 2026-11-15）

| 面 | 实测/出处 | 备注 |
|---|---|---|
| XI+替补（pid 级） | `bronze/srct/match_detail.ndjson.gz` 108,704 行；**全 XI 38,765 场**（全联赛口径）；样例 `{"pid":"70302","num":"1","name":"德赫亚"}` | 名字=中文、pid=源T 稳定球员 id。CorpusScope 口径全 XI 19,044 场，**U 形**：2016-18 与 2025-26 两翼密、2019 半、2020-24 死区（`.scratch/lineup-edge/spec.md` 票 01） |
| 比赛事件流 | detail 页"事件流清洗串"（e2e 单场 32 事件：进球/牌/换人）| 球员级进球/牌/替补聚合的原料（KEY/射手榜先例：lineup-edge 票 02） |
| 队级阵型/裁判/教练 | detail meta（home_formation 非空 69,293/108,605；2023 起 96-100%）| vision-20261108/research/07 |
| xG（比赛级） | `match_features`：understat 15,575 行（2016-01-02→**2026-11-01**）、srct stats 4,274 行（2024-08-09→2026-11-10）| Understat 面**只队级**（票 45 红线"不碰逐射门/球员级"） |
| 教练履历 | TM 免费页采先例：11 联赛 2016 起、2026-11-10 实测全 200（`data/ingest/tm_coach.py`）| 本票身价线可复用的工程模式（httpx+tenacity+limits+2s 间距） |
| 语料范围 | CorpusScope 15 联赛（`data/leagues.py`：五大+英冠+荷葡土比苏瑞挪+欧冠欧罗巴）| 覆盖分母 |

## 二、源×可得性矩阵（球员画像族）

| 源 | 覆盖（联赛×赛季×粒度） | 更新频率 | 获取方式/WAF | 历史深度（十年回放？） | lineup 桥接成本 | 判定 |
|---|---|---|---|---|---|---|
| **A1 冻结快照（dcaribou/transfermarkt-datasets）** | 65 赛事（五大/荷葡土比苏瑞挪/欧冠欧联欧会/国内杯/国家队赛；**英冠 GB2 缺**）；球员级身价+出场+阵容+转会+事件 | **已冻结**：终版数据至 2026-07-06，无 ETA（GitHub discussions/383：上游页从 GH Actions runner 不可达） | **免登录直下**：R2 公开桶 DuckDB/分表 CSV（zip 241MB，HEAD 200 实测）；**无 WAF**；LICENSE=CC0 | `player_valuations` 656,301 行/41,528 球员/**2000-01-20→2026-06-12**（实测逐年计数）；appearances 1.89M（README）| 快照 players 表 50,149 人带 name+**DOB**+position+foot+height+club → 确定性键（club×DOB×规范姓氏）+人工确认队列 | **接（第一优先）** |
| **A2 TM 直连页**（profile/现值） | 全球联赛（**含英冠 GB2**——快照缺口的互补）；球员级 | 现值页带 last-update（实测 22/07/2026）；重估节奏实测 ~2 点/人/年（快照密度：3-5 月/10-12 月集中） | 家宽 curl 200（profile 127KB 实测）；**新信号**：consent/Contentpass 层（页尾"Contentpass-Abo 或接受追踪"二选一文案）+ 历史身价序列不再内嵌（marktwertverlauf 页 datum_mw=0，de/com 双域实测）；数据中心 IP 不可达（A1 停更根因旁证）| 现值+履历页全史；**历史身价序列页需解 consent/找 AJAX 通道**（未深逆向） | 同 A1；tm_coach 模式直接复用 | **接（第二优先，前向供给+英冠补缺）**；consent 墙注记 |
| **A3 Wikidata（P2446 桥）** | 带 TM 球员 id 的条目 **221,036 人**（SPARQL COUNT 实测）；zh 标签/zhwiki 覆盖未精确核（SPARQL 限流，按部分覆盖设计） | 社区持续更新，无 SLA | 免费 API/SPARQL，无 WAF（有限流，礼貌间隔即可） | 全史 | 辅助消歧：拉丁名↔TM id↔中文标签（部分） | **桥辅件** |
| **B1 Understat（球员级扩展）** | 五大+俄超 2014/15+；球员级=逐人页（射门/xG/xA） | 原日更（库内 cron 09:20）→ **现全站停机**（"We will come back soon"，httpx 复刻库内客户端实测 2026-11-15；库内数据断在 2026-11-01；公开检索佐证站点离线无 ETA） | 无 Cloudflare（停机前）；robots.txt 全站 Disallow（个人研究低频纪律在案，票 45）| 2014/15 起 | 球员拉丁名+队拉丁名 → 既有英文三级桥可复用 | **挂起至站点恢复**；不阻塞本族分诊 |
| **B2 StatsBomb open data** | **80 联赛-赛季选摘**（梅西 18 季+世界杯/欧洲杯等一次性样本），非联赛连续（vision-07 已核） | 不定期 git push | GitHub raw 直下，无 WAF；非商用需署名 | 选摘面 | StatsBomb 独立 id 空间，一次性名字桥 | **研究语料/方法论先验**，不入管道 |
| **C1 墙外源截戳（2026-11-15 全 403 实测）** | FBref（Stats Perform 授权面）/WhoScored/Sofascore/SOFIFA/footballxg.com/footystats | — | **403 全员在墙**（本机家宽+浏览器 UA）；FBref 出局=三档在案（R13 WAF 实测、R16 Opta 下架、method-audit-20261114 D10 人裁否决）+今日复测 | — | — | **弃**（沿用既判，无翻案证据） |
| **D1 库内免费面（对照行）** | XI 38,765 场+事件流+xG 队级+官方 SP 史 2015+（HAD/HHAD/TTG 多笔时序）+Elo 自算 2016+ | 夜班+当期班 30min 拍 | 已在库，零成本 | XI/事件面=两翼窗（2016-18+2025-26；2019 半、2020-24 死区）；身价/赛果/Elo 面 2016+ 完整 | 锚本身 | 分诊的地基 |

## 三、身份桥（源T pid+中文名 → 外部源）成本评估

- 锚：全 XI 场的 `pid`（源T 稳定 id）+中文名。**DOB 缺失**是消歧关键短板（球员重名多）。
- 路径 A（推荐）：快照 players 表 `club×date_of_birth×规范姓氏` 确定性键 → 歧义进人工确认队列
  （完全复用 `source_match_links`/`team_aliases`/定则 1 模式：确定性键→候选→manual 队列，禁 LLM 自信合并）。
- 路径 B：Wikidata P2446（221K）拉丁名↔TM id 辅助；zh 标签覆盖不全，不作主键。
- 路径 C（开放探针，零成本先验）：源T player 页若带拉丁名（教练面已实证英文先例，`srct_identity.py`），
  则 pid→拉丁名一跳——**待当期班客户端一次探针落档**（本票只读纪律未执行）。
- 成本量级：一次性映射表 + 人工走查批次，估 1-2 天工程；比队级桥重（无 DOB 需回源补），但锚面只有 XI 球员
  （两翼窗约几千名球员），非全量 50K。

## 四、付费源价格记录（只记录，不深评；价格为仓内 2026-09 档案价，未复核现价）

| 源 | 价格 | 覆盖要点 | 仓内档 |
|---|---|---|---|
| API-Football（api-sports） | 免费档 100 请求/天+赛季 gate；Pro $19/月 | 球员统计/阵容/伤停，联赛面宽含亚洲 | R02/R17（挂伤停触发先例） |
| Sportmonks | Free 丹超+苏超；Starter €29/月 5 联赛；Growth €99/月 30 联赛；xG add-on €19+/月 | xG 面含 J1/澳超/荷甲/葡超/欧冠（K 联不在），2024/25 起，厂商不透明 | R17 §七（已弃） |
| The Odds API | 免费 500 credits/月；付费自 ~$30/月 | 赔率快照/历史 | R13/R17（在用免费档） |
| Opta（Stats Perform）/StatsBomb 商业/Wyscout（HUDL） | 报价制（企业级，无公开价） | 事件级/tracking 级全量 | 无档（本票首录） |
| X API | $100/月 | 舆情 | R13（超预算弃） |

## 五、七族库内缺口 × 免费替代源盘点

| 族 | 库内面 | 缺口 | 外部免费替代 | 判定 |
|---|---|---|---|---|
| ①玩法分型 | 官方 SP 史（HAD/HHAD/TTG 2015+，多笔时序） | CRS/HAFU 官方史未采（已裁不参与） | 无（竞彩口径独有） | 库内足 |
| ②联赛分层 | fixture_universe/Elo 自算 2016+/fdhist 收盘 | — | — | 库内足 |
| ③战意 | 源T analysis 积分榜×2+近况+Guardian 1999+ | — | — | 库内足 |
| ④赔率序列 | 1x2d 百家全轨迹（**era 断点 2023-24 起**，`leagues.py` ERA 常量）+fdhist 收盘 2016+ | 2023 前无逐笔轨迹 | 无免费源（OddsPortal 页采挂候选不动作，R17 §六） | 库内足（era 分层已是 gold 口径） |
| ⑤书商分歧 | 1x2d 百家行+AH 15 家/OU 17 家初即时终 | — | — | 库内足 |
| ⑥市场语言 | 同④+JC 官方变价事件 | 同④ | 同④ | 库内足 |
| ⑦球员画像 | XI/事件/xG 队级 | 身价/球员统计/细粒度打法对位 | **A1 冻结快照（必接）+A2 TM 直连（次接）**；细粒度事件面免费无源 | 本票矩阵 |

附带：ClubElo 全球性不可达（2026-09-27 定案）→ 自算 Elo 已落地，无需外部替代（collection-spec 变更日志）。

## 六、推荐次序 + 免费/付费判定

**推荐次序**：
1. **A1 冻结快照**——一步补身价+出场+阵容+转会+身份锚；零 WAF 零登录 CC0；分诊语料即取即用。
   风险=前向断供（2026-07-06 冻结），分诊用历史面无碍。
2. **A2 TM 直连 player 面扩展**（tm_coach 模式推广）——前向现值低频补丁 + 英冠 GB2 补缺；
   consent 层/数据中心封锁风险注记：维持家宽 serve 选址（EdgeOne-567 同构教训）。
3. **A3 Wikidata P2446 桥**——辅助消歧，成本≈零。
4. B1 Understat 球员级——挂起至站点恢复（恢复探针=库内 cron 自然重试）。
5. B2 SB open data——方法论先验样本，按需。

**「免费面即可分诊 vs 必须付费才可判」判定**：
- 身价轴：**免费面即可分诊**（快照 2016→2026.6 完整；14/15 联赛；英冠可 TM 直连补）。
- 球员统计轴：**免费面即可分诊**（库内事件聚合 × 快照 appearances 双源；英冠+2026.07 后增量分诊期不阻塞）。
- 打法习惯轴：**粗粒度免费可分诊**（首发率/队阵型/位置号/进球牌事件聚合，两翼窗）；**事件/射门级细粒度=免费无连续源，须付费才可判**（或降粒度毕业）。
- 对位优势轴：**进球面粗先验免费可分诊**（球员×对手队进球面，库内事件即可构）；**防守对决级须付费才可判**。
- 族级总判定：**分诊阶段不设付费前提**；付费触发条件预写=「分诊阳性且毕业执行方案要求事件级细粒度或 2026-27 当季连续球员面增量」——届时 API-Football Pro $19 档为最小试价位，Opta 级报价另询（符合人裁：付费可行性后置输出，不采购）。

## 七、风险与开放项

- **Understat 停机**：库内队级 xG 前向断供（2026-11-01 起）；恢复前 2026-27 赛季 xG 特征退化到源T stats 面
  （2024-08 起有、含五变体）。票 45 管道无需改动（幂等重试），需在族⑦/②分诊报告里注明 xG 面 era。
- **TM consent 层演化**：历史身价序列页的内嵌数据已撤（datum_mw=0 双域实测）——A2 先接"现值+last-update"
  低频面（无 consent 可读，实测），历史序列通道待一次带浏览器会话的深探（未做，本票纪律）。
- **A1 停更无 ETA**：若长期不恢复，前向身价增量唯一免费路径=A2 现值页采（每球员 1 请求，窗口期批量）。
- **源T player 页拉丁名探针**：身份桥路径 C 的先验，一次探针即可落档（当期班客户端，非本票只读面）。
- 检索纪律自查：本次全部检索词中性（2 次，均为学术/中性描述词），具体源名未入检索词；源名仅出现在
  直连 URL 与本档正文。

## 引用（仓内一手档）

- `.scratch/goalx-quant/research/13-supplementary-data-sources.md`（2026-09-12 可达性实测：FBref 403/WhoScored/SofaScore 弃/FotMob 逆向）
- `.scratch/goalx-quant/research/17-source-reevaluation.md`（Understat 纯 JSON 重评、WAF 档、付费台账、五条工程定则）
- `.scratch/goalx-quant/collection-spec.md`（源T 六端点规格、era 事实、官方伤停端点附带发现、ClubElo 定案）
- `.scratch/lineup-edge/spec.md` + 票 01/02（XI 覆盖 U 形、PIT 红线、KEY/射手榜操作化）
- `.scratch/vision-20261108/research/07-football-domain-knowledge.md`（SB open data 80 赛季实测、WhoScored ToS 红线、FBref 应弃）
- `.scratch/method-audit-20261114/research/05-internal-baseline.md` D10（FBref 等人裁否决档）
- `apps/backend/src/goalx_backend/data/ingest/tm_coach.py` / `understat.py` / `srct_identity.py` / `data/leagues.py`（工程模式与语料范围）
- 外部一手（直连实测 2026-11-15）：dcaribou/transfermarkt-datasets（README/LICENSE/discussions/383/R2 直下）、
  transfermarkt.com/de player 页、query.wikidata.org P2446 计数、understat.com 维护页、403 截戳六源。
