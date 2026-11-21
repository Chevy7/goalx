# srct-identity-repair 批 3 报告：修复模型和国际报价消费

2026-11-21。Spec [§二 批 3](spec.md) · 票据 [04](../../../.scratch/srct-identity-repair-20261121/issues/04-batch3-model-quotes-consumption.md)。

## 交付面

| 件 | 落点 | 说明 |
|---|---|---|
| 配对策略参数化 | `data/corpus_gate.py` | `PairingPolicy`（票数门槛/兜底开关/已知双方冲突拒配）；缺省=既有行为零变化 |
| Understat 名字身份轮 | `data/gold.py` | 双侧真名 ≥5 票双语映射、**禁比分+日期兜底**、`(中)` 中立场标记归一；GOLD_VERSION → `gold_features_v3` |
| fdhist 拒配闸 | `data/gold.py` | 兜底保留但 fixture 侧已知名与 hist 侧冲突即拒配（错配前置拦截桶） |
| 前后差分 CLI | `data/gold_repair.py` + `cli.py gold-repair-diff` | 逐 sid 特征列/滚动特征/回测输入三面差分 + understat 溯源账（match_id/源 team_id/路径/弃配原因） |
| CLV 主源反转 | `evaluation/clv.py` | duck_con 在场源T cid177 合格即取；旧 Odds API 收盘三级降为回退；basis 标签区分、历史行不重算 |
| 轨二外呼闸 | `config.py` + `tasks.py` | `track2_odds_api_pull` 默认 False=常态零外呼，跳过数入 `anchor_pulls_skipped_disabled`；开闸=显式备用口径 |
| 今日页基准标注 | `data/today.py` + 契约 | `HadQuoteStatus.eu_basis`（srct / legacy_odds_api / None）；契约导出+codegen 同车 |
| oddsapi 写口守卫 | `data/ingest/oddsapi.py` | 排除名单 (fixture, odds_api:book) 零写入（与 propline 同构） |
| 哨兵行级隔离 | v70+v71（`migrations.py`） | `quote_snapshot_exclusions`（错价行级）+ `quote_source_rescinds`（整对阻断定点解除）；append-only 触发器同款 |
| 683467 承接回填 | `data/ingest/propline.py` + CLI `propline-backfill-verified` | 归档 raw 零网络重读（outcome `side` 直读），105 观测 ×3 价回填入哨兵面 |

## 一、Gold 重接（427+2 / 4+行政）

**配对面换血**：understat 主源旧「名字空侧+联赛/日期/比分唯一候选」（审计坐实的 427 错场根因）改为双侧真名身份轮——学习轮从比分+日期高置信对收双语映射（≥5 票），配对轮按（联赛，映射主名×客名，比分，日期±3）唯一候选；**无兜底**（宁缺毋错：未学得映射/无候选/歧义全部诚实弃配）。fdhist 保留兜底（历史匹配率 0.993 依赖）但加拒配闸。

**差分总账**（before=49,239 行旧策略确定性重导 → after=同 49,239 行新面）：

| 桶 | 行数 | 说明 |
|---|---:|---|
| xg_changed | 4,318 | 含审计 427 修正（三例逐值复核全中）+ 覆盖率提升的正常重配（F1 全序修正后终数） |
| xg_dropped | 5 | 2 待裁隔离（见下）+ 名字未学得映射的边缘行 |
| fd_stats_changed | 3 | QPR/锡瓦斯/加斯安泰普技统+收盘价恢复 |
| admin_flag_flip | 1 | 2233293 恢复正常样本 |
| other_changed | 3 | 仅 `*_close_dispersion`——当日市况面（market_quote）增量引起的书集漂移，非配对面 |

审计钉死位逐 sid 机器复核（证据件 `audit_review_sids`）：

- **427 修正三例**：`1149437` 赫塔菲–塞尔塔 xG 0.822/1.842→0.864/1.602；`1585287` 国米–桑普 1.756/2.364→1.925/0.963；`2596616` 奥萨苏纳–莱加内斯 1.306/0.608→1.763/1.339——与审计表逐值一致（正确原场按名重配）。
- **2 待裁隔离**：`1915276` 维罗纳–罗马（行政比分≠赛场结算比分）xG→NULL；`2995512` 雷恩–巴黎（主客顺序待核）understat 退出、源T 补位 1.07/1.91。两例移交批 5 人工通道，不硬凑。
- **4 fdhist 错场全恢复**（非隔离）：`1557954` 射门 NULL→21-7、Pinnacle 收盘 5.89→2.59；`2233020` 5-18→13-6、1.82→1.95；`2233015` 13-6→5-18、1.95→1.82（`(中)` 中立场标记归一后按名恢复——审计别名学习同法）；`2800322` 尼斯–梅斯射门 2-2→22-16（xG 连带修正）。拒配闸计数 `fd_fallback_refused=4` 恰为审计四例（全部走兜底被拦，正确行经名字轮入面）。
- **行政误排/漏排**：`2233293` 加拉塔萨雷–费内巴切 admin True→False、射门 13-2/收盘 2.07 恢复（错误判定行被拒配，正确行 32425 按名配对）；`2233206` 维持 True（其正确行本身落排除窗——审计口径）；`2233252` 维持 False（漏排在案：其 fdhist 行日期偏移 4 天超窗、按既有规则不标记——hist 行不硬拉窗，证据留档移交人工）。

