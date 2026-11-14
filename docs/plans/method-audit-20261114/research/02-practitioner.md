# 02 从业者源对标（Pinnacle / Buchdahl-football-data / Trademate）

Type: research（method-audit-20261114 图票 02）
日期：2026-11-14。检索语言：英文通用词汇；本票角色=对照不翻案。

## 0. 范围与已覆盖区划界

**对照对象（GoalX 现行栈）**：CLV 门=唯一现实准绳（E-30：σ 实测 1.525，比 ROI 门快 364–1454 倍）、双层纸面账户 auto-v2（E-37，定论权=历史回放）、真金阶梯=六步门+探针 CLV 双条件未触发（E-35，门链已压缩为「EM 幸存者+历史回放 CLV 显著为正→短前向执行现实检查→人裁放量」）、收缩五级（E-36：CLV 主钟=最近 50 注已结算探针活动窗+探索钟=52 周批）、税墙口径（E-31：20% 偶然所得税、免税桶 ≈¥9,800/桶、合规天花板 2–8 万/年）、¥20/晚池面测量帽（E-37 修订⑤）、六步门①–⑥含修订②'⑤'⑥'（E-28）、停机规则（E-34）、L-20 CLV 外锚。

**库内已覆盖区（本票不重做，交叉底稿）**：
- staking 全景（Kelly/分数 Kelly/1/4 Kelly+1% cap+open-bets 扣减/flat 对照/禁 progression/纪律表：日 3–5%、周 7–10%、DD≥15% 减半、20–25% 熔断）＝`docs/plans/goalx-quant/research/04-staking-and-systems.md` §1/§5；
- CLV 基准与样本量（Pikkit 200+/300–500+ 注阈值、beat rate 60–65%/70% 口径、Unabated 去水 CLV 精度）＝04-staking §3.4–3.5/§4；
- yield 预期与「长期盈利者 3–5%、+1~3% CLV 已强」＝`14-edge-and-expected-returns.md`（Pinnacle "luck or skill"）；
- 六步门框架＝`.scratch/goalx-quant/research/60-betting-strategy-foundations-20261107.md` §一·五；
- 四外部方法卡（Wheatcroft COD/Unabated 参考线/Buchdahl wisdom-of-crowd 锚时点/Clair-Letscher）＝`docs/plans/edge-research-20261112/research/04-method-cards.md`（2026-11-12 核验）。
- 2026-11-13 外部顾问核对（§5-23）覆盖面：γ 主观线协议/Hindcast 三锁/校准-利润分账（主观判断面）、B 线锚敏感性臂、FD 断点、联赛优先级——**非从业者公开方法面**，与本票差集见 §5。

**本票新增核验的一手源（12）+ 库内交叉引用（9）**：见 §6 源列表。Pinnacle 站内三个文章 URL（2017/2024/2025）当前经 rebrand.ly 跳转到失效域（反爬/死链），其引文经两轮独立搜索快照核到并注明；football-data 与 Trademate 原文均全文核到。

---

## 1. 三栏对照表

