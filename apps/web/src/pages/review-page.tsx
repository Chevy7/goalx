import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useRouterState } from "@tanstack/react-router";
import { Fragment, useEffect, useMemo, useState } from "react";
import {
	fetchFixtureEvidence,
	fetchReviewQueue,
	type ReviewQueueItem,
	submitBlindReview,
	submitReviewVerdict,
	type TrackTriple,
} from "../api/goalx";
import { PageFrame } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { fixtureEvidenceKey, reviewQueueKey } from "../lib/query-keys";
import { pct, shortTime, TABULAR_NUMS } from "../lib/ui";

/**
 * 票 14 / WC-08：复核页（复核上下文就地展开 + `?fixtureId=` 深链 + 严格对称真匿名盲评）。
 *
 * - 复核队列：支持行内展开查看三轨概率向量、存证情报时间线、完场官方比分与「打开单场深研」直达；
 * - 盲评：提交前彻底隐藏一切轨道识别文案（无“量化模型/情报线/scout/analyst/ML/LLM”字样或时间指纹），
 *   甲/乙卡片完全对称；缺任一轨时诚实禁用双侧投票；提交后才揭晓归属与推理依据。
 */

const VERDICTS = [
	{ value: "key_contribution", label: "关键贡献" },
	{ value: "irrelevant", label: "无关" },
	{ value: "misleading", label: "误导" },
] as const;

function biweekCycle(now = new Date()): string {
	const start = Date.UTC(now.getUTCFullYear(), 0, 1);
	const day = Math.floor((now.getTime() - start) / 86_400_000);
	return `${now.getUTCFullYear()}-B${Math.floor(day / 14) + 1}`;
}

function parseFixtureIdSearch(rawSearch: Record<string, unknown>): number | null {
	const raw = rawSearch["fixtureId"];
	if (typeof raw === "number" && Number.isSafeInteger(raw) && raw > 0) return raw;
	if (typeof raw === "string" && /^[1-9]\d*$/u.test(raw.trim())) return Number(raw.trim());
	return null;
}

