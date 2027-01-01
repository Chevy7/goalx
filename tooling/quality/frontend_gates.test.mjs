import assert from "node:assert/strict";
import { mkdtemp, mkdir, rm, writeFile } from "node:fs/promises";
import os from "node:os";
import path from "node:path";
import test from "node:test";
import {
	findAstPolicyViolations,
	findLeakedFeatureBarrelExports,
	findRawColorPrimitives,
	isCanonicalTokenFile,
	runFrontendGates,
} from "./frontend_gates.mjs";

test("detects raw color primitives outside comments", () => {
	const hits = findRawColorPrimitives(
		"/* #fff */\n// #abc123\nconst url = 'https://example.com/#112233';\nconst a = '#2563eb';\nconst b = 'oklch(0.5 0.1 20)';",
		"src/pages/demo.tsx",
	);
	assert.deepEqual(
		hits.map((h) => [h.line, h.syntax]),
		[
			[3, "hex"],
			[4, "hex"],
			[5, "oklch"],
		],
	);
	assert.equal(isCanonicalTokenFile("src/styles/design-tokens/tokens-base.css"), true);
	assert.equal(isCanonicalTokenFile("src/styles/globals.css"), false);
});

test("flags leaked wire DTO and wildcard exports on feature barrels", () => {
	const leaked = findLeakedFeatureBarrelExports(
		'export * from "./api";\nexport type { FooResponse } from "./types";\nexport { SafeCard } from "./card";',
		".ts",
	);
	assert.deepEqual(leaked, ["* from ./api", "FooResponse"]);
});

test("flags inline useQuery and double casts outside allowed zones", () => {
	const pageViolations = findAstPolicyViolations(
		"const q = useQuery({ queryKey: ['x'], queryFn: fn });\nconst y = x as unknown as string;\n",
		"src/pages/demo.tsx",
		".tsx",
	);
	assert.equal(pageViolations.some((v) => v.includes("inline useQuery")), true);
	assert.equal(pageViolations.some((v) => v.includes("double unsafe cast")), true);

	assert.deepEqual(
		findAstPolicyViolations(
			"export const opts = () => queryOptions({ queryKey: ['x'], queryFn: fn });\n",
			"src/features/desk/queries.ts",
			".ts",
		),
		[],
	);
	assert.deepEqual(
		findAstPolicyViolations("const y = x as unknown as string;\n", "src/api/client.ts", ".ts"),
		[],
	);
});

test("runFrontendGates catches violations and passes clean tree", async () => {
	const tmp = await mkdtemp(path.join(os.tmpdir(), "goalx-fg-"));
	try {
		await mkdir(path.join(tmp, "src/pages"), { recursive: true });
		await mkdir(path.join(tmp, "src/styles/design-tokens"), { recursive: true });
		await writeFile(
			path.join(tmp, "src/styles/design-tokens/tokens-base.css"),
			":root { --p: oklch(1 0 0); }\n",
		);
		await writeFile(path.join(tmp, "src/pages/clean.tsx"), "export const Clean = () => null;\n");
		assert.deepEqual(await runFrontendGates(tmp), []);

		await writeFile(
			path.join(tmp, "src/pages/bad.tsx"),
			"const base = import.meta.env.VITE_API_BASE_URL;\nexport const c = '#ff0000';\n",
		);
		const errors = await runFrontendGates(tmp);
		assert.equal(errors.some((e) => e.includes("VITE_API_BASE_URL")), true);
		assert.equal(errors.some((e) => e.includes("raw hex color")), true);
	} finally {
		await rm(tmp, { recursive: true, force: true });
	}
});
