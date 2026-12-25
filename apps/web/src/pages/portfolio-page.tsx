import { Link, useNavigate, useSearch } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { AppShell } from "../components/app-shell";
import { UnifiedSlipDock } from "../features/betting";
import { useBasket } from "../lib/basket-store";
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

	return (
		<AppShell
			title={PORTFOLIO_TITLES[tab]}
			caliber="纸面模拟账本与真金实盘账本物理隔离；任何纸面建议、锁定、结算与更正操作均不得变动真金 Bankroll 余额。"
			dockSlip={<UnifiedSlipDock />}
		>
			<nav aria-label="票据与账本切面" data-testid="portfolio-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
				{PORTFOLIO_TABS.map((item) => {
					const active = tab === item.tab;
					return (
						<Link
							key={item.tab}
							to="/portfolio"
							search={search.mode ? { tab: item.tab, mode: search.mode } : { tab: item.tab }}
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
					<BetsPage embedded />
				) : tab === "history" ? (
					<HistoryPage
						embedded
						mode={viewMode}
						onModeChange={(nextMode) =>
							void navigate({ to: "/portfolio", search: { ...search, tab: "history", mode: nextMode } })
						}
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
