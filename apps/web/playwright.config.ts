import { defineConfig, devices } from "@playwright/test";

// 专用端口 5198（与 paper-loop 5199 / corpus-loop 5200 同段），可用 E2E_WEB_PORT
// 覆盖。不复用现成服务（与另两套配置对齐）：reuseExistingServer 只看端口有没有
// 监听、不校验是谁——2026-11-23 实录 ditto 的 vite preview 占着 5173，默认套件
// 33 条全跑在 Ditto 页面上。端口被占时 Playwright 直接报错。不用 Vite 默认的
// 5173：本机 dev server（task dev）或别的项目常驻该端口时，门禁照常可跑。
const webPort = Number(process.env["E2E_WEB_PORT"] ?? 5198);

export default defineConfig({
	testDir: "./e2e",
	// paper-loop/corpus-loop/guide-shots 各由专属 config 单独跑（隔离后端/DB；
	// guide-shots 是手册截图采集器——混进默认套件会用降级态页覆盖已入册 PNG）
	testIgnore: /paper-loop|corpus-loop|guide-shots/,
	timeout: 30_000,
	fullyParallel: true,
	retries: process.env["CI"] ? 1 : 0,
	reporter: process.env["CI"] ? "github" : "list",
	use: {
		baseURL: `http://127.0.0.1:${webPort}`,
		trace: "on-first-retry",
	},
	projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
	webServer: {
		// 必须先构建真实生产产物再 preview：deep-ci.yml 在全新检出下直接跑 task web-e2e，
		// 不前置 task web-build；以此拦截任何 Rolldown/Vite 摇树与分块加载回归（Ticket v4-01）。
		command: `pnpm run build && pnpm exec vite preview --host 127.0.0.1 --port ${webPort} --strictPort`,
		env: {
			VITE_DEV_API_TARGET: process.env["E2E_SMOKE_API_TARGET"] ?? "http://127.0.0.1:5197",
		},
		url: `http://127.0.0.1:${webPort}`,
		reuseExistingServer: false,
		timeout: 120_000,
	},
});
