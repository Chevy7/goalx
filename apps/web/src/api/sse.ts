import { apiBaseUrl } from "./client";

/** Native SSE JSON frame contract emitted by ``POST /api/v1/fixtures/{id}/ask``. */
export type AskSseFrame =
	| { type: "delta"; delta: string }
	| { type: "done"; degraded?: string; recorded_at?: string; model?: string; usage?: Record<string, number> }
	| { type: "error"; message: string };

/** Parse complete SSE frames from a buffered chunk, returning parsed frames and remainder. */
export function parseSseBuffer(buffer: string): { frames: AskSseFrame[]; rest: string } {
	const blocks = buffer.split(/\r?\n\r?\n/);
	const rest = blocks.pop() ?? "";
	const frames: AskSseFrame[] = [];
	for (const block of blocks) {
		for (const line of block.split(/\r?\n/)) {
			if (!line.startsWith("data:")) continue;
			const raw = (line.startsWith("data: ") ? line.slice(6) : line.slice(5)).trim();
			if (!raw) continue;
			try {
				const parsed = JSON.parse(raw) as AskSseFrame;
				if (parsed && typeof parsed === "object" && "type" in parsed) {
					frames.push(parsed);
				}
			} catch {
				// Ignore malformed frame fragments instead of aborting the whole stream.
			}
		}
	}
	return { frames, rest };
}

export interface StreamAskOptions {
	fixtureId: number;
	question: string;
	signal?: AbortSignal;
	onDelta: (delta: string) => void;
	onDone?: (frame: Extract<AskSseFrame, { type: "done" }>) => void;
}

/**
 * Stream analyst Q&A over native ``fetch`` + ``ReadableStream`` SSE.
 *
 * Uses ``globalThis.fetch`` at call time so MSW interception works seamlessly.
 * Propagates HTTP error detail (e.g. 429 BUDGET_EXCEEDED) and cancels cleanly
 * when ``signal`` aborts without emitting a synthetic error.
 */
export async function streamAskAnalyst({
	fixtureId,
	question,
	signal,
	onDelta,
	onDone,
}: StreamAskOptions): Promise<void> {
	const response = await globalThis.fetch(`${apiBaseUrl}/api/v1/fixtures/${fixtureId}/ask`, {
		method: "POST",
		headers: {
			"content-type": "application/json",
			accept: "text/event-stream",
		},
		body: JSON.stringify({ question }),
		...(signal ? { signal } : {}),
	});
	if (!response.ok) {
		let message = `追问失败（HTTP ${response.status}）`;
		try {
			const payload = (await response.json()) as { detail?: string };
			if (payload.detail) message = payload.detail;
		} catch {
			// Keep default HTTP message when body is not JSON.
		}
		throw new Error(message);
	}
	if (!response.body) {
		throw new Error("服务端未返回可读事件流");
	}
	const reader = response.body.getReader();
	const decoder = new TextDecoder();
	let buffer = "";
	const onAbort = () => {
		void reader.cancel().catch(() => undefined);
	};
	if (signal?.aborted) {
		onAbort();
		return;
	}
	signal?.addEventListener("abort", onAbort, { once: true });
	try {
		for (;;) {
			if (signal?.aborted) return;
			const { done, value } = await reader.read();
			if (signal?.aborted) return;
			if (done) break;
			buffer += decoder.decode(value, { stream: true });
			const { frames, rest } = parseSseBuffer(buffer);
			buffer = rest;
			for (const frame of frames) {
				if (signal?.aborted) return;
				if (frame.type === "delta") {
					onDelta(frame.delta);
				} else if (frame.type === "error") {
					throw new Error(frame.message || "追问失败");
				} else if (frame.type === "done") {
					onDone?.(frame);
				}
			}
		}
		if (!signal?.aborted && buffer.trim()) {
			const { frames } = parseSseBuffer(`${buffer}\n\n`);
			for (const frame of frames) {
				if (signal?.aborted) return;
				if (frame.type === "delta") onDelta(frame.delta);
				else if (frame.type === "error") throw new Error(frame.message || "追问失败");
				else if (frame.type === "done") onDone?.(frame);
			}
		}
	} catch (err) {
		if (signal?.aborted) return;
		throw err;
	} finally {
		signal?.removeEventListener("abort", onAbort);
		void reader.cancel().catch(() => undefined);
	}
}
