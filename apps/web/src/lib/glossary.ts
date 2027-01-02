/**
 * 票 18 内容源（票 08 Answer 定稿 = TS 常量模块，纯前端零端点）：首批 10 词条。
 *
 * 口径准绳与同步方式（谁改哪边）：`.scratch/goalx-quant/glossary.md`（票 37 验收后
 * 转正为 `docs/plans/goalx-quant/glossary.md`，届时本注释指向它）是唯一口径准绳——
 * 口径变更先改那边，再同步转写进本模块；本模块只是 UI 呈现层，不得自创口径，
 * 也不得简化掉准绳里的警示（如"可投≠必成交""EV 是诊断量非机会信号"）。
 * 词条三要素（定义 / 判读方向 / 数字实例）齐全才上线（票 18 不变量：判读方向必填）。
 */

/** 词条结构（票 08 定稿字段：id/term/aliases/definition/direction/example/caution）。 */
export type GlossaryEntry = {
	/** 稳定 id：页内 tooltip 接入（GlossaryTerm）与测试锚点用。 */
	id: string;
	/** 词条名（词典页卡片标题；页内指标名默认展示文本）。 */
	term: string;
	/** 别名/相关叫法：仅参与检索命中，不改变词条名。 */
	aliases: string[];
	/** 定义（口径转写自 glossary.md）。 */
	definition: string;
	/** 判读方向（必填：高了好还是低了好 / 怎么读；缺失不上线）。 */
	direction: string;
	/** 中文数字实例。 */
	example: string;
	/** 口径警示（glossary.md 的警示逐条保留，不得删减）。 */
	caution: string;
};

