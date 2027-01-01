# Goalx（足彩量化投注与预测系统）

面向中国大陆足球彩票（竞彩固定赔率 + 传统足彩奖池型）的个人量化投注系统：双线预测（ML + LLM 情报）、价值与成本预估、注额优化、纸面/真金记录与复盘。本文件是领域术语表，代码与文档统一以此为准。

代称约定：`源T`（代码前缀 srct）为赔率轨迹语料主数据源，`源B`（srcb）为已停采的欧指变化备用源；书商以名称或 `cid`（如 cid177）标识，2026-11-06 起允许在 UI 与文档直名展示。

## Language

### 赛程

**Competition**:
一项赛事（联赛或杯赛），带投入分层标签（Tier 1 主动投入 / Tier 2 被动覆盖 / 排除），大型杯赛期间可临时升级。
_Avoid_: League（与"联赛"混淆，杯赛也是 Competition）

**Fixture**:
一场已排期的比赛，以 UTC 记时；概念上携带杯赛阶段（小组末轮、淘汰赛等）——它是大模型复核的触发依据。
_Avoid_: Match, Game

**MatchCode**:
官方销售编号（竞彩"周二 301"、胜负彩"第 N 期第 M 场"），附属于 Fixture，用于与官方数据对账。
_Avoid_: Slot, 场次号

### 市场

**Market**:
一个可投注的玩法市场，以官方 poolCode 标识（had 胜平负 / hhad 让球 / crs 比分 / ttg 总进球 / hafu 半全场 / ttt14 十四场 / pick9 任选九 / goals4 四场进球 / htft6 六场半全场）。
_Avoid_: PlayType, 玩法（口语可用，实体一律 Market）

**MarketGroup**:
按研究方法与投注策略划分的玩法类别：胜平负类（had/hhad，固定赔率、模型概率×市场 EV 对照、串关主场）、进球类（ttg/crs，固定赔率、概率由比分矩阵推导、单关为主）、奖池型（ttt14/pick9，彩池分红、无固定赔率、覆盖策略）。半全场（hafu 等）暂不归类不呈现。
_Avoid_: 玩法入口（口语）， BetType

**Selection**:
Market 内的一个具体选项（如"比分 2:1""总进球 3"）。
_Avoid_: Outcome, Pick

**OddsSnapshot**:
某时点、某来源、对某 Selection 的一次报价，只增不改（append-only）。
_Avoid_: Odds（泛指时用）， Price

**ClosingLine**:
以 sharp 源（Pinnacle/Betfair）收盘价构成的代理基准线，用于 CLV 与去晦基准。
_Avoid_: Final odds, 收盘价（口语）

**ImpliedProbability**:
在明确去水假设下由报价估计的市场隐含概率，不等同真实发生概率。

**SaleStop**（停售锚）:
一场竞彩比赛销售截止的锚时刻：回放/决策语境下指从赛前可知信息构造的固定截止（min(开球−临场提前量, 销售日收市 22:00)；凌晨跨日场=前夜日终，票 09 考据/票 47 先例），一切赔率、特征、资格与停售状态消费截断到该时刻；实测停售迁移（probe 检出）是前向证据面，与构造锚分开表述。
_Avoid_: 开球时刻（不得冒充停售）、最后变价时刻（后视）

### 奖池

**PoolPeriod**:
一个奖池型玩法的销售期（如胜负彩第 26029 期）。
_Avoid_: 期号（单独使用）

**PoolState**:
一个 PoolPeriod 的资金状态：销售额、滚存转入、奖级分配与中奖注数（后者为事后公布）。
_Avoid_: Jackpot

**PublicShare**:
公众注分布。估计值（自建份额投影器，官方十年注数×历史赔率训练，P1/条件触发，见 research/28）与公布值（官方逐奖级注数，事后公布）是两个来源，分开存储；源B 人气投票已随 2026-09-25 停采弃用，不补外部人气源。
_Avoid_: 人气（单独使用）

### 预测

**Forecast**:
一次概率输出（比分矩阵或概率向量），携带轨道（ML / LLM / 融合）、模型版本与时点；持久化并做内容哈希存证。
_Avoid_: Prediction（口语）

**MatchIntel**:
某场比赛的原始情报素材（伤停、轮换风险、动机、舆情），携带来源与时点；未经存证提炼。
_Avoid_: News

