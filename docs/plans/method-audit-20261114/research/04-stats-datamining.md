# 票 04 · 统计与数据挖掘准则对标（判决门与读数协议审计）

Type: research · 完成 2026-11-14。对照系=概率统计与数据挖掘最佳准则（多重检验/顺序检验/效应量与 CI/功效/偏差与窥探分类学/基础率/回归均值/辛普森/因果）；被对照面=GoalX 判决门与读数协议全部底稿。角色=**对照，不翻案**。

底稿（内部一手来源）：
- `docs/plans/edge-ledger.md` §1（判决词/δ/无法识别三行）、§2 主账（E-01…E-50）、§3 教训 33 条、§4.1/§4.2
- `docs/plans/lessons/` L-01…L-30 全目录 + README
- 判决门实例正文：`docs/plans/edge-research-20261112/reports/13-route-a-run.md`（E-40）、`.scratch/edge-deep-20261113/research/d-line/E-48-report.md`（E-48）、`.scratch/autoresearch-20261107/reports/32-rw-stepdown-first-week.md`（票 32 RW）
- 功效审计 `.scratch/edge-audit-20261109/research/03-power-audit.md`（38 条全覆盖 MDE 核算）

三门速览（本票锚点）：

| 门实例 | 协议 | 读数 | BH 是否改变结局 |
|---|---|---|---|
| E-40（路线 A） | BH m₁=8 单侧 α=0.05，两段式 holdout | 8 读全阴，全 adj=1.0（真实最小 p=0.478），GATE=FAIL | 否（名义即不过） |
| E-48（D 线打包批） | BH 轮级单家族 m=41（含 14 断供 p=1.0 占位） | 最小 adj=0.916（名义最小 p=0.057），GATE=FAIL，确认窗零触碰 | 否（名义即不过） |
| 票 32（S1 RW） | 旧门 ∧ RW stepdown（21 段 FWER α=0.05） | 假阳率 18.7%→0.7%；有效临界 z≈2.89；p10-20:d p_raw 0.0165→p_rw 0.252 | —（FWER 0.7% vs 目标 5%=过保守） |

**总判**：GoalX 的统计纪律在多重检验、预注册/holdout、效应量-量纲、功效分账、偏差分类学五个面上**处于或高于数据科学业界常规**，金融回测前沿工具（RC/SPA/DSR/RW）已按 E-28⑥' 引入。真缺口集中在三处：滚动决策面的跨时间错误率控制（G-1）、BH 家族无权重/无分层/无独立过滤（G-2）、EV 门的场数-选注功效单位错配（G-3，库内已注记未改门）。「比常规更严」确有其事（T-1 轮级单家族+占位、T-2 ∧叠加+FWER 0.7%），假阴性量级已逐条算出；对已落账三门**零判决翻转**，风险是前瞻性的。

---

## 一、三栏对照表（准则 × 业界常规 × GoalX 现状）

判定口径：**同形**=业界常规已有等价物；**超常规**=严于或细于业界常态；**缺口**=业界常规有、库内无（编号 G-n）；**过严**=比常规更严且带假阴性代价（编号 T-n，详见第三节）。

