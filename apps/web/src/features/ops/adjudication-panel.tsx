import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import {
	type AdjudicationCreateInput,
	type AdjudicationQueueItem,
	createOpsAdjudication,
	fetchOpsAdjudications,
} from "../../api/goalx";
import { EmptyState } from "../../components/empty-state";
import { Badge } from "../../components/ui/badge";
import { Button } from "../../components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { opsAdjudicationsKey, opsSentinelKey } from "../../lib/query-keys";
import { formatBeijingTimestamp, TABULAR_NUMS } from "../../lib/ui";

const KIND_OPTIONS: readonly { value: AdjudicationCreateInput["kind"]; label: string }[] = [
	{ value: "catalog_orientation", label: "主客方向裁决 (catalog_orientation)" },
	{ value: "catalog_link", label: "链接覆写 (catalog_link)" },
	{ value: "settlement_conflict", label: "结算分歧 (settlement_conflict)" },
	{ value: "dual_claim", label: "双重认领 (dual_claim)" },
	{ value: "xg_pending", label: "xG 待核 (xg_pending)" },
	{ value: "admin_flag", label: "行政标记 (admin_flag)" },
];

const DECISION_OPTIONS: readonly { value: AdjudicationCreateInput["decision"]; label: string }[] = [
	{ value: "confirm", label: "确认 (confirm)" },
	{ value: "withdraw", label: "撤回 (withdraw)" },
	{ value: "force_link", label: "强制建链 (force_link)" },
	{ value: "defer", label: "延后待查 (defer)" },
];

function extractErrorMessage(err: unknown): string {
	if (err instanceof Error && err.message) return err.message;
	if (typeof err === "object" && err !== null && "detail" in err) {
		const detail = (err as { detail: unknown }).detail;
		if (typeof detail === "string" && detail.trim()) return detail;
		if (Array.isArray(detail)) {
			const messages = detail
				.map((item) =>
					typeof item === "object" && item !== null && "msg" in item ? String((item as { msg: unknown }).msg) : "",
				)
				.filter(Boolean);
			if (messages.length > 0) return messages.join("；");
		}
	}
	return "提交失败，请检查裁决参数后重试";
}

/**
 * Append-only cross-source identity adjudication workbench (Rule U6 / ADR-0012).
 * Displays side-by-side JC vs Source T fields, blocks contradictory orientation
 * rulings both client-side and via server 409 guard, and never renders edit/delete
 * actions on historical rows.
 */
const ADJUDICATION_PAGE_SIZE = 20;