function QueueRow({ item, defaultExpanded = false }: { item: ReviewQueueItem; defaultExpanded?: boolean }) {
	const queryClient = useQueryClient();
	const [expanded, setExpanded] = useState(defaultExpanded);
	const [message, setMessage] = useState<string | null>(null);

	useEffect(() => {
		if (defaultExpanded) {
			setExpanded(true);
		}
	}, [defaultExpanded]);

	const verdict = useMutation({
		mutationFn: (classification: string) =>
			submitReviewVerdict(item.id, {
				classification: classification as "key_contribution" | "irrelevant" | "misleading",
			}),
		onSuccess: () => {
			setMessage("已记录（只进评测集）");
			void queryClient.invalidateQueries({ queryKey: reviewQueueKey });
		},
		onError: () => setMessage("提交失败，稍后重试"),
	});

	const tracks = item.tracks ?? {};
	const intels = item.intels ?? [];

	return (
		<Fragment>
			<tr data-testid="review-queue-row" data-fixture-id={item.fixture_id}>
				<td className="border-t border-border px-2 py-2">
					<div className="flex flex-wrap items-center gap-2">
						<span className="font-medium">
							{item.home_team} vs {item.away_team}
						</span>
						<span className="text-xs text-muted-foreground">{item.competition}</span>
						{item.final_score ? (
							<span className={`rounded bg-muted px-1.5 py-0.5 text-xs ${TABULAR_NUMS}`}>完场 {item.final_score}</span>
						) : null}
					</div>
					<div className="mt-1 flex flex-wrap items-center gap-2 text-xs">
						<button
							type="button"
							aria-expanded={expanded}
							data-testid={`review-expand-${item.id}`}
							onClick={() => setExpanded((prev) => !prev)}
							className="text-info underline-offset-2 hover:underline"
						>
							{expanded ? "收起上下文" : "展开三轨与情报"}
						</button>
						<Link
							to="/fixtures/$id"
							params={{ id: String(item.fixture_id) }}
							data-testid={`review-open-research-${item.fixture_id}`}
							className="text-info underline-offset-2 hover:underline"
						>
							打开单场深研
						</Link>
					</div>
				</td>
				<td className="border-t border-border px-2 py-2 text-xs">
					{item.route === "pre_match" ? "赛前分歧" : "赛后一对一错"}
					{item.js_value !== null ? (
						<span className={`${TABULAR_NUMS} ml-1`}>JS {item.js_value.toFixed(3)}</span>
					) : null}
				</td>
				<td className="border-t border-border px-2 py-2 text-xs text-muted-foreground">{shortTime(item.created_at)}</td>
				<td className="border-t border-border px-2 py-2">
					<div className="flex flex-wrap items-center gap-1.5">
						{VERDICTS.map((v) => (
							<button
								key={v.value}
								type="button"
								data-testid={`verdict-${v.value}`}
								disabled={verdict.isPending}
								className="rounded-md border border-border px-2 py-1 text-xs transition-colors hover:bg-muted disabled:opacity-40"
								onClick={() => verdict.mutate(v.value)}
							>
								{v.label}
							</button>
						))}
						{message ? <span className="text-xs text-info">{message}</span> : null}
					</div>
				</td>
			</tr>
			{expanded ? (
				<tr data-testid={`review-context-${item.id}`} className="bg-surface-2/60 text-xs">
					<td colSpan={4} className="border-t border-border px-3 py-3">
						<div className="grid gap-3 md:grid-cols-2">
							<div className="space-y-1.5">
								<div className="font-medium text-foreground">
									三轨概率对照 · 完场比分：{item.final_score ?? "未完场"}
								</div>
								{(
									[
										["ml", "ML 量化轨"],
										["llm", "LLM 情报轨"],
										["fused", "Fused 融合轨"],
									] as const
								).map(([key, label]) => {
									const tr = tracks[key] ?? null;
									return (
										<div
											key={key}
											className="flex items-center justify-between rounded border border-border bg-card px-2 py-1"
										>
											<span className="text-muted-foreground">{label}</span>
											{tr ? (
												<span className={TABULAR_NUMS}>
													胜 {pct(tr.h, 1)} / 平 {pct(tr.d, 1)} / 负 {pct(tr.a, 1)}
												</span>
											) : (
												<span className="text-muted-foreground">未生成</span>
											)}
										</div>
									);
								})}
							</div>
							<div className="space-y-1.5">
								<div className="font-medium text-foreground">存证情报时间线（{intels.length} 条）</div>
								{intels.length === 0 ? (
									<p className="text-muted-foreground">暂无已归档情报记录。</p>
								) : (
									<ul className="space-y-1">
										{intels.map((intel) => (
											<li
												key={`${intel.source}-${intel.collected_at}-${intel.text.slice(0, 20)}`}
												className="rounded border border-border bg-card px-2 py-1"
											>
												<div className={`text-[11px] text-muted-foreground ${TABULAR_NUMS}`}>
													[{intel.source}] {shortTime(intel.collected_at)}
												</div>
												<div className="text-foreground">{intel.text}</div>
											</li>
										))}
									</ul>
								)}
							</div>
						</div>
					</td>
				</tr>
			) : null}
		</Fragment>
	);
}

const REVIEW_PAGE_SIZE = 20;

