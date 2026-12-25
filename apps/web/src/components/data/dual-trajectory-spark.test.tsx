import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DualTrajectorySpark } from "./dual-trajectory-spark";

describe("DualTrajectorySpark", () => {
	it("renders empty placeholder when fewer than two points exist", () => {
		render(<DualTrajectorySpark points={[{ t: "2026-12-26T00:00:00Z", jc_prob: 0.5 }]} />);
		expect(screen.getByTestId("dual-trajectory-spark-empty")).toBeTruthy();
	});

	it("renders empty placeholder when each series has only one valid value", () => {
		render(
			<DualTrajectorySpark
				points={[
					{ t: "2026-12-26T00:00:00Z", sharp_prob: 0.5, jc_prob: null },
					{ t: "2026-12-26T01:00:00Z", sharp_prob: null, jc_prob: 0.5 },
				]}
				width={100}
				height={30}
			/>,
		);
		const empty = screen.getByTestId("dual-trajectory-spark-empty");
		expect(empty.style.width).toBe("100px");
		expect(empty.style.height).toBe("30px");
	});

	it("renders sharp and jc step SVG paths using OKLCH CSS variables", () => {
		render(
			<DualTrajectorySpark
				points={[
					{ t: "2026-12-26T00:00:00Z", sharp_prob: 0.55, jc_prob: 0.5 },
					{ t: "2026-12-26T06:00:00Z", sharp_prob: 0.58, jc_prob: 0.52 },
					{ t: "2026-12-26T12:00:00Z", sharp_prob: 0.61, jc_prob: 0.53 },
				]}
			/>,
		);
		const svg = screen.getByTestId("dual-trajectory-spark");
		const paths = svg.querySelectorAll("path");
		expect(paths).toHaveLength(2);
		expect(paths[0]?.getAttribute("stroke")).toBe("var(--chart-1)");
		expect(paths[1]?.getAttribute("stroke")).toBe("var(--chart-2)");
	});
});
