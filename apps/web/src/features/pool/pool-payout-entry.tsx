import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { importPoolState } from "../../api/goalx";
import { invalidatePoolViews, slipsKey } from "../../lib/query-keys";
import { errorText, TABULAR_NUMS } from "../../lib/ui";

const GAME_LABELS: Record<"ttt14" | "pick9" | "goals4", string> = {
	ttt14: "14场胜负彩",
	pick9: "任选9场",
	goals4: "四场进球",
};

export function PoolPayoutEntrySection({
	periodNo,
	marketCode,
	testidPrefix = "pool-payout",
}: {
	periodNo: string | undefined;
	marketCode: "ttt14" | "pick9" | "goals4";
	testidPrefix?: string;
}) {
	const queryClient = useQueryClient();
	const [open, setOpen] = useState(false);
	const [firstPrize, setFirstPrize] = useState("");
	const [secondPrize, setSecondPrize] = useState("");
	const [voidSeqsText, setVoidSeqsText] = useState("");
	const [source, setSource] = useState("manual_official");
	const [feedback, setFeedback] = useState<string | null>(null);

	const mutation = useMutation({
		mutationFn: importPoolState,
		onSuccess: (res) => {
			setFeedback(
				`已保存第 ${res.period_no} 期 ${GAME_LABELS[marketCode]} 官方派彩（已结算 ${res.settled_slips ?? 0} 张纸面池票）`,
			);
			invalidatePoolViews(queryClient);
			void queryClient.invalidateQueries({ queryKey: slipsKey });
		},
		onError: (err) => {
			setFeedback(`录入失败：${errorText(err)}`);
		},
	});

	if (!periodNo) return null;

	const firstNum = Number(firstPrize);
	const secondNum = Number(secondPrize);
	const firstValid = firstPrize.trim().length > 0 && Number.isFinite(firstNum) && firstNum >= 0;
	const secondValid =
		marketCode !== "ttt14" || (secondPrize.trim().length > 0 && Number.isFinite(secondNum) && secondNum >= 0);

	function handleSubmit() {
		if (!periodNo || !firstValid || !secondValid) return;
		const parsedVoid = voidSeqsText
			.split(/[,，\s]+/u)
			.map((s) => s.trim())
			.filter((s) => s.length > 0)
			.map(Number)
			.filter((n) => Number.isInteger(n) && n >= 1);
		mutation.mutate({
			period_no: periodNo,
			market_code: marketCode,
			first_prize: firstNum,
			...(marketCode === "ttt14" ? { second_prize: secondNum } : {}),
			...(parsedVoid.length > 0 ? { void_match_seqs: parsedVoid } : {}),
			source: source.trim() || "manual_official",
		});
	}

	return (
		<section
			aria-label="官方奖级派彩录入"
			data-testid={`${testidPrefix}-section`}
			className="mb-5 rounded-lg border border-border bg-card p-3"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<div className="text-xs">
					<span className="font-medium text-foreground">官方奖级派彩录入（{GAME_LABELS[marketCode]}）</span>
					<span className="ml-2 text-muted-foreground">
						录入当期官方单注派彩金额后，赛果齐备的纸面池票自动核对结算（缺奖金保持 awaiting_payout_tier）。
					</span>
				</div>
				<button
					type="button"
					data-testid={`${testidPrefix}-toggle`}
					onClick={() => setOpen((v) => !v)}
					className="rounded-md border border-border px-2.5 py-1 text-xs hover:bg-muted"
				>
					{open ? "收起派彩录入" : "录入官方派彩"}
				</button>
			</div>

			{open ? (
				<div className="mt-3 flex flex-wrap items-end gap-2 text-xs">
					<label className="space-y-1">
						<span className="block text-muted-foreground">一等奖单注奖金（¥）</span>
						<input
							type="number"
							min={0}
							step="0.01"
							data-testid={`${testidPrefix}-first`}
							value={firstPrize}
							onChange={(e) => setFirstPrize(e.target.value)}
							placeholder="如 12000"
							className={`w-28 rounded-md border border-border bg-background px-2 py-1 font-mono text-sm ${TABULAR_NUMS}`}
						/>
					</label>
					{marketCode === "ttt14" ? (
						<label className="space-y-1">
							<span className="block text-muted-foreground">二等奖单注奖金（¥）</span>
							<input
								type="number"
								min={0}
								step="0.01"
								data-testid={`${testidPrefix}-second`}
								value={secondPrize}
								onChange={(e) => setSecondPrize(e.target.value)}
								placeholder="如 350"
								className={`w-28 rounded-md border border-border bg-background px-2 py-1 font-mono text-sm ${TABULAR_NUMS}`}
							/>
						</label>
					) : null}
					<label className="space-y-1">
						<span className="block text-muted-foreground">无效场次序号（可选）</span>
						<input
							type="text"
							data-testid={`${testidPrefix}-void`}
							value={voidSeqsText}
							onChange={(e) => setVoidSeqsText(e.target.value)}
							placeholder="如 14"
							className={`w-24 rounded-md border border-border bg-background px-2 py-1 font-mono text-sm ${TABULAR_NUMS}`}
						/>
					</label>
					<label className="space-y-1">
						<span className="block text-muted-foreground">来源</span>
						<input
							type="text"
							data-testid={`${testidPrefix}-source`}
							value={source}
							onChange={(e) => setSource(e.target.value)}
							className="w-32 rounded-md border border-border bg-background px-2 py-1 text-sm"
						/>
					</label>
					<button
						type="button"
						data-testid={`${testidPrefix}-submit`}
						disabled={!firstValid || !secondValid || mutation.isPending}
						onClick={handleSubmit}
						className="rounded-md bg-primary px-3 py-1.5 text-xs font-medium text-primary-foreground disabled:opacity-40"
					>
						{mutation.isPending ? "保存结算中…" : "保存并结算纸面票"}
					</button>
				</div>
			) : null}

			{feedback ? (
				<p className="mt-2 text-xs text-info" data-testid={`${testidPrefix}-feedback`}>
					{feedback}
				</p>
			) : null}
		</section>
	);
}
