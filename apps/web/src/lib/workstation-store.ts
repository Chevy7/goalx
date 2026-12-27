import { useSyncExternalStore } from "react";

/**
 * Workstation v3 shell state (UX-1 / UX-2): collapsible 4+1 rail,
 * persistent right dual-mode context dock, last researched fixture id,
 * and keyboard-focused fixture summary for zero-reload inspector updates.
 */

const STORAGE_KEY = "goalx:workstation";
const SHANGHAI_OFFSET_MS = 8 * 3_600_000;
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
}

export interface WorkstationState {
	readonly railCollapsed: boolean;
	readonly dockOpen: boolean;
	readonly dockTab: DockTab;
	readonly lastFixtureId: string;
	readonly focusedFixture: FocusedFixtureSummary | null;
	readonly sentinelSummary: SentinelSummary;
	readonly activePoolSummary: ActivePoolSummary | null;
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
	lastFixtureId: "1",
	focusedFixture: null,
	sentinelSummary: DEFAULT_SENTINEL,
	activePoolSummary: null,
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
				typeof obj.lastFixtureId === "string" && /^\d+$/u.test(obj.lastFixtureId)
					? obj.lastFixtureId
					: DEFAULT_STATE.lastFixtureId,
			focusedFixture: isValidFixtureSummary(obj.focusedFixture) ? obj.focusedFixture : null,
			sentinelSummary: DEFAULT_SENTINEL,
			activePoolSummary: null,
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
		setLastFixtureId(id: string): void {
			if (!/^\d+$/u.test(id) || state.lastFixtureId === id) return;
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
		setActivePoolSummary(activePoolSummary: ActivePoolSummary | null): void {
			const prev = state.activePoolSummary;
			if (
				prev === activePoolSummary ||
				(prev !== null &&
					activePoolSummary !== null &&
					prev.periodNo === activePoolSummary.periodNo &&
					prev.gameLabel === activePoolSummary.gameLabel)
			) {
				return;
			}
			commit({ ...state, activePoolSummary }, false);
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

export const workstationActions = {
	toggleRail: (): void => workstationStore.toggleRail(),
	toggleDock: (): void => workstationStore.toggleDock(),
	setDockOpen: (open: boolean): void => workstationStore.setDockOpen(open),
	setDockTab: (tab: DockTab): void => workstationStore.setDockTab(tab),
	setLastFixtureId: (id: string): void => workstationStore.setLastFixtureId(id),
	setFocusedFixture: (fixture: FocusedFixtureSummary | null): void => workstationStore.setFocusedFixture(fixture),
	setSentinelSummary: (summary: SentinelSummary): void => workstationStore.setSentinelSummary(summary),
	setActivePoolSummary: (pool: ActivePoolSummary | null): void => workstationStore.setActivePoolSummary(pool),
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
 * Pure countdown to the next 22:00 Asia/Shanghai (CST) SaleStop boundary.
 * Marks urgent when less than 30 minutes remain before cutoff.
 */
export function nextSaleStopCountdown(nowMs: number): SaleStopCountdown {
	const shifted = new Date(nowMs + SHANGHAI_OFFSET_MS);
	const year = shifted.getUTCFullYear();
	const month = shifted.getUTCMonth();
	const day = shifted.getUTCDate();
	const hour = shifted.getUTCHours();

	if (hour >= SALE_STOP_HOUR_CST) {
		return { label: "停售中 · 次日复开", urgent: false, stopped: true };
	}

	const cutoffUtcMs = Date.UTC(year, month, day, SALE_STOP_HOUR_CST, 0, 0) - SHANGHAI_OFFSET_MS;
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
