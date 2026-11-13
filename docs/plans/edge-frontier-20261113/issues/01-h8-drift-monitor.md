Status: resolved
Type: task
Ref: E-42 · 总账家族 A

## H8 漂移监测重扫轨——判据预注册+读数面+重扫协议

三线全开①。阴性结论的「已搜索空间内未发现」只在搜索时的市场结构下成立；
市场结构漂移时按原口径重扫一次是总账速览出路①的兑现。

## 交付

1. 漂移判据预注册（docs/plans/edge-frontier-20261113/prereg-h8.md）：
   三读数各自门值+窗+多重校正，先于任何读数冻结——
   - S1 桶读数位移（v45 两表滚动 90 日窗 vs 历史基线带）；
   - 收盘校准面位移（srct 共识锚 2016-17 起，PR#296 已物化）；
   - FLB 带宽变化（E-01 同口径重算带状读数）。
2. 读数面：晨检/周报一项（黄态=比赛周供给间歇预期注记——srct-odds-outage
   诊断板教训，勿虚警；红态=漂移门越线）。
3. 重扫协议：触发后重扫面清单冻结（E-01/E-07/E-40 同仪器原口径），
   两段式验证窗语义，不新增自由度。

## 验收标准

预注册冻结待人裁批准；读数面挂上并出首个基线读数（比赛周黄态注记正确）；
重扫协议文档化（触发动作=机械执行无裁量）。

## 不变量

- 监测不作为搜索手段（停机规则）；判据先于读数冻结；
- 三读数多重校正按注册数；读数面只读主库/corpus 快照。

## Answer（2026-11-13，票 01 交付）

分支 `frontier-01-h8`（工作树 goalx-wt-frontier-01），基于 edge-frontier-20261113 @f2bf14d。

### 交付清单

1. **预注册** `docs/plans/edge-frontier-20261113/prereg-h8.md`（草案——待人裁批准后
   冻结，冻结时点=批准日；append-only 纪律）：三读数规格（R1 S1 桶位移 21 段族 RW
   α=0.05 / R2 收盘校准面位移 3 读数 BH α=0.05 / R3 FLB 带宽 p<0.30 单池单检验；
   门=|dev_win−dev_base|>2·√(SE_win²+SE_base²) 且 n_win≥100；注册检验总数 25 按族
   分列）、黄态规格（面级地板 100；比赛周供给间歇注记引 srct-odds-outage-20261113
   诊断板：国际周 11-09 起 scope 全休赛、预计 11-20/21 复赛——黄勿虚警）、触发后
   重扫协议（E-01 run_s1_decade / E-07 8 族 74 切片 / E-40 prereg-route-a 冻结仪器；
   只进验证窗语义不消费确认窗（E-41 先例）；零新增自由度；触发后至多重扫一次、
   90 日内重复触发不自动再扫）、自由度清单（清单外=零）、数据可行性与适用边界
   （R2 依赖 gold 重建新鲜度；R1 JC 面 2016-17 起；国际窗间歇）。
2. **读数面（生产代码）**：
   - `evaluation/h8_drift.py`：纯函数（位移门/池聚合/方向读数/BH step-up）+
     `compute_h8_week`（三读数+基线带+留痕 edge_observations scanner='h8'
     周键 REPLACE + 越门落 edge_findings 复用 insert_findings）+
     `latest_h8_face` 读面。只读数据源（sqlite + close_rows 注入缝）。
   - `edge_scan.py` 公共入口 `settled_jc_rows_face`/`record_observation`
     （包内复用 _settled_jc_rows/_record_observation 的门面）；
     `gold_reader.assert_close_cons_face` 金丝雀。
   - `tasks.h8_drift_weekly`（库守卫→ISO 周校验拒未来周→duck 桥金丝雀
     defer→compute→留痕）；`datasets.py` 注册 `h8-drift-weekly`
     （cron 周一 09:10 'anchor-sentinel 08:50 后'，cli `goalx h8-drift
     [--iso-year --iso-week]`，注册表自动推导 CLI/flow/deployment/RESUME）。
   - `morning_check.py` 第 27 项 `check_h8_drift`：红=任一读数族内校正后触发；
     黄=供给不足（含比赛周间歇注记原文）或留痕>8 天或未首跑；绿=读数齐备未触发。
3. **首个基线读数占位** `reports/01-h8-first-baseline.md`（读数表结构+待合入后
   从主工作树跑 `goalx h8-drift` 填数注记——工作树不触主库）。
4. 单元测试 `tests/unit/test_h8_drift.py` + `test_datasets_registry.py` 钉死更新。

### 怎么跑首读数（协调方，合入后）

主工作树：`goalx h8-drift`（缺省=最近完整 ISO 周，幂等）；或等
h8-drift-weekly deployment 周一 09:10 自然到点。晨检项 h8_drift 同日可见；
数字誊录进 reports/01-h8-first-baseline.md。判据先于读数=门值在 commit
`6af154f` 先于读数写死（prereg 头节「判据先于读数的落法」）；草案期基线读数
=读数面验收件（不构成生效触发事件，冻结后红态才 actionable）。

### 遗留

- 预注册待人裁批准冻结（冻结后读数为生效读数；批准若改值→同键 REPLACE 重跑）。
- **首读已落账**（2026-11-13 W45：R2 绿/基线 34,940；R1·R3 黄=生产 as-of 面
  无历史深度 n_base=0，基线源待人裁=向前积累 or 研究面修订）。
- 三轴 review 修正在案：crossed_keys R3 覆盖（F1）/黄态注记成因分立（F2）/
  周键缺档晨检可见（F3）/门面补 outcome_letter+任务周实参解析去重。
