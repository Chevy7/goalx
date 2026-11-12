Status: resolved
Type: task
Blocked by: —

## 批一 a：E-22 修正条目 + 构票器过滤口径修

1. `docs/plans/edge-ledger.md` append 修正条目（不动旧文）：E-22 判决词
   「结构性钉死」→「已搜索票族（贪心冷替换 / A/B/D 反人群族）内未发现，
   全票空间未封闭」；保留单腿复算与 31 号票票族级读数；注记 1.5385 为单腿
   盈亏线（max 1.4916 为逐场逐选项统计量，推不出整票封顶，反例
   0.65×1.04^14−1≈+12.6%）及 E-23/24/25 预注册对旧红线的引用关系。
2. `apps/backend/src/goalx_backend/betting/pool_strategy.py` `cold_candidates`：
   过滤条件「替换选项自身 sel.ev > 0」→「替换后整票 EV 增益 > 0」
   （与 `ticket_view` 整票口径一致）；`COLD_CALIBER_TEXT` 同步改口径文案。
3. 回归测试：钉「弱优势单腿（自身 EV≤0）可作冷替换候选」与「整票 EV
   不增益的替换仍被排除」两例。

## 不变量与人裁决项

- append-only 总账只增不改；E-22 原条目文字不动。
- 构票器改动仅过滤口径，不动估值公式与 65% 系数（支付函数建模归路线 C 票 11）。
- 三轴 review（行为变更）；PR base=main。

## Answer

已实现并合入集成分支（`8b5633e` 构票器 + `8fdd22d` 总账修正 + merge `95647bd`，2026-11-12）：

- **总账**：家族 D 节末尾追加「E-22 修正（2026-11-12）」子条目（纯 append 零删除）——判决词收窄为「已搜索票族内未发现，全票空间未封闭」；单腿复算与 31 号票票族读数保留；1.5385 单腿线注记（反例 0.65×1.04^14−1≈+12.6%）；E-23/24/25 对旧红线引用关系注记（下游不得再引 1.5385 作整票封顶）；E-26 教训同步收窄；0.65 系数归路线 C 票 11。
- **构票器**：`cold_candidates` 过滤改「替换后整票 EV 增益>0」，gain = POOL_RETURN_RATE×∏p/∏s×(r_to/r_from−1)（r=p/s；编排提示漏 1/r_from 因子被 ticket_view 差值断言当场抓出修正）；任一基础腿缺概率/份额→候选空（诚实降级）；caliber 文案/target_plan note/ColdSwapView 注释同步。估值公式/65%/COLD_SHARE_MAX 未动。旧口径候选集是新口径真子集=纯扩充。
- **测试**：两例回归先红后绿（弱优势单腿可作候选、整票不增益仍排除，增益经 ticket_view 独立复算）；test_api demo 搏档断言随新口径更新（不钉排序）。全量 2176 passed、覆盖率 93.38%；lint/type/fmt 绿；合约零漂移。
- **遗留（开票 12）**：web 侧三处旧口径镜像未同步（mocks/handlers.ts 冷变体 mock、pool-generators.tsx 帮助/空态文案、pool-slots.tsx coldWorthySelection 逐场搏冷徽标）——票面同步清单未含 web，另开小票。
