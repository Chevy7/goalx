# 06 代码级卫生对标（fresh-context 直读）

审计日期：2026-11-14。方法：不依赖任何二手描述，直读训练/回测真实管线源码
（`apps/backend/src/goalx_backend/`），逐项对照文档承诺面
（`docs/plans/edge-ledger.md` §3、`docs/plans/lessons/L-02.md`/`L-03.md`/`L-19.md`）。
所有 file:line 均经本票实际读取核实。三态：一致 / 漂移 / 文档未及；漂移严重度：
高=可能影响已发表读数、中=影响未来研究、低=卫生债。

## 总判

六项中五项一致、零项高危漂移。两个中危漂移都集中在第④项（版本纪律的
覆盖面缺口：依赖版本不入工件身份、GBM 指纹非内容寻址），影响未来研究
重放可解释性，不动摇已发表读数。一个低危文档债：backtest 模块 docstring
「收盘价不进模型特征」已被 GBM/残差层特征面（票 model-v2 02/03 之后）超越。

## ① 切分协议（walk-forward / 赛季边界 / 留出只读一次）：一致（带注记）

| 项 | 文档承诺 | 代码实况 | 态 |
| --- | --- | --- | --- |
| walk-forward 周重估 | backtest 模块 docstring「按比赛周重估…训练截止严格早于该周最早比赛日（assert_no_lookahead 常开断言）」（backtest.py:10-12） | `_walk_competition`：ISO 周分组（backtest.py:1392）、cutoff=周最早日−1（backtest.py:1395）、训练池推进（backtest.py:1396-1408）、常开断言（backtest.py:242-251 定义，backtest.py:1425 调用）——**代码强制** | 一致 |
| 断言钉死 | — | test_backtest.py:143（泄漏输入使断言炸）+ test_backtest.py:501-513（端到端：每条预测行 `train_window_end < match_date`） | 一致 |
| 赛季边界 | 「窗口前场次自然充当首季热身池」（backtest.py:8-9） | 无按赛季切分：训练池吃 cutoff 前全部历史，靠时间衰减权重（dc_model.py:81-90）；era（psc_proxy/trajectory）是基准链概念非切分概念（backtest.py:13-18） | 一致 |
| 留出只读一次 | L-03「搜索/验证/确认各只碰一次」（docs/plans/lessons/L-03.md:20）——流程纪律 | **无代码机制**：`BacktestParams.start/end` 自由（backtest.py:138-139），同一窗口可反复开 run；单触约束由预注册/冻结票流程承担 | 一致（注记：文档承诺的是流程规矩，代码不阻止重触验证窗——若要技术性单触需 holdout 签到账，属流程基建缺口而非现有承诺的违背） |
| 研究面协议 | xg_compare docstring「每周 cutoff=该周最早开球时刻…严格 <，防前视红线由数据集构造执行」（xg_compare.py:5-7） | xg_compare.py:367-368（`prior = [m for m in corpus if m.datetime_utc < cutoff]`）、455-456；与引擎协议同族但 cutoff 定义不同构（时刻 vs 日−1），两者均保守 | 一致（低：同构三份实现，见⑤） |

## ② 泄漏面（特征未来信息路径；PIT 准入覆盖）：一致（两个注记）

| 项 | 文档承诺 | 代码实况 | 态 |
| --- | --- | --- | --- |
| 严格 lag | lag_features docstring「严格 lag…同日也不入——保守 PIT」（lag_features.py:12-15） | 逐场快照先于入窗、同 kickoff 日批次互不可见（lag_features.py:196-208）；乱序输入 fail-loud（`_assert_sorted` lag_features.py:102-108）；引擎侧先排序再构建（backtest.py:1498-1499）；测试 test_lag_features.py:45、202 | 一致 |
| Elo PIT | elo docstring「pre 值只由更早的比赛决定」（elo.py:7） | `compute_elo` 时间序折叠 pre 值先取后更新（elo.py:109-140）；`ratings_asof` 只折叠 kickoff<asof 且同日不计（elo.py:143-153） | 一致 |
| gold 特征面 PIT | 票 06「特征时间戳的 PIT 纪律在 gold 构建面把关（逐行断言）」（backtest.py:11-12） | `_assert_no_lookahead`：pit_max_ms 严格晚于 kickoff 即构建失败，恰开球放行=资格线收盘快照惯例（gold.py:768-785）；测试 test_gold_features.py:753（含恰开球放行边界） | 一致 |
| PIT 准入判据 | L-02「每个价格观测必须过有效观测时刻准入」（L-02.md:20） | **分面实现、非单一谓词**：新闻面有单一真相源 `pit_admitted`（news_pit.py:95-111，naive 不准入，测试 test_ingest_news_pit.py:547）；价格面各自实现观测纪元——sporttery observed_at=收到响应时间不倒填（sporttery.py:10-12、553）、srct_odds published_at/observed_at 双列（srct_odds.py:202-203）、srct_asof 提供 bronze as-of 重放修复 silver 最新视图的历史消失（srct_asof.py:1-15） | 一致（注记：「每个观测过准入」在价格面由各源纪元纪律+读侧重放落实，无统一准入函数可一处审计——低） |
| 赛中特征剔除 | measure-05 PIT 契约 | ah_phase_inplay 不进 GBM 特征集（gbm_model.py:48-50）与判别层（residual_layer.py:45-47）；契约测试 test_gbm_model.py:17-21（特征名不得含 inplay） | 一致 |
| xG 赛后值禁入特征（E-11） | L-02 triggers「xG 类赛后实际值入特征面」 | lag 面只滚过去场次、配对观测不拆对（lag_features.py:178-183）；shrink 的 npxg 累计「红线在采集层/对比层执行」为调用方契约（xg_dc.py:162-165 docstring），xg_compare 侧由 prior<cutoff 过滤执行（xg_compare.py:455-456） | 一致 |
| 收盘信息进特征 | backtest docstring「收盘价只作定价/结算基准，不进模型特征」（backtest.py:24-25） | **docstring 已过时**：GBM 特征显式含收盘 fair_h/d/a（gbm_model.py:44-46，backtest.py:998-1003 注入）与 late_move（q1h/q24h→close 位移，backtest.py:592-607）；语义合法（模拟下注时点=收盘，close 已知，PIT 不破；residual/GBM 属研究线未上生产） | 漂移（低=文档债：模块头承诺面未随票 model-v2 02/03 更新） |

