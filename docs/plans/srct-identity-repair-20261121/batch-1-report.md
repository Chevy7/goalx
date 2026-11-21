# 批 1 报告：重建源 T 身份与竞彩全目录

日期：2026-11-21。Spec：[spec.md §二 批 1](spec.md)。票据：`.scratch/srct-identity-repair-20261121/issues/02`。

## 交付面

| 件 | 落点 | 说明 |
|---|---|---|
| 全赛事日页目录 `day_catalog` | silver `silver/srct/day_catalog/`（单文件 parquet）+ duckdb 视图 | raw 日页**无 CorpusScope 过滤**直读：1,717,070 sid / 3,435 联赛标签 / 3,976 页（2016-01-01→2026-11-19，404 伪 200 页 0）；改期重挂 sid 828 个（first_day/appearances 列留痕）；开球标签异常 0、形状跳行 110 |
| v2 目录身份面 | 研究库 `jc_srct_catalog` 三表（RESEARCH_MIGRATIONS v8） | v1 桥（v7 三表）原样保留，批 5 才有版本地切换读口 |
| 对平报告 | CLI `srct-identity-reconcile`；[evidence/reconcile-batch1.json](evidence/reconcile-batch1.json) + 逐 ID 明细 jsonl.gz | 全官方 ID 按原因对平 + 新旧对照 + 七组交叉账 |
| 683467 双侧重验 + 显式绑定 | CLI `propline-verify-bind`；运行库 `propline_verified_binds`（migrations v66） | 已验证并应用于生产库（见 §五） |
| v67 补种 | migrations v67 | 修复批 0 第五行排除种子未达生产库的数据缺口（§六） |

## 一、分母与覆盖（对照冻结基线 72,196 ID）

冻结底稿 `official-identity-baseline.jsonl.gz`（SHA-256 `31b7730e…`，与 spec 钉值一致）逐行入账；生产 bronze 新增 11 ID 单列。

| v2 面终态 | 数 | 备注 |
|---|---:|---|
| 官方 ID 进面 | **72,207** | = 基线 72,196 + 新增 11；消失 0 |
| linked | **59,805**（82.8%） | v1（15 联赛）29,943 → 全联赛 59,805 |
| strict（严格消费资格） | **59,742** | tier1/2 双侧直链 + 比分佐证 tier3 |
| candidate（tier3 无佐证） | 63 | 历史状态保留、严格消费禁入 |
| miss 挂因 | 12,397 | name_unresolved 9,301 / league_day_empty 2,578 / league_absent 518 |
| ambiguous | 5 | |

**旧组交叉账**（基线七项去向 × v2 终态）：

| 旧组 | 数 | v2 linked | 其中 strict | v2 miss | 判读 |
|---|---:|---:|---:|---:|---|
| 旧圈外（v1 scope 外联赛） | 39,514 | **29,970** | 29,928 | 9,539 | 日职/美职/巴甲等大盘恢复 |
| linked 比分 ok | 29,838 | 27,946 | 27,946 | 1,892 | miss 1,892=旧 tier4 全量退役（§三） |
| 缺瑞典超主档（league_absent） | 2,053 | **1,607** | 1,605 | 446 | 瑞典超恢复（§二） |
| linked 比分冲突 | 88 | 87 | 70 | 1 | 冲突链保留为候选 17 例（不静默放大） |
| 球队未解（name_unresolved） | 338 | 4 | 4 | 334 | 目录未解——真缺口，单列待查 |
| 联赛日期窗无候选 | 314 | 174 | 174 | 140 | 目录日页覆盖更广，恢复过半 |
| linked 缺比对值 | 17 | 17 | 15 | 0 | 直链不需要比分佐证 |
| 圈内尚未进桥 | 34 | 0 | 0 | 34 | 全部 league_day_empty=冻结后新增的在售/未完赛场次（完赛日页未到，待批 4 前向在售发现接线，spec story 6） |

新增 11 ID 同口径（在售未完赛，league_day_empty）。

## 二、瑞典超交集（2,055 JC ID × 2,623 目录 sid）

改名词表根因修复：CorpusScope 字面量「瑞超」≠日页标签「瑞典超」→ `JC_LEAGUE_TO_CATALOG["瑞超"]=("瑞典超",)`（女足/瑞典甲标签绝不前缀并入）。

- JC 瑞超 ID 进面 2,055（基线 2,053 + 新增 2）：**linked 1,607**（tier1 463 / tier2 302 / tier3 842），distinct sid=1,607；
- 未链 448：name_unresolved 429（目录窗内有候选但无确定性键——改队名/同名场景，逐例候选在 meta.context_candidates）+ league_day_empty 19；
- 目录侧 2,623 瑞典超 sid 中 1,607 被认领（其余为 JC 未售卖场次）。

## 三、旧链复现与撤回（安全底线）

| 项 | 数 | 判读 |
|---|---:|---|
| v1 tier1+tier2（20,861）复现 linked | **20,861 / 20,861** | 双侧直链零损失 |
| v1 tier3（7,189）复现 linked | 7,189 / 7,189 | 7,170 strict（结算比分相符=独立佐证）+ 19 candidate |
| 撤回（v1 linked → v2 非 linked） | 1,893 | **100% 旧 tier4**（variant_day 951 + variant_window 942）——v2 收获只收 tier1/2 直链，tier3 推导学的别名不得自证（story 7），tier4 结构性退役 |
| 双侧皆链的 sid 翻向 | **0** | 无一既有链改指别场 |
| sid 漂移 / 理由变化 | 0 / 446 | 理由变化全部在 miss→miss（目录语境更准） |
| 新增确认（基线非 linked → v2 linked） | 31,755 | 圈外 29,970 + 瑞典超 1,607 + 其余散布 |

