import { useMutation, useQuery } from "@tanstack/react-query";
import { Link, useSearch } from "@tanstack/react-router";
import { useState } from "react";
import { fetchOpsAnchors, fetchOpsIdentityLedger, fetchOpsSentinel, triggerOpsTestAlert } from "../api/goalx";
import { AppShell } from "../components/app-shell";
import { EmptyState } from "../components/empty-state";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "../components/ui/table";
import { UnifiedSlipDock } from "../features/betting";
import { AdjudicationPanel } from "../features/ops";
import { opsAnchorsKey, opsIdentityLedgerKey, opsSentinelKey } from "../lib/query-keys";
import type { OpsTab } from "../lib/route-search";
import { TABULAR_NUMS } from "../lib/ui";

const OPS_TABS: readonly { tab: OpsTab; label: string }[] = [
	{ tab: "sentinel", label: "管线与发布账" },
	{ tab: "anchors", label: "尖锐锚覆盖" },
	{ tab: "adjudication", label: "身份日账与裁决" },
];

const DEGRADED_REASON_LABELS: Record<string, string> = {
	build_publications_table_missing: "缺少 build_publications 发布账表",
	build_publications_empty: "build_publications 暂无任何发布记录",
	dataset_watermarks_unavailable: "APScheduler 运行水位库不可读/未初始化",
	dataset_watermarks_empty: "APScheduler 暂无任何作业运行水位",
	quarantine_ledger_unavailable: "损坏隔离审计账不可读/未初始化",
	night_summary_unavailable: "源T 夜班摘要缺失或暂无收口记录",
	disk_usage_unavailable: "语料盘空间探测失败",
	jc_srct_catalog_missing: "缺少 jc_srct_catalog 身份目录表",
	jc_srct_catalog_empty: "jc_srct_catalog 身份目录暂无记录",
};

