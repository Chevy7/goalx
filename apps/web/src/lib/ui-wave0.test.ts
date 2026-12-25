import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { useThemeSnapshot } from "../components/charts/use-echarts";
import { applyTheme } from "./theme";
import { parseShanghaiDateTimeLocal } from "./ui";

describe("parseShanghaiDateTimeLocal (W0-3 Bug 5)", () => {
	it("parses naive datetime-local strings as Asia/Shanghai (+08:00)", () => {
		const dt = parseShanghaiDateTimeLocal("2026-12-25T21:30");
		expect(dt).not.toBeNull();
		expect(dt?.toISOString()).toBe("2026-12-25T13:30:00.000Z");
	});

	it("preserves seconds and explicit timezone offsets", () => {
		expect(parseShanghaiDateTimeLocal("2026-12-25T21:30:45")?.toISOString()).toBe("2026-12-25T13:30:45.000Z");
		expect(parseShanghaiDateTimeLocal("2026-12-25T21:30:00Z")?.toISOString()).toBe("2026-12-25T21:30:00.000Z");
	});

	it("returns null for empty or invalid values", () => {
		expect(parseShanghaiDateTimeLocal("")).toBeNull();
		expect(parseShanghaiDateTimeLocal("   ")).toBeNull();
		expect(parseShanghaiDateTimeLocal("not-a-date")).toBeNull();
	});
});

describe("useThemeSnapshot (W0-3 Bug 5)", () => {
	it("updates immediately when applyTheme toggles light/dark", () => {
		applyTheme("light");
		const { result } = renderHook(() => useThemeSnapshot());
		expect(result.current).toBe("light");

		act(() => {
			applyTheme("dark");
		});
		expect(result.current).toBe("dark");

		act(() => {
			applyTheme("light");
		});
		expect(result.current).toBe("light");
	});
});