| # | 从业者惯例（出处见 §6） | GoalX 现行（指针） | 归类 |
|---|---|---|---|
| 1 | CLV 判读双统计量：均值比值（odds_taken/odds_close−1）**加** beat rate 卡方/t 检验 vs 50/50（Buchdahl 2016-12：26 注/约 2 个月即判技能；23/26 缩数卡方 p≈1/10 万） | CLV 门=均值 z 检验（σ=1.525 实测、功效推导，同 edge 3–64 注；E-30）——单统计量，无 beat rate 检验 | **①有我无（轻）**＋③同形异门（见 §4.1） |
| 2 | beat 阈值口径：发布收盘价需 beat ~3/4 时间；去水「真价」≥50% 即正期望（Pinnacle 2017-11） | 判据=z 显著性（非比例阈值）；σ 口径即去水价语义（Pinnacle 主锚+副锚，E-29） | ③同形异门 |
| 3 | CLV≈yield 经验律：87,960 对预收盘×收盘比值对实际收益 1:1 斜率≈1.00（Buchdahl 2016-08；2024 重述「beat 10%→~10% yield」） | 「CLV edge≈EV edge」为**待验证假设**（σ_CLV 未实测=§4.1#8；β 批次探针 ≥200 笔后重跑 E-30） | **②我严他松**（见 §3.2） |
| 4 | EV retention 追踪：平均 CLV÷平均账面 EV 个人比率；低限额 EV 存活仅 28–30%、高限额 ~3/4；**>24h 提前注账面 EV 几乎全蒸发**；低限额面提高 EV 门槛（Buchdahl 2026-10） | 无 retention 仪表；拍点-开球时距与报价年龄只作数据质量注记（E-07 F8：median 7.2h）；「提前注 EV 是幻觉」已由 E-09 陈盘定罪（−51.2% z=−3.12）从下注面钉死 | **①有我无（中，最重一条）** |
| 5 | CLV 判读按赔率带分层：短赔 beat rate 天然高（~1.40 均价 ~73%）；降赔=降方差惯例（Pinnacle 2017-11；Trademate 2020-11） | CLV 门不分赔率带；方差话语在研究底稿（04-staking §4）非判读栈 | **①有我无（轻）** |
| 6 | 纸面→真金：直接小额真金是主流实录（Trademate 员工 $1,000 起步、30% Kelly、2% 帽、$20 上限、零纸面期）；工具纸面模式仅作界面熟悉（Trademate 2020-12；RebelBetting paper trading 模式）；泛源建议纸面 1–3 个月/数百注后 0.5–1% 真金 | 真金阶梯：EM 幸存者（历史回放）→历史回放 CLV 显著为正→短前向执行现实检查→人裁→¥1000 级→六步门放量；**永不满足则永不真金**（E-35） | **②我严他无**＋③同形异门（见 §3.1/§4.2） |
| 7 | 记录与对账：tracker 逐注含收盘价+CLV（OddsJam/Pikkit）；**BookSync 与书商账户对账**消灭手工录入错（Pikkit） | append-only 试验账 196 条+edge_findings/observations+ledger audit+CLV 回填+晨检 15 项（E-32/E-33/E-37） | ③同形异门（对账对象：书商单 vs 自账 append-only；见 §4.7） |
| 8 | 方差/回撤话语：连败期望化（2,000 注 ~62 次 5 连败；1,000 注内 10 连败概率可算）（Pinnacle/Buchdahl）；MDD 期望 22 单位 @1,000 注属正常（Pinnacle drawdowns，库内已核） | 研究底稿已有 MDD 期望话语（04-staking §4.2）；运行栈收缩钟以 CLV 主钟+探索钟（产出率）触发，非回撤触发（E-36 修订） | 覆盖于底稿＋③同形异门（钟变量不同，见 §4.3） |
| 9 | staking 纪律：30% Kelly+2% cap+同场相关多线**降注**（Trademate）；1/4 Kelly+1% cap+open-bets 扣减（RebelBetting/库内 04-staking 结论） | 分数 Kelly+按 edge 估计不确定度收缩（E-28 修订⑤'，Baker & McHale）；修订①每场至多一注（**禁**同场多注）；池面 Kelly=0+¥20 帽（E-26/E-37） | **②我严他无**（禁令 vs 调节，见 §4.5） |
| 10 | 多策略组合：两条谋生路（选赢家/找价值：matched→arb→value）；value→hedge→arb 转换降风险（Trademate 2025-01）；无正式组合相关性纪律话语 | §5-4 组合管理框架「等首批幸存者才具体化」+§5-22 组合 Kelly 规则**已预登记**（Whelan 联合优化+全局帽） | **②我严他无**（预登记 vs 无制度；见 §3.5） |
| 11 | 容量天花板：Pinnacle 限额/赢家限制→低限额 EV 折减口径（Buchdahl 2026-10）；行业容量=margin+限额 | 税墙（E-31：20% 全额税、免税桶、天花板 2–8 万/年）——JC 无赢家封号但有税线+购票上限 | ③同形异门（见 §4.4） |
| 12 | 「CLV 是 #1 长期盈利预测器」「P/L 短期全在说谎，先看 CLV」（OddsJam/Trademate/Pinnacle 2025 共识话语） | CLV 门=唯一现实准绳（E-30/L-20）——同结论，由 σ 功效推导独立到达 | 同形同门（互证，非差集） |

