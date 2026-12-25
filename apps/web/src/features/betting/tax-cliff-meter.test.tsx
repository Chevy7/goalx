import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { describe, expect, it, vi } from "vitest";
import { server } from "../../mocks/server";
import { TaxCliffMeter } from "./tax-cliff-meter";

function renderWithQuery(ui: React.ReactElement) {
	const client = new QueryClient({
		defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
	});
	return render(<QueryClientProvider client={client}>{ui}</QueryClientProvider>);
}

describe("TaxCliffMeter", () => {
	it("shows dead-zone interception and snaps to tax_free_stake_cap (Rule U4)", async () => {
		const onSnap = vi.fn();
		renderWithQuery(<TaxCliffMeter legOdds={[2.42, 1.66]} stake={2600} conservativeProb={0.27} onSnapToCap={onSnap} />);

		const meter = await screen.findByTestId("tax-cliff-meter");
		expect(meter).toHaveAttribute("data-zone", "dead_zone");
		expect(screen.getByTestId("tax-cliff-warning")).toHaveTextContent("20%");
		const snapBtn = screen.getByTestId("tax-cliff-snap-cap");
		expect(snapBtn).toHaveTextContent("¥2,488");
		fireEvent.click(snapBtn);
		expect(onSnap).toHaveBeenCalledWith(2488);
	});

	it("renders safe tax-free zone with Rule U4 walk-away floor 3.71", async () => {
		renderWithQuery(<TaxCliffMeter legOdds={[2.42, 1.66]} stake={2488} conservativeProb={0.27} />);
		const meter = await screen.findByTestId("tax-cliff-meter");
		expect(meter).toHaveAttribute("data-zone", "tax_free");
		expect(screen.getByTestId("tax-cliff-floor")).toHaveTextContent("≥ 3.71");
	});

	it("requires explicit override checkbox in above_cliff zone", async () => {
		const onOverride = vi.fn();
		renderWithQuery(
			<TaxCliffMeter
				legOdds={[5.0]}
				stake={3000}
				conservativeProb={0.35}
				overrideAccepted={false}
				onOverrideChange={onOverride}
			/>,
		);
		const meter = await screen.findByTestId("tax-cliff-meter");
		expect(meter).toHaveAttribute("data-zone", "above_cliff");
		const cb = screen.getByTestId("tax-cliff-override-checkbox");
		expect(cb).not.toBeDisabled();
		fireEvent.click(cb);
		expect(onOverride).toHaveBeenCalledWith(true);

		// When after-tax EV is non-positive (allow_cross_cliff_override=false), checkbox must be disabled.
		renderWithQuery(
			<TaxCliffMeter
				legOdds={[5.0]}
				stake={3000}
				conservativeProb={0.2}
				overrideAccepted={true}
				onOverrideChange={onOverride}
			/>,
		);
		await waitFor(() => {
			const cbs = screen.getAllByTestId("tax-cliff-override-checkbox");
			expect(cbs[cbs.length - 1]).toBeDisabled();
		});
	});

	it("handles invalid odd stake, error state, and missing prob snapshot honestly", async () => {
		const { rerender } = renderWithQuery(<TaxCliffMeter legOdds={[2.42]} stake={101} />);
		expect(screen.getByTestId("tax-cliff-invalid-stake")).toBeInTheDocument();

		rerender(
			<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
				<TaxCliffMeter legOdds={[2.0]} stake={100} conservativeProb={null} />
			</QueryClientProvider>,
		);
		expect(await screen.findByTestId("tax-cliff-floor")).toHaveTextContent("无概率快照");

		server.use(http.post("*/api/v1/tax-cliff/evaluate", () => HttpResponse.json({ detail: "boom" }, { status: 500 })));
		rerender(
			<QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
				<TaxCliffMeter legOdds={[2.5]} stake={200} conservativeProb={0.45} />
			</QueryClientProvider>,
		);
		await waitFor(() => {
			expect(screen.getByTestId("tax-cliff-error")).toBeInTheDocument();
		});
	});
});