**新配对面**：understat 配对 19,310（旧面 15,575——名字轮解除同联赛同日同比分撞车歧义后覆盖率 +3,735）、no_candidate 2,522、no_mapping 188、歧义 0；fdhist 配对 38,392；xg_srct 3,650。逐行溯源账（match_id/源主客 team_id/路径=via_name/弃配原因）在全量证据件。

**滚动与回测输入差分**：十年面口径（已赛+非行政+11 联赛）before 40,579 → after 40,580 行（2233293 行政翻正入场，`decade_face.entered=1`）；`build_lag_features` 前后各跑一遍，18,763 sid 的滞后特征变化（xg_for/xg_against 及连带 shots 族）——即依赖回测（研究库 23 个 run 清单留档）当日重跑会看到的输入变化；**历史 run 版本保留不重算**（不变量），重训属后续独立决策。

## 二、主源职责（CLV/轨二/今日页/价格偏差）

- **CLV**：`_closing_prob` 反转——语料链场源T cid177 合格即取（basis=`srct_1x2_closing`），缺席才回退旧 Odds API 收盘三级（pinnacle→betfair_ex→consensus，basis 原标签）。双源异价以源T 为准、basis 可区分；已落库历史行不重算。
- **轨二**：定向锚拉取（旧 odds_api 事件绑定场）受 `track2_odds_api_pull` 闸，默认关=常态零 Odds API 外呼（corpus 链场证据直读源T）；跳过数入任务统计，开闸即显式备用口径（anchor_pulls 记录留痕）。
- **今日页**：`eu_basis` 字段明确所示国际价基准（srct=语料桥唯一真值；legacy_odds_api=无链历史快照；None=两源皆无）——契约导出+codegen 同车提交。
- **价格偏差**：既有读口已源T 优先（`_eu_rows_asof` 双给即语料、`close_face` 标注 legacy），本批无需改动。
- **oddsapi 写口**：排除名单同闸补齐（不可用名单约束新采集）。

## 三、PropLine 哨兵承接（683467）

- **v70 行级隔离**：`quote_snapshot_exclusions` 种子=错绑时代 (722, propline:pinnacle) 全部既有行 144（48 观测=批 0 冻结 45+3 after-freeze，冻结对账 45/135 维持双双 True）；`quote_source_rescinds` 定点解除整对阻断（append-only 原行保留——阻断史与解除史并读）。
- **归档回填**：659 份归档 raw 零网络重读，105 份含验证事件 683467。生产解析器按 outcome 名推导主客（票 35 纪律）对短名（"Monaco" vs "AS Monaco"）整书丢弃——这正是哨兵当年只采到错绑事件价的原因之一；回填走 outcome `side` 字段直读（事件身份已由批 1 双侧重验钉死），105×3=315 行入库（meta=`srct-identity-batch3`）。
- **承接验证**：哨兵第二源腿自此可读——triplet (1.4167, 5.13, 7.84) 来自隔离集外的验证行；错价 144 行在读口逐行排除。守卫账：store 写口对已解除对重开（正确重绑新行可入）、对未解除排除对维持零写入；自动 join 仍禁（显式通道单点放行不变）。

## 四、运维与事故注记

- **无需重启**：serve 栈每 flow run 重导工作树，批内代码进树即生效；轨二闸默认关即刻生效；08:40 gold 定拍与批内重建幂等同面（确定性）。
- **事故 1（前后差分首跑）**：`gold-repair-diff` 首跑在重建完成后崩于 JSON 序列化（duckdb datetime 非原生类型），before 内存快照丢失。恢复：从同输入按旧策略（空名 understat+缺省策略+无(中)归一）确定性重导 before（脚本 `.scratch/.../recover_before_diff.py`），差分语义=纯批 3 配对面差。重导 sha 与审计冻结面不等（当日 understat/fdhist/silver 输入漂移），行数 49,239 恰等。已修：序列化 `default=str`。
- **事故 2（v70 表形）**：v70 首版（键=observation_id）被事故 1 的首跑先行应用到生产库，随后代码把键修为快照行。按「已应用迁移永不回改」纪律走 v71 就地补齐（新表 IF NOT EXISTS 建立首版种子经 observation join 映射成快照行种子——天然不含回填新行——首版表移除）。fresh 库两版顺序执行无感。
- **回填首跑半程**：`propline-backfill-verified` 首版按 event_id 收敛多观测（只落 1 拍）+ 表形事故致验证段崩；已改逐观测落库，315 行补齐（首跑 3 行被唯一键吸收为 duplicate）。

