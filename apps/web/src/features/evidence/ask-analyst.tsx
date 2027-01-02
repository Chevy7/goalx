import { type FormEvent, useEffect, useRef, useState } from "react";
import { streamAskAnalyst } from "../../api/sse";
import type { IntelItem } from "../../api/types";
import { shortTime, TABULAR_NUMS } from "../../lib/ui";

/**
 * v4 Ticket 04: Native SSE analyst Q&A panel (zero @ai-sdk / @ag-ui deps).
 *
 * Keeps decision-moment citation filtering (only intel collected at or before
 * question submission time is attached to an assistant answer).
 */

type ChatMessage = {
	id: string;
	role: "user" | "assistant";
	text: string;
	decidedAt?: number;
};

export function AskAnalystPanel({ fixtureId, intels }: { fixtureId: number; intels: IntelItem[] }) {
	const [messages, setMessages] = useState<ChatMessage[]>([]);
	const [input, setInput] = useState("");
	const [streaming, setStreaming] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const abortRef = useRef<AbortController | null>(null);
	const prevFixtureIdRef = useRef(fixtureId);

	useEffect(() => {
		if (prevFixtureIdRef.current !== fixtureId) {
			prevFixtureIdRef.current = fixtureId;
			abortRef.current?.abort();
			abortRef.current = null;
			setMessages([]);
			setInput("");
			setStreaming(false);
			setError(null);
		}
		return () => {
			abortRef.current?.abort();
			abortRef.current = null;
		};
	}, [fixtureId]);

	const intelsAsOf = (moment?: number): IntelItem[] => {
		if (moment === undefined) return [];
		return intels.filter((intel) => new Date(intel.collected_at).getTime() <= moment);
	};

	async function submit(event: FormEvent) {
		event.preventDefault();
		const text = input.trim();
		if (!text || streaming) return;
		const moment = Date.now();
		const userId = crypto.randomUUID();
		const assistantId = crypto.randomUUID();
		setInput("");
		setError(null);
		setStreaming(true);
		setMessages((prev) => [
			...prev,
			{ id: userId, role: "user", text },
			{ id: assistantId, role: "assistant", text: "", decidedAt: moment },
		]);
		const controller = new AbortController();
		abortRef.current = controller;
		try {
			await streamAskAnalyst({
				fixtureId,
				question: text,
				signal: controller.signal,
				onDelta: (delta) => {
					if (controller.signal.aborted) return;
					setMessages((prev) => prev.map((m) => (m.id === assistantId ? { ...m, text: m.text + delta } : m)));
				},
			});
		} catch (err) {
			if (!controller.signal.aborted) {
				setError(err instanceof Error ? err.message : "追问失败");
			}
		} finally {
			if (abortRef.current === controller) {
				abortRef.current = null;
				setStreaming(false);
			}
		}
	}

	return (
		<div className="mt-2 rounded-md border border-border p-3" data-testid="ask-panel">
			<p className="text-xs text-muted-foreground">
				回答只引用上方已存证情报（来源/时点随徽章）；证据覆盖不足处 analyst 会明说——advisory 参考，不改注策。
			</p>
			<div className="mt-2 space-y-2" data-testid="ask-messages">
				{messages.map((message, index) => {
					const isLastAssistant = message.role === "assistant" && streaming && index === messages.length - 1;
					const cited = message.role === "assistant" && !isLastAssistant ? intelsAsOf(message.decidedAt) : [];
					return (
						<div
							key={message.id}
							className={
								message.role === "user"
									? "ml-auto w-fit max-w-[85%] rounded-lg bg-info/10 px-3 py-1.5 text-sm"
									: "max-w-[90%] rounded-lg border border-border bg-background px-3 py-1.5 text-sm"
							}
							data-testid={`ask-msg-${message.role}`}
						>
							<span>{message.text}</span>
							{isLastAssistant ? (
								<span className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse bg-info align-middle" aria-hidden />
							) : null}
							{cited.length > 0 ? (
								<span className="mt-1.5 flex flex-wrap gap-1" data-testid="ask-citations">
									{cited.map((intel) => (
										<span
											key={`${intel.kind}-${intel.collected_at}-${intel.text}`}
											className="rounded bg-info/10 px-1 text-xs text-info"
											title={intel.text}
										>
											{intel.source} · {shortTime(intel.collected_at)}
										</span>
									))}
								</span>
							) : null}
						</div>
					);
				})}
			</div>
			{error ? (
				<p className="mt-1 text-xs text-destructive" data-testid="ask-error">
					{error}——可重试或稍后再问。
					<button type="button" className="ml-1 underline" onClick={() => setError(null)}>
						清除
					</button>
				</p>
			) : null}
			<form className="mt-2 flex gap-2" onSubmit={(e) => void submit(e)}>
				<input
					value={input}
					onChange={(event) => setInput(event.target.value)}
					placeholder="例如：这场为什么把负概率上调？"
					aria-label="追问 analyst"
					data-testid="ask-input"
					className="flex-1 rounded-md border border-input bg-background px-2 py-1.5 text-sm"
				/>
				<button
					type="submit"
					disabled={!input.trim() || streaming}
					data-testid="ask-submit"
					className="rounded-md bg-primary px-3 py-1.5 text-sm font-medium text-primary-foreground disabled:opacity-40"
				>
					{streaming ? "回答中…" : "追问"}
				</button>
			</form>
			<p className={`mt-1 text-xs text-muted-foreground ${TABULAR_NUMS}`}>
				每次追问经 GLM（analyst 档）计费并记入成本台账；无情报场次不调模型。
			</p>
		</div>
	);
}