**IntelObservation**:
已存证的情报条目：append-only，携带来源 URL、采集时点、采集器标识与 raw 内容哈希——LLM 线的证据层工件。
_Avoid_: evidence（泛指）, 数据

**EvidenceSummary**:
LLM 对 IntelObservation 的结构化提炼与展示产物（证据卡内容），advisory 层，不改写任何概率工件。
_Avoid_: 摘要（口语）

**Divergence**:
ML 轨道与 LLM/市场基准之间的分歧度量，决定人工复核路由。
_Avoid_: Diff

**EVAssessment**:
对一注的价值评估：EV、置信区间及明确口径的边际成本；系统固定费用另作期间成本，不默认为每注分摊。
_Avoid_: Value（泛）

### 投注

**Bet**:
一个选项组合及其金额的记录，可以是未锁定建议、正式锁定纸面或实际购买。仅实际购买的真金记录影响 Bankroll；纸面锁定不代表发生了购买。
_Avoid_: Order, Wager

**DecisionKey**:
一注的冻结决策身份：mode + 选项组合与锁定赔率 + 锁定时点（不含金额）。同身份的重试/拆分金额注在验证分母与 CLV 报表中只计一次；全仓唯一公式在 betting 包。
_Avoid_: 去重键（口语）

**BetLeg**:
串关投注中的一腿：引用一个 Selection 及下注时锁定的 OddsSnapshot。
_Avoid_: Pick

**BetSlip**:
一张纸面锁定记录或实际投注票，可汇集多个 Bet；票据数量不等于 Bet 数量。对任9复式可包含多个 Combination。
_Avoid_: Ticket（与 MatchCode 混淆）

**SlipForm**:
一张 BetSlip 的落注形态。单关（singles）每注独立结算。串关（parlay）按整票计算联合概率、依赖压力、费用和同计税组的增量税后净额。独立假设下的各腿概率乘积只作点估计。预览与提交复用服务端估值版本，最终锁定前复检当前菜单与证据时效。
_Avoid_: TicketType, PlayType

**Combination**:
复式票中的一个具体组合（如任9 的 9 场各一选）；注数为各场选项数的乘积。
_Avoid_: 注（单独使用）

**CostLedger**:
系统运行成本（数据订阅、LLM 调用）的记账，供成本预估与盈亏平衡计算。
_Avoid_: Expense

### 事实与结算

**DrawResult**:
经体彩官方核验并用于最终结算认定的开奖结果（含无效/腰斩裁定），明确区别于第三方技统或场上原始比分；是开奖、结算与差额冲正的唯一权威事实源，更正必须留痕并可追溯。
_Avoid_: Result（泛指）、技统比分（不得替代官方结算认定）

**PricingValuation**:
`forecasts` 表中 `track = 'canonical'` 的现役 `PricingKernel` 多市场精算定价估值快照；在日间与晚间定拍锚点（`12:33 / 16:33 / 21:03`）幂等冻结落库，驱动完场 `score_settled_fixtures` 前瞻计分与量化实验室 `/lab` 四维体检面（与旧 `track = 'ml'` 历史轨道区分）。
_Avoid_: 旧 DC 预测（`track = 'ml'` 仅留作历史对照）

**HandicapLine**:
国际标准让球盘线值对象：主队让球记为负数（如 `-1.0`），主队受让记为正数（如 `+0.5`）。源T 原始亚盘页让球编码（主让为正）必须在领域读取边界经 `HandicapLine.from_srct_concede` 一次性提升转换，严禁跨源直接比对裸浮点数极性。
_Avoid_: 裸 float 让球值、源T 内部正负号混用

**Yield vs Bankroll Return**:
严格区分两种回报率口径：**Yield（流水回报率）** = 累计净盈亏 / 累计总投注流水（衡量单注定价边际质量）；**Bankroll Return（资金池收益率）** = 交易净盈亏 / 真实入金风险资本（衡量资金周转与复利效率）。严禁混淆两种分母。
_Avoid_: ROI（不指明分母时易歧义）

**Settlement**:
按官方规则对固定奖金 Bet 或奖池 BetSlip 的兑付计算；单关或全无效返本金，串关无效腿按1、剩余腿继续计奖。
_Avoid_: Payout（单独使用）

