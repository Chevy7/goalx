# goalx

个人大陆足彩分析与记录系统：外部数据采集 → 概率建模 → 价值与资格判定 → 纸面投注与结算复盘。
FastAPI 后端 + React 前端 monorepo，单机本地运行、人工下单，[MIT](LICENSE) 许可。

## 功能特性

- **数据采集与五域存储**：竞彩全玩法官方快照/赛果/彩池、国际书商赔率轨迹语料（`lake/` Bronze + Zstd Parquet + raw），按 RPO 分级隔离 `workstation.sqlite` / `reference.sqlite` / `catalog.sqlite`（`D-6`）；
- **双线预测**：ML 线（Dixon-Coles + 10×10 比分矩阵）与辅助情报线，真金资格只读 ML 轨；
- **判定与诊断**：证据新鲜度、多书共识（Shin 去水）、保守 `EV` 诊断、资格判定（可投/拒绝/拒绝原因可见）；
- **投注闭环**：建议 → 锁定 → 结算 → 复盘，全程纸面优先；真金票据赛前建建议、赛后人工回录，**无自动下单**；
- **测量工具**：前瞻验证（skill）、CLV 收盘对账、价格时间线与价格存活等预注册实验。

## 技术栈

| 层 | 选型 |
| --- | --- |
| Backend | Python 3.13, FastAPI, Pydantic v2, Granian (`--workers 1`) + 内嵌 APScheduler 3.11, Polars, loguru |
| Frontend | React 19, TanStack Router/Query, Tailwind CSS 4, Vite 8, TypeScript 7 (`tsgo`), pure OKLCH tokens |
| Package managers | uv（Python，单一根 `pyproject.toml`）+ Node 24 / pnpm 10（`onlyBuiltDependencies: []`） |
| Quality | ruff、`tach 0.35.3`、Astral `ty`、Biome 2、`tsgo`、`dependency-cruiser`、pytest 9 / vitest 4、Playwright + axe |
| Contract | `contracts/openapi/v1.json` 单一事实源：Redocly strict lint、`openapi-typescript`（TS 6 兼容桥）、后端一致性测试 |
| CI/Harness | `tooling/agent_harness`（≤5,000 LOC）、双并行门禁（`CI gate` + `Deep CI gate`：CodeQL、gitleaks、OSV、Playwright） |
| Task runner | go-task（`Taskfile.yml`） |

## 快速开始

```bash
brew install uv go-task        # Node 24 见 .node-version，pnpm 10 由 packageManager 锁定
task bootstrap                 # uv sync + pnpm install --frozen-lockfile + Playwright chromium + pre-commit hooks
task server                    # 单进程 API + 内嵌 APScheduler 3.11 @ http://127.0.0.1:8000
task dev                       # Web @ http://127.0.0.1:5173（同源 /api 代理到后端）
```

运维与备份恢复详见 [RUNBOOK](docs/RUNBOOK.md)；拉新代码后按需执行 `task db-migrate`。

## 开发与测试

| 命令 | 作用 |
| --- | --- |
| `task check` | 本地全量门禁（harness + 后端 + 前端 + 契约 + 构建 + E2E） |
| `task harness-validate` / `task harness-test` | 校验 `.knowledge-policy.toml`、技能、链接锚点与 harness 单测 |
| `task check-changed` / `task verify-push` | 增量影响面选测 / 推送前 fail-closed 验证 |
| `task fmt` / `task lint` | ruff 格式化 / ruff + `tach check` |
| `task test` / `task test-fast` | 后端测试（含 90% 覆盖率门禁 / 快速子集） |
| `task type` | Astral `ty` 严格类型检查（源码 + 测试） |
| `task web-lint` / `task web-type` / `task web-arch` / `task web-coverage` / `task web-build` / `task web-e2e` | 前端全套检查 |
| `task contract-export` / `task contract-codegen` / `task check-contract` | OpenAPI 契约导出 / 类型再生成 / 零漂移校验 |

修改 API 后执行 `task check-contract`，把 `contracts/` 与 `apps/web/src/api/generated/` 的 diff 一并提交。全部 CLI 命令以 `uv run --no-sync python -m goalx_backend.cli --help` 为准。

## 项目结构

```text
apps/backend/    # goalx_backend：领域包 data / modelling / evaluation / betting + api/cli/schedules
apps/web/        # @goalx/web：React 19 + FSD + OKLCH + lazy routes 工作台
contracts/       # openapi/v1.json——API 契约单一事实源
tooling/         # agent_harness / contracts compat loader / frontend_gates
.agents/skills/  # 领域技能（goalx-pit-salestop / goalx-contract-pipeline / goalx-corpus-identity）
docs/            # 活跃文档（见 docs/README.md）；已结项二进制与旧票据可经 git 历史查阅
.github/         # 双并行门禁（CI gate + Deep CI gate）、base=main 守卫与安全扫描
Taskfile.yml     # go-task 统一入口
```

## 文档导览

完整权威索引见 **[docs/README.md](docs/README.md)**：

1. [CONTEXT.md](CONTEXT.md) — 领域术语表；
2. [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) — 架构总览；
3. [docs/RUNBOOK.md](docs/RUNBOOK.md) — 运维、调度与灾备恢复手册；
4. [docs/USER-GUIDE.md](docs/USER-GUIDE.md) — 产品使用手册；
5. [apps/web/PRODUCT.md](apps/web/PRODUCT.md) 与 [apps/web/DESIGN.md](apps/web/DESIGN.md) — Web 产品与设计系统规范；
6. [docs/adr/](docs/adr/) — 架构决策记录（ADR 0001–0014）；
7. [AGENTS.md](AGENTS.md) — 仓内工作约定。

## 许可证

[MIT](LICENSE)
