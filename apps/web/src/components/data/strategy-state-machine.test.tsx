import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { StrategyStateMachine } from "./strategy-state-machine";

test("locks human-only promotion when independent exposures < 200 or conditions unmet", () => {
	render(
		<StrategyStateMachine currentStage="live-paper" independentExposuresN={12} conditionsMet={1} conditionsTotal={3} />,
	);
	expect(screen.getByTestId("strategy-stage-live-paper")).toHaveAttribute("aria-current", "step");
	expect(screen.getByTestId("strategy-promote-btn")).toBeDisabled();
	expect(screen.getByTestId("strategy-promote-btn")).toHaveTextContent("晋升已锁定（仅限人工审签）");
});

test("enables human approval label only when non-terminal, breakers clear, exposures >= 200, and all conditions met", () => {
	const { rerender } = render(
		<StrategyStateMachine
			currentStage="candidate"
			independentExposuresN={220}
			conditionsMet={3}
			conditionsTotal={3}
			breakers={[{ key: "clv", label: "CLV 失守熔断", status: "tripped", detail: "CLV 连续转负" }]}
		/>,
	);
	expect(screen.getByTestId("strategy-promote-btn")).toBeDisabled();
	expect(screen.getByTestId("strategy-state-machine")).toHaveTextContent("已触发");

	rerender(
		<StrategyStateMachine
			currentStage="live-real"
			independentExposuresN={220}
			conditionsMet={3}
			conditionsTotal={3}
			breakers={[{ key: "clv", label: "CLV 失守熔断", status: "ok", detail: "正常" }]}
		/>,
	);
	expect(screen.getByTestId("strategy-promote-btn")).toBeDisabled();

	rerender(
		<StrategyStateMachine
			currentStage="candidate"
			independentExposuresN={220}
			conditionsMet={3}
			conditionsTotal={3}
			breakers={[{ key: "clv", label: "CLV 失守熔断", status: "ok", detail: "正常" }]}
		/>,
	);
	expect(screen.getByTestId("strategy-promote-btn")).toBeEnabled();
});
