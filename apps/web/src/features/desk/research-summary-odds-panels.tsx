import { Link } from "@tanstack/react-router";
import type { FixtureResearch, ThreeVenueRouting } from "../../api/types";
import { MultiMarketTimelineChart } from "../../components/charts/multi-market-timeline-chart";
import type { TimelineWindow } from "../../components/charts/multi-market-timeline-option";
import { CrossVenueHedgeCalculator } from "../../components/data/cross-venue-hedge-calculator";
import { PolymarketSynthesisPanel, SemanticOrderbookLadder } from "../../components/data/semantic-orderbook-ladder";
import { ThreeVenueRoutingCard } from "../../components/data/three-venue-routing-card";
import { GlossaryTerm } from "../../components/glossary-term";
import { euObservedAt, evText, localTime, oddsText, SELECTIONS } from "../../components/had-quote-ui";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import {
	type BookGroupTier,
	classifyBookGroup,
	computeBookDevig,
	computeOddsMovement,
	sortBooksByGroup,
} from "../../lib/book-devig";
import { pct, SELECTION_LABELS, TABULAR_NUMS } from "../../lib/ui";

const BOOK_GROUP_LABELS: Record<BookGroupTier, string> = {
	sharp: "尖锐锚",
	mainstream: "主流",
	other: "软书/其他",
};

function bookLabel(book: { book: string; name?: string | null }): string {
	const parts = book.book.split(":");
	return book.name || parts[parts.length - 1] || book.book;
}

function gapText(seconds: number): string {
	if (seconds < 90) return `${Math.round(seconds)}s`;
	if (seconds < 5400) return `${Math.round(seconds / 60)}分钟`;
	return `${(seconds / 86400).toFixed(1)}天`;
}

function clockMinutes(seconds: number | null | undefined): string {
	if (seconds === null || seconds === undefined) return "—";
	return `${Math.round(seconds / 60)}分钟前`;
}

