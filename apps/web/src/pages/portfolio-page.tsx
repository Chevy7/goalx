import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { AppShell } from "../components/app-shell";
import { UnifiedSlipDock } from "../features/betting";
import { basketActions, useBasket } from "../lib/basket-store";
import type { PortfolioTab } from "../lib/route-search";

const BetsPage = lazy(() => import("./bets-page").then((m) => ({ default: m.BetsPage })));
const HistoryPage = lazy(() => import("./history-page").then((m) => ({ default: m.HistoryPage })));
const BankrollPage = lazy(() => import("./bankroll-page").then((m) => ({ default: m.BankrollPage })));
const PaperAccountPage = lazy(() => import("./paper-account-page").then((m) => ({ default: m.PaperAccountPage })));

const PORTFOLIO_TABS: readonly { tab: PortfolioTab; label: string }[] = [
	{ tab: "lifecycle", label: "投注生命周期" },
	{ tab: "history", label: "历史复盘" },
	{ tab: "ledger", label: "真金资金池" },
	{ tab: "attribution", label: "纸面账户" },
];

const PORTFOLIO_TITLES: Record<PortfolioTab, string> = {
	lifecycle: "投注",
	history: "历史",
	ledger: "资金",
	attribution: "纸面账户",
};

/**
 * Workstation v3 Portfolio & Ledger container (/portfolio): unifies bets
 * lifecycle, settlement history, live bankroll ledger, and paper account.
 * Never mutates global basket.mode from URL params (Rule U1 draft/mode preservation).
 */
export function PortfolioPage() {
	const search = useSearch({ from: "/portfolio" });
	const navigate = useNavigate();
	const basket = useBasket();
	const tab: PortfolioTab = search.tab ?? "lifecycle";
	const viewMode: "paper" | "live" = search.mode === "live" || search.mode === "paper" ? search.mode : basket.mode;

	function switchLedgerMode(nextMode: "paper" | "live") {
		basketActions.setMode(nextMode);
		const nextTab =
			nextMode === "paper" && tab === "ledger"
				? "attribution"
				: nextMode === "live" && tab === "attribution"
					? "ledger"
					: tab;
		const { mode: _clearModeOverride, ...restSearch } = search;
		void navigate({
			to: "/portfolio",
			search: { ...restSearch, tab: nextTab },
		});
	}

	return (
		<AppShell
			title={PORTFOLIO_TITLES[tab]}
			caliber="纸面模拟账本与真金实盘账本物理隔离；任何纸面建议、锁定、结算与更正操作均不得变动真金 Bankroll 余额。"
			dockSlip={<UnifiedSlipDock />}
		>
			<div
				className="mb-4 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-1 px-3 py-2 text-xs"
				data-testid="portfolio-ledger-switcher"
			>
				<fieldset className="flex items-center gap-1.5" aria-label="双账本物理隔离切换">
					<button
						type="button"
						aria-pressed={viewMode === "paper"}
						data-testid="ledger-switch-paper"
						onClick={() => switchLedgerMode("paper")}
						className={
							viewMode === "paper"
								? "rounded border border-primary bg-primary px-2.5 py-1 font-medium text-primary-foreground"
								: "rounded border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted"
						}
					>
						纸面模拟盘
					</button>
					<button
						type="button"
						aria-pressed={viewMode === "live"}
						data-testid="ledger-switch-live"
						onClick={() => switchLedgerMode("live")}
						className={
							viewMode === "live"
								? "rounded border border-warning bg-warning/10 px-2.5 py-1 font-medium text-warning"
								: "rounded border border-border bg-card px-2.5 py-1 text-muted-foreground hover:bg-muted"
						}
					>
						真金实盘
					</button>
				</fieldset>
				<span className="text-muted-foreground" data-testid="portfolio-isolation-badge">
					{viewMode === "paper" ? "物理隔离 · 零真金 Bankroll 变动" : "真金实盘 · 受 Bankroll 与免税硬帽约束"}
				</span>
			</div>

			<nav aria-label="票据与账本切面" data-testid="portfolio-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
				{PORTFOLIO_TABS.map((item) => {
					const active = tab === item.tab;
					return (
						<Link
							key={item.tab}
							to="/portfolio"
							search={item.tab === "history" && search.mode ? { tab: item.tab, mode: search.mode } : { tab: item.tab }}
							aria-current={active ? "page" : undefined}
							className={
								active
									? "rounded-md border border-primary bg-primary px-3 py-1 font-medium text-primary-foreground"
									: "rounded-md border border-border bg-card px-3 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
							}
						>
							{item.label}
						</Link>
					);
				})}
			</nav>
			<Suspense fallback={<div className="py-6 text-sm text-muted-foreground">视图加载中…</div>}>
				{tab === "lifecycle" ? (
					<BetsPage embedded mode={viewMode} />
				) : tab === "history" ? (
					<HistoryPage
						embedded
						mode={viewMode}
						onModeChange={(nextMode) => {
							void navigate({
								to: "/portfolio",
								search: { ...search, tab: "history", mode: nextMode },
							});
						}}
					/>
				) : tab === "ledger" ? (
					<BankrollPage embedded />
				) : (
					<PaperAccountPage embedded />
				)}
			</Suspense>
		</AppShell>
	);
}
