import { describe, expect, it } from "vitest";
import { createWorkstationStore, nextSaleStopCountdown } from "./workstation-store";

describe("workstation-store", () => {
	it("persists shell preferences, restores valid state, and recovers from corrupt JSON", () => {
		const key = "goalx:ws:test-1";
		localStorage.removeItem(key);
		const store = createWorkstationStore(key);
		expect(store.getSnapshot()).toEqual({
			railCollapsed: false,
			dockOpen: true,
			dockTab: "inspector",
			lastFixtureId: null,
			focusedFixture: null,
			sentinelSummary: {
				status: "pending",
				headline: "哨兵待接",
				pendingAdjudications: null,
			},
			activePoolSummary: null,
			poolLoaded: false,
			lastDeskSearch: null,
			lastBoardSyncedAtMs: null,
			autoPoll30s: false,
			nearestSaleStopMs: null,
			activeAsOf: null,
		});

		// Runtime sentinelSummary must NOT persist to localStorage and must ignore identical updates
		let sentinelNotifications = 0;
		const unsubSentinel = store.subscribe(() => {
			sentinelNotifications += 1;
		});
		store.setSentinelSummary({ status: "alert", headline: "哨兵告警: 1 项失败", pendingAdjudications: 2 });
		store.setSentinelSummary({ status: "alert", headline: "哨兵告警: 1 项失败", pendingAdjudications: 2 });
		expect(sentinelNotifications).toBe(1);
		expect(store.getSnapshot().sentinelSummary.status).toBe("alert");
		unsubSentinel();

		store.setRailCollapsed(false); // no-op
		store.setRailCollapsed(true);
		store.toggleRail();
		store.setDockOpen(true); // no-op
		store.setDockOpen(false);
		store.setDockTab("slip");
		store.setDockTab("slip"); // no-op when already open
		store.setLastFixtureId("abc"); // rejected
		store.setLastFixtureId("42");
		store.setLastFixtureId("42"); // no-op
		store.setFocusedFixture({ fixture_id: 42, match_code: "周三042", home_team: "A", away_team: "B" });

		const restored = createWorkstationStore(key);
		expect(restored.getSnapshot().railCollapsed).toBe(false);
		expect(restored.getSnapshot().dockOpen).toBe(true);
		expect(restored.getSnapshot().dockTab).toBe("slip");
		expect(restored.getSnapshot().lastFixtureId).toBe("42");
		expect(restored.getSnapshot().focusedFixture?.fixture_id).toBe(42);

		localStorage.setItem(key, "{corrupt");
		const recovered = createWorkstationStore(key);
		expect(recovered.getSnapshot().lastFixtureId).toBeNull();

		localStorage.setItem(key, "null");
		expect(createWorkstationStore(key).getSnapshot().lastFixtureId).toBeNull();

		localStorage.setItem(
			key,
			JSON.stringify({
				railCollapsed: true,
				dockOpen: false,
				dockTab: "other",
				lastFixtureId: "x",
				focusedFixture: 123,
			}),
		);
		const sanitized = createWorkstationStore(key);
		expect(sanitized.getSnapshot().railCollapsed).toBe(true);
		expect(sanitized.getSnapshot().dockOpen).toBe(false);
		expect(sanitized.getSnapshot().dockTab).toBe("inspector");
		expect(sanitized.getSnapshot().lastFixtureId).toBeNull();
		expect(sanitized.getSnapshot().focusedFixture).toBeNull();

		// Reject non-positive / non-integer fixture_id in persisted focusedFixture (C5)
		localStorage.setItem(
			key,
			JSON.stringify({
				focusedFixture: { fixture_id: 0, match_code: "周三000", home_team: "A", away_team: "B" },
			}),
		);
		expect(createWorkstationStore(key).getSnapshot().focusedFixture).toBeNull();

		// Duplicate setFocusedFixture is a no-op (does not notify subscribers)
		let notifications = 0;
		const unsub = sanitized.subscribe(() => {
			notifications += 1;
		});
		const summary = { fixture_id: 9, match_code: "周三009", home_team: "主", away_team: "客" };
		sanitized.setFocusedFixture(summary);
		sanitized.setFocusedFixture({ ...summary });
		expect(notifications).toBe(1);
		unsub();
		sanitized.reset();
	});

	it("Ex-A1: aligns SaleStop countdown strictly with 11:30–22:00 Beijing window and earliest active fixture stop", () => {
		// 07:30 CST (2026-12-26T23:30:00Z) -> closed morning window
		const earlyMorning = nextSaleStopCountdown(Date.UTC(2026, 11, 26, 23, 30, 0));
		expect(earlyMorning).toEqual({
			label: "休市中 · 11:30 复开",
			urgent: false,
			stopped: true,
		});

		// 11:29:59 CST (2026-12-27T03:29:59Z) -> still closed
		const preOpenBoundary = nextSaleStopCountdown(Date.UTC(2026, 11, 27, 3, 29, 59));
		expect(preOpenBoundary).toEqual({
			label: "休市中 · 11:30 复开",
			urgent: false,
			stopped: true,
		});

		// 11:30:00 CST (2026-12-27T03:30:00Z) -> opens immediately, 10:30 remaining
		const exactOpen = nextSaleStopCountdown(Date.UTC(2026, 11, 27, 3, 30, 0));
		expect(exactOpen).toEqual({
			label: "停售倒计时 10:30",
			urgent: false,
			stopped: false,
		});

		// 21:45:00 CST (2026-12-27T13:45:00Z) -> 00:15 urgent
		const urgentEvening = nextSaleStopCountdown(Date.UTC(2026, 11, 27, 13, 45, 0));
		expect(urgentEvening).toEqual({
			label: "停售倒计时 00:15",
			urgent: true,
			stopped: false,
		});

		// 21:45:00 CST with earliest active fixture SaleStop = 21:50:00 CST -> 00:05 urgent
		const earlierFixtureStop = nextSaleStopCountdown(
			Date.UTC(2026, 11, 27, 13, 45, 0),
			Date.UTC(2026, 11, 27, 13, 50, 0),
		);
		expect(earlierFixtureStop).toEqual({
			label: "停售倒计时 00:05",
			urgent: true,
			stopped: false,
		});

		// 22:00:00 CST (2026-12-27T14:00:00Z) -> closed for night
		const exactCutoff = nextSaleStopCountdown(Date.UTC(2026, 11, 27, 14, 0, 0));
		expect(exactCutoff).toEqual({
			label: "停售中 · 次日 11:30 复开",
			urgent: false,
			stopped: true,
		});
	});
});