---

## 2. 差集清单：①业界有我们没有

按票面重点排查面逐项，附建议处置（供票 07 归类 L-30 或不归类=不动；本票不执行）。

**D-1（中）CLV beat rate 双统计量判读**。Buchdahl 惯例=均值比值与缩数 beat rate 卡方/t 检验并用作弊/技能判读（26 注即出卡方 p≈1/10 万级别的判读；「实际收益与 CLV 隐含收益背离=作弊/删损信号」）。GoalX CLV 门只有均值 z（E-30）。beat rate 检验在探针期小样本下与均值 z 互补（方差更低、对少数大 CLV 注不敏感）。成本近零（同一份逐注 CLV 数据加一列检验）。**建议**：作为 E-37 纸面账户探针读数面的报告项采纳（判读级，不动门）；归类倾向=L-30 不归类＋报告面新票（若票 07 裁采纳）。
- 出处：[S2] Buchdahl 2016-12（26 注/23 缩数卡方）；[S8] Pinnacle 2017-11（3/4 与 ≥50% 阈值）；交叉 [S14] Pikkit beat rate 60–65%（库内已核）。

**D-2（中，本票最重）EV retention（平均 CLV÷平均账面 EV）追踪仪表+按「拍点-开球时距」分层**。Buchdahl 2026-10：账面 EV 到收盘的存活率是可追踪的个人比率；低限额 28–30%、高限额 ~3/4、**>24h 提前注几乎全蒸发**——「早锁的账面 EV 多为幻觉」。GoalX 有同构事实（E-09 提前吃陈价 −51.2% 定罪；E-07 F8 报价年龄 median 7.2h 只作数据注记）但**没有把 retention 做成常规仪表**，而 σ_CLV 实测（§4.1#8）正是「CLV edge≈EV edge」的验证缺口——retention 比率是该验证的第一读数面（探针账面 EV vs 实现 CLV 的比值逐月滚动）。**建议**：挂 E-37 探针读数面+§4.1#8 验证票前置读数（探针 ≥200 笔时与 σ_CLV 同批重跑 E-30）。归类=L-30 ③功效改善类候选（服务已登记缺口）。
- 出处：[S3] Buchdahl 2026-10（28–30%/~3/4/>24h 蒸发+retention 比率+低限额抬 EV 门槛）。

**D-3（轻）CLV 读数按赔率带/时距分层报告惯例**。从业者默认短赔 beat rate 高、降赔降方差（[S5] Trademate 2020-11；[S8] Pinnacle 2017-11 ~73%@短赔）。GoalX 判读栈不分带。**建议**：随 D-1/D-2 同一报告面分层列（零新数据）。不单独归类。

**D-4（轻，前瞻）真金后与销售方账单的外部对账面**。从业者 tracker 生态的核心价值之一=BookSync 与书商账户对账防手工录入错（[S14] Pikkit，库内已核）。GoalX 纸面账无外部对账对象；真金后（E-35 短前向确认）需要「票面↔结算↔银行流水」三方对账清单。**建议**：作为条目挂 E-35 短前向确认清单（前瞻项，不现在建）。

**D-5（不建议采纳）连败/回撤期望仪表的运行面**。从业者把「当前连败 vs 样本期望连败」当心理/纪律仪表（[S11] Pinnacle/Buchdahl losing-run：2,000 注 ~62 次 5 连败）。GoalX 研究底稿已有同构话语（04-staking §4.2 MDD 期望），运行面探针量小、无真金语义、价值低。**建议**：不采纳（底稿已覆盖，运行面无增量）。

**D-6（不可迁移，记录在案）value→hedge→arb 执行转换**。Trademate「先 value 后对冲成 arb 降风险降收益」（[S7]）。JC 单一运营方无对手报价面，机制不存在（同 04-method-cards 卡 2 不可迁移逻辑）。**不采纳**。

检索排除说明：多策略组合管理（票面重点排查项之一）在从业者公开面**未见正式组合纪律**（Trademate 谋生路系列只讲策略菜单与先后次序，无相关性/总敞口管理话语）——该项不产生①类差集，反落入②（GoalX §5-22 已预登记组合 Kelly 规则，见 §3.5）。