/** 首批 10 词条（票 08 定稿清单：今日五件套 + 全局三件套 + 验证两件套，按该顺序）。 */
export const GLOSSARY: GlossaryEntry[] = [
	{
		id: "ev",
		term: "EV",
		aliases: ["期望值", "EV 偏差", "ev_deviation", "机会级 EV"],
		definition: "EV(H/D/A) = 欧共识概率 × 竞彩价 − 1：按市场共识概率评估某一向的期望收益率。",
		direction: "正 = 正期望（红）、负 = 负期望（绿），近零中性；|EV|≥5% 不当机会看，标琥珀偏差徽章。",
		example: "欧共识 45% × 竞彩价 2.30 − 1 = +3.5%，即每投 100 元按市场共识期望赚 3.5 元。",
		caution:
			"EV 是诊断量，不是机会信号：|EV|≥5% 标 ev_deviation，默认判为数据/口径偏差而非机会。今日页 EV 与回测的“模型 EV”不同源——今日页是市场共识视角的诊断量。",
	},
	{
		id: "eu-consensus",
		term: "欧共识 p",
		aliases: ["欧共识", "共识概率", "市场共识", "Shin 去水", "去晦"],
		definition: "多 book 三向价取均价后经 Shin 去水（去晦）得到的概率：市场对真实概率的估计，是模型与 EV 的基准。",
		direction: "基准量，无独立好坏方向：模型概率与 EV 都相对它计算。",
		example: "五家 book 主胜均价 2.50，表面隐含 40%，Shin 去水后主胜共识 p ≈ 38%（水位被剔除）。",
		caution: "欧共识由欧赔推得、与竞彩价无关；参与报价的 book 数不足时共识可信度下降（见 books 词条）。",
	},
	{
		id: "eligibility",
		term: "资格徽章",
		aliases: ["资格", "资格判定", "had_quote.status", "可投", "在售横盘", "拒绝", "证据未知"],
		definition:
			"竞彩 H/D/A 报价的证据链判定（had_quote.status）：可投 = 证据链完整且新鲜（调盘龄与两源时差均 ≤300s）；在售横盘 = 本机 ≤360s 内已确认在售、仅因竞彩超 5m 未调盘受现行 G2=strict_change_5m 封板门禁拦截；拒绝 = 已停售/已开赛/确认超龄（报价过期）/竞彩三向不全等；证据未知 = 证据不足。",
		direction:
			"蓝 = 可投（可进选注流程）、灰底 = 在售横盘（确认新鲜但横盘封板）、红 = 拒绝（附原因）、灰框 = 证据未知。",
		example: "调盘龄 120s、两源时差 60s → 可投；本机 45s 前刚确认在售但竞彩 40m 未变价 → 在售横盘；已停售 → 拒绝。",
		caution: "可投 ≠ 必成交：可投只说明证据完整且新鲜，不保证锁定价能成交。",
	},
	{
		id: "single",
		term: "单固",
		aliases: ["单关", "单固资格", "single_eligible"],
		definition: "竞彩官方单关固定奖金资格：有单固资格的场次可单关投注，否则只能作为串关腿。",
		direction: "有 = 可作单关；无 = 只能串关（如 2串1 的第二腿）。",
		example: "周六001 标单固 → 可直接 100 元单关主胜；周六002 非单固 → 须与另一场组成 2串1。",
		caution: "单关资格以提交时服务器校验为准，前端标记不替代判定。",
	},
	{
		id: "books",
		term: "books",
		aliases: ["book 数", "三向报价", "few_books", "样本少"],
		definition: "给出完整 H/D/A 三向报价的欧赔 book 数，反映市场共识的样本厚度。",
		direction:
			"越多越稳；<4 标 low_confidence（琥珀“共识低置信”警示），<3 同时命中 few_books（展示层合并为一个显示位，见共识低置信词条）。",
		example: "8 家 book 给全三向 → books = 8；只有 2 家 → books = 2，标 low_confidence（同时命中 few_books 区间）。",
		caution:
			"books <4：样本薄，欧共识 p 与 EV 的可信度随之下降（few_books 语义被低置信覆盖，两标并打时只显示低置信文案）。",
	},
	{
		id: "low-confidence",
		term: "共识低置信",
		aliases: ["低置信", "low_confidence", "共识分母护栏", "样本薄"],
		definition:
			"共识分母护栏：完整三向 book 数 <4 时，共识概率可信度不足，打低置信标记（琥珀警示）；阈值 4 为工程初值（常量在后端 odds_math.py），不改共识概率本身（Shin/均价口径不变）。",
		direction:
			"标记出现 = 该场共识 p 与共识 EV 只作弱参考——分母越薄，去水共识越接近单 book 报价；亚洲联赛（日职/韩K/中超/澳超）覆盖缩水时常见。",
		example: "某亚洲联赛场次只有 3 家 book 报全三向 → books = 3 < 4，标共识低置信；books = 4 及以上不打标。",
		caution:
			"低置信是展示层提示，不改变共识数值；books <3 的场次同时命中 few_books，展示层合并为一个显示位只显示低置信文案（4>3 覆盖其区间）。",
	},
	{
		id: "price-band",
		term: "价段 2.0–2.6",
		aliases: ["价段", "price_band_2_0_2_6", "错价桶", "聚合优势段"],
		definition:
			"用户裁决的观察价段（2026-11-01）：JC 主胜价或客胜价落在 2.0–2.6 段的场次做只读标注。出处注记：十年回测发现的是特征桶族聚合效应（|t| 2.0–2.6 桶，1–2pp 量级，signal-attribution），本价段尚未有直接回测——标注是攒前向读数的观察面。",
		direction: "未经前向验证，非投注信号——不参与任何资格判定、EV 计算或候选生成。",
		example: "主胜 2.35 / 客胜 3.10 → 标价段；主胜 1.80 / 客胜 3.10 → 不标（平局价不计入口径）。",
		caution:
			"只读展示面（2026-11-01 用户裁决）：出处是特征桶族效应的引申观察段而非价段直接回测；前向读数攒够后再裁是否升级，升级前不得当信号用。",
	},
	{
		id: "misprice-buckets",
		term: "错价桶（特征桶复盘/临场投影）",
		aliases: ["错价桶", "misprice-buckets", "特征桶", "ah_phase_pre", "late_move", "ou_line_drift"],
		definition:
			"十年回测（signal-attribution，n≈33883）发现 7 个显著特征桶面（|t|≥2 且桶内 n≥100），终态 4 面上线（裁决③）：临场 1 小时主胜概率上行、24 小时主胜概率上行/下行、大小球线开→终上行。已开球行按 gold 收盘特征复盘打标（4 面全量）；未开球行按 as-of 现价临场投影打标（仅临场位移族）。",
		direction:
			"十年聚合发现（桶级 1–2pp 量级市场偏差），未经前向验证，非投注信号——不参与任何资格判定、EV 计算或候选生成。临场投影从锚窗（开球前 1h/24h）过后才开始判该档：锚未到=判据未齐不标。",
		example:
			"临场 1 小时主胜 devig 概率较 1 小时前锚上行 → 标「临场1h主热」；大小球中位线开→终上行 0.25 球 → 已完赛场标「大小线升」（复盘专属）。一场可命中 0-2 面临场或 0-3 面复盘（24h 上/下行互斥）。",
		caution:
			"只读展示面：效应量为十年混合口径（含 psc_proxy 时代），不可当 live 预期搬用。未开球行的标注是投影态——现价随临场推进可再动，亮标可增可减，收盘后以复盘面为准。「大小线升」是复盘专属的日频口径（输入每日 08:40 重建保鲜），不做临场投影；亚盘书数族三面因采集密度量纲漂移永不上线（十年结论留在回测报告）。桶判据单一出处=signal_attribution。",
	},
	{
		id: "paper-vs-live",
		term: "纸面 vs 真金",
		aliases: ["paper", "live", "纸面", "真金", "模拟盘"],
		definition: "paper（纸面，0 真钱）与 live（真金）两套账本分开统计；Bankroll 资金池只受 live 影响。",
		direction: "两套账分别看、不混算：真金动资金池，纸面只做验证记录。",
		example: "纸面单关 +550 元不改变真金余额；真金下注 ¥10 立即从资金池扣减 ¥10。",
		caution: "纸面与真金分别统计、不混算——总览、历史、验证各页都按模式分列。",
	},
	{
		id: "pnl-roi",
		term: "盈亏与 ROI",
		aliases: ["ROI", "盈亏", "收益率", "等权", "roi_stake_weighted"],
		definition:
			"盈亏 = 已结算注的兑付 − 注金；ROI 两口径分列不混称：roi（等权）= 每注收益率平均；roi_stake_weighted = 总盈利/总投入。",
		direction: "≥0 = 长期为正才可持续；展示层红 = 正、绿 = 负（正负号为准）；未结注不计入。",
		example:
			"注 A 投 100 赚 50（+50%），注 B 投 300 亏 30（−10%）：等权 ROI = (+50% − 10%)/2 = +20%；注金加权 = (+50 − 30)/400 = +5%。",
		caution: "等权与注金加权两口径分列、不混称；当前回测为负期望（回测 skill≈−3.75%，见 skill 词条），不可作实盘依据。",
	},
	{
		id: "forward-inclusion",
		term: "前瞻纳入",
		aliases: ["前瞻", "前瞻排除", "前瞻覆盖", "forward", "post_kickoff_only", "no_forecast", "no_market_baseline"],
		definition:
			"前瞻验证只纳入开球前（issued_at < 开球）发出的最新 Forecast，对照同期欧共识基准；覆盖四态：scored / no_forecast / post_kickoff_only / no_market_baseline。",
		direction: "纳入 = 开球前发出（无泄漏）；开球后才发出的预测一律排除。",
		example: "预测 19:00 发出、20:00 开球 → 纳入计分（scored）；20:30 才发 → 排除（post_kickoff_only）。",
		caution: "开球后补发的预测不纳入（防时间泄漏）；组内 <30 场标样本不足；验证三条件只认前瞻，回测不作为门槛。",
	},
	{
		id: "clv",
		term: "CLV",
		aliases: ["clv_prob", "beat", "beat_rate", "收盘", "买在好价", "closing line"],
		definition:
			"clv_prob = 收盘基准概率 − 1/锁定赔率：收盘基准相对锁定价的剩余价值，>0 即 beat；beat_rate = 票级 CLV>0 的占比。收盘基准采用三级分层取锚（见 CLV 基准分层词条）。",
		direction: "正 = 买在好价（收盘优于锁定）、负 = 买贵了；beat_rate 门槛 ≥60%。",
		example: "锁定赔率 2.00（隐含 50%），收盘概率 51% → CLV = +1%，beat；持续 +0.5%~3% 已是强表现（Pinnacle 经验）。",
		caution:
			"票级联合口径用于串关，两腿独立已声明；200 注门槛的唯一分母是 unique_bets（按模式+选项+锁定价+时点去重），腿数不凑。",
	},
	{
		id: "clv-basis",
		term: "CLV 基准分层",
		aliases: ["基准分层", "close_basis", "主锚", "辅锚", "Pinnacle 主锚", "Betfair 辅锚", "legacy", "mixed"],
		definition:
			"收盘基准三级取锚：Pinnacle 主锚（sharp 书，closing 行业无偏，单独 Shin）→ Betfair 交易所辅锚（back 价按佣金调整有效赔率后归一化，佣金率默认 2%、区间 2–5% 参数化）→ 多 book 共识 Shin fallback（分层前唯一口径）；基准来源随 CLV 记录标注（close_basis）。",
		direction:
			"锚级越靠前基准越可信：主锚 > 辅锚 > 共识；高 margin 书（1xBet 类）只进共识、永不作基准。不同基准的 CLV 分布不混为一谈。",
		example:
			"某场收盘有 Pinnacle 2.10/3.40/3.60 → close_basis=pinnacle（单书 Shin）；无 Pinnacle 有 Betfair → betfair_ex（back 价扣佣金）；两者皆无 → consensus（多书均价 Shin）。",
		caution:
			"分层只对新对账行生效：历史行标 legacy（分层前共识口径）不重算，新旧口径在报表分列、并行呈现一个窗口期（建议至下一整轮销售周结束，待人追认）；串关两腿基准不同计 mixed，腿级见逐腿标注。",
	},
	{
		id: "skill",
		term: "skill 与前瞻 skill",
		aliases: ["skill", "前瞻 skill", "RPS", "walk-forward", "模型能力"],
		definition:
			"skill = 1 − L_model/L_market（主指标 RPS 损失比）：模型相对市场的损失差。回测 skill（walk-forward）与前瞻 skill（开球前 Forecast × 同期欧共识基准）分开看。",
		direction: "≥0 是系统唯一通过线；负 = 模型不如市场。",
		example: "模型 RPS 0.98、市场 RPS 1.00 → skill = 1 − 0.98/1.00 = +0.02。",
		caution: "三条件只认前瞻 skill（无泄漏、回测可过拟合）；当前回测 skill≈−3.75%，不可作实盘依据。",
	},
	{
		id: "model-prob",
		term: "模型概率与模型 EV",
		aliases: ["模型概率", "模型 EV", "DC 模型", "Forecast", "model EV"],
		definition:
			"模型概率 = DC（Dixon-Coles）模型对该场主/平/客的预测概率（赛前最新一条 Forecast）；模型 EV = 模型概率 × 竞彩价 − 1：按自家模型评估某一向的期望收益率。",
		direction: "模型概率与去水共识对照，偏离即研究线索；模型 EV 红 = 正、绿 = 负（红涨绿跌），近零中性。",
		example: "模型主胜 55% × 竞彩价 2.00 − 1 = +10%；共识主胜只有 50% → 模型比市场更看好主胜 5 个百分点。",
		caution:
			"模型 EV 与共识 EV（今日/场次页）不同源：前者信自家模型，后者信市场共识；模型当前前瞻 skill 尚未过线（见 skill 词条），模型 EV 只作研究对照，不作机会信号。仅五大联赛在售场次有模型覆盖。",
	},
	{
		id: "book-deviation",
		term: "书价偏差",
		aliases: ["偏差", "逐书偏差", "公司分歧", "book deviation", "高亮"],
		definition:
			"单 book 的归一化隐含概率与去水共识概率之差；研究页对 |偏差| ≥5 个百分点的报价琥珀标注并给方向（↑ 偏高 / ↓ 偏低）。",
		direction: "偏高 = 该 book 比共识更看好该向；偏低 = 更不看好；多家同向偏离 = 公司间真实分歧。",
		example: "共识主胜 50%，某 book 主胜价 1.80（隐含 55.6%）→ 偏高 +5.6 个百分点，标琥珀 ↑。",
		caution:
			"个别 book 定价含限额/风控策略与延迟，偏差≠错价；books<3 时共识本身不可靠（见 books 词条），偏差判读随之失效。",
	},
	{
		id: "score-matrix",
		term: "比分矩阵推导",
		aliases: ["矩阵推导", "比分矩阵", "10×10", "ScoreMatrix", "进球类概率", "ttg 概率", "crs 概率"],
		definition:
			"进球类玩法（总进球 ttg/比分 crs）的概率不是独立建模，而是从 canonical 10×10 比分概率矩阵（Dixon-Coles）推导的边际视图：ttg = 矩阵反对角求和（8 档，7+ 归并尾部），crs = 28 精确格 + 胜/平/负其他三档。",
		direction:
			"同一场比赛的 ttg 与 crs 出自同一矩阵，隐含概率必然一致——这是矩阵被定为 canonical 的理由；单市场独立建模会破坏一致性，不允许。",
		example: "模型 λ 主 1.4/客 1.3 → 矩阵 → P(总进球 2)≈24.5% = Σ矩阵反对角(h+a=2)；P(比分 1:1)=矩阵(1,1) 格。",
		caution:
			"矩阵来自 DC 模型 Forecast（仅五大联赛在售场次覆盖，无 Forecast 概率空缺不伪造）；由矩阵推得的 EV 是模型×竞彩价口径（见 model-prob 词条），模型前瞻 skill 未过线前是研究对照的诊断量，不是机会信号。",
	},
	{
		id: "kelly",
		term: "Kelly 与 ¼ fractional Kelly",
		aliases: ["Kelly", "凯利", "fractional Kelly", "f*", "满 Kelly"],
		definition:
			"Kelly（对数效用）把 edge 转化为注额比例的最优解：f* = EV/(odds−1)（按 decimal 赔率与单位 EV）。实务取分数（goalx 定 1/4）以对称化模型概率的估计误差——超注惩罚是二次的、少注损失是线性的。",
		direction:
			"满 Kelly 是理论上限而非建议值：概率估计有误差时满注会放大回撤，故按 ¼ 起步；随前瞻证据累积再评估放宽到 1/2。EV≤0 时 Kelly 为负，一律建议 ¥0。",
		example:
			"EV +10%、赔率 2.00 → f* = 0.10/1.00 = 10%，取 1/4 = 2.5%：bankroll ¥10,000 建议单注 ¥250（2.5% 在 1–5% 硬区间内，不截断）。",
		caution:
			"Kelly 的最优性以真实概率已知为前提，goalx 的概率是模型估计——这是取 ¼ 分数的理由；倍投/斐波那契等 progression 系不改 EV 只重排破产路径，且污染 CLV/skill 统计，已全部否决（research/staking-plans.md）。",
	},
	{
		id: "stake-advice",
		term: "建议仓位",
		aliases: ["建议注额", "stake-advice", "仓位建议", "flat", "单注 1–5%"],
		definition:
			"系统给出的只读注额建议（不自动改单）：纸面期一律 flat（红线）——bankroll×2% 截断到 1–5% 区间、下限竞彩最低 ¥2；真金期 = ¼ fractional Kelly 再过单注 5% 硬上限，比例建议不足 1% 时按竞彩最低注 ¥2 参与或跳过（人裁决）；EV≤0 一律 ¥0。",
		direction:
			"采纳与否由操作者确认：建议注额只回答“这一注投多少”，档位与截断理由随建议展示（flat/¼Kelly/已按上限截断/EV≤0）。",
		example:
			"bankroll ¥5,004：纸面 flat → 2% = ¥100.08；真金 EV+30% @1.50 → ¼Kelly=15% 截断到 5% = ¥250.20；EV −2% → ¥0（无价值不投）。",
		caution:
			"只读建议，不自动写入注额——用户可偏离建议落注（偏离记录供事后分析）；串关注额=单关口径（传联合赔率/联合 EV，整注一个 Kelly 不分腿）；纸面期的 flat 红线保证 skill/CLV 验证指标无偏，任何比例策略在前瞻 skill 过线前不启用。",
	},
	{
		id: "bet-ev-snapshot",
		term: "注级 EV 快照",
		aliases: ["EV 快照", "注级 EV", "平均 EV", "snap_ev_consensus", "snap_ev_model", "双口径 EV"],
		definition:
			"建注时随注落库的锁定时刻 EV（双口径并存）：共识口径 = 锁定时欧共识 Shin 概率 × 竞彩价 − 1；模型口径 = 锁定时已发出的最新赛前 Forecast（DC）概率 × 竞彩价 − 1；串关按联合概率连乘（两腿独立已声明）与联合锁定赔率。",
		direction:
			"正 = 正期望（红）、负 = 负期望（绿）；历史页平均 EV 共识口径优先、两口径不混算，样本数（有快照注/筛选注数）随指标注明。",
		example:
			"锁定时共识主胜 45%、竞彩价 2.30 → 注级共识 EV = +3.5%；模型主胜 50% → 模型 EV = +15%（双存，复盘两用）；两注平均共识 EV = (+3.5% + 1.5%)/2 = +2.5%。",
		caution:
			"快照是锁定时点的诊断量，不是事后结果；共识/模型两口径分开读、不混算（共识口径优先展示）；口径不可得存 null、存量注无快照（历史页显示“—”）、非 had 腿在 v1 可映射口径之外（与 CLV 同界），均值分母只含有快照的注。",
	},
	{
		id: "pool-ev",
		term: "彩池 EV",
		aliases: ["parimutuel EV", "估计派彩赔率", "公众份额", "抽水折算", "彩池口径 EV"],
		definition:
			"彩池（parimutuel，14场/任9）下一向的期望收益率：EV = 概率 × 估计派彩赔率 − 1；估计派彩赔率 = 返奖率 65% ÷ 公众份额（抽水折算，返奖率为规则口径 64% 当期 + 1% 调节基金）。概率优先模型口径（映射场次有赛前 Forecast 时）、退化期次页三向欧指去水；份额为第三方人气分布（公众分布代理，非官方池份额）。",
		direction:
			"正 = 该向相对公众分布被低估（份额低于真实概率应占），负 = 被高估；~35% 结构性抽水下常态轮次多数向为负，正 EV 集中在低份额冷门向。",
		example:
			"概率 32%、公众份额 18% → 估计派彩赔率 = 0.65/0.18 ≈ 3.61，EV ≈ +15.5%；同场热门向概率 45%、份额 50% → 赔率 1.30，EV ≈ −41.5%。",
		caution:
			"未建模 price impact（自己注额推动派彩——个人量级可忽略，Isaacs 1953）与分彩风险（中奖注数多时派彩被摊薄，“人人猜中的热门组合”派彩最低；保守做法用派彩分位数而非均值，v1 用均值口径）；份额是第三方人气代理而非官方池份额，抽样偏差会传导进 EV；常态轮次期望为负是诚实预期（研究 03 §4.3）。",
	},
	{
		id: "pool-cold-value",
		term: "搏冷价值",
		aliases: ["整票增益冷门", "值得搏冷", "冷选项", "cold value"],
		definition:
			"一场中冷门向是否值得搏的判定（与后端 cold_candidates 一致）：冷选项 = 公众份额 <25% 且 p/s（概率÷份额）压过基础向（该场最高概率向）——即对基础票做该单处替换后整票 EV 增益为正；搏冷标记 = 该场冷选项中 p/s 最高（= 整票增益最大）者。单腿弱负 EV 也可凭整票连乘转正入选，判定由既有概率/份额导出，不另训模型。",
		direction:
			"有搏冷标记 = 该场存在整票增益冷门（p/s 压过基础向，单腿 EV 不必为正）；无标记 = 冷选项份额均 ≥25% 或 p/s 未压过基础向，跟大众是更优解。标记处悬浮可见判定理由（概率 vs 份额 vs p/s 对比）。",
		example:
			"客胜概率 34%、公众份额 18% → p/s ≈ 1.89 > 基础向主胜 0.48/0.34 ≈ 1.41 → 搏冷标记落客胜（该处替换整票 EV 增益为正）；具体增益大小随整票各场连乘变化。",
		caution:
			"搏冷单场命中率天然低（标记只保证整票期望增益为正，不保证单腿 EV 为正），价值在长期期望而非单期命中；EV 均值口径未建模分彩摊薄（冷门组合中奖注少、摊薄风险低，是其结构优势）；阈值 25% 与「压过基础向」是口径初值，实证偏差可调。",
	},
	{
		id: "ev-lower",
		term: "EV_lower（保守期望下界）",
		aliases: ["EV_lower", "ev_lower", "保守下界", "概率置信下界", "尾部防噪"],
		definition:
			"EV_lower = p_lower × 赔率 − 1，其中 p_lower 为扣除定价核或矩阵参数不确定度 σ_p（按赛事流动性分层缩放）后的保守概率下界。全站准入门禁与双层语义色防火墙唯一认可的正期望判据。",
		direction:
			">0 = 扣不确定度后仍具正边际（结合资格有效与非逆向陷阱方可点亮盈利红）；≤0 = 优势不足以覆盖估计误差，自动组合与盈利高亮一律拦截。",
		example:
			"比分 4:2 @80.00 点概率 1.5%（点估计 EV +20%），但长尾不确定度下 p_lower = 0.8% → EV_lower = −36%，自动排除出推荐。",
		caution:
			"点估计 EV>0 而 EV_lower≤0 属于典型长尾或薄锚假阳性，严禁作为建注或加仓依据；非核心赛事无尖锐锚时强制降为仅观察。",
	},
	{
		id: "adverse-protection",
		term: "逆向保护拒单",
		aliases: ["adverse_selection_trap", "逆向选择陷阱", "陈盘陷阱", "毒盘拦截"],
		definition:
			"当竞彩固定赔率长时间未动（≥15 分钟），而尖锐锚（Pinnacle/Crown）已向不利于该选项的方向大幅移动（漂移 ≤ −3pp）时触发的逆向选择保护标记。",
		direction: "未触发 = 正常评估；已触发 = 琥珀警示并关闭盈利红，防范买到竞彩尚未停售但真实胜率已恶化的假便宜盘。",
		example: "竞彩主胜 2.10 停滞 25 分钟，期间平博去水主胜概率从 49% 跌至 44%（−5pp）→ 触发逆向保护拦截。",
		caution:
			"并非所有竞彩滞后都是机会：同向滞后（尖锐锚更看好而竞彩未降赔）是陈盘窗口，反向恶化则是逆向陷阱，须严格区分方向。",
	},
	{
		id: "hhad-cross-line",
		term: "HHAD 跨线",
		aliases: ["让球胜平负", "HHAD", "跨线套利", "整数让球线"],
		definition:
			"竞彩让球胜平负（HHAD，±1/±2 整数球线）相对亚洲主流四分之一球盘（如 −0.75、−1.25）产生的结构性跨线定价差，由定价核联合比分矩阵与 Skellam 净胜球分布统一定价。",
		direction: "当竞彩整数线某向的 EV_lower > 0 且摩擦低于单关/串关阈值时为优选跨线腿；≤0 则无跨线优势。",
		example:
			"主流亚盘 −0.75 低水，竞彩开 −1 让球平 @3.35，若 Skellam P(净胜 1 球) 保守下界达 31% → 让球平 EV_lower = +3.9%。",
		caution: "竞彩 HHAD 的“让球平”等价于主队净胜恰等于让球数的精确差值（非亚盘走水退本），切勿混淆走水与赢盘语义。",
	},
	{
		id: "tax-cliff",
		term: "计税组与税阶死区",
		aliases: ["计税组", "税阶悬崖", "dead_zone", "万元免税线", "偶然所得税"],
		definition:
			"按 2024 年第 12 号公告，同一自然人在同一游戏同一期次（竞彩按票内最晚比赛编号业务日归组，传统足彩按玩法+期号归组）合并兑付超 ¥10,000 时按全额 20% 征收偶然所得税，导致合并毛奖 (¥10,000, ¥12,500] 税后到手反而低于 ¥10,000 的区间称为税阶死区。",
		direction:
			"tax_free（≤¥10,000）最优免税；dead_zone（¥10,000–¥12,500）硬性阻断提交；above_cliff（>¥12,500）仅在扣 20% 全额税后 EV_lower 仍为正且人工勾选确认时放行。",
		example:
			"同日计税组已有在途真金潜在毛奖 ¥8,000，新票毛奖 ¥2,600 → 合并 ¥10,600 落入死区，税后仅 ¥8,480，选注坞默认拦截并提供一键压回安全帽。",
		caution: "真金实盘必须合并同计税组全部在途未结兼容票敞口后再判税区；纸面模拟盘独立核算不混占真金免税额度。",
	},
	{
		id: "walk-away-floor",
		term: "Walk-Away 赔率红线",
		aliases: ["walk_away_odds_floor", "最低成交赔率", "弃单红线", "店面跌赔红线"],
		definition:
			"线下体彩店出票前允许接受的最低打印赔率（串关为最低联合乘积赔率）：低于该红线时税后保守期望值跌破零，应立即放弃出票。",
		direction: "实票打印赔率 ≥ 红线 = 可确认出票；< 红线 = 边际已被调盘吃光，果断弃单并记入弃单回执。",
		example: "保守胜率 52% 在免税区对应红线 @1.93；若到店打印时竞彩已降至 @1.86 < @1.93，照单打票卡标红提示弃单。",
		caution:
			"若注单跨过万元税阶进入征税区，红线会自动计入 20% 税负上调（1 / (0.8 × p_lower)），绝不可按税前平水赔率硬打。",
	},
	{
		id: "baker-mchale-kelly",
		term: "Baker-McHale 并发凯利",
		aliases: ["并发组合凯利", "Baker-McHale", "不确定性收缩凯利", "组合仓位"],
		definition:
			"结合 Baker-McHale (2013) 概率估计方差收缩系数 1/(1 + σ_p²/(p(1−p))) 与跨票相关性组、同计税组阶梯税负的联合对数效用优化器，按 ¥2 偶数元输出单关或 2串1 整票建议注额。",
		direction: "σ_p 越大收缩越强（自动压低低置信场次仓位）；串关按整票联合赔率与联合保守概率一体求解，绝不拆成伪单关。",
		example:
			"2串1 联合赔率 3.60、联合保守概率 30.7%、资金池 ¥10,000 → 经 ¼ 分数与收缩后给出离散偶数元建议注额并可一键填入。",
		caution: "资金池余额为 ¥0 或读取失败时诚实不给注额；多票同场同向 100% 合并扣单场敞口上限，防止相关性叠加爆仓。",
	},
	{
		id: "skellam",
		term: "Skellam 净胜球分布",
		aliases: ["Skellam", "净胜球分布", "进球差分布", "让球平探针"],
		definition:
			"由定价核比分矩阵沿主客净胜球差 Δ = 主进球 − 客进球（归并至 [−4, +4]）求和得到的离散净胜球概率分布，直接对应 HHAD 整数让球胜/平/负的真实概率。",
		direction: "当 HHAD 让球线为 −1 时，Δ = +1 柱即精确对应“让球平”概率，Δ ≥ +2 对应“让球胜”。",
		example: "矩阵推得 P(Δ = +1) = 24.0%，若竞彩 HHAD(−1) 让球平挂 @3.80，可直接对照公允赔率 4.17 判断是否有价。",
		caution:
			"Dixon-Coles 低比分修正项 ρ 会改变 0:0、1:0、0:1、1:1 权重，故本系统直接从完整比分矩阵聚合净胜球而非纯独立泊松公式。",
	},
	{
		id: "sale-stop",
		term: "SaleStop 停售锚",
		aliases: ["SaleStop", "停售倒计时", "营业窗", "22:00 截停"],
		definition:
			"竞彩赛前可交易决策的硬性截止时刻：北京时间日常营业窗为 11:30–22:00，单场构造停售锚 = min(开球 − 临场提前量, 销售日 22:00)，凌晨跨日场归属前夜 22:00 截停。",
		direction:
			"00:00–11:29 显示休市中；11:30–21:59 倒计时至当日最早在售场次停售锚与 22:00 之较早者（≤30m 琥珀预警）；≥22:00 停售中。",
		example:
			"周六 21:45 若当日最早未停售场次在 21:50 截停，顶栏显示停售倒计时 00:05；一切赛前评估与回测严禁读取 SaleStop 之后的赔率。",
		caution:
			"严禁把开球时刻当作可下注截止时刻：过 SaleStop 后的临场赔率变动只可用于赛后 CLV 对账，不可计入赛前策略收益。",
	},
	{
		id: "dutching",
		term: "荷兰赌配比（Dutching）",
		aliases: ["荷兰赌", "Dutching", "等收益覆盖", "同场多选配比"],
		definition:
			"在同一场比赛同一互斥玩法（如总进球 TTG 或比分 CRS）内同时覆盖 k ≥ 2 个选项，按各选项赔率倒数比例分配 ¥2 偶数元注额，使命中任一所选选项时的净回报尽可能均衡。",
		direction:
			"综合有效隐含概率 Σ(1/o_i) < 1 且合并 EV_lower > 0 时具备正向覆盖价值；预算不足以每项至少分配 ¥2 时禁止导入。",
		example:
			"同场 TTG 选 2球 @3.40 与 3球 @3.80、总预算 ¥100 → 离散偶数元分配 ¥52 与 ¥48，命中任一项毛回报分别为 ¥176.80 与 ¥182.40。",
		caution: "仅适用于同场互斥选项（至多命中一项）；跨场或跨非互斥玩法组合不满足互斥前提，严禁套用荷兰赌公式。",
	},
	{
		id: "pool-banker",
		term: "传统足彩复式与胆拖",
		aliases: ["复式", "胆拖", "胆码", "拖码", "ttt14", "pick9"],
		definition:
			"传统足彩选号方式：单场选 2–3 个结果（如 31、310）为复式；任选 9 场（pick9）可指定 1–8 场必入组合的“胆码”，其余已选场次作为“拖码”任取补足 9 场。",
		direction:
			"胆码越准、复式覆盖越聚焦在搏冷分歧场次，资金效率越高；组合数随多选场次指数增长，须受预算与服务端组合上限约束。",
		example:
			"任9 设 7 场单选胆码 + 4 场拖码（其中 1 场双选 31、3 场单选）→ 合法组合数 = C(3,2)×1 + C(3,1)×2 = 9 注（¥18）。",
		caution:
			"14场胜负彩（ttt14）与任选9场（pick9）玩法码严格分离，采用生成器方案时自动对齐原玩法码；传统足彩仅限纸面研究构票。",
	},
];

/** 词条 id 联合类型：页内 tooltip 接入处（GlossaryTerm）的合法取值域。 */
export type GlossaryId = (typeof GLOSSARY)[number]["id"];

const GLOSSARY_BY_ID = new Map(GLOSSARY.map((entry) => [entry.id, entry]));

/** 按 id 取词条（未知 id 返回 undefined，GlossaryTerm 据此快速失败）。 */
export function glossaryEntry(id: string): GlossaryEntry | undefined {
	return GLOSSARY_BY_ID.get(id);
}

/** 词典页检索（票 08 定稿：按 term / aliases / definition 过滤，大小写不敏感，空查询返回全部）。 */
export function filterGlossary(query: string): GlossaryEntry[] {
	const normalized = query.trim().toLowerCase();
	if (normalized === "") {
		return GLOSSARY;
	}
	return GLOSSARY.filter(
		(entry) =>
			entry.term.toLowerCase().includes(normalized) ||
			entry.aliases.some((alias) => alias.toLowerCase().includes(normalized)) ||
			entry.definition.toLowerCase().includes(normalized),
	);
}
