import { useSyncExternalStore } from "react";

/**
 * Workstation v3 shell state (UX-1 / UX-2): collapsible 4+1 rail,
 * persistent right dual-mode context dock, last researched fixture id,
 * and keyboard-focused fixture summary for zero-reload inspector updates.
 */

const STORAGE_KEY = "goalx:workstation";
const SHANGHAI_OFFSET_MS = 8 * 3_600_000;
const SALE_OPEN_HOUR_CST = 11;
const SALE_OPEN_MINUTE_CST = 30;
const SALE_STOP_HOUR_CST = 22;
const URGENT_WINDOW_MS = 30 * 60_000;

export type DockTab = "inspector" | "slip";

export interface FocusedFixtureSummary {
	readonly fixture_id: number;
	readonly match_code: string;
	readonly home_team: string;
	readonly away_team: string;
	readonly competition?: string;
	readonly kickoff_utc?: string;
}

export type SentinelStatus = "pending" | "healthy" | "degraded" | "alert";

export interface SentinelSummary {
	readonly status: SentinelStatus;
	readonly headline: string;
	readonly pendingAdjudications: number | null;
}

export interface ActivePoolSummary {
	readonly periodNo: string;
	readonly gameLabel: string;
	readonly rolloverCny?: number | null;
}

export interface WorkstationState {
	readonly railCollapsed: boolean;
	readonly dockOpen: boolean;
	readonly dockTab: DockTab;
	readonly lastFixtureId: string | null;
	readonly focusedFixture: FocusedFixtureSummary | null;
	readonly sentinelSummary: SentinelSummary;
	readonly activePoolSummary: ActivePoolSummary | null;
	readonly poolLoaded: boolean;
	readonly lastDeskSearch: Record<string, unknown> | null;
	readonly lastBoardSyncedAtMs: number | null;
	readonly autoPoll30s: boolean;
	readonly nearestSaleStopMs: number | null;
	readonly activeAsOf: string | null;
}

const DEFAULT_SENTINEL: SentinelSummary = {
	status: "pending",
	headline: "哨兵待接",
	pendingAdjudications: null,
};

const DEFAULT_STATE: WorkstationState = {
	railCollapsed: false,
	dockOpen: true,
	dockTab: "inspector",
	lastFixtureId: null,
	focusedFixture: null,
	sentinelSummary: DEFAULT_SENTINEL,
	activePoolSummary: null,
	poolLoaded: false,
	lastDeskSearch: null,
	lastBoardSyncedAtMs: null,
	autoPoll30s: false,
	nearestSaleStopMs: null,
	activeAsOf: null,
};

function isValidFixtureSummary(raw: unknown): raw is FocusedFixtureSummary {
	if (typeof raw !== "object" || raw === null) return false;
	const candidate = raw as Record<string, unknown>;
	return (
		typeof candidate["fixture_id"] === "number" &&
		Number.isSafeInteger(candidate["fixture_id"]) &&
		candidate["fixture_id"] > 0 &&
		typeof candidate["match_code"] === "string" &&
		typeof candidate["home_team"] === "string" &&
		typeof candidate["away_team"] === "string"
	);
}

function loadInitial(storageKey: string): WorkstationState {
	try {
		const raw = globalThis.localStorage?.getItem(storageKey);
		if (!raw) return DEFAULT_STATE;
		const parsed: unknown = JSON.parse(raw);
		if (typeof parsed !== "object" || parsed === null) return DEFAULT_STATE;
		const obj = parsed as Partial<WorkstationState>;
		return {
			railCollapsed: obj.railCollapsed === true,
			dockOpen: obj.dockOpen !== false,
			dockTab: obj.dockTab === "slip" ? "slip" : "inspector",
			lastFixtureId:
				typeof obj.lastFixtureId === "string" && /^[1-9]\d*$/u.test(obj.lastFixtureId) ? obj.lastFixtureId : null,
			focusedFixture: isValidFixtureSummary(obj.focusedFixture) ? obj.focusedFixture : null,
			sentinelSummary: DEFAULT_SENTINEL,
			activePoolSummary: null,
			poolLoaded: false,
			lastDeskSearch: null,
			lastBoardSyncedAtMs: null,
			autoPoll30s: obj.autoPoll30s === true,
			nearestSaleStopMs: null,
			activeAsOf: null,
		};
	} catch {
		return DEFAULT_STATE;
	}
}