function BlindReviewPanel({ initialFixtureId }: { initialFixtureId: number | null }) {
	const cycle = useMemo(() => biweekCycle(), []);
	const queueQuery = useQuery({ queryKey: reviewQueueKey, queryFn: fetchReviewQueue });
	const items = queueQuery.data?.items ?? [];
	const [fixtureId, setFixtureId] = useState<number | null>(initialFixtureId);
	const [blindQuery, setBlindQuery] = useState("");
	const [blindPage, setBlindPage] = useState(0);

	const normBlindQuery = blindQuery.trim().toLowerCase();
	const filteredBlindItems = useMemo(
		() =>
			normBlindQuery
				? items.filter((item) =>
						`${item.fixture_id} ${item.home_team} ${item.away_team} ${item.competition ?? ""} ${item.route}`
							.toLowerCase()
							.includes(normBlindQuery),
					)
				: items,
		[items, normBlindQuery],
	);
	const blindTotalPages = Math.max(1, Math.ceil(filteredBlindItems.length / REVIEW_PAGE_SIZE));
	const safeBlindPage = Math.min(blindPage, blindTotalPages - 1);
	const pagedBlindItems = filteredBlindItems.slice(
		safeBlindPage * REVIEW_PAGE_SIZE,
		(safeBlindPage + 1) * REVIEW_PAGE_SIZE,
	);

	useEffect(() => {
		if (initialFixtureId !== null) {
			setFixtureId(initialFixtureId);
			const idx = items.findIndex((item) => item.fixture_id === initialFixtureId);
			if (idx >= 0) {
				setBlindPage(Math.floor(idx / REVIEW_PAGE_SIZE));
			}
		}
	}, [initialFixtureId, items]);

	const activeId = fixtureId ?? items[0]?.fixture_id ?? null;
	const evidenceQuery = useQuery({
		queryKey: fixtureEvidenceKey(activeId),
		queryFn: () => fetchFixtureEvidence(activeId as number),
		enabled: activeId !== null,
	});
	const queryClient = useQueryClient();
	const [sessionSalt] = useState(() => Math.floor(Math.random() * 1_000_003));
	const order = useMemo<["ml", "llm"] | ["llm", "ml"]>(() => {
		const key = `${cycle}:${activeId ?? 0}:${sessionSalt}`;
		let hash = 2166136261;
		for (let i = 0; i < key.length; i += 1) {
			hash ^= key.charCodeAt(i);
			hash = Math.imul(hash, 16777619);
		}
		return (hash >>> 0) % 2 === 0 ? ["ml", "llm"] : ["llm", "ml"];
	}, [activeId, cycle, sessionSalt]);
	const [result, setResult] = useState<string | null>(null);
	const [revealed, setRevealed] = useState(false);
	const blind = useMutation({
		mutationFn: (choice: "ml" | "llm") => submitBlindReview({ cycle, fixture_id: activeId as number, choice }),
		onSuccess: (res) => {
			setRevealed(true);
			setResult(
				res.recorded
					? `已记录（${cycle} · 场次 ${activeId}）——两份研判的轨道归属已揭晓。`
					: "本期该场次已有盲评记录（幂等吸收），轨道归属照常揭晓。",
			);
			void queryClient.invalidateQueries({ queryKey: fixtureEvidenceKey(activeId) });
		},
		onError: () => setResult("提交失败，稍后重试"),
	});

	const evidence = evidenceQuery.data;
	const mlTrack = evidence ? (evidence.tracks["ml"] ?? null) : null;
	const llmTrack = evidence ? (evidence.tracks["llm"] ?? null) : null;
	const pairComplete = mlTrack !== null && llmTrack !== null;
	const intelText =
		evidence && evidence.intels.length > 0 ? evidence.intels.map((i) => i.text).join("；") : "本场无已存证情报条目";

	return (
		<section
			aria-labelledby="review-blind-heading"
			className="rounded-lg border border-border bg-card p-4"
			data-testid="review-blind"
		>
			<h2 id="review-blind-heading" className="text-sm font-medium">
				盲评（双周严格匿名二选一）
			</h2>
			<p className="mt-1 text-xs text-muted-foreground">
				两份匿名预测方案按统一对称结构隐去来源与时间指纹，请选择概率分布更合理的一份；提交后揭晓归属与推理依据。结果只进评测集，当前周期{" "}
				<span className={TABULAR_NUMS}>{cycle}</span>。
			</p>
			{queueQuery.isPending ? (
				<p className="mt-3 text-xs text-muted-foreground">场次加载中…</p>
			) : items.length === 0 && activeId === null ? (
				<p className="mt-3 text-xs text-muted-foreground" data-testid="blind-no-fixture">
					暂无可盲评场次——待复核队列为空；也可通过 URL 参数 ?fixtureId= 指定已归档场次进入。
				</p>
			) : (
				<>
					<div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
						<input
							type="search"
							data-testid="blind-fixture-search"
							aria-label="搜索盲评场次"
							placeholder="搜索场次 ID / 队名"
							value={blindQuery}
							onChange={(event) => {
								setBlindQuery(event.target.value);
								setBlindPage(0);
							}}
							className="w-40 rounded-md border border-input bg-background px-2 py-1 text-sm"
						/>
						<label className="flex items-center gap-2">
							<span className="text-muted-foreground">场次</span>
							<select
								data-testid="blind-fixture-select"
								className="rounded-md border border-input bg-background px-2 py-1 text-sm"
								value={activeId ?? ""}
								onChange={(event) => {
									setFixtureId(Number(event.target.value));
									setRevealed(false);
									setResult(null);
								}}
							>
								{pagedBlindItems.map((item) => (
									<option key={item.fixture_id} value={item.fixture_id}>
										{item.fixture_id} · {item.home_team} vs {item.away_team}
									</option>
								))}
								{activeId !== null && !pagedBlindItems.some((item) => item.fixture_id === activeId) ? (
									<option value={activeId}>场次 #{activeId}</option>
								) : null}
							</select>
						</label>
						{blindTotalPages > 1 ? (
							<div className="flex items-center gap-1">
								<button
									type="button"
									data-testid="blind-page-prev"
									disabled={safeBlindPage === 0}
									onClick={() => setBlindPage((p) => Math.max(0, p - 1))}
									className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
								>
									上一页
								</button>
								<span className={`px-1 text-muted-foreground ${TABULAR_NUMS}`}>
									{safeBlindPage + 1} / {blindTotalPages}
								</span>
								<button
									type="button"
									data-testid="blind-page-next"
									disabled={safeBlindPage + 1 >= blindTotalPages}
									onClick={() => setBlindPage((p) => Math.min(blindTotalPages - 1, p + 1))}
									className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
								>
									下一页
								</button>
							</div>
						) : null}
					</div>
					{evidence ? (
						<>
							{!pairComplete ? (
								<p
									role="status"
									data-testid="blind-missing-track-guard"
									className="mt-3 rounded-md border border-warning/40 bg-card px-3 py-2 text-xs text-warning"
								>
									该轨缺席，暂不可盲评：本场未齐备双轨预测产出，为防止单边泄密已禁用投票按钮。
								</p>
							) : null}
							<div className="mt-3 grid gap-3 sm:grid-cols-2">
								{order.map((side, idx) => {
									const label = idx === 0 ? "甲" : "乙";
									const probs = side === "ml" ? mlTrack : llmTrack;
									const revealedDetail =
										side === "ml"
											? "历史强度泊松分布推导（无文本情报输入）。"
											: `${probs?.rationale ? `${probs.rationale} · ` : ""}${intelText}`;
									return (
										<BlindPickCard
											key={label}
											label={label}
											revealedRoleLabel={side === "ml" ? "量化模型" : "情报线证据卡"}
											revealedDetail={revealedDetail}
											probs={probs}
											pairComplete={pairComplete}
											revealed={revealed}
											pending={blind.isPending}
											onPick={() => blind.mutate(side)}
										/>
									);
								})}
							</div>
						</>
					) : evidenceQuery.isError ? (
						<p className="mt-3 text-xs text-muted-foreground" data-testid="blind-evidence-error">
							该场次证据不可得（后端不可达或无数据）——盲评需要两轨研判，暂不能进行。
						</p>
					) : (
						<p className="mt-3 text-xs text-muted-foreground">研判卡加载中…</p>
					)}
					{result ? (
						<p className="mt-2 text-xs text-info" data-testid="blind-result">
							{result}
						</p>
					) : null}
				</>
			)}
		</section>
	);
}

