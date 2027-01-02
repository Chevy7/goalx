import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { HttpResponse, http } from "msw";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import { fixtureEvidenceKey } from "../../lib/query-keys";
import { fixtureEvidenceFixture } from "../../mocks/handlers";
import { server } from "../../mocks/server";
import { AskAnalystPanel } from "./ask-analyst";
import { EvidenceChainSection } from "./evidence-chain";

function makeEvidenceForFixture(fixtureId: number, caliber: string) {
	return {
		...fixtureEvidenceFixture,
		fixture_id: fixtureId,
		caliber,
	};
}

describe("Ex-H5.2 EvidenceChain & AskAnalystPanel fixture switch stream isolation", () => {
	it("aborts in-flight SSE stream and resets ask session when switching cached fixture on /desk", async () => {
		const encoder = new TextEncoder();
		const captured101: {
			signal: AbortSignal | null;
			ctrl: ReadableStreamDefaultController<Uint8Array> | null;
		} = { signal: null, ctrl: null };

		server.use(
			http.get("*/api/v1/fixtures/:id/evidence", ({ params }) => {
				const fid = Number(params["id"]);
				return HttpResponse.json(makeEvidenceForFixture(fid, `场次 #${fid} 三轨存证口径`));
			}),
			http.post("*/api/v1/fixtures/101/ask", ({ request }) => {
				captured101.signal = request.signal;
				const stream = new ReadableStream<Uint8Array>({
					start(controller) {
						captured101.ctrl = controller;
						controller.enqueue(encoder.encode('data: {"type":"delta","delta":"场次101首段分析"}\r\n\r\n'));
					},
				});
				return new HttpResponse(stream, {
					headers: { "content-type": "text/event-stream" },
				});
			}),
		);

		const client = new QueryClient({
			defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
		});
		// Pre-warm fixture 102 in QueryClient cache so switching 101 -> 102 renders synchronously without unmounting ChainBody!
		client.setQueryData(fixtureEvidenceKey(102), makeEvidenceForFixture(102, "场次 #102 三轨存证口径"));

		function Harness() {
			const [fid, setFid] = useState(101);
			return (
				<div>
					<button type="button" data-testid="switch-to-102" onClick={() => setFid(102)}>
						下一场 j
					</button>
					<EvidenceChainSection fixtureId={fid} />
				</div>
			);
		}

		const rootRoute = createRootRoute({ component: Harness });
		const router = createRouter({
			routeTree: rootRoute,
			history: createMemoryHistory({ initialEntries: ["/"] }),
		});
		render(
			<QueryClientProvider client={client}>
				<RouterProvider router={router} />
			</QueryClientProvider>,
		);

		expect(await screen.findByTestId("chain-caliber")).toHaveTextContent("场次 #101 三轨存证口径");
		fireEvent.click(screen.getByTestId("chain-ask-toggle"));
		expect(screen.getByTestId("ask-panel")).toBeInTheDocument();

		fireEvent.change(screen.getByTestId("ask-input"), { target: { value: "这场伤停怎么看？" } });
		fireEvent.click(screen.getByTestId("ask-submit"));

		await waitFor(() => {
			expect(screen.getByTestId("ask-messages")).toHaveTextContent("场次101首段分析");
		});
		expect(captured101.signal).not.toBeNull();
		expect(captured101.signal?.aborted).toBe(false);

		// Simulate pressing 'j' to switch focus from fixture 101 to cached fixture 102 mid-stream:
		fireEvent.click(screen.getByTestId("switch-to-102"));

		await waitFor(() => {
			expect(screen.getByTestId("chain-caliber")).toHaveTextContent("场次 #102 三轨存证口径");
		});
		expect(captured101.signal?.aborted).toBe(true);

		// Even if old stream attempts to push trailing bytes, fixture 102's ask panel must remain empty:
		try {
			captured101.ctrl?.enqueue(encoder.encode('data: {"type":"delta","delta":"101串场污染"}\r\n\r\n'));
		} catch {
			// Expected if stream is already cancelled.
		}

		expect(screen.getByTestId("ask-messages")).toBeEmptyDOMElement();
		expect(screen.queryByTestId("ask-citations")).toBeNull();
		expect(screen.getByTestId("ask-submit")).toHaveTextContent("追问");
	});

	it("defensively aborts and clears AskAnalystPanel when fixtureId prop changes without parent key", async () => {
		const encoder = new TextEncoder();
		const captured: { signal: AbortSignal | null } = { signal: null };

		server.use(
			http.post("*/api/v1/fixtures/101/ask", ({ request }) => {
				captured.signal = request.signal;
				const stream = new ReadableStream<Uint8Array>({
					start(controller) {
						controller.enqueue(encoder.encode('data: {"type":"delta","delta":"直接挂载增量"}\n\n'));
					},
				});
				return new HttpResponse(stream, {
					headers: { "content-type": "text/event-stream" },
				});
			}),
		);

		const { rerender } = render(<AskAnalystPanel fixtureId={101} intels={[]} />);
		fireEvent.change(screen.getByTestId("ask-input"), { target: { value: "测试直接切场" } });
		fireEvent.click(screen.getByTestId("ask-submit"));

		await waitFor(() => {
			expect(screen.getByTestId("ask-messages")).toHaveTextContent("直接挂载增量");
		});
		expect(captured.signal?.aborted).toBe(false);

		rerender(<AskAnalystPanel fixtureId={102} intels={[]} />);

		await waitFor(() => {
			expect(captured.signal?.aborted).toBe(true);
		});
		expect(screen.getByTestId("ask-messages")).toBeEmptyDOMElement();
		expect(screen.getByTestId("ask-submit")).toHaveTextContent("追问");
	});
});
