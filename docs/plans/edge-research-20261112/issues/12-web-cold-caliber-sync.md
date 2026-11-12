Status: resolved
Type: task
Blocked by: —

## web 侧冷门口径镜像同步（票 06 遗留）

票 06 构票器后端口径改「替换后整票 EV 增益>0」后，web 三处旧单腿 EV 口径镜像未同步（票 06 票面同步清单未含 web，另开本票）：

1. `apps/web/src/mocks/handlers.ts` 冷变体 mock——实现了旧「单腿 EV>0」过滤，与新后端口径不一致。
2. `apps/web/src/…/pool-generators.tsx` 帮助文案/空态文案——口径措辞需与 `COLD_CALIBER_TEXT` 新文案对齐。
3. `apps/web/src/…/pool-slots.tsx` `coldWorthySelection`——逐场「搏冷」徽标沿用旧单腿判定（票 pool-v2/01 血统），与新候选口径矛盾。

## 不变量与人裁决项

- 徽标语义待人裁：逐场徽标按新口径应改「该场替换可整票增益」（需基础票上下文）还是维持逐场独立判定（改判定式为 p/s 比较即可）——两者 UI 语义不同。
- web 测试钉住旧文案（market-pool-page.test.tsx:525 等），随同步更新。

**人裁（2026-11-12）：本批同步，因子化口径**——徽标判定改 share<25% ∧ r_s>r_基础向（r=p/s，基础向=该场最高概率向；与新后端 cold_candidates 严格一致），mock+文案同批修，随集成分支走三轴。

## Answer

已实现并合入集成分支（`f6a13a5`+merge `3d0b7bf`，2026-11-12）：

- **徽标**（pool-slots `coldWorthySelection`）：因子化判定 share<25% ∧ r=p/s>基础向 r（基础向=该场最高概率向），取 r 最高者；缺概率/份额→无标记（诚实降级同后端）；title 展示两 r 值。`COLD_SHARE_MAX`/`POOL_RETURN_RATE` 导出带注释指回 `data/pool.py` 单源。
- **mock**（handlers.ts）：`poolColdCandidates` 镜像 `cold_candidates`（gain 公式+缺数据降级+排序 tie-break 逐位一致）；cold-variants 改全贪心镜像（含 base_picks 请求体）；caliber 逐字镜像 `COLD_CALIBER_TEXT`；target-plan 冷替换改候选择优。
- **文案**：pool-generators 帮助/空态、market-pool-page caption、glossary「搏冷价值」词条全部对齐因子化口径。
- **后端一致性对照**：同 fixture 下 mock 与后端 `cold_variants` 输出逐位一致（含场 2/5 增益并列时场 5 先换的 tie-break）。
- **验证**：web 全量 307 测试绿；web-lint/web-type/web-coverage 过（94.38 lines）。UI 语义变化如实发生（点亮条件放宽）；fixture 内徽标数恰不变。
