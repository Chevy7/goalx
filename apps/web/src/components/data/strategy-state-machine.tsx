import { TABULAR_NUMS } from "../../lib/ui";

export type StrategyStage = "registered" | "shadow" | "probe" | "candidate" | "live-paper" | "live-real";

const STAGES: readonly { key: StrategyStage; label: string }[] = [
	{ key: "registered", label: "registered" },
	{ key: "shadow", label: "shadow" },
	{ key: "probe", label: "probe" },
	{ key: "candidate", label: "candidate" },
	{ key: "live-paper", label: "live-paper" },
	{ key: "live-real", label: "live-real" },
];

export interface RollbackBreaker {
	key: string;
	label: string;
	status: "ok" | "tripped" | "monitoring";
	detail: string;
}

export interface StrategyStateMachineProps {
	currentStage: StrategyStage;
	independentExposuresN: number;
	minExposures?: number;
	conditionsMet: number;
	conditionsTotal: number;
	breakers?: readonly RollbackBreaker[] | undefined;
	onRequestPromote?: (() => void) | undefined;
}

const DEFAULT_BREAKERS: readonly RollbackBreaker[] = [
	{ key: "clv", label: "CLV 失守熔断", status: "monitoring", detail: "待满前瞻窗口判定" },
	{ key: "drawdown", label: "最大回撤熔断", status: "monitoring", detail: "回撤越限自动降级" },
	{ key: "clock", label: "时钟/锚点异常", status: "monitoring", detail: "待接入哨兵实时读数" },
];

/**
 * Pure presentational 6-state strategy lifecycle panel (Ticket 18 / Rule U5).
 * Enforces invariant: promotion is strictly human-approved and locked until
 * both exposure sufficiency (>=200) and all server conditions pass; rollback
 * circuit breakers are fully automatic.
 */
export function StrategyStateMachine({
	currentStage,
	independentExposuresN,
	minExposures = 200,
	conditionsMet,
	conditionsTotal,
	breakers = DEFAULT_BREAKERS,
	onRequestPromote,
}: StrategyStateMachineProps) {
	const currentIndex = STAGES.findIndex((s) => s.key === currentStage);
	const sampleSufficient = independentExposuresN >= minExposures;
	const hasTrippedBreaker = breakers.some((b) => b.status === "tripped");
	const canPromote =
		currentStage !== "live-real" &&
		!hasTrippedBreaker &&
		sampleSufficient &&
		conditionsTotal > 0 &&
		conditionsMet >= conditionsTotal;

	return (
		<section
			className="rounded-lg border border-border bg-card p-4 text-xs"
			data-testid="strategy-state-machine"
			aria-labelledby="strategy-sm-heading"
		>
			<div className="flex flex-wrap items-start justify-between gap-2">
				<div>
					<h2 id="strategy-sm-heading" className="text-sm font-medium text-foreground">
						策略六级生命周期状态机
					</h2>
					<p className={`mt-0.5 text-muted-foreground ${TABULAR_NUMS}`}>
						当前阶段：<strong>{currentStage}</strong> · 独立暴露 {independentExposuresN}/{minExposures} 场 · 晋升条件{" "}
						{conditionsMet}/{conditionsTotal}
					</p>
				</div>
				<button
					type="button"
					disabled={!canPromote}
					onClick={onRequestPromote}
					data-testid="strategy-promote-btn"
					className="rounded-md border border-border bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-40"
				>
					{canPromote ? "人工审签晋升（需确认）" : "晋升已锁定（仅限人工审签）"}
				</button>
			</div>

			<ol className="mt-3 grid gap-1.5 sm:grid-cols-6" aria-label="策略晋升阶段">
				{STAGES.map((stage, idx) => {
					const active = idx === currentIndex;
					const done = idx < currentIndex;
					return (
						<li
							key={stage.key}
							data-testid={`strategy-stage-${stage.key}`}
							aria-current={active ? "step" : undefined}
							className={
								active
									? "rounded border border-info bg-info/10 px-2 py-1.5 text-center font-medium text-info"
									: done
										? "rounded border border-border bg-surface-2 px-2 py-1.5 text-center text-foreground"
										: "rounded border border-dashed border-border bg-surface-1 px-2 py-1.5 text-center text-muted-foreground"
							}
						>
							{stage.label}
						</li>
					);
				})}
			</ol>

			<div className="mt-3 flex flex-wrap items-center gap-2 border-t border-border pt-2.5">
				<span className="text-muted-foreground">自动回滚熔断器（全自动）：</span>
				{breakers.map((b) => (
					<span
						key={b.key}
						title={b.detail}
						className={
							b.status === "tripped"
								? "rounded border border-destructive/40 bg-destructive/10 px-2 py-0.5 text-destructive"
								: b.status === "ok"
									? "rounded border border-info/30 bg-info/10 px-2 py-0.5 text-info"
									: "rounded border border-border bg-surface-1 px-2 py-0.5 text-muted-foreground"
						}
					>
						{b.label}：{b.status === "tripped" ? "已触发" : b.status === "ok" ? "正常" : "监控中"}
					</span>
				))}
			</div>
		</section>
	);
}