**变体词典件 v2 结构性为空**（0 行）：收获只看双侧全名精确直链（名字全等=无变体可收），与单测钉死一致。

## 四、验收面复现（spec Testing）

- **2025-08 圈外窗**：v1 scope 外联赛 × 变价月 2025-08 = **124 ID；双名唯一（tier1/2）且比分相符 = 65**——与审计人工逐对复核数**恰等**（65/124）。另推导链 44（审计口径不认，单列）+ 未链 15（继续查证）。
- **日职三钉**：JC 2033323/2033324/2033325 → sid 2701852/2701847/2701849 **三钉全中**（tier1/2 直链+比分相符，v2 面读口可查）。
- **运行面一致性**：match_codes(jingcai) ∩ source_match_links(srct,linked) 共享样本 **329/329 同 sid、零冲突**（37 例运行面已链而 v2 面无该 JC ID——前向链早于官方历史台账，单列）。
- **双挂（多 JC ID 认领同 sid）**：20 例。含 spec 回归钉 sid 1130588：JC 80817（无效场次，score_check=unavailable）与 80932（3–1，ok）两笔销售分别留存，**3–1 不传播给前者**。重售/改期凭证逐例查证归批 2/5。
- **反例回归**（等长改名/主客倒置/改期/同名跨联赛/女足标签）：单测钉住（`test_jc_srct_catalog.py` 16 例 + `test_srct_day_catalog.py` 8 例）；league_free 兜底只在全域双名唯一时放行并 meta 留痕。

## 五、683467 双侧重验与显式绑定（批 0 悬案收口）

- 证据面：归档 raw（`data/observations/propline/`，90 份观测，2026-11-19T08:59Z→11-21T05:30Z 稳定一致）——事件 683467 = **AS Monaco vs AJ Auxerre**，commence 2026-11-21T19:45:00Z（与 fixture 722 开球 delta **0.0 分钟**），sport=soccer_france_ligue_one。
- 双侧名：129 摩纳哥 aliases ∋ AS Monaco（odds_api）；402 欧塞尔 aliases ∋ AJ Auxerre（srct_en/transfermarkt）。批 0 污染别名（Racing Club of Lens/Toulouse FC）在排除名单，验证通道天然不吃。
- 对照组：事件 683463（朗斯 vs 图卢兹，同刻）双侧名关 **双 False**——批 0 冷启动错绑场景被显式通道拦下。
- **已应用**：`propline-verify-bind --fixture 722 --event 683467 --apply`（2026-11-21T05:56:45Z，evidence JSON 全量入 `propline_verified_binds` 审计账）。
- 止损口径不松：(722,683463) propline_binding 排除、(722,propline:pinnacle) quote_source 排除、(722,683467) propline_binding 排除（自动 join 永禁该对）三行全部在场；事件现存唯一书商=pinnacle → **722 哨兵腿保持熄灭**，非 pinnacle 书商出现即自然流入（单测钉死）。

## 六、事故与修复：批 0 第五行种子未达生产库

批 0 评审修复把 (722,'683467') 种子**追加进已应用的 v65**——新鲜库全量迁移看得见（单测全绿），生产库 v65 早已跑过永不重跑，主库因此缺行（「已应用迁移永不再编辑」教训再实证；暴露面评估：join 只碰 `propline_event_id IS NULL`，绑定在身时无实际路径，但解绑即失防）。**v67 INSERT OR IGNORE 补种**，生产库已升至 v67 并验证五行俱在。

## 七、遗留（移交批 2-5）

- name_unresolved 9,301（旧 338 组只恢复 4）：改队名/同名跨联赛真缺口，候选已在 meta，待人工裁决通道（批 5）与杯赛词表补齐（国冠杯/中北美冠/苏足总杯等 518 league_absent）。
- 双挂 20 例重售凭证逐例查证（批 2 改期/重售核对同车）。
- 在售未完赛场次（34+11）走前向在售发现接线（批 4）。
- 运行面读口切换与版本化发布（批 5）；v1 桥保留至切换完成。

## 复算与证据

| 件 | 定位 | SHA-256 |
|---|---|---|
| 冻结基线（逐 ID 底稿） | [evidence/official-identity-baseline.jsonl.gz](evidence/official-identity-baseline.jsonl.gz) | `31b7730e4caf28a6532d6afbba5d2ba38121b2181d15b8ccc9856ef4a8772583`（与 spec 钉值一致） |
| 对平报告 | [evidence/reconcile-batch1.json](evidence/reconcile-batch1.json) | `b330cb7384c1039b8c0121684296eb4b1b5fea8a94c34d2ddc5252e7842cd22b` |
| 逐 ID 明细（72,207 行） | `.scratch/…/evidence/reconcile-batch1.json.detail.jsonl.gz`（超仓库大文件门不入库；CLI 确定性再生） | `74a653af21c7e2c38481fbe6e2ce5e99c9d18bb651672a1f7b47eb963fa7b18a` |

复算命令（repo 根）：`uv run --project apps/backend python -c "from goalx_backend.cli import main; ..."`（`srct-day-catalog` → `srct-identity-reconcile --baseline … --out …`）。重跑 noop 复验通过（指纹不变零写入）。

## 评审记录

- 双轴 review（Spec+Standards / correctness）见提交历史；发现与修复随批记入本报告修订。
