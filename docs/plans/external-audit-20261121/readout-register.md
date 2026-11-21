# 研究等待与运行任务处置表 · 2026-11-21

回查范围为 E-01 至 E-73 的有效判词及最新研究原件、各轮活动票板、GoalX 业务库与研究产物、专用 Prefect 4201、ZCode 调度、用户 crontab 和 launchd。历史冻结件保留原文。这里记录行政取消、暂停、照常出表和事件重开；未做的检验不占用新的确认样本，也不记胜负。这张表与[下一阶段开发计划](next-stage.md)共同取代早先的排期。

## 1　已执行的调度处置

09:16 上海时间读取本机 Prefect API。变更前三十三个 deployment 有效。通过各自的 pause_deployment 接口暂停下表三个，回查三个合计 9 个待跑自动实例已归零，其余 30 个 deployment 的启停状态逐一一致。这些是三个自动排程的九个未来实例。未取消历史运行。两张已开纸票均为未购 TTG 校准票、各 ¥2；独立的日终结算和官方开奖还在运行。

| 当时任务 | 决策、影响与重开依据 |
|---|---|
| weekly-agent / protocol-v1，通常周一 06:00，原下次 11-23 | 暂停按周生成 LLM 提案，研发按固定历史票开工。11-16 自动周批超时，报告文件缺失不能计作成功。提案支出历史账仅一笔约 ¥0.18，收益主要是释放审阅时间。恢复前应能区分历史新题与旧数据库状态，且有通过去重、值得消耗下个研究槽的待处理材料。周一 06:10 的基础数据刷新与模型例行训练独立。 |
| auto-paper / protocol-v1-day 和 protocol-v1-evening | 暂停自动创建未获历史资格的新纸票；两个调度同时承载竞彩足球和三种彩池构票。池面 ¥20/晚为上限，暂停时新敞口为 ¥0。已有纸单结算、在售/价格快照、三锚冻结与当期彩池开奖入库照常。只有具体历史政策过门且与拟恢复的票型、版本匹配才启动短执行确认；二串一当前不在 auto-v2 串关名单，不能通过恢复通用校准票代替该政策执行。 |
| 默认启动和恢复 | 调度配置已提交至本地分支 `codex/historical-first-schedules` 提交 `2f8b9952`，默认 `task serve-schedules` 排除上述三项，显式指定仍可恢复。运行栈未重启；本次实际暂停由服务端 API 完成。核对时当前工作树包含该提交，main 尚未合入。该提交合入其他启动树之前，切回不含此改动的旧代码重新注册调度会重开任务。主动恢复须同时核对默认清单及服务端暂停状态。参见[实时处置回执](/Users/chevy/Desktop/code/goalx/.scratch/external-audit-20261121/schedule-pause-20261121.json)。 |

