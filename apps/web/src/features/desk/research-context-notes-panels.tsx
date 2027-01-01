import type { ReactNode } from "react";
import type { FixtureNote, FixtureResearch } from "../../api/types";
import { localTime } from "../../components/had-quote-ui";
import { TABULAR_NUMS } from "../../lib/ui";

const NOTE_KIND_LABELS: Record<string, string> = {
	prematch: "赛前判断",
	postmatch: "赛后复盘",
};

export function ResearchEvidencePanel({ data, evidenceSlot }: { data: FixtureResearch; evidenceSlot?: ReactNode }) {
	const endo = data.endogenous_features;
	return (
		<div className="space-y-4" data-testid="research-panel-evidence">
			<section
				aria-labelledby="research-lineup-heading"
				className="space-y-3 rounded-lg border border-border p-4"
				data-testid="research-panel-lineup"
			>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<h3 id="research-lineup-heading" className="text-sm font-medium">
						首发身价、赛程语境与半场分拆真 npxG
					</h3>
					<span
						data-testid="lineup-status-badge"
						className={
							data.half_npxg_card?.lineup_status === "confirmed"
								? "rounded bg-info/10 px-2 py-0.5 text-xs text-info"
								: "rounded border border-border px-2 py-0.5 text-xs text-muted-foreground"
						}
					>
						{data.half_npxg_card?.lineup_status === "confirmed"
							? "官方首发已确认"
							: data.half_npxg_card?.lineup_status === "expected"
								? "预计首发（待 -75m 确认）"
								: "未获取 · 待 -75m 官方首发"}
					</span>
				</div>
				<div className={`grid gap-3 text-xs sm:grid-cols-3 ${TABULAR_NUMS}`}>
					<div className="rounded border border-border bg-surface-1 p-2.5">
						<p className="mb-1 font-medium">首发与身价折损</p>
						<p className="text-muted-foreground">
							身价变化：
							{data.half_npxg_card?.lineup_value_drop_pct != null
								? `${data.half_npxg_card.lineup_value_drop_pct.toFixed(1)}%`
								: "待首发确认"}
						</p>
						{data.half_npxg_card?.home_lineup?.length || data.half_npxg_card?.away_lineup?.length ? (
							<p className="mt-1 text-muted-foreground">
								主 {data.half_npxg_card.home_lineup?.length ?? 0} 人 / 客 {data.half_npxg_card.away_lineup?.length ?? 0}{" "}
								人已登记
							</p>
						) : (
							<p className="mt-1 text-muted-foreground">名单：暂无已入库 11 人名单</p>
						)}
					</div>
					<div className="rounded border border-border bg-surface-1 p-2.5">
						<p className="mb-1 font-medium">半场真 npxG / 红牌减员</p>
						<p className="text-muted-foreground">
							主：H1 {data.half_npxg_card?.home_h1_npxg?.toFixed(2) ?? "—"} / H2{" "}
							{data.half_npxg_card?.home_h2_npxg?.toFixed(2) ?? "—"} · 红牌{" "}
							{data.half_npxg_card?.home_red_minutes == null ? "未知" : `${data.half_npxg_card.home_red_minutes}m`}
						</p>
						<p className="text-muted-foreground">
							客：H1 {data.half_npxg_card?.away_h1_npxg?.toFixed(2) ?? "—"} / H2{" "}
							{data.half_npxg_card?.away_h2_npxg?.toFixed(2) ?? "—"} · 红牌{" "}
							{data.half_npxg_card?.away_red_minutes == null ? "未知" : `${data.half_npxg_card.away_red_minutes}m`}
						</p>
					</div>
					<div className="rounded border border-border bg-surface-1 p-2.5">
						<p className="mb-1 font-medium">伤停、赛程间隔与气象</p>
						<p className="text-muted-foreground">
							伤停：{data.half_npxg_card?.injuries?.length ? data.half_npxg_card.injuries.join("、") : "暂无"}
						</p>
						<p className="text-muted-foreground">
							休息间隔：
							{data.half_npxg_card?.home_rest_days != null
								? `主 ${data.half_npxg_card.home_rest_days.toFixed(1)}天`
								: "主暂无"}
							{" / "}
							{data.half_npxg_card?.away_rest_days != null
								? `客 ${data.half_npxg_card.away_rest_days.toFixed(1)}天`
								: "客暂无"}
						</p>
						<p className="text-muted-foreground">
							气象/阶段：{data.half_npxg_card?.weather_summary ?? "暂无严格赛前预报"}
							{data.half_npxg_card?.motivation_note ? ` · ${data.half_npxg_card.motivation_note}` : ""}
						</p>
					</div>
				</div>

				{endo ? (
					<div
						data-testid="endogenous-features-card"
						className={`grid gap-3 rounded border border-border bg-surface-1 p-2.5 text-xs sm:grid-cols-3 ${TABULAR_NUMS}`}
					>
						<div>
							<p className="mb-0.5 font-medium">球场与客队旅途</p>
							<p className="text-muted-foreground">
								{endo.venue_name ?? "未知球场"}
								{endo.stadium_cluster ? ` · 簇 ${endo.stadium_cluster}` : ""}
							</p>
							<p className="text-muted-foreground">
								客队旅途：{endo.away_travel_km != null ? `${Math.round(endo.away_travel_km)} km` : "—"}
							</p>
						</div>
						<div>
							<p className="mb-0.5 font-medium">休息差（PIT）</p>
							<p className="text-muted-foreground">
								主 {endo.home_rest_hours != null ? `${endo.home_rest_hours.toFixed(0)}h` : "—"} · 客{" "}
								{endo.away_rest_hours != null ? `${endo.away_rest_hours.toFixed(0)}h` : "—"}
							</p>
							<p className="text-muted-foreground">
								净休息差：
								{endo.rest_diff_hours != null
									? `${endo.rest_diff_hours >= 0 ? "+" : ""}${endo.rest_diff_hours.toFixed(0)}h`
									: "—"}
							</p>
						</div>
						<div>
							<p className="mb-0.5 font-medium">主裁判历史先验</p>
							<p className="text-muted-foreground">
								{endo.referee_name ?? "待公布"}
								{endo.referee_prior_matches != null ? `（样本 ${endo.referee_prior_matches} 场）` : ""}
							</p>
							<p className="text-muted-foreground">
								点球 {endo.referee_penalty_rate != null ? `${endo.referee_penalty_rate.toFixed(2)}/场` : "—"} · 红牌{" "}
								{endo.referee_red_card_rate != null ? `${endo.referee_red_card_rate.toFixed(2)}/场` : "—"}
							</p>
						</div>
					</div>
				) : null}
			</section>
			{evidenceSlot}
		</div>
	);
}