**Bankroll**:
专门用于本系统的真实资金池，投注支出和兑付仅来自实际购买的真金记录，另可记录真实出入金；变动以 BankrollEvent 记录。
_Avoid_: Balance, 余额

**IndependentExposure / 独立暴露**:
历史 `sample_sufficient` 按已结算且有效的比赛去重。整票研究还须按同场、跨周、同期计税与共同风险关联归并。组合数、最大不共腿票数、实际执行决策、暴露周和独立簇分别报告。无下注日留在机会日历，未知执行保留缺失。
_Avoid_: 注数（作样本充分性分母时）

**计税组**:
偶然所得税的归集单位=同人+同期+同游戏合并（2024 年第 12 号公告）：竞彩期=票内最晚比赛编号日期，池面=（池游戏, 期号），组内奖金合并后套税函数；无期次面保守自成一计税组。
_Avoid_: 逐注计税

### 数据资产

**AssetState**:
一项数据资产相对其消费需求的四种状态判定：**未持有**（库与 CorpusStore 均无）、**已持有未入库**（原始文件在手、未进任何表）、**已入库未启用**（表内有、消费端未用）、**覆盖不足**（在用但深度/赛事/粒度不达标）。缺口矩阵与排期统一以此四态描述，"已持仓未启用"并入第三态。
_Avoid_: 缺数据（口语）、缺口（单独使用）

**SourceMatchLink**:
运行面 Fixture 与源侧场次（源T sid 等）的物化映射行：命中方法（两步确定性键的哪一步 / 人工覆写）、身份状态与候选档案。多候选不硬配，进人工队列；kickoff 以源T 为 canonical，已确认场次自动对齐（超 12h 漂移只标记）。
_Avoid_: 模糊匹配（指物化层）、join（口语）

**在售窗**:
映射层对当期班兜底设的范围门：竞彩业务日 ∈ 北京当期 ±1 天（`mapping.default_live_window`，生产同步与身份审计共用同一函数）。窗内的场在已物化全集零命中时才查当期班，窗外一律不查——当期班档案是累积表，不设门会把历史零命中场全量混入。与每拍重解析范围的「扫描活窗」（±2 天）不是一回事。
_Avoid_: 活窗（特指 ±2 天的扫描活窗）、在售期（指销售状态的时间段）

**在售链**:
在售窗内、尚未被已物化全集（`fixture_universe`）锚定的场经当期班兜底落下的 SourceMatchLink（`meta.origin="live_shift"`）：同样走两步确定性键，命中另加开球 ±10 分钟硬门（越界=改期/错档不入链），不校准 kickoff；身份仍按「身份确认四态」判（双侧命中即确认，单侧只是候选）。它不是临时映射；universe 次日锚定后同一链按历史面重解析、origin 随之洗掉，不是异常。
_Avoid_: 临时链/临时映射（它是正式 SourceMatchLink，只是证据取自当期班）、未链（在售 ≠ 未链）

**身份确认四态**:
一条 SourceMatchLink 相对于「能否写下游事实或支撑价格」的判定：**confirmed**（字面名双侧直链、人工别名双侧直链或人工链）、**candidate**（单侧候选，只供取证；独立结算比分相符仍只是候选——比分只定位冲突，不确认身份）、**rejected**（候选的独立结算比分不符；已确认链比分不符只记核对结果）、**ambiguous**（多候选）。不再解析得出的未确认候选保留待复核，已确认链才撤。另有无链行=unlinked。确认带生效时刻（`confirmed_at`），as-of 读口按决策时刻判时点资格；所有生产消费者经同一读口 `mapping.srct_identity` 取身份，拒绝不得回落自行匹配（ADR-0012 修订）。

**确认事实（confirmed_facts）**:
一条已确认链确认时所依据的身份事实：源侧主客与开球 + 运行面主客名（存链 `meta.confirmed_facts`）。旧确认只在它逐项未变时续用——同 sid 换对阵/换开球都是另一场比赛的事实，按当前证据重核，单侧即降回待核并留版本事件；旧链没存事实=无从证明未变，同样重核。开球纪元对不上（漂移超出自动校准上限）且无独立改期证据的只是候选（原因 `kickoff_conflict`），不校准开球、不产别名。
_Avoid_: 沿用确认（不核事实）、同名同日就当同一场而不看开球
_Avoid_: 已链（不区分态的旧说法——linked 行里既有确认也有候选）、严格/宽松读口（宽松读口已删）