export function ResearchSummaryPanel({
	data,
	venueRouting,
}: {
	data: FixtureResearch;
	venueRouting: ThreeVenueRouting | undefined;
}) {
	return (
		<div className="space-y-4" data-testid="research-panel-summary">
			<div className="grid gap-4 lg:grid-cols-2">
				<section
					aria-labelledby="research-consensus-heading"
					className="rounded-lg border border-border p-4"
					data-testid="research-consensus"
				>
					<h3 id="research-consensus-heading" className="mb-2 text-sm font-medium">
						<GlossaryTerm id="eu-consensus">统一公允锚与去水共识</GlossaryTerm>
					</h3>
					{data.fair_prob ? (
						<p className={`mb-1.5 text-sm font-medium text-foreground ${TABULAR_NUMS}`}>
							公平概率：
							{SELECTIONS.map((sel) => (
								<span key={sel} className="mr-3">
									{SELECTION_LABELS[sel]} {pct(data.fair_prob?.[sel], 1)}
								</span>
							))}
						</p>
					) : null}
					{data.consensus ? (
						<>
							<p className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
								共识：
								{SELECTIONS.map((sel) => (
									<span key={sel} className="mr-3">
										{SELECTION_LABELS[sel]} {pct(data.consensus?.probability[sel], 1)}
									</span>
								))}
							</p>
							<p className="mt-1 text-xs text-muted-foreground">
								<GlossaryTerm id="books">books</GlossaryTerm> {data.consensus.books} 家三向均价 → Shin 去水 · 锚等级{" "}
								{data.anchor_tier ?? "missing"}
								{data.consensus.low_confidence ? (
									<span
										className="ml-1.5 rounded bg-warning/10 px-1.5 py-0.5 text-foreground"
										data-testid="consensus-low-confidence"
									>
										<GlossaryTerm id="low-confidence" />
									</span>
								) : null}
							</p>
						</>
					) : (
						<p className="text-sm text-muted-foreground">共识不可得——三向报价不全或无欧赔。</p>
					)}
				</section>

				<section
					aria-labelledby="research-model-heading"
					className="rounded-lg border border-border bg-surface-1 p-4"
					data-testid="research-model"
				>
					<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
						<h3 id="research-model-heading" className="text-sm font-medium">
							<GlossaryTerm id="model-prob">基础 DC 模型（参考诊断位）</GlossaryTerm>
						</h3>
						<span
							data-testid="model-diagnostic-badge"
							className="rounded border border-border bg-card px-1.5 py-0.5 text-[10px] text-muted-foreground"
						>
							参考诊断（不驱动准入）
						</span>
					</div>
					{data.model ? (
						<>
							<p className={`${TABULAR_NUMS} text-sm`}>
								{SELECTIONS.map((sel) => (
									<span key={sel} className="mr-3">
										{SELECTION_LABELS[sel]} {pct(data.model?.probability[sel], 1)}
									</span>
								))}
							</p>
							<p className={`${TABULAR_NUMS} mt-1 text-sm`}>
								<span className="mr-1.5 text-muted-foreground">诊断 EV</span>
								{data.model.ev
									? SELECTIONS.map((sel) => {
											const value = data.model?.ev?.[sel];
											return value == null ? (
												<span key={sel} className="mr-1.5 text-muted-foreground">
													—
												</span>
											) : (
												<span key={sel} className="mr-1.5 text-muted-foreground">
													{SELECTION_LABELS[sel]} {evText(value)}
												</span>
											);
										})
									: "—"}
							</p>
							<p className="mt-1 text-xs text-muted-foreground">
								{data.model.model_version} · 前瞻技能尚未独立越过尖锐收盘锚，仅作方向对照。
							</p>
						</>
					) : (
						<p className="text-sm text-muted-foreground" data-testid="research-model-missing">
							暂无模型预测——模型每日对五大联赛在售场次生成。
						</p>
					)}
				</section>
			</div>

			<ThreeVenueRoutingCard routing={venueRouting} />

			<section
				aria-labelledby="research-polymarket-heading"
				className="space-y-3 rounded-lg border border-border p-4"
				data-testid="research-panel-polymarket"
			>
				<h3 id="research-polymarket-heading" className="text-sm font-medium">
					Polymarket 微观结构与合约语义锁
				</h3>
				{data.polymarket_synthesis ? <PolymarketSynthesisPanel synthesis={data.polymarket_synthesis} /> : null}
				{data.polymarket_shadow && data.polymarket_shadow.length > 0 ? (
					<div className="space-y-3">
						{data.polymarket_shadow.map((market) => (
							<SemanticOrderbookLadder key={market.market_id} market={market} />
						))}
					</div>
				) : (
					<p className="text-xs text-muted-foreground" data-testid="polymarket-unmapped-line">
						本场无已确认关联 Polymarket 合约
					</p>
				)}
				<CrossVenueHedgeCalculator markets={data.polymarket_shadow ?? []} defaultLockedOdds={data.jc_odds.h ?? 2.1} />
			</section>
			<Link
				to="/lab"
				search={{ tab: "lifecycle" }}
				className="inline-block text-xs text-muted-foreground hover:text-foreground hover:underline"
				data-testid="research-link-kernel-health"
			>
				查看现役 PricingKernel 四维体检面 →（欧赔观测：{euObservedAt(data.had_quote) ?? "—"}）
			</Link>
		</div>
	);
}

