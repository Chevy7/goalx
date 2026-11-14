# 06 代码级卫生对标

Type: research
Status: resolved

## Question

fresh-context 直读训练与回测**真实管线源码**，按 ML 卫生清单逐项核「文档说的 vs 代码做的」，产出卫生对照表。E-38 审的是账本与读数、correctness-review 审的是每票 diff——从没有过一次系统性训练管线卫生整面扫（本票存在理由）。

审计对象（`apps/backend/src/goalx_backend/`）：

- `modelling/`：`fit_xg_dc` / `build_lag_features` / `feature_row` / `feature_vector` / `fuse` / `pava_fit` / `goals_selection_grid` / `expected_score` / `poisson_pmf`
- `evaluation/`：回测入口（`build_decade_skill_report` / `load_backtest_run` / `score_settled_fixtures` / `build_clv_decade_report` 等）与 PIT 断言层（`pit_admitted` 等，在 `data/ingest/`）

卫生清单：①切分协议（walk-forward/赛季边界/留出只读一次是否代码强制还是约定）②泄漏面（特征构建里有无用未来信息的路径；PIT 准入是全路径强制还是部分面）③种子与随机性控制 ④数据版本/工件版本纪律（`implementation_versions`/`content_hash` 覆盖哪些面）⑤训练-服务形态差（研究脚本 vs 生产路径是否同源）⑥测试对管线的钉死程度（测试钉的是行为还是数字快照）。

产出=每项「文档承诺（指针）/代码实况（file:line）/一致|漂移|文档未及」三态，漂移项给严重度。**只读不改码。**

## 上下文指针

- 底稿：`docs/plans/edge-ledger.md` §3（L-02 PIT/L-19 版本纪律承诺面）
- 产物落：`.scratch/method-audit-20261114/research/06-code-hygiene.md`

## Answer

六项三态（详见 research/06-code-hygiene.md）：

1. 切分协议：**一致**——walk-forward 常开断言代码强制（backtest.py:242/1425）+ 端到端测试钉死；「三窗各只碰一次」（L-03）是流程纪律，代码无单触机制（注记）。
2. 泄漏面：**一致**——lag/elo/gold/引擎四层各有代码强制；PIT 准入为分面实现（`pit_admitted` 单一谓词仅新闻面）；低危文档债：backtest docstring「收盘价不进模型特征」已被 GBM/残差层特征面超越（backtest.py:24 vs gbm_model.py:44）。
3. 种子与随机性：**一致**——bootstrap seed 入工件身份、GBM 固定 seed+deterministic、全管线无未控随机源、整 run 重放逐字节一致有测试。
4. 版本纪律：**漂移（2 中）**——`implementation_versions` 不含 scipy/lightgbm/numpy（dc_model.py:50），依赖升级不改工件身份；GBM 指纹 `lgbm-{n}` 非内容寻址（gbm_model.py:142）。
5. 训练-服务形态差：**一致**——拟合数学层与结算层单一落点三方共用；walk-forward cutoff 三份同构实现（低危卫生债）。
6. 测试钉死程度：**一致**——钉行为/不变量/契约为主，非数字快照。

**高危漂移：0 项**；中危 2 项（均在版本纪律，影响未来研究重放可解释性，不动摇已发表读数），低危 3 项。建议跟进：补齐依赖版本入工件身份、GBM 指纹内容寻址化。