**身份审计判定**:
存量身份审计（`identity_audit`，CLI `identity-audit`）对每条 srct SourceMatchLink 按证据复核后给出的只读判定词，与「身份确认四态」分开：四态是链此刻的身份，下游读口只认 `mapping.srct_identity`；审计判定只是复核结论，不改身份——要落盘走 `identity-audit --apply` 的重解析或人工裁决。判定词全集与各自判据只有一处出处：`identity_audit.VERDICTS` 与同模块的 `_verdict`。
_Avoid_: 把审计判定当身份态用（下游读口不读它）、在别处另抄一份判定词清单

**不经重解析的路径**:
身份审计里三类行不重解析、按路径直接给判定（规则只在 `identity_audit._recheck_path` 说一遍），不落缺省值：**`manual`**——人工链（`method='manual'`），判定同为 `manual`；**`no_sid`**——歧义行（`source_match_id` 为空），无从重解析，判定归 `ambiguous`；**`not_rechecked`**——没有可重解析的比赛全集时没复核的非人工链，判定同名，只表示「没复核」而非证据结论，报告同时 `degraded`。全集不可用有两种来由：语料桥缺席；桥在而全集读空、库里有依赖它的链——这一种与生产同步同一判据（`mapping.empty_universe_degraded`，同步对同一份输入整次零动作），审计不另抄判据、也不逐行给出读数。前两类的判定不依赖全集，降级时各归各桶。
_Avoid_: 把 `not_rechecked` 读成 `unverified`（那是别名依赖且无比分的待人工裁决清单）或 `manual`（已裁）、把歧义行记进 `manual` 桶、全集读空时照常重解析并报「下一拍会撤链」（同步对同一份输入是零动作）、在审计里另抄一份空库判据

**全集读空护栏（空≠无）**:
比赛全集（`fixture_universe`）读得出却一行都没有，而库里有依赖它的链：这次空读不可信，按降级处理——**不得当事实写库**。判据只有 `mapping.empty_universe_degraded` 一份，消费方共用、不各抄一份；「哪些链算依赖它」按消费方守的规则分两种口径（`dependents`）：缺省的 `universe_backed`（同步、审计）只认靠全集解析出来的链（srct、带 sid、非人工、非 live 来源），在售期「全集空、live 行在场」是合法形态、不降级；`any_link`（赛果核验、开球覆写）任何带 sid 的已链行都算——它们守的是「不拿未知覆盖已存核对」「不拿降级输入发布」，人工链、live 链的行上同样存着核对与开球覆写，库里只有人工/live 链时原因另具名（`mapping.UNIVERSE_EMPTY_MANUAL_LIVE_ONLY`）。生产同步（`sync_fixture_links`）整次零动作、不撤链；身份审计（`review_links`）不逐行重解析；赛果核验（`verify_link_evidence`）只报数不写——不拿一次空读把已存的核对刷成「无比分」、把被拒候选洗回普通候选，返回的 `degraded` 带原因（桥缺席是 `mapping.BRIDGE_UNAVAILABLE`；核验的护栏与比分出自对全集的同一次读）；竞彩银层的**开球覆写**（`mapping.srct_kickoff_overrides`——五玩法 Silver 的 kickoff 冗余列取源T canonical 开球）读不出可信的覆写时同样降级（**降级的输入不发布**）：桥缺席、全集读不出、全集读空而库里有带 sid 的已链行，都带原因返回；周重建 `jc-silver-rebuild` 这一拍让位——发布账记 `deferred`、note `kickoff overrides degraded: <原因>`，盘上的上一份好银层保持可读，输入恢复后的下一次重建照常；手工 `jc-silver` 同则拒绝构建（`--allow-degraded-kickoff` 显式越过才按台账开球构建——越过的构建在银层 `_meta.json` 里自带 `kickoff_overrides_degraded` 自称降级：手工路径不落发布账，这份血缘只此一处；键只在降级时出现，健康产物的 `_meta` 键集与字节不变，供应链水位读口随之带出）。研究身份面物化（`jc_srct_identity` 的 `materialize_jc_srct_identity` / `materialize_jc_srct_catalog`）是这条原则在研究库侧的对称面——输入与库都不同，护栏各入口自判，共三道：Bronze 锚空（文件缺席）、Bronze 在位却读成空面（崩溃留下的 0 字节文件）、比赛全集 / 日页目录读空——都是「空 ∧ 旧面非空 ⇒ `degraded` 零动作不清旧面」；首跑（旧面空）照常建面，但这个豁免的资格在写事务内、拿到写锁之后才复查——事务外判「旧面为空」读到的只是已提交快照，并发的另一次物化可能刚建好非空面，复查到旧面已非空即回滚、按 `degraded` 返回，不拿空输入清掉刚建好的真面。全集读空而库里没有口径所认的依赖它的链是合法形态，照常处理；部分为空（缺几行）不在此列，缺的那几行按镜像真值处理、行回来后自愈。读失败（语料桥缺席、视图缺席）不归这条判据，由各读口自行降级。
_Avoid_: 把「读空」当「已知没有」（空≠无）、在别的消费方另抄一份判据、读空时把终面未知写成 `unsettled`（那是没核，不是核对结论）、护栏读一次全集再读一次取数据（两次读之间全集可能变）、拿同步的口径去守核验或开球覆写（人工/live 链上也有已存核对与覆写）、「旧面为空」只在事务外判一次（并发物化下那只是已提交的旧快照）、把降级标记落成健康产物里值为空的键（`_meta` 被按 Bronze 锚等逐字节比对，键集只在真降级时才多一个）

