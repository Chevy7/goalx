import { useMutation } from "@tanstack/react-query";
import { useState } from "react";
import type {
	DrawResultPreview,
	DrawResultView,
	DrawSyncStatus,
	PendingDrawFixture,
	TodayFixture,
} from "../../api/types";
import { errorText, localTime, shortTime, TABULAR_NUMS } from "../../lib/ui";
import { importDrawResults, previewDrawResults, runDrawSync } from "./queries";

type DrawForm = {
	fixtureId: string;
	homeGoals: string;
	awayGoals: string;
	isVoid: boolean;
	voidReason: string;
	correctionReason: string;
};

const EMPTY_DRAW_FORM: DrawForm = {
	fixtureId: "",
	homeGoals: "",
	awayGoals: "",
	isVoid: false,
	voidReason: "",
	correctionReason: "",
};

export interface DrawResultsSyncPanelProps {
	drawSyncData: DrawSyncStatus | undefined;
	drawSyncError: boolean;
	drawResultsData: readonly DrawResultView[] | undefined;
	drawResultsError: boolean;
	pendingDrawData: readonly PendingDrawFixture[] | undefined;
	todayData: readonly TodayFixture[] | undefined;
	pendingFixtures: readonly {
		fixture_id: number;
		match_code: string | null;
		home_team: string;
		away_team: string;
		kickoff_utc: string;
		has_open_bet: boolean;
	}[];
	openFixtureIds: ReadonlySet<number>;
	onMessage: (message: string | null) => void;
	onRefresh: () => void;
}