---

## 3. 过严清单：②我们有而从业者常规没有

逐项评估「是否过严（假阴性风险）」。结论先行：**六处更严中无一处建议放宽**；一处（3.1）有结构依赖注记。

**3.1 真金前置链（EM 幸存者+历史回放 CLV 显著为正+短前向+人裁）vs 从业者直接小额真金**。
- 业界：工具 +EV 信号→$1,000 级直接真金，30% Kelly、2% 帽（[S6] Trademate 员工实录，零纸面期；[S7] 谋生路系列）。业界能这样做的前提=sharp 工具生态（Pinnacle/Betfair 实时价+2% margin 环境）里 CLV 几十注即可判。
- GoalX：JC 13% 抽水+单一运营方，「外购 +EV 信号」不存在；判读介质只剩历史回放（E-37 定论门撤的人裁依据）；E-30 功效计算=ROI 门 3.2–12.9 年不可达→CLV 门前置是唯一可行而非额外严。
- **过严判定：否**。结构依赖注记：链的入口「EM 幸存者」以 EM-1 全阴为事实冻结——这不是门槛过严而是探索阴性；若 H8/教练轴/S5 出幸存者链即活。「永不真金」分支=E-31 已裁的验证场定位（利润中心不可行），非假阴性风险。
- 与人裁关系：从业者「真金才能测执行现实」的支持面**已被吸收**（E-35 定位澄清：短前向=执行现实检查非统计验证腿）。无冲突，指针=E-35/E-31。

**3.2 「CLV edge≈EV edge」按待验证假设处理（σ_CLV 实测缺口）vs 业界当经验律直接用**。
- 业界把 1:1 斜率（[S1] 87,960 对）当既证事实用；GoalX 坚持 JC 语境自测（§4.1#8，β 批次 ≥200 笔后重跑 E-30）。**判定：严而正确**——Buchdahl 样本=Pinnacle 自家市场（2% margin、高流动性），JC 13% 抽水+调盘不连续（E-08 滞后 63.6%）下 retention 结构无先验保证；且 [S3] 2026-10 文恰好证明该比率**随限额/时距大幅漂移**（28%→~75%），业界自己也在收紧。不是过严，是与业界最新方向一致。

**3.3 确认窗只碰一次+三段切分+判决词分立（无效 vs 无法识别+MDE 随报）**。
- 从业者回测话语只有 out-of-sample/前向纸面，无「一次消费」语义、无判决词分立（「no edge」混用）。GoalX 更严（E-32/L-03、02 号人裁）。**判定：无过严风险**——防的是数据挖掘与功效误判（E-11 荷兰幻觉管线实证），属票 04（统计与数据挖掘轴）域，此处只记录不展开。

**3.4 收缩五级 L0–L4（产出率/CLV 钟触发）vs 从业者 stop-loss（回撤/金额触发）**。
- 从业者无正式收缩阶梯（04-staking §5 纪律表为金额版）。GoalX L1–L4 以探索产出率与 CLV 主钟触发。**判定：非同轴比较**（见 §4.3）；一处注记——L2 停探针若在 σ_CLV 实测（§4.1#8）积累期触发会延迟该缺口闭合，但 L2 语义=停新部署+自动选针，已部署探针读数照积，风险低。

**3.5 组合 Kelly 预登记（§5-22 Whelan 联合优化+全局帽）与组合管理框架（§5-4）**。
- 从业者公开面无组合相关性纪律（§2 末排除说明）。GoalX 预登记防届时拍脑袋。**判定：更严且零成本**（登记态无运行副作用）。无过严风险。

**3.6 Kelly 按 edge 估计不确定度收缩（E-28 修订⑤'）+每场至多一注（修订①）+池面 Kelly=0+¥20 帽**。
- 业界=固定分数（30%/quarter）+同场多线降注（调节式）。GoalX=收缩式+禁令式。**判定：严而正确**——超注危害（Buchdahl Kelly 模拟，库内 04-staking §1.2：edge 高估 2–3 倍即翻赢为输）支持收缩；每场一注禁令有 E-26 目标函数教训与同场相关实证（Trademate「同场多线 huge swings」[S5] 正面警示）双重支撑。禁令比调节严，但池面/单关语义下无调节需求（玩法分离已裁，E-37 修订④）。