**研究面严格资格**:
研究身份面（官方 MatchCode → 源T sid）里一条链能否进严格消费：tier1/2 字面双侧直链恒可；tier3/4 派生链须**独立结算比分相符**。与运行面「比分不确认身份」**有意不同**——研究面是历史面，有独立赛果可核，比分在这里是否决项（生产 v6：tier3/4 共 17,839 条，其中 17,827 条有可比比分、分歧为 0）；运行面是前向准入，决策时无赛果可核，只认名字证据（ADR-0012 2026-11-27 修订第 4 条，用户裁决保持）。
_Avoid_: 把两面的确认规则当成同一件事去「统一口径」

**人工裁决账（jc_identity_adjudications）**:
研究库的 append-only 裁决表：对某个对象（官方 MatchCode 等）落一条人工裁决（族 kind、裁定 decision、理由、证据出处、裁决人）；修订=新行 supersedes 旧行，旧行不改不删。物化会消费其中两族——catalog_link（撤链/强制链）与 catalog_orientation（方向裁决）；其余族只记账。CLI `identity-adjudicate` 落账。
_Avoid_: 直接改库改链（修订必须留账）

**方向裁决（catalog_orientation）**:
人工裁决账里的一族：确认某场的竞彩盘口/赛果帧与源T 顺序相反——竞彩官方载荷的名字字段偶与赔率/赛果帧反序，是名字判不出的换向。生效后该行按换向归一；名字同向而比分镜像的行在裁决前只标为比分冲突、不进依赖方向的消费。「比分镜像 ⇒ 换向」不可自动化：行政改判（场上结果 vs 判罚结果）会误判。裁决与行自身证据矛盾时（名字同向且同比分非对称相符）不施加，留冲突标记待复核。候选的第一来源是足彩官方名单序（运行库 `pool_matches`，按竞彩 matchId 列主客）= 竞彩帧序：`identity-adjudicate --queue` 里 `pool_order=reversed` 的已链场进 `direction_candidates`，只读出证、不自动换向。
_Avoid_: 用比分反向自动判换向

**发布账（BuildPublication）**:
一个策略产物层（比赛特征 Gold / 五玩法 Silver / JC HHAD Gold / 身份面）每次发布尝试的留痕行：built / deferred / failed、实际输入版本与该层积压。让位与失败同样留账，盘上的上一份好产物仍可读——「最新构建器能算出多少」不等于「盘上发布的是哪一版」，后者只认发布账与数据集 `_meta`。
_Avoid_: 构建成功（让位/失败也是一次有账的尝试）、水位（泛指——水位是读数，发布账是事实）

