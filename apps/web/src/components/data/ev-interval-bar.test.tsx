import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { EvIntervalBar, isQualifiedPositiveEv } from "./ev-interval-bar";

describe("EvIntervalBar (Rule U2 semantic color firewall)", () => {
	it("lights --profit only when eligible, not trapped, and evLower > 0", () => {
		expect(isQualifiedPositiveEv({ eligible: true, evLower: 0.033, adverseSelectionTrap: false })).toBe(true);
		expect(isQualifiedPositiveEv({ eligible: false, evLower: 0.033, adverseSelectionTrap: false })).toBe(false);
		expect(isQualifiedPositiveEv({ eligible: true, evLower: 0, adverseSelectionTrap: false })).toBe(false);
		expect(isQualifiedPositiveEv({ eligible: true, evLower: -0.05, adverseSelectionTrap: false })).toBe(false);
		expect(isQualifiedPositiveEv({ eligible: true, evLower: 0.05, adverseSelectionTrap: true })).toBe(false);
	});

	it("renders profit styling for qualified HHAD(-1) with positive EV_lower", () => {
		render(<EvIntervalBar evPoint={0.08} evLower={0.033} evUpper={0.12} eligible label="HHAD -1" />);
		const root = screen.getByTestId("ev-interval-bar");
		expect(root.dataset["qualifiedPositive"]).toBe("true");
		expect(root.querySelector(".text-profit")).not.toBeNull();
	});

	it("suppresses profit styling for high point-EV CRS noise with negative EV_lower", () => {
		render(<EvIntervalBar evPoint={0.064} evLower={-0.335} evUpper={0.46} eligible />);
		const root = screen.getByTestId("ev-interval-bar");
		expect(root.dataset["qualifiedPositive"]).toBe("false");
		expect(root.querySelector(".text-profit")).toBeNull();
		expect(root.querySelector(".bg-profit")).toBeNull();
	});

	it("suppresses profit styling for adverse selection trap even when evLower > 0", () => {
		render(<EvIntervalBar evPoint={0.09} evLower={0.04} evUpper={0.14} eligible adverseSelectionTrap />);
		const root = screen.getByTestId("ev-interval-bar");
		expect(root.dataset["qualifiedPositive"]).toBe("false");
		expect(root.querySelector(".text-profit")).toBeNull();
	});
});
