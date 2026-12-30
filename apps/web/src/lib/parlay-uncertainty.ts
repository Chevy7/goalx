/**
 * 串关联合不确定度与单次保守下界单源计算（与后端 `betting/pricing_gate.py:joint_parlay_uncertainty` 逐位对齐）。
 *
 * 彻底消除将已扣减 `k * sigma_p` 的各腿 `p_lower` 直接相乘导致的重复折减惩罚。
 */
export const DEFAULT_K_CONSERVATIVE = 1.5;

export type JointParlayEstimate = {
	readonly pJoint: number;
	readonly sigmaJoint: number;
	readonly pJointLower: number;
};

export function jointParlayUncertainty(
	probs: readonly number[],
	sigmas: readonly number[],
	options?: { readonly rhoStress?: number; readonly k?: number },
): JointParlayEstimate {
	const m = probs.length;
	if (m === 0) {
		throw new Error("串关至少包含 1 腿");
	}
	if (sigmas.length !== m) {
		throw new Error(`probs 与 sigmas 长度不一致: ${m} vs ${sigmas.length}`);
	}
	const rhoStress = options?.rhoStress ?? 0;
	const k = options?.k ?? DEFAULT_K_CONSERVATIVE;
	if (!Number.isFinite(rhoStress) || rhoStress < 0 || rhoStress > 1) {
		throw new Error(`rhoStress 须在 [0, 1] 内，收到 ${rhoStress}`);
	}
	if (!Number.isFinite(k) || k < 0) {
		throw new Error(`k 须为非负有限数，收到 ${k}`);
	}
	const ps: number[] = [];
	const ss: number[] = [];
	for (let i = 0; i < m; i += 1) {
		const p = probs[i] ?? Number.NaN;
		const s = sigmas[i] ?? Number.NaN;
		if (!Number.isFinite(p) || !Number.isFinite(s)) {
			throw new Error("probs / sigmas 必须为有限数");
		}
		if (p < 0 || p > 1) {
			throw new RangeError(`单腿概率须在 [0, 1] 内，收到 ${p}`);
		}
		if (s < 0) {
			throw new RangeError(`sigma 须为非负有限数，收到 ${s}`);
		}
		ps.push(p);
		ss.push(s);
	}

	let pJoint = 1;
	for (const p of ps) {
		pJoint *= p;
	}
	const sens: number[] = [];
	for (let i = 0; i < m; i += 1) {
		let loo = 1;
		for (let j = 0; j < m; j += 1) {
			if (j !== i) {
				loo *= ps[j] ?? 0;
			}
		}
		sens.push(loo * (ss[i] ?? 0));
	}
	let varDiag = 0;
	for (const s of sens) {
		varDiag += s * s;
	}
	let varCross = 0;
	if (rhoStress > 0 && m > 1) {
		let pairSum = 0;
		for (let i = 0; i < m; i += 1) {
			for (let j = i + 1; j < m; j += 1) {
				pairSum += (sens[i] ?? 0) * (sens[j] ?? 0);
			}
		}
		varCross = 2 * rhoStress * pairSum;
	}
	const sigmaJoint = Math.sqrt(varDiag + varCross);
	const pJointLower = Math.max(0, Math.min(pJoint, pJoint - k * sigmaJoint));
	return { pJoint, sigmaJoint, pJointLower };
}