function BlindPickCard({
	label,
	revealedRoleLabel,
	revealedDetail,
	probs,
	pairComplete,
	revealed,
	pending,
	onPick,
}: {
	label: string;
	revealedRoleLabel: string;
	revealedDetail: string;
	probs: TrackTriple | null;
	pairComplete: boolean;
	revealed: boolean;
	pending: boolean;
	onPick: () => void;
}) {
	return (
		<div className="rounded-md border border-border p-3 text-sm" data-testid={`blind-card-${label}`}>
			<p className="mb-1 font-medium">
				研判方案 {label}
				{revealed ? (
					<span className="ml-2 rounded bg-info/10 px-1 text-xs text-info" data-testid={`blind-reveal-${label}`}>
						{revealedRoleLabel}
					</span>
				) : null}
			</p>
			{probs === null ? (
				<p className="mt-2 text-xs text-muted-foreground" data-testid={`blind-absent-${label}`}>
					—（该轨缺席，无产出不可投）
				</p>
			) : (
				<p className={`${TABULAR_NUMS} mt-2 font-medium`}>
					胜 {pct(probs.h)} / 平 {pct(probs.d)} / 负 {pct(probs.a)}
				</p>
			)}
			<p className="mt-1.5 text-xs text-muted-foreground">
				{revealed ? revealedDetail : "匿名三向概率方案 · 提交投票后揭晓归属轨道与依据"}
			</p>
			<button
				type="button"
				data-testid={`blind-pick-${label}`}
				disabled={!pairComplete || pending || revealed || probs === null}
				className="mt-2.5 rounded-md border border-info px-2.5 py-1 text-xs text-info disabled:opacity-40"
				onClick={onPick}
			>
				选这份
			</button>
		</div>
	);
}