function SentinelPanel() {
	const query = useQuery({ queryKey: opsSentinelKey, queryFn: fetchOpsSentinel });
	const [dryRun, setDryRun] = useState(true);
	const testAlert = useMutation({
		mutationFn: () => triggerOpsTestAlert(dryRun),
	});

	if (query.isPending) {
		return <p className="text-sm text-muted-foreground">哨兵快照加载中…</p>;
	}
	if (query.isError) {
		return (
			<EmptyState
				variant="not-available"
				message="无法获取哨兵状态（降级）"
				hint="后端运维接口不可达或异常；未测量不得视为健康（空≠无）。"
			/>
		);
	}

	const data = query.data;
	return (
		<div className="space-y-4">
			<div
				role="status"
				data-testid="ops-overall-banner"
				className={`rounded-md border bg-card p-3 text-sm ${
					data.overall_status === "alert"
						? "border-destructive/50 text-destructive"
						: data.overall_status === "degraded"
							? "border-warning/50 text-warning"
							: "border-success/50 text-success"
				}`}
			>
				<div className="flex flex-wrap items-center justify-between gap-2">
					<span className="font-medium">{data.headline}</span>
					<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>检测时刻 {data.checked_at}</span>
				</div>
				{data.degraded_reasons.length > 0 ? (
					<ul data-testid="ops-degraded-reasons" className="mt-2 list-disc space-y-0.5 pl-5 text-xs text-foreground">
						{data.degraded_reasons.map((reason) => (
							<li key={reason}>{DEGRADED_REASON_LABELS[reason] ?? reason}</li>
						))}
					</ul>
				) : null}
			</div>

			{data.findings.length > 0 ? (
				<div className="rounded-md border border-destructive/40 bg-card p-3">
					<h3 className="mb-2 text-sm font-medium text-destructive">活跃故障告警（{data.findings.length}）</h3>
					<ul className="space-y-1.5 text-xs">
						{data.findings.map((finding) => (
							<li key={finding.fingerprint} className="rounded border border-border px-2.5 py-1.5">
								<div className="font-medium text-foreground">{finding.title}</div>
								<div className="text-muted-foreground">{finding.body}</div>
							</li>
						))}
					</ul>
				</div>
			) : null}

			<div className="grid gap-4 md:grid-cols-3">
				<div className="rounded-md border border-border bg-card p-3" data-testid="ops-quarantine-card">
					<div className="text-xs text-muted-foreground">Bronze / Raw 损坏隔离区</div>
					<div className={`mt-1 text-lg font-semibold ${TABULAR_NUMS}`}>
						{data.quarantine.status === "degraded" ? "不可读 (degraded)" : `${data.quarantine.total ?? 0} 件`}
					</div>
					<div className={`mt-0.5 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
						{data.quarantine.status === "ok"
							? `Bronze ${data.quarantine.bronze_count ?? 0} · Raw ${data.quarantine.raw_count ?? 0}`
							: "待 checkpoint 初始化"}
					</div>
				</div>

				<div className="rounded-md border border-border bg-card p-3" data-testid="ops-disk-card">
					<div className="text-xs text-muted-foreground">CorpusStore 磁盘余量</div>
					<div
						className={`mt-1 text-lg font-semibold ${TABULAR_NUMS} ${
							data.disk.status === "low" || data.disk.status === "degraded" ? "text-warning" : ""
						}`}
					>
						{data.disk.free_gib === null ? "探测失败" : `${data.disk.free_gib.toFixed(1)} GiB`}
					</div>
					<div className={`mt-0.5 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
						阈值 {data.disk.threshold_gib.toFixed(1)} GiB · {data.disk.path}
					</div>
				</div>

				<div className="rounded-md border border-border bg-card p-3" data-testid="ops-alert-test-card">
					<div className="text-xs text-muted-foreground">双通道告警自检</div>
					<div className="mt-1 flex flex-wrap gap-1.5 text-xs">
						<Badge variant="outline">macOS: {data.channels.macos_enabled ? "已启用" : "未启用"}</Badge>
						<Badge variant="outline">SMTP: {data.channels.smtp_configured ? "已配置" : "未配置"}</Badge>
					</div>
					<div className="mt-2.5 flex flex-wrap items-center gap-2">
						<label className="inline-flex items-center gap-1 text-xs text-muted-foreground">
							<input type="checkbox" checked={dryRun} onChange={(e) => setDryRun(e.target.checked)} />
							dry-run
						</label>
						<Button
							type="button"
							size="sm"
							variant="outline"
							data-testid="ops-alert-test-button"
							disabled={testAlert.isPending}
							onClick={() => testAlert.mutate()}
						>
							{testAlert.isPending ? "触发中…" : "测试双通道告警"}
						</Button>
					</div>
					{testAlert.data ? (
						<p data-testid="ops-alert-test-result" className="mt-1.5 text-[11px] text-muted-foreground">
							macOS: {testAlert.data.macos_delivery} · SMTP: {testAlert.data.email_delivery}
						</p>
					) : null}
					{testAlert.isError ? (
						<p role="alert" data-testid="ops-alert-test-error" className="mt-1.5 text-[11px] text-destructive">
							告警自检请求失败，请检查后端日志或通知通道状态。
						</p>
					) : null}
				</div>
			</div>

			<div className="rounded-md border border-border bg-card">
				<div className="flex items-center justify-between border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium">最新 BuildPublication 发布账</h3>
					<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{data.publications.length} 项</span>
				</div>
				{data.publications.length === 0 ? (
					<p className="p-3 text-xs text-muted-foreground">暂无发布记录（若表缺失或为空已在上方向外显式降级）。</p>
				) : (
					<div className="overflow-x-auto">
						<Table data-density="compact" data-testid="ops-publications-table">
							<TableHeader>
								<TableRow>
									<TableHead>数据集</TableHead>
									<TableHead>状态</TableHead>
									<TableHead>运行时刻</TableHead>
									<TableHead>备注</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{data.publications.map((pub) => (
									<TableRow key={pub.dataset}>
										<TableCell className="font-mono text-xs">{pub.dataset}</TableCell>
										<TableCell>
											<Badge
												variant="outline"
												className={
													pub.status === "failed"
														? "text-destructive"
														: pub.status === "deferred"
															? "text-warning"
															: "text-success"
												}
											>
												{pub.status}
											</Badge>
										</TableCell>
										<TableCell className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{pub.ran_at}</TableCell>
										<TableCell className="text-xs text-muted-foreground">{pub.note || "—"}</TableCell>
									</TableRow>
								))}
							</TableBody>
						</Table>
					</div>
				)}
			</div>

			<div className="rounded-md border border-border bg-card">
				<div className="flex items-center justify-between border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium">APScheduler 3.11 定拍水位</h3>
					<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{data.watermarks.length} 项</span>
				</div>
				{data.watermarks.length === 0 ? (
					<p className="p-3 text-xs text-muted-foreground">暂无作业运行水位记录。</p>
				) : (
					<div className="overflow-x-auto">
						<Table data-density="compact" data-testid="ops-watermarks-table">
							<TableHeader>
								<TableRow>
									<TableHead>作业键</TableHead>
									<TableHead>最近状态</TableHead>
									<TableHead>上次成功</TableHead>
									<TableHead>漏跑</TableHead>
									<TableHead>最近错误</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{data.watermarks.map((wm) => (
									<TableRow key={wm.job_key}>
										<TableCell className="font-mono text-xs">{wm.job_key}</TableCell>
										<TableCell>{wm.last_status}</TableCell>
										<TableCell className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
											{wm.last_succeeded_at ?? "—"}
										</TableCell>
										<TableCell className={TABULAR_NUMS}>{wm.missed_runs}</TableCell>
										<TableCell className="text-xs text-muted-foreground">{wm.last_error ?? "—"}</TableCell>
									</TableRow>
								))}
							</TableBody>
						</Table>
					</div>
				)}
			</div>

			<div className="rounded-md border border-border bg-card">
				<div className="flex items-center justify-between border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium">最近告警记录</h3>
					<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{data.recent_alerts.length} 条</span>
				</div>
				{data.recent_alerts.length === 0 ? (
					<p className="p-3 text-xs text-muted-foreground">暂无近期告警事件。</p>
				) : (
					<div className="overflow-x-auto">
						<Table data-density="compact" data-testid="ops-recent-alerts-table">
							<TableHeader>
								<TableRow>
									<TableHead>类型 / 严重级</TableHead>
									<TableHead>标题</TableHead>
									<TableHead>投递结果</TableHead>
									<TableHead>时间</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{data.recent_alerts.map((ev) => (
									<TableRow key={ev.id}>
										<TableCell className="text-xs">
											{ev.kind} · {ev.severity}
										</TableCell>
										<TableCell className="text-xs">{ev.title}</TableCell>
										<TableCell className="text-xs text-muted-foreground">
											macOS: {ev.macos_delivery} · SMTP: {ev.email_delivery}
										</TableCell>
										<TableCell className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{ev.created_at}</TableCell>
									</TableRow>
								))}
							</TableBody>
						</Table>
					</div>
				)}
			</div>
		</div>
	);
}

function AnchorsPanel() {
	const query = useQuery({ queryKey: opsAnchorsKey, queryFn: () => fetchOpsAnchors(3) });
	if (query.isPending) {
		return <p className="text-sm text-muted-foreground">尖锐锚覆盖矩阵加载中…</p>;
	}
	if (query.isError) {
		return <EmptyState variant="not-available" message="无法读取尖锐锚覆盖矩阵" hint="请检查后端服务状态后重试。" />;
	}
	const data = query.data;
	return (
		<div className="space-y-4">
			{data.status === "degraded" ? (
				<div
					role="status"
					data-testid="ops-anchors-degraded"
					className="rounded-md border border-warning/40 bg-card px-3 py-2 text-xs text-warning"
				>
					降级提示：当前窗口无可用场次覆盖样本（{data.degraded_reason ?? "degraded"}），空≠全覆盖。
				</div>
			) : null}

			{data.weekly_axes.length > 0 ? (
				<div className="grid gap-3 md:grid-cols-4">
					{data.weekly_axes.map((axis) => (
						<div key={axis.axis} className="rounded-md border border-border bg-card p-3">
							<div className="text-xs text-muted-foreground">{axis.axis}</div>
							<div className="mt-1 flex items-center justify-between">
								<Badge variant="outline">{axis.status}</Badge>
								<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
									{axis.iso_year}-W{axis.iso_week} · n={axis.n_fixtures}
								</span>
							</div>
						</div>
					))}
				</div>
			) : null}

			<div className="rounded-md border border-border bg-card">
				<div className="flex items-center justify-between border-b border-border px-3 py-2">
					<h3 className="text-sm font-medium">分赛事尖锐锚覆盖率（近 4 日窗）</h3>
					<span className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>{data.competitions.length} 项</span>
				</div>
				{data.competitions.length === 0 ? (
					<p className="p-3 text-xs text-muted-foreground">当前窗口暂无赛事行。</p>
				) : (
					<div className="overflow-x-auto">
						<Table data-density="compact" data-testid="ops-anchors-table">
							<TableHeader>
								<TableRow>
									<TableHead>赛事</TableHead>
									<TableHead className="text-right">场次</TableHead>
									<TableHead className="text-right">cid177</TableHead>
									<TableHead className="text-right">cid47</TableHead>
									<TableHead className="text-right">propline</TableHead>
									<TableHead className="text-right">竞彩</TableHead>
								</TableRow>
							</TableHeader>
							<TableBody>
								{data.competitions.map((row) => (
									<TableRow key={row.competition}>
										<TableCell>{row.competition}</TableCell>
										<TableCell className={`text-right ${TABULAR_NUMS}`}>{row.fixtures_n}</TableCell>
										<TableCell className={`text-right ${TABULAR_NUMS}`}>{row.cid177_pct.toFixed(1)}%</TableCell>
										<TableCell className={`text-right ${TABULAR_NUMS}`}>{row.cid47_pct.toFixed(1)}%</TableCell>
										<TableCell className={`text-right ${TABULAR_NUMS}`}>{row.propline_pct.toFixed(1)}%</TableCell>
										<TableCell className={`text-right ${TABULAR_NUMS}`}>{row.jc_pct.toFixed(1)}%</TableCell>
									</TableRow>
								))}
							</TableBody>
						</Table>
					</div>
				)}
			</div>
		</div>
	);
}

function IdentityLedgerCard() {
	const query = useQuery({ queryKey: opsIdentityLedgerKey, queryFn: () => fetchOpsIdentityLedger(14) });
	if (query.isPending) {
		return <p className="text-sm text-muted-foreground">身份日账窗口加载中…</p>;
	}
	if (query.isError) {
		return <EmptyState variant="not-available" message="无法读取身份日账" hint="请确认语料树可访问后重试。" />;
	}
	const data = query.data;
	return (
		<div className="space-y-3 rounded-md border border-border bg-card p-3" data-testid="ops-identity-ledger-card">
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div>
					<h3 className="text-sm font-medium">身份日账 14 日窗与七日绿窗进度</h3>
					<p className={`text-xs text-muted-foreground ${TABULAR_NUMS}`}>
						截至 {data.through_day} · 连续绿日 {data.consecutive_green}/{data.target_days} · 覆盖周末：
						{data.weekend_covered ? "是" : "否"} · 复算：{data.cutover_status}
					</p>
				</div>
				<Badge variant="outline" className={data.closure_ready ? "text-success" : "text-warning"}>
					{data.status === "degraded" ? "降级 (无账)" : data.closure_ready ? "可结案" : "推进中"}
				</Badge>
			</div>

			{data.status === "degraded" ? (
				<p className="text-xs text-warning">降级提示：近 14 日未见任何身份日账 JSON（{data.degraded_reason}）。</p>
			) : null}

			<ul aria-label="14日身份日账" className="grid grid-cols-7 gap-1.5 sm:grid-cols-14">
				{data.days.map((day) => {
					const desc = day.present
						? day.green
							? `${day.day}: 绿`
							: `${day.day}: ${day.problems.join(", ")}`
						: `${day.day}: 缺`;
					return (
						<li
							key={day.day}
							title={desc}
							aria-label={desc}
							className={`rounded border px-1.5 py-2 text-center text-[11px] ${TABULAR_NUMS} ${
								!day.present
									? "border-dashed border-border text-muted-foreground"
									: day.green
										? "border-success/50 bg-success/10 text-success"
										: "border-destructive/50 bg-destructive/10 text-destructive"
							}`}
						>
							{day.day.slice(5)}
						</li>
					);
				})}
			</ul>
		</div>
	);
}

/**
 * Workstation v3 Ops & Sentinel workspace (/ops): live pipeline watermarks,
 * BuildPublication ledger, quarantine audit, sharp anchor matrix, 14-day
 * identity ledger, and append-only Web adjudication workbench (D-1 / Rule U6).
 */
export function OpsPage() {
	const search = useSearch({ from: "/ops" });
	const tab: OpsTab = search.tab ?? "sentinel";

	return (
		<AppShell
			title="语料与哨兵"
			caliber="哨兵台汇总 24/7 APScheduler 定拍发布账、Bronze/Raw 压缩自愈隔离区、尖锐锚覆盖率及 append-only 人工裁决账；缺面一律显式报 degraded（空≠无）。"
			dockSlip={<UnifiedSlipDock />}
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
					<SentinelPanel />
				</section>
			) : tab === "anchors" ? (
				<section data-testid="ops-panel-anchors">
					<AnchorsPanel />
				</section>
			) : (
				<section data-testid="ops-panel-adjudication" className="space-y-4">
					<IdentityLedgerCard />
					<AdjudicationPanel />
				</section>
			)}
		</AppShell>
	);
}
