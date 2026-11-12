import type { PoolMatch, PoolSelection } from "../api/goalx";
import { SELECTION_LABELS, SELECTIONS, shortTime, TABULAR_NUMS } from "../lib/ui";

/**
 * 彩池页 14 场槽位列表（review-20260928 票 07 自 market-pool-page 拆出）：
 * 一场一行三向按钮（概率/份额/估计赔率/EV + 推荐/搏冷标记）+ 缺场空槽。
 * 判定助手（bestSelection/coldWorthySelection）与池页三向短标在此正典，
 * 页面预选与生成器区共用。
 */

/**
 * 冷门口径常量（票 12 单源镜像：后端 data/pool.py 的 COLD_SHARE_MAX /
 * POOL_RETURN_RATE——web 不能 import python，在此定义一次供组件与 mock 共用，
 * 改口径须与后端两侧同步）。
 */
export const COLD_SHARE_MAX = 0.25; // 冷门阈值：公众份额低于此值才算冷门
export const POOL_RETURN_RATE = 0.65; // 彩池返奖率（估计派彩赔率 = 返奖率 ÷ 份额）

/** 池页三向短标（官方口径：胜/平/负，非 had 页的主胜/客胜）。 */
export const POOL_LABELS: Record<string, string> = { h: "胜", d: "平", a: "负" };

/** 已选场条目（一场一选）：页面 picks 状态与槽位/生成器区的共享形状。 */
export type PoolPickEntry = { match: PoolMatch; code: string };

/** 一场推荐向（概率最高）；无概率场返回 null。 */
export function bestSelection(match: PoolMatch): string | null {
	let best: string | null = null;
	let bestProb = -1;
	for (const sel of match.selections) {
		if (sel.prob === null || sel.prob === undefined) {
			continue;
		}
		if (best === null || sel.prob > bestProb) {
			best = sel.code;
			bestProb = sel.prob;
		}
	}
	return best;
}

export function selectionOf(match: PoolMatch, code: string): PoolSelection | undefined {
	return match.selections.find((sel) => sel.code === code);
}

/**
 * 一场"值得搏冷"的选项（票 12 因子化口径，与后端 betting/pool_strategy.py
 * cold_candidates 的逐场判定一致——单源在后端，此处镜像）：冷选项 =
 * 份额 <25% 且 r = p/s 压过基础向（该场最高概率向）——r_s > r_基础 ⟺
 * 单处替换后整票 EV 增益为正（单腿弱负 EV 可凭连乘转正）。取 r 最高
 * （= 整票增益最大）者；基础向或冷选项缺概率/份额 → 增益不可证 → 无标记
 * （诚实降级）。无则 null。
 */
function coldWorthySelection(match: PoolMatch): { code: string; ratio: number; baseRatio: number } | null {
	const base = bestSelection(match);
	if (base === null) return null;
	const baseSel = selectionOf(match, base);
	const baseProb = baseSel?.prob ?? null;
	const baseShare = baseSel?.share ?? null;
	if (baseProb === null || baseShare === null || baseShare <= 0) return null;
	const baseRatio = baseProb / baseShare;
	let best: { code: string; ratio: number } | null = null;
	for (const sel of match.selections) {
		if (sel.code === base) continue;
		const share = sel.share ?? null;
		if (share === null || share <= 0 || share >= COLD_SHARE_MAX) continue;
		const prob = sel.prob ?? null;
		if (prob === null) continue;
		const ratio = prob / share;
		if (ratio <= baseRatio) continue;
		if (best === null || ratio > best.ratio) best = { code: sel.code, ratio };
	}
	return best ? { ...best, baseRatio } : null;
}

