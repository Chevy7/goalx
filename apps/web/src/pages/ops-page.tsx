import { Link, useSearch } from "@tanstack/react-router";
import { AppShell } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import type { OpsTab } from "../lib/route-search";

const OPS_TABS: readonly { tab: OpsTab; label: string }[] = [
	{ tab: "sentinel", label: "管线与发布账" },
	{ tab: "anchors", label: "尖锐锚覆盖" },
	{ tab: "adjudication", label: "身份日账与裁决" },
];

/**
 * Workstation v3 Ops & Sentinel workspace shell (/ops).
 * Shows honest pending-data states until Ticket 10 wires live sentinel and
 * append-only adjudication APIs (zero hardcoded fake metrics).
 */
export function OpsPage() {
	const search = useSearch({ from: "/ops" });
	const tab: OpsTab = search.tab ?? "sentinel";

	return (
		<AppShell
			title="语料与哨兵"
			caliber="哨兵台汇总 24/7 APScheduler 定拍发布账、Bronze/Raw 压缩自愈隔离区、尖锐锚覆盖率及 append-only 人工裁决账。"
		>
			<nav aria-label="语料与哨兵切面" data-testid="ops-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
				{OPS_TABS.map((item) => {
					const active = tab === item.tab;
					return (
						<Link
							key={item.tab}
							to="/ops"
							search={{ tab: item.tab }}
							aria-current={active ? "page" : undefined}
							className={
								active
									? "rounded-md border border-primary bg-primary px-3 py-1 font-medium text-primary-foreground"
									: "rounded-md border border-border bg-card px-3 py-1 text-muted-foreground hover:bg-muted hover:text-foreground"
							}
						>
							{item.label}
						</Link>
					);
				})}
			</nav>

			{tab === "sentinel" ? (
				<section data-testid="ops-panel-sentinel">
					<EmptyState
						variant="no-data"
						message="管线与发布账接口接入中"
						hint="将在 Ticket 10 接入 APScheduler 3.11 定拍水位、BuildPublication 指纹、Bronze/Raw 坏件隔离区与双通道告警测试。"
					/>
				</section>
			) : tab === "anchors" ? (
				<section data-testid="ops-panel-anchors">
					<EmptyState
						variant="no-data"
						message="尖锐锚覆盖矩阵接入中"
						hint="将在 Ticket 10 展示 cid177 / cid47 / cid3 分赛事覆盖率热力格与五时钟新鲜度。"
					/>
				</section>
			) : (
				<section data-testid="ops-panel-adjudication">
					<EmptyState
						variant="no-data"
						message="身份日账与 Web 人工裁决台接入中"
						hint="将在 Ticket 10 接入 reference.sqlite 中的 jc_identity_adjudications（RPO=0）append-only 裁决工作流。"
					/>
				</section>
			)}
		</AppShell>
	);
}