## 五、遗留与移交

- 2 待裁（1915276/2995512）+ 2233252 漏排复核 → 批 5 人工通道。
- understat no_mapping 188 行（队名票数不足）诚实留空；覆盖提升后如需再收，走别名供给（ADR-0013）扩票而非降门槛。
- 滚动面 18,715 sid 变化需重训才变现为模型读数——历史回测版本保留，重训属独立决策（新指纹另立）。
- understat 溯源账可随时确定性重放（`gold.understat_pairing_ledger`）；全量差分在 `~/goalx-data/reports/gold-repair-batch3.json`（8.8MB）。

## 证据

| 件 | SHA-256 前缀 |
|---|---|
| `evidence/gold-repair-batch3.json`（仓内裁剪视图 122K） | `f0a6092d92040eb2…` |
| `~/goalx-data/reports/gold-repair-batch3.json`（全量） | `3f611f36c150367b…` |

## 评审记录

**内嵌 code-review（Spec + Standards 两轴，2026-11-21）**：

- Standards：零硬伤。八条判断项修六——drop 分桶判据抽 `_names_mapped` 共用、
  循环内重复查询 hoist（wrong_price_ledger / backfill）、`setattr` 字符串耦合
  改显式赋值、`eu_basis` 收紧为 Literal、trim 注释与实现对齐、
  `default_evidence_path` 深度跳加脆弱性注记。两条不修：条件 SQL 双生
  （两种查询形状语义并存，重构风险大于收益）与 `_decide_round_one` 三布尔
  返回（单调用点+测试钉行为）。
- Spec：三条修——回测差分补 `decade_face` 节（十年面口径 before/after 行集
  差，行政翻正跨面显形）；「同刻四场重放只可给正确对阵挂价」测试落位
  （四事件 raw 重放断言仅验证绑定事件挂价）；`excluded_quote_snapshots`
  文档钉为行级隔离读侧规范 API（哨兵读口内联同款谓词）。两条记档不修：
  CLV 源T 优先对无链场走确定性名匹配（与生产 probes 回填同一解析器，
  主源职责的既有口径）；before 面为旧策略重导非审计冻结面（事故 1 已
  披露，行数恰等、输入漂移致 sha 不等）。

**correctness-review（第三轴，2026-11-21）**：零阻断项；四低危全修——

- **F1（确定性洞）**：`fetch_understat` ORDER BY 无唯一决胜键而学习轮的
  交错语义使行序承重（生产 2,058 个并列键组，同键行谁先谁后决定映射票
  归属）——fdhist 取数钉全序而 understat 未钉，字节级确定性押在 DuckDB
  未承诺的并列稳定性上。修：ORDER BY 补 `home_team, away_team, match_id`
  （match_id UNIQUE=全序）。
- **F2（v71 种子甄别）**：首版表形迁移 join 不能甄别错绑行与回填行——
  错绑观测与验证事件共享同拍 observation 是生产真实形态（48/48 重叠），
  中间态恢复库会把正确行误扫进 append-only 隔离表（不可逆）。修：join
  补 meta 回填标记排除 + 回归测试（共享 observation 的错/回填双行钉死）。
  生产序（v71 先于回填应用）侥幸无伤，已核 0 误扫。
- **F3（视图改穿）**：`trim_for_repo` 空配对分支直写共享嵌套 dict 会改穿
  调用方 report。修：账体浅拷贝 + 不变式回归测试。
- **F4（恢复通道失修）**：恢复脚本 `trim_for_repo` 调用签名落后于代码
  （重跑必炸）。修：签名对齐（后台刷新任务实锤撞上，证据即修后产物）。
- 记档不修：CLV 名匹配面（既有生产解析器口径）、v70 首版表形（未进
  git，行为由生产库状态反推）。

探针干净面：v70/v71 双形态路径、excluded_fixture_sources 五调用点语义、
CLV 存量行不重算、回填幂等/半程崩溃、eu_basis 分发、轨二闸、缺省
PairingPolicy 零变化、(中) 归一、PIT 断言、ADR-0008、恢复脚本
monkeypatch 无泄漏（独立进程+finally 还原+temp store）。
