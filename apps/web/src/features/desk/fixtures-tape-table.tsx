import { useNavigate } from "@tanstack/react-router";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useRef } from "react";
import type { TodayFixture } from "../../api/types";
import { GlossaryTerm } from "../../components/glossary-term";
import type { PickableFixture, Selection } from "../../components/had-quote-ui";
import { Table, TableBody, TableHead, TableHeader, TableRow } from "../../components/ui/table";
import { selectUnifiedLegs, useBasket } from "../../lib/basket-store";
import { observeVirtualRect } from "../../lib/virtual-table";
import { registerTapeNavigator, workstationActions } from "../../lib/workstation-store";
import { CrossVenueRowCells, PolymarketRowCells } from "./fixtures-tape-cells";
import { SportteryRowCells } from "./fixtures-tape-sporttery";

function isInteractiveClick(target: EventTarget | null): boolean {
	if (!(target instanceof HTMLElement)) return false;
	return target.closest('a,button,input,select,textarea,label,[role="button"]') !== null;
}

export interface FixturesTapeTableProps {
	lens: "cross_venue" | "sporttery" | "polymarket";
	visibleFixtures: readonly TodayFixture[];
	isDualDock: boolean;
	secondaryColClass: string;
	focusedFixtureId: number | null;
	effectiveNow: number;
	now: number;
	asOf: string | undefined;
	canPickRow: (fixture: TodayFixture) => boolean;
	legs: readonly { fixture_id: number; selection: string }[];
	pick: (fixture: PickableFixture, selection: Selection, value: number) => void;
}

const VIRTUAL_ROW_HEIGHT = 52;

