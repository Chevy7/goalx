import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import type { PricingKernelHealth } from "../../api/types";
import { kernelHealthFixture } from "../../mocks/handlers";
import { KernelHealthPanel } from "./kernel-health-panel";

const mutableHealth: PricingKernelHealth = {
	...kernelHealthFixture,
	markets: kernelHealthFixture.markets.map((m) => ({
		...m,
		calibration_bins: [...m.calibration_bins],
	})),
	clv_distribution: {
		...kernelHealthFixture.clv_distribution,
		buckets: [...kernelHealthFixture.clv_distribution.buckets],
	},
	interval_coverage: { ...kernelHealthFixture.interval_coverage },
	artifact_status: { ...kernelHealthFixture.artifact_status },
};

test("KernelHealthPanel renders pending, error, and populated states with expiry countdowns", () => {
	const { rerender } = render(<KernelHealthPanel health={undefined} isPending isError={false} />);
	expect(screen.getByText(/读取现役 PricingKernel/)).toBeInTheDocument();

	rerender(<KernelHealthPanel health={undefined} isPending={false} isError />);
	expect(screen.getByText(/暂不可用/)).toBeInTheDocument();

	// Expired artifact + empirical coverage + positive CLV
	rerender(
		<KernelHealthPanel
			isPending={false}
			isError={false}
			health={{
				...mutableHealth,
				as_of: "2027-01-10T12:00:00Z",
				interval_coverage: {
					sample_size: 80,
					nominal_coverage: 0.84,
					empirical_coverage: 0.875,
					status: "active",
				},
				clv_distribution: {
					sample_size: 12,
					mean_clv: 0.015,
					median_clv: 0.01,
					beat_rate: 0.75,
					buckets: [],
				},
				artifact_status: {
					...kernelHealthFixture.artifact_status,
					status: "expired",
					artifact_version: "cal-v1",
					expires_at: "2027-01-09T12:00:00Z",
				},
			}}
		/>,
	);
	expect(screen.getByText("87.5%")).toBeInTheDocument();
	expect(screen.getByText("+1.50%")).toBeInTheDocument();
	expect(screen.getByText(/已过期/)).toBeInTheDocument();

	// Soon-to-expire (<48h) + missing expiry + negative CLV
	rerender(
		<KernelHealthPanel
			isPending={false}
			isError={false}
			health={{
				...mutableHealth,
				as_of: "2027-01-10T12:00:00Z",
				interval_coverage: {
					sample_size: 10,
					nominal_coverage: 0.84,
					empirical_coverage: null,
					status: "observing",
				},
				clv_distribution: {
					sample_size: 4,
					mean_clv: -0.01,
					median_clv: -0.005,
					beat_rate: 0.25,
					buckets: [],
				},
				artifact_status: {
					...kernelHealthFixture.artifact_status,
					expires_at: "2027-01-11T12:00:00Z",
				},
			}}
		/>,
	);
	expect(screen.getByText("观测中")).toBeInTheDocument();
	expect(screen.getByText("-1.00%")).toBeInTheDocument();
	expect(screen.getByText(/剩余 24h/)).toBeInTheDocument();

	// Long expiry (>48h) + invalid date string
	rerender(
		<KernelHealthPanel
			isPending={false}
			isError={false}
			health={{
				...mutableHealth,
				as_of: "2027-01-10T12:00:00Z",
				artifact_status: {
					...kernelHealthFixture.artifact_status,
					expires_at: "2027-01-20T12:00:00Z",
				},
			}}
		/>,
	);
	expect(screen.getByText(/剩余 10 天/)).toBeInTheDocument();

	rerender(
		<KernelHealthPanel
			isPending={false}
			isError={false}
			health={{
				...mutableHealth,
				as_of: "2027-01-10T12:00:00Z",
				artifact_status: {
					...kernelHealthFixture.artifact_status,
					expires_at: "not-a-date",
				},
			}}
		/>,
	);
	expect(screen.getByText("到期：not-a-date")).toBeInTheDocument();
});
