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
			lastFixtureId: "1",
			focusedFixture: null,
			sentinelSummary: {
				status: "pending",
				headline: "哨兵待接",
				pendingAdjudications: null,
			},
			activePoolSummary: null,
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
		expect(recovered.getSnapshot().lastFixtureId).toBe("1");

		localStorage.setItem(key, "null");
		expect(createWorkstationStore(key).getSnapshot().lastFixtureId).toBe("1");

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
		expect(sanitized.getSnapshot().lastFixtureId).toBe("1");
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

	it("handles SaleStop countdown across normal, urgent, and stopped windows", () => {
		const normal = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 10, 0, 0)); // 18:00 CST
		expect(normal.urgent).toBe(false);
		expect(normal.stopped).toBe(false);
		expect(normal.label).toContain("04:00");

		const urgentBoundary = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 13, 30, 0)); // 21:30 CST
		expect(urgentBoundary.urgent).toBe(true);
		expect(urgentBoundary.label).toContain("00:30");

		const lastMinute = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 13, 59, 30)); // 21:59:30 CST
		expect(lastMinute.urgent).toBe(true);
		expect(lastMinute.stopped).toBe(false);
		expect(lastMinute.label).toContain("00:01");

		const exactCutoff = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 14, 0, 0)); // 22:00:00 CST
		expect(exactCutoff.stopped).toBe(true);

		const stopped = nextSaleStopCountdown(Date.UTC(2026, 11, 25, 14, 5, 0)); // 22:05 CST
		expect(stopped.stopped).toBe(true);
	});
});