---

## 4. 同形异门：③同形式不同门变量/口径

1. **CLV 判读统计形态**：均值 z（σ 实测功效门）vs 均值比值+beat rate 卡方（经验阈值门：3/4 发布价/≥50% 真价/60–65% beat）。同形=「CLV 统计判读技能」；异门=我们功效推导、业界经验阈值。量级互证：业界 26 注 exploratory 判读 vs 我们同 edge 3–64 注 powered——同数量级，L-20/E-30 与业界经验自洽。
2. **真金第一步的 CLV 判读位置**：业界放真金小额期（执行现实含在判读内）；GoalX 放历史回放期+前向只做执行现实检查（E-35 定位澄清）。同形=「CLV 准入」；异门=判读介质（回放 vs 实盘）——JC 历史回放介质可得（bronze 十年），Pinnacle 生态不可得（工具用户无历史库），介质选择由数据禀赋决定，双向皆不可笑。
3. **止损/收缩钟变量**：E-36 产出率+CLV 钟 vs 业界回撤/连败金额钟。同形=止损体系；异门=钟读数（探索产出 vs 资金曲线）。无真金敞口时资金钟无意义，形同门异合理。
4. **容量天花板**：E-31 税墙+免税桶 vs Pinnacle 限额/赢家限制（[S3] 低限额 EV 折减=业界容量折减口径）。同形=容量约束认知；异门=约束源（税制 vs 书商风控）。Buchdahl 的限额折减方法（对账面 EV 打折）可迁移为 D-2 的时距折减版。
5. **同场多注**：修订①禁令 vs Trademate 降注调节。同形=同场相关风险认知；异门=处置（禁 vs 调）。E-09 逆向选择定罪后，JC 语境「同场多线吃同一陈价」无调节价值，禁令合理。
6. **记录与对账**：append-only 试验账+晨检（自账审计）vs tracker+BookSync（书商单对账）。同形=记录可信度机制；异门=对账对象（历史一致性 vs 外部单据）。真金前自账对账是唯一可得形态；D-4 补真金后位。
7. **纸面期上限**：业界 1–3 个月/数百注惯例 vs GoalX 双层纸面无日历上限但有 E-36 探索钟（52 周批活跃轮止损）——功能等价（时间止损），门变量不同（日历 vs 产出率），后者更合理。

---

## 5. 与 2026-11-13 外部核对的差集声明

- **11-13 那轮（总账 §5-23）覆盖**：外部顾问双分析交叉核对，产物=γ 相主观线协议骨架+Hindcast 三锁+校准/利润分账条款（§5-23 文档级升级）；~80% 建议已更严落地、~15% 与人裁冲突未采纳（「前瞻区=独立证据来源」vs 前向不承担证明职能；「先验英冠」vs 英超优先）；三处独立同点（FD 断点=E-29、Buchdahl 锚时点=B 线 §5.4 锚敏感性臂、log-odds 条件化=E-40）——**均为主观判断协议/锚时点/断点监测面，非从业者公开方法面**。
- **本票差集（那次未覆盖）**：CLV 判读的具体统计形态与阈值惯例（D-1/D-3）、EV retention 仪表与折减口径（D-2，业界 2026-10 才发表的新惯例）、纸面→真金晋升链对照（§3.1）、真金后书商对账（D-4）、连败期望话语的运行面取舍（D-5）、组合管理预登记对照（§3.5）。
- **同点与互证**：[S3]「>24h 提前注账面 EV 蒸发」与 E-09 陈盘定罪（吃提前价=−51.2%）同向互证，非冲突；[S1] 1:1 斜率与 E-30「CLV edge≈EV edge」假设同点（11-13 第三同点=log-odds 条件化，本票未新增第四处独立同点）。
- **与人裁冲突处：零**。最接近者为「从业者直接小额真金 vs E-35 永不满足则永不真金」——已被 E-31（验证场定位）+E-35 定位澄清（短前向=执行现实检查）两裁定覆盖，本票按纪律只对照不翻案（裁定指针：edge-ledger E-35、E-31、E-37 定论门撤 2026-11-11 人裁）。

