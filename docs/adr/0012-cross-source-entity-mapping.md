# ADR-0012: 跨源实体映射——确定性键物化（定则 1 转正）

日期：2026-09-27
状态：已接受（票 77 落地；修订 ADR-0010 §"映射走确定性键（定则 1）"的雏形表述）

## 背景

多源并存（源T 语料、竞彩官方、fdhist/Understat/538 训练域、clubelo）后，场次 join
此前是散装的：CLV 收盘锚在查询期用中文队名+北京日期即时模糊匹配（票 75 两步法）；
jc 台账 kickoff 与运行面 fixtures 不通约；clubelo 英文名映射挂账；Understat/538 各自
一次性 alias join。用户裁决（2026-09-27）："大量交叉源必须有机制互相映射比赛、球队、
可能球员，不然无法准确 join；kickoff 统一走源T"。映射错配会污染对账/CLV/结算全链。

## 决策

1. **物化层单一住所**：`data/mapping.py` + `source_match_links`（v23）——
   fixture_id × source 一行，`method` 记命中路径（primary_key / kickoff_exact /
   manual），`status`=linked/ambiguous，候选与漂移档案进 `meta` JSON。消费端
   （evaluation/ingest）只读该层入口（`srct_sid_for_fixture` 等），不自行重写匹配。
2. **两步确定性键 + 变体组，禁自信合并**：① 主客中文队名+北京日期精确；② 兜底
   kickoff（北京 naive）精确+主队名精确。变体组形态把 canonical 名与
   team_aliases(srct/manual) 别名一并参与（真树点测发现竞彩/源T 系统性命名变体如
   「赫塔费/赫塔菲」，单名形态结构性卡死）——仍是精确串匹配，命中路径记 provenance。
   唯一命中才落链；多候选落 ambiguous 进人工队列（`manual` 覆写）；零命中不落行。
   manual 链永不被自动同步覆写；不再解析的链撤除（镜像真值）。
3. **kickoff canonical=源T**：已链场次（含 manual）的 fixtures.kickoff_utc 向
   fixture_universe 对齐——≤12h 漂移自动校准并留前值档案，超限/撞唯一键只标记进
   人工队列。jc 停售时刻仍 JC 官方独供，不在此列。
4. **别名属主红线**：team_aliases 表归 modelling（ADR-0008）；映射层只产出
   (team_id, 源T队名) 对，由编排层（tasks）交 `team_align` 落库；别名组注入同理
   （data 不直查 modelling 表）。clubelo 英文名经既有英文别名（odds_api/propline）
   三级解析桥接（source='clubelo'），未覆盖进人工队列不硬配。
5. **查询期兜底保留且语义不变**：票 75 的 SQL 两步法降为无链兜底（多命中取 sid
   首行，对账场景可接受）；物化层更严（多候选不硬配）。两引擎并存是接受的成本，
   漂移风险由两侧单测共同钉住。

## 后果

- CLV 收盘锚：先查物化链（sid 直查），无链走兜底——快路只增不减，基线语义不变。
- jc_sp_change_event 的 kickoff 冗余列注入式改走映射（corpus 树保持纯净，覆写由
  编排层组装注入，jc 台账兜底）。
- 球员映射 YAGNI 预留：源T pid 域内自洽，首个跨源消费方（LLM 信息层）启用另票。
- 审计起步门（tier1 未映射 <2%）report-only：门是排期信号不是 CI 红灯。
- 真树首跑（2026-09-27，195 场）：两轮 bootstrap 88→96 链、0 歧义、tier1 未映射
  11.9%→4.76%；余量=CorpusScope 外联赛（结构性）+一字变体（set-alias 人工补线）+
  语料窗口右缘（silver 重物化后自然补链）。

## 2026-11-27 修订（srct-identity-followup）：确认四态、候选不自证与方向裁决

复审在隔离库证实 §2 的两步键可被候选自证：单侧 `kickoff_exact` 链产出的别名
在下一轮把同一链升为双侧 `primary_key`；用同一 sid 派生的源T 赛果又能给该链
佐证。§2/§5 的兜底语义随之收窄：

1. **链分四态**——`confirmed` / `candidate` / `rejected` / `ambiguous`
   （`mapping.srct_identity`；运行库 v73 的 `confirmed_at`/`evidence` 两列 +
   append-only `source_match_link_events` 版本留痕）。双侧名直链（字面名或
   人工裁决别名）+ 同日立即确认；单侧 `kickoff_exact` 只是**候选**。**独立
   来源**的结算（非源T 的正式赛果、按官方 MatchCode 对齐的体彩官方完场）
   只定位冲突、**不确认身份**——单侧、同刻、比分相同都只产生候选（复审
   反例：同主队同开球的错场可因官方比分恰好相等而被误确认）。候选比分
   不符即 `rejected`，相符仍只是候选；已确认链比分不符只记核对结果、不动
   确认（冲突进裁决队列）。确认生效时刻晚于决策锚的，前向读口当时仍读作
   待核。不再解析得出的未确认候选**保留待复核**（撤掉就无人能再读到它，
   研究读口还会把它当成「完全无链」放开旧查询兜底），已确认链才撤；行与
   最新版本事件不一致=未经版本化写入口改过，其确认不沿用。
2. **候选不自证**：候选不产出别名对、不校准开球、不供给正式赛果与价格；
   变体组只注入人工裁决别名（`team_align.trusted_alias_sets`）。
3. **§5 的查询期兜底改显式 opt-in**（`allow_fallback`），仅限明确标记的历史
   研究用途；前向与正式消费一律走已确认读口，读口的拒绝不得被查询期的
   单侧推断覆盖。
4. **研究面与运行面的确认规则有意不同**（2026-11-27 用户裁决）。研究
   身份面（官方 MatchCode → 源T sid）的 tier3/4 派生链凭**独立结算比分
   相符**取得严格资格（`_strict_flag`）：历史面有独立赛果可核，比分在这里
   是否决项而非唯一证据（tier3/4 本就有名字侧证据）；生产 v6 实测 tier3/4 共
   17,839 条，其中 17,827 条有可比比分、分歧为 0。运行面是前向准入，决策时没有赛果可
   核，只认名字证据（本节第 1 条）。统一二者的代价是研究面 −17,827 条
   （24.8%）、HHAD Gold −1,454 行，收益按估计接近 0。
5. **名字判不出的换向走人工方向裁决**。竞彩官方载荷的
   `homeTeamAllName/awayTeamAllName` 偶与赔率/赛果帧反序（已观察到的例子
   集中在天皇杯、亚洲杯、奥运、世预赛、超霸杯；成因未查明）。主客方向仍
   只由球队身份判定；名字同向而比分镜像的行标
   `score_reversed`、按比分冲突待复核，不进依赖方向的消费。「比分镜像 ⇒
   换向」不可自动化（实测 6 条里 1 条是行政改判）；人工核实后落
   `kind=catalog_orientation, decision=confirm`（研究库 v12），物化时按
   换向归一并留 `meta.orientation_adjudicated`。裁决不施加于与行自身证据
   矛盾的行（名字同向且同比分非对称相符——名字与赛果都否认换向，留
   `meta.orientation_conflict` 待复核）；落账时对象须是身份面里已链的
   官方 ID。
