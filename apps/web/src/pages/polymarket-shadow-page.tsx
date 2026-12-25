import { useQuery } from "@tanstack/react-query";
import { fetchPolymarketShadow } from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { SemanticOrderbookLadder } from "../components/data/semantic-orderbook-ladder";
import { EmptyState } from "../components/empty-state";
import { polymarketShadowKey } from "../lib/query-keys";

/**
 * Ticket 17 (Rule R6 / U3): Read-only Polymarket shadow tape under Desk.
 * Zero wallet, zero signing, zero order submission controls.
 */
export function PolymarketShadowPage({ embedded = false }: { embedded?: boolean } = {}) {
	const shadowQuery = useQuery({
		queryKey: polymarketShadowKey,
		queryFn: () => fetchPolymarketShadow(),
	});
	const markets = shadowQuery.data ?? [];

	return (
		<PageFrame title="Polymarket 影子板" embedded={embedded}>
			<header className="mb-4">
				<p className="text-sm text-muted-foreground" data-testid="polymarket-shadow-caliber">
					严格只读微观结构影子录制（零钱包、零签名、零写请求）。非 <code>90m_3way</code> 合约硬性语义隔离，严禁与 90
					分钟胜率直接计算价差。
				</p>
			</header>

			{shadowQuery.isError ? (
				<EmptyState
					variant="backend-unavailable"
					message="无法加载 Polymarket 只读影子快照。"
					action={{ label: "重试", onClick: () => void shadowQuery.refetch() }}
				/>
			) : null}

			{shadowQuery.isSuccess && markets.length === 0 ? (
				<EmptyState
					variant="no-data"
					message="当前尚无已录制 Polymarket 影子快照"
					hint="待后台只读录制器落盘后此处展示 L2 五档阶梯与三档 VWAP 滑点。"
				/>
			) : null}

			{markets.length > 0 ? (
				<div className="space-y-3" data-testid="polymarket-shadow-list">
					{markets.map((market) => (
						<SemanticOrderbookLadder key={market.market_id} market={market} />
					))}
				</div>
			) : null}
		</PageFrame>
	);
}
