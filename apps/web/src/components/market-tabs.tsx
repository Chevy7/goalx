import { Link, useLocation } from "@tanstack/react-router";
import type { DeskSearch, DeskView } from "../lib/route-search";

interface MarketEntry {
	key: string;
	label: string;
	search: DeskSearch;
	matches: (search: Record<string, unknown>) => boolean;
}

const MARKET_ENTRIES: readonly MarketEntry[] = [
	{
		key: "had",
		label: "胜平负",
		search: { view: "tape", venue: "sporttery", marketGroup: "had_hhad" },
		matches: (s) => (s["view"] === "tape" || s["view"] === undefined) && s["marketGroup"] !== "goals",
	},
	{
		key: "goals",
		label: "进球",
		search: { view: "tape", venue: "sporttery", marketGroup: "goals" },
		matches: (s) => s["view"] === "tape" && s["marketGroup"] === "goals",
	},
	{
		key: "pool",
		label: "14场任9",
		search: { view: "pool", poolGame: "ttt14_pick9" },
		matches: (s) => s["view"] === "pool" && s["poolGame"] !== "goals4",
	},
	{
		key: "pool4",
		label: "四场进球",
		search: { view: "pool", poolGame: "goals4" },
		matches: (s) => s["view"] === "pool" && s["poolGame"] === "goals4",
	},
];

export function MarketTabs({ activeView }: { activeView?: DeskView }) {
	const location = useLocation();
	const rawSearch = (location.search as Record<string, unknown> | undefined) ?? {};
	const merged = activeView ? { ...rawSearch, view: activeView } : rawSearch;
	return (
		<nav aria-label="玩法" data-testid="market-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
			{MARKET_ENTRIES.map((market) => {
				const active = market.matches(merged);
				return (
					<Link
						key={market.key}
						to="/desk"
						search={market.search}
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