保留 30 面。数据与可售证据包括 daily-capture 两面、baseline-freeze、odds-anchor-dense、pool-snapshot、srct-shift/night/remat、gold-rebuild、track2-snapshots、understat、ClubElo、教练两源、新闻与情报来源。已有产品消费的 scout-line、weekly-refresh、shadow-retrain 维持工作台/版本诊断；影子有登记版本，历史资格决定晋升。正式账务保留 draw-results-sync 两面、official-reconcile 和 daily-wrap。规则、锚与健康保留 anchor-sentinel 两面、H8、彩票公告、quarterly-sweep、monthly-read、stack-watchdog。另有 ZCode 09:05 晨检（标题仍写 13 项，实际 CLI 已发展到 31 项）、launchd 每 30 分钟的 watchdog；用户 crontab 无条目，未见 GoalX 的 Codex 定期任务。运行与新盈利策略的认证分开。[采集、调度与结算职责](../../../apps/backend/src/goalx_backend/schedules.py#L17) · [月报影子窗](../../../apps/backend/src/goalx_backend/evaluation/monthly_read.py#L307)

## 2　全部影响本阶段的读数和等待

| 事项 | 处理结果 | 何时有决策价值 |
|---|---|---|
| 11-27 周五的五价/延迟 Stage 1/300 秒新鲜度 | 留一次运营检查；取消“等它才开历史题”和读到正才停的循环。五价 11-13 为 10/30 销售日、0 可算 HAD 腿；从 11-04 起，11-27 最多 24 个自然日。独立延迟协议为 24/30 严格销售日、228 个可比观察、0 个正候选。新鲜度只核两时钟。 | 按原协议达到 30 个销售日再判是否达到 30 可算腿；不足即归档。五价最早 12-03 才可能满 30 日，不另立“等 12-03”研究任务。[价格冻结协议](../report-audit-20261103/prereg-price-edge.md#L80) · [五价首读](/Users/chevy/goalx-data/reports/price-edge-checkpoint.md:3) · [延迟首读](/Users/chevy/goalx-data/reports/stage1-arrival-audit.md:3) |
| 11-30 两周复盘，12-01 09:35 月读 | 撤独立 11-30 复盘，已有工时/留出预算并入资金计划。12-01 保留账务、运行失败、空仓、暂停、CLV 缺失和费用；不抢跑月报。U11 黄色费率观察并入，区别于 H8 漂移。 | 只修真实支付、时钟或运营分母错误，报告可列空；不等待累计月数。[两周原计划](/Users/chevy/Desktop/code/goalx/.scratch/edge-iterate-20261116/issues/07-rhythm-first-slot.md) · [U11 注记](../edge-deep-20261113/issues/13-u11-monitoring.md#L33) |
| E-51 模型权重、E-54 联赛分层与 H-SP1 | 行政撤销 2026-12-15、2027-01-15、02-15、03-15、04-15、05-17 六个前向检查点及其 26 周/不一致格终读；冻结文件与历史研究照留，记“取消、未判”。原实施为票板日历，未查到单独定时器。 | 有未看过收益的旧样本、与同票税后收益的明确关系及预注册检验，才开新的历史题。[E-51 日历](../method-audit-20261114/research/13-forward-confirm/prereg.md#L119) · [E-54 冻结安排](../feature-mining-20261115/research/11-league-stratification-prereg-draft.md#L235) |
| E-15 阵容真值、E-70 轮换二期票 13 | 取消以 ≥200 个未来赛事启动新研究的 watch；36/200 是旧票板的赛事数，第二层还需同场可购、赔率和 XI。保留共享赛前快照，遇缺拍可查时钟。E-15 旧历次重开已读；E-70 的 340 场确认窗继续密封。票 12 谱系留门；14 已修、15 守护已验。 | 新的已存在赛前名单/预期首发档案、独立非英伦旧样本或有正式历史幸存者需分清出票时间，才带证据开票。[阵容两层设计](../edge-correct-20261118/prereg/e15-reopen.md#L232) |
| E-23/43 的 S5 终局 ≥400；E-37 的 ≥200 注/每玩法 ≥1,800 场；S2 的分箱、S3 正 CLV 候选 | 前两组旧门已撤，不开第二次取消任务。S2 可留诊断；取消未实施 S3 以未来正 CLV 做发现的开发票。既有 CLV 回填仍由日终运行。 | 有历史可购正边才用连续样本核报价偏差。S3 不在实际日扫 S1/S2/S4/S5 内。[旧门修订](../edge-ledger.md#L592) · [扫描器](../../../apps/backend/src/goalx_backend/evaluation/edge_scan.py#L1155) |
| E-29 八周副锚 / 约 2027 年 1 月、E-30/E-36 CLV 钟、52 个活跃探索周、B.3 的 183 天 | 撤八周、累计纸注及 CLV 作为研究等候。原始双锚记录和版本执行护栏照留；副锚若能用历史同线同钟资料即核，否则只留决策项。52 周是研究费用管理，B.3 是资源节流提醒。无需为走满这些钟发新票、跑空周；CLV 收缩钟的普适统计保证外审有反例。 | 首条历史合格政策需要校验成交流程或资金安全时再用；不同表的 CLV 不拼分母。[E-29](../edge-ledger.md#L564) · [统计反例](report.md#L25) |
| H8 周一 09:10、锚哨兵周一 08:50、U11 周二 09:30、季度轻扫 2027-01-01 09:30、影子日拍 10:35 | 保留事件/数据与版本诊断。取消凭相同的漂移桶反复立盈利票、等影子跑满若干月再看收益。H8 W45/W46 的同桶告警重复；W46 双锚一侧覆盖 0/11，不能据此认定价格一致。E-59/E-52 当季监测仅描述，不等赛季结束。 | 发生新支付、抽水、官方资格或可售合约结构变化时，拿旧档做一次对照；同一机制只记一项研究。[周报实例](/Users/chevy/goalx-data/reports/edge-scan-digest.md:18) · [锚哨兵](/Users/chevy/goalx-data/reports/anchor-sentinel/2026-W46.md:3) |
| E-44 教练、六轴首批 ≤12、E-56/67、E-69、E-70/71、E-72/73、E-60/62 | 撤旧等待：教练主效应已跑，E-67 已判 C，E-69 机械组合已判，E-70 原命题已读，E-71 已解钉并重读，E-72 孤例未证实可购，E-73 原面已负。E-60 仅滚存供给变动留门；E-62 的 80+25 个描述格留在灵感池。撤整批注册/等待六轴，对旧留出预算、E-73 支付错误分别开有具体产物的工作。 | 新合同面、真正能产生差异的赛前证据或支付条款变更；E-72 若找到旧年营业及终端同期受理证据可再核一次。旧 S1 发现校正 p≈0.162；待人裁、running 或 new 的标签不代表尚有盈利结论未读。[教练实跑](../edge-frontier-20261113/reports/05-coach-run.md#L18) · [E-67](../edge-ledger.md#L940) · [E-71](../edge-ledger.md#L996) · [E-72](../edge-ledger.md#L1008) |
| 可信纸面运行、V1 验收、首次纸票及成本 | V1 11-04→11-18 已带条件通过；不重开发布验收。两笔 TTG 未购纸单不算 HAD 实购成功，也不对未来项目给收入预算。保留已有票的赛果、税、对账、看门狗与服务异常修复。 | 若遇错误支付、可售时钟不符或无法恢复，进运营缺陷队列；候选历史晋级后才给它自己的短执行确认。 |

业务库当前 8 条种子状态（6 running、2 registered）以及 5 条 new 扫描发现保留原记录；模型状态机只有 registered/running/supported/refuted，终态需明确的人审科学判决。关闭待办不自动写 refuted，也不能把人工作者伪造为注册表操作者。月报交付须把行政排期与科学结论对照；周批已停，日扫仍可能继续追加技术观察。这是下一阶段的分母修复任务，不是八个存活机会。[注册表状态机](../../../apps/backend/src/goalx_backend/evaluation/hypothesis_registry.py#L8) · [月报输入](../../../apps/backend/src/goalx_backend/evaluation/monthly_read.py#L442)
