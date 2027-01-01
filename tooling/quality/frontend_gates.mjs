#!/usr/bin/env node

import { readdir, readFile } from "node:fs/promises";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const RAW_COLOR_PATTERNS = [
	["hex", /#[0-9a-fA-F]{3,8}\b/gu],
	["rgb", /\brgba?\s*\(/giu],
	["hsl", /\bhsla?\s*\(/giu],
	["oklab", /\boklab\s*\(/giu],
	["oklch", /\boklch\s*\(/giu],
];

const COMMENT_OR_STRING = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\/\/[^\n]*|\/\*[\s\S]*?\*\//gu;

export function findRawColorPrimitives(source, filePath) {
	// Mask comments (both /* ... */ and // ...) with spaces to preserve line numbers
	// while keeping string literals (including URLs like https://) untouched.
	const searchable = source.replace(COMMENT_OR_STRING, (token) =>
		token.startsWith("/") ? token.replace(/[^\n]/gu, " ") : token,
	);
	const findings = [];
	for (const [syntax, pattern] of RAW_COLOR_PATTERNS) {
		pattern.lastIndex = 0;
		for (const m of searchable.matchAll(pattern)) {
			const index = m.index ?? 0;
			findings.push({
				filePath,
				index,
				line: searchable.slice(0, index).split("\n").length,
				syntax,
				value: m[0],
			});
		}
	}
	return findings.sort((a, b) => a.index - b.index);
}

export function isCanonicalTokenFile(relativeWebPath) {
	const normalized = relativeWebPath.replaceAll("\\", "/");
	return normalized.startsWith("src/styles/design-tokens/") && normalized.endsWith(".css");
}

const REPO_ROOT = path.resolve(import.meta.dirname, "../..");
const WEB_ROOT = path.join(REPO_ROOT, "apps/web");
const SRC_EXTS = new Set([".css", ".js", ".jsx", ".ts", ".tsx"]);
const TS_EXTS = new Set([".ts", ".tsx"]);
const { parseSync: parseSwcSync } = createRequire(path.join(WEB_ROOT, "package.json"))("@swc/core");
const TEST_MOD = /\.(?:test|spec)\.(?:js|jsx|ts|tsx)$/u;
const SUPPRESSION = /@ts-ignore|@ts-expect-error/u;
const VITE_BASE = /\bVITE_API_BASE_URL\b/u;
const NET_NAMES = new Set(["fetch", "EventSource", "XMLHttpRequest", "WebSocket"]);
const SEND_BEACON = /\bnavigator\??\.sendBeacon\b/u;
const CODE_TOK = /"(?:[^"\\\n]|\\.)*"|'(?:[^'\\\n]|\\.)*'|`(?:[^`\\]|\\.)*`|\/\/[^\n]*|\/\*[\s\S]*?\*\//gu;
const NET_ZONE = /^src\/(?:api|mocks|test)\//u;
const COLOR_ZONE = /^src\/lib\/oklch\.ts$/u;
const QUAL_NET = /\b(?:window|globalThis|self)\??\.(?:fetch|EventSource|XMLHttpRequest|WebSocket)\b/u;
const COMP_NET = /\b(?:window|globalThis|self|navigator)\??\.?\[\s*([^\]]*)\]/gu;
const FEATURE_BARREL_PATH = /^src\/features\/[^/]+\/index\.tsx?$/u;
const FEATURE_QUERIES_PATH = /^src\/features\/[^/]+\/queries\.tsx?$/u;
const API_DIR_PATH = /^src\/api\//u;
const QUERY_HOOK_NAMES = new Set(["useQuery", "useSuspenseQuery", "useInfiniteQuery"]);
// Heuristic suffix check for raw OpenAPI wire DTOs alongside wildcard re-exports;
// full provenance checks are handled by dependency-cruiser's generated-schema rule.
const LEAKED_WIRE_DTO_EXPORT = /(?:Request|Response)$/u;

function collectBindingNames(pattern, out) {
	if (!pattern || typeof pattern !== "object") return;
	if (pattern.type === "Identifier" && typeof pattern.value === "string") {
		out.push(pattern.value);
	} else if (pattern.type === "ObjectPattern") {
		for (const prop of pattern.properties ?? []) {
			if (prop.type === "KeyValuePatternProperty") collectBindingNames(prop.value, out);
			else if (prop.type === "AssignmentPatternProperty") collectBindingNames(prop.key, out);
			else if (prop.type === "RestElement") collectBindingNames(prop.argument, out);
		}
	} else if (pattern.type === "ArrayPattern") {
		for (const elem of pattern.elements ?? []) collectBindingNames(elem, out);
	} else if (pattern.type === "AssignmentPattern") {
		collectBindingNames(pattern.left, out);
	} else if (pattern.type === "RestElement") {
		collectBindingNames(pattern.argument, out);
	}
}

export function findLeakedFeatureBarrelExports(source, ext = ".ts") {
	if (!TS_EXTS.has(ext)) return [];
	const ast = parseSwcSync(source, { syntax: "typescript", tsx: ext === ".tsx" });
	const leaked = [];
	for (const stmt of ast.body ?? []) {
		if (stmt.type === "ExportAllDeclaration") {
			leaked.push(`* from ${stmt.source?.value ?? "unknown"}`);
		} else if (stmt.type === "ExportNamedDeclaration") {
			for (const spec of stmt.specifiers ?? []) {
				if (spec.type === "ExportNamespaceSpecifier") {
					leaked.push(`* as ${spec.name?.value ?? "unknown"} from ${stmt.source?.value ?? "unknown"}`);
					continue;
				}
				const name = spec.exported?.value ?? spec.orig?.value;
				if (typeof name === "string" && LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
			}
		} else if (stmt.type === "ExportDeclaration") {
			const decl = stmt.declaration;
			if (decl?.type === "VariableDeclaration") {
				const names = [];
				for (const item of decl.declarations ?? []) collectBindingNames(item.id, names);
				for (const name of names) {
					if (LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
				}
			} else {
				const name = decl?.identifier?.value ?? decl?.id?.value;
				if (typeof name === "string" && LEAKED_WIRE_DTO_EXPORT.test(name)) leaked.push(name);
			}
		}
	}
	return leaked;
}

export function findAstPolicyViolations(source, rel, ext = ".ts") {
	if (!TS_EXTS.has(ext)) return [];
	const ast = parseSwcSync(source, { syntax: "typescript", tsx: ext === ".tsx" });
	const violations = [];
	const allowInlineQuery = FEATURE_QUERIES_PATH.test(rel);
	const allowDoubleCast = API_DIR_PATH.test(rel);
	const stack = [ast];
	while (stack.length > 0) {
		const node = stack.pop();
		if (!node || typeof node !== "object") continue;
		if (Array.isArray(node)) {
			stack.push(...node);
			continue;
		}
		if (node.type === "TsImportType") {
			violations.push(`${rel}: inline import() type queries are forbidden; use top-level import type`);
		}
		if (
			!allowInlineQuery &&
			node.type === "CallExpression" &&
			node.callee?.type === "Identifier" &&
			QUERY_HOOK_NAMES.has(node.callee.value) &&
			node.arguments?.[0]?.expression?.type === "ObjectExpression"
		) {
			violations.push(
				`${rel}: inline ${node.callee.value}({...}) is forbidden outside src/features/*/queries.ts; use queryOptions()`,
			);
		}
		if (
			!allowDoubleCast &&
			node.type === "TsAsExpression" &&
			node.expression?.type === "TsAsExpression" &&
			node.expression.typeAnnotation?.type === "TsKeywordType" &&
			(node.expression.typeAnnotation.kind === "unknown" || node.expression.typeAnnotation.kind === "any")
		) {
			violations.push(`${rel}: double unsafe cast (as unknown/any as T) is forbidden outside src/api/`);
		}
		for (const value of Object.values(node)) {
			if (value && typeof value === "object") stack.push(value);
		}
	}
	return violations;
}

function reportsQualifiedNetworkAccess(code) {
	if (QUAL_NET.test(code)) return true;
	for (const match of code.matchAll(COMP_NET)) {
		const frag = match[1] ?? "";
		if (!/["'`]/u.test(frag)) continue;
		const folded = frag.replace(/["'`\s+]/gu, "");
		if (folded === "sendBeacon" || NET_NAMES.has(folded)) return true;
	}
	return false;
}

async function sourceFiles(dir) {
	const files = [];
	for (const entry of await readdir(dir, { withFileTypes: true })) {
		const abs = path.join(dir, entry.name);
		if (entry.isDirectory()) files.push(...(await sourceFiles(abs)));
		else if (entry.isFile() && SRC_EXTS.has(path.extname(entry.name))) files.push(abs);
	}
	return files;
}

/** AST/regex policies that dependency-cruiser and Biome cannot express. */
export async function runFrontendGates(webRoot = WEB_ROOT) {
	const errors = [];
	for (const file of await sourceFiles(path.join(webRoot, "src"))) {
		const text = await readFile(file, "utf8");
		const loc = path.relative(webRoot, file);
		const rel = loc.split(path.sep).join("/");
		if (VITE_BASE.test(text)) errors.push(`${loc}: production API routing must stay same-origin (no VITE_API_BASE_URL)`);
		const inNet = NET_ZONE.test(rel) || TEST_MOD.test(file);
		const codeOnly = text.replace(CODE_TOK, (t) => (t.startsWith("/") ? "" : t));
		if (SEND_BEACON.test(codeOnly) && !inNet) {
			errors.push(`${loc}: sendBeacon access is restricted to src/api and test scaffolding`);
		}
		if (reportsQualifiedNetworkAccess(codeOnly) && !inNet) {
			errors.push(`${loc}: qualified network global access is restricted to src/api and test scaffolding`);
		}
		if (TEST_MOD.test(file)) continue;
		if (SUPPRESSION.test(text)) errors.push(`${loc}: TypeScript suppression is forbidden`);
		try {
			errors.push(...findAstPolicyViolations(text, rel, path.extname(file)));
			if (FEATURE_BARREL_PATH.test(rel)) {
				for (const name of findLeakedFeatureBarrelExports(text, path.extname(file))) {
					errors.push(`${loc}: feature public barrel must not re-export wire DTO type '${name}'`);
				}
			}
		} catch (err) {
			errors.push(`${loc}: failed to parse TypeScript AST: ${err instanceof Error ? err.message : String(err)}`);
		}
		if (isCanonicalTokenFile(rel) || COLOR_ZONE.test(rel)) continue;
		for (const finding of findRawColorPrimitives(text, rel)) {
			errors.push(`${loc}:${finding.line}: raw ${finding.syntax} color must live in src/styles/design-tokens`);
		}
	}
	return errors;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const errors = await runFrontendGates();
	if (errors.length > 0) {
		process.stderr.write(`${errors.join("\n")}\n`);
		process.exit(1);
	}
	process.stdout.write("Frontend gates passed.\n");
}
