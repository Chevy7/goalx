import { Link, useLocation } from "@tanstack/react-router";
import type { DeskView } from "../lib/route-search";

const MARKET_ENTRIES: readonly { view: DeskView; label: string }[] = [
	{ view: "had", label: "胜平负" },
	{ view: "goals", label: "进球" },
	{ view: "pool", label: "14场任9" },
	{ view: "pool4", label: "四场进球" },
];

export function MarketTabs({ activeView }: { activeView?: DeskView }) {
	const location = useLocation();
	const searchView = (location.search as Record<string, unknown> | undefined)?.["view"];
	const current = activeView ?? (typeof searchView === "string" ? (searchView as DeskView) : "had");
	return (
		<nav aria-label="玩法" data-testid="market-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
			{MARKET_ENTRIES.map((market) => {
				const active = current === market.view;
				return (
					<Link
						key={market.view}
						to="/desk"
						search={{ view: market.view }}
						aria-current={active ? "page" : undefined}
						className={`rounded-md border px-3 py-1.5 transition-colors ${
							active
								? "border-primary bg-primary font-medium text-primary-foreground"
								: "border-border bg-card text-muted-foreground hover:bg-muted hover:text-foreground"
						}`}
					>
						{market.label}
					</Link>
				);
			})}
		</nav>
	);
}
