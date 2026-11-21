# 批 1 报告：重建源 T 身份与竞彩全目录

日期：2026-11-21。Spec：[spec.md §二 批 1](spec.md)。票据：`.scratch/srct-identity-repair-20261121/issues/02`。
评审修订：三轴 review 后语义修订一轮（strict 统一佐证闸+tier4 回放恢复，`jc_srct_catalog_v2`），数字以本版为准。

## 交付面

| 件 | 落点 | 说明 |
|---|---|---|
| 全赛事日页目录 `day_catalog` | silver `silver/srct/day_catalog/`（单文件 parquet）+ duckdb 视图 | raw 日页**无 CorpusScope 过滤**直读：1,717,070 sid / 3,435 联赛标签 / 3,976 页（2016-01-01→2026-11-19，404 伪 200 页 0）；改期重挂 sid 828 个（first_day/appearances 列留痕）；开球标签异常 0、形状跳行 110 |
| v2 目录身份面 | 研究库 `jc_srct_catalog` 三表（RESEARCH_MIGRATIONS v8，面版本 `jc_srct_catalog_v2`） | v1 桥（v7 三表）原样保留，批 5 才有版本地切换读口 |
| 对平报告 | CLI `srct-identity-reconcile`；[evidence/reconcile-batch1.json](evidence/reconcile-batch1.json)（含瑞典超 2,055 逐项清单） | 全官方 ID 按原因对平 + 新旧对照 + 七组交叉账 |
| 683467 双侧重验 + 显式绑定 | CLI `propline-verify-bind`；运行库 `propline_verified_binds`（migrations v66） | 已验证并应用于生产库（§五） |
| v67 补种 | migrations v67 | 修复批 0 第五行排除种子未达生产库的数据缺口（§六） |

## 一、分母与覆盖（对照冻结基线 72,196 ID）

冻结底稿 `official-identity-baseline.jsonl.gz`（SHA-256 `31b7730e…`，与 spec 钉值一致）逐行入账；生产 bronze 新增 11 ID 单列。

| v2 面终态 | 数 | 备注 |
|---|---:|---|
| 官方 ID 进面 | **72,207** | = 基线 72,196 + 新增 11；消失 0 |
| linked | **67,853**（94.0%） | v1（15 联赛）29,943 → 全联赛 67,853 |
| strict（严格消费资格） | **67,749** | 联赛门内 tier1/2 直链 + 佐证后的 league_free/tier3/tier4 |
| candidate（派生链无佐证） | 104 | 历史状态保留、严格消费禁入 |
| miss 挂因 | 4,344 | name_unresolved 3,309 / league_day_empty 1,010 / league_absent ~518 等 |
| ambiguous | 10 | 变体词典件 767 行（收获含派生链，审计面） |

**旧组交叉账**（基线七项去向 × v2 终态）：

| 旧组 | 数 | v2 linked | 其中 strict | v2 miss | 判读 |
|---|---:|---:|---:|---:|---|
| 旧圈外（v1 scope 外联赛） | 39,514 | **35,554** | 35,475 | 3,950 | 日职/美职/巴甲等大盘恢复（90.0%） |
| linked 比分 ok | 29,838 | **29,838** | 29,838 | 0 | 直链全数保留 |
| 缺瑞典超主档（league_absent） | 2,053 | **2,044** | 2,041 | 9 | 瑞典超近乎全恢复（99.6%，§二） |
| linked 比分冲突 | 88 | 88 | 70 | 0 | 直链保留；18 条无佐证链降候选（不静默放大） |
| 球队未解（name_unresolved） | 338 | 40 | 38 | 298 | 变体回放解出 40；其余真缺口单列待查 |
| 联赛日期窗无候选 | 314 | 272 | 272 | 42 | 目录日页覆盖更广，恢复 86.6% |
| linked 缺比对值 | 17 | 17 | 15 | 0 | 直链不需比分佐证；2 条派生链降候选 |
| 圈内尚未进桥 | 34 | 0 | 0 | 34 | 全部 league_day_empty=冻结后新增的在售/未完赛场次（完赛日页未到；在售发现接线见 §七） |

新增 11 ID 同口径（在售未完赛，league_day_empty）。

## 二、瑞典超交集（2,055 JC ID × 2,623 目录 sid）