export function createWorkstationStore(storageKey = STORAGE_KEY) {
	let state: WorkstationState = loadInitial(storageKey);
	const listeners = new Set<() => void>();

	function commit(next: WorkstationState, persist = true): void {
		state = next;
		if (persist) {
			try {
				const {
					sentinelSummary: _omit,
					activePoolSummary: _omitPool,
					poolLoaded: _omitPoolLoaded,
					lastBoardSyncedAtMs: _omitSync,
					nearestSaleStopMs: _omitStop,
					activeAsOf: _omitAsOf,
					...persisted
				} = next;
				globalThis.localStorage?.setItem(storageKey, JSON.stringify(persisted));
			} catch {
				// Ignore storage failures (private mode / quota).
			}
		}
		for (const notify of listeners) notify();
	}

	return {
		subscribe(listener: () => void): () => void {
			listeners.add(listener);
			return () => {
				listeners.delete(listener);
			};
		},
		getSnapshot(): WorkstationState {
			return state;
		},
		setRailCollapsed(railCollapsed: boolean): void {
			if (state.railCollapsed === railCollapsed) return;
			commit({ ...state, railCollapsed });
		},
		toggleRail(): void {
			commit({ ...state, railCollapsed: !state.railCollapsed });
		},
		setDockOpen(dockOpen: boolean): void {
			if (state.dockOpen === dockOpen) return;
			commit({ ...state, dockOpen });
		},
		toggleDock(): void {
			commit({ ...state, dockOpen: !state.dockOpen });
		},
		setDockTab(dockTab: DockTab): void {
			if (state.dockTab === dockTab && state.dockOpen) return;
			commit({ ...state, dockTab, dockOpen: true });
		},
		setLastFixtureId(id: string | null): void {
			if (id === null) {
				if (state.lastFixtureId === null) return;
				commit({ ...state, lastFixtureId: null });
				return;
			}
			if (!/^[1-9]\d*$/u.test(id) || state.lastFixtureId === id) return;
			commit({ ...state, lastFixtureId: id });
		},
		setFocusedFixture(focusedFixture: FocusedFixtureSummary | null): void {
			const prev = state.focusedFixture;
			if (
				prev === focusedFixture ||
				(prev !== null &&
					focusedFixture !== null &&
					prev.fixture_id === focusedFixture.fixture_id &&
					prev.match_code === focusedFixture.match_code &&
					prev.home_team === focusedFixture.home_team &&
					prev.away_team === focusedFixture.away_team &&
					prev.competition === focusedFixture.competition &&
					prev.kickoff_utc === focusedFixture.kickoff_utc)
			) {
				return;
			}
			commit({ ...state, focusedFixture });
		},
		setSentinelSummary(sentinelSummary: SentinelSummary): void {
			const prev = state.sentinelSummary;
			if (
				prev.status === sentinelSummary.status &&
				prev.headline === sentinelSummary.headline &&
				prev.pendingAdjudications === sentinelSummary.pendingAdjudications
			) {
				return;
			}
			commit({ ...state, sentinelSummary }, false);
		},
		setActivePoolSummary(activePoolSummary: ActivePoolSummary | null, poolLoaded = true): void {
			const prev = state.activePoolSummary;
			if (
				state.poolLoaded === poolLoaded &&
				(prev === activePoolSummary ||
					(prev !== null &&
						activePoolSummary !== null &&
						prev.periodNo === activePoolSummary.periodNo &&
						prev.gameLabel === activePoolSummary.gameLabel &&
						prev.rolloverCny === activePoolSummary.rolloverCny))
			) {
				return;
			}
			commit({ ...state, activePoolSummary, poolLoaded }, false);
		},
		setLastDeskSearch(lastDeskSearch: Record<string, unknown> | null): void {
			commit({ ...state, lastDeskSearch });
		},
		setBoardSyncTelemetry(syncedAtMs: number | null, nearestSaleStopMs: number | null): void {
			if (state.lastBoardSyncedAtMs === syncedAtMs && state.nearestSaleStopMs === nearestSaleStopMs) return;
			commit({ ...state, lastBoardSyncedAtMs: syncedAtMs, nearestSaleStopMs }, false);
		},
		setAutoPoll30s(autoPoll30s: boolean): void {
			if (state.autoPoll30s === autoPoll30s) return;
			commit({ ...state, autoPoll30s });
		},
		setActiveAsOf(activeAsOf: string | null): void {
			if (state.activeAsOf === activeAsOf) return;
			commit({ ...state, activeAsOf }, false);
		},
		reset(): void {
			state = DEFAULT_STATE;
			try {
				globalThis.localStorage?.removeItem(storageKey);
			} catch {
				// Ignore storage failures.
			}
			for (const notify of listeners) notify();
		},
	};
}

