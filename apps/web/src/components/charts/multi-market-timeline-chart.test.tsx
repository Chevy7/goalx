import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MultiMarketTimelineChart } from "./multi-market-timeline-chart";

const initMock = vi.fn();
const useMock = vi.fn();
const chartMock = {
	setOption: vi.fn(),
	dispose: vi.fn(),
	resize: vi.fn(),
};

vi.mock("echarts/core", () => ({
	init: (...args: unknown[]) => initMock(...args),
	use: (...args: unknown[]) => useMock(...args),
}));

const SAMPLE_POINT = {
	captured_at: "2026-12-26T12:00:00Z",
	pinnacle_prob: 0.55,
	crown_prob: 0.54,
	jc_prob: 0.51,
};

describe("MultiMarketTimelineChart", () => {
	let consoleErrorSpy: ReturnType<typeof vi.spyOn>;

	beforeEach(() => {
		initMock.mockReset();
		initMock.mockReturnValue(chartMock);
		useMock.mockClear();
		chartMock.setOption.mockClear();
		chartMock.dispose.mockClear();
		chartMock.resize.mockClear();
		consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
	});

	afterEach(() => {
		consoleErrorSpy.mockRestore();
	});

	it("mounts useECharts only after transitioning from empty points to non-empty points", () => {
		const { rerender } = render(<MultiMarketTimelineChart points={[]} anchors={[]} window="all" />);
		expect(screen.getByTestId("timeline-chart-empty")).toBeInTheDocument();
		expect(initMock).not.toHaveBeenCalled();

		rerender(<MultiMarketTimelineChart points={[SAMPLE_POINT]} anchors={[]} window="all" />);
		const container = screen.getByTestId("multi-market-timeline-chart");
		expect(initMock).toHaveBeenCalledTimes(1);
		expect(initMock).toHaveBeenCalledWith(container);
		expect(chartMock.setOption).toHaveBeenCalledTimes(1);
	});

	it("contains chart render errors inside ChartErrorBoundary without breaking sibling UI", () => {
		// Malformed point causes runtime throw inside option builder / renderer effect
		initMock.mockImplementationOnce(() => {
			throw new TypeError("iy[a] is not a constructor");
		});
		// Note: React error boundaries catch render/lifecycle errors, including useEffect throws.
		render(
			<div>
				<MultiMarketTimelineChart points={[SAMPLE_POINT]} anchors={[]} window="all" />
				<div data-testid="sibling-controls">赔率明细表</div>
			</div>,
		);

		expect(screen.getByTestId("chart-error-boundary")).toHaveTextContent("多市场时序轨迹渲染异常");
		expect(screen.getByTestId("chart-error-boundary")).toHaveTextContent("iy[a] is not a constructor");
		expect(screen.getByTestId("sibling-controls")).toBeInTheDocument();
	});
});