## ③ 种子与随机性控制：一致

| 项 | 代码实况 | 态 |
| --- | --- | --- |
| bootstrap | `np_random.default_rng(seed)` 同种子可复现（dc_model.py:322），seed 入工件身份（dc_model.py:210）；test_dc_model.py:85 钉死 | 一致 |
| GBM | 固定 GBM_SEED=20261015 + deterministic/force_row_wise/num_threads=1（gbm_model.py:31、120-134）；test_gbm_model.py:53 重放 | 一致 |
| DC/校准/融合/残差 | 无随机源声明并兑现：校准纯确定性（calibration.py:13-15）、融合网格穷举（fusion.py:16）、残差零初始化定步长定迭代（residual_layer.py:14-15、174-183）、scipy 拟合从固定 x0 确定性（xg_dc.py:108-130） | 一致 |
| 随机门（安慰剂） | sha256 确定性哈希门（backtest.py:1147-1157），标定注记两臂同注量（backtest.py:1160-1162） | 一致 |
| 整 run 重放 | test_backtest.py:517-556（同输入两次 run 预测/注单/summary 逐字节相等）、773（含市场侧）——钉自一致性行为，非外部数字快照 | 一致 |

## ④ 数据/工件版本纪律：漂移（2 中，见下）；承诺面其余一致

文档承诺：L-19「禁结果导向调参后不换版本重跑」（流程纪律，L-19.md:18）；
票 34 验收 6「同数据不同 half-life/seed/实现版本必须生成不同身份」（dc_model.py:197-198）。

| 项 | 代码实况 | 态 |
| --- | --- | --- |
| DC 工件内容寻址 | artifact_id = sha256(数据指纹+half_life+n_bootstrap+seed+versions)（dc_model.py:203-215）；复载严校验+篡改/降级 schema 拒绝（dc_model.py:285-309）；v1 公式快照保旧工件可寻址（dc_model.py:249-264）；测试 test_dc_model.py:243、306、353、441 | 一致 |
| 版本冻结 | TrainingRun.versions 训练时 None=当前环境、复载后=payload 冻结值，环境升级不改旧工件身份（dc_model.py:183-185、217-219） | 一致 |
| **漂移 1（中）**：依赖版本不入工件身份 | `implementation_versions()` 只含 artifact_schema + goalx-backend + penaltyblog（dc_model.py:50-58）。scipy（xg_dc 拟合与 joint_lambdas 的优化器：xg_dc.py:29、backtest.py:60、421-426）、lightgbm（GBM 全部数值）、numpy（bootstrap RNG）**不在其中**：依赖升级改变拟合数值但 DC 工件身份不变（goalx-backend 自身版本不必随之递增）。run params 的 `versions` 同源同缺口（backtest.py:1516）。缓解面：run_fingerprint deps 面记 uv.lock/pyproject sha256（run_fingerprint.py:38-43、93-95）——但那是 run 级指纹，工件级身份与 `backtest_runs.params.versions` 读数面看不出依赖变化 | 漂移（中=影响未来研究：跨依赖升级的重放差异不可由工件身份解释，需翻 run_fingerprint.deps 对账） |
| **漂移 2（中）**：GBM 指纹非内容寻址 | `GBMArtifact.data_fingerprint = f"lgbm-{len(samples)}"`（gbm_model.py:142）——不同数据同长度不可分辨；预测行 model_fingerprint 直接记该值（backtest.py:1015-1019）→ GBM run 的溯源粒度远弱于 DC（DC 是行级 sha256 内容指纹 dc_model.py:72-78）；GBM 工件亦无落盘寻址（仅 run 内存在） | 漂移（中=影响未来研究：GBM 预测行无法倒推训练数据身份，只知样本数） |
| 生产预测幂等 | forecast content_hash=payload 规范 JSON sha256（forecast.py:73-76），(fixture_id, track, content_hash) UNIQUE 吸收重复（forecast.py:237-246） | 一致 |
| gold 输入身份 | run params 入档 gold_version/built_at/input_digests/maturity（backtest.py:1521-1524）+ run_fingerprint corpus 面（run_fingerprint.py:120-127）+ 读侧版本漂移告警（backtest.py:1500-1512） | 一致 |
| L-19 流程面 | 「换版本重跑」的技术基座在（不同配置自动新身份），「禁不换版本重跑」本身无代码闸（流程纪律，与文档定位一致） | 一致 |

