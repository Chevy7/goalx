Status: resolved
Type: task
Ref: E-44 · 总账家族 B · vision 板票 07/08

## 六轴教练轴——特征面+预注册起草（英超优先）

三线全开③。六轴先验最强轴（教练>战术>裁判>底蕴，票 07）；TM 教练履历
免费已采（tm-coach-sync 在调度）+ srct-tenure-sync 在调度。E-40 教训
先置：教练信息必须先过「条件在当前市场概率 q 后还剩什么」关。

## 交付

1. 教练特征面清点+建面：TM 履历（任期/履历带/换帅事件）对齐 kickoff
   PIT（换帅公告日而非传闻日）；覆盖账先行（面覆盖多少场/哪些联赛，
   逐窗核锚供给——E-40 教训）。
2. 预注册起草（docs/plans/edge-frontier-20261113/prereg-coach.md）：
   E-40 同款——τ 网格开发窗 CV/28 日 expanding/embargo/BH 族/
   两段式 holdout；主读数=配对 log-loss 差（q=JC had SP 末笔归一）；
   英超主切片+英冠次切片；消融序（任期长度→换帅新帅窗→履历带）。
   自由度全写死待人裁后开跑。

## 验收标准

特征面覆盖账落库（场数/联赛/PIT 合规断言）；预注册草案呈人裁；
批准后运行票另开（E-40 同款判读）。

## 不变量

- 零采购（TM 免费面，票 07）；PIT 纪律照旧；
- E-40 拟合器复用不另建；换帅信息面若涉及新闻软信息=LLM 域标注，
  不混入硬特征（六轴裁定：战意=硬特征，人情=LLM 软信息域）。

## Answer（2026-11-13，票 03 完成）

**交付清单**（worktree `goalx-wt-frontier-03`，分支 `frontier-03-coach`）：

1. **特征面脚本** `docs/plans/edge-frontier-20261113/research/03-coach-face/build_coach_face.py`
   ——`--stage selftest`（8 组 fixture 断言：PIT 滤/任期天数/空窗/
   新帅窗/履历带/srct 臂/UTC 日钟面/差装配，期望值独立手算）+
   `--stage build`。复用 E-40 仪器（build_face 装载配对/fit_route_a
   冒烟）+ 家法读缝（srct_club_index/lexical_club_bridge/
   assign_manager_day）；特征派生自写：①tenure_days_diff（as-of 开球
   日指派、转正不合并）②newcoach_le3m_diff（<3 场窗，同日批次互不可
   见）③prior_{segments,days,clubs}_diff（TM 履历带）+srct 战绩臂。
2. **覆盖账** `reports/03-coach-face.coverage.json` + 人读报告
   `reports/03-coach-face.md`（§1-§6 照 ticket 10 结构）。
3. **预注册草案** `docs/plans/edge-frontier-20261113/prereg-coach.md`
   （E-40 逐字骨架 §0-§10，状态头「草案——待人裁批准后冻结」）。

**覆盖摘要**（built_at 2026-11-13T17:56:22+08:00；n=锚在场/教练双侧
覆盖/联合供给，搜索/验证/确认窗）：

- **E0 英超（主切片）**：2,280/760/760；锚 1,599/565/662；覆盖
  1,874/684/722（82–95%）；联合 1,289/518/634——三窗全达标。
- **E1 英冠（次切片）**：3,322/1,093/1,104；锚 2,460/433/422；覆盖
  1,607/508/648（48–59%，TM 宇宙=现役快照缺历史降级队，17/59 GB 队
  无 TM 俱乐部；E0+E1 搜索窗合并 62.1% 与六轴线 62.2% 先例互证）；
  联合 1,232/**201（贴线，余量 1 场）**/275——E1 验证窗 embargo 后
  大概率落 200 门下（预注册 §4.3 已机械预案：剔除留痕非阴性）。
- **srct 战绩臂**：搜索窗可派生率 16.9%/31.4%≪70% 门 → 规格注册
  不判读（E-40 ③b 先例，语料覆盖前疏后密）。
- PIT：JC 锚末笔≥kickoff 弃 21；教练面未来段前置滤 85,439 次入账；
  JC 配对 7,173→6,574（E-40 同仪器）。

**待人裁项**：prereg-coach.md 草案（含三处起草裁量：①②共享天数连
续量不重复进入；切片门槛=逐窗联合供给+embargo 后机械复核；SC0 不进
面）——批准后运行票另开（E-40 同款判读）。
