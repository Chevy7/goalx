/**
 * 同场互斥选项荷兰赌（Dutching）离散 ¥2 偶数元等收益配比器（WC-04 / Ex-A4）。
 *
 * 严格遵循体彩竞彩物理约束：
 * - 每一选项注额 s_i = 2 * m_i（m_i >= 1，偶数整数元），总和 <= 预算 B；
 * - 单注 ¥2 基础票派彩按官方银行家舍入（四舍六入五成双，保底 ¥2.00）计算后再乘倍数 m_i；
 * - 贪心极大极小化（Maximin）分配剩余 ¥2 单元，最大化任意命中项的最低毛回报 / 净利。
 */

export interface DutchingOptionInput {
	code: string;
	label?: string | undefined;
	odds: number;
}

export interface DutchingAllocationItem {
	code: string;
	label: string;
	odds: number;
	multiple: number;
	stake: number;
	grossPayout: number;
	netProfit: number;
}

export type DutchingAllocationResult =
	| {
			ok: true;
			budget: number;
			totalStake: number;
			effectiveOdds: number;
			impliedSum: number;
			minGrossPayout: number;
			maxGrossPayout: number;
			minNetProfit: number;
			maxNetProfit: number;
			allocations: DutchingAllocationItem[];
	  }
	| {
			ok: false;
			reason: string;
	  };

function roundHalfEvenCents(rawYuan: number): number {
	const scaled = rawYuan * 100;
	const floor = Math.floor(scaled);
	const diff = scaled - floor;
	const eps = 1e-9;
	let cents: number;
	if (Math.abs(diff - 0.5) <= eps) {
		cents = floor % 2 === 0 ? floor : floor + 1;
	} else {
		cents = Math.round(scaled);
	}
	return cents / 100;
}

/** 单注 ¥2 基础票官方舍入派彩（单关无 20 万封顶，保底 ¥2.00）。 */
export function singleBaseTicketPayoutYuan(odds: number): number {
	return Math.max(2.0, roundHalfEvenCents(2 * odds));
}

export function allocateDutchingStakes(
	selections: readonly DutchingOptionInput[],
	budgetYuan: number,
): DutchingAllocationResult {
	if (selections.length < 2) {
		return {
			ok: false,
			reason: "至少选择 2 个同场同玩法互斥选项才可计算荷兰赌配比",
		};
	}
	if (selections.some((item) => !Number.isFinite(item.odds) || item.odds <= 1)) {
		return {
			ok: false,
			reason: "存在无效赔率（所有选项赔率须 > 1.00）",
		};
	}
	if (!Number.isFinite(budgetYuan) || budgetYuan <= 0 || !Number.isInteger(budgetYuan) || budgetYuan % 2 !== 0) {
		return {
			ok: false,
			reason: "总预算须为 ¥2 的偶数正整数元（如 ¥20、¥100）",
		};
	}
	const minRequired = selections.length * 2;
	if (budgetYuan < minRequired) {
		return {
			ok: false,
			reason: `预算不足：已选 ${selections.length} 项至少需 ¥${minRequired}（每项最低 ¥2）`,
		};
	}

	const totalUnits = budgetYuan / 2;
	const basePayouts = selections.map((s) => singleBaseTicketPayoutYuan(s.odds));
	const multiples = selections.map(() => 1);
	let assignedUnits = selections.length;

	while (assignedUnits < totalUnits) {
		let bestIdx = 0;
		let minCurrentPayout = Number.POSITIVE_INFINITY;
		for (let i = 0; i < selections.length; i += 1) {
			const curPayout = (multiples[i] ?? 1) * (basePayouts[i] ?? 2);
			const bestBase = basePayouts[bestIdx] ?? 2;
			const curBase = basePayouts[i] ?? 2;
			if (
				curPayout < minCurrentPayout - 1e-9 ||
				(Math.abs(curPayout - minCurrentPayout) <= 1e-9 && curBase < bestBase)
			) {
				minCurrentPayout = curPayout;
				bestIdx = i;
			}
		}
		multiples[bestIdx] = (multiples[bestIdx] ?? 1) + 1;
		assignedUnits += 1;
	}

	const totalStake = multiples.reduce((acc, m) => acc + m * 2, 0);
	const allocations: DutchingAllocationItem[] = selections.map((sel, i) => {
		const multiple = multiples[i] ?? 1;
		const stake = multiple * 2;
		const grossPayout = Math.round(multiple * (basePayouts[i] ?? 2) * 100) / 100;
		const netProfit = Math.round((grossPayout - totalStake) * 100) / 100;
		return {
			code: sel.code,
			label: sel.label ?? sel.code,
			odds: sel.odds,
			multiple,
			stake,
			grossPayout,
			netProfit,
		};
	});

	const payouts = allocations.map((a) => a.grossPayout);
	const profits = allocations.map((a) => a.netProfit);
	const impliedSum = selections.reduce((acc, s) => acc + 1 / s.odds, 0);

	return {
		ok: true,
		budget: budgetYuan,
		totalStake,
		effectiveOdds: impliedSum > 0 ? Math.round((1 / impliedSum) * 10000) / 10000 : 0,
		impliedSum: Math.round(impliedSum * 10000) / 10000,
		minGrossPayout: Math.min(...payouts),
		maxGrossPayout: Math.max(...payouts),
		minNetProfit: Math.min(...profits),
		maxNetProfit: Math.max(...profits),
		allocations,
	};
}
