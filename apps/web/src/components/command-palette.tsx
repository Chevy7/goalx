import { useQueryClient } from "@tanstack/react-query";
import { useNavigate } from "@tanstack/react-router";
import { ArrowRight, BookOpen, Compass, Search } from "lucide-react";
import { useEffect, useId, useMemo, useRef, useState } from "react";
import type { TodayFixture } from "../api/goalx";
import { GLOSSARY } from "../lib/glossary";
import { todayFixturesPrefixKey } from "../lib/query-keys";

interface CommandItem {
	readonly id: string;
	readonly group: "工作区" | "直达场次" | "术语词典";
	readonly label: string;
	readonly hint: string;
	readonly keywords: string;
	readonly run: () => void;
}

/**
 * Global keyboard command palette (⌘K / Ctrl+K / `/`).
 * Zero extra backend calls: indexes the 4+1 workspaces, key sub-views,
 * cached fixture rows (match code & team names), numeric fixture quick-jumps,
 * and the static glossary vocabulary.
 */
export function CommandPalette({ open, onClose }: { open: boolean; onClose: () => void }) {
	const navigate = useNavigate();
	const queryClient = useQueryClient();
	const inputRef = useRef<HTMLInputElement>(null);
	const dialogRef = useRef<HTMLDivElement>(null);
	const optionRefs = useRef<Map<string, HTMLButtonElement>>(new Map());
	const returnFocusRef = useRef<HTMLElement | null>(null);
	const skipRestoreFocusRef = useRef(false);
	const listboxId = useId();
	const [query, setQuery] = useState("");
	const [activeIndex, setActiveIndex] = useState(0);

	useEffect(() => {
		if (open) {
			skipRestoreFocusRef.current = false;
			returnFocusRef.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
			setQuery("");
			setActiveIndex(0);
			const rafId = requestAnimationFrame(() => inputRef.current?.focus());
			return () => cancelAnimationFrame(rafId);
		}
		if (!skipRestoreFocusRef.current && returnFocusRef.current?.isConnected) {
			returnFocusRef.current.focus();
		}
		returnFocusRef.current = null;
		skipRestoreFocusRef.current = false;
	}, [open]);

	const cachedFixtures = useMemo<TodayFixture[]>(() => {
		if (!open) return [];
		const seen = new Set<number>();
		const out: TodayFixture[] = [];
		for (const [, data] of queryClient.getQueriesData<TodayFixture[]>({ queryKey: todayFixturesPrefixKey })) {
			if (!Array.isArray(data)) continue;
			for (const row of data) {
				if (seen.has(row.fixture_id)) continue;
				seen.add(row.fixture_id);
				out.push(row);
			}
		}
		return out;
	}, [open, queryClient]);

	const items = useMemo<CommandItem[]>(() => {
		const trimmed = query.trim();
		const q = trimmed.toLowerCase();

		const navItems: CommandItem[] = [
			{
				id: "desk-triage",
				group: "工作区",
				label: "作战台 · 总览分诊",
				hint: "/desk",
				keywords: "desk triage home overview 总览 作战台 候选",
				run: () => void navigate({ to: "/desk", search: { view: "triage" } }),
			},
			{
				id: "desk-all",
				group: "工作区",
				label: "作战台 · 盘面扫描",
				hint: "/desk?view=tape",
				keywords: "fixtures today all tape 全部 场次 盘面",
				run: () => void navigate({ to: "/desk", search: { view: "tape" } }),
			},
			{
				id: "desk-had",
				group: "工作区",
				label: "作战台 · 国彩胜平负与让球",
				hint: "/desk?view=tape&venue=sporttery",
				keywords: "had hhad markets sporttery 胜平负 让球 玩法 国彩",
				run: () =>
					void navigate({ to: "/desk", search: { view: "tape", venue: "sporttery", marketGroup: "had_hhad" } }),
			},
			{
				id: "desk-goals",
				group: "工作区",
				label: "作战台 · 进球玩法",
				hint: "/desk?view=tape&marketGroup=goals",
				keywords: "goals ttg crs 进球 总进球 比分",
				run: () => void navigate({ to: "/desk", search: { view: "tape", venue: "sporttery", marketGroup: "goals" } }),
			},
			{
				id: "desk-polymarket",
				group: "工作区",
				label: "作战台 · Polymarket 只读微观结构",
				hint: "/desk?view=tape&venue=polymarket",
				keywords: "polymarket pm shadow 影子 预测市场",
				run: () => void navigate({ to: "/desk", search: { view: "tape", venue: "polymarket" } }),
			},
			{
				id: "desk-pool",
				group: "工作区",
				label: "作战台 · 传统足彩 14场/任9",
				hint: "/desk?view=pool",
				keywords: "pool ttt14 pick9 14场 任9 彩池",
				run: () => void navigate({ to: "/desk", search: { view: "pool", poolGame: "ttt14_pick9" } }),
			},
			{
				id: "desk-pool4",
				group: "工作区",
				label: "作战台 · 四场进球",
				hint: "/desk?view=pool&poolGame=goals4",
				keywords: "pool4 goals4 四场进球 彩池",
				run: () => void navigate({ to: "/desk", search: { view: "pool", poolGame: "goals4" } }),
			},
			{
				id: "portfolio-lifecycle",
				group: "工作区",
				label: "票据与账本 · 投注生命周期",
				hint: "/portfolio?tab=lifecycle",
				keywords: "bets portfolio lifecycle 投注 注单 锁单 账本",
				run: () => void navigate({ to: "/portfolio", search: { tab: "lifecycle" } }),
			},
			{
				id: "portfolio-history",
				group: "工作区",
				label: "票据与账本 · 历史复盘",
				hint: "/portfolio?tab=history",
				keywords: "history 历史 结算 复盘",
				run: () => void navigate({ to: "/portfolio", search: { tab: "history" } }),
			},
			{
				id: "portfolio-ledger",
				group: "工作区",
				label: "票据与账本 · 真金资金池",
				hint: "/portfolio?tab=ledger",
				keywords: "bankroll live ledger 资金 真金 实盘",
				run: () => void navigate({ to: "/portfolio", search: { tab: "ledger", mode: "live" } }),
			},
			{
				id: "portfolio-attribution",
				group: "工作区",
				label: "票据与账本 · 纸面归因",
				hint: "/portfolio?tab=attribution",
				keywords: "paper account attribution 纸面 账户 归因",
				run: () => void navigate({ to: "/portfolio", search: { tab: "attribution", mode: "paper" } }),
			},
			{
				id: "lab-lifecycle",
				group: "工作区",
				label: "量化实验室 · 验证门禁",
				hint: "/lab?tab=lifecycle",
				keywords: "lab validation clv skill 验证 实验室",
				run: () => void navigate({ to: "/lab", search: { tab: "lifecycle" } }),
			},
			{
				id: "lab-calibration",
				group: "工作区",
				label: "量化实验室 · 校准准确率",
				hint: "/lab?tab=calibration",
				keywords: "accuracy calibration rps 准确率 校准",
				run: () => void navigate({ to: "/lab", search: { tab: "calibration" } }),
			},
			{
				id: "lab-review",
				group: "工作区",
				label: "量化实验室 · 分歧复核",
				hint: "/lab?tab=review",
				keywords: "review blind 复核 盲评",
				run: () => void navigate({ to: "/lab", search: { tab: "review" } }),
			},
			{
				id: "ops-sentinel",
				group: "工作区",
				label: "语料与哨兵 · 运行监控",
				hint: "/ops",
				keywords: "ops sentinel settings 哨兵 运维 语料 设置 裁决",
				run: () => void navigate({ to: "/ops", search: { tab: "sentinel" } }),
			},
			{
				id: "glossary-all",
				group: "工作区",
				label: "术语词典 · 全量词条",
				hint: "/glossary",
				keywords: "glossary terms 词典 术语 口径",
				run: () => void navigate({ to: "/glossary", search: {} }),
			},
		];

		const quickJumpItems: CommandItem[] = [];
		const digits = /^\d+$/u.exec(trimmed);
		if (digits) {
			const fixtureId = digits[0];
			quickJumpItems.push({
				id: `fixture-${fixtureId}`,
				group: "直达场次",
				label: `直达单场深研 #${fixtureId}`,
				hint: `/fixtures/${fixtureId}`,
				keywords: fixtureId,
				run: () => void navigate({ to: "/fixtures/$id", params: { id: fixtureId }, search: {} }),
			});
		}

		const fixtureItems: CommandItem[] = cachedFixtures.map((row) => ({
			id: `cached-fixture-${row.fixture_id}`,
			group: "直达场次",
			label: `${row.match_code} ${row.home_team} vs ${row.away_team}`,
			hint: row.competition,
			keywords:
				`${row.fixture_id} ${row.match_code} ${row.home_team} ${row.away_team} ${row.competition}`.toLowerCase(),
			run: () => void navigate({ to: "/fixtures/$id", params: { id: String(row.fixture_id) }, search: {} }),
		}));

		const glossaryItems: CommandItem[] = GLOSSARY.map((entry) => ({
			id: `glossary-${entry.id}`,
			group: "术语词典",
			label: entry.term,
			hint: "词典",
			keywords: `${entry.id} ${entry.term} ${entry.aliases.join(" ")}`.toLowerCase(),
			run: () => void navigate({ to: "/glossary", search: { q: entry.term } }),
		}));

		const all = [...quickJumpItems, ...fixtureItems, ...navItems, ...glossaryItems];
		if (!q) return [...navItems, ...fixtureItems.slice(0, 5), ...glossaryItems.slice(0, 5)];
		return all.filter(
			(item) =>
				item.id.startsWith("fixture-") ||
				item.label.toLowerCase().includes(q) ||
				item.hint.toLowerCase().includes(q) ||
				item.keywords.toLowerCase().includes(q),
		);
	}, [cachedFixtures, navigate, query]);

	useEffect(() => {
		if (!open) return;
		const activeItem = items[activeIndex];
		if (!activeItem) return;
		const el = optionRefs.current.get(activeItem.id);
		if (el && typeof el.scrollIntoView === "function") {
			el.scrollIntoView({ block: "nearest" });
		}
	}, [open, activeIndex, items]);

	if (!open) return null;

	function execute(item: CommandItem | undefined) {
		if (!item) return;
		skipRestoreFocusRef.current = true;
		onClose();
		item.run();
	}

	function handleDialogKeyDown(event: React.KeyboardEvent<HTMLDivElement>) {
		if (event.key === "Escape") {
			event.preventDefault();
			event.stopPropagation();
			onClose();
			return;
		}
		if (event.key !== "Tab" || !dialogRef.current) return;
		const focusables = Array.from(
			dialogRef.current.querySelectorAll<HTMLElement>(
				'input:not([disabled]), button:not([disabled]), [tabindex]:not([tabindex="-1"])',
			),
		);
		if (focusables.length === 0) return;
		const first = focusables[0];
		const last = focusables[focusables.length - 1];
		if (event.shiftKey && document.activeElement === first) {
			event.preventDefault();
			last?.focus();
		} else if (!event.shiftKey && document.activeElement === last) {
			event.preventDefault();
			first?.focus();
		}
	}

	const activeItemId = items[activeIndex] ? `${listboxId}-opt-${items[activeIndex].id}` : undefined;

	return (
		<div className="fixed inset-0 z-50 flex items-start justify-center px-4 pt-20">
			<button
				type="button"
				aria-label="关闭命令面板"
				tabIndex={-1}
				onClick={onClose}
				className="fixed inset-0 bg-foreground/30 backdrop-blur-[1px]"
			/>
			<div
				ref={dialogRef}
				role="dialog"
				aria-modal="true"
				aria-label="全局命令面板"
				data-testid="command-palette"
				onKeyDown={handleDialogKeyDown}
				className="relative z-10 w-full max-w-xl overflow-hidden rounded-lg border border-border bg-popover text-popover-foreground shadow-lg"
			>
				<div className="flex items-center gap-2 border-b border-border px-3 py-2.5">
					<Search className="size-4 shrink-0 text-muted-foreground" aria-hidden="true" />
					<input
						ref={inputRef}
						type="text"
						role="combobox"
						aria-expanded="true"
						aria-controls={listboxId}
						aria-activedescendant={activeItemId}
						data-testid="command-palette-input"
						value={query}
						onChange={(event) => {
							setQuery(event.target.value);
							setActiveIndex(0);
						}}
						onKeyDown={(event) => {
							if (event.key === "ArrowDown") {
								event.preventDefault();
								setActiveIndex((prev) => (items.length === 0 ? 0 : (prev + 1) % items.length));
							} else if (event.key === "ArrowUp") {
								event.preventDefault();
								setActiveIndex((prev) => (items.length === 0 ? 0 : (prev - 1 + items.length) % items.length));
							} else if (event.key === "Enter") {
								event.preventDefault();
								execute(items[activeIndex]);
							}
						}}
						placeholder="跳转工作区、输入场次编号/队名或检索术语…"
						className="w-full bg-transparent text-sm text-foreground placeholder:text-muted-foreground focus:outline-none"
					/>
					<kbd className="rounded border border-border bg-surface-1 px-1.5 py-0.5 text-[11px] text-muted-foreground">
						ESC
					</kbd>
				</div>
				<div id={listboxId} role="listbox" aria-label="命令结果" className="max-h-80 overflow-y-auto p-1.5">
					{items.length === 0 ? (
						<p className="px-3 py-6 text-center text-xs text-muted-foreground">无匹配工作区、场次或词条</p>
					) : (
						items.map((item, idx) => {
							const active = idx === activeIndex;
							return (
								<button
									key={item.id}
									ref={(node) => {
										if (node) optionRefs.current.set(item.id, node);
										else optionRefs.current.delete(item.id);
									}}
									id={`${listboxId}-opt-${item.id}`}
									type="button"
									role="option"
									aria-selected={active}
									data-testid={`command-item-${item.id}`}
									onMouseEnter={() => setActiveIndex(idx)}
									onClick={() => execute(item)}
									className={
										active
											? "flex w-full items-center justify-between rounded-md bg-accent px-2.5 py-2 text-left text-sm text-accent-foreground"
											: "flex w-full items-center justify-between rounded-md px-2.5 py-2 text-left text-sm text-foreground hover:bg-accent/60"
									}
								>
									<span className="flex items-center gap-2 truncate">
										{item.group === "术语词典" ? (
											<BookOpen className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
										) : item.group === "直达场次" ? (
											<ArrowRight className="size-3.5 shrink-0 text-info" aria-hidden="true" />
										) : (
											<Compass className="size-3.5 shrink-0 text-muted-foreground" aria-hidden="true" />
										)}
										<span className="truncate">{item.label}</span>
									</span>
									<span className="ml-3 shrink-0 font-mono text-[11px] text-muted-foreground">{item.hint}</span>
								</button>
							);
						})
					)}
				</div>
			</div>
		</div>
	);
}
