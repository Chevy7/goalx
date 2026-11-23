import { defineConfig, devices } from "@playwright/test";

// 端口可用 E2E_WEB_PORT 覆盖：默认 5173 与历史行为一致。本机 dev server
// 常驻 5173 时（主工作区或 worktree 跑门禁的场景）换端口跑。
// 不复用现成服务（与 loop/corpus 两套配置对齐）：reuseExistingServer 只看
// 端口有没有监听、不校验是谁——2026-11-23 实录 ditto 的 vite preview 占着
// 5173，默认套件 33 条全跑在 Ditto 页面上。端口被占时 Playwright 直接报错。
const webPort = Number(process.env["E2E_WEB_PORT"] ?? 5173);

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
		command: `bun run dev --host 127.0.0.1 --port ${webPort}`,
		url: `http://127.0.0.1:${webPort}`,
		reuseExistingServer: false,
		timeout: 120_000,
	},
});
