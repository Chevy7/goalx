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
