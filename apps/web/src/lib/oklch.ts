/**
 * Authorized non-CSS color fallback & OKLCH-to-sRGB bridge (COLOR_ZONE in frontend_gates.mjs).
 *
 * Reads live CSS custom properties from the active theme for Canvas/ECharts rendering.
 * Converts ``oklch(...)`` values to ``rgb(...)`` / ``rgba(...)`` because ZRender 6.1's
 * ``color.parse()`` cannot parse ``oklch()`` for ``lift``/``lerp``/``modifyAlpha``/``lum``
 * helpers. Falls back to canonical sRGB approximations only when computed CSS tokens are
 * unavailable (e.g. jsdom/SSR).
 */

export interface ChartPalette {
	readonly primary: string;
	readonly secondary: string;
	readonly muted: string;
	readonly venuePm: string;
}

const LIGHT_FALLBACK: ChartPalette = {
	primary: "#2563eb",
	secondary: "#ea580c",
	muted: "#6b7280",
	venuePm: "#4f46e5",
};

const DARK_FALLBACK: ChartPalette = {
	primary: "#60a5fa",
	secondary: "#fb923c",
	muted: "#9ca3af",
	venuePm: "#818cf8",
};

const OKLCH_PATTERN =
	/^oklch\(\s*([0-9.]+%?)\s+([0-9.]+)\s+([0-9.]+(?:deg|rad|grad|turn)?)(?:\s*\/\s*([0-9.]+%?))?\s*\)$/iu;

function clamp01(value: number): number {
	return Math.min(1, Math.max(0, value));
}

function linearToSrgbByte(linear: number): number {
	const c = clamp01(linear);
	const encoded = c <= 0.0031308 ? 12.92 * c : 1.055 * c ** (1 / 2.4) - 0.055;
	return Math.round(clamp01(encoded) * 255);
}

function parseAngleDegrees(raw: string): number {
	const lower = raw.toLowerCase();
	if (lower.endsWith("rad")) return (Number.parseFloat(lower) * 180) / Math.PI;
	if (lower.endsWith("grad")) return Number.parseFloat(lower) * 0.9;
	if (lower.endsWith("turn")) return Number.parseFloat(lower) * 360;
	return Number.parseFloat(lower);
}

function parseUnitOrPercent(raw: string): number {
	return raw.endsWith("%") ? Number.parseFloat(raw) / 100 : Number.parseFloat(raw);
}

export function oklchToRgb(value: string): string {
	const match = OKLCH_PATTERN.exec(value.trim());
	if (!match) return value;
	const L = parseUnitOrPercent(match[1] ?? "0");
	const C = Number.parseFloat(match[2] ?? "0");
	const hRad = (parseAngleDegrees(match[3] ?? "0") * Math.PI) / 180;
	const a = C * Math.cos(hRad);
	const b = C * Math.sin(hRad);

	const l_ = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
	const m_ = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
	const s_ = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;

	const r = linearToSrgbByte(4.0767416621 * l_ - 3.3077115913 * m_ + 0.2309699292 * s_);
	const g = linearToSrgbByte(-1.2684380046 * l_ + 2.6097574011 * m_ - 0.3413193965 * s_);
	const bl = linearToSrgbByte(-0.0041960863 * l_ - 0.7034186147 * m_ + 1.707614701 * s_);
	if (match[4] !== undefined) {
		const alpha = clamp01(parseUnitOrPercent(match[4]));
		return `rgba(${r}, ${g}, ${bl}, ${alpha})`;
	}
	return `rgb(${r}, ${g}, ${bl})`;
}

function readCssToken(name: string, fallback: string): string {
	if (typeof document === "undefined") return fallback;
	const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
	return value ? oklchToRgb(value) : fallback;
}

export function resolveChartPalette(theme: "light" | "dark"): ChartPalette {
	const fallback = theme === "dark" ? DARK_FALLBACK : LIGHT_FALLBACK;
	return {
		primary: readCssToken("--chart-1", fallback.primary),
		secondary: readCssToken("--chart-2", fallback.secondary),
		muted: readCssToken("--muted-foreground", fallback.muted),
		venuePm: readCssToken("--venue-pm", fallback.venuePm),
	};
}
