import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ScoreMatrixHeatmap } from "./score-matrix-heatmap";

const SAMPLE_GRID = Array.from({ length: 7 }, (_r, h) =>
	Array.from({ length: 7 }, (_c, a) => (h === 2 && a === 0 ? 0.14 : h === 1 && a === 0 ? 0.12 : 0.015)),
);

const SAMPLE_MARGINS = {
	"-4": 0.01,
	"-3": 0.02,
	"-2": 0.05,
	"-1": 0.12,
	"0": 0.22,
	"1": 0.24,
	"2": 0.18,
	"3": 0.1,
	"4": 0.06,
};

describe("ScoreMatrixHeatmap", () => {
	it("renders 7x7 cells, highlights Skellam push margin, and updates readout on hover/click", () => {
		render(
			<ScoreMatrixHeatmap
				grid7x7={SAMPLE_GRID}
				skellamMargins={SAMPLE_MARGINS}
				hhadGoalLine={-1}
				lamHome={1.85}
				lamAway={0.92}
				rho={-0.06}
				alphaHt={0.44}
				htSource="market"
				sigmaP={0.014}
				waterfall={[
					{ label: "市场先验", delta_s: 0.9, delta_tau: 2.75, kind: "prior" },
					{ label: "基本面残差", delta_s: 0.03, delta_tau: 0.02, kind: "fundamental" },
					{ label: "合计强度", delta_s: 0.93, delta_tau: 2.77, kind: "total" },
				]}
			/>,
		);
		expect(screen.getByTestId("kernel-waterfall")).toBeTruthy();
		const pushBar = screen.getByTestId("skellam-margin-bars").querySelector('[data-push-highlight="true"]');
		expect(pushBar?.textContent).toContain("+1");
		fireEvent.click(screen.getByTestId("matrix-cell-2-0"));
		expect(screen.getByTestId("matrix-selection-readout").textContent).toContain("2:0");
		expect(screen.getByTestId("matrix-selection-readout").textContent).toContain("14.0%");
	});

	it("renders prior HT source, omits push highlight when no goalLine, and handles focus/hover", () => {
		render(
			<ScoreMatrixHeatmap
				grid7x7={SAMPLE_GRID}
				skellamMargins={{ "0": 0.25 }}
				lamHome={1.4}
				lamAway={1.2}
				rho={0}
				alphaHt={0.45}
				htSource="prior"
				sigmaP={0.025}
			/>,
		);
		expect(screen.getByTestId("score-matrix-lab").textContent).toContain("先验");
		expect(screen.getByTestId("skellam-margin-bars").querySelector('[data-push-highlight="true"]')).toBeNull();
		fireEvent.focus(screen.getByTestId("matrix-cell-1-0"));
		expect(screen.getByTestId("matrix-selection-readout").textContent).toContain("1:0");
	});
});
