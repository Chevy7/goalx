import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { lazy, Suspense, useEffect, useRef } from "react";
import { AppShell } from "../components/app-shell";
import { PitTimeMachineBar } from "../components/data/pit-time-machine-bar";
import { UnifiedSlipDock } from "../features/betting";
import { FixtureInspectorDock } from "../features/desk";
import { selectUnifiedLegs, useBasket } from "../lib/basket-store";
import { type DeskPoolGame, type DeskSearch, type DeskView, sanitizeDeskSearchForView } from "../lib/route-search";
import { getTapeNavigator, workstationActions } from "../lib/workstation-store";
import { FixturesPage } from "./fixtures-page";

const OverviewPage = lazy(() => import("./overview-page").then((m) => ({ default: m.OverviewPage })));
const MarketPoolPage = lazy(() => import("./market-pool-page").then((m) => ({ default: m.MarketPoolPage })));
const MarketPool4Page = lazy(() => import("./market-pool4-page").then((m) => ({ default: m.MarketPool4Page })));
const MarketPool6Page = lazy(() => import("./market-pool6-page").then((m) => ({ default: m.MarketPool6Page })));

const DESK_TABS: readonly { view: DeskView; label: string }[] = [
	{ view: "tape", label: "盘面扫描" },
	{ view: "triage", label: "分诊归因" },
	{ view: "pool", label: "彩池构票" },
];

const DESK_TITLES: Record<DeskView, string> = {
	tape: "作战台 · 盘面扫描",
	triage: "作战台 · 分诊归因",
	pool: "作战台 · 彩池构票",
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
 * Workstation v3 Desk container (/desk) — MD-06 3-mode convergence:
 * - tape: unified cross-venue scan (Sporttery + Pool + Polymarket + goals)
 * - triage: candidate triage & Sporttery-only 6-bucket attribution
 * - pool: 14场/任9 and 四场进球 sub-switcher
 */
export function DeskPage() {
	const search = useSearch({ from: "/desk" });
	const navigate = useNavigate();
	const basket = useBasket();
	const legCountRef = useRef(0);
	legCountRef.current = selectUnifiedLegs(basket).length;

	const view: DeskView = search.view ?? "tape";
	const poolGame: DeskPoolGame = search.poolGame ?? "ttt14_pick9";
	const asOf = search.asOf ?? null;
	const focusIndexRef = useRef(-1);

	useEffect(() => {
		workstationActions.setLastDeskSearch({ ...sanitizeDeskSearchForView(search, view) });
	}, [search, view]);

	useEffect(() => {
		workstationActions.setActiveAsOf(asOf);
		return () => {
			workstationActions.setActiveAsOf(null);
		};
	}, [asOf]);

	useEffect(() => {
		if (view) {
			focusIndexRef.current = -1;
		}
	}, [view]);

	function updateAsOf(nextAsOf: string | null) {
		const base: DeskSearch = { ...search };
		if (nextAsOf) {
			base.asOf = nextAsOf;
		} else {
			delete base.asOf;
		}
		const nextSearch = sanitizeDeskSearchForView(base, view);
		workstationActions.setLastDeskSearch({ ...nextSearch });
		void navigate({ to: "/desk", search: nextSearch });
	}

	useEffect(() => {
		function onKeyDown(event: KeyboardEvent) {
			if (isTypingTarget(event.target) || event.metaKey || event.ctrlKey || event.altKey) return;
			const key = event.key.toLowerCase();
			if (key !== "j" && key !== "k" && key !== "enter") return;
			if (key === "enter" && isInteractiveTarget(event.target)) return;
			const nav = getTapeNavigator();
			if (nav) {
				if (key === "enter") {
					if (nav.openFocused()) {
						event.preventDefault();
					}
					return;
				}
				if (nav.move(key === "j" ? 1 : -1)) {
					event.preventDefault();
				}
				return;
			}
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
				// Do NOT steal dockTab away from "slip" when user already has legs staged.
				if (legCountRef.current === 0) {
					workstationActions.setDockTab("inspector");
				}
				workstationActions.setFocusedFixture({
					fixture_id: fixtureId,
					match_code: matchCode,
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
			caliber="作战台统一受控全球盘面扫描、竞彩分诊归因与彩池构票；Polymarket 严格只读影子观测，所有资格判定以服务端契约输出为准。"
			dockInspector={<FixtureInspectorDock />}
			dockSlip={<UnifiedSlipDock />}
			onExitAsOf={() => updateAsOf(null)}
		>
			<div className="mb-4 flex flex-wrap items-center justify-between gap-3">
				<nav aria-label="作战台切面" data-testid="desk-tabs" className="flex flex-wrap gap-1.5 text-sm">
					{DESK_TABS.map((tab) => {
						const active = view === tab.view;
						const nextSearch = sanitizeDeskSearchForView(search, tab.view);
						return (
							<Link
								key={tab.view}
								to="/desk"
								search={nextSearch}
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

				<PitTimeMachineBar asOf={asOf} onChange={updateAsOf} />
			</div>

			{view === "pool" ? (
				<div className="mb-4 flex items-center gap-1.5 text-xs" data-testid="pool-game-switcher">
					<Link
						to="/desk"
						search={sanitizeDeskSearchForView(
							{ ...search, poolGame: poolGame === "goals4" || poolGame === "htft6" ? "ttt14_pick9" : poolGame },
							"pool",
						)}
						aria-current={poolGame !== "goals4" && poolGame !== "htft6" ? "page" : undefined}
						className={
							poolGame !== "goals4" && poolGame !== "htft6"
								? "rounded border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground"
								: "rounded border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
						}
					>
						14场 / 任9
					</Link>
					<Link
						to="/desk"
						search={sanitizeDeskSearchForView({ ...search, poolGame: "goals4" }, "pool")}
						aria-current={poolGame === "goals4" ? "page" : undefined}
						className={
							poolGame === "goals4"
								? "rounded border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground"
								: "rounded border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
						}
					>
						四场进球
					</Link>
					<Link
						to="/desk"
						search={sanitizeDeskSearchForView({ ...search, poolGame: "htft6" }, "pool")}
						aria-current={poolGame === "htft6" ? "page" : undefined}
						className={
							poolGame === "htft6"
								? "rounded border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground"
								: "rounded border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
						}
					>
						六场半全场 (98)
					</Link>
				</div>
			) : null}

			<Suspense fallback={<div className="py-6 text-sm text-muted-foreground">视图加载中…</div>}>
				{view === "triage" ? (
					<OverviewPage embedded />
				) : view === "pool" ? (
					poolGame === "goals4" ? (
						<MarketPool4Page embedded />
					) : poolGame === "htft6" ? (
						<MarketPool6Page embedded />
					) : (
						<MarketPoolPage embedded />
					)
				) : (
					<FixturesPage embedded />
				)}
			</Suspense>
		</AppShell>
	);
}