export const workstationStore = createWorkstationStore();

export function useWorkstation(): WorkstationState {
	return useSyncExternalStore(workstationStore.subscribe, workstationStore.getSnapshot, () => DEFAULT_STATE);
}

export interface TapeNavigator {
	move: (delta: 1 | -1) => boolean;
	openFocused: () => boolean;
}

let activeTapeNavigator: TapeNavigator | null = null;

export function registerTapeNavigator(nav: TapeNavigator | null): void {
	activeTapeNavigator = nav;
}

export function getTapeNavigator(): TapeNavigator | null {
	return activeTapeNavigator;
}

export const workstationActions = {
	toggleRail: (): void => workstationStore.toggleRail(),
	toggleDock: (): void => workstationStore.toggleDock(),
	setDockOpen: (open: boolean): void => workstationStore.setDockOpen(open),
	setDockTab: (tab: DockTab): void => workstationStore.setDockTab(tab),
	setLastFixtureId: (id: string | null): void => workstationStore.setLastFixtureId(id),
	setFocusedFixture: (fixture: FocusedFixtureSummary | null): void => workstationStore.setFocusedFixture(fixture),
	setSentinelSummary: (summary: SentinelSummary): void => workstationStore.setSentinelSummary(summary),
	setActivePoolSummary: (pool: ActivePoolSummary | null, poolLoaded = true): void =>
		workstationStore.setActivePoolSummary(pool, poolLoaded),
	setLastDeskSearch: (search: Record<string, unknown> | null): void => workstationStore.setLastDeskSearch(search),
	setBoardSyncTelemetry: (syncedAtMs: number | null, nearestSaleStopMs: number | null): void =>
		workstationStore.setBoardSyncTelemetry(syncedAtMs, nearestSaleStopMs),
	setAutoPoll30s: (enabled: boolean): void => workstationStore.setAutoPoll30s(enabled),
	setActiveAsOf: (asOf: string | null): void => workstationStore.setActiveAsOf(asOf),
};

export interface SaleStopCountdown {
	readonly label: string;
	readonly urgent: boolean;
	readonly stopped: boolean;
}

/**
 * Pure countdown aligned with backend ``sale_clock`` Beijing operating window (11:30–22:00 CST):
 * - 00:00:00 <= Beijing wall clock < 11:30:00 -> "休市中 · 11:30 复开" (non-urgent)
 * - 11:30:00 <= Beijing wall clock < 22:00:00 -> countdown to min(22:00 CST, nearestSaleStopMs)
 * - Beijing wall clock >= 22:00:00 -> "停售中 · 次日 11:30 复开" (non-urgent)
 */
export function nextSaleStopCountdown(nowMs: number, nearestSaleStopMs?: number | null): SaleStopCountdown {
	const shifted = new Date(nowMs + SHANGHAI_OFFSET_MS);
	const year = shifted.getUTCFullYear();
	const month = shifted.getUTCMonth();
	const day = shifted.getUTCDate();
	const hour = shifted.getUTCHours();
	const minute = shifted.getUTCMinutes();

	if (hour < SALE_OPEN_HOUR_CST || (hour === SALE_OPEN_HOUR_CST && minute < SALE_OPEN_MINUTE_CST)) {
		return { label: "休市中 · 11:30 复开", urgent: false, stopped: true };
	}

	if (hour >= SALE_STOP_HOUR_CST) {
		return { label: "停售中 · 次日 11:30 复开", urgent: false, stopped: true };
	}

	const dayCloseUtcMs = Date.UTC(year, month, day, SALE_STOP_HOUR_CST, 0, 0) - SHANGHAI_OFFSET_MS;
	const cutoffUtcMs =
		typeof nearestSaleStopMs === "number" && Number.isFinite(nearestSaleStopMs) && nearestSaleStopMs > nowMs
			? Math.min(dayCloseUtcMs, nearestSaleStopMs)
			: dayCloseUtcMs;
	const remainingMs = Math.max(0, cutoffUtcMs - nowMs);
	const totalMinutes = Math.ceil(remainingMs / 60_000);
	const hours = Math.floor(totalMinutes / 60);
	const minutes = totalMinutes % 60;
	const hh = String(hours).padStart(2, "0");
	const mm = String(minutes).padStart(2, "0");
	return {
		label: `停售倒计时 ${hh}:${mm}`,
		urgent: remainingMs <= URGENT_WINDOW_MS,
		stopped: false,
	};
}