export function FixturesTapeTable({
	lens,
	visibleFixtures,
	isDualDock,
	secondaryColClass,
	focusedFixtureId,
	effectiveNow,
	now,
	asOf,
	canPickRow,
	legs,
	pick,
}: FixturesTapeTableProps) {
	const navigate = useNavigate();
	const basketState = useBasket();
	const legCountRef = useRef(0);
	legCountRef.current = selectUnifiedLegs(basketState).length;
	const scrollRef = useRef<HTMLDivElement>(null);
	const focusIdxRef = useRef(-1);
	const rowsRef = useRef(visibleFixtures);
	rowsRef.current = visibleFixtures;

	const virtualizer = useVirtualizer({
		count: visibleFixtures.length,
		getScrollElement: () => scrollRef.current,
		estimateSize: () => VIRTUAL_ROW_HEIGHT,
		overscan: 6,
		initialRect: { width: 1200, height: 640 },
		observeElementRect: observeVirtualRect(640),
	});

	useEffect(() => {
		if (focusedFixtureId !== null) {
			const idx = visibleFixtures.findIndex((f) => f.fixture_id === focusedFixtureId);
			if (idx >= 0) focusIdxRef.current = idx;
		}
	}, [focusedFixtureId, visibleFixtures]);

	useEffect(() => {
		registerTapeNavigator({
			move(delta: 1 | -1): boolean {
				const rows = rowsRef.current;
				if (rows.length === 0) return false;
				const nextIdx =
					delta === 1
						? Math.min(rows.length - 1, focusIdxRef.current + 1)
						: Math.max(0, focusIdxRef.current <= 0 ? 0 : focusIdxRef.current - 1);
				focusIdxRef.current = nextIdx;
				const active = rows[nextIdx];
				if (!active) return false;
				if (legCountRef.current === 0) {
					workstationActions.setDockTab("inspector");
				}
				workstationActions.setFocusedFixture({
					fixture_id: active.fixture_id,
					match_code: active.match_code ?? "",
					home_team: active.home_team,
					away_team: active.away_team,
					competition: active.competition,
					kickoff_utc: active.kickoff_utc,
				});
				if (rows.length > 20) {
					virtualizer.scrollToIndex(nextIdx, { align: "auto" });
				}
				return true;
			},
			openFocused(): boolean {
				const rows = rowsRef.current;
				if (rows.length === 0 || focusIdxRef.current < 0) return false;
				const target = rows[Math.min(focusIdxRef.current, rows.length - 1)];
				if (!target) return false;
				void navigate({
					to: "/fixtures/$id",
					params: { id: String(target.fixture_id) },
					search: asOf ? { asOf } : {},
				});
				return true;
			},
		});
		return () => registerTapeNavigator(null);
	}, [asOf, navigate, virtualizer]);

	function handleRowFocus(fixture: TodayFixture, idx: number, event: React.MouseEvent<HTMLTableRowElement>) {
		if (isInteractiveClick(event.target)) return;
		focusIdxRef.current = idx;
		if (legCountRef.current === 0) {
			workstationActions.setDockTab("inspector");
		}
		workstationActions.setFocusedFixture({
			fixture_id: fixture.fixture_id,
			match_code: fixture.match_code ?? "",
			home_team: fixture.home_team,
			away_team: fixture.away_team,
			competition: fixture.competition,
			kickoff_utc: fixture.kickoff_utc,
		});
	}

	const useWindowing = visibleFixtures.length > 20;
	const virtualItems = useWindowing ? virtualizer.getVirtualItems() : [];
	const totalSize = useWindowing ? virtualizer.getTotalSize() : 0;
	const paddingTop = useWindowing && virtualItems.length > 0 ? (virtualItems[0]?.start ?? 0) : 0;
	const paddingBottom =
		useWindowing && virtualItems.length > 0
			? Math.max(0, totalSize - (virtualItems[virtualItems.length - 1]?.end ?? 0))
			: 0;
	const colCount = lens === "cross_venue" ? 7 : lens === "sporttery" ? 12 : 8;

	const renderIndices = useWindowing ? virtualItems.map((item) => item.index) : visibleFixtures.map((_, idx) => idx);

	return (
		<div
			ref={scrollRef}
			className={
				useWindowing
					? "max-h-[640px] overflow-auto rounded-lg border border-border"
					: "overflow-x-auto rounded-lg border border-border"
			}
			data-testid={`tape-lens-${lens}`}
			data-dual-dock={isDualDock ? "true" : "false"}
		>
			<Table data-density="compact">
				{lens === "cross_venue" ? (
					<TableHeader>
						<TableRow>
							<TableHead>开球 / 赛事</TableHead>
							<TableHead className={secondaryColClass}>场域</TableHead>
							<TableHead>对阵</TableHead>
							<TableHead className={isDualDock ? "hidden" : undefined}>
								<GlossaryTerm id="eu-consensus">统一公允锚</GlossaryTerm>
							</TableHead>
							<TableHead className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
								国彩最优 / 快选
							</TableHead>
							<TableHead className={secondaryColClass}>PM $500 VWAP / 净边际</TableHead>
							<TableHead className={secondaryColClass}>24h 剪刀差 / 陈盘</TableHead>
						</TableRow>
					</TableHeader>
				) : lens === "sporttery" ? (
					<TableHeader>
						<TableRow>
							<TableHead>时间 / 赛事</TableHead>
							<TableHead className={secondaryColClass}>编号</TableHead>
							<TableHead>对阵</TableHead>
							<TableHead>
								<GlossaryTerm id="eligibility">资格</GlossaryTerm>
							</TableHead>
							<TableHead className="sticky right-0 z-10 bg-card shadow-[-1px_0_0_0_var(--border)]">
								竞彩 H/D/A
							</TableHead>
							<TableHead className={secondaryColClass}>统一公允锚</TableHead>
							<TableHead className={secondaryColClass}>
								<GlossaryTerm id="ev">EV H/D/A</GlossaryTerm>
							</TableHead>
							<TableHead>HHAD 跨线</TableHead>
							<TableHead className={secondaryColClass}>EV_lower 区间</TableHead>
							<TableHead className={secondaryColClass}>陈盘 / 尖锐漂移</TableHead>
							<TableHead className={secondaryColClass}>24h 轨迹</TableHead>
							<TableHead className={`${secondaryColClass} text-center`}>
								<GlossaryTerm id="books">books</GlossaryTerm>
							</TableHead>
						</TableRow>
					</TableHeader>
				) : (
					<TableHeader>
						<TableRow>
							<TableHead>开球 / 赛事</TableHead>
							<TableHead>对阵</TableHead>
							<TableHead>合约语义锁</TableHead>
							<TableHead>统一公允锚</TableHead>
							<TableHead>最优 $500 VWAP</TableHead>
							<TableHead>Top-5 深度 (USDC)</TableHead>
							<TableHead>扣费净边际</TableHead>
							<TableHead>尖锐领先滞后</TableHead>
						</TableRow>
					</TableHeader>
				)}
				<TableBody>
					{paddingTop > 0 ? (
						<tr>
							<td colSpan={colCount} style={{ height: paddingTop, padding: 0, border: 0 }} />
						</tr>
					) : null}
					{renderIndices.map((idx) => {
						const fixture = visibleFixtures[idx];
						if (!fixture) return null;
						const canPick = canPickRow(fixture);
						const isFocused = focusedFixtureId === fixture.fixture_id;
						const rowCtx = {
							fixture,
							effectiveNow,
							now,
							asOf,
							canPick,
							isDualDock,
							secondaryColClass,
							legs,
							hhadLegs: basketState.hhadLegs,
							pick,
						};
						return (
							<TableRow
								key={fixture.fixture_id}
								data-index={idx}
								data-testid="fixtures-row"
								data-fixture-id={fixture.fixture_id}
								data-match-code={fixture.match_code ?? ""}
								data-home-team={fixture.home_team}
								data-away-team={fixture.away_team}
								data-competition={fixture.competition}
								data-focused={isFocused ? "true" : undefined}
								onClick={(e) => handleRowFocus(fixture, idx, e)}
								className={
									isFocused
										? "cursor-pointer bg-accent/50 outline-1 outline-ring"
										: lens === "sporttery" && !canPick
											? "cursor-pointer bg-muted/50"
											: "cursor-pointer hover:bg-muted/40"
								}
							>
								{lens === "cross_venue" ? (
									<CrossVenueRowCells ctx={rowCtx} />
								) : lens === "sporttery" ? (
									<SportteryRowCells ctx={rowCtx} />
								) : (
									<PolymarketRowCells ctx={rowCtx} />
								)}
							</TableRow>
						);
					})}
					{paddingBottom > 0 ? (
						<tr>
							<td colSpan={colCount} style={{ height: paddingBottom, padding: 0, border: 0 }} />
						</tr>
					) : null}
				</TableBody>
			</Table>
		</div>
	);
}
