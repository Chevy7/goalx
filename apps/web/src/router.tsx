import { createRootRoute, createRoute, createRouter, Outlet, redirect } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { ErrorBoundary } from "react-error-boundary";
import {
	validateBetsSearch,
	validateEmptySearch,
	validateFixtureDetailSearch,
	validateFixturesSearch,
	validateGlossarySearch,
	validateHistorySearch,
	validateMarketGoalsSearch,
	validateMarketHadSearch,
	validateMarketPool4Search,
	validateMarketPoolSearch,
	validateReviewSearch,
	validateValidationSearch,
} from "./lib/route-search";

const OverviewPage = lazy(() => import("./pages/overview-page").then((m) => ({ default: m.OverviewPage })));
const FixturesPage = lazy(() => import("./pages/fixtures-page").then((m) => ({ default: m.FixturesPage })));
const FixtureResearchPage = lazy(() =>
	import("./pages/fixture-research-page").then((m) => ({ default: m.FixtureResearchPage })),
);
const MarketHadPage = lazy(() => import("./pages/market-had-page").then((m) => ({ default: m.MarketHadPage })));
const MarketGoalsPage = lazy(() => import("./pages/market-goals-page").then((m) => ({ default: m.MarketGoalsPage })));
const MarketPoolPage = lazy(() => import("./pages/market-pool-page").then((m) => ({ default: m.MarketPoolPage })));
const MarketPool4Page = lazy(() => import("./pages/market-pool4-page").then((m) => ({ default: m.MarketPool4Page })));
const HistoryPage = lazy(() => import("./pages/history-page").then((m) => ({ default: m.HistoryPage })));
const GlossaryPage = lazy(() => import("./pages/glossary-page").then((m) => ({ default: m.GlossaryPage })));
const ReviewPage = lazy(() => import("./pages/review-page").then((m) => ({ default: m.ReviewPage })));
const BetsPage = lazy(() => import("./pages/bets-page").then((m) => ({ default: m.BetsPage })));
const BankrollPage = lazy(() => import("./pages/bankroll-page").then((m) => ({ default: m.BankrollPage })));
const AccuracyPage = lazy(() => import("./pages/accuracy-page").then((m) => ({ default: m.AccuracyPage })));
const PaperAccountPage = lazy(() =>
	import("./pages/paper-account-page").then((m) => ({ default: m.PaperAccountPage })),
);
const ValidationPage = lazy(() => import("./pages/validation-page").then((m) => ({ default: m.ValidationPage })));
const StubPage = lazy(() => import("./pages/stub-page").then((m) => ({ default: m.StubPage })));

function RootLayout() {
	return (
		<ErrorBoundary fallback={<p role="alert">Something went wrong. Reload the page to retry.</p>}>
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

const indexRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/",
	validateSearch: validateEmptySearch,
	component: OverviewPage,
});
const fixturesRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/fixtures",
	validateSearch: validateFixturesSearch,
	component: FixturesPage,
});
const fixtureResearchRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/fixtures/$id",
	validateSearch: validateFixtureDetailSearch,
	component: FixtureResearchPage,
});
const todayRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/today",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/fixtures" });
	},
});
const marketsRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets",
	validateSearch: validateEmptySearch,
	beforeLoad: () => {
		throw redirect({ to: "/markets/had" });
	},
});
const marketHadRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/had",
	validateSearch: validateMarketHadSearch,
	component: MarketHadPage,
});
const marketGoalsRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/goals",
	validateSearch: validateMarketGoalsSearch,
	component: MarketGoalsPage,
});
const marketPoolRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/pool",
	validateSearch: validateMarketPoolSearch,
	component: MarketPoolPage,
});
const marketPool4Route = createRoute({
	getParentRoute: () => rootRoute,
	path: "/markets/pool4",
	validateSearch: validateMarketPool4Search,
	component: MarketPool4Page,
});
const historyRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/history",
	validateSearch: validateHistorySearch,
	component: HistoryPage,
});
const glossaryRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/glossary",
	validateSearch: validateGlossarySearch,
	component: GlossaryPage,
});
const reviewRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/review",
	validateSearch: validateReviewSearch,
	component: ReviewPage,
});
const betsRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/bets",
	validateSearch: validateBetsSearch,
	component: BetsPage,
});
const bankrollRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/bankroll",
	validateSearch: validateEmptySearch,
	component: BankrollPage,
});
const accuracyRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/accuracy",
	validateSearch: validateEmptySearch,
	component: AccuracyPage,
});
const paperAccountRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/paper-account",
	validateSearch: validateEmptySearch,
	component: PaperAccountPage,
});
const validationRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/validation",
	validateSearch: validateValidationSearch,
	component: ValidationPage,
});
const settingsRoute = createRoute({
	getParentRoute: () => rootRoute,
	path: "/settings",
	validateSearch: validateEmptySearch,
	component: () => <StubPage title="设置" message="设置页将集中参数与数据源健康管理。" hint="随 M4 上线。" />,
});

const routeTree = rootRoute.addChildren([
	indexRoute,
	fixturesRoute,
	fixtureResearchRoute,
	todayRoute,
	marketsRoute,
	marketHadRoute,
	marketGoalsRoute,
	marketPoolRoute,
	marketPool4Route,
	historyRoute,
	glossaryRoute,
	reviewRoute,
	betsRoute,
	bankrollRoute,
	paperAccountRoute,
	accuracyRoute,
	validationRoute,
	settingsRoute,
]);

export const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
	interface Register {
		router: typeof router;
	}
}