**身份日账 / 封账**:
观测面按**北京时间已结束的自然日**出的账（08:50 出昨天的账）：五道日门（新 ID 处置差额按集合核对，只核封账窗结束前已入库的 ID / 严格消费者在链未确认时被读取——只计窗内写入的消费记录、按写入时刻的身份判 / Odds API HTTP 请求尝试数，历史备用（旧收盘档案的本地读取）另列对账 / 未处置 miss / 关键定拍漏跑）、发布版本与供应链水位、当日新 ID 与晚到、待同步 ID、逐场生命周期四步时刻。**绿**=结构对版 ∧ 完整 ∧ 五门齐零；缺字段、证据缺失、漏跑一律不计通过。关键定拍按**结果**逐拍判（日账 v3）：有发布账的定拍只有让位/失败的尝试不算跑过；两个计划拍是两个实例，末拍没跑成且当天没有更晚的建成补上=少一拍，早拍让位/失败而末拍建成=可核恢复。生命周期四步的时刻都须早于封账窗结束（重跑旧日报不得读未来）。
_Avoid_: 滚动 24h 窗（旧口径，已废）、总数相减（同数不同 ID 会漏）

**结案窗**:
身份改造的连续生产验收窗：连续 7 个完整绿的自然日、覆盖一个完整周末（周六与周日都在窗内）、且窗内至少一场真实新售比赛走完「发现→锚前确认→同锚合格数据→正式完场」（锚前确认按停售锚时点从版本留痕复原）。任一日不绿即从该日重新起算；结案还须期末隔离复算对平、且其截至日不早于窗口末日（最近一份为准）；未对平、或复算里有面降级（没真算，报告 `degraded` 具名）门都不开。
_Avoid_: 观察期（泛指）、七日滚动（不是滚动窗，是连续完整日）

**TeamAlias / 别名供给**:
一个 team 的跨源名字登记行（per-source provenance：srct 中文变体、srct_en 英文活水、manual 人工、clubelo 英文桥、odds_api/propline 停采历史）。供给不灭定则：凡活源携带队名必须登记或进未匹配清单（ADR-0013）；但**只有人工裁决行（manual）能参与场次匹配**——自动别名来源不可证，不得用来确认身份（ADR-0013 修订）；英文域互通走三级 NameIndex 确定性匹配，同名异队冲突进人工队列不硬配。边界：任期/队籍身份不在此链上——主空间=源T 原生键（ADR-0014），transfermarkt 别名桥只作对账锚。
_Avoid_: 别名回填（无 provenance 的泛称）、映射（那是场次层，见 SourceMatchLink）

**srct_en**:
源T raw odds_1x2d 页自带英文队名（`hometeam`/`guestteam` var）经 mapping_sync 重解析落入 team_aliases 的登记源（source='srct_en'，ADR-0013 §2）——唯一无需英文锚即可引导的英文活水：历史回填与增量走同一条零网络路径；队级幂等门兜常态成本，同名异队后到者进冲突清单不硬配。31 条 manual 热修（2026-11-07）与它 UNIQUE 幂等共存互证。
_Avoid_: 英文名（泛称——provenance 必须可指到 source）

**ScheduledDataset**:
一个定时采集数据集的注册声明（`datasets.py` 的 DatasetSpec）：名字、cron、任务函数（实现住所仍是 tasks）、cli 参数、checkpoint 表清单，附形状位——resume（停用项 False：serve 仍注册、恢复清单排除）与 cli（False = 纯调度任务或手写 handler 保留）；cli 子命令、Prefect flow、serve deployment 与恢复/停用清单由它推导。任务实现只有一份，cli/flow/api 都是它的 adapter。
_Avoid_: 任务注册（泛指）、定时任务（口语可用，实体一律 ScheduledDataset）

### 语料

**TrajectoryCorpus**:
以逐庄赔率"开→收"时序为主体、按 CorpusScope 圈定的多赛季历史数据集（2017/18 赛季起，源T 回填 + 增量；2020 前仅轨迹+亚盘深度）；服务漂移/时序研究与建模扩展，不作结算事实源。
_Avoid_: 时序数据（泛指）、历史库

