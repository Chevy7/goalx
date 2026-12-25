import { Link, useSearch } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useRef } from "react";
import { AppShell } from "../components/app-shell";
import { UnifiedSlipDock } from "../features/betting";
import type { DeskView } from "../lib/route-search";
import { workstationActions } from "../lib/workstation-store";

const OverviewPage = lazy(() => import("./overview-page").then((m) => ({ default: m.OverviewPage })));
const FixturesPage = lazy(() => import("./fixtures-page").then((m) => ({ default: m.FixturesPage })));
const MarketHadPage = lazy(() => import("./market-had-page").then((m) => ({ default: m.MarketHadPage })));
const MarketGoalsPage = lazy(() => import("./market-goals-page").then((m) => ({ default: m.MarketGoalsPage })));
const MarketPoolPage = lazy(() => import("./market-pool-page").then((m) => ({ default: m.MarketPoolPage })));
const MarketPool4Page = lazy(() => import("./market-pool4-page").then((m) => ({ default: m.MarketPool4Page })));
const PolymarketShadowPage = lazy(() =>
	import("./polymarket-shadow-page").then((m) => ({ default: m.PolymarketShadowPage })),
);

const DESK_TABS: readonly { view: DeskView; label: string }[] = [
	{ view: "triage", label: "分诊" },
	{ view: "all", label: "全部盘面" },
	{ view: "had", label: "胜平负" },
	{ view: "goals", label: "进球" },
	{ view: "pool", label: "14场任9" },
	{ view: "pool4", label: "四场进球" },
	{ view: "polymarket", label: "PM影子" },
];

const DESK_TITLES: Record<DeskView, string> = {
	triage: "作战台",
	all: "场次",
	had: "胜平负",
	goals: "进球",
	pool: "14场任9",
	pool4: "四场进球",
	polymarket: "PM影子",
};

function isTypingTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

function isInteractiveTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	return target.closest('a,button,summary,[role="button"],[role="tab"],[role="menuitem"],[role="option"]') !== null;
}

/**
 * Workstation v3 Desk container (/desk): unifies overview triage, 3-day tape,
 * fixed-odds markets, and pool war-room under URL-synced ?view= tabs with j/k
 * quick-inspector focus navigation.
 */
export function DeskPage() {
	const search = useSearch({ from: "/desk" });
	const view: DeskView = search.view ?? "triage";
	const focusIndexRef = useRef(-1);

	useEffect(() => {
		if (view) {
			focusIndexRef.current = -1;
		}
	}, [view]);

	useEffect(() => {
		function onKeyDown(event: KeyboardEvent) {
			if (isTypingTarget(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
			const key = event.key.toLowerCase();
			if (key !== "j" && key !== "k" && key !== "enter") return;
			if (key === "enter" && isInteractiveTarget(event.target)) return;
			const rows = Array.from(document.querySelectorAll<HTMLElement>('[data-testid="fixtures-row"]'));
			if (rows.length === 0) return;
			if (key === "enter") {
				const target = rows[Math.max(0, Math.min(focusIndexRef.current, rows.length - 1))];
				const link = target?.querySelector<HTMLAnchorElement>('a[href^="/fixtures/"]');
				if (link && focusIndexRef.current >= 0) {
					event.preventDefault();
					link.click();
				}
				return;
			}
			event.preventDefault();
			focusIndexRef.current =
				key === "j"
					? Math.min(rows.length - 1, focusIndexRef.current + 1)
					: Math.max(0, focusIndexRef.current <= 0 ? 0 : focusIndexRef.current - 1);
			const active = rows[focusIndexRef.current];
			if (!active) return;
			const fixtureId = Number(active.dataset["fixtureId"] ?? "");
			const matchCode = active.dataset["matchCode"] ?? "";
			const homeTeam = active.dataset["homeTeam"] ?? "";
			const awayTeam = active.dataset["awayTeam"] ?? "";
			const competition = active.dataset["competition"];
			if (Number.isSafeInteger(fixtureId) && fixtureId > 0) {
				workstationActions.setDockTab("inspector");
				workstationActions.setFocusedFixture({
					fixture_id: fixtureId,
					match_code: matchCode || `#${fixtureId}`,
					home_team: homeTeam || `场次 #${fixtureId}`,
					away_team: awayTeam,
					...(competition ? { competition } : {}),
				});
			}
			if (typeof active.scrollIntoView === "function") {
				active.scrollIntoView({ block: "nearest" });
			}
		}
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, []);

	return (
		<AppShell
			title={DESK_TITLES[view]}
			caliber="作战台汇总可执行候选、3日盘面、胜平负/进球玩法与彩池研究；所有资格判定与 EV 计算以服务端契约输出为准，默认纸面视角。"
			dockSlip={<UnifiedSlipDock />}
		>
			<nav aria-label="作战台切面" data-testid="desk-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
				{DESK_TABS.map((tab) => {
					const active = view === tab.view;
					return (
						<Link
							key={tab.view}
							to="/desk"
							search={{ view: tab.view }}
							onClick={() => {
								focusIndexRef.current = -1;
							}}
							aria-current={active ? "page" : undefined}
							className={
								active
									? "rounded-md border border-primary bg-primary px-3 py-1 font-medium text-primary-foreground"
									: "rounded-md border border-border bg-card px-3 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
							}
						>
							{tab.label}
						</Link>
					);
				})}
			</nav>
			<Suspense fallback={<div className="py-6 text-sm text-muted-foreground">视图加载中…</div>}>
				{view === "triage" ? (
					<OverviewPage embedded />
				) : view === "all" ? (
					<FixturesPage embedded />
				) : view === "had" ? (
					<MarketHadPage embedded />
				) : view === "goals" ? (
					<MarketGoalsPage embedded />
				) : view === "pool" ? (
					<MarketPoolPage embedded />
				) : view === "pool4" ? (
					<MarketPool4Page embedded />
				) : (
					<PolymarketShadowPage embedded />
				)}
			</Suspense>
		</AppShell>
	);
}