export function AdjudicationPanel() {
	const queryClient = useQueryClient();
	const query = useQuery({ queryKey: opsAdjudicationsKey, queryFn: () => fetchOpsAdjudications(100) });

	const [queueQuery, setQueueQuery] = useState("");
	const [queuePage, setQueuePage] = useState(0);
	const [historyQuery, setHistoryQuery] = useState("");
	const [historyPage, setHistoryPage] = useState(0);
	const [selectedId, setSelectedId] = useState<string | null>(null);
	const [kind, setKind] = useState<AdjudicationCreateInput["kind"]>("catalog_orientation");
	const [decision, setDecision] = useState<AdjudicationCreateInput["decision"]>("confirm");
	const [reason, setReason] = useState("");
	const [evidenceRef, setEvidenceRef] = useState("");
	const [decidedBy, setDecidedBy] = useState("operator");
	const [feedback, setFeedback] = useState<{ kind: "ok" | "error"; text: string } | null>(null);

	const submitMutation = useMutation({
		mutationFn: createOpsAdjudication,
		onSuccess: (created) => {
			setFeedback({ kind: "ok", text: `已追加裁决 #${created.id}（${created.subject} / ${created.decision}）` });
			setReason("");
			setEvidenceRef("");
			setSelectedId(null);
			void queryClient.invalidateQueries({ queryKey: opsAdjudicationsKey });
			void queryClient.invalidateQueries({ queryKey: opsSentinelKey });
		},
		onError: (err) => {
			setFeedback({ kind: "error", text: extractErrorMessage(err) });
		},
	});

	if (query.isPending) {
		return <p className="text-sm text-muted-foreground">身份裁决队列加载中…</p>;
	}
	if (query.isError) {
		return (
			<EmptyState
				variant="not-available"
				message="无法读取身份裁决队列"
				hint="请确认后端研究库可访问后重试（空≠无）。"
			/>
		);
	}

	const data = query.data;
	const normQueueQuery = queueQuery.trim().toLowerCase();
	const filteredQueue = normQueueQuery
		? data.items.filter((item) =>
				`${item.jc_match_id} ${item.sid ?? ""} ${item.league_jc} ${item.home_jc} ${item.away_jc} ${item.home_srct ?? ""} ${item.away_srct ?? ""} ${item.status}`
					.toLowerCase()
					.includes(normQueueQuery),
			)
		: data.items;
	const queueTotalPages = Math.max(1, Math.ceil(filteredQueue.length / ADJUDICATION_PAGE_SIZE));
	const safeQueuePage = Math.min(queuePage, queueTotalPages - 1);
	const pagedQueue = filteredQueue.slice(
		safeQueuePage * ADJUDICATION_PAGE_SIZE,
		(safeQueuePage + 1) * ADJUDICATION_PAGE_SIZE,
	);

	const normHistoryQuery = historyQuery.trim().toLowerCase();
	const filteredHistory = normHistoryQuery
		? data.history.filter((row) =>
				`${row.id} ${row.subject} ${row.kind} ${row.decision} ${row.reason} ${row.evidence_ref} ${row.decided_by}`
					.toLowerCase()
					.includes(normHistoryQuery),
			)
		: data.history;
	const historyTotalPages = Math.max(1, Math.ceil(filteredHistory.length / ADJUDICATION_PAGE_SIZE));
	const safeHistoryPage = Math.min(historyPage, historyTotalPages - 1);
	const pagedHistory = filteredHistory.slice(
		safeHistoryPage * ADJUDICATION_PAGE_SIZE,
		(safeHistoryPage + 1) * ADJUDICATION_PAGE_SIZE,
	);

	const selected = selectedId ? (data.items.find((item) => item.jc_match_id === selectedId) ?? null) : null;
	const isOrientationUnlinked =
		selected !== null && kind === "catalog_orientation" && decision === "confirm" && selected.status !== "linked";
	const isOrientationContradiction =
		selected !== null &&
		kind === "catalog_orientation" &&
		decision === "confirm" &&
		selected.orientation_confirm_blocked;
	const existingRulingForKind = selected?.active_rulings[kind];

	function openRow(item: AdjudicationQueueItem) {
		setSelectedId(item.jc_match_id);
		setFeedback(null);
		if (item.status === "linked") {
			setKind("catalog_orientation");
			setDecision("confirm");
		} else {
			setKind("catalog_link");
			setDecision("defer");
		}
	}

	function handleSubmit(event: React.FormEvent) {
		event.preventDefault();
		if (!selected || isOrientationContradiction || isOrientationUnlinked) return;
		const cleanReason = reason.trim();
		const cleanRef = evidenceRef.trim();
		if (!cleanReason || !cleanRef) {
			setFeedback({ kind: "error", text: "请填写裁决理由与证据出处。" });
			return;
		}
		setFeedback(null);
		submitMutation.mutate({
			subject: selected.jc_match_id,
			kind,
			decision,
			sid: selected.sid,
			reason: cleanReason,
			evidence_ref: cleanRef,
			decided_by: decidedBy.trim() || "operator",
			supersedes: selected.active_rulings[kind]?.id ?? null,
		});
	}

	return (
		<div className="space-y-4">
			{data.status === "degraded" ? (
				<div
					role="status"
					data-testid="adjudication-degraded-banner"
					className="rounded-md border border-warning/40 bg-card px-3 py-2 text-xs text-warning"
				>
					降级提示：身份目录表不可用（{data.degraded_reason ?? "degraded"}），当前无法核验待裁清单。
				</div>
			) : null}

			{feedback ? (
				<p
					role={feedback.kind === "error" ? "alert" : "status"}
					data-testid="adjudication-feedback"
					className={
						feedback.kind === "error"
							? "rounded-md border border-destructive/40 bg-card px-3 py-2 text-xs text-destructive"
							: "rounded-md border border-success/40 bg-card px-3 py-2 text-xs text-success"
					}
				>
					{feedback.text}
				</p>
			) : null}

			<div className="rounded-md border border-border bg-card">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium text-foreground">待核队列（运行面 / 竞彩 vs 源T 并排比对）</h3>
					<div className="flex items-center gap-2">
						<input
							type="search"
							data-testid="adjudication-queue-search"
							aria-label="搜索待核队列"
							placeholder="搜索队名/ID/联赛"
							value={queueQuery}
							onChange={(event) => {
								setQueueQuery(event.target.value);
								setQueuePage(0);
							}}
							className="w-44 rounded-md border border-input bg-background px-2 py-1 text-xs"
						/>
						<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
							{filteredQueue.length}/{data.items.length} 条
						</span>
					</div>
				</div>
				{filteredQueue.length === 0 ? (
					<div className="p-4">
						<EmptyState
							variant="no-data"
							message={normQueueQuery ? "无匹配待裁身份记录" : "当前无待裁身份冲突"}
							hint="仅展示未链、非 strict 或存在换向/比分分歧的行。"
						/>
					</div>
				) : (
					<>
						<div className="overflow-x-auto">
							<Table data-density="compact" data-testid="adjudication-queue-table">
								<TableHeader>
									<TableRow>
										<TableHead>MatchID / 联赛</TableHead>
										<TableHead>竞彩主客</TableHead>
										<TableHead>源T 主客 / SID</TableHead>
										<TableHead>比分与状态</TableHead>
										<TableHead>标签</TableHead>
										<TableHead className="text-right">操作</TableHead>
									</TableRow>
								</TableHeader>
								<TableBody>
									{pagedQueue.map((item) => {
										const isSelected = selected?.jc_match_id === item.jc_match_id;
										return (
											<TableRow
												key={item.jc_match_id}
												data-testid={`adj-row-${item.jc_match_id}`}
												className={isSelected ? "bg-accent/50" : undefined}
											>
												<TableCell className={TABULAR_NUMS}>
													<div className="font-medium">{item.jc_match_id}</div>
													<div className="text-xs text-muted-foreground">
														{item.league_jc} · {item.last_change_date}
													</div>
												</TableCell>
												<TableCell>
													<div>
														{item.home_jc} vs {item.away_jc}
													</div>
													{item.jc_score ? (
														<div className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>官方 {item.jc_score}</div>
													) : null}
												</TableCell>
												<TableCell>
													{item.home_srct || item.away_srct ? (
														<div>
															{item.home_srct ?? "—"} vs {item.away_srct ?? "—"}
														</div>
													) : (
														<span className="text-muted-foreground">未链</span>
													)}
													<div className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
														{item.sid ?? "无 sid"} · {item.league_srct}
													</div>
												</TableCell>
												<TableCell>
													<div className="text-xs">{item.status}</div>
													<div className="text-xs text-muted-foreground">
														{item.score_check ?? "—"}
														{item.srct_score ? ` (${item.srct_score})` : ""}
													</div>
												</TableCell>
												<TableCell>
													<div className="flex flex-wrap gap-1">
														{item.pool_order === "reversed" ? (
															<Badge variant="outline" className="text-warning">
																pool_order=reversed
															</Badge>
														) : null}
														{item.score_reversed ? (
															<Badge variant="outline" className="text-warning">
																score_reversed
															</Badge>
														) : null}
														{item.orientation_confirm_blocked ? (
															<Badge variant="outline" className="text-destructive">
																禁矛盾换向
															</Badge>
														) : null}
														{Object.entries(item.active_rulings).map(([rKind, rVal]) => (
															<Badge key={rKind} variant="secondary">
																已裁:{rVal.decision}
															</Badge>
														))}
													</div>
												</TableCell>
												<TableCell className="text-right">
													<Button
														type="button"
														size="sm"
														variant="outline"
														data-testid={`adj-select-${item.jc_match_id}`}
														onClick={() => openRow(item)}
													>
														裁决
													</Button>
												</TableCell>
											</TableRow>
										);
									})}
								</TableBody>
							</Table>
						</div>
						{queueTotalPages > 1 ? (
							<div className="flex items-center justify-end gap-2 border-t border-border px-3 py-2 text-xs">
								<Button
									type="button"
									size="sm"
									variant="outline"
									data-testid="adj-queue-prev"
									disabled={safeQueuePage === 0}
									onClick={() => setQueuePage((p) => Math.max(0, p - 1))}
								>
									上一页
								</Button>
								<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
									{safeQueuePage + 1} / {queueTotalPages}
								</span>
								<Button
									type="button"
									size="sm"
									variant="outline"
									data-testid="adj-queue-next"
									disabled={safeQueuePage + 1 >= queueTotalPages}
									onClick={() => setQueuePage((p) => Math.min(queueTotalPages - 1, p + 1))}
								>
									下一页
								</Button>
							</div>
						) : null}
					</>
				)}
			</div>

			{selected ? (
				<form
					onSubmit={handleSubmit}
					data-testid="adjudication-form"
					className="space-y-3 rounded-md border border-border bg-surface-2 p-4"
				>
					<div className="flex flex-wrap items-center justify-between gap-2">
						<h4 className="text-sm font-medium">
							追加裁决：{selected.jc_match_id}（{selected.home_jc} vs {selected.away_jc}）
						</h4>
						<Button type="button" size="sm" variant="ghost" onClick={() => setSelectedId(null)}>
							取消
						</Button>
					</div>

					<div className="grid gap-3 md:grid-cols-3">
						<label className="space-y-1 text-xs">
							<span className="text-muted-foreground">裁决类型</span>
							<select
								value={kind}
								onChange={(e) => setKind(e.target.value as AdjudicationCreateInput["kind"])}
								data-testid="adj-kind-select"
								className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground"
							>
								{KIND_OPTIONS.map((opt) => (
									<option key={opt.value} value={opt.value}>
										{opt.label}
									</option>
								))}
							</select>
						</label>

						<label className="space-y-1 text-xs">
							<span className="text-muted-foreground">裁决结论</span>
							<select
								value={decision}
								onChange={(e) => setDecision(e.target.value as AdjudicationCreateInput["decision"])}
								data-testid="adj-decision-select"
								className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground"
							>
								{DECISION_OPTIONS.map((opt) => (
									<option key={opt.value} value={opt.value}>
										{opt.label}
									</option>
								))}
							</select>
						</label>

						<label className="space-y-1 text-xs">
							<span className="text-muted-foreground">裁决人</span>
							<input
								type="text"
								value={decidedBy}
								onChange={(e) => setDecidedBy(e.target.value)}
								className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground"
							/>
						</label>
					</div>

					{isOrientationContradiction ? (
						<p
							role="alert"
							data-testid="adj-contradiction-warning"
							className="rounded-md border border-destructive/50 bg-card px-3 py-2 text-xs text-destructive"
						>
							{selected.orientation_block_reason ?? "行自身名字与非对称比分均否认换向，禁止施加矛盾方向裁决"}
						</p>
					) : isOrientationUnlinked ? (
						<p
							role="alert"
							data-testid="adj-unlinked-warning"
							className="rounded-md border border-warning/50 bg-card px-3 py-2 text-xs text-warning"
						>
							方向裁决（confirm）的对象须为已链（linked）记录，请改用 catalog_link 或 defer。
						</p>
					) : existingRulingForKind ? (
						<p
							data-testid="adj-supersedes-hint"
							className="rounded-md border border-border bg-card px-3 py-2 text-xs text-muted-foreground"
						>
							该对象同类型已有生效裁决 #{existingRulingForKind.id}（{existingRulingForKind.decision}
							）；提交后将追加新版本行并标记 supersedes #{existingRulingForKind.id}（原记录保留）。
						</p>
					) : null}

					<div className="grid gap-3 md:grid-cols-2">
						<label className="space-y-1 text-xs">
							<span className="text-muted-foreground">裁决理由（必填）</span>
							<input
								type="text"
								value={reason}
								onChange={(e) => setReason(e.target.value)}
								data-testid="adj-reason-input"
								placeholder="例：足彩官方名单序核实主客反序"
								className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground"
							/>
						</label>
						<label className="space-y-1 text-xs">
							<span className="text-muted-foreground">证据出处（必填）</span>
							<input
								type="text"
								value={evidenceRef}
								onChange={(e) => setEvidenceRef(e.target.value)}
								data-testid="adj-evidence-input"
								placeholder="例：manual-check-20261225"
								className="w-full rounded-md border border-input bg-card px-2 py-1.5 text-sm text-foreground"
							/>
						</label>
					</div>

					<div className="flex items-center justify-end gap-2">
						<Button
							type="submit"
							size="sm"
							data-testid="adj-submit-button"
							disabled={submitMutation.isPending || isOrientationContradiction || isOrientationUnlinked}
						>
							{submitMutation.isPending ? "写入中…" : "确认追加裁决账"}
						</Button>
					</div>
				</form>
			) : null}

			<div className="rounded-md border border-border bg-card">
				<div className="flex flex-wrap items-center justify-between gap-2 border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium text-foreground">人工裁决账（append-only · 仅可追加不可删改）</h3>
					<div className="flex items-center gap-2">
						<input
							type="search"
							data-testid="adjudication-history-search"
							aria-label="搜索历史裁决"
							placeholder="搜索对象/理由/裁决人"
							value={historyQuery}
							onChange={(event) => {
								setHistoryQuery(event.target.value);
								setHistoryPage(0);
							}}
							className="w-44 rounded-md border border-input bg-background px-2 py-1 text-xs"
						/>
						<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
							{filteredHistory.length}/{data.history.length} 条
						</span>
					</div>
				</div>
				{filteredHistory.length === 0 ? (
					<p className="p-4 text-xs text-muted-foreground">
						{normHistoryQuery ? "无匹配历史裁决记录。" : "暂无历史裁决记录。"}
					</p>
				) : (
					<>
						<div className="overflow-x-auto">
							<Table data-density="compact" data-testid="adjudication-history-table">
								<TableHeader>
									<TableRow>
										<TableHead>ID</TableHead>
										<TableHead>对象 / 类型</TableHead>
										<TableHead>结论</TableHead>
										<TableHead>理由与出处</TableHead>
										<TableHead>裁决人 / 时点</TableHead>
									</TableRow>
								</TableHeader>
								<TableBody>
									{pagedHistory.map((row) => (
										<TableRow key={row.id}>
											<TableCell className={TABULAR_NUMS}>
												#{row.id}
												{row.supersedes ? (
													<span className="ml-1 text-[11px] text-muted-foreground">→ #{row.supersedes}</span>
												) : null}
											</TableCell>
											<TableCell className={TABULAR_NUMS}>
												<div>{row.subject}</div>
												<div className="text-xs text-muted-foreground">{row.kind}</div>
											</TableCell>
											<TableCell>
												<Badge variant="outline">{row.decision}</Badge>
											</TableCell>
											<TableCell>
												<div>{row.reason}</div>
												<div className="text-xs text-muted-foreground">{row.evidence_ref}</div>
											</TableCell>
											<TableCell className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
												<div>{row.decided_by}</div>
												<div>{formatBeijingTimestamp(row.decided_at)}</div>
											</TableCell>
										</TableRow>
									))}
								</TableBody>
							</Table>
						</div>
						{historyTotalPages > 1 ? (
							<div className="flex items-center justify-end gap-2 border-t border-border px-3 py-2 text-xs">
								<Button
									type="button"
									size="sm"
									variant="outline"
									data-testid="adj-history-prev"
									disabled={safeHistoryPage === 0}
									onClick={() => setHistoryPage((p) => Math.max(0, p - 1))}
								>
									上一页
								</Button>
								<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
									{safeHistoryPage + 1} / {historyTotalPages}
								</span>
								<Button
									type="button"
									size="sm"
									variant="outline"
									data-testid="adj-history-next"
									disabled={safeHistoryPage + 1 >= historyTotalPages}
									onClick={() => setHistoryPage((p) => Math.min(historyTotalPages - 1, p + 1))}
								>
									下一页
								</Button>
							</div>
						) : null}
					</>
				)}
			</div>
		</div>
	);
}
