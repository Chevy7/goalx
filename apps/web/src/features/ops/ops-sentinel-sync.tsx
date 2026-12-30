import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { fetchOpsSentinel, fetchPoolPeriods } from "../../api/goalx";
import { activePoolSummaryKey, opsSentinelKey } from "../../lib/query-keys";
import { workstationActions } from "../../lib/workstation-store";

/**
 * Background status-bar health & active pool period sync mounted in RootLayout.
 * Reports explicit degraded state when sentinel is unreachable, and reports
 * real active pool state or closed status (never shows static "彩池待接").
 */
export function OpsSentinelSync() {
	const query = useQuery({
		queryKey: opsSentinelKey,
		queryFn: fetchOpsSentinel,
		retry: false,
		staleTime: 30_000,
		refetchInterval: 60_000,
	});
	const poolQuery = useQuery({
		queryKey: activePoolSummaryKey,
		queryFn: () => fetchPoolPeriods({ status: "on_sale", limit: 1, summary_only: true }),
		retry: false,
		staleTime: 60_000,
	});

	useEffect(() => {
		if (query.isError) {
			workstationActions.setSentinelSummary({
				status: "degraded",
				headline: "哨兵离线",
				pendingAdjudications: null,
			});
			return;
		}
		if (query.data) {
			workstationActions.setSentinelSummary({
				status: query.data.overall_status,
				headline: query.data.headline,
				pendingAdjudications: query.data.pending_adjudications,
			});
		}
	}, [query.data, query.isError]);

	useEffect(() => {
		if (poolQuery.isPending) return;
		const active = poolQuery.data?.find((p) => p.status === "on_sale");
		if (!active) {
			workstationActions.setActivePoolSummary(null, true);
			return;
		}
		const rollover = active.state?.rollover_in ?? active.bonus_yuan ?? null;
		workstationActions.setActivePoolSummary(
			{
				periodNo: active.period_no,
				gameLabel: "14场/任9",
				rolloverCny: typeof rollover === "number" && rollover > 0 ? rollover : null,
			},
			true,
		);
	}, [poolQuery.data, poolQuery.isPending]);

	return null;
}
