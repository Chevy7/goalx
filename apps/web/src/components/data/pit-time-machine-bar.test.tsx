import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { PitTimeMachineBar } from "./pit-time-machine-bar";

describe("PitTimeMachineBar", () => {
	it("expands, applies custom Beijing datetime, clicks presets, and exits replay", () => {
		const onChange = vi.fn();
		const { rerender } = render(
			<PitTimeMachineBar asOf={null} onChange={onChange} kickoffUtc="2026-12-27T18:00:00Z" />,
		);
		expect(screen.getByTestId("pit-time-machine")).toHaveTextContent("实时态");

		fireEvent.click(screen.getByTestId("pit-time-machine-toggle"));
		fireEvent.click(screen.getByTestId("pit-apply-btn")); // empty draft -> null
		expect(onChange).toHaveBeenCalledWith(null);

		fireEvent.change(screen.getByTestId("pit-datetime-input"), { target: { value: "2026-12-27T20:00" } });
		fireEvent.click(screen.getByTestId("pit-apply-btn"));
		expect(onChange).toHaveBeenCalledWith("2026-12-27T12:00:00.000Z");

		fireEvent.click(screen.getByTestId("pit-preset-T-24h"));
		expect(onChange).toHaveBeenCalledWith("2026-12-26T18:00:00.000Z");

		rerender(
			<PitTimeMachineBar asOf="2026-12-27T12:00:00.000Z" onChange={onChange} kickoffUtc="2026-12-27T18:00:00Z" />,
		);
		expect(screen.getByTestId("pit-time-machine")).toHaveTextContent("已冻结");
		fireEvent.click(screen.getByTestId("pit-bar-exit"));
		expect(onChange).toHaveBeenCalledWith(null);
	});
});
