import type { MatchTacticalAnnotation, PoolMatch, PoolSelection } from "../api/types";
import { SELECTION_LABELS, SELECTIONS, shortTime, TABULAR_NUMS } from "../lib/ui";

export const COLD_SHARE_MAX = 0.25;
export const POOL_RETURN_RATE = 0.65;
export const MAX_PICK9_BANKERS = 8;

export type PoolGame = "ttt14" | "pick9";
export type PoolSelectionCode = "h" | "d" | "a";

/** 池页三向短标（官方口径：胜/平/负）。 */
export const POOL_LABELS: Record<string, string> = { h: "胜", d: "平", a: "负" };
const POOL_CODE_DIGITS: Record<PoolSelectionCode, string> = { h: "3", d: "1", a: "0" };

/** 已选场条目（支持单选 / 复式双选 / 全包 310）：页面 picks 状态与槽位/生成器区的共享形状。 */
export type PoolPickEntry = { match: PoolMatch; codes: PoolSelectionCode[]; isBanker: boolean };

/** 一场推荐向（概率最高）；无概率场返回 null。 */
export function bestSelection(match: PoolMatch): PoolSelectionCode | null {
	let best: PoolSelectionCode | null = null;
	let bestProb = -1;
	for (const sel of match.selections) {
		if (sel.prob === null || sel.prob === undefined) {
			continue;
		}
		if ((sel.code === "h" || sel.code === "d" || sel.code === "a") && (best === null || sel.prob > bestProb)) {
			best = sel.code;
			bestProb = sel.prob;
		}
	}
	return best;
}

export function selectionOf(match: PoolMatch, code: string): PoolSelection | undefined {
	return match.selections.find((sel) => sel.code === code);
}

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
	game = "pick9",
	matches,
	picks,
	bankers = [],
	emptySlots,
	annotationsBySeq,
	onPick,
	onToggleBanker,
}: {
	game?: PoolGame;
	matches: PoolMatch[];
	picks: Record<number, PoolSelectionCode[]>;
	bankers?: readonly number[];
	emptySlots: number;
	annotationsBySeq?: ReadonlyMap<number, MatchTacticalAnnotation> | undefined;
	onPick: (match: PoolMatch, selection: PoolSelectionCode) => void;
	onToggleBanker?: (matchSeq: number) => void;
}) {
	const bankerSet = new Set(bankers);
	return (
		<section aria-label="14 场列表" data-testid="pool-slots" className="mb-8 space-y-2">
			{matches.map((match) => {
				const recommended = bestSelection(match);
				const cold = coldWorthySelection(match);
				const selectedCodes = picks[match.match_seq] ?? [];
				const isBanker = bankerSet.has(match.match_seq);
				const bankerCapReached = !isBanker && bankerSet.size >= MAX_PICK9_BANKERS;
				const bankerDisabled = selectedCodes.length === 0 || bankerCapReached;
				const duplexCode = selectedCodes.length > 1 ? selectedCodes.map((c) => POOL_CODE_DIGITS[c]).join("") : null;
				const annotation = annotationsBySeq?.get(match.match_seq);

				return (
					<article
						key={match.match_seq}
						data-testid={`pool-slot-${match.match_seq}`}
						className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-lg border border-border bg-card p-3 text-sm"
					>
						<span className="min-w-32 text-xs text-muted-foreground">
							{String(match.match_seq).padStart(2, "0")} · {match.league}
							{duplexCode ? (
								<span className="ml-1.5 rounded bg-muted px-1 py-0.5 font-mono text-[10px] text-foreground">
									复式 {duplexCode}
								</span>
							) : null}
							{annotation?.verdict === "anti_draw_split_30" ? (
								<span
									data-testid={`pool-badge-split30-${match.match_seq}`}
									title={annotation.reason}
									className="ml-1.5 rounded border border-info/40 bg-info/10 px-1 py-0.5 text-[10px] font-medium text-info"
								>
									排平 30
								</span>
							) : null}
							{annotation?.verdict === "anti_draw_shield" ? (
								<span
									data-testid={`pool-badge-shield-${match.match_seq}`}
									title={annotation.reason}
									className="ml-1.5 rounded border border-border bg-muted px-1 py-0.5 text-[10px] text-foreground"
								>
									防平护盾
								</span>
							) : null}
							{annotation?.is_ghost_favorite ? (
								<span
									data-testid={`pool-badge-ghost-${match.match_seq}`}
									title={annotation.reason}
									className="ml-1.5 rounded border border-destructive/40 bg-destructive/10 px-1 py-0.5 text-[10px] font-medium text-destructive"
								>
									虚热鬼场
								</span>
							) : null}
							<br />
							{match.home_team} vs {match.away_team}
							<br />
							{shortTime(match.kickoff_utc)}
						</span>
						<span className="flex flex-wrap items-center gap-1" data-testid={`pool-pick-${match.match_seq}`}>
							{SELECTIONS.map((sel) => {
								const data = selectionOf(match, sel);
								const prob = data?.prob ?? null;
								const share = data?.share ?? null;
								const odds = data?.implied_odds ?? null;
								const ev = data?.ev ?? null;
								const selected = selectedCodes.includes(sel);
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
												className={`ml-1 ${data?.share_source === "diagnostic_proxy_share" ? "text-warning" : "opacity-70"}`}
												title={
													data?.share_source === "diagnostic_proxy_share"
														? "诊断代理份额（diagnostic_proxy_share）：JC 赔率去水隐含代理，非实测公众注数"
														: "公众份额（实测人气分布）"
												}
											>
												份{(share * 100).toFixed(0)}%
												{data?.share_source === "diagnostic_proxy_share" ? "·诊断代理" : ""}
											</span>
										) : null}
										{odds !== null ? (
											<span className="ml-1 opacity-60" title="估计派彩赔率 = 返奖率 65% ÷ 份额">
												@{odds.toFixed(2)}
											</span>
										) : null}
										{ev !== null ? (
											<span
												className={`ml-1 ${ev > 0 ? "font-medium text-info" : "opacity-60"}`}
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
							{game === "pick9" && onToggleBanker ? (
								<button
									type="button"
									data-testid={`pool-banker-${match.match_seq}`}
									aria-pressed={isBanker}
									disabled={bankerDisabled}
									title={
										selectedCodes.length === 0
											? "先选该场选项再设胆"
											: bankerCapReached
												? `任选9场最多可设 ${MAX_PICK9_BANKERS} 胆`
												: "设为必选胆码"
									}
									onClick={() => onToggleBanker(match.match_seq)}
									className={`ml-1 rounded-md border px-2 py-1 text-xs font-medium transition-colors disabled:opacity-35 ${
										isBanker
											? "border-warning bg-warning/20 text-foreground"
											: "border-border text-muted-foreground hover:bg-muted hover:text-foreground"
									}`}
								>
									胆
								</button>
							) : null}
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
