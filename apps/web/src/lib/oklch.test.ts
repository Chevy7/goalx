import { afterEach, describe, expect, it, vi } from "vitest";
import { oklchToRgb, resolveChartPalette } from "./oklch";

afterEach(() => {
	vi.restoreAllMocks();
});

describe("oklch bridge", () => {
	it("converts oklch and alpha syntax into ZRender-compatible rgb/rgba strings", () => {
		expect(oklchToRgb("oklch(1 0 0)")).toBe("rgb(255, 255, 255)");
		expect(oklchToRgb("oklch(0 0 0)")).toBe("rgb(0, 0, 0)");
		expect(oklchToRgb("oklch(1 0 0 / 50%)")).toBe("rgba(255, 255, 255, 0.5)");
		expect(oklchToRgb("#2563eb")).toBe("#2563eb");
		expect(oklchToRgb("oklch(0.546 0.245 262.881)")).toMatch(/^rgb\(\d+, \d+, \d+\)$/u);
	});

	it("converts computed CSS oklch tokens and falls back cleanly when tokens are empty", () => {
		const spy = vi.spyOn(globalThis, "getComputedStyle");
		spy.mockReturnValue({
			getPropertyValue: (name: string) =>
				name === "--chart-1" ? "oklch(0.546 0.245 262.881)" : name === "--chart-2" ? "oklch(0.646 0.222 41.116)" : "",
		} as CSSStyleDeclaration);
		const palette = resolveChartPalette("light");
		expect(palette.primary).toMatch(/^rgb\(\d+, \d+, \d+\)$/u);
		expect(palette.secondary).toMatch(/^rgb\(\d+, \d+, \d+\)$/u);
		expect(palette.muted).toBe("#6b7280");
	});
});
