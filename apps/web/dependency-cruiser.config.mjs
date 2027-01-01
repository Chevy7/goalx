import { readdirSync } from "node:fs";

const testModule = "\\.(?:test|spec)\\.(?:js|jsx|ts|tsx)$";
const featureBarrel = "^src/features/[^/]+/index\\.(?:ts|tsx)$";
const workflowBarrels = ["^src/workflows/index\\.(?:ts|tsx)$", "^src/workflows/[^/]+/index\\.(?:ts|tsx)$"];

// Fail-closed feature peer dependency registry: adding a new feature directory
// or cross-feature edge requires an explicit entry here.
const approvedPeerFeatureDependencies = {
	betting: [],
	desk: ["betting"],
	evidence: [],
	lab: [],
	ops: ["pool"],
	pool: [],
};

const businessFeatures = readdirSync(new URL("./src/features/", import.meta.url), { withFileTypes: true })
	.filter((entry) => entry.isDirectory())
	.map((entry) => entry.name)
	.sort();
const registeredFeatures = Object.keys(approvedPeerFeatureDependencies).sort();
const missingRegistrations = businessFeatures.filter((name) => !registeredFeatures.includes(name));
const staleRegistrations = registeredFeatures.filter((name) => !businessFeatures.includes(name));
if (missingRegistrations.length > 0 || staleRegistrations.length > 0) {
	throw new Error(
		`Feature dependency registry drift: missing=${missingRegistrations.join(",") || "none"}; stale=${staleRegistrations.join(",") || "none"}`,
	);
}

const featureIsolationRules = Object.entries(approvedPeerFeatureDependencies).map(([feature, approvedPeers]) => ({
	name: `${feature}-uses-only-approved-features`,
	comment: "Business features may consume only explicitly reviewed peer feature capabilities.",
	severity: "error",
	from: { path: `^src/features/${feature}/`, pathNot: testModule },
	to: {
		path: `^src/features/(?!${feature}/)[^/]+/`,
		pathNot: approvedPeers.length > 0 ? `^src/features/(?:${approvedPeers.join("|")})/` : "^$",
	},
}));

export default {
	forbidden: [
		{
			name: "no-circular-production-dependencies",
			comment: "Production modules must form an acyclic dependency graph.",
			severity: "error",
			from: { path: "^src/", pathNot: testModule },
			to: { circular: true },
		},
		// ── FSD unidirectional layering: lib/styles/config/api/components -> features -> workflows -> pages/router ──
		{
			name: "shared-code-does-not-depend-on-upper-layers",
			comment: "Shared foundations must not depend on features, workflows, or pages.",
			severity: "error",
			from: { path: "^src/(?:api|components|config|lib|styles)/", pathNot: testModule },
			to: { path: "^src/(?:features|workflows|pages)/" },
		},
		{
			name: "components-do-not-use-react-query",
			comment: "Shared UI components must stay pure presentational without TanStack Query.",
			severity: "error",
			from: { path: "^src/components/", pathNot: testModule },
			to: { path: "node_modules/@tanstack/react-query" },
		},
		{
			name: "lib-stays-pure-foundation",
			comment: "src/lib must stay pure domain/utility code below components and features.",
			severity: "error",
			from: { path: "^src/lib/", pathNot: testModule },
			to: { path: "^src/(?:components|features|workflows|pages)/" },
		},
		...featureIsolationRules,
		{
			name: "cross-feature-imports-use-public-api",
			comment: "A feature may consume another feature only through its index barrel.",
			severity: "error",
			from: { path: "^src/features/([^/]+)/", pathNot: testModule },
			to: { path: "^src/features/(?!$1/)[^/]+/", pathNot: featureBarrel },
		},
		{
			name: "pages-and-routes-use-feature-public-api",
			comment: "Pages and router compose features only through public index barrels.",
			severity: "error",
			from: { path: "^(?:src/pages/|src/router\\.tsx$)", pathNot: testModule },
			to: { path: "^src/features/[^/]+/", pathNot: featureBarrel },
		},
		{
			name: "workflows-use-feature-public-api",
			comment: "Workflows compose stable feature public barrels only.",
			severity: "error",
			from: { path: "^src/workflows/", pathNot: testModule },
			to: { path: "^src/features/[^/]+/", pathNot: featureBarrel },
		},
		{
			name: "pages-and-routes-use-workflow-public-api",
			comment: "Pages and router consume workflows through index barrels only.",
			severity: "error",
			from: { path: "^(?:src/pages/|src/router\\.tsx$)", pathNot: testModule },
			to: { path: "^src/workflows/", pathNot: workflowBarrels },
		},
		{
			name: "features-do-not-depend-on-composition-roots",
			comment: "Features must stay reusable below pages, router, and workflows.",
			severity: "error",
			from: { path: "^src/features/", pathNot: testModule },
			to: { path: "^(?:src/pages/|src/workflows/|src/router\\.tsx$)" },
		},
		{
			name: "transport-implementation-is-confined-to-core-api",
			comment: "openapi-fetch may only be imported inside src/api and test scaffolding.",
			severity: "error",
			from: { path: "^src/", pathNot: ["^src/api/", "^src/(?:mocks|test)/", testModule] },
			to: { path: "node_modules/openapi-fetch" },
		},
		{
			name: "generated-schema-imports-stay-in-transport-zones",
			comment: "Generated OpenAPI schema types may only be consumed inside src/api and test scaffolding.",
			severity: "error",
			from: { path: "^src/", pathNot: ["^src/api/", "^src/(?:mocks|test)/", testModule] },
			to: { path: "^src/api/generated/schema" },
		},
		{
			name: "msw-node-server-only-through-setup",
			comment: "Production modules must not import MSW node server; only setup and unit tests may.",
			severity: "error",
			from: { path: "^src/", pathNot: ["^src/test/setup\\.ts$", testModule] },
			to: { path: "^src/mocks/server\\.[cm]?[jt]sx?$" },
		},
	],
	options: {
		doNotFollow: { path: "node_modules" },
		enhancedResolveOptions: {
			exportsFields: ["exports"],
			extensions: [".js", ".jsx", ".ts", ".tsx", ".d.ts"],
			mainFields: ["module", "main", "types", "typings"],
		},
		includeOnly: "^src/",
		moduleSystems: ["es6", "cjs"],
		parser: "swc",
		tsConfig: { fileName: "tsconfig.browser.json" },
		tsPreCompilationDeps: false,
	},
};
