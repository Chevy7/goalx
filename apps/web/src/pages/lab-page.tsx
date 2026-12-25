import { Link, useSearch } from "@tanstack/react-router";
import { lazy, Suspense } from "react";
import { AppShell } from "../components/app-shell";
import { UnifiedSlipDock } from "../features/betting";
import type { LabTab } from "../lib/route-search";

const ValidationPage = lazy(() => import("./validation-page").then((m) => ({ default: m.ValidationPage })));
const AccuracyPage = lazy(() => import("./accuracy-page").then((m) => ({ default: m.AccuracyPage })));
const ReviewPage = lazy(() => import("./review-page").then((m) => ({ default: m.ReviewPage })));

const LAB_TABS: readonly { tab: LabTab; label: string }[] = [
	{ tab: "lifecycle", label: "验证门禁" },
	{ tab: "calibration", label: "校准准确率" },
	{ tab: "review", label: "分歧复核" },
];

const LAB_TITLES: Record<LabTab, string> = {
	lifecycle: "验证",
	calibration: "准确率",
	review: "复核",
};

/**
 * Workstation v3 Quant Lab container (/lab): consolidates validation gates,
 * calibration accuracy metrics, and divergence/blind review queue.
 */
export function LabPage() {
	const search = useSearch({ from: "/lab" });
	const tab: LabTab = search.tab ?? "lifecycle";

	return (
		<AppShell
			title={LAB_TITLES[tab]}
			caliber="量化实验室仅统计前瞻正式分母与已归档评测样本；未满预注册样本门槛的切片只报读数不作晋升判定。"
			dockSlip={<UnifiedSlipDock />}
		>
			<nav aria-label="量化实验室切面" data-testid="lab-tabs" className="mb-4 flex flex-wrap gap-1.5 text-sm">
				{LAB_TABS.map((item) => {
					const active = tab === item.tab;
					return (
						<Link
							key={item.tab}
							to="/lab"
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
			<Suspense fallback={<div className="py-6 text-sm text-muted-foreground">视图加载中…</div>}>
				{tab === "lifecycle" ? (
					<ValidationPage embedded />
				) : tab === "calibration" ? (
					<AccuracyPage embedded />
				) : (
					<ReviewPage embedded />
				)}
			</Suspense>
		</AppShell>
	);
}