export function ResearchOddsPanel({
	data,
	timelineWindow,
	onTimelineWindowChange,
}: {
	data: FixtureResearch;
	timelineWindow: TimelineWindow;
	onTimelineWindowChange: (win: TimelineWindow) => void;
}) {
	const jcHadDevig = computeBookDevig(data.jc_odds, null);
	const jcHhadDevig = data.hhad_quote ? computeBookDevig(data.hhad_quote.odds, null) : null;
	const sortedBooks = sortBooksByGroup(data.books ?? []);

	return (
		<div className="space-y-4" data-testid="research-panel-odds">
			{data.had_quote ? (
				<p
					className="rounded-lg border border-border bg-surface-1 px-3 py-2 text-xs text-muted-foreground"
					data-testid="research-clocks"
				>
					五时钟：确认观测 {clockMinutes(data.had_quote.jc_observed_age_seconds)} · 价格未变{" "}
					{clockMinutes(data.had_quote.jc_age_seconds)} · 销售确认 {clockMinutes(data.had_quote.sale_age_seconds)} ·
					欧赔观测 {clockMinutes(data.had_quote.eu_age_seconds)} · 两源时差{" "}
					{data.had_quote.pair_gap_seconds == null ? "—" : gapText(data.had_quote.pair_gap_seconds)}
					（分钟前；判定口径=价格未变 300s，其余仅记录；两源时差对 corpus 链=出版时滞口径可跨日，非实时钟）
				</p>
			) : null}

			<section
				aria-labelledby="research-timeline-heading"
				className="rounded-lg border border-border p-4"
				data-testid="research-panel-timeline"
			>
				<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
					<h3 id="research-timeline-heading" className="text-sm font-medium">
						多市场时序轨迹
						<span className="ml-2 text-xs font-normal text-muted-foreground">
							平博尖锐锚 / 皇冠共识 / 竞彩 SP / Polymarket ($500 VWAP)
						</span>
					</h3>
					<fieldset className="flex gap-1 text-xs" aria-label="时间窗切换">
						{(
							[
								["all", "全程"],
								["24h", "24h"],
								["2h", "临场 2h"],
							] as const
						).map(([win, label]) => (
							<button
								key={win}
								type="button"
								onClick={() => onTimelineWindowChange(win)}
								aria-pressed={timelineWindow === win}
								data-testid={`timeline-window-${win}`}
								className={
									timelineWindow === win
										? "rounded border border-primary bg-primary px-2 py-0.5 text-primary-foreground"
										: "rounded border border-border bg-card px-2 py-0.5 text-muted-foreground hover:bg-muted"
								}
							>
								{label}
							</button>
						))}
					</fieldset>
				</div>
				<MultiMarketTimelineChart
					points={data.timeline ?? []}
					anchors={data.timeline_anchors ?? []}
					window={timelineWindow}
				/>
			</section>

			<section aria-labelledby="research-books-heading">
				<h3 id="research-books-heading" className="mb-2 text-sm font-medium">
					逐书赔率明细（<span className={TABULAR_NUMS}>{sortedBooks.length}</span> 家 · 三向等比例去水偏差）
				</h3>
				{sortedBooks.length === 0 ? (
					<p className="rounded-lg border border-dashed border-border p-4 text-sm text-muted-foreground">
						暂无欧赔逐书报价。
					</p>
				) : (
					<div className="overflow-x-auto rounded-lg border border-border" data-testid="research-books">
						<Table data-density="compact">
							<TableHeader>
								<TableRow>
									<TableHead>来源 / 分组</TableHead>
									<TableHead>主胜</TableHead>
									<TableHead>平</TableHead>
									<TableHead>客胜</TableHead>
									<TableHead>返还率</TableHead>
									<TableHead>捕获（北京）</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								<TableRow data-testid="research-jc-row" className="bg-surface-1/60">
									<TableCell className="whitespace-nowrap font-medium">
										<span>竞彩（投注价）</span>
										<span className="ml-1.5 rounded border border-border px-1 py-0.5 text-[10px] font-normal text-muted-foreground">
											{(data.had_quote?.single_eligible ?? data.is_single) ? "单固" : "非单固"}
										</span>
									</TableCell>
									{SELECTIONS.map((sel) => (
										<TableCell key={sel} className={TABULAR_NUMS}>
											{oddsText(data.jc_odds[sel])}
										</TableCell>
									))}
									<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
										{jcHadDevig.returnRate != null ? `${(jcHadDevig.returnRate * 100).toFixed(1)}%` : "—"}
									</TableCell>
									<TableCell className="text-xs text-muted-foreground">
										{data.jc_updated_at ? localTime(data.jc_updated_at) : "—"}
									</TableCell>
								</TableRow>
								{data.hhad_quote ? (
									<TableRow data-testid="research-jc-hhad-row" className="bg-surface-1/40">
										<TableCell className="whitespace-nowrap font-medium">
											<span>
												竞彩 HHAD（
												{(data.hhad_quote.goal_line ?? 0) > 0
													? `+${data.hhad_quote.goal_line}`
													: (data.hhad_quote.goal_line ?? 0)}
												）
											</span>
											<span className="ml-1.5 rounded border border-border px-1 py-0.5 text-[10px] font-normal text-muted-foreground">
												{data.hhad_quote.single_eligible ? "单固" : "非单固"}
											</span>
										</TableCell>
										{SELECTIONS.map((sel) => (
											<TableCell key={sel} className={TABULAR_NUMS}>
												{oddsText(data.hhad_quote?.odds[sel])}
											</TableCell>
										))}
										<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
											{jcHhadDevig?.returnRate != null ? `${(jcHhadDevig.returnRate * 100).toFixed(1)}%` : "—"}
										</TableCell>
										<TableCell className="text-xs text-muted-foreground">
											{data.hhad_quote.updated_at ? localTime(data.hhad_quote.updated_at) : "—"}
										</TableCell>
									</TableRow>
								) : null}
								{sortedBooks.map((book) => {
									const analysis = computeBookDevig(book.odds, data.consensus?.probability ?? null);
									const tierGroup = classifyBookGroup(
										book.book,
										book.name,
										(book as { tier_group?: BookGroupTier }).tier_group ?? null,
									);
									const openTriple = (
										book as { open_odds?: { h?: number | null; d?: number | null; a?: number | null } | null }
									).open_odds;
									return (
										<TableRow key={book.book} data-testid="research-book-row">
											<TableCell className="whitespace-nowrap" title={book.book}>
												<span>{bookLabel(book)}</span>
												<span
													className={`ml-1.5 rounded px-1 py-0.5 text-[10px] ${
														tierGroup === "sharp"
															? "bg-info/10 font-medium text-info"
															: "bg-surface-2 text-muted-foreground"
													}`}
												>
													{BOOK_GROUP_LABELS[tierGroup]}
												</span>
											</TableCell>
											{SELECTIONS.map((sel) => {
												const odds = book.odds[sel];
												const flag = analysis.flagged[sel];
												const move = computeOddsMovement(openTriple?.[sel], odds);
												return (
													<TableCell key={sel} className={TABULAR_NUMS} data-testid={`book-odds-${sel}`}>
														{odds == null ? (
															"—"
														) : (
															<span className="inline-flex items-center gap-1">
																{flag ? (
																	<span className="rounded bg-warning/10 px-1 text-foreground">
																		{odds.toFixed(2)}
																		<span className="ml-1 text-xs">{flag === "up" ? "↑" : "↓"}</span>
																	</span>
																) : (
																	<span>{odds.toFixed(2)}</span>
																)}
																{move ? (
																	<span
																		title={`初盘 ${openTriple?.[sel]?.toFixed(2)} → 现盘 ${odds.toFixed(2)}`}
																		className="text-[10px] text-muted-foreground"
																	>
																		{move.direction === "down" ? "↘" : "↗"}
																	</span>
																) : null}
															</span>
														)}
													</TableCell>
												);
											})}
											<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
												{analysis.complete && analysis.returnRate != null
													? `${(analysis.returnRate * 100).toFixed(1)}%`
													: "缺项不评"}
											</TableCell>
											<TableCell className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
												{book.captured_at ? localTime(book.captured_at) : "—"}
											</TableCell>
										</TableRow>
									);
								})}
							</TableBody>
						</Table>
					</div>
				)}
			</section>
		</div>
	);
}
