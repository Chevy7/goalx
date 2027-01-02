import { useQuery } from "@tanstack/react-query";
import type { StakeAdviceInput } from "../../api/types";
import { GlossaryTerm } from "../../components/glossary-term";
import { jointParlayUncertainty } from "../../lib/parlay-uncertainty";
import { TABULAR_NUMS } from "../../lib/ui";
import { stakeAdviceQueryOptions } from "./queries";

/**
 * 建议仓位展示（票 wb-06，只读不改单）：选注篮与组合头部共用一块。
 *
 * 数据源 = 后端 stake-advice 端点（单一事实来源：flat 红线 / ¼Kelly /
 * 1–5% 截断 / EV≤0 → ¥0 全在服务端）；前端只做输入组装与降级说明——
 * bankroll 读取失败、EV/赔率缺数据时不伪造建议（诚实留白）。
 *
 * 串关：调用方传联合赔率/联合 EV（`parlayAdviceInput`），注额=单关口径
 * （整注一个 Kelly，不分腿），由 note 自行标注。
 */

/** 一腿的建议输入（EV 缺数据时诚实置 null——无 EV 不给比例建议）。 */
export type AdviceLeg = {
	ev: number | null | undefined;
	odds: number;
	pHat?: number | null | undefined;
	sigmaP?: number | null | undefined;
};

/** 串关联合输入：联合赔率 = Π odds；有 (pHat, sigmaP) 时走 `jointParlayUncertainty` 单次扣减下界。 */
export function parlayAdviceInput(legs: AdviceLeg[]): { ev: number | null; odds: number } {
	const odds = legs.reduce((acc, leg) => acc * leg.odds, 1);
	if (
		legs.length > 0 &&
		legs.every(
			(leg) =>
				leg.pHat !== null &&
				leg.pHat !== undefined &&
				leg.sigmaP !== null &&
				leg.sigmaP !== undefined &&
				Number.isFinite(leg.pHat) &&
				Number.isFinite(leg.sigmaP),
		)
	) {
		const est = jointParlayUncertainty(
			legs.map((leg) => leg.pHat as number),
			legs.map((leg) => leg.sigmaP as number),
		);
		return { ev: est.pJointLower * odds - 1, odds };
	}
	let ev: number | null = 1;
	for (const leg of legs) {
		if (leg.ev === null || leg.ev === undefined) {
			ev = null;
			break;
		}
		ev *= 1 + leg.ev;
	}
	return { ev: ev === null ? null : ev - 1, odds };
}

/** bankroll 查询 → 建议输入（票 05 E16）：pending=undefined 禁用（冷缓存
 * 首访不得以 0 冒充余额触发「未入金」假断言）；error=null 诚实降级；
 * 成功无余额（真未入金）= 0（建议数学口径的资金面）。 */
export function bankrollForAdvice(query: {
	isPending: boolean;
	isError: boolean;
	data?: { balance: number | null } | undefined;
}): number | null | undefined {
	if (query.isPending) {
		return undefined;
	}
	if (query.isError) {
		return null;
	}
	return query.data?.balance ?? 0;
}

export type StakeAdviceNoteProps = {
	mode: "paper" | "live";
	/** bankroll 真金余额；null = 资金池读取失败（诚实降级）；undefined = 读取中（票 05 E16，禁用不冒充 0）。 */
	bankroll: number | null | undefined;
	ev?: number | null | undefined;
	odds: number | null;
	/** live 单注上限（1%–5%，默认 5%；票 wb-07 三档复用）。 */
	capFraction?: number;
	/** 目标竞彩计税组（如 "2027-01-02"）：live 模式下由服务端实时查询在途真金潜在派彩。 */
	taxGroup?: string | null | undefined;
	/** 校准点概率与标准差（可选）：live 模式下由服务端自动施加 Baker-McHale 收缩与保守下界。 */
	pHat?: number | null | undefined;
	sigmaP?: number | null | undefined;
	/** 标题覆盖（默认"建议仓位"；票 wb-07 三档传档位名）。 */
	label?: string | undefined;
	/** 口径补充（如"串关注额=单关口径""按最优注口径"）。 */
	note?: string | undefined;
	testid: string;
};

export function StakeAdviceNote({
	mode,
	bankroll,
	ev = null,
	odds,
	capFraction,
	taxGroup,
	pHat,
	sigmaP,
	label,
	note,
	testid,
}: StakeAdviceNoteProps) {
	const hasEv = ev !== null && ev !== undefined && Number.isFinite(ev);
	const hasProb = pHat !== null && pHat !== undefined && Number.isFinite(pHat);
	const hasSigma = sigmaP !== null && sigmaP !== undefined && Number.isFinite(sigmaP);
	const enabled = bankroll !== undefined && bankroll !== null && odds !== null && (hasEv || hasProb);
	const cap = capFraction ?? 0.05;
	const body: StakeAdviceInput | null = enabled
		? {
				mode,
				bankroll,
				...(hasEv ? { ev } : {}),
				odds,
				cap_fraction: cap,
				...(taxGroup ? { tax_group: taxGroup } : {}),
				...(hasProb ? { p_hat: pHat } : {}),
				...(hasSigma ? { sigma_p: sigmaP } : {}),
			}
		: null;
	const adviceQuery = useQuery(
		stakeAdviceQueryOptions({
			payload: body ?? {
				mode,
				bankroll: 0,
				ev: 0,
				odds: 1,
				cap_fraction: cap,
				...(taxGroup ? { tax_group: taxGroup } : {}),
				...(hasProb ? { p_hat: pHat } : {}),
				...(hasSigma ? { sigma_p: sigmaP } : {}),
			},
			enabled,
		}),
	);

	let detail: string | undefined;
	if (bankroll === undefined) {
		detail = "资金池读取中…";
	} else if (bankroll === null) {
		detail = "资金池读取失败——建议仓位暂缺（去资金页重试后再看）";
	} else if (odds === null || (!hasEv && !hasProb)) {
		detail = "该选择缺 EV/赔率数据——不给注额建议（无 EV 不伪造建议，见词典 EV 词条）";
	} else if (adviceQuery.isPending) {
		detail = "建议计算中…";
	} else if (adviceQuery.isError) {
		detail = "建议服务不可用——暂缺注额建议（可重试）";
	} else {
		detail = adviceQuery.data.reason;
	}

	return (
		<div data-testid={testid} className="rounded-md border border-border bg-muted/40 p-3 text-xs">
			<p className="font-medium text-foreground">
				{label === undefined ? (
					<>
						<GlossaryTerm id="stake-advice">建议仓位</GlossaryTerm>（只读）：
					</>
				) : (
					<>{label}（只读）：</>
				)}
				{adviceQuery.data ? (
					<span className={`${TABULAR_NUMS} ml-1`}>¥{adviceQuery.data.stake.toFixed(2)}</span>
				) : (
					<span className="ml-1 text-muted-foreground">—</span>
				)}
				<span className="ml-1 font-normal text-muted-foreground">
					（{mode === "paper" ? "纸面 flat" : "真金 ¼Kelly"}·<GlossaryTerm id="kelly">Kelly</GlossaryTerm>）
				</span>
			</p>
			<p className="mt-1 text-muted-foreground" data-testid={`${testid}-reason`}>
				{detail}
			</p>
			{note ? <p className="mt-1 text-muted-foreground">口径：{note}</p> : null}
		</div>
	);
}
