import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { fetchOpsSentinel, fetchPoolPeriods } from "../../api/goalx";
import { opsSentinelKey, poolPeriodsKey } from "../../lib/query-keys";
import { workstationActions } from "../../lib/workstation-store";

/**
 * Background status-bar health & active pool period sync mounted in RootLayout.
 * Reports explicit degraded state when sentinel is unreachable, and hides the
 * pool pill when no active pool period exists (never shows static "彩池待接").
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
		queryKey: poolPeriodsKey,
		queryFn: () => fetchPoolPeriods(),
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
		const first = poolQuery.data?.[0];
		if (!first) {
			workstationActions.setActivePoolSummary(null);
			return;
		}
		workstationActions.setActivePoolSummary({ periodNo: first.period_no, gameLabel: "14场/任9" });
	}, [poolQuery.data]);

	return null;
}