export function DrawResultsSyncPanel({
	drawSyncData,
	drawSyncError,
	drawResultsData,
	drawResultsError,
	pendingDrawData,
	todayData,
	pendingFixtures,
	openFixtureIds,
	onMessage,
	onRefresh,
}: DrawResultsSyncPanelProps) {
	const [drawForm, setDrawForm] = useState<DrawForm>(EMPTY_DRAW_FORM);
	const [preview, setPreview] = useState<DrawResultPreview | null>(null);

	const syncNow = useMutation({
		mutationFn: () => runDrawSync(),
		onSuccess: (status) => {
			const run = status.last_run;
			onMessage(
				run
					? `同步完成：新落库 ${run.imported} 场、一致 ${run.unchanged} 场、待人工 ${run.pending_manual.length} 场（来源 ${run.source}）`
					: "同步完成（无记录）",
			);
			onRefresh();
		},
		onError: (error) => onMessage(`同步失败：${errorText(error)}`),
	});

	function drawPayload() {
		return {
			source: "manual",
			results: [
				{
					fixture_id: Number(drawForm.fixtureId),
					home_goals: Number(drawForm.homeGoals),
					away_goals: Number(drawForm.awayGoals),
					void: drawForm.isVoid,
					void_reason: drawForm.isVoid && drawForm.voidReason.trim() !== "" ? drawForm.voidReason.trim() : null,
					correction_reason: drawForm.correctionReason.trim() === "" ? null : drawForm.correctionReason.trim(),
				},
			],
		};
	}

	const doPreview = useMutation({
		mutationFn: () => previewDrawResults(drawPayload()),
		onSuccess: (data) => {
			setPreview(data);
			onMessage(null);
		},
		onError: (error) => onMessage(`预览失败：${errorText(error)}`),
	});

	const importResult = useMutation({
		mutationFn: () => importDrawResults(drawPayload()),
		onSuccess: (result) => {
			onMessage(`已导入 ${result.imported} 条开奖结果（更正已原子重算与冲正）`);
			setPreview(null);
			setDrawForm(EMPTY_DRAW_FORM);
			onRefresh();
		},
		onError: (error) => onMessage(`导入失败：${errorText(error)}`),
	});

	const fixtureOptionsMap = new Map<number, string>();
	for (const fixture of todayData ?? []) {
		fixtureOptionsMap.set(fixture.fixture_id, `${fixture.match_code} ${fixture.home_team} vs ${fixture.away_team}`);
	}
	for (const pendingItem of pendingDrawData ?? []) {
		if (!fixtureOptionsMap.has(pendingItem.fixture_id)) {
			const code = pendingItem.match_code ?? `#${pendingItem.fixture_id}`;
			fixtureOptionsMap.set(pendingItem.fixture_id, `${code} ${pendingItem.home_team} vs ${pendingItem.away_team}`);
		}
	}
	const fixtureOptions = [...fixtureOptionsMap.entries()].map(([value, label]) => ({ value, label }));
	const openBetFixtures = Array.from(openFixtureIds)
		.filter((fixtureId) => !fixtureOptionsMap.has(fixtureId))
		.map((fixtureId) => ({ value: fixtureId, label: `#${fixtureId}（历史在途场次）` }));
	const existing = drawResultsData?.find((row) => row.fixture_id === Number(drawForm.fixtureId));

	return (
		<section
			aria-labelledby="bets-results-heading"
			className="rounded-lg border border-border p-4"
			data-testid="section-results"
		>
			<h2 id="bets-results-heading" className="mb-1 text-sm font-medium">
				赛果同步
			</h2>
			<p className="mb-4 text-xs text-muted-foreground">
				开奖为唯一事实源（ADR-0001）；更正保留来源、旧新值与原因，已结记录经重算与差额冲正更新。
			</p>
			<div data-testid="sync-status" className="mb-4 rounded-md border border-border bg-card px-3 py-2.5 text-sm">
				{drawSyncError ? (
					<p className="text-xs text-muted-foreground">同步状态加载失败——同步触发仍可用。</p>
				) : drawSyncData ? (
					<>
						<div className="flex flex-wrap items-center gap-x-4 gap-y-1">
							{drawSyncData.last_run ? (
								<>
									<span>
										上次同步 <span className={TABULAR_NUMS}>{shortTime(drawSyncData.last_run.observed_at)}</span>（来源{" "}
										{drawSyncData.last_run.source}）
									</span>
									<span className={TABULAR_NUMS}>
										新 {drawSyncData.last_run.imported} / 一致 {drawSyncData.last_run.unchanged}
									</span>
								</>
							) : (
								<span className="text-muted-foreground">从未同步</span>
							)}
							<span className={TABULAR_NUMS}>待出 {drawSyncData.pending_results} 场</span>
							<button
								type="button"
								data-testid="sync-trigger"
								className="ml-auto rounded-md border border-border px-2.5 py-1 text-xs transition-colors hover:bg-muted disabled:opacity-50"
								disabled={syncNow.isPending}
								onClick={() => syncNow.mutate()}
							>
								{syncNow.isPending ? "同步中…" : "立即同步"}
							</button>
						</div>
						{drawSyncData.last_run && drawSyncData.last_run.pending_manual.length > 0 ? (
							<div className="mt-2 border-t border-border pt-2" data-testid="sync-pending-manual">
								<p className="mb-1 text-xs text-muted-foreground">
									待人工 {drawSyncData.last_run.pending_manual.length}{" "}
									场（无效场次/对不上/与已存不一致——不同步，人工兜底）
								</p>
								<ul className="space-y-0.5 text-xs text-muted-foreground">
									{drawSyncData.last_run.pending_manual.map((item) => (
										<li key={`${item.business_date}-${item.code}`} className={TABULAR_NUMS}>
											{item.business_date} {item.code}：{item.reason}
										</li>
									))}
								</ul>
							</div>
						) : null}
					</>
				) : (
					<p className="text-xs text-muted-foreground">同步状态加载中…</p>
				)}
			</div>

			<div className="mb-4" data-testid="draw-pending">
				<h3 className="mb-2 text-xs font-medium text-muted-foreground">
					待出赛果 <span className={TABULAR_NUMS}>{pendingFixtures.length}</span> 场（已开赛、无开奖）
				</h3>
				{drawResultsError ? (
					<p className="text-xs text-muted-foreground">开奖记录加载失败——待出判定暂缺。</p>
				) : pendingFixtures.length === 0 ? (
					<p className="text-xs text-muted-foreground">今日场次暂无待出赛果——已开赛场次会出现在这里。</p>
				) : (
					<ul className="space-y-1.5">
						{pendingFixtures.map((fixture) => (
							<li
								key={fixture.fixture_id}
								data-testid="draw-pending-row"
								className="flex flex-wrap items-center gap-2 rounded-md border border-border px-3 py-1.5 text-sm"
							>
								<span className="text-xs text-muted-foreground">{fixture.match_code}</span>
								<span>
									{fixture.home_team} vs {fixture.away_team}
								</span>
								<span className={`${TABULAR_NUMS} text-xs text-muted-foreground`}>
									{localTime(fixture.kickoff_utc)} 开赛
								</span>
								{fixture.has_open_bet ? (
									<span className="rounded bg-warning/10 px-1.5 py-0.5 text-xs text-foreground">挂未结注</span>
								) : null}
								<button
									type="button"
									aria-label={`录入 ${fixture.match_code}`}
									className="ml-auto rounded-md border border-border px-2 py-0.5 text-xs transition-colors hover:bg-muted"
									onClick={() => setDrawForm({ ...EMPTY_DRAW_FORM, fixtureId: String(fixture.fixture_id) })}
								>
									录入
								</button>
							</li>
						))}
					</ul>
				)}
			</div>

			<h3 className="mb-2 text-xs font-medium text-muted-foreground">人工录入（兜底/更正通道，官方口径）</h3>
			<form
				className="flex flex-wrap items-end gap-3 text-sm"
				onSubmit={(event) => {
					event.preventDefault();
					importResult.mutate();
				}}
			>
				<label className="flex flex-col gap-1">
					<span className="text-xs text-muted-foreground">场次</span>
					<select
						required
						data-testid="draw-fixture"
						className="w-56 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
						value={drawForm.fixtureId}
						onChange={(event) => setDrawForm({ ...drawForm, fixtureId: event.target.value })}
					>
						<option value="">选择场次…</option>
						{[...fixtureOptions, ...openBetFixtures].map((option) => (
							<option key={option.value} value={option.value}>
								{option.label}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1">
					<span className="text-xs text-muted-foreground">主队进球</span>
					<input
						required
						type="number"
						min={0}
						data-testid="draw-home"
						className="w-20 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
						value={drawForm.homeGoals}
						onChange={(event) => setDrawForm({ ...drawForm, homeGoals: event.target.value })}
					/>
				</label>
				<label className="flex flex-col gap-1">
					<span className="text-xs text-muted-foreground">客队进球</span>
					<input
						required
						type="number"
						min={0}
						data-testid="draw-away"
						className="w-20 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
						value={drawForm.awayGoals}
						onChange={(event) => setDrawForm({ ...drawForm, awayGoals: event.target.value })}
					/>
				</label>
				<label className="flex items-center gap-1 pb-1.5">
					<input
						type="checkbox"
						data-testid="draw-void"
						checked={drawForm.isVoid}
						onChange={(event) => setDrawForm({ ...drawForm, isVoid: event.target.checked })}
					/>
					<span className="text-xs text-muted-foreground">无效场次</span>
				</label>
				{drawForm.isVoid ? (
					<label className="flex flex-col gap-1">
						<span className="text-xs text-muted-foreground">无效原因</span>
						<input
							data-testid="draw-void-reason"
							className="w-32 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
							value={drawForm.voidReason}
							onChange={(event) => setDrawForm({ ...drawForm, voidReason: event.target.value })}
						/>
					</label>
				) : null}
				{existing ? (
					<label className="flex flex-col gap-1">
						<span className="text-xs text-muted-foreground">
							更正原因（已有 {existing.home_goals}:{existing.away_goals}
							{existing.void ? " 无效" : ""}，必填）
						</span>
						<input
							required
							data-testid="draw-correction-reason"
							className="w-44 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
							value={drawForm.correctionReason}
							onChange={(event) => setDrawForm({ ...drawForm, correctionReason: event.target.value })}
						/>
					</label>
				) : null}
				<button
					type="button"
					data-testid="draw-preview"
					className="rounded-md border border-border px-3 py-1.5 transition-colors hover:bg-muted disabled:opacity-40"
					disabled={
						doPreview.isPending ||
						drawForm.fixtureId === "" ||
						(!drawForm.isVoid && (drawForm.homeGoals === "" || drawForm.awayGoals === ""))
					}
					onClick={() => doPreview.mutate()}
				>
					影响预览
				</button>
				<button
					type="submit"
					data-testid="draw-import"
					className="rounded-md bg-primary px-3 py-1.5 font-medium text-primary-foreground disabled:opacity-40"
					disabled={
						importResult.isPending || (!drawForm.isVoid && (drawForm.homeGoals === "" || drawForm.awayGoals === ""))
					}
				>
					导入
				</button>
			</form>

			{preview ? (
				<div className="mt-4 rounded-md border border-border bg-muted/40 p-3 text-sm" data-testid="draw-preview-result">
					<p className="mb-2 font-medium">
						预览（只读，导入才执行重算与冲正）：
						{preview.results.map((change) => (
							<span key={change.fixture_id} className="ml-2 text-muted-foreground">
								#{change.fixture_id}
								{change.is_correction
									? ` 更正 ${change.previous?.["home_goals"]}:${change.previous?.["away_goals"]} → ${change.replacement["home_goals"]}:${change.replacement["away_goals"]}`
									: " 首次导入"}
							</span>
						))}
					</p>
					{preview.affected_bets.length === 0 ? (
						<p className="text-muted-foreground">无受影响注。</p>
					) : (
						<table className="w-full text-xs">
							<thead>
								<tr className="text-left text-muted-foreground">
									<th className="px-2 py-1">注</th>
									<th className="px-2 py-1">当前</th>
									<th className="px-2 py-1">投影</th>
									<th className="px-2 py-1">兑付差</th>
								</tr>
							</thead>
							<tbody>
								{preview.affected_bets.map((bet) => (
									<tr key={bet.bet_id} data-testid="preview-affected-row">
										<td className="px-2 py-1">#{bet.bet_id}</td>
										<td className="px-2 py-1">
											{bet.status_current}
											{bet.payout_current === null ? "" : ` ¥${bet.payout_current.toFixed(2)}`}
										</td>
										<td className="px-2 py-1">
											{bet.status_projected}
											{bet.payout_projected === null ? "" : ` ¥${bet.payout_projected.toFixed(2)}`}
										</td>
										<td className={`${TABULAR_NUMS} px-2 py-1`}>
											{bet.delta_payout === null
												? "—"
												: `${bet.delta_payout >= 0 ? "+" : ""}${bet.delta_payout.toFixed(2)}`}
										</td>
									</tr>
								))}
							</tbody>
						</table>
					)}
				</div>
			) : null}
		</section>
	);
}
