#!/usr/bin/env node

import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";

const WEB_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const MANIFEST_PATH = path.join(WEB_ROOT, "src/config/route-manifest.json");
const ROUTER_PATH = path.join(WEB_ROOT, "src/router.tsx");
const { parseSync } = createRequire(path.join(WEB_ROOT, "package.json"))("@swc/core");

function propKeyName(prop) {
	if (prop.type !== "KeyValueProperty") return undefined;
	if (prop.key?.type === "Identifier") return prop.key.value;
	if (prop.key?.type === "StringLiteral") return prop.key.value;
	return undefined;
}

function findRedirectTarget(node) {
	if (!node || typeof node !== "object") return undefined;
	if (node.type === "CallExpression" && node.callee?.type === "Identifier" && node.callee.value === "redirect") {
		const arg = node.arguments?.[0]?.expression;
		if (arg?.type === "ObjectExpression") {
			for (const prop of arg.properties ?? []) {
				if (propKeyName(prop) === "to" && prop.value?.type === "StringLiteral") {
					return prop.value.value;
				}
			}
		}
	}
	for (const value of Object.values(node)) {
		if (Array.isArray(value)) {
			for (const item of value) {
				const found = findRedirectTarget(item);
				if (found !== undefined) return found;
			}
		} else if (value && typeof value === "object") {
			const found = findRedirectTarget(value);
			if (found !== undefined) return found;
		}
	}
	return undefined;
}

function collectCreateRouteCalls(ast) {
	const calls = [];
	const stack = [ast];
	while (stack.length > 0) {
		const node = stack.pop();
		if (!node || typeof node !== "object") continue;
		if (Array.isArray(node)) {
			for (const item of node) stack.push(item);
			continue;
		}
		if (node.type === "CallExpression" && node.callee?.type === "Identifier" && node.callee.value === "createRoute") {
			calls.push(node);
		}
		for (const value of Object.values(node)) {
			if (value && typeof value === "object") stack.push(value);
		}
	}
	return calls;
}

export function auditRouteManifest(manifest, routerSource) {
	const errors = [];
	if (!Array.isArray(manifest.routes) || manifest.routes.length === 0) {
		return ["route-manifest.json must declare a non-empty routes array"];
	}
	const manifestById = new Map();
	for (const entry of manifest.routes) {
		if (manifestById.has(entry.id)) {
			errors.push(`route-manifest.json contains duplicate route id: ${entry.id}`);
		}
		manifestById.set(entry.id, entry);
	}

	const ast = parseSync(routerSource, { syntax: "typescript", tsx: true });

	// 1. Disallow static page imports in router.tsx so route chunks stay lazy.
	for (const stmt of ast.body ?? []) {
		if (stmt.type === "ImportDeclaration" && typeof stmt.source?.value === "string") {
			if (stmt.source.value.startsWith("./pages/")) {
				errors.push(`src/router.tsx: static import from ${stmt.source.value} is forbidden; use lazy()`);
			}
		}
	}

	// 2. Inspect every createRoute({...}) AST node for path, validateSearch, and redirect parity.
	const routerByPath = new Map();
	for (const call of collectCreateRouteCalls(ast)) {
		const arg = call.arguments?.[0]?.expression;
		if (arg?.type !== "ObjectExpression") {
			errors.push("src/router.tsx: createRoute argument must be an object literal");
			continue;
		}
		let routePath;
		let hasValidateSearch = false;
		let redirectTo;
		for (const prop of arg.properties ?? []) {
			const key = propKeyName(prop);
			if (key === "path" && prop.value?.type === "StringLiteral") routePath = prop.value.value;
			if (key === "validateSearch") hasValidateSearch = true;
			if (key === "beforeLoad") redirectTo = findRedirectTarget(prop.value);
		}
		if (!routePath) {
			errors.push("src/router.tsx: createRoute block missing literal path");
			continue;
		}
		if (!hasValidateSearch) {
			errors.push(`src/router.tsx: route '${routePath}' is missing validateSearch`);
		}
		if (routerByPath.has(routePath)) {
			errors.push(`src/router.tsx: duplicate route path '${routePath}'`);
		}
		routerByPath.set(routePath, { redirectTo });
	}

	for (const [id, entry] of manifestById) {
		const route = routerByPath.get(id);
		if (!route) {
			errors.push(`route-manifest.json entry missing in router.tsx: ${id}`);
			continue;
		}
		const expectedRedirect = entry.kind === "redirect" ? entry.redirectTo : undefined;
		if (expectedRedirect !== route.redirectTo) {
			errors.push(
				`route '${id}' redirect mismatch: manifest=${String(expectedRedirect)} router=${String(route.redirectTo)}`,
			);
		}
	}
	for (const routePath of routerByPath.keys()) {
		if (!manifestById.has(routePath)) {
			errors.push(`router.tsx route missing in route-manifest.json: ${routePath}`);
		}
	}

	return errors;
}

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
	const manifest = JSON.parse(readFileSync(MANIFEST_PATH, "utf8"));
	const routerSource = readFileSync(ROUTER_PATH, "utf8");
	const errors = auditRouteManifest(manifest, routerSource);
	if (errors.length > 0) {
		process.stderr.write(`${errors.join("\n")}\n`);
		process.exit(1);
	}
	process.stdout.write(
		`Route manifest audit passed (${manifest.routes.length} routes, 100% validateSearch, lazy-loaded).\n`,
	);
}