| # | 准则 | 业界常规（源） | GoalX 现状（出处） | 判定 |
|---|---|---|---|---|
| 1 | FDR 控制（BH） | BH 1995（独立）；BY 2001 证明 PRDS 正依赖下 BH 仍控 FDR，任意依赖需调和级数收紧 [S1][S2] | EM-1 晋升门 BH α=0.05（E-32）；E-40/E-41/E-48 单侧 BH；J2 m=5、J1 51 检验 BH；同轮切片共享底层场次=正相关，PRDS 下 BH 合法 | 同形 |
| 2 | FWER 控制（Holm/Bonferroni/RW） | Holm 1979；RW 2005 把 stepdown 形式化为 data snooping 校正、2016 高效算法 [S3][S4] | Holm 进 delay 分层（L-04）；RW 挂 S1 21 段族（票 32）；Bonferroni-8 水位象限（L-29）；E-28⑥'「BH 为主+同族相关时 RW+DSR 式 max-z 折减」 | 同形（RW 用于相关同族=正解；∧ 叠加见 T-2） |
| 3 | 家族定义/分层/gatekeeping | EMA 2017：家族可分层，主假设 gatekeeping（固定序列/图形法）为常规 [S10][S11]；多族选择性推断有正式框架 [S9] | E-32 修订 C：**轮级单家族**（一轮全部候选合一，断供 p=1.0 全入族，「任何先筛减家族再校正的实现均属违约」）；§4.2(1) 分母同步扩 | **过严 T-1 / 缺口 G-2** |
| 4 | 加权/自适应 FDR | Storey 2002 π₀ 自适应 q-value [S8]；IHW 协变量加权 BH（同 FDR 下提升功效）[S6]；独立过滤（与 p 无关的过滤合法且增发现 ~50%）[S7] | 无：无权重、无 π₀ 自适应、无独立过滤；断供占位反而撑大分母（E-48 m=41 中 14 条零数据） | **缺口 G-2** |
| 5 | 可选停机（窗内 peeking） | peeking 使名义 p 失效（Johari 2017 A/B 实证）[S15]；组序贯 α-spending（Lan–DeMets 1983）[S13]；anytime-valid 置信序列 [S14] | 窗内结构性免疫：每窗只碰一次（E-32 三段切分）；两段式 holdout（验证窗 BH 存活才开确认窗，GATE=FAIL 则零触碰，E-40/E-48 拒绝行落账）；六步门⑥按注册总尝试数校正+DSR 折减（E-28⑥'） | 同形（以「不窥视」代「校正当窥视」，对固定窗判读是更强解） |
| 6 | 序贯监测（滚动面重复读数） | CUSUM/ARL 校准是过程监测标准 [S16]；always-valid p 支持持续监控下的有效推断 [S14][S15] | S1 每日扫（RW 只校窗内 21 段）；周报晋升=「本周 new 且最新观测仍越门」（两窗复现要求）；H8 漂移门+至多重扫一次/90 日冷却；E-36 CLV 主钟滚动 50 注反复读数 | **缺口 G-1**（残余：滚动钟与晋升位无跨时间 α 支出；靠人裁/冷却/new-only 缓冲） |
| 7 | 效应量 vs 显著性 | ASA 原则 3/5：阈值与效应量不可互代 [S17]；确认级阈值上修提案 p<0.005（只针对新发现声明）[S18] | 晋升门三重含效应量地板（EV≥3% ∧ z>2 ∧ BH，E-32）；逐票 breakeven δ=(1−oq)/o 统一量纲（§1，2026-11-12 02 号裁决，禁「pp vs 抽水」直比）；MDE₈₀ 强制随报（§1 判决词行） | **超常规**（显著性单独不定生死已成文；EV≥3% 地板经 δ 重判追溯注记后由读数说话） |
| 8 | CI 文化 | ASA 原则 3；点估计+CI 优先于二值判读 [S17] | L-23 点估计恰为零≠排除性判决（E-12 降级实证）；判决必附 CI 排除带/MDE；E-09 −51.2% CI[−83.3,−19.0] 方向稳/幅度不可精引的分级表述；E-45 U1「统计面 supported+经济面无效」两臂并报 | 同形/超常规 |
| 9 | 功效分析 | Cohen 1988；ICH E9 §3.5 前瞻样本量 [S12] | E-30 σ 实测（1.525）驱动门设计（CLV 门快 364–1454×）；功效门先行（E-46 主面 n=2,025 MDE₈₀=6.54pp<7.0pp 过门才跑）；样本量由 MDE 反推（E-23 重判门 ≥400 场）；MDE 双档制（约定档判/实测档报，§3#33）；判决词分立以 MDE₈₀<参照效应（E-05 0.0087）为界（E-40/E-48 逐条执行） | **超常规**（DS 业界常态是缺功效账；本库 38 条全覆盖审计且分立到判决词） |
| 10 | 选择偏差对照 | 对照组设计（等注量/安慰剂） | L-07 同接受率对照（E-03 实证：K3 6.1pp 分离在等注量对照下消失）；L-06 安慰剂（E-15 断点被无 XI 安慰剂复制=伪迹）；E-06 早价机会=选择效应（组由收盘回选）；E-17 模型选中侧=移离侧 | 同形/超常规 |
| 11 | 幸存者/登记偏差 | 预注册+阴性结果入账为 QRPs 解药 [S20] | 三段切分+预注册冻结（逐字执行零即兴，E-40/E-48 复盘）+append-only 试验账 196 条含全阴（E-32）+L-17「报告必附试了 N 个切片、预期假阳性 m 个」 | **超常规**（独立研究者尺度上罕见地完整） |
| 12 | p-hacking/QRP 分类学 | 研究者自由度/可选停收/选择性报告/HARKing 分类（Simmons 2011「present anything as significant」）[S19][S20] | L-19 版本纪律（解冻限五类：价格/身份错误、时间泄漏、重复、错结算、证据不可追溯）；E-15 事后子集挖掘禁止；E-09 变体全报；E-48 树族 run1 作废留档、验证段整段重跑零读数外泄；超参冻结于开发窗 | 同形/超常规 |
| 13 | 回测过拟合（金融同业） | White 2000 RC、Hansen 2005 SPA、Bailey 等 2014 PBO/CSCV、DSR、HLZ 2016 挖掘环境下 t>3.0 [S21]–[S24] | E-28⑥' DSR 式 max-z 折减（N=注册总尝试数）+RW（同族相关）；票 33 PBO 不可行核验（试验账形态=批量写入戳，逐期时序不可复原）诚实了结、未来轮留重开条件 | 同形（前沿工具已入协议；PBO 缺席见 G-4） |
| 14 | 基础率 | 对照基率必设 | E-12 事件窗反应率 22.6% 必须对「JC 平时也一直在调盘」的基率 18.6%（教训入账）；L-15 分母诚实（分母 48 不硬判+rule of three 上界 6.2% 入等待条件） | 同形 |
| 15 | 回归均值 | 小样本极值扩样回归 | L-14 小样本候选宿命（+8.4pp n=69、+123.5% z=2.15 均死于扩样）——且由验证窗**制度化**而非依赖自觉；教练轴先验明写「换帅叙事=均值回归无真效应」；E-23 分年不稳注记防把单年读数当结构 | 同形/超常规 |
| 16 | 辛普森/组成伪迹 | 分层/标准化/可压缩性检查 | J2 pooled −3.16pp 分解出带组成伪贡献 −1.39pp（L-28）；J1 边际差 ≈3pp 几乎全由赔率带组成解释（L-27）；E-45 ΣΔ≡0 恒等式内检抓出带边际漏尾格伪影（§3#31）；E-42 滚动窗对十年基线在慢性趋势下结构性偏红的注记 | 同形/超常规（恒等式内检是自创强项，已建议模板化） |
| 17 | 因果 vs 相关 | 反事实基线/安慰剂/机制可排除性 | L-10 反事实基线（flat-k 压缩模型解释的结构不算机制，E-02）；L-11 字面门≠机制门（门过但均一抽水驱动=无判别力）；E-45 as-of 轨迹 83.8% ttg/crs 先于 had=调价非同步的**时序机制证据**；L-12 物理现象≠可交易（滞后 63.6% 真但吃它 −51%） | 同形（以机制门+反事实+安慰剂落地；无 DAG 形式体系——本场景非必需） |
| 18 | 单侧 vs 双侧 | ICH E9 §5.5：单侧 0.025 预注册≡双侧 0.05，方向性假设单侧合法 [S12] | 方向增益门单侧 α=0.05（E-40/E-41/E-48 log-loss 改善）；探测/漂移门双侧（S1 丨z丨、水位象限 Bonferroni-8、H8）；EV 门 z>2 按双侧 5% 惯例判读（03-power-audit §一） | 同形（各预注册声明；无系统假阴性——详见 T-3 判定：不是过严项） |
| 19 | 阈值文化（挖掘环境） | HLZ 2016：多重挖掘下新因子 t>3.0 [S24]；Benjamin 2018：新发现 p<0.005 [S18] | RW 有效临界 z≈2.89≈t>3.0（票 32 实测）；两段式=发现（BH α=0.05）/确认（一次消费）分层——与「确认级更严」提案同构 | 同形（探测面临界值与 HLZ 建议同量级，方向一致） |

