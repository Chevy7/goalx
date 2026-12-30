import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ChartErrorBoundary } from "./chart-error-boundary";

function FlakyChart({ shouldThrow, message = "canvas init failed" }: { shouldThrow: boolean; message?: string }) {
	if (shouldThrow) {
		throw new Error(message);
	}
	return <div data-testid="healthy-chart">图表正常渲染</div>;
}

describe("ChartErrorBoundary", () => {
	let consoleErrorSpy: ReturnType<typeof vi.spyOn>;

	beforeEach(() => {
		consoleErrorSpy = vi.spyOn(console, "error").mockImplementation(() => {});
	});

	afterEach(() => {
		consoleErrorSpy.mockRestore();
	});

	it("isolates a throwing chart without affecting sibling tables or controls", () => {
		render(
			<div>
				<ChartErrorBoundary label="多市场时序轨迹">
					<FlakyChart shouldThrow message="boom-renderer" />
				</ChartErrorBoundary>
				<table data-testid="sibling-table">
					<tbody>
						<tr>
							<td>正常表格行</td>
						</tr>
					</tbody>
				</table>
			</div>,
		);

		const fallback = screen.getByTestId("chart-error-boundary");
		expect(fallback).toHaveAttribute("role", "alert");
		expect(fallback).toHaveTextContent("多市场时序轨迹渲染异常");
		expect(fallback).toHaveTextContent("boom-renderer");
		expect(screen.getByTestId("sibling-table")).toBeInTheDocument();
		expect(screen.getByText("正常表格行")).toBeInTheDocument();
	});

	it("recovers when clicking 重试图表 once the error condition clears", async () => {
		const user = userEvent.setup();
		let fail = true;
		const DynamicChart = () => <FlakyChart shouldThrow={fail} />;

		render(
			<ChartErrorBoundary label="校准可靠性曲线">
				<DynamicChart />
			</ChartErrorBoundary>,
		);

		expect(screen.getByTestId("chart-error-boundary")).toBeInTheDocument();
		fail = false;
		await user.click(screen.getByRole("button", { name: "重试图表" }));
		expect(screen.queryByTestId("chart-error-boundary")).not.toBeInTheDocument();
		expect(screen.getByTestId("healthy-chart")).toBeInTheDocument();
	});

	it("auto-resets when resetKeys change", () => {
		const { rerender } = render(
			<ChartErrorBoundary label="盈亏累计曲线" resetKeys={["7d"]}>
				<FlakyChart shouldThrow />
			</ChartErrorBoundary>,
		);

		expect(screen.getByTestId("chart-error-boundary")).toBeInTheDocument();

		rerender(
			<ChartErrorBoundary label="盈亏累计曲线" resetKeys={["30d"]}>
				<FlakyChart shouldThrow={false} />
			</ChartErrorBoundary>,
		);

		expect(screen.queryByTestId("chart-error-boundary")).not.toBeInTheDocument();
		expect(screen.getByTestId("healthy-chart")).toBeInTheDocument();
	});
});
