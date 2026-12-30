import { useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "@tanstack/react-router";
import {
	BookOpen,
	Clock,
	Crosshair,
	FlaskConical,
	PanelLeftClose,
	PanelLeftOpen,
	PanelRightClose,
	PanelRightOpen,
	Radar,
	RefreshCw,
	Search,
	ShieldAlert,
	Wallet,
} from "lucide-react";
import type { ReactNode } from "react";
import { useEffect, useState } from "react";
import { ErrorBoundary, type FallbackProps } from "react-error-boundary";
import { basketActions, useBasket } from "../lib/basket-store";
import { polymarketShadowKey, todayFixturesPrefixKey } from "../lib/query-keys";
import { type DeskSearch, sanitizeDeskSearchForView } from "../lib/route-search";
import { TABULAR_NUMS } from "../lib/ui";
import { useNow } from "../lib/use-now";
import { nextSaleStopCountdown, useWorkstation, workstationActions } from "../lib/workstation-store";
import { CaliberPill } from "./caliber-pill";
import { CommandPalette } from "./command-palette";
import { ThemeToggle } from "./theme-toggle";
import { Button, buttonVariants } from "./ui/button";
import { Drawer, DrawerContent, DrawerHeader, DrawerTitle } from "./ui/drawer";

function shellErrorSummary(error: unknown): string {
	if (error instanceof Error && error.message.trim().length > 0) {
		return error.message;
	}
	if (typeof error === "string" && error.trim().length > 0) {
		return error;
	}
	return "未知渲染错误";
}

function ShellViewFallback({ error, resetErrorBoundary }: FallbackProps) {
	return (
		<div
			role="alert"
			data-testid="shell-error-boundary"
			className="flex min-h-64 flex-col items-center justify-center gap-3 rounded-lg border border-warning/40 bg-surface-2 px-6 py-8 text-center"
		>
			<p className="text-sm font-semibold text-foreground">当前视图渲染异常</p>
			<p className="max-w-lg break-words text-xs text-muted-foreground">{shellErrorSummary(error)}</p>
			<p className="text-xs text-muted-foreground">左侧导航、顶部状态栏与右侧选注坞仍可正常使用。</p>
			<div className="flex flex-wrap items-center justify-center gap-2 pt-1">
				<Button type="button" variant="outline" size="sm" onClick={() => resetErrorBoundary()}>
					重试当前视图
				</Button>
				<Link
					to="/desk"
					search={{ view: "tape" }}
					onClick={() => resetErrorBoundary()}
					className={buttonVariants({ variant: "default", size: "sm" })}
				>
					返回作战台
				</Link>
			</div>
		</div>
	);
}

function isEditableTarget(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	const tag = target.tagName;
	return tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || target.isContentEditable;
}

interface PrimaryNavSpec {
	readonly key: "desk" | "fixture" | "portfolio" | "lab" | "ops";
	readonly label: string;
	readonly icon: typeof Radar;
}

const PRIMARY_NAV: readonly PrimaryNavSpec[] = [
	{ key: "desk", label: "作战台", icon: Radar },
	{ key: "fixture", label: "单场深研", icon: Crosshair },
	{ key: "portfolio", label: "票据与账本", icon: Wallet },
	{ key: "lab", label: "量化实验室", icon: FlaskConical },
	{ key: "ops", label: "语料与哨兵", icon: ShieldAlert },
];

function isPrimaryActive(pathname: string, key: PrimaryNavSpec["key"]): boolean {
	if (key === "desk") return pathname === "/" || pathname === "/desk" || pathname.startsWith("/desk/");
	if (key === "fixture") return pathname.startsWith("/fixtures/");
	if (key === "portfolio") return pathname === "/portfolio" || pathname.startsWith("/portfolio/");
	if (key === "lab") return pathname === "/lab" || pathname.startsWith("/lab/");
	return pathname === "/ops" || pathname.startsWith("/ops/");
}

function PrimaryNavLink({
	item,
	active,
	resolvedFixtureId,
	onMissingFixture,
	title,
	className,
	children,
}: {
	item: PrimaryNavSpec;
	active: boolean;
	resolvedFixtureId: string | null;
	onMissingFixture: () => void;
	title?: string | undefined;
	className: string;
	children: ReactNode;
}) {
	const ariaCurrent = active ? "page" : undefined;
	const titleProp = title !== undefined ? { title } : {};
	if (item.key === "fixture") {
		if (resolvedFixtureId !== null) {
			return (
				<Link
					to="/fixtures/$id"
					params={{ id: resolvedFixtureId }}
					search={{}}
					aria-current={ariaCurrent}
					{...titleProp}
					className={className}
				>
					{children}
				</Link>
			);
		}
		return (
			<Link
				to="/desk"
				search={{ view: "tape" }}
				aria-current={ariaCurrent}
				onClick={() => onMissingFixture()}
				{...titleProp}
				className={className}
			>
				{children}
			</Link>
		);
	}
	if (item.key === "desk") {
		return (
			<Link to="/desk" search={{}} aria-current={ariaCurrent} {...titleProp} className={className}>
				{children}
			</Link>
		);
	}
	if (item.key === "portfolio") {
		return (
			<Link to="/portfolio" search={{}} aria-current={ariaCurrent} {...titleProp} className={className}>
				{children}
			</Link>
		);
	}
	if (item.key === "lab") {
		return (
			<Link to="/lab" search={{}} aria-current={ariaCurrent} {...titleProp} className={className}>
				{children}
			</Link>
		);
	}
	return (
		<Link to="/ops" search={{}} aria-current={ariaCurrent} {...titleProp} className={className}>
			{children}
		</Link>
	);
}

function RailLink({
	item,
	active,
	collapsed,
	resolvedFixtureId,
	onMissingFixture,
}: {
	item: PrimaryNavSpec;
	active: boolean;
	collapsed: boolean;
	resolvedFixtureId: string | null;
	onMissingFixture: () => void;
}) {
	const Icon = item.icon;
	const baseClass = active
		? "flex items-center gap-2.5 rounded-md bg-primary px-2.5 py-2 text-sm font-medium text-primary-foreground"
		: "flex items-center gap-2.5 rounded-md px-2.5 py-2 text-sm text-muted-foreground hover:bg-muted hover:text-foreground";
	return (
		<PrimaryNavLink
			item={item}
			active={active}
			resolvedFixtureId={resolvedFixtureId}
			onMissingFixture={onMissingFixture}
			title={collapsed ? item.label : undefined}
			className={collapsed ? `${baseClass} justify-center` : baseClass}
		>
			<Icon className="size-4 shrink-0" aria-hidden="true" />
			<span className={collapsed ? "sr-only" : "truncate"}>{item.label}</span>
		</PrimaryNavLink>
	);
}

function DockPanel({
	dockInspector,
	dockSlip,
	legCount,
}: {
	dockInspector?: ReactNode;
	dockSlip?: ReactNode;
	legCount: number;
}) {
	const workstation = useWorkstation();
	const basket = useBasket();
	const focused = workstation.focusedFixture;

	return (
		<aside
			aria-label="上下文坞"
			data-testid="context-dock"
			className="hidden w-80 shrink-0 flex-col border-l border-border bg-surface-2 xl:flex"
		>
			<div role="tablist" aria-label="上下文坞页签" className="flex border-b border-border px-2 pt-2">
				<button
					type="button"
					role="tab"
					data-testid="dock-tab-inspector"
					aria-selected={workstation.dockTab === "inspector"}
					onClick={() => workstationActions.setDockTab("inspector")}
					className={
						workstation.dockTab === "inspector"
							? "border-b-2 border-primary px-3 pb-2 text-xs font-medium text-foreground"
							: "border-b-2 border-transparent px-3 pb-2 text-xs text-muted-foreground hover:text-foreground"
					}
				>
					速览
				</button>
				<button
					type="button"
					role="tab"
					data-testid="dock-tab-slip"
					aria-selected={workstation.dockTab === "slip"}
					onClick={() => workstationActions.setDockTab("slip")}
					className={
						workstation.dockTab === "slip"
							? "border-b-2 border-primary px-3 pb-2 text-xs font-medium text-foreground"
							: "border-b-2 border-transparent px-3 pb-2 text-xs text-muted-foreground hover:text-foreground"
					}
				>
					<span className={TABULAR_NUMS}>选注篮 ({legCount})</span>
				</button>
			</div>

			<div className="flex-1 overflow-y-auto p-3 text-xs">
				{workstation.dockTab === "inspector" ? (
					dockInspector ? (
						dockInspector
					) : focused ? (
						<div data-testid="dock-focused-fixture" className="space-y-2 rounded-md border border-border bg-card p-3">
							<div className="flex items-center justify-between gap-2">
								<span className={`font-mono text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
									{focused.match_code}
								</span>
								{focused.competition ? (
									<span className="rounded bg-surface-2 px-1.5 py-0.5 text-[11px] text-muted-foreground">
										{focused.competition}
									</span>
								) : null}
							</div>
							<p className="text-sm font-medium text-foreground">
								{focused.home_team} vs {focused.away_team}
							</p>
							<Link
								to="/fixtures/$id"
								params={{ id: String(focused.fixture_id) }}
								search={{}}
								className="inline-flex items-center rounded border border-border bg-surface-2 px-2.5 py-1 text-xs font-medium text-foreground hover:bg-muted"
							>
								打开五联深研 →
							</Link>
						</div>
					) : (
						<p className="rounded-md border border-dashed border-border p-3 leading-relaxed text-muted-foreground">
							在作战台用 <kbd className="rounded border border-border px-1">j</kbd> /{" "}
							<kbd className="rounded border border-border px-1">k</kbd> 移动焦点，即可在此零跳转速览单场摘要。
						</p>
					)
				) : dockSlip ? (
					dockSlip
				) : (
					<div data-testid="dock-slip-summary" className="space-y-3">
						<div className="flex items-center justify-between text-muted-foreground">
							<span>当前账本视角</span>
							<span className="rounded border border-border bg-card px-1.5 py-0.5 font-medium text-foreground">
								{basket.mode === "live" ? "真金实盘" : "纸面模拟"}
							</span>
						</div>
						{legCount === 0 ? (
							<p className="rounded-md border border-dashed border-border p-3 text-muted-foreground">
								选注篮为空。点击任一盘面赔率按钮即可加入草稿。
							</p>
						) : (
							<ul className="space-y-1.5">
								{basket.hadLegs.map((leg) => (
									<li key={leg.request_id} className="rounded-md border border-border bg-card p-2">
										<div className="flex items-center justify-between gap-2">
											<span className="font-mono text-[11px] text-muted-foreground">{leg.match_code}</span>
											<span className={`font-mono font-medium ${TABULAR_NUMS}`}>@{leg.odds.toFixed(2)}</span>
										</div>
										<p className="mt-0.5 truncate text-foreground">
											{leg.home_team} vs {leg.away_team} · {leg.selection}
										</p>
									</li>
								))}
								{basket.hhadLegs.map((leg) => (
									<li key={leg.request_id} className="rounded-md border border-border bg-card p-2">
										<div className="flex items-center justify-between gap-2">
											<span className="font-mono text-[11px] text-muted-foreground">{leg.match_code}</span>
											<span className={`font-mono font-medium ${TABULAR_NUMS}`}>@{leg.odds.toFixed(2)}</span>
										</div>
										<p className="mt-0.5 truncate text-foreground">
											{leg.home_team} vs {leg.away_team} · {leg.label}
										</p>
									</li>
								))}
								{basket.goalsLegs.map((leg) => (
									<li key={leg.request_id} className="rounded-md border border-border bg-card p-2">
										<div className="flex items-center justify-between gap-2">
											<span className="font-mono text-[11px] text-muted-foreground">{leg.match_code}</span>
											<span className={`font-mono font-medium ${TABULAR_NUMS}`}>@{leg.odds.toFixed(2)}</span>
										</div>
										<p className="mt-0.5 truncate text-foreground">
											{leg.home_team} vs {leg.away_team} · {leg.label}
										</p>
									</li>
								))}
							</ul>
						)}
						<Link
							to="/portfolio"
							search={{ tab: "lifecycle" }}
							className="block w-full rounded-md bg-primary px-3 py-1.5 text-center text-xs font-medium text-primary-foreground hover:opacity-90"
						>
							前往票据与账本锁单
						</Link>
					</div>
				)}
			</div>
		</aside>
	);
}

export function AppShell({
	title,
	caliber,
	dockInspector,
	dockSlip,
	onExitAsOf,
	children,
}: {
	title: string;
	caliber?: string;
	dockInspector?: ReactNode;
	dockSlip?: ReactNode;
	onExitAsOf?: (() => void) | undefined;
	children: ReactNode;
}) {
	const location = useLocation();
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const workstation = useWorkstation();
	const basket = useBasket();
	const now = useNow();
	const [cmdOpen, setCmdOpen] = useState(false);
	const [mobileDockOpen, setMobileDockOpen] = useState(false);
	const [fixtureNavNotice, setFixtureNavNotice] = useState<string | null>(null);

	const wideWorkspaceKey =
		location.pathname === "/ops" || location.pathname.startsWith("/ops/")
			? "ops"
			: location.pathname === "/lab" || location.pathname.startsWith("/lab/")
				? "lab"
				: null;
	const [wideDockOverride, setWideDockOverride] = useState<{ workspace: "ops" | "lab"; open: boolean } | null>(null);
	const effectiveDockOpen =
		wideWorkspaceKey !== null
			? wideDockOverride?.workspace === wideWorkspaceKey
				? wideDockOverride.open
				: false
			: workstation.dockOpen;

	function toggleEffectiveDock() {
		if (wideWorkspaceKey !== null) {
			setWideDockOverride((prev) => ({
				workspace: wideWorkspaceKey,
				open: prev?.workspace === wideWorkspaceKey ? !prev.open : true,
			}));
			return;
		}
		workstationActions.toggleDock();
	}

	const resolvedFixtureId = (() => {
		if (workstation.lastFixtureId !== null) return workstation.lastFixtureId;
		if (workstation.focusedFixture !== null) return String(workstation.focusedFixture.fixture_id);
		const cached = queryClient.getQueriesData<
			ReadonlyArray<{ fixture_id: number; home_goals?: number | null; result_void?: boolean | null }>
		>({ queryKey: todayFixturesPrefixKey });
		let fallbackFirst: string | null = null;
		for (const [, rows] of cached) {
			if (!Array.isArray(rows)) continue;
			for (const row of rows) {
				if (typeof row?.fixture_id !== "number" || row.fixture_id <= 0) continue;
				if (fallbackFirst === null) fallbackFirst = String(row.fixture_id);
				if ((row.home_goals === null || row.home_goals === undefined) && row.result_void !== true) {
					return String(row.fixture_id);
				}
			}
		}
		return fallbackFirst;
	})();

	const saleStop = nextSaleStopCountdown(now, workstation.nearestSaleStopMs);
	const legCount = basket.hadLegs.length + basket.goalsLegs.length + basket.hhadLegs.length;
	const activeAsOf = workstation.activeAsOf;
	const syncAgeSec =
		workstation.lastBoardSyncedAtMs !== null
			? Math.max(0, Math.floor((now - workstation.lastBoardSyncedAtMs) / 1000))
			: null;
	const saleStopWindowUrgent =
		workstation.nearestSaleStopMs !== null &&
		workstation.nearestSaleStopMs > now &&
		workstation.nearestSaleStopMs - now <= 90 * 60_000;

	function triggerManualRefresh() {
		if (activeAsOf) return;
		void queryClient.invalidateQueries({ queryKey: todayFixturesPrefixKey });
		void queryClient.invalidateQueries({ queryKey: ["fixture-research"] });
		void queryClient.invalidateQueries({ queryKey: ["goals-market"] });
		void queryClient.invalidateQueries({ queryKey: polymarketShadowKey });
	}

	function handleExitAsOf() {
		if (onExitAsOf) {
			onExitAsOf();
			return;
		}
		workstationActions.setActiveAsOf(null);
		if (workstation.lastDeskSearch !== null) {
			const raw = Object.fromEntries(
				Object.entries(workstation.lastDeskSearch).filter(([key]) => key !== "asOf"),
			) as DeskSearch;
			workstationActions.setLastDeskSearch({ ...sanitizeDeskSearchForView(raw) });
		}
		if (location.pathname === "/desk") {
			void navigate({
				to: "/desk",
				search: (prev) => {
					const raw = { ...(prev as Record<string, unknown>) };
					delete raw["asOf"];
					return sanitizeDeskSearchForView(raw as DeskSearch);
				},
			});
		}
	}

	useEffect(() => {
		function onKeyDown(event: KeyboardEvent) {
			if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
				event.preventDefault();
				setCmdOpen((prev) => !prev);
				return;
			}
			if (cmdOpen || isEditableTarget(event.target)) return;
			if (event.key === "/" && !event.metaKey && !event.ctrlKey && !event.altKey) {
				event.preventDefault();
				setCmdOpen(true);
			} else if (event.key.toLowerCase() === "b" && !event.metaKey && !event.ctrlKey && !event.altKey) {
				event.preventDefault();
				if (wideWorkspaceKey !== null) {
					setWideDockOverride((prev) => ({
						workspace: wideWorkspaceKey,
						open: prev?.workspace === wideWorkspaceKey ? !prev.open : true,
					}));
				} else {
					workstationActions.toggleDock();
				}
			} else if (event.key.toLowerCase() === "r" && !event.metaKey && !event.ctrlKey && !event.altKey && !activeAsOf) {
				event.preventDefault();
				void queryClient.invalidateQueries({ queryKey: todayFixturesPrefixKey });
				void queryClient.invalidateQueries({ queryKey: ["fixture-research"] });
				void queryClient.invalidateQueries({ queryKey: ["goals-market"] });
				void queryClient.invalidateQueries({ queryKey: polymarketShadowKey });
			}
		}
		window.addEventListener("keydown", onKeyDown);
		return () => window.removeEventListener("keydown", onKeyDown);
	}, [activeAsOf, cmdOpen, queryClient, wideWorkspaceKey]);

	return (
		<div className="flex min-h-screen bg-surface-0 text-foreground">
			{/* Desktop collapsible 4+1 navigation rail */}
			<aside
				data-testid="nav-rail"
				data-collapsed={workstation.railCollapsed ? "true" : "false"}
				className={`hidden shrink-0 flex-col border-r border-border bg-surface-0 lg:flex ${
					workstation.railCollapsed ? "w-14" : "w-48"
				}`}
			>
				<div className="flex h-12 items-center justify-between border-b border-border px-3">
					<Link
						to="/desk"
						search={{}}
						className={workstation.railCollapsed ? "sr-only" : "text-sm font-semibold tracking-tight text-foreground"}
					>
						GoalX v3
					</Link>
					<button
						type="button"
						data-testid="rail-toggle"
						aria-label={workstation.railCollapsed ? "展开导航轨" : "折叠导航轨"}
						onClick={() => workstationActions.toggleRail()}
						className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
					>
						{workstation.railCollapsed ? (
							<PanelLeftOpen className="size-4" aria-hidden="true" />
						) : (
							<PanelLeftClose className="size-4" aria-hidden="true" />
						)}
					</button>
				</div>

				<nav aria-label="主导航" className="flex flex-1 flex-col gap-1 p-2">
					{PRIMARY_NAV.map((item) => (
						<RailLink
							key={item.key}
							item={item}
							active={isPrimaryActive(location.pathname, item.key)}
							collapsed={workstation.railCollapsed}
							resolvedFixtureId={resolvedFixtureId}
							onMissingFixture={() => setFixtureNavNotice("当前暂无已选场次，请在作战台点击任意场次进入单场深研。")}
						/>
					))}
				</nav>

				<div className="border-t border-border p-2">
					<nav aria-label="次级导航" className="flex flex-col gap-1">
						<Link
							to="/glossary"
							search={{}}
							aria-current={location.pathname === "/glossary" ? "page" : undefined}
							title={workstation.railCollapsed ? "词典" : undefined}
							className={
								location.pathname === "/glossary"
									? `flex items-center gap-2.5 rounded-md bg-primary px-2.5 py-1.5 text-xs font-medium text-primary-foreground${
											workstation.railCollapsed ? " justify-center" : ""
										}`
									: `flex items-center gap-2.5 rounded-md px-2.5 py-1.5 text-xs text-muted-foreground hover:bg-muted hover:text-foreground${
											workstation.railCollapsed ? " justify-center" : ""
										}`
							}
						>
							<BookOpen className="size-3.5 shrink-0" aria-hidden="true" />
							<span className={workstation.railCollapsed ? "sr-only" : ""}>词典</span>
						</Link>
					</nav>
				</div>
			</aside>

			<div className="flex min-w-0 flex-1 flex-col">
				{/* Global Status Bar */}
				<header className="sticky top-0 z-30 border-b border-border bg-surface-2/95 backdrop-blur-xs">
					<div className="flex min-h-12 flex-wrap items-center justify-between gap-2 px-4 py-1.5">
						<div className="flex min-w-0 items-center gap-2">
							<h1 className="truncate text-base font-semibold tracking-tight text-foreground">GoalX · {title}</h1>
							{caliber ? <CaliberPill text={caliber} /> : null}
						</div>

						<div className="hidden items-center gap-2 text-xs md:flex">
							<Link
								to="/ops"
								search={{ tab: "sentinel" }}
								data-testid="status-bar-sentinel"
								data-status={workstation.sentinelSummary.status}
								className={`inline-flex items-center gap-1.5 rounded-full border border-border bg-card px-2.5 py-0.5 hover:text-foreground ${
									workstation.sentinelSummary.status === "alert"
										? "text-destructive"
										: workstation.sentinelSummary.status === "degraded"
											? "text-warning"
											: "text-muted-foreground"
								}`}
							>
								<span
									className={`size-1.5 rounded-full ${
										workstation.sentinelSummary.status === "healthy"
											? "bg-success"
											: workstation.sentinelSummary.status === "alert"
												? "bg-destructive"
												: workstation.sentinelSummary.status === "degraded"
													? "bg-warning"
													: "bg-muted-foreground/50"
									}`}
									aria-hidden="true"
								/>
								<span>{workstation.sentinelSummary.headline}</span>
							</Link>
							<span
								data-testid="status-bar-salestop"
								className={`inline-flex items-center gap-1 rounded-full border border-border bg-card px-2.5 py-0.5 ${TABULAR_NUMS} ${
									saleStop.urgent ? "text-warning" : "text-muted-foreground"
								}`}
							>
								<Clock className="size-3" aria-hidden="true" />
								<span>{saleStop.label}</span>
							</span>
							{syncAgeSec !== null ? (
								<button
									type="button"
									data-testid="status-bar-heartbeat"
									disabled={Boolean(activeAsOf)}
									title={activeAsOf ? "PIT 回放态已暂停刷新" : "点击或按 r 立即刷新"}
									onClick={triggerManualRefresh}
									className={`inline-flex items-center gap-1 rounded-full border border-border bg-card px-2.5 py-0.5 text-muted-foreground hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60 ${TABULAR_NUMS}`}
								>
									<RefreshCw className="size-3" aria-hidden="true" />
									<span>{syncAgeSec < 60 ? `同步 ${syncAgeSec}s 前` : `同步 ${Math.floor(syncAgeSec / 60)}m 前`}</span>
								</button>
							) : null}
							<button
								type="button"
								data-testid="status-bar-auto-poll"
								aria-pressed={workstation.autoPoll30s}
								disabled={Boolean(activeAsOf)}
								onClick={() => workstationActions.setAutoPoll30s(!workstation.autoPoll30s)}
								title={
									activeAsOf
										? "PIT 回放态已暂停轮询"
										: saleStopWindowUrgent
											? "临近停售（<90m），建议开启 30s 盘面轮询"
											: "切换 30s 自动轮询"
								}
								className={
									workstation.autoPoll30s && !activeAsOf
										? "inline-flex items-center gap-1 rounded-full border border-primary bg-primary px-2.5 py-0.5 font-medium text-primary-foreground"
										: saleStopWindowUrgent && !activeAsOf
											? "inline-flex items-center gap-1 rounded-full border border-warning bg-warning/10 px-2.5 py-0.5 font-medium text-warning hover:bg-warning/20"
											: "inline-flex items-center gap-1 rounded-full border border-border bg-card px-2.5 py-0.5 text-muted-foreground hover:text-foreground disabled:cursor-not-allowed disabled:opacity-60"
								}
							>
								<span>{activeAsOf ? "轮询已暂停" : workstation.autoPoll30s ? "30s 轮询中" : "30s 自动轮询"}</span>
							</button>
							{workstation.activePoolSummary ? (
								<Link
									to="/desk"
									search={{ view: "pool" }}
									data-testid="status-bar-pool"
									className={`inline-flex items-center gap-1 rounded-full border border-border bg-card px-2.5 py-0.5 text-muted-foreground hover:text-foreground ${TABULAR_NUMS}`}
								>
									<span>
										{workstation.activePoolSummary.gameLabel} {workstation.activePoolSummary.periodNo}
									</span>
									{typeof workstation.activePoolSummary.rolloverCny === "number" &&
									workstation.activePoolSummary.rolloverCny > 0 ? (
										<span className="rounded bg-warning/15 px-1 text-[10px] font-medium text-warning">滚存</span>
									) : null}
								</Link>
							) : workstation.poolLoaded ? (
								<Link
									to="/desk"
									search={{ view: "pool" }}
									data-testid="status-bar-pool-closed"
									className="inline-flex items-center rounded-full border border-border bg-card px-2.5 py-0.5 text-muted-foreground hover:text-foreground"
								>
									彩池休市
								</Link>
							) : null}
						</div>

						<div className="flex items-center gap-1.5">
							<button
								type="button"
								data-testid="cmdk-trigger"
								aria-label="打开命令面板"
								onClick={() => setCmdOpen(true)}
								className="inline-flex items-center gap-1.5 rounded-md border border-border bg-card px-2 py-1 text-xs text-muted-foreground hover:text-foreground"
							>
								<Search className="size-3.5" aria-hidden="true" />
								<span className="hidden sm:inline">命令</span>
								<kbd className="hidden rounded border border-border bg-surface-0 px-1 text-[11px] sm:inline">⌘K</kbd>
							</button>
							<button
								type="button"
								data-testid="global-mode-toggle"
								aria-pressed={basket.mode === "live"}
								onClick={() => {
									const nextMode = basket.mode === "live" ? "paper" : "live";
									basketActions.setMode(nextMode);
									if (location.pathname === "/portfolio") {
										void navigate({
											to: "/portfolio",
											search: (prev) => {
												const next = { ...(prev as Record<string, unknown>) };
												delete next["mode"];
												return next;
											},
											replace: true,
										});
									}
								}}
								className={
									basket.mode === "live"
										? "rounded-md border border-warning bg-card px-2 py-1 text-xs font-medium text-warning"
										: "rounded-md border border-border bg-card px-2 py-1 text-xs font-medium text-foreground hover:bg-muted"
								}
							>
								{basket.mode === "live" ? "真金实盘" : "纸面模拟"}
							</button>
							<button
								type="button"
								data-testid="dock-toggle"
								aria-label={effectiveDockOpen ? "收起上下文坞" : "展开上下文坞"}
								onClick={toggleEffectiveDock}
								className="hidden rounded-md border border-border bg-card p-1 text-muted-foreground hover:text-foreground xl:inline-flex"
							>
								{effectiveDockOpen ? (
									<PanelRightClose className="size-4" aria-hidden="true" />
								) : (
									<PanelRightOpen className="size-4" aria-hidden="true" />
								)}
							</button>
							<ThemeToggle />
						</div>
					</div>
					{activeAsOf ? (
						<div
							data-testid="pit-replay-banner"
							role="status"
							className="flex flex-wrap items-center justify-between gap-2 border-t border-warning/40 bg-warning/15 px-4 py-1.5 text-xs text-foreground"
						>
							<span className={TABULAR_NUMS}>
								<strong>PIT 历史回放态</strong> · 当前盘面冻结于{" "}
								<span className="font-mono">
									{new Date(activeAsOf).toLocaleString("zh-CN", {
										timeZone: "Asia/Shanghai",
										year: "numeric",
										month: "2-digit",
										day: "2-digit",
										hour: "2-digit",
										minute: "2-digit",
										hour12: false,
									})}{" "}
									CST
								</span>
								（严格无未来泄漏，实盘与纸面建注已硬性锁定）
							</span>
							<button
								type="button"
								data-testid="pit-replay-exit"
								onClick={handleExitAsOf}
								className="rounded border border-warning/60 bg-card px-2 py-0.5 font-medium text-foreground hover:bg-muted"
							>
								退出回放回到实时
							</button>
						</div>
					) : null}
				</header>

				<div className="flex min-h-0 flex-1">
					<main className="mx-auto w-full max-w-[1680px] min-w-0 flex-1 px-4 py-4 pb-20 lg:px-6 lg:pb-6">
						{fixtureNavNotice ? (
							<div
								role="status"
								data-testid="fixture-nav-fallback-notice"
								className="mb-3 flex items-center justify-between rounded-md border border-border bg-surface-1 px-3 py-2 text-xs text-foreground"
							>
								<span>{fixtureNavNotice}</span>
								<button
									type="button"
									onClick={() => setFixtureNavNotice(null)}
									className="ml-2 text-muted-foreground hover:text-foreground"
								>
									知道了
								</button>
							</div>
						) : null}
						<ErrorBoundary
							resetKeys={[location.pathname, location.searchStr ?? JSON.stringify(location.search)]}
							fallbackRender={(props) => <ShellViewFallback {...props} />}
						>
							{children}
						</ErrorBoundary>
					</main>
					{effectiveDockOpen ? (
						<DockPanel dockInspector={dockInspector} dockSlip={dockSlip} legCount={legCount} />
					) : null}
				</div>
			</div>

			{/* Mobile bottom bar (<lg) */}
			<nav
				aria-label="移动端导航"
				className="fixed inset-x-0 bottom-0 z-30 flex items-center justify-around border-t border-border bg-surface-2 px-1 py-1.5 lg:hidden"
			>
				{PRIMARY_NAV.map((item) => {
					const active = isPrimaryActive(location.pathname, item.key);
					const Icon = item.icon;
					const cls = active
						? "flex min-w-0 flex-1 flex-col items-center gap-0.5 rounded px-1 py-0.5 text-[11px] font-medium text-foreground"
						: "flex min-w-0 flex-1 flex-col items-center gap-0.5 rounded px-1 py-0.5 text-[11px] text-muted-foreground";
					return (
						<PrimaryNavLink
							key={item.key}
							item={item}
							active={active}
							resolvedFixtureId={resolvedFixtureId}
							onMissingFixture={() => setFixtureNavNotice("当前暂无已选场次，请在作战台点击任意场次进入单场深研。")}
							className={cls}
						>
							<Icon className="size-4" aria-hidden="true" />
							<span className="truncate">{item.label.slice(0, 2)}</span>
						</PrimaryNavLink>
					);
				})}
			</nav>

			<CommandPalette open={cmdOpen} onClose={() => setCmdOpen(false)} />
			{dockSlip ? (
				<>
					<button
						type="button"
						data-testid="mobile-slip-dock-trigger"
						aria-label={`打开选注坞 (${legCount})`}
						onClick={() => setMobileDockOpen(true)}
						className={`fixed right-3 bottom-16 z-30 inline-flex items-center gap-1.5 rounded-full border border-primary bg-primary px-3 py-2 text-xs font-medium text-primary-foreground shadow-sm xl:hidden ${TABULAR_NUMS}`}
					>
						<span>选注坞</span>
						<span className="rounded-full bg-primary-foreground/20 px-1.5 py-0.5 font-mono text-[11px]">
							{legCount}
						</span>
					</button>
					<Drawer open={mobileDockOpen} onOpenChange={setMobileDockOpen}>
						<DrawerContent className="mx-auto max-w-md bg-surface-1 xl:hidden">
							<DrawerHeader className="border-b border-border pb-2">
								<DrawerTitle className="text-sm">统一选注坞 ({legCount})</DrawerTitle>
							</DrawerHeader>
							<div className="max-h-[75vh] overflow-y-auto p-3">{dockSlip}</div>
						</DrawerContent>
					</Drawer>
				</>
			) : null}
		</div>
	);
}

/**
 * Renders inside AppShell when standalone, or bare when embedded inside a
 * Workstation v3 4+1 container page (prevents duplicate header/main/h1 landmarks).
 */
export function PageFrame({
	title,
	embedded = false,
	caliber,
	dockSlip,
	children,
}: {
	title: string;
	embedded?: boolean;
	caliber?: string;
	dockSlip?: ReactNode;
	children: ReactNode;
}) {
	if (embedded) return <>{children}</>;
	return (
		<AppShell
			title={title}
			{...(caliber !== undefined ? { caliber } : {})}
			{...(dockSlip !== undefined ? { dockSlip } : {})}
		>
			{children}
		</AppShell>
	);
}