---

## 二、真缺口清单（业界有、库内无）

| # | 缺口 | 证据与量级 | 业界解法（源） | 严重度 |
|---|---|---|---|---|
| G-1 | **滚动决策面的跨时间错误率控制**：S1 的 RW 只校正「单窗内 21 段」，逐日重复消费同一监测面、周报晋升位、E-36 CLV 主钟（滚动 50 注活动窗反复读数）无跨时间 α 支出或 e-process。CLV 主钟的 L1 触发（CLV<3% 且不显著→收缩）是**负面判决**型决策——重复窥视在真 edge 存在时制造的是**过早收缩=假阴性方向**的风险：50 注窗对 e=2% 功效约 80%（E-30），对 3% 更高，但单次读数的误触概率随读数次数复利（逐月读 12 次的累计误触以每次 ~1−功效 为上界累积，无 anytime-valid 校正） | E-30/E-36 协议面；H8 有 90 日冷却+至多一次重扫（已是部分序贯纪律），S1 周报「new 且仍越门」=两窗复现要求（缓解），残余暴露=主钟与晋升位 | always-valid p / mSPRT（Johari 2017/2022，Optimizely 生产部署）[S15]；置信序列（Howard 2021）[S14]；CUSUM/ARL（过程监测标准）[S16] | **中**（人裁+冷却+new-only 三层缓冲后残余风险不大；主钟最值得补：换 any-time-valid 均值界即可，样本量已足） |
| G-2 | **BH 无权重/无分层/无独立过滤**：E-32 修订 C 把「任何先筛减族」定为违约，同时未提供加权通道——主假设与结构性零功效占位（断供 14 条 p=1.0）同权入分母 | 量级见 T-1（调整后 p ×1.52 膨胀；本批零翻转） | IHW 协变量加权 [S6]；Bourgon 独立过滤（与 p 无关的过滤合法且 +50% 发现）[S7]；π₀ 自适应 [S8]；EMA 分层 gatekeeping [S10] | **中**（前瞻性；修复不动 FDR 上界，见 T-1 改法） |
| G-3 | **EV 门的场数-选注单位错配**：n 地板 200/200/100 写的是**场**，z>2 的功效单位是**选注**——n_sel 中位 25 时 z>2 需 +21~+78pp 效应（03-power-audit），+3% 门需 n_sel≈1.7 万=结构上不可达。**读法已被约束**（「全阴」=「未出现 ≳25–110pp 量级候选」注记+§1 判决词行），但**门设计未按功效重整**：E-32 注记自认「未来重扫注册应写明 z>2 门在预期 n_sel 下的可检效应量级」，协议未升级为强制字段 | E-32 修订 C/D 注记；E-07/E-10/E-11 弱功效 6 条中的 3 条 | 前瞻功效分析强制化（ICH E9 §3.5 同精神）[S12] | **中**（不影响已落账判决的正确读法；影响未来重扫的门设计与「全阴」的沟通成本） |
| G-4 | **PBO/CSCV 缺席**：票 33 核验=试验账形态（批量写入戳+窗口聚合串）使逐期时序不可复原——账的形态设计非损坏，G-10 条件裁定以证据了结；未来轮若落账逐期观测可重开 | 票 33/reports/33-pbo-feasibility.md | PBO/CSCV（Bailey 等 2014）[S23] | 低（已诚实了结且有重开条件） |
| G-5 | **注册总尝试数 N 无单一机器账面**：六步门⑥/DSR 折减依赖 N=注册总尝试数，EM-1 有试验账（196 条）可查，但 S1 逐日扫描、H8、纸面探针的尝试不在同一 N 里——DSR 折减的 N 口径靠人工汇集 | E-28⑥' 文本 vs 各台账分立现状 | 同 G-1 序贯工具族；登记纪律已足，差一个汇总视图 | 低-中 |

