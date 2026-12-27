/**
 * Collapsible PIT Time-Machine bar (MD-10 / Ex-7 / M-4).
 *
 * Allows jumping to historical cutoffs (Beijing datetime or matchday presets)
 * and clearly exiting back to live mode.
 */

import { History } from "lucide-react";
import { useState } from "react";
import { parseShanghaiDateTimeLocal, TABULAR_NUMS } from "../../lib/ui";

export interface PitTimeMachineBarProps {
	asOf: string | null | undefined;
	onChange: (nextAsOf: string | null) => void;
	kickoffUtc?: string | undefined;
	saleStopUtc?: string | undefined;
}

function toShanghaiInputValue(iso: string): string {
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return "";
	const cst = new Date(d.getTime() + 8 * 3_600_000);
	return cst.toISOString().slice(0, 16);
}

function offsetIso(baseIso: string | undefined, deltaMinutes: number): string | null {
	const baseMs = baseIso ? new Date(baseIso).getTime() : Date.now();
	if (!Number.isFinite(baseMs)) return null;
	return new Date(baseMs + deltaMinutes * 60_000).toISOString();
}

function defaultSaleStopIso(baseIso: string | undefined): string {
	const baseMs = baseIso ? new Date(baseIso).getTime() : Date.now();
	const safeMs = Number.isFinite(baseMs) ? baseMs : Date.now();
	const cst = new Date(safeMs + 8 * 3_600_000);
	const y = cst.getUTCFullYear();
	const m = cst.getUTCMonth();
	const d = cst.getUTCDate();
	// 22:00 Asia/Shanghai (CST, UTC+8) === 14:00 UTC of that Beijing date
	return new Date(Date.UTC(y, m, d, 14, 0, 0, 0)).toISOString();
}

export function PitTimeMachineBar({ asOf, onChange, kickoffUtc, saleStopUtc }: PitTimeMachineBarProps) {
	const [expanded, setExpanded] = useState(Boolean(asOf));
	const [draft, setDraft] = useState<string>(asOf ? toShanghaiInputValue(asOf) : "");

	const presets: { label: string; iso: string | null }[] = [
		{ label: "T-24h", iso: offsetIso(kickoffUtc, -24 * 60) },
		{ label: "T-75m 首发窗", iso: offsetIso(kickoffUtc, -75) },
		{ label: "SaleStop 22:00", iso: saleStopUtc ?? defaultSaleStopIso(kickoffUtc) },
		{ label: "开球前 1m", iso: offsetIso(kickoffUtc, -1) },
	];

	function applyDraft() {
		const trimmed = draft.trim();
		if (!trimmed) {
			onChange(null);
			return;
		}
		const parsed = parseShanghaiDateTimeLocal(trimmed);
		if (parsed) onChange(parsed.toISOString());
	}

	return (
		<div
			data-testid="pit-time-machine"
			className={`rounded-lg border px-3 py-1.5 text-xs ${
				asOf ? "border-warning/60 bg-warning/10" : "border-border bg-card"
			}`}
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<button
					type="button"
					data-testid="pit-time-machine-toggle"
					aria-expanded={expanded}
					onClick={() => setExpanded((prev) => !prev)}
					className="inline-flex items-center gap-1.5 font-medium text-foreground hover:text-primary"
				>
					<History className="size-3.5" aria-hidden="true" />
					<span>时间机器（PIT 回放）</span>
					{asOf ? (
						<span className={`rounded bg-warning/20 px-1.5 py-0.5 font-mono text-[10px] ${TABULAR_NUMS}`}>
							已冻结 {toShanghaiInputValue(asOf)} CST
						</span>
					) : (
						<span className="text-[11px] font-normal text-muted-foreground">实时态</span>
					)}
				</button>
				{asOf ? (
					<button
						type="button"
						data-testid="pit-bar-exit"
						onClick={() => {
							setDraft("");
							onChange(null);
						}}
						className="rounded border border-warning/60 bg-card px-2 py-0.5 font-medium text-foreground hover:bg-muted"
					>
						退出回放回到实时
					</button>
				) : null}
			</div>

			{expanded ? (
				<div className="mt-2 flex flex-wrap items-center gap-2 border-t border-border/60 pt-2">
					<label className="inline-flex items-center gap-1.5">
						<span className="text-[11px] text-muted-foreground">北京时间截点</span>
						<input
							type="datetime-local"
							data-testid="pit-datetime-input"
							value={draft}
							onChange={(e) => setDraft(e.target.value)}
							className={`rounded border border-border bg-surface-0 px-2 py-0.5 font-mono text-xs text-foreground ${TABULAR_NUMS}`}
						/>
					</label>
					<button
						type="button"
						data-testid="pit-apply-btn"
						onClick={applyDraft}
						className="rounded border border-primary bg-primary px-2 py-0.5 font-medium text-primary-foreground hover:opacity-90"
					>
						回到该时点
					</button>
					<div className="flex flex-wrap items-center gap-1">
						{presets.map((preset) =>
							preset.iso ? (
								<button
									key={preset.label}
									type="button"
									data-testid={`pit-preset-${preset.label}`}
									onClick={() => {
										const iso = preset.iso;
										if (!iso) return;
										setDraft(toShanghaiInputValue(iso));
										onChange(iso);
									}}
									className="rounded border border-border bg-surface-1 px-2 py-0.5 text-[11px] text-muted-foreground hover:bg-muted hover:text-foreground"
								>
									{preset.label}
								</button>
							) : null,
						)}
					</div>
				</div>
			) : null}
		</div>
	);
}