## ⑤ 训练-服务形态差（研究脚本 vs 生产路径）：一致（低危注记）

| 项 | 代码实况 | 态 |
| --- | --- | --- |
| 拟合数学层同源 | fit_dc_model/fit_xg_dc/shrink_dc_params 单一落点被三方共用：回测引擎（backtest.py:1306-1327）、生产 forecast（forecast.py:699；train_competition dc_model.py:458-487）、研究 runner xg_compare（xg_compare.py:223-260） | 一致 |
| 结算同源 | 回测结算走与纸面/实盘相同 `settle_fixed_bet`（backtest.py:35-36、770-793） | 一致 |
| 回测入口单一 | CLI `_cmd_backtest` 直调 `bt.run_backtest`（cli.py:756、788）；tasks.py:8 注明 backtest 等研究命令只有 cli 一个 adapter——无第二实现 | 一致 |
| 协议层三份同构 | walk-forward cutoff：引擎=周最早日−1（backtest.py:1395）、xg_compare=周最早开球时刻严格<（xg_compare.py:367-368）、生产 train=as_of 当日（dc_model.py:469）。三者均防前视但实现各异——同构不复制 | 一致（低=卫生债：切分协议无单一共享模块，三处各自维护） |
| 研究线未上生产 | GBM/融合/判别/校准层仅存在于回测引擎（grep 无 forecast.py 引用）；xg_compare 明示「不改变线上 Forecast 生成」（xg_compare.py:12）。GBM 特征含收盘 fair——若未来上生产需收盘后出预测，形态约束已在研究口径文档化 | 一致（注记） |

## ⑥ 测试对管线钉死程度：一致（钉行为为主）

| 面 | 代码实况 | 态 |
| --- | --- | --- |
| 切分/前视 | test_backtest.py:143（断言行为）、501（端到端不变量 train_window_end<match_date，非数字快照） | 钉行为 |
| PIT | test_lag_features.py:45（同日不可见）、202（乱序 fail-loud）；test_gold_features.py:753（断言 fires+恰开球放行）；test_ingest_news_pit.py:362（逐页纪元≥发布）、547（tz 严格）；test_gbm_model.py:17（特征契约） | 钉行为/契约 |
| 版本身份 | test_dc_model.py:243/306/353/441（配置区分、篡改拒绝、降级拒绝、变更重存拒绝） | 钉行为 |
| 数学层 | test_xg_dc.py:33（强度排序可恢复）、test_calibration.py（性质：单调/恢复/未拟合 raise）、test_residual_layer.py:93（安慰剂断关联）、126（置换双射全长度）、test_fusion.py:252（训练/应用同阶段 golden case） | 钉行为（个别 golden case 钉构造口径而非裸数字） |
| 重放 | test_backtest.py:517/773：同输入两次 run 逐字节一致——自一致性对照，非脆弱外部快照 | 钉行为 |

## 高危漂移清单

**0 项。** 中危 2 项（均在④）：依赖版本缺口（dc_model.py:50-58）与 GBM 弱指纹
（gbm_model.py:142）。低危 3 项：backtest docstring「收盘价不进模型特征」过时
（backtest.py:24-25 vs gbm_model.py:44-46）、PIT 准入无统一谓词（news_pit.py:95
仅新闻面）、切分协议三份同构实现（backtest.py:1395 / xg_compare.py:367 /
dc_model.py:469）。

## 与 E-38/correctness-review 审计面的差异（本票增量）

E-38 审账本与读数、correctness-review 审每票 diff，均未曾整面扫训练管线卫生。
本票首次确认：walk-forward 断言常开且被端到端测试钉住、PIT 在 lag/elo/gold/引擎
四层各有代码强制、随机性控制全面——这些「一致」此前只是文档单方声明，现在有
file:line 级对照。两个中危缺口（依赖版本、GBM 指纹）建议各开一张低票跟进：
前者把 scipy/lightgbm/numpy 补进 implementation_versions 或在 run params 附
完整依赖指纹；后者把 GBMArtifact.data_fingerprint 升级为样本行内容哈希。
