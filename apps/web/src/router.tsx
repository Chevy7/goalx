import { createRootRoute, createRoute, createRouter, Outlet, redirect } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { ErrorBoundary } from "react-error-boundary";
import {
	validateBetsSearch,
	validateDeskSearch,
	validateEmptySearch,
	validateFixtureDetailSearch,
	validateFixturesSearch,
	validateGlossarySearch,
	validateHistorySearch,
	validateLabSearch,
	validateMarketGoalsSearch,
	validateMarketHadSearch,
	validateMarketPool4Search,
	validateMarketPoolSearch,
	validateOpsSearch,
	validatePortfolioSearch,
	validateReviewSearch,
	validateValidationSearch,
} from "./lib/route-search";

const OpsSentinelSync = lazy(() => import("./features/ops").then((m) => ({ default: m.OpsSentinelSync })));
const loadDeskPage = () => import("./pages/desk-page");
const DeskPage = lazy(() => loadDeskPage().then((m) => ({ default: m.DeskPage })));
const FixtureResearchPage = lazy(() =>
	import("./pages/fixture-research-page").then((m) => ({ default: m.FixtureResearchPage })),
);
const PortfolioPage = lazy(() => import("./pages/portfolio-page").then((m) => ({ default: m.PortfolioPage })));
const LabPage = lazy(() => import("./pages/lab-page").then((m) => ({ default: m.LabPage })));
const OpsPage = lazy(() => import("./pages/ops-page").then((m) => ({ default: m.OpsPage })));
const GlossaryPage = lazy(() => import("./pages/glossary-page").then((m) => ({ default: m.GlossaryPage })));

function RootLayout() {
	return (
		<ErrorBoundary fallback={<p role="alert">Something went wrong. Reload the page to retry.</p>}>
			<Suspense fallback={null}>
				<OpsSentinelSync />
			</Suspense>
			<Suspense fallback={<div className="p-6 text-sm text-muted-foreground">页面加载中…</div>}>
				<Outlet />
			</Suspense>
		</ErrorBoundary>
	);
}

const rootRoute = createRootRoute({
	component: RootLayout,
	notFoundComponent: () => <p>Page not found.</p>,
});

// Canonical Workstation v3 4+1 workspaces (+ standalone glossary)
const indexRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		void loadDeskPage().catch(() => {});
		throw redirect({ to: "/desk", search: { view: "tape" } });
	},
});
const deskRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/desk",
	validateSearch: validateDeskSearch,
	component: DeskPage,
});
const fixtureResearchRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/fixtures/$id",
	validateSearch: validateFixtureDetailSearch,
	component: FixtureResearchPage,
});
const portfolioRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/portfolio",
	validateSearch: validatePortfolioSearch,
	component: PortfolioPage,
});
const labRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/lab",
	validateSearch: validateLabSearch,
	component: LabPage,
});
const opsRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/ops",
	validateSearch: validateOpsSearch,
	component: OpsPage,
});
const glossaryRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/glossary",
	validateSearch: validateGlossarySearch,
	component: GlossaryPage,
});

// 15 lossless legacy redirects (UX-1 / Rule U1) — preserve validated search params
const todayRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/today",
	validateSearch: validateFixturesSearch,
	beforeLoad: ({ search }) => {
		const { league, ...rest } = search;
		throw redirect({
			to: "/desk",
			search: { ...rest, view: "tape", ...(league !== undefined ? { leagues: league } : {}) },
		});
	},
});
const fixturesRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/fixtures",
	validateSearch: validateFixturesSearch,
	beforeLoad: ({ search }) => {
		const { league, ...rest } = search;
		throw redirect({
			to: "/desk",
			search: { ...rest, view: "tape", ...(league !== undefined ? { leagues: league } : {}) },
		});
	},
});
const marketsRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets",
	validateSearch: validateMarketHadSearch,
	beforeLoad: ({ search }) => {
		const { league, ...rest } = search;
		throw redirect({
			to: "/desk",
			search: {
				...rest,
				view: "tape",
				venue: "sporttery",
				marketGroup: "had_hhad",
				...(league !== undefined ? { leagues: league } : {}),
			},
		});
	},
});
const marketHadRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/had",
	validateSearch: validateMarketHadSearch,
	beforeLoad: ({ search }) => {
		const { league, ...rest } = search;
		throw redirect({
			to: "/desk",
			search: {
				...rest,
				view: "tape",
				venue: "sporttery",
				marketGroup: "had_hhad",
				...(league !== undefined ? { leagues: league } : {}),
			},
		});
	},
});
const marketGoalsRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/goals",
	validateSearch: validateMarketGoalsSearch,
	beforeLoad: ({ search }) => {
		throw redirect({
			to: "/desk",
			search: { ...search, view: "tape", venue: "sporttery", marketGroup: "goals" },
		});
	},
});
const marketPoolRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/pool",
	validateSearch: validateMarketPoolSearch,
	beforeLoad: ({ search }) => {
		throw redirect({
			to: "/desk",
			search: { ...search, view: "pool", poolGame: "ttt14_pick9" },
		});
	},
});
const marketPool4Redirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/pool4",
	validateSearch: validateMarketPool4Search,
	beforeLoad: ({ search }) => {
		throw redirect({
			to: "/desk",
			search: { ...search, view: "pool", poolGame: "goals4" },
		});
	},
});
const betsRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/bets",
	validateSearch: validateBetsSearch,
	beforeLoad: ({ search }) => {
		throw redirect({ to: "/portfolio", search: { ...search, tab: "lifecycle" } });
	},
});
const paperAccountRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/paper-account",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/portfolio", search: { tab: "attribution", mode: "paper" } });
	},
});
const bankrollRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/bankroll",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/portfolio", search: { tab: "ledger", mode: "live" } });
	},
});
const historyRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/history",
	validateSearch: validateHistorySearch,
	beforeLoad: ({ search }) => {
		throw redirect({ to: "/portfolio", search: { ...search, tab: "history" } });
	},
});
const validationRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/validation",
	validateSearch: validateValidationSearch,
	beforeLoad: ({ search }) => {
		throw redirect({
			to: "/lab",
			search: search.runId !== undefined ? { tab: "lifecycle", runId: search.runId } : { tab: "lifecycle" },
		});
	},
});
const accuracyRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/accuracy",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/lab", search: { tab: "calibration" } });
	},
});
const reviewRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/review",
	validateSearch: validateReviewSearch,
	beforeLoad: ({ search }) => {
		throw redirect({
			to: "/lab",
			search: search.fixtureId !== undefined ? { tab: "review", fixtureId: search.fixtureId } : { tab: "review" },
		});
	},
});
const settingsRedirect = createRoute({
	getParentRoute: () => rootRoute,
	path: "/settings",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/ops", search: { tab: "sentinel" } });
	},
});

const routeTree = rootRoute.addChildren([
	indexRoute,
	deskRoute,
	fixtureResearchRoute,
	portfolioRoute,
	labRoute,
	opsRoute,
	glossaryRoute,
	todayRedirect,
	fixturesRedirect,
	marketsRedirect,
	marketHadRedirect,
	marketGoalsRedirect,
	marketPoolRedirect,
	marketPool4Redirect,
	betsRedirect,
	paperAccountRedirect,
	bankrollRedirect,
	historyRedirect,
	validationRedirect,
	accuracyRedirect,
	reviewRedirect,
	settingsRedirect,
]);

export const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
	interface Register {
		router: typeof router;
	}
}