export function ReviewPage({ embedded = false }: { embedded?: boolean } = {}) {
	const rawSearch = useRouterState({
		select: (state) => (state.location.search ?? {}) as Record<string, unknown>,
	});
	const targetFixtureId = parseFixtureIdSearch(rawSearch);
	const queueQuery = useQuery({ queryKey: reviewQueueKey, queryFn: fetchReviewQueue });
	const items = queueQuery.data?.items ?? [];
	const [queueSearch, setQueueSearch] = useState("");
	const [queuePage, setQueuePage] = useState(0);

	const normQueueSearch = queueSearch.trim().toLowerCase();
	const filteredItems = useMemo(
		() =>
			normQueueSearch
				? items.filter((item) =>
						`${item.fixture_id} ${item.home_team} ${item.away_team} ${item.competition ?? ""} ${item.route}`
							.toLowerCase()
							.includes(normQueueSearch),
					)
				: items,
		[items, normQueueSearch],
	);
	const queueTotalPages = Math.max(1, Math.ceil(filteredItems.length / REVIEW_PAGE_SIZE));
	const safeQueuePage = Math.min(queuePage, queueTotalPages - 1);
	const pagedItems = filteredItems.slice(safeQueuePage * REVIEW_PAGE_SIZE, (safeQueuePage + 1) * REVIEW_PAGE_SIZE);

	useEffect(() => {
		if (targetFixtureId === null) return;
		const idx = items.findIndex((item) => item.fixture_id === targetFixtureId);
		if (idx >= 0) {
			setQueuePage(Math.floor(idx / REVIEW_PAGE_SIZE));
		}
	}, [items, targetFixtureId]);

	return (
		<PageFrame title="复核" embedded={embedded}>
			<div className="space-y-6 pb-24">
				<p className="text-sm text-muted-foreground" data-testid="review-caliber">
					复核是 M3
					评测协议的人工环节：赛前双轨显著分歧与赛后一对一错场次入队，结论三分类只进评测集——不改任何预测工件，不影响真钱资格判定。
				</p>

				<section aria-labelledby="review-queue-heading" data-testid="review-queue">
					<div className="mb-2 flex flex-wrap items-center justify-between gap-2">
						<h2 id="review-queue-heading" className="text-sm font-medium">
							待复核队列{" "}
							<span className="font-normal text-muted-foreground">
								{queueQuery.isPending ? "加载中…" : `${filteredItems.length}/${items.length} 项 open`}
							</span>
						</h2>
						{items.length > 0 ? (
							<input
								type="search"
								data-testid="review-queue-search"
								aria-label="搜索复核队列"
								placeholder="搜索场次 ID / 队名"
								value={queueSearch}
								onChange={(event) => {
									setQueueSearch(event.target.value);
									setQueuePage(0);
								}}
								className="w-44 rounded-md border border-input bg-background px-2 py-1 text-xs"
							/>
						) : null}
					</div>
					{queueQuery.isError ? (
						<EmptyState
							variant="backend-unavailable"
							message="连不上后端，复核队列加载失败。"
							hint="请检查本地工作台服务连接后重试。"
							action={{ label: "重试", onClick: () => void queueQuery.refetch() }}
						/>
					) : filteredItems.length === 0 && !queueQuery.isPending ? (
						<p
							className="rounded-md border border-dashed border-border p-4 text-sm text-muted-foreground"
							data-testid="review-queue-empty"
						>
							{normQueueSearch
								? "无匹配待复核项。"
								: "暂无待复核项——gate 未路由显著分歧（JS≤0.06），赛后亦无一单一错场次。"}
						</p>
					) : (
						<div className="overflow-x-auto rounded-lg border border-border">
							<table className="w-full text-sm">
								<thead>
									<tr className="text-left text-xs text-muted-foreground">
										<th className="px-2 py-1.5 font-medium">场次</th>
										<th className="px-2 py-1.5 font-medium">来源</th>
										<th className="px-2 py-1.5 font-medium">入队</th>
										<th className="px-2 py-1.5 font-medium">结论三分类</th>
									</tr>
								</thead>
								<tbody>
									{pagedItems.map((item) => (
										<QueueRow
											key={item.id}
											item={item}
											defaultExpanded={targetFixtureId !== null && item.fixture_id === targetFixtureId}
										/>
									))}
								</tbody>
							</table>
							{queueTotalPages > 1 ? (
								<div className="flex items-center justify-end gap-2 border-t border-border px-3 py-2 text-xs">
									<button
										type="button"
										data-testid="review-queue-prev"
										disabled={safeQueuePage === 0}
										onClick={() => setQueuePage((p) => Math.max(0, p - 1))}
										className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
									>
										上一页
									</button>
									<span className={`text-muted-foreground ${TABULAR_NUMS}`}>
										{safeQueuePage + 1} / {queueTotalPages}
									</span>
									<button
										type="button"
										data-testid="review-queue-next"
										disabled={safeQueuePage + 1 >= queueTotalPages}
										onClick={() => setQueuePage((p) => Math.min(queueTotalPages - 1, p + 1))}
										className="rounded border border-border px-2 py-1 hover:bg-muted disabled:opacity-40"
									>
										下一页
									</button>
								</div>
							) : null}
						</div>
					)}
				</section>

				<BlindReviewPanel initialFixtureId={targetFixtureId} />
			</div>
		</PageFrame>
	);
}
