import type { Selection } from "./ui";

export type BookGroupTier = "sharp" | "mainstream" | "other";

export interface TripleNullable {
	readonly h?: number | null | undefined;
	readonly d?: number | null | undefined;
	readonly a?: number | null | undefined;
}

export interface BookDevigAnalysis {
	readonly complete: boolean;
	readonly overround: number | null;
	readonly returnRate: number | null;
	readonly implied: Record<Selection, number> | null;
	readonly deviation: Record<Selection, number | null>;
	readonly flagged: Record<Selection, "up" | "down" | null>;
}

const BOOK_DEVIATION_THRESHOLD = 0.05;
const FLOAT_EPS = 1e-9;

const SHARP_PATTERNS = [
	"177",
	"104",
	"545",
	":3",
	"pinnacle",
	"crown",
	"sbobet",
	"betfair",
	"sbo",
	"平博",
	"皇冠",
	"利记",
];
const MAINSTREAM_PATTERNS = [
	"281",
	"bet365",
	"williamhill",
	"william hill",
	"bwin",
	"unibet",
	"ladbrokes",
	"interwetten",
	"macauslot",
	"coral",
	"365",
	"威廉",
	"立博",
	"澳彩",
];

/**
 * 严格三向等比例去水偏差（WC-02 / Ex-A2）：
 * - 仅当三向报价均存在且 > 1 时，计算隐含和 M = Σ(1/o_i)、返还率 1/M 与归一化隐含概率 (1/o_i)/M；
 * - 任一向缺失或 ≤ 1 时标记 complete=false，绝不拿裸 1/o_i 计算偏差（避免高水软书系统性误报 ↑）。
 */
export function computeBookDevig(bookOdds: TripleNullable, consensusProb?: TripleNullable | null): BookDevigAnalysis {
	const h = bookOdds.h;
	const d = bookOdds.d;
	const a = bookOdds.a;
	const valid =
		typeof h === "number" &&
		Number.isFinite(h) &&
		h > 1 &&
		typeof d === "number" &&
		Number.isFinite(d) &&
		d > 1 &&
		typeof a === "number" &&
		Number.isFinite(a) &&
		a > 1;
	if (!valid) {
		return {
			complete: false,
			overround: null,
			returnRate: null,
			implied: null,
			deviation: { h: null, d: null, a: null },
			flagged: { h: null, d: null, a: null },
		};
	}

	const invH = 1 / h;
	const invD = 1 / d;
	const invA = 1 / a;
	const overround = invH + invD + invA;
	const returnRate = 1 / overround;
	const implied: Record<Selection, number> = {
		h: invH / overround,
		d: invD / overround,
		a: invA / overround,
	};

	const deviation: Record<Selection, number | null> = { h: null, d: null, a: null };
	const flagged: Record<Selection, "up" | "down" | null> = { h: null, d: null, a: null };

	for (const sel of ["h", "d", "a"] as const) {
		const cons = consensusProb?.[sel];
		if (typeof cons === "number" && Number.isFinite(cons)) {
			const diff = implied[sel] - cons;
			deviation[sel] = diff;
			if (Math.abs(diff) + FLOAT_EPS >= BOOK_DEVIATION_THRESHOLD) {
				flagged[sel] = diff > 0 ? "up" : "down";
			}
		}
	}

	return {
		complete: true,
		overround,
		returnRate,
		implied,
		deviation,
		flagged,
	};
}

export function classifyBookGroup(
	bookCode: string,
	displayName?: string | null,
	explicitGroup?: BookGroupTier | null,
): BookGroupTier {
	if (explicitGroup === "sharp" || explicitGroup === "mainstream" || explicitGroup === "other") {
		return explicitGroup;
	}
	const raw = `${bookCode} ${displayName ?? ""}`.toLowerCase();
	const tail = bookCode.split(":").pop()?.toLowerCase() ?? "";
	if (
		tail === "177" ||
		tail === "104" ||
		tail === "545" ||
		tail === "3" ||
		tail === "47" ||
		/(?:^|[:_-]|cid)47(?:$|[^0-9])/.test(raw) ||
		SHARP_PATTERNS.some((pat) => raw.includes(pat))
	) {
		return "sharp";
	}
	if (tail === "281" || MAINSTREAM_PATTERNS.some((pat) => raw.includes(pat))) {
		return "mainstream";
	}
	return "other";
}

const GROUP_RANK: Record<BookGroupTier, number> = {
	sharp: 0,
	mainstream: 1,
	other: 2,
};

export function sortBooksByGroup<
	T extends {
		readonly book: string;
		readonly name?: string | null | undefined;
		readonly tier_group?: BookGroupTier | null | undefined;
	},
>(books: readonly T[]): T[] {
	return [...books].sort((left, right) => {
		const gLeft = classifyBookGroup(left.book, left.name, left.tier_group);
		const gRight = classifyBookGroup(right.book, right.name, right.tier_group);
		if (GROUP_RANK[gLeft] !== GROUP_RANK[gRight]) {
			return GROUP_RANK[gLeft] - GROUP_RANK[gRight];
		}
		return (left.name ?? left.book).localeCompare(right.name ?? right.book);
	});
}

export interface OddsMovement {
	readonly direction: "up" | "down";
	readonly delta: number;
}

export function computeOddsMovement(
	openOdds: number | null | undefined,
	currentOdds: number | null | undefined,
): OddsMovement | null {
	if (
		typeof openOdds !== "number" ||
		!Number.isFinite(openOdds) ||
		openOdds <= 1 ||
		typeof currentOdds !== "number" ||
		!Number.isFinite(currentOdds) ||
		currentOdds <= 1
	) {
		return null;
	}
	const delta = Number((currentOdds - openOdds).toFixed(4));
	if (Math.abs(delta) < 0.005) {
		return null;
	}
	return {
		direction: delta > 0 ? "up" : "down",
		delta,
	};
}