改名词表根因修复：CorpusScope 字面量「瑞超」≠日页标签「瑞典超」→ `JC_LEAGUE_TO_CATALOG["瑞超"]=("瑞典超",)`（女足/瑞典甲标签绝不前缀并入）。

- JC 瑞超 ID 进面 2,055（基线 2,053 + 新增 2）：**linked 2,044**（tier1 463 / tier2 302 / tier3 842 / tier4 437），distinct sid=2,044；
- 未链 11：name_unresolved 5 + league_day_empty 6（逐例候选在 meta.context_candidates）；
- 目录侧 2,623 瑞典超 sid 中 2,044 被认领（其余为 JC 未售卖场次）；**逐项清单 2,055 行在 evidence/reconcile-batch1.json 的 sweden.pairs**。

## 三、旧链复现与撤回（安全底线）

| 项 | 数 | 判读 |
|---|---:|---|
| 基线 linked（29,943）撤回 | **0** | 无一旧链丢失（含 88 冲突链与 17 缺比对链） |
| 双侧皆链的 sid 翻向 | **0** | 无一既有链改指别场 |
| 新增确认（基线非 linked → v2 linked） | 37,910 | 圈外 35,554 + 瑞典超 2,044 + 其余散布 |
| sid 漂移 / 理由变化 | 0 / 9 | 理由变化全部 miss→miss |

**strict 语义（spec §一「跨赛事兜底与派生链须验直接或独立佐证」的统一实现）**：联赛门内 tier1/2 双侧直链（双侧名+日+联赛三腿直证）恒 strict；league_free 兜底（联赛腿缺席）与 tier3/4 派生链（含派生别名回放——循环自证的可能路径）须 `score_check=ok`（结算比分独立佐证，比分与队名证据正交）才 strict，否则 candidate。评审初版曾把 tier4 全量退役（withdrawn 1,893），复审按 spec「须验佐证而非隔离」恢复回放+佐证闸——1,892 条有 v1 比分佐证的旧 tier4 全数保留为 strict，1 条无佐证降候选。

## 四、验收面复现（spec Testing）

- **2025-08 圈外窗**：v1 scope 外联赛 × 变价月 2025-08 = **124 ID；双名唯一（tier1/2）且比分相符 = 65**——与审计人工逐对复核数**恰等**（65/124）。另派生链 59（审计口径不认，单列；其中 0 miss）。
- **日职三钉**：JC 2033323/2033324/2033325 → sid 2701852/2701847/2701849 **三钉全中**（v2 面读口可查）。
- **运行面一致性**：match_codes(jingcai) ∩ source_match_links(srct,linked) 共享样本 **336/336 同 sid、零冲突**（30 例运行面已链而官方历史台账尚无该 JC ID——前向链先行，单列）。spec「共用确认条件」的运行侧改造（source_match_links 侧同样接佐证闸）随批 5 版本化发布同车——本批双侧条件经 336 例共享样本证一致。
- **双挂（多 JC ID 认领同 sid）**：23 例。含 spec 回归钉 sid 1130588：JC 80817（无效场次，score_check=unavailable）与 80932（3–1，ok）两笔销售分别留存，**3–1 不传播给前者**。重售/改期销售凭证逐例查证与批 2 改期/重售核对同车（spec §一「改期、冲突与手工裁决」）。
- **反例回归**（等长改名/主客倒置/改期/同名跨联赛/女足标签/同刻双场）：单测钉住（`test_jc_srct_catalog.py` 18 例 + `test_srct_day_catalog.py` 8 例 + `test_propline_verify_bind.py` 10 例）；league_free 兜底只在全域双名唯一时放行并 meta 留痕。
- **抽样核查**：审计（strategy-data-atlas）的人工逐对复核（65/124、三钉、1130588）未被本引擎用于调参，其数字被机器复现=留出样本核查通过；成层抽样复核协议随批 5 验收材料落。

## 五、683467 双侧重验与显式绑定（批 0 悬案收口）

