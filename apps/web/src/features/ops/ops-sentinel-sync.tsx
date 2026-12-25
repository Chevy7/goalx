import { useQuery } from "@tanstack/react-query";
import { useEffect } from "react";
import { fetchOpsSentinel } from "../../api/goalx";
import { opsSentinelKey } from "../../lib/query-keys";
import { workstationActions } from "../../lib/workstation-store";

/**
 * Background status-bar health sync mounted in RootLayout (Rule U6).
 * Reports explicit degraded state when the sentinel endpoint is unreachable.
 */
export function OpsSentinelSync() {
	const query = useQuery({
		queryKey: opsSentinelKey,
		queryFn: fetchOpsSentinel,
		retry: false,
		staleTime: 30_000,
		refetchInterval: 60_000,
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

	return null;
}
