/**
 * Layer 2 chart-scoped ErrorBoundary (Ticket v4-01).
 *
 * Isolates a malformed series or ECharts renderer failure inside its own card
 * so sibling tables, global navigation, and the unified slip dock stay live.
 * Resets automatically when `resetKeys` change or when the user clicks retry.
 */

import type { ReactNode } from "react";
import { ErrorBoundary, type FallbackProps } from "react-error-boundary";
import { Button } from "../ui/button";

export interface ChartErrorBoundaryProps {
	label: string;
	resetKeys?: readonly unknown[] | undefined;
	className?: string | undefined;
	children: ReactNode;
}

function errorSummary(error: unknown): string {
	if (error instanceof Error && error.message.trim().length > 0) {
		return error.message;
	}
	if (typeof error === "string" && error.trim().length > 0) {
		return error;
	}
	return "未知渲染错误";
}

function ChartFallback({
	label,
	className,
	error,
	resetErrorBoundary,
}: FallbackProps & { label: string; className?: string | undefined }) {
	const summary = errorSummary(error);
	return (
		<div
			role="alert"
			data-testid="chart-error-boundary"
			className={`flex flex-col items-center justify-center gap-2 rounded-md border border-warning/40 bg-surface-2 px-4 py-4 text-center ${className ?? "min-h-40"}`}
		>
			<p className="text-xs font-medium text-foreground">{label}渲染异常</p>
			<p className="max-w-md break-words text-[11px] text-muted-foreground">{summary}</p>
			<Button type="button" variant="outline" size="sm" onClick={() => resetErrorBoundary()}>
				重试图表
			</Button>
		</div>
	);
}

export function ChartErrorBoundary({ label, resetKeys, className, children }: ChartErrorBoundaryProps) {
	return (
		<ErrorBoundary
			{...(resetKeys !== undefined ? { resetKeys: [...resetKeys] } : {})}
			fallbackRender={(props) => <ChartFallback {...props} label={label} className={className} />}
		>
			{children}
		</ErrorBoundary>
	);
}
