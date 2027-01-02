import { afterEach, expect, test, vi } from "vitest";
import { parseSseBuffer, streamAskAnalyst } from "./sse";

afterEach(() => {
	vi.unstubAllGlobals();
});

test("parseSseBuffer handles split chunks and skips malformed data", () => {
	const first = parseSseBuffer('data: {"type":"delta","delta":"你好"}\n\ndata: {bad}\n\ndata: {"type":"del');
	expect(first.frames).toEqual([{ type: "delta", delta: "你好" }]);
	expect(first.rest).toBe('data: {"type":"del');
	const second = parseSseBuffer(`${first.rest}ta","delta":"世界"}\n\n`);
	expect(second.frames).toEqual([{ type: "delta", delta: "世界" }]);
	expect(second.rest).toBe("");
});

test("parseSseBuffer handles CRLF frame delimiters even when split mid-delimiter across chunks", () => {
	const chunk1 = 'event: message\r\ndata: {"type":"delta","delta":"首段CRLF"}\r\n\r';
	const step1 = parseSseBuffer(chunk1);
	expect(step1.frames).toEqual([]);

	const chunk2 = '\ndata: {"type":"delta","delta":"次段CRLF"}\r';
	const step2 = parseSseBuffer(`${step1.rest}${chunk2}`);
	expect(step2.frames).toEqual([{ type: "delta", delta: "首段CRLF" }]);

	const chunk3 = '\n\r\ndata: {"type":"done","model":"glm-5"}\r\n\r\n';
	const step3 = parseSseBuffer(`${step2.rest}${chunk3}`);
	expect(step3.frames).toEqual([
		{ type: "delta", delta: "次段CRLF" },
		{ type: "done", model: "glm-5" },
	]);
	expect(step3.rest).toBe("");
});

test("streamAskAnalyst cancels cleanly on AbortSignal abort without leaking late deltas", async () => {
	const encoder = new TextEncoder();
	let streamCtrl: ReadableStreamDefaultController<Uint8Array> | null = null;
	const body = new ReadableStream<Uint8Array>({
		start(controller) {
			streamCtrl = controller;
			controller.enqueue(encoder.encode('data: {"type":"delta","delta":"前段"}\r\n\r\n'));
		},
	});
	vi.stubGlobal(
		"fetch",
		vi.fn(() => Promise.resolve(new Response(body, { headers: { "content-type": "text/event-stream" } }))),
	);
	const abortController = new AbortController();
	const received: string[] = [];
	const promise = streamAskAnalyst({
		fixtureId: 101,
		question: "切场测试",
		signal: abortController.signal,
		onDelta: (delta) => {
			received.push(delta);
			abortController.abort();
			try {
				streamCtrl?.enqueue(encoder.encode('data: {"type":"delta","delta":"已中止残片"}\r\n\r\n'));
			} catch {
				// Stream may already be cancelled once reader.cancel() fires.
			}
		},
	});
	await expect(promise).resolves.toBeUndefined();
	expect(received).toEqual(["前段"]);
});

test("streamAskAnalyst streams delta and done frames", async () => {
	const encoder = new TextEncoder();
	const body = new ReadableStream<Uint8Array>({
		start(controller) {
			controller.enqueue(encoder.encode('data: {"type":"delta","delta":"依据伤停情报，"}\n\n'));
			controller.enqueue(encoder.encode('data: {"type":"delta","delta":"主队承压。"}\n\n'));
			controller.enqueue(encoder.encode('data: {"type":"done","degraded":"no_intel"}\n\n'));
			controller.close();
		},
	});
	vi.stubGlobal(
		"fetch",
		vi.fn(() => Promise.resolve(new Response(body, { headers: { "content-type": "text/event-stream" } }))),
	);
	let text = "";
	let donePayload: Record<string, unknown> | undefined;
	await streamAskAnalyst({
		fixtureId: 1,
		question: "怎么看？",
		onDelta: (d) => {
			text += d;
		},
		onDone: (frame) => {
			donePayload = frame;
		},
	});
	expect(text).toBe("依据伤停情报，主队承压。");
	expect(donePayload).toEqual({ type: "done", degraded: "no_intel" });
});

test("streamAskAnalyst throws on HTTP error and SSE error frame", async () => {
	vi.stubGlobal(
		"fetch",
		vi.fn(() =>
			Promise.resolve(
				new Response(JSON.stringify({ detail: "月预算熔断", error_code: "BUDGET_EXCEEDED" }), {
					status: 429,
					headers: { "content-type": "application/json" },
				}),
			),
		),
	);
	await expect(streamAskAnalyst({ fixtureId: 1, question: "q", onDelta: () => undefined })).rejects.toThrow(
		"月预算熔断",
	);

	vi.stubGlobal(
		"fetch",
		vi.fn(() =>
			Promise.resolve(
				new Response('data: {"type":"error","message":"GLM 不可达"}\n\n', {
					headers: { "content-type": "text/event-stream" },
				}),
			),
		),
	);
	await expect(streamAskAnalyst({ fixtureId: 1, question: "q", onDelta: () => undefined })).rejects.toThrow(
		"GLM 不可达",
	);

	vi.stubGlobal(
		"fetch",
		vi.fn(() => Promise.resolve(new Response("not-json", { status: 502 }))),
	);
	await expect(streamAskAnalyst({ fixtureId: 1, question: "q", onDelta: () => undefined })).rejects.toThrow("HTTP 502");

	vi.stubGlobal(
		"fetch",
		vi.fn(() => Promise.resolve(new Response(null, { status: 200 }))),
	);
	await expect(streamAskAnalyst({ fixtureId: 1, question: "q", onDelta: () => undefined })).rejects.toThrow(
		"可读事件流",
	);

	let trailing = "";
	const trailingStream = new ReadableStream<Uint8Array>({
		start(controller) {
			controller.enqueue(new TextEncoder().encode('data: {"type":"delta","delta":"尾帧"}'));
			controller.close();
		},
	});
	vi.stubGlobal(
		"fetch",
		vi.fn(() => Promise.resolve(new Response(trailingStream, { headers: { "content-type": "text/event-stream" } }))),
	);
	await streamAskAnalyst({
		fixtureId: 1,
		question: "q",
		onDelta: (d) => {
			trailing += d;
		},
	});
	expect(trailing).toBe("尾帧");
});