---

## 6. 源列表

**本票新核（12；标 ●=全文读到，○=两轮独立搜索快照核到，原页当前死链/反爬）**：
- [S1] ● Buchdahl, *The Efficiency of the Pinnacle.com Closing Line*, football-data.co.uk/blog/pinnacle_efficiency.php（2016-08-04；87,960 对、1:1 斜率、margin 未除注记）
- [S2] ● Buchdahl, *Analysing Tipsters…closing odds*, football-data.co.uk/blog/closing_odds.php（2016-12-20；26 注卡方判读、比值法、CLV-收益背离=作弊）
- [S3] ● Buchdahl, *Pinnacle limits…EV retention*, football-data.co.uk/blog/pinnacle_limit.php（2026-10-09；28–30%/~3/4、>24h 蒸发、retention 比率、62k 注 CLV 优于 P/L、cluster bootstrap）
- [S4] ● Trademate, *CLV: The Real Edge Check*, tradematesports.com/en/blog/closing-line-most-important-metric-sports-betting（2021-02-11；去水价严格版、定义一致性、CLV 判过程 P/L 判结果）
- [S5] ● Trademate, *How to Reduce Variance in Sports Betting?*, tradematesports.com/en/blog/reduce-variance-sports-betting（2020-11-19；30% Kelly、2% cap、同场多线降注、时距-阈值规则：<2h 全档/2–6h ≥5%/6h+ ≥8%）
- [S6] ● Trademate（Alex 员工实录）, *Value Betting Journey: Getting Started*, tradematesports.com/en/blog/value-betting-journey-getting-started（2020-12-15；$1,000 直接真金、$20 上限、无纸面期；营销利益注记）
- [S7] ● Trademate, *How to Make a Living from Sports Betting, Part 1/3*, tradematesports.medium.com（2025-01-04；谋生两路、value→hedge→arb、副业复利、1,500 注 breakeven 用户例）
- [S8] ○ Pinnacle, *How often do you need to beat the closing line?*（2017-11-10；发布价 ~3/4、真价 ≥50%）
- [S9] ○ Pinnacle/Buchdahl, *Using the closing line to test your skill in betting*（2024-07；beat 10%→~10% yield；可靠性数据局限注记）
- [S10] ○ Pinnacle, *What Is Closing Line Value (CLV) in Sports Betting?*（2025-09）
- [S11] ○ Pinnacle/Buchdahl, *How long will a losing run last in betting?*（2,000 注 ~62 次 5 连败、1,000 注内 10 连败概率）
- [S12] ● football-data 博客索引+工具页（pinnacle_odds_dropper_bet_tracker；2026-11-14 检索）

**库内交叉底稿（9，已在库核验，不重复核）**：
- [S13] Pinnacle, *A question of luck or skill*（3–5% 长期盈利者、+1~3% CLV 强）——goalx-quant/research/14
- [S14] Pikkit CLV/ROI 指南（200+/300–500+ 阈值、beat 60–65%、BookSync）——04-staking §3.4/§4
- [S15] RebelBetting value betting guide（paper trading 模式、30% Kelly、open-bets 扣减）——04-staking §1.3/§3.2
- [S16] Unabated, *Getting precise about CLV*（去水 CLV 强制）——04-staking §4.1
- [S17] Pinnacle drawdowns 文（22 单位 @1,000 注）与 sample-size 文——04-staking §4.2
- [S18] Buchdahl Kelly 模拟（edge 高估翻赢为输）——04-staking §1.2
- [S19] Buchdahl wisdom-of-crowd 入场 vs 收盘 EV（锚需检验）——04-method-cards 卡 3
- [S20] OddsJam CLV 教育页（CLV=#1 预测器）——04-staking §3.1 + 本票搜索快照
- [S21] Buchdahl《Monte Carlo or Bust》——04-staking §4.2

---

*本文件为 method-audit-20261114 图票 02 产物；判决与调整归类归票 07，本票不执行任何变更。*