- 证据面：归档 raw（`data/observations/propline/`，90 份观测，2026-11-19T08:59Z→11-21T05:30Z 稳定一致）——事件 683467 = **AS Monaco vs AJ Auxerre**，commence 2026-11-21T19:45:00Z（与 fixture 722 开球 delta **0.0 分钟**），sport=soccer_france_ligue_one。
- 双侧名：129 摩纳哥 aliases ∋ AS Monaco（odds_api）；402 欧塞尔 aliases ∋ AJ Auxerre（srct_en/transfermarkt）。批 0 污染别名（Racing Club of Lens/Toulouse FC）在排除名单，验证通道天然不吃。
- 对照组：事件 683463（朗斯 vs 图卢兹，同刻）双侧名关 **双 False**——批 0 冷启动错绑场景被显式通道拦下。
- **已应用**：`propline-verify-bind --fixture 722 --event 683467 --apply`（2026-11-21T05:56:45Z，evidence JSON 全量入 `propline_verified_binds` 审计账）。
- 止损口径不松：(722,683463) propline_binding 排除、(722,propline:pinnacle) quote_source 排除、(722,683467) propline_binding 排除（自动 join 永禁该对）三行全部在场；事件现存唯一书商=pinnacle → **722 哨兵腿保持熄灭**，非 pinnacle 书商出现即自然流入（单测钉死）。

## 六、事故与修复：批 0 第五行种子未达生产库

批 0 评审修复把 (722,'683467') 种子**追加进已应用的 v65**——新鲜库全量迁移看得见（单测全绿），生产库 v65 早已跑过永不重跑，主库因此缺行（「已应用迁移永不再编辑」教训再实证；暴露面评估：join 只碰 `propline_event_id IS NULL`，绑定在身时无实际路径，但解绑即失防）。**v67 INSERT OR IGNORE 补种**，生产库已升至 v67 并验证五行俱在。

## 七、遗留（移交批 2-5）

- name_unresolved 3,309（旧 338 组剩 298）：改队名/同名跨联赛真缺口，候选已在 meta，待人工裁决通道（批 5）与杯赛词表补齐（国冠杯/中北美冠/苏足总杯等 ~518 league_absent）。
- 双挂 23 例重售凭证逐例查证（批 2 改期/重售核对同车）。
- 在售未完赛场次（34+11）：完赛日页到达后 `srct-identity-reconcile` 重跑自然收编（增量指纹已接）；前向在售发现→待核队列的运行侧接线（spec story 6）随批 4 水位恢复。
- 运行面 source_match_links 佐证闸与读口切换、版本化发布（批 5）；v1 桥保留至切换完成。

## 复算与证据

| 件 | 定位 | SHA-256 |
|---|---|---|
| 冻结基线（逐 ID 底稿） | [evidence/official-identity-baseline.jsonl.gz](evidence/official-identity-baseline.jsonl.gz) | `31b7730e4caf28a6532d6afbba5d2ba38121b2181d15b8ccc9856ef4a8772583`（与 spec 钉值一致） |
| 对平报告（含瑞典超逐项清单） | [evidence/reconcile-batch1.json](evidence/reconcile-batch1.json) | `126a51bc36df64ed7562104d0086230a2c341e0e4c8e178c5cfd0e479b8b9b62` |
| 逐 ID 明细（72,207 行） | `.scratch/…/evidence/reconcile-batch1.json.detail.jsonl.gz`（超仓库大文件门不入库；CLI 确定性再生） | `74a653af21c7e2c38481fbe6e2ce5e99c9d18bb651672a1f7b47eb963fa7b18a` |

复算命令（repo 根）：`uv run --project apps/backend python -c "…main()"`（`srct-day-catalog` → `srct-identity-reconcile --baseline … --out …`）。口径变更后面版本戳递增至 `jc_srct_catalog_v2`，重跑 noop 复验通过（指纹不变零写入）。

## 评审记录

- 三轴 review（2026-11-21）：Standards 零硬伤（词表字面量/属主口/迁移纪律全过）；Spec 轴四项实质修正已落——①strict 统一佐证闸（league_free/tier3/tier4 一律须比分佐证，初版 league_free 裸 strict 与 tier4 全量退役均为误读 spec）；②瑞典超逐项交集清单入 evidence；③双挂/在售/运行侧条件的延后锚定到对应批次；④抽样核查以审计数字机器复现为留出样本佐证。
- correctness 轴三项（评审代理均实际复现）已修+回归钉死——F1 legacy naive kickoff 使 commence−kickoff 抛 TypeError（改走 fx_store.kickoff_to_utc 双模口+TypeError 捕获）；F2 中文事件名与中文别名归一后空串等空串假命中双侧名关（归一空串双侧剔除）；F3 v2 指纹锚在 bronze 读取之后取的 TOCTOU（读取途中追加→下一轮 noop 陈旧面；锚改读前取，v1 同序）。
