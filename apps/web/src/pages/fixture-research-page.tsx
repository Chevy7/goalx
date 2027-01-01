import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearch } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { AppShell } from "../components/app-shell";
import type { TimelineWindow } from "../components/charts/multi-market-timeline-option";
import { PitTimeMachineBar } from "../components/data/pit-time-machine-bar";
import { EmptyState } from "../components/empty-state";
import {
	EligibilityBadge,
	euObservedAt,
	isPickable,
	kickoffInfo,
	localTime,
	minutesAgo,
	OddsButton,
	SELECTIONS,
} from "../components/had-quote-ui";
import { StatusToast } from "../components/status-toast";
import { UnifiedSlipDock, useHadBasket } from "../features/betting";
import {
	createFixtureNote,
	fixtureNotesQueryOptions,
	fixtureResearchQueryOptions,
	fixtureVenueRoutingQueryOptions,
	ResearchEvidencePanel,
	ResearchMatrixPanel,
	ResearchNotesPanel,
	ResearchOddsPanel,
	ResearchSummaryPanel,
} from "../features/desk";
import { EvidenceChainSection } from "../features/evidence";
import { basketActions, newRequestId, useBasket } from "../lib/basket-store";
import { fixtureNotesKey } from "../lib/query-keys";
import { type DeskSearch, type FixtureDetailTab, sanitizeDeskSearchForView } from "../lib/route-search";
import { eligible, selectionSnapshot } from "../lib/selection-valuation";
import { SELECTION_LABELS, TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { useWorkstation, workstationActions } from "../lib/workstation-store";

const RESEARCH_TABS: readonly { key: FixtureDetailTab; shortcut: string; label: string }[] = [
	{ key: "summary", shortcut: "1", label: "总览比价" },
	{ key: "odds", shortcut: "2", label: "赔率时序" },
	{ key: "matrix", shortcut: "3", label: "定价核矩阵" },
	{ key: "evidence", shortcut: "4", label: "首发与证据链" },
	{ key: "notes", shortcut: "5", label: "研判笔记" },
];

function isEditableTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

export function FixtureResearchPage() {
	const { id } = useParams({ from: "/fixtures/$id" });
	const search = useSearch({ from: "/fixtures/$id" });
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const workstation = useWorkstation();
	const rawBasket = useBasket();

	const activeTab: FixtureDetailTab = search.tab ?? "summary";
	const asOf = search.asOf ?? null;

	useEffect(() => {
		workstationActions.setActiveAsOf(asOf);
		return () => workstationActions.setActiveAsOf(null);
	}, [asOf]);

	useEffect(() => {
		function onKeyDown(event: KeyboardEvent) {
			if (isEditableTarget(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
			const found = RESEARCH_TABS.find((t) => t.shortcut === event.key);
			if (!found) return;
			event.preventDefault();
			void navigate({ to: "/fixtures/$id", params: { id }, search: { ...search, tab: found.key } });
		}
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [id, navigate, search]);

	const fixtureId = Number(id);
	const [timelineWindow, setTimelineWindow] = useState<TimelineWindow>("all");
	const [noteKind, setNoteKind] = useState<"prematch" | "postmatch">("prematch");
	const [noteBody, setNoteBody] = useState("");
	const [noteError, setNoteError] = useState<string | null>(null);

	const research = useQuery(fixtureResearchQueryOptions({ fixtureId, asOf: asOf ?? undefined, retry: false }));
	const venueRouting = useQuery(
		fixtureVenueRoutingQueryOptions({
			fixtureId,
			asOf: asOf ?? undefined,
			enabled: Number.isFinite(fixtureId) && fixtureId > 0,
			retry: false,
		}),
	);

	useEffect(() => {
		if (research.data) {
			workstationActions.setLastFixtureId(id);
		} else if (
			research.isError &&
			typeof research.error === "object" &&
			research.error !== null &&
			"status" in research.error &&
			Number((research.error as { status: unknown }).status) === 404 &&
			workstation.lastFixtureId === id
		) {
			workstationActions.setLastFixtureId(null);
		}
	}, [id, research.data, research.error, research.isError, workstation.lastFixtureId]);

	const notesQuery = useQuery(
		fixtureNotesQueryOptions({ fixtureId, asOf: asOf ?? undefined, enabled: activeTab === "notes" }),
	);
	const addNoteMutation = useMutation({
		mutationFn: () => createFixtureNote(fixtureId, { note_kind: noteKind, body: noteBody.trim() }),
		onSuccess: () => {
			setNoteBody("");
			setNoteError(null);
			void queryClient.invalidateQueries({ queryKey: fixtureNotesKey(fixtureId, asOf ?? undefined) });
		},
		onError: () => setNoteError("笔记保存失败，请确认内容非空且后端可用。"),
	});

	const now = useNow();
	const data = research.data;
	const canPick = Boolean(data && isPickable(data, now) && !asOf);
	const basket = useHadBasket(now, [], (_fixture, selection) => {
		const probability = data?.fair_prob?.[selection] ?? data?.consensus?.probability[selection];
		return probability == null
			? null
			: { value: probability, source: "research:consensus", at: euObservedAt(data?.had_quote) };
	});

	const kickoff = data ? kickoffInfo(data.kickoff_utc, asOf ? new Date(asOf).getTime() : now) : undefined;
	const jcAge = data ? minutesAgo(data.jc_updated_at, asOf ? new Date(asOf).getTime() : now) : null;
	const backSearch: DeskSearch = sanitizeDeskSearchForView(
		(workstation.lastDeskSearch as DeskSearch | null) ?? { view: "tape" },
	);

	function updateAsOf(nextAsOf: string | null) {
		const next: { tab?: FixtureDetailTab; asOf?: string } = { ...search };
		if (nextAsOf) next.asOf = nextAsOf;
		else delete next.asOf;
		void navigate({ to: "/fixtures/$id", params: { id }, search: next });
	}

	function toggleResearchGoalsLeg(opts: {
		market: "ttg" | "crs";
		code: string;
		odds: number;
		label: string;
		evValue: number | null;
	}) {
		if (!data || asOf) return;
		const exists = rawBasket.goalsLegs.some(
			(l) => l.fixture_id === data.fixture_id && l.market === opts.market && l.selection === opts.code,
		);
		if (exists) {
			basketActions.setGoalsLegs(
				rawBasket.goalsLegs.filter(
					(l) => !(l.fixture_id === data.fixture_id && l.market === opts.market && l.selection === opts.code),
				),
			);
			return;
		}
		const valuation = selectionSnapshot(data, opts.market, opts.code, opts.odds);
		if (data.valuations !== undefined && (!valuation || !eligible(valuation, now))) return;
		basketActions.setGoalsLegs([
			...rawBasket.goalsLegs,
			{
				fixture_id: data.fixture_id,
				match_code: data.match_code ?? `场次#${data.fixture_id}`,
				business_date: data.business_date,
				home_team: data.home_team,
				away_team: data.away_team,
				kickoff_utc: data.kickoff_utc,
				market: opts.market,
				selection: opts.code,
				label: opts.label,
				odds: opts.odds,
				ev: valuation?.ev_lower ?? opts.evValue,
				valuation,
				request_id: newRequestId(),
			},
		]);
	}

	function toggleResearchHhadLeg(sel: "h" | "d" | "a", odds: number) {
		if (!data?.hhad_quote || asOf) return;
		const line = data.hhad_quote.goal_line ?? 0;
		const lineText = line > 0 ? `+${line}` : String(line);
		const valuation = selectionSnapshot(data, "hhad", sel, odds, data.hhad_quote.goal_line);
		if (!valuation || !eligible(valuation, now)) return;
		basketActions.toggleHhadLeg({
			fixture_id: data.fixture_id,
			match_code: data.match_code ?? `场次#${data.fixture_id}`,
			business_date: data.business_date,
			home_team: data.home_team,
			away_team: data.away_team,
			kickoff_utc: data.kickoff_utc,
			market: "hhad",
			selection: sel,
			goal_line: data.hhad_quote.goal_line ?? null,
			label: `让球${lineText} ${SELECTION_LABELS[sel]}`,
			odds,
			single_eligible: valuation.single_eligible,
			valuation,
			request_id: `research-hhad-${data.fixture_id}-${sel}-${line}`,
		});
	}

	const hhadSelectedSelections = new Set(
		rawBasket.hhadLegs.filter((l) => l.fixture_id === fixtureId).map((l) => l.selection),
	);
	const goalsSelectedKeys = new Set(
		rawBasket.goalsLegs.filter((l) => l.fixture_id === fixtureId).map((l) => `${l.market}:${l.selection}`),
	);

	return (
		<AppShell title="单场深研" dockSlip={<UnifiedSlipDock />} onExitAsOf={() => updateAsOf(null)}>
			<div className="pb-24">
				<div className="mb-3 flex flex-wrap items-center justify-between gap-2">
					<nav className="text-sm" aria-label="返回">
						<Link
							to="/desk"
							search={backSearch}
							data-testid="back-to-desk"
							className="text-muted-foreground underline-offset-2 hover:text-foreground hover:underline"
						>
							← 返回作战台
						</Link>
					</nav>
					<PitTimeMachineBar asOf={asOf} onChange={updateAsOf} kickoffUtc={data?.kickoff_utc} />
				</div>
				{basket.message ? <StatusToast testid="fixtures-message">{basket.message}</StatusToast> : null}
				{research.isPending ? (
					<div data-testid="research-loading" className="space-y-4">
						<span className="sr-only">加载研究视图…</span>
						<div className="h-8 w-72 animate-pulse rounded bg-muted" />
						<div className="h-40 animate-pulse rounded-lg bg-muted" />
					</div>
				) : null}
				{research.isError
					? (() => {
							const status =
								typeof research.error === "object" && research.error !== null && "status" in research.error
									? Number((research.error as { status: unknown }).status)
									: 0;
							return status === 404 ? (
								<EmptyState
									variant="no-data"
									message="找不到这场研究视图。"
									hint="场次可能不存在、已下架，或尚未入库。"
									action={{ label: "返回作战台", onClick: () => window.history.back() }}
								/>
							) : (
								<EmptyState
									variant="backend-unavailable"
									message="连不上本地后端，研究视图加载失败。"
									hint="请确认本地 API 服务已启动，或前往语料与哨兵工作区检查运行状态后重试。"
									action={{ label: "重试", onClick: () => void research.refetch() }}
								/>
							);
						})()
					: null}
				{data ? (
					<div data-testid="research-page" className="space-y-4">
						<header
							className="sticky top-12 z-20 rounded-lg border border-border bg-surface-1/95 p-3.5 backdrop-blur-xs"
							data-testid="research-header"
						>
							<div className="flex flex-wrap items-center justify-between gap-2">
								<div>
									<h2 className="text-base font-medium">
										{data.home_team} <span className="text-muted-foreground">vs</span> {data.away_team}
										<span className="ml-2 text-xs font-normal text-muted-foreground">
											{data.match_code ? `${data.match_code} · ` : "国际场 · "}
											{data.competition}
											{data.tier === "tier1" ? (
												<span className="ml-1 rounded border border-border px-1 text-[11px]">T1</span>
											) : null}
										</span>
									</h2>
									<p
										className={`mt-0.5 text-xs ${TABULAR_NUMS} ${kickoff?.urgent ? "font-medium text-warning" : "text-muted-foreground"}`}
									>
										开赛 {localTime(data.kickoff_utc)}（北京）· {kickoff?.text ?? "—"}
										{jcAge === null ? null : (
											<span className={jcAge > 30 ? "text-warning" : ""}> · 竞彩调盘 {jcAge}m 前</span>
										)}
										{data.joined ? null : " · 未接入欧赔"}
									</p>
								</div>
								<div className="flex flex-wrap items-center gap-2">
									<EligibilityBadge quote={data.had_quote} />
									<div className="flex items-center gap-1">
										{SELECTIONS.map((sel) => (
											<OddsButton
												key={sel}
												fixture={data}
												selection={sel}
												value={data.jc_odds[sel]}
												selected={basket.legs.some(
													(leg) => leg.fixture_id === data.fixture_id && leg.selection === sel,
												)}
												disabled={!canPick}
												onPick={basket.pick}
												testid={`pick-${data.fixture_id}-${sel}`}
											/>
										))}
									</div>
									{!canPick ? (
										<span className="text-[11px] text-muted-foreground">
											{asOf ? "PIT 回放态已锁定选注" : "停售/已开赛/证据未知时不可选注"}
										</span>
									) : null}
								</div>
							</div>
						</header>
						<nav aria-label="深研五联面板" data-testid="research-tabs" className="flex flex-wrap gap-1.5 text-xs">
							{RESEARCH_TABS.map((t) => {
								const active = activeTab === t.key;
								return (
									<Link
										key={t.key}
										to="/fixtures/$id"
										params={{ id }}
										search={{ ...search, tab: t.key }}
										aria-current={active ? "page" : undefined}
										data-testid={`research-tab-${t.key}`}
										className={
											active
												? "inline-flex items-center gap-1.5 rounded-md border border-primary bg-primary px-3 py-1.5 font-medium text-primary-foreground"
												: "inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-3 py-1.5 text-muted-foreground hover:bg-muted hover:text-foreground"
										}
									>
										<kbd className="rounded border border-current/25 px-1 font-mono text-[10px]">{t.shortcut}</kbd>
										<span>{t.label}</span>
									</Link>
								);
							})}
						</nav>
						{activeTab === "summary" ? (
							<ResearchSummaryPanel data={data} venueRouting={venueRouting.data} />
						) : activeTab === "odds" ? (
							<ResearchOddsPanel
								data={data}
								timelineWindow={timelineWindow}
								onTimelineWindowChange={setTimelineWindow}
							/>
						) : activeTab === "matrix" ? (
							<ResearchMatrixPanel
								data={data}
								asOf={asOf}
								now={now}
								hhadSelectedSelections={hhadSelectedSelections}
								goalsSelectedKeys={goalsSelectedKeys}
								onToggleHhad={toggleResearchHhadLeg}
								onToggleGoals={toggleResearchGoalsLeg}
							/>
						) : activeTab === "evidence" ? (
							<ResearchEvidencePanel data={data} evidenceSlot={<EvidenceChainSection fixtureId={fixtureId} />} />
						) : (
							<ResearchNotesPanel
								asOf={asOf}
								noteKind={noteKind}
								noteBody={noteBody}
								noteError={noteError}
								isSaving={addNoteMutation.isPending}
								isPending={notesQuery.isPending}
								notes={notesQuery.data}
								onKindChange={setNoteKind}
								onBodyChange={setNoteBody}
								onSubmit={() => addNoteMutation.mutate()}
							/>
						)}
					</div>
				) : null}
			</div>
		</AppShell>
	);
}
