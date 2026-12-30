import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig, loadEnv } from "vite";

export default defineConfig(({ mode }) => {
	const env = loadEnv(mode, process.cwd(), "");
	const apiTarget = env["VITE_DEV_API_TARGET"] ?? process.env["VITE_DEV_API_TARGET"] ?? "http://127.0.0.1:8000";

	return {
		plugins: [react(), tailwindcss()],
		resolve: {
			alias: {
				"@": path.resolve(import.meta.dirname, "./src"),
			},
		},
		build: {
			manifest: true,
			rolldownOptions: {
				output: {
					codeSplitting: {
						groups: [
							{ name: "echarts-zrender", test: /node_modules\/zrender\//, priority: 30 },
							{
								name: "echarts-core",
								test: /node_modules\/echarts\/lib\/(?:core|util|model|view|data)\//,
								priority: 22,
							},
							{
								name: "echarts-components",
								test: /node_modules\/echarts\/lib\/(?:coord|component|chart|renderer)\//,
								priority: 20,
							},
							{ name: "echarts-misc", test: /node_modules\/echarts\//, priority: 10 },
							{ name: "react-vendor", test: /node_modules\/(?:react|react-dom|scheduler)\//, priority: 25 },
						],
					},
				},
			},
		},
		server: {
			proxy: {
				"/api": {
					target: apiTarget,
					changeOrigin: true,
				},
			},
		},
		preview: {
			proxy: {
				"/api": {
					target: apiTarget,
					changeOrigin: true,
				},
			},
		},
	};
});
