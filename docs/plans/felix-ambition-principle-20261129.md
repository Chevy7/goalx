# Felix Rieseberg 的雄心原则及其在 GoalX 的应用

2026-11-29

## Felix 的原文和做法

2026 年 10 月 13 日，Anthropic 工程经理 Felix Rieseberg 在个人网站发布《How to be more ambitious: A tutorial for humans with models》，并用 `@felixrieseberg` 发布链接。本文沿用“雄心原则”作为这套方法的简称。他把使用 AI 的雄心分成四种，重点讲后三种，并说明方法适用于其他模型。[作者原文](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/) · [本人发布帖](https://x.com/felixrieseberg/status/2110023283169247623)

| 维度 | 原文里的意思 | 做法 |
| --- | --- | --- |
| 速度（Speed） | 用更少时间完成同一件事。 | 作者认为这种用法已广为人知，所以略过。 [原文开头](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/) |
| 高度（Altitude） | 往上追一层，交代这个任务最终要取得的结果。 | 他把委托从逐个修应用崩溃提高到维持应用不崩溃。为此让模型拿到崩溃报告、应用版本与 Git 提交的对应关系、Windows／macOS／Linux 的复现和验证环境。他也以笼统要求 Claude 去赚钱为例，说明抽象层级有现实上限。 [Altitude 原节](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#altitude) |
| 深度（Depth） | 深入底层数据、工具和问题，用领域专家的实务方法。 | 从原始材料反证已有判断，用未见数据检查新发现，设置模型可运行的外部判据。他也建议把某些可测的技术目标设得更高，举例是挑战 200 毫秒的网页加载时间。 [Depth 原节](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#depth) |
| 广度（Range） | 从多个领域借用解决问题的方法。 | 用动词重述工作以看清要做成什么，再带进合适的专长。例如请模型做法证会计会做的证据核对，或采用做空研究的反证方法。 [Range 原节](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#range) |

常说的四道复盘题出自「深度」。Felix 让模型先说清楚顶尖专业人士会补做什么、会从哪些原始材料出发、会用哪些具体方法和工具，以及谁或什么能独立验证结论，再据此改写同一个任务。他把能运行工具的计算环境和相关数据视为实践前提。 [Depth 原节](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#depth) · [工具与数据前提](https://felixrieseberg.com/how-to-be-more-ambitious-a-tutorial-for-humans-with-models/#range)

10 月 20 日的访谈中，他建议用独立会话尝试推翻初稿，并优先使用能独立取得的硬证据来作判断。他也重申，交代想要的结果之后，仍要找到在当前能力下可执行的那一层。[访谈逐字稿](https://marinamogilko.co/episode/D-SVFneJ_Nk/#transcript)

## GoalX 如何用

把「再回测一个信号」抬高一层，问**这一条政策值不值得占用独立历史确认名额，在现实可售容量和本金下，年度税后净额能到多少？** 用可售整票的税后支付减注额和现金执行费来判。模型校准、CLV 和单腿 EV 用于定位差异。现有规格把 ¥20,000 年净额作为待检验目标，每轮至多确认一条有足够历史证据的政策。 [历史盈利规格](historical-profit-20261121/spec.md) · [优势晋升检查单](prereg-template.md)

把广度用在具体工作上。数据工程还原当时看到的报价、销售状态和已确认的比赛身份。统计复核核算共腿、同周或同奖期造成的有效样本损失。结算复核从官方结果、派奖记录和适用税组复算整票净额。执行环节在前瞻窗口确认同价受理、拒单和出票时差。速度可以按拿到可复核判词的工时衡量，优先复用现有回放和报告入口。 [三种时钟重放](../../CONTEXT.md#L252) · [现有回放与销售状态判定](../../apps/backend/src/goalx_backend/evaluation/replay_clock.py) · [报告验收](historical-profit-20261121/spec.md#testing-decisions)

## 二串一试点，用四问深挖已有研究票

2026-11-21 的库内盘点找到 **982 对合成 SP 大于 1.90 的报价，分布在 25 个编号日**。每对在任一符合初筛的观测拍出现即可计入，所以该数是供给上界，仍须逐日按固定拍、组合许可和同刻外盘筛选。待检验的低置信假说是，同一可售菜单上，外盘去水排序能挑出联合命中率足以覆盖官方赔率对应成本的票。判词以整票绝对净额为准。 [盘点口径](external-audit-20261121/doubles-and-pools.md#L25) · [原研究票](historical-profit-20261121/issues/03-double-menu.md)

1. **高手还会做什么？** 在揭赛果前按赛季锁定 30 个历史销售编号日，按原规格在北京时间 19:00 同一拍重建两腿、过关许可和组合限制。报告保留无合格票的日子、资格未知的组合和具体缺档。先验收可售菜单，再判断它能支撑多大的收益检验。 [菜单票的报告验收](historical-profit-20261121/issues/03-double-menu.md) · [决策拍与选票约定](historical-profit-20261121/spec.md#implementation-decisions)
2. **从哪些原件出发？** 追到官方销售编号、SP 与销售状态的原始观测批次、当时适用的过关规则，以及外盘同刻同合约的报价和身份确认时刻。查当时系统能看到什么时，按锚时读到的冻结版本复核。官方赛果与支付材料用于结算，实际受理及到账分别核实际票证和兑付记录。 [研究数据目录](strategy-data-atlas-20261121/README.md) · [证据版本与重放口径](../../CONTEXT.md#L252) · [报告验收](historical-profit-20261121/spec.md#testing-decisions)
3. **具体怎么做？** 沿用已有回放时钟和在售证据判定。机械基准从合格双热门中取合成 SP 最接近 2.00 的一对，挑战者按冻结的同刻外盘去水规则择票。两者共用菜单、注额、每日最多一张与空仓权。逐级交付编号日、同拍报价对、规则可售票、有效独立周和可部署年流水，按实际共腿和同周关联估计功效。 [回放实现](../../apps/backend/src/goalx_backend/evaluation/replay_clock.py) · [确认票](historical-profit-20261121/issues/04-confirm.md)
4. **由什么判对错？** 抽取原始观测和规则独立重算菜单，复算逐票官方支付并核对报告。如果追加决策拍之后的报价或替换赛果，重放出的赛前菜单和票面应一致，替换赛果可以改变结算。确认盈利时，只揭一次冻结的未用历史，按预注册置信界和现实年容量判。独立会话可以找反例，原件、金值样例和可运行的复算给出判据。 [报告出口用例](historical-profit-20261121/spec.md#testing-decisions) · [E-69 的回放反例](edge-correct-20261118/reports/01-e69-fix.md) · [确认票](historical-profit-20261121/issues/04-confirm.md)

规格里的功效算例说明了门槛的量级。在合成赔率固定为 2.00、零边附近、等额且票间独立的简化条件下，单侧 5% 显著水平、80% 功效检测 +3% ROI 约需 **6,870 张票**。一天一张连跑十年也只有约 3,650 张。正式研究按实际赔率、可售日和共腿相关性估计功效。 [功效算例与容量约定](historical-profit-20261121/spec.md#implementation-decisions)

沿用现有预算。菜单核查 **2 人时**，历史确认 **最多 1–2 开发日、最多一条政策**。可售证据、历史功效或容量不足，就记录缺口并释放确认名额，以新增合格旧档或可核的规则变化为重开依据。确认后有效净边上界不高于零，记「已搜索空间内未发现」。绝对税后扣费净边下界大于零、且年容量达到预登记目标，才提请本人决定短执行确认。历史用于找机会，前瞻只作确认。策略参数代码由人修改，真金单独审批。 [现有工作板与预算](historical-profit-20261121/map.md) · [判决与资金边界](historical-profit-20261121/spec.md#testing-decisions)

下面这段可以直接放进下一张研究票。

> 本轮研究要决定「这条政策是否值得占用独立历史确认」。先列出专家会补做的步骤、所需原件及其键与时点、可复用的工具、能推翻结论的外部证据。冻结一条政策、等额基准、预算和停止条件。先交可售证据、有效样本和缺档报告。通过供给、功效和容量门后，再用未接触过的历史验证整票税后扣费净额。报告附原件出处、复跑入口、年容量和判词。
