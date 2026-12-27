/**
 * Orthogonal URL-synced filter ribbon for /desk tape (MD-06 / M-3 / Ex-3).
 *
 * Pure UI component (zero react-query). Supports:
 * - Venue chips: 全部 / 国彩 / 单关 / 彩池入选 / Polymarket / 双场可对标
 * - Tier chips: 全部 / Tier 1 / Corpus 15
 * - Searchable bilingual multi-select competition popover with (total, +edge) counts
 * - Market group switch: 胜平负/让球 vs 进球/比分
 * - Rolling time window: 6h / 24h / 72h / 指定日
 * - Hide closed / only edge toggles, sort selector, and search input
 */

import { Calendar, ChevronDown, Filter, Search, X } from "lucide-react";
import { useState } from "react";
import { CORPUS_15_LEAGUES, type CompetitionFacet, matchesLeagueQuery, TIER1_LEAGUES } from "../../lib/desk-filter";
import type {
	DeskMarketGroup,
	DeskSortKey,
	DeskTierFilter,
	DeskVenueFilter,
	DeskWindowMode,
} from "../../lib/route-search";
import { TABULAR_NUMS } from "../../lib/ui";

export interface DeskFilterRibbonProps {
	venue: DeskVenueFilter;
	tier: DeskTierFilter;
	leagues: readonly string[];
	marketGroup: DeskMarketGroup;
	windowMode: DeskWindowMode;
	date: string;
	hideClosed: boolean;
	onlyEdge: boolean;
	sort: DeskSortKey;
	q: string;
	facets: readonly CompetitionFacet[];
	collapsedClosedCount: number;
	onPatch: (patch: {
		venue?: DeskVenueFilter;
		tier?: DeskTierFilter;
		leagues?: readonly string[];
		marketGroup?: DeskMarketGroup;
		window?: DeskWindowMode;
		date?: string | undefined;
		hideClosed?: boolean;
		onlyEdge?: boolean;
		sort?: DeskSortKey;
		q?: string;
	}) => void;
	onReset: () => void;
}

const VENUE_CHIPS: readonly { key: DeskVenueFilter; label: string }[] = [
	{ key: "all", label: "全部" },
	{ key: "sporttery", label: "国彩" },
	{ key: "single", label: "单关" },
	{ key: "pool_listed", label: "彩池入选" },
	{ key: "polymarket", label: "Polymarket" },
	{ key: "dual", label: "双场可对标" },
];

const TIER_CHIPS: readonly { key: DeskTierFilter; label: string }[] = [
	{ key: "all", label: "全量级别" },
	{ key: "tier1", label: "Tier 1" },
	{ key: "corpus15", label: "Corpus 15" },
];

const WINDOW_OPTIONS: readonly { key: DeskWindowMode; label: string }[] = [
	{ key: "6h", label: "6h" },
	{ key: "24h", label: "24h" },
	{ key: "72h", label: "72h" },
	{ key: "day", label: "指定日" },
];

