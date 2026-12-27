import { describe, expect, it } from "vitest";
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
} from "./route-search";

describe("route-search validators", () => {
	it("normalizes empty and malformed inputs without undefined keys", () => {
		expect(validateEmptySearch({ junk: 1 })).toEqual({});
		expect(validateFixturesSearch({ date: "not-a-date", days: "99", q: "   ", league: 123 })).toEqual({});
		expect(validateFixtureDetailSearch({ tab: "bogus" })).toEqual({});
		expect(validateMarketHadSearch({ date: "2026-12-25", mode: "bad" })).toEqual({ date: "2026-12-25" });
		expect(validateMarketGoalsSearch({ market: "ttg", date: "bad" })).toEqual({ market: "ttg" });
		expect(validateMarketPoolSearch({ period: " 26001 ", market: "invalid" })).toEqual({ period: "26001" });
		expect(validateMarketPool4Search({ period: "" })).toEqual({});
		expect(validateHistorySearch({ mode: "paper", range: "30d", competition: "EPL" })).toEqual({
			mode: "paper",
			range: "30d",
			competition: "EPL",
		});
		expect(validateGlossarySearch({ q: " kelly " })).toEqual({ q: "kelly" });
		expect(validateReviewSearch({ tab: "blind" })).toEqual({ tab: "blind" });
		expect(validateBetsSearch({ mode: "live", status: "open" })).toEqual({ mode: "live", status: "open" });
		expect(validateValidationSearch({ runId: "7", tab: "clv" })).toEqual({ runId: 7, tab: "clv" });
	});

	it("accepts valid fixture filter values and rejects non-positive integers", () => {
		expect(validateFixturesSearch({ date: "2026-12-25", league: "英超", days: "3", q: "Arsenal" })).toEqual({
			date: "2026-12-25",
			league: "英超",
			days: 3,
			q: "Arsenal",
		});
		expect(validateValidationSearch({ runId: "-2", tab: "nope" })).toEqual({});
	});

	it("rejects impossible calendar dates, non-decimal ints, arrays, and unsupported markets", () => {
		expect(validateFixturesSearch({ date: "2026-02-31", days: "1e2", league: ["EPL", "LaLiga"] })).toEqual({});
		expect(validateFixturesSearch({ date: "2026-99-99", days: "0x10" })).toEqual({});
		expect(validateFixturesSearch({ days: "3.5" })).toEqual({});
		expect(validateFixturesSearch({ days: "3.0" })).toEqual({});
		expect(validateValidationSearch({ runId: "NaN" })).toEqual({});
		expect(validateValidationSearch({ runId: Number.POSITIVE_INFINITY })).toEqual({});
		expect(validateMarketGoalsSearch({ market: "hafu" })).toEqual({});
	});

	it("validates Workstation v3 4+1 workspace search params strictly", () => {
		expect(validateDeskSearch({ view: "had", date: "2026-12-25", days: "3", mode: "hhad" })).toEqual({
			view: "tape",
			venue: "sporttery",
			marketGroup: "had_hhad",
			date: "2026-12-25",
			days: 3,
			mode: "hhad",
		});
		expect(validateDeskSearch({ view: "pool4" })).toEqual({
			view: "pool",
			poolGame: "goals4",
		});
		expect(validateDeskSearch({ view: "polymarket" })).toEqual({
			view: "tape",
			venue: "polymarket",
		});
		expect(validateDeskSearch({ view: "invalid", days: "99", market: "bad" })).toEqual({});
		expect(validatePortfolioSearch({ tab: "attribution", mode: "paper", range: "30d" })).toEqual({
			tab: "attribution",
			mode: "paper",
			range: "30d",
		});
		expect(validatePortfolioSearch({ tab: "nope", status: "unknown" })).toEqual({});
		expect(validateLabSearch({ tab: "calibration", runId: "12" })).toEqual({ tab: "calibration", runId: 12 });
		expect(validateOpsSearch({ tab: "adjudication" })).toEqual({ tab: "adjudication" });
		expect(validateOpsSearch({ tab: "bogus" })).toEqual({});
	});
});