---

## 三、过严清单（假阴性专项，本票独有）

每条：更严的证据 / 业界常规（出处）/ 假阴性量级估计（能算则算，本文全部闭式复算：Φ(μ−z_c) 功效、80% 功效 μ₈₀=z_c+0.8416；BH 阈值 α/m 单侧）。

### T-1 轮级单家族（m=45/41）+ 断供 p=1.0 占位全入族 + 全面禁先筛

- **更严的证据**：E-32 修订 C 原文「家族=该轮进入验证窗的全部候选……任何先筛减家族再校正的实现均属违约」；实例=E-48 m=41（其中 14 条断供/未达 p=1.0 占位）、票 20 hhad m=45、E-45 U1 36 格轮级。分母扩张纪律（§4.2(1)「每次扩族=BH 分母必须同步扩」）进一步保证分母只增不减。
- **业界常规**：EMA 2017 [S10]——家族分层与主假设 gatekeeping（固定序列/图形法 [S11]）是注册试验常规；与 p 值无关的**独立过滤**被证明合法且典型增益 ~50% 发现 [S7]；协变量加权 BH（IHW）在同 FDR 控制下提升功效 [S6]；多族选择性推断有正式框架 [S9]。库内禁令防的是「按 p 筛」的作弊——但按**供给/n** 过滤与 p 无关，恰是 Bourgon 判定的合法情形；「断供 p=1.0 入族」在功效上等于给零信息假设分权重 1。
- **假阴性量级**（闭式+数值验证）：
  - 占位的机械效应=全体调整后 p ×(41/27)≈**1.52 均匀膨胀**（BH adj 对 family 尺寸齐次缩放；用 E-48 的 27 个真实 p 复算：最小 adj 0.604（m=27）→0.917（m=41），与机器账 0.916 吻合）。
  - 单信号独存（rank-1）临界：m=41 需 p<0.00122（z>3.03）；剔除占位 m=27 需 p<0.00185（z>2.90）；若按 E-40 式切片族 m=8 需 p<0.00625（z>2.50）。
  - 真信号非中心 μ 下的存活概率：μ=2.8 → 0.41（m=41）/0.46（m=27）/**0.62（m=8 分族）**；μ=3.0 → 0.49/0.54/0.69。80% 功效 MDE：μ₈₀=3.87（m=41）vs 3.34（m=8）——轮级单家族使所需效应量 **+16%**。
  - **本批三门零判决翻转**：E-40 最小真实 p=0.478、E-48 最小 p=0.057、E-41 最小 p=0.334——名义层即不过 0.05，BH 不是当前约束（约束是无信号本身/SE）。风险完全是前瞻性的：未来 p∈0.001–0.005 带的真信号会被分母压制（例：p=0.0018 信号 m=27 adj≈0.049 存活、m=41 adj≈0.074 死）。
  - 叠加单切片 n 极小的复合代价：EM-1 EV 面 z>2 门在 n_sel 中位 25 下需 +78pp（03-power-audit）——BH 在该面不是第二重杀手（z 门已结构性排除 +3%~+20pp），**分族与否对 EV 面无实质差别**；BH 分母的假阴性代价集中在 log-loss 类主读数（n≈400–966、MDE 已贴近参照效应）。
- **判定**：**过严-中等**。可在不动 FDR 上界的前提下回收：①预注册「供给门槛=与 p 无关的过滤条件」（断供/未达门槛切片在 BH 前机械剔除，留痕入账）；②主切片小族 gatekeeping（主假设 m=2–3 先裁，余族 BH）；③双报 m=41 与 m=27 两口径敏感性。①③ 成本为零且与「分母同步扩」纪律不冲突（那条防的是**加族**，不是**剔除结构性零信息占位**）。

### T-2 RW stepdown 抬临界值至 z≈2.89（∧ 旧门叠加，S1）

- **更严的证据**：票 32——新门=「旧门 ∧ RW」两重收紧；合成校准世界 300 次实测 FWER **0.7%**（目标 α=0.05，过保守 ≈7×）；RW 临界 z≈2.89（旧门 2.0）；`p10-20:d` p_raw 0.0165→p_rw 0.252 被拒。功效注记原文「越门需 ≳3σ 量级偏离（MDE 相应抬升，人裁读数时注意）」。
- **业界常规**：RW 单独即控制 FWER≤α [S3][S4]——∧ 叠加无额外错误率收益、纯损失功效（0.7% 实测即证据）；探测/监测面业界更常用 **FDR**（BH q=0.05，21 段的隐含临界 z≈2.2–2.6，随信号数浮动）或序贯 CUSUM/ARL 校准 [S16]，FWER 是确认面工具；HLZ t>3.0 [S24] 是「全文献累积挖掘」尺度，单日扫描挂 t≈2.9=把「每日」当「全文献」用——保守但自洽（S1 定位=漂移监测哨兵，宁缺毋滥有管理理由）。
- **假阴性量级**（票面点名：1–2pp 真信号存活概率）：
  - 用票 32 实测带 SE：p20-30:d（n=360，SE=2.27pp）1pp→μ=0.44、2pp→μ=0.88；RW 门（z_c=2.89）存活概率 **0.7% / 2.2%**；旧门（z_c=2.0）也只有 **5.9% / 13.2%**。p10-20:d（n=122，SE=3.42pp）更小（RW 0.5% / 1.1%）。**结论：1–2pp 信号在 90 日窗的死刑不是 RW 判的，是 n 判的**——2pp@80% 功效需 n≈2,500–3,600/带（Bernoulli σ 0.36–0.43），窗内 n=100–360 差一个数量级。RW 只是把本已渺茫的存活再砍一半。
  - RW 的边际假阴性集中在**真 2.0–2.9σ 信号**：μ=2.34（≈S1 首发现 −8pp 的量级）功效 0.63→**0.29**（×0.46）；μ=2.5：0.69→0.35；μ=3.0：0.84→0.54。80% 功效 MDE 2.84·SE→**3.73·SE（+31%）**。
  - 强信号不死（票 32 单测：z≈10.7 → p_rw=1/(B+1) 仍越门）。
- **判定**：**过严-轻到中**。两处可回收而不升错误率：①去掉 ∧（RW 单独作门即已 FWER≤5%，把 0.7% 的过保守让回给名义 5%）；②接受「监测面=探测」语义改 FDR 或 CUSUM。已知缓释：S1 是漂移哨兵而非发现面（十年级结构读数在 E-01 类大样本面做，带级 SE 0.3–0.4pp、MDE≈1pp——1–2pp 结构在那上面可判）；票 32 已把功效注记留作人裁输入，本条为其补上量化。

### T-3 单侧门的常规性

- **现状**：方向增益门（log-loss 改善、EV 转正）单侧 α=0.05（E-40/E-41/E-48）；探测/漂移门双侧（S1 丨z丨、水位象限 Bonferroni-8 双侧、H8 位移门）；EV 门 z>2 按**双侧** 5% 惯例判读（03-power-audit §一「一律双侧 5%」）。
- **业界常规**：ICH E9 §5.5 [S12]——方向性假设预先声明时单侧检验合法，且单侧 0.025≡双侧 0.05（即监管默认把「单侧」理解为 **0.025** 而非 0.05）；非劣效/单向获益主张单侧是标准做法 [S11 系]。
- **判定**：**不是过严项，方向正确**。理由：①方向增益门用单侧 α=0.05（临界 z=1.645）比双侧 α=0.05（1.96）**更宽**，只有对齐 ICH 语义改单侧 0.025 才等宽——库内未这么做，实际是常规偏宽松用法；②反向不丢信息：恶化方向照样报（E-48 ③t 显著负、E-40 点估计一致为负的判读权重），单侧只是「恶化不作存活判据」的预先声明，与「负 EV 发现」（E-09）的发现层报告不冲突；③真正比常规略严的一处是 EV 门 z>2 双侧惯例（单侧 α=0.05 下临界 1.645：μ=2 真信号功效 0.64 vs z>2 的 0.50）——量级轻微（μ₈₀ 2.84 vs 2.49 个 SE），且 z>2 是行业通用黑话，不构成系统假阴性源。唯一注记：EV 门（双侧惯例）与 BH 门（单侧）侧别口径不统一，各预注册分别声明、无违约，建议 §1 口径表补一行统一声明「方向门单侧、探测门双侧」。

### T-4（附）两段式 holdout 合取门——同形非过严

验证窗 BH 存活才开确认窗=发现→复制两段设计（基因组学与临床 II→III 期同构），是主流而非过严；合取功效=两窗功效之积（0.8×0.8=0.64）是买确认级复现的常规代价，且失败即死条款被 L-30 五类重开纪律（含③功效改善）平衡。**不列入过严清单**。

---

## 四、判决词一致性抽查（「已搜索未发现」vs「无法识别」分离）

规则：§1 判决词行（2026-11-12 起）——功效不足的阴性=**无法识别**（必附功效数字）；**无效**=已搜索空间内未发现（边界随附）；两者不得互代，几十注的切片禁止写成阴性结论。抽查 §2 阴性/证据不足条目 12 条（规则生效前后的条目分开）：

| 条目 | 判决词 | 功效账 | 一致性 |
|---|---|---|---|
| E-40（规则后） | 主切片=无效（已搜索未发现，MDE₈₀ 0.0024–0.0043<参照 0.0087）；SC0=无法识别（结构性无数据）；次读数=无法识别（n_sel≤30） | MDE 随报+边界清单 §7/§8 | **合规（标杆）** |
| E-41（规则后） | 主读数无效（MDE₈₀ 0.0021/0.0045<0.0087）；次读数=无法识别（触发面空）；E0/SC0=门槛剔除机械留痕 | MDE 随报+边界 | **合规** |
| E-48（规则后） | 供给达标切片=无效（MDE 0.0024–0.0067<0.0087）；树族/断供 7 切片=无法识别（功效不足/供给未达，逐窗数字）；H13=「无法识别（功效不足，n=67，MDE₈₀ 随报）」预注册原文 | 逐切片 MDE+断供账 | **合规** |
| E-45/E-43/E-46/E-47（规则后） | U1 统计面 supported+经济面无效分立；选场集中维=无法识别（残差附数）；U6/U5=无法识别（n=36/128，MDE₈₀ 23.6/12.4pp）；闸①=直接证据非统计 | MDE 随报 | **合规** |
| E-12（规则前+修正） | refuted→2026-11-10 人裁降级「已搜索空间内未发现（带边界）」 | CI[38.6,61.4]% 含 55% 门、MDE₈₀=16.3pp、缺口 10.6× | **合规（分立执行的首案）** |
| E-07（规则前+注记） | 已搜索未发现（边界 §4.1）+功效注记「n_sel 中位 25→可分辨 ≳21–110pp；+3% 门结构上不可达」 | 审计补数 | 合规（append 补齐模式） |
| E-10（规则前+注记） | 已搜索未发现+「CI 上界 +26%~+150%，+3% 未被排除是本族诚实边界」 | 审计补数 | 合规 |
| E-11（规则前+注记） | 已搜索未发现+「验证窗 n_sel=4 处决=协议处决非统计处决，不可读作荷兰效应被证伪」 | 审计补数 | 合规（自我约束精确） |
| E-16（规则前） | 证据不足冻结（第三判决词）+排除带注记（away≥+7.8pp；+8.4pp 恰被排除、+7.7pp 未被） | 审计补数 | 合规 |
| E-22（规则前+修正） | 2026-11-12 修正「已搜索票族内未发现，全票空间未封闭」+下游引用注记（E-23/24/25/26/30/31 的旧封顶线引用全部重述） | 外部评审触发 | **合规（主动纠错案）** |
| E-03 / E-19（规则前） | 「下注面无信号」「无信号」——**措辞在 §1 判决词枚举之外**（应为「已搜索未发现」）；但功效足（E-03 random 臂上界 −11.2% 钉死无正 EV；E-19 审计=真阴性） | 审计背书 | **措辞层轻微不一致（语义不越界）**——append-only 纪律下不回改原文，可加一行指针注记 |
| E-13（联动） | refuted-by-prerequisite 维持，关闭依据重述为 B1 同构+结构论证，重开条件随 E-12 同步 | n=8 零排除力注记 | 合规 |

**抽查结论**：2026-11-12 分立规则生效后的条目（E-39/E-40/E-41/E-43/E-45/E-46/E-47/E-48）**100% 逐条分立+MDE₈₀ 随报**；生效前条目由 03-power-audit（38 条全覆盖）以 append 注记补齐功效维度，其中 E-12 降级、E-22 修正两案为分立纪律的自我执行证据。仅存两处旧式措辞（E-03/E-19 的「无信号」），语义均有功效足审计背书，属措辞层遗留、非判决层违约。分离执行在库内**高度一致**。

---

## 五、结论与建议（供汇票 07，不执行）

1. **方法栈判定（本票轴）**：站得住。五面超常规（效应量量纲/功效分账/预注册 holdout/登记偏差/恒等式内检），三缺口（G-1 滚动决策面序贯校正、G-2 BH 加权分层、G-3 门-功效单位错配）均非判决层错误——已落账三门读法全部正确且零翻转。
2. **过严回收清单（假阴性专项，全部不动错误率上界）**：①断供占位改 p 无关预注册过滤（或双报 m 口径）——回收调整后 p ×1.52 膨胀与 +16% MDE；②S1 去掉 ∧ 叠加（RW 单独即 FWER≤5%，把 0.7% 让回名义）——回收 2.0–2.9σ 信号约一半功效；③§1 补侧别声明。三条都是协议小修，走人裁。
3. **1–2pp 问题的正面回答**：RW/BH 均不是 1–2pp 信号的约束——n 才是（90 日窗差一个数量级）；该量级结构在库内由十年级面（MDE≈1pp）承担，分工正确，但建议 S1 文档明示其探测下限（MDE₈₀≈9.3pp@n≥100）防误读。

## 源列表

外部源（S1–S24；检索 2026-11-14，英文学术词）：

- [S1] Benjamini & Hochberg (1995), Controlling the False Discovery Rate, JRSS-B 57:289–300. https://www.stat.purdue.edu/~doerge/BIOINFORM.D/FALL06/Benjamini%20and%20Y%20FDR.pdf
- [S2] Benjamini & Yekutieli (2001), The Control of the FDR in Multiple Testing under Dependency, Ann. Statist. 29:1165–1188（PRDS/任意依赖）. https://www.semanticscholar.org/paper/fcef2258a963f3d3984a486185ddc4349c43aa35
- [S3] Romano & Wolf (2005), Stepwise Multiple Testing as Formalized Data Snooping, Econometrica 73:1237–1282.
- [S4] Romano & Wolf (2016), Efficient computation of adjusted p-values for resampling-based stepdown multiple testing, Stat. Prob. Letters 113:38–40. https://www.sciencedirect.com/science/article/abs/pii/S0167715216000389
- [S5] Clarke, Crawford, Steele & Vignoles (2020), The Romano–Wolf Multiple-Hypothesis Correction in Stata, Stata Journal 20(4). https://journals.sagepub.com/doi/10.1177/1536867x20976314
- [S6] Ignatiadis, Klaus, Zaugg & Huber (2016), Data-driven hypothesis weighting increases detection power in genome-scale multiple testing (IHW), Nature Methods 13:577–580. https://pubmed.ncbi.nlm.nih.gov/27240256
- [S7] Bourgon, Gentleman & Huber (2010), Independent filtering increases detection power for high-throughput experiments, PNAS 107:9546–9551. https://pubmed.ncbi.nlm.nih.gov/20460310
- [S8] Storey (2002), A Direct Approach to False Discovery Rates, JRSS-B 64:479–498（π₀/q-value）. https://genomics.princeton.edu/storeylab/papers/directfdr.pdf
- [S9] Benjamini & Bogomolov (2014), Selective Inference on Multiple Families of Hypotheses, JRSS-B 76:297–318. https://academic.oup.com/jrsssb/article/76/1/297/7075946
- [S10] EMA (2017), Guideline on multiplicity issues in clinical trials (EMA/CHMP/44762/2017). https://www.ema.europa.eu/en/multiplicity-issues-clinical-trials-scientific-guideline
- [S11] FDA (2022), Multiple Endpoints in Clinical Trials — Guidance for Industry（分层/gatekeeping）. https://www.fda.gov/regulatory-information/search-fda-guidance-documents/multiple-endpoints-clinical-trials-guidance-industry
- [S12] ICH E9 (1998), Statistical Principles for Clinical Trials（§3.5 样本量/功效；§5.5 单侧 0.025≡双侧 0.05）. https://www.ema.europa.eu/en/documents/scientific-guideline/ich-e-9-statistical-principles-clinical-trials-step-5_en.pdf
- [S13] Lan & DeMets (1983), Discrete sequential boundaries for clinical trials, Biometrika 70:659–663（α-spending）.
- [S14] Howard, Ramdas, McAuliffe & Sekhon (2021), Time-uniform, nonparametric, nonasymptotic confidence sequences, PNAS 118(1)/Ann. Statist. 49:1055–1080. https://arxiv.org/abs/1810.08240
- [S15] Johari, Koomen, Pekelis & Walsh (2017), Peeking at A/B Tests: Why It Matters, and What to Do About It, KDD'17（mSPRT/always-valid p，Optimizely 部署）. https://www.kdd.org/kdd2017/papers/view/peeking-at-ab-tests-why-it-matters-and-what-to-do-about-it
- [S16] Page (1954), Continuous inspection schemes, Biometrika 41:100–115（CUSUM）；NIST e-Handbook §9.1. https://www.itl.nist.gov/div898/handbook/pmc/section3/pmc31.htm
- [S17] Wasserstein & Lazar (2016), The ASA Statement on p-Values, The American Statistician 70:129–133. https://www.amstat.org/asa/files/pdfs/p-valuestatement.pdf
- [S18] Benjamin et al. (2018), Redefine statistical significance, Nature Human Behaviour 2:6–10. https://pubmed.ncbi.nlm.nih.gov/30980045
- [S19] Simmons, Nelson & Simonsohn (2011), False-Positive Psychology, Psychological Science 22:1359–1366. https://pubmed.ncbi.nlm.nih.gov/22006061
- [S20] Forstmeier, Wagenmakers & Parks (2017), Detecting and avoiding likely false-positive findings – a practical guide, Biological Reviews 92:1941–1968. https://pubmed.ncbi.nlm.nih.gov/27879038
- [S21] White (2000), A Reality Check for Data Snooping, Econometrica 68:1097–1126. https://www.ssc.wisc.edu/~bhansen/718/White2000.pdf
- [S22] Hansen (2005), A Test for Superior Predictive Ability, JBES 23:365–380.
- [S23] Bailey, Borwein, López de Prado & Zhu (2014/15), The Probability of Backtest Overfitting (PBO/CSCV), Journal of Computational Finance / SSRN 2326253. https://papers.ssrn.com/sol3/papers.cfm?abstract_id=2326253
- [S24] Harvey, Liu & Zhu (2016), …and the Cross-Section of Expected Returns, Review of Financial Studies 29:5–68（挖掘环境下 t>3.0）.

内部底稿：见文首清单。全部功效/阈值数字由本文闭式复算（正态近似；BH adj 数值验证与 E-48 机器账 0.916 吻合）。