export function DeskFilterRibbon({
	venue,
	tier,
	leagues,
	marketGroup,
	windowMode,
	date,
	hideClosed,
	onlyEdge,
	sort,
	q,
	facets,
	collapsedClosedCount,
	onPatch,
	onReset,
}: DeskFilterRibbonProps) {
	const [leagueOpen, setLeagueOpen] = useState(false);
	const [leagueSearch, setLeagueSearch] = useState("");

	const selectedSet = new Set(leagues);
	const filteredFacets = facets.filter((f) => matchesLeagueQuery(f.competition, leagueSearch));
	const hasAnyFilter =
		venue !== "all" ||
		tier !== "all" ||
		leagues.length > 0 ||
		marketGroup !== "had_hhad" ||
		windowMode !== "24h" ||
		!hideClosed ||
		onlyEdge ||
		q.trim() !== "";

	function toggleLeague(comp: string) {
		const next = new Set(selectedSet);
		if (next.has(comp)) {
			next.delete(comp);
		} else {
			next.add(comp);
		}
		onPatch({ leagues: Array.from(next) });
	}

	function applyLeaguePreset(preset: readonly string[]) {
		const present = preset.filter((name) => facets.some((f) => f.competition === name));
		onPatch({ leagues: present.length > 0 ? present : [...preset] });
	}

	return (
		<div
			data-testid="desk-filter-ribbon"
			className="mb-4 space-y-2 rounded-lg border border-border bg-surface-1 p-3 text-xs"
		>
			{/* Row 1: Venue chips + Market group + Window */}
			<div className="flex flex-wrap items-center justify-between gap-2">
				<fieldset className="flex flex-wrap items-center gap-1" aria-label="场域筛选">
					{VENUE_CHIPS.map((chip) => {
						const active = venue === chip.key;
						return (
							<button
								key={chip.key}
								type="button"
								data-testid={`venue-chip-${chip.key}`}
								aria-pressed={active}
								onClick={() => onPatch({ venue: chip.key })}
								className={
									active
										? "rounded-md border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground"
										: "rounded-md border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
								}
							>
								{chip.label}
							</button>
						);
					})}
				</fieldset>

				<div className="flex flex-wrap items-center gap-2">
					<fieldset className="inline-flex rounded-md border border-border bg-card p-0.5" aria-label="玩法组">
						<button
							type="button"
							data-testid="market-group-had_hhad"
							aria-pressed={marketGroup === "had_hhad"}
							onClick={() => onPatch({ marketGroup: "had_hhad" })}
							className={
								marketGroup === "had_hhad"
									? "rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground"
									: "rounded px-2 py-0.5 text-muted-foreground hover:text-foreground"
							}
						>
							胜平负/让球
						</button>
						<button
							type="button"
							data-testid="market-group-goals"
							aria-pressed={marketGroup === "goals"}
							onClick={() => onPatch({ marketGroup: "goals" })}
							className={
								marketGroup === "goals"
									? "rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground"
									: "rounded px-2 py-0.5 text-muted-foreground hover:text-foreground"
							}
						>
							进球/比分
						</button>
					</fieldset>

					<fieldset className="inline-flex rounded-md border border-border bg-card p-0.5" aria-label="时间窗">
						{WINDOW_OPTIONS.map((opt) => (
							<button
								key={opt.key}
								type="button"
								data-testid={`window-chip-${opt.key}`}
								aria-pressed={windowMode === opt.key}
								onClick={() => onPatch({ window: opt.key })}
								className={
									windowMode === opt.key
										? "rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground"
										: "rounded px-2 py-0.5 text-muted-foreground hover:text-foreground"
								}
							>
								{opt.label}
							</button>
						))}
					</fieldset>

					{windowMode === "day" ? (
						<label className="inline-flex items-center gap-1 rounded-md border border-border bg-card px-2 py-0.5">
							<Calendar className="size-3.5 text-muted-foreground" aria-hidden="true" />
							<input
								type="date"
								data-testid="fixtures-date-picker"
								aria-label="指定业务日"
								value={date}
								onChange={(e) => {
									if (e.target.value) onPatch({ date: e.target.value });
								}}
								className={`bg-transparent text-xs text-foreground focus-visible:outline-none ${TABULAR_NUMS}`}
							/>
						</label>
					) : null}
				</div>
			</div>

			{/* Row 2: Tier chips, Bilingual competition multi-select, Toggles, Sort, Search */}
			<div className="flex flex-wrap items-center gap-2">
				<fieldset className="inline-flex rounded-md border border-border bg-card p-0.5" aria-label="流动性级别">
					{TIER_CHIPS.map((chip) => (
						<button
							key={chip.key}
							type="button"
							data-testid={`tier-chip-${chip.key}`}
							aria-pressed={tier === chip.key}
							onClick={() => onPatch({ tier: chip.key })}
							className={
								tier === chip.key
									? "rounded bg-primary px-2 py-0.5 font-medium text-primary-foreground"
									: "rounded px-2 py-0.5 text-muted-foreground hover:text-foreground"
							}
						>
							{chip.label}
						</button>
					))}
				</fieldset>

				{/* Searchable bilingual multi-select competition popover */}
				<div className="relative">
					<button
						type="button"
						data-testid="league-multiselect-trigger"
						aria-expanded={leagueOpen}
						onClick={() => setLeagueOpen((prev) => !prev)}
						className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-2.5 py-1 text-foreground hover:bg-muted"
					>
						<Filter className="size-3 text-muted-foreground" aria-hidden="true" />
						<span>{leagues.length > 0 ? `赛事 (${leagues.length})` : "全部赛事"}</span>
						<ChevronDown className="size-3 text-muted-foreground" aria-hidden="true" />
					</button>
					{leagueOpen ? (
						<div
							data-testid="league-multiselect-popover"
							className="absolute top-full left-0 z-40 mt-1 w-64 rounded-lg border border-border bg-card p-2.5 shadow-md"
						>
							<div className="relative mb-2">
								<Search
									className="pointer-events-none absolute top-1.5 left-2 size-3.5 text-muted-foreground"
									aria-hidden="true"
								/>
								<input
									type="search"
									data-testid="league-search-input"
									placeholder="搜中文 / 英文（如 EPL）…"
									value={leagueSearch}
									onChange={(e) => setLeagueSearch(e.target.value)}
									className="w-full rounded border border-border bg-surface-0 py-1 pr-2 pl-7 text-xs text-foreground placeholder:text-muted-foreground"
								/>
							</div>
							<div className="mb-2 flex flex-wrap gap-1">
								<button
									type="button"
									onClick={() => applyLeaguePreset(TIER1_LEAGUES)}
									className="rounded border border-border bg-surface-1 px-1.5 py-0.5 text-[10px] hover:bg-muted"
								>
									选中 Tier 1
								</button>
								<button
									type="button"
									onClick={() => applyLeaguePreset(CORPUS_15_LEAGUES)}
									className="rounded border border-border bg-surface-1 px-1.5 py-0.5 text-[10px] hover:bg-muted"
								>
									选中 Corpus 15
								</button>
								<button
									type="button"
									onClick={() => onPatch({ leagues: [] })}
									className="rounded border border-border bg-surface-1 px-1.5 py-0.5 text-[10px] text-muted-foreground hover:bg-muted"
								>
									清空
								</button>
							</div>
							<ul className="max-h-52 space-y-0.5 overflow-y-auto">
								{filteredFacets.map((facet) => {
									const checked = selectedSet.has(facet.competition);
									return (
										<li key={facet.competition}>
											<label className="flex cursor-pointer items-center justify-between rounded px-1.5 py-1 hover:bg-muted">
												<span className="flex items-center gap-1.5">
													<input type="checkbox" checked={checked} onChange={() => toggleLeague(facet.competition)} />
													<span className="text-foreground">{facet.competition}</span>
												</span>
												<span className={`text-[10px] text-muted-foreground ${TABULAR_NUMS}`}>
													{facet.totalCount}场
													{facet.positiveEdgeCount > 0 ? (
														<span className="ml-1 font-medium text-profit">+{facet.positiveEdgeCount}</span>
													) : null}
												</span>
											</label>
										</li>
									);
								})}
								{filteredFacets.length === 0 ? (
									<li className="px-2 py-2 text-center text-[11px] text-muted-foreground">无匹配赛事</li>
								) : null}
							</ul>
							<button
								type="button"
								onClick={() => setLeagueOpen(false)}
								className="mt-2 w-full rounded border border-border bg-surface-1 py-1 text-[11px] font-medium hover:bg-muted"
							>
								完成
							</button>
						</div>
					) : null}
				</div>

				<label className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-border bg-card px-2 py-1">
					<input
						type="checkbox"
						data-testid="toggle-only-edge"
						checked={onlyEdge}
						onChange={(e) => onPatch({ onlyEdge: e.target.checked })}
					/>
					<span>仅正边际</span>
				</label>

				<label className="inline-flex cursor-pointer items-center gap-1 rounded-md border border-border bg-card px-2 py-1">
					<input
						type="checkbox"
						data-testid="toggle-hide-closed"
						checked={hideClosed}
						onChange={(e) => onPatch({ hideClosed: e.target.checked })}
					/>
					<span>
						折叠已停售/完场
						{hideClosed && collapsedClosedCount > 0 ? (
							<span className={`ml-1 text-muted-foreground ${TABULAR_NUMS}`}>({collapsedClosedCount})</span>
						) : null}
					</span>
				</label>

				<select
					data-testid="desk-sort-select"
					aria-label="排序方式"
					value={sort}
					onChange={(e) => onPatch({ sort: e.target.value as DeskSortKey })}
					className="rounded-md border border-border bg-card px-2 py-1 text-xs text-foreground"
				>
					<option value="ev_lower">按 EV_lower 降序</option>
					<option value="kickoff">按开赛时间</option>
					<option value="drift">按尖锐漂移</option>
					<option value="liquidity">按流动性等级</option>
				</select>

				<div className="relative ml-auto flex items-center">
					<Search className="pointer-events-none absolute left-2 size-3.5 text-muted-foreground" aria-hidden="true" />
					<input
						type="search"
						data-testid="fixtures-search-input"
						aria-label="搜索球队、赛事或编号"
						placeholder="搜队名 / 赛事 / 编号…"
						value={q}
						onChange={(e) => onPatch({ q: e.target.value })}
						className="w-40 rounded-md border border-border bg-card py-1 pr-6 pl-7 text-xs text-foreground placeholder:text-muted-foreground sm:w-48"
					/>
					{q ? (
						<button
							type="button"
							aria-label="清空搜索"
							onClick={() => onPatch({ q: "" })}
							className="absolute right-1.5 text-muted-foreground hover:text-foreground"
						>
							<X className="size-3" aria-hidden="true" />
						</button>
					) : null}
				</div>

				{hasAnyFilter ? (
					<button
						type="button"
						data-testid="fixtures-filter-reset"
						onClick={onReset}
						className="rounded-md border border-border bg-card px-2 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
					>
						重置
					</button>
				) : null}
			</div>
		</div>
	);
}