export function PoolSlotList({
	matches,
	picks,
	emptySlots,
	onPick,
}: {
	matches: PoolMatch[];
	picks: Record<number, string>;
	emptySlots: number;
	onPick: (match: PoolMatch, selection: string) => void;
}) {
	return (
		<section aria-label="14 场列表" data-testid="pool-slots" className="mb-8 space-y-2">
			{matches.map((match) => {
				const recommended = bestSelection(match);
				const cold = coldWorthySelection(match);
				return (
					<article
						key={match.match_seq}
						data-testid={`pool-slot-${match.match_seq}`}
						className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border bg-card p-3 text-sm"
					>
						<span className="min-w-32 text-xs text-muted-foreground">
							{String(match.match_seq).padStart(2, "0")} · {match.league}
							<br />
							{match.home_team} vs {match.away_team}
							<br />
							{/* 开赛时间：shortTime 显式 Asia/Shanghai（北京口径），不随浏览器时区漂移 */}
							{shortTime(match.kickoff_utc)}
						</span>
						<span className="flex flex-wrap gap-1" data-testid={`pool-pick-${match.match_seq}`}>
							{SELECTIONS.map((sel) => {
								const data = selectionOf(match, sel);
								const prob = data?.prob ?? null;
								const share = data?.share ?? null;
								const odds = data?.implied_odds ?? null;
								const ev = data?.ev ?? null;
								const selected = picks[match.match_seq] === sel;
								return (
									<button
										key={sel}
										type="button"
										data-testid={`pool-pick-${match.match_seq}-${sel}`}
										aria-pressed={selected}
										className={`rounded-md border px-2 py-1 text-xs ${TABULAR_NUMS} transition-colors ${
											selected ? "border-primary bg-primary text-primary-foreground" : "border-border hover:bg-muted"
										}`}
										onClick={() => onPick(match, sel)}
									>
										{SELECTION_LABELS[sel]}
										{prob !== null ? (
											<span className="ml-1 opacity-80" title={data?.prob_source === "model" ? "模型概率" : "欧指去水"}>
												{(prob * 100).toFixed(0)}%
											</span>
										) : (
											<span className="ml-1 opacity-60">待数据</span>
										)}
										{share !== null ? (
											<span
												className="ml-1 opacity-70"
												title={
													data?.share_source === "projected"
														? "公众份额=JC 赔率隐含投影（P0，非实测人气）"
														: "公众份额（实测人气分布）"
												}
											>
												份{(share * 100).toFixed(0)}%{data?.share_source === "projected" ? "投" : ""}
											</span>
										) : null}
										{odds !== null ? (
											<span className="ml-1 opacity-60" title="估计派彩赔率 = 返奖率 65% ÷ 份额">
												@{odds.toFixed(2)}
											</span>
										) : null}
										{ev !== null ? (
											<span
												className={`ml-1 ${ev > 0 ? "text-info font-medium" : "opacity-60"}`}
												title="彩池口径 EV = 概率 × 估计赔率 − 1（未建模分彩风险）"
											>
												EV{ev >= 0 ? "+" : ""}
												{(ev * 100).toFixed(0)}%
											</span>
										) : null}
										{recommended === sel ? <span className="ml-1 rounded bg-info/10 px-1 text-info">推荐</span> : null}
										{cold?.code === sel ? (
											<span
												className="ml-1 rounded bg-warning/10 px-1"
												title={`冷门替换整票增益为正：概率 ${((data?.prob ?? 0) * 100).toFixed(0)}% vs 份额 ${((data?.share ?? 0) * 100).toFixed(0)}%，p/s ${cold.ratio.toFixed(2)} > 基础向（最高概率）${cold.baseRatio.toFixed(2)}——单处替换后整票 EV 增益为正（单腿弱负 EV 可凭连乘转正）`}
											>
												搏冷
											</span>
										) : null}
									</button>
								);
							})}
						</span>
					</article>
				);
			})}
			{Array.from({ length: emptySlots }, (_, index) => matches.length + index + 1).map((slotNo) => (
				<div
					key={`empty-${slotNo}`}
					data-testid={`pool-slot-empty-${slotNo}`}
					className="rounded-lg border border-dashed border-border p-3 text-xs text-muted-foreground"
				>
					第 {slotNo} 场：本期次页面暂缺该场对阵（源未发布或期次不完整）
				</div>
			))}
		</section>
	);
}