export function ResearchNotesPanel({
	asOf,
	noteKind,
	noteBody,
	noteError,
	isSaving,
	isPending,
	notes,
	onKindChange,
	onBodyChange,
	onSubmit,
}: {
	asOf: string | null;
	noteKind: "prematch" | "postmatch";
	noteBody: string;
	noteError: string | null;
	isSaving: boolean;
	isPending: boolean;
	notes: readonly FixtureNote[] | undefined;
	onKindChange: (kind: "prematch" | "postmatch") => void;
	onBodyChange: (body: string) => void;
	onSubmit: () => void;
}) {
	return (
		<section
			aria-labelledby="research-notes-heading"
			className="space-y-4 rounded-lg border border-border p-4"
			data-testid="research-panel-notes"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h3 id="research-notes-heading" className="text-sm font-medium">
					单场人工研判笔记（RPO=0 · 只追加不可改写）
				</h3>
				{asOf ? (
					<span className="rounded border border-warning/40 bg-warning/10 px-2 py-0.5 text-[11px] text-foreground">
						回放态仅展示截点前历史笔记
					</span>
				) : null}
			</div>

			<form
				className="space-y-2 rounded-md border border-border bg-surface-1 p-3 text-xs"
				onSubmit={(event) => {
					event.preventDefault();
					if (asOf || !noteBody.trim()) return;
					onSubmit();
				}}
			>
				<div className="flex flex-wrap items-center gap-2">
					<select
						data-testid="note-kind-select"
						aria-label="笔记类型"
						disabled={Boolean(asOf)}
						value={noteKind}
						onChange={(e) => onKindChange(e.target.value as "prematch" | "postmatch")}
						className="rounded border border-border bg-card px-2 py-1 text-xs text-foreground disabled:opacity-50"
					>
						<option value="prematch">赛前判断</option>
						<option value="postmatch">赛后复盘</option>
					</select>
					<span className="text-[11px] text-muted-foreground">提交后写入工作台 RPO=0 库，附不可篡改时间戳。</span>
				</div>
				<textarea
					data-testid="note-body-input"
					rows={3}
					disabled={Boolean(asOf)}
					placeholder={asOf ? "PIT 回放态已禁用新增笔记" : "记录盘面观察、伤停线索或赛后复盘结论…"}
					value={noteBody}
					onChange={(e) => onBodyChange(e.target.value)}
					className="w-full rounded border border-border bg-card px-2.5 py-1.5 text-xs text-foreground placeholder:text-muted-foreground disabled:opacity-50"
				/>
				{noteError ? <p className="text-[11px] text-destructive">{noteError}</p> : null}
				<button
					type="submit"
					data-testid="note-submit-btn"
					disabled={Boolean(asOf) || !noteBody.trim() || isSaving}
					className="rounded bg-primary px-3 py-1 font-medium text-primary-foreground hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50"
				>
					{isSaving ? "保存中…" : "追加研判笔记"}
				</button>
			</form>

			{isPending ? (
				<p className="text-xs text-muted-foreground">读取笔记中…</p>
			) : notes && notes.length > 0 ? (
				<ul className="space-y-2" data-testid="fixture-notes-list">
					{notes.map((note) => (
						<li key={note.id} className="rounded-md border border-border bg-card p-3 text-xs">
							<div className="mb-1 flex items-center justify-between gap-2 text-[11px] text-muted-foreground">
								<span className="rounded bg-surface-2 px-1.5 py-0.5 font-medium text-foreground">
									{NOTE_KIND_LABELS[note.note_kind] ?? note.note_kind}
								</span>
								<span className={TABULAR_NUMS}>
									{localTime(note.created_at)}（{note.created_at.slice(0, 10)}）
								</span>
							</div>
							<p className="whitespace-pre-wrap leading-relaxed text-foreground">{note.body}</p>
						</li>
					))}
				</ul>
			) : (
				<p className="rounded border border-dashed border-border p-4 text-center text-xs text-muted-foreground">
					本场暂无人工研判笔记。
				</p>
			)}
		</section>
	);
}