**CorpusScope**:
轨迹语料的 15 项赛事清单（五大+英冠+荷甲+葡超+土超+比甲+苏超+瑞超+挪超+欧冠+欧联），按竞彩出场频率×市场流动性圈定；采集范围与建模范围（TIER1_COMPETITIONS）解耦——采进来不等于进模型。
_Avoid_: 联赛白名单、大流动性清单（口语可用，实体一律 CorpusScope）

**CorpusStore**:
repo 外独立数据资产树（默认 ~/goalx-data/），承载 TrajectoryCorpus 的 raw 压缩件、bronze 解析层、silver canonical 层与研究查询库；与运行面仅经只读桥互通，采集故障与运行面互不波及。
_Avoid_: 数据目录（泛指）、数据仓库（口语可用，实体一律 CorpusStore）

**当期班**:
源T 当期在售与当日完赛场次的盘前采集面（调度面 `srct-shift`，票 65）：按在售清单发现场次、逐场走开售/每日/临场拍；开售拍为每场 sid 建档（联赛/主客/开球），落 CorpusStore checkpoint 的 `srct_shift_matches`——**累积表**，完场后行不删。它是映射与在售赔率的兜底输入，不是赛果真值（完场收口仍走日页）；代码里的 `live_rows` / `live_shift` 指它的投影。
_Avoid_: 在售清单（只是发现入口，不是档案）、实时数据（口语）

**SilverKernel**:
silver 层各 builder 的共同实现面（`data/silver.py`）：分区/整文件 parquet 原子写、幂等重建清理、事件流去重核 keep_value_changes（A→B→A 保留、同值心跳丢弃、不可解时间跳行——jc sp_change_event 与 srct odds_change_event 一份语义）、bronze 选取迭代与数值/赛季工具。磁盘布局唯一落点是 CorpusStore.silver_path()/raw_dir()。
_Avoid_: silver 工具函数集（口语）、公共 helper（泛指）

**BuildGuards**:
重构建任务的资源与并发防线族（`data/duck_limits.py` + `srct_remat` 锁/余量探测 + `tasks.gold_rebuild` 段级隔离）：duckdb 连接三件帽（memory_limit+树内 spill+threads≤4，建库/消费/选轨三连接同口径）；silver_build_lock 重任务并发预算=1；headroom≥6GiB 探测不足即 deferred 让位明日自愈；market/gold 重段各起 spawn 子进程执行——段退出 OS 全额回收（arena 残留根治），子进程硬死（OOM）转 deferred、spawn 基建失败 fail-loud。
_Avoid_: 内存护栏（口语可用，实体一律 BuildGuards）、限流器（歧义）

**本地报价研究候选**:
相对于某项 Competition 具有本地投注市场关联、值得检验其报价相对跨市场共识是否含增量信息的 `(Competition, bookmaker_id)` 组合；候选身份不代表已证实领先、预测增益或数据覆盖达标。
_Avoid_: 本地核心书商、领先书商

**最后可见记录价**:
在指定源页时间之前，该书商该玩法的源页轨迹中最后一条完整报价；它不表示该时点实际可见或可下注。
_Avoid_: 实时可买价、真实收盘价

**证据版本（Evidence Version）**:
一次冻结实际读到的输入：身份版本（锚时点已确认的 sid 与确认时刻）+ 逐书报价行（三价、源发布时刻、本机收到时刻）+ 读数时的 Silver 构建戳。基线冻结把它落 `market_baseline_snapshots.evidence`；旧行没有记录=严格重放资格未知，不回填猜测。
_Avoid_: 拿当前 Silver 回看锚（那是最新视图，不保证锚时已发布）

**源时钟重放 / 收到时钟重放 / 实际可见重放**:
同一锚的三种重放口径（`baseline-replay-audit`）。源时钟=当前 Silver 里源发布/本机收到时刻 ≤ 锚的报价——历史源端研究用，锚后才发布进 Silver 的报价会进来；收到时钟=原件信封里本机收到时刻 ≤ 锚的最后一封；实际可见=按冻结时记录的证据重算——决策当时真正读到的版本，严格回放只认它，且读数须在锚的读数窗内（晚读另标 `recorded_late_read`）。Silver 是最新视图，再物化会把观测时刻整体后移，锚可能对它读不出价——那是「读不出」，不是「锚后发布」。
_Avoid_: 把源时钟重放当成当时可见、把 Silver 读不出当成锚后发布
