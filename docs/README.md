# GoalX 文档索引

> **机器与架构权威来源**：[`tach.toml`](../tach.toml) · [`contracts/openapi/v1.json`](../contracts/openapi/v1.json) · [`AGENTS.md`](../AGENTS.md) · [`CONTEXT.md`](../CONTEXT.md) · [`.knowledge-policy.toml`](../.knowledge-policy.toml)
> **历史回溯基线**：按 `D-8.2` 知识生命周期治理，已结项历史旧票、研究二进制缓存（`.parquet` / `.jsonl.gz` / `.xlsx` / `.log` / `.pid` / `.pyc`）及 `docs/user-guide/*.{png,jpg}` 已移出当前工作树；完整历史可通过 `git show 3f320e7b:<path>` 查阅。

## 权威目录与入口

| 路径 | 职责 |
| --- | --- |
| [`../README.md`](../README.md) | 项目定位、技术栈、快速启动与日常命令总览 |
| [`../CONTEXT.md`](../CONTEXT.md) | 单上下文领域术语表与业务口径定义 |
| [`../AGENTS.md`](../AGENTS.md) | 跨宿主 Agent 协作约定、提交规范与常见陷阱 |
| [`../apps/web/PRODUCT.md`](../apps/web/PRODUCT.md) | Workstation v3 产品定位、边界与路由矩阵 |
| [`../apps/web/DESIGN.md`](../apps/web/DESIGN.md) | Workstation v3 OKLCH 视觉令牌与交互设计系统 |
| [`ARCHITECTURE.md`](ARCHITECTURE.md) | 系统架构总览、领域包职责与运行形态 |
| [`RUNBOOK.md`](RUNBOOK.md) | 单进程调度（Granian + APScheduler 3.11）、备份恢复与故障排查 |
| [`USER-GUIDE.md`](USER-GUIDE.md) | 使用者操作手册（全链路径、入口边界、失败恢复、指标判读） |
| [`data-flow.md`](data-flow.md) | 数据流与分层口径说明 |
| [`db-and-domains.md`](db-and-domains.md) | 数据库表结构生成文档（`task schema-doc-export`）与领域归属 |
| [`github-main-protection.md`](github-main-protection.md) | `Chevy7/goalx` 主干保护与 Ruleset 双门禁配置说明 |
| [`adr/`](adr/) | 不可逆架构决策记录（ADR 0001–0014） |
| [`agents/`](agents/) | Issue tracker、Triage 标签与领域文档布局规则 |
| [`../.agents/skills/registry.toml`](../.agents/skills/registry.toml) | 三项项目域技能：`goalx-pit-salestop`、`goalx-contract-pipeline`、`goalx-corpus-identity` |

## 保留的机读与代码引用历史文档

以下 `docs/plans/` 路径仍被后端测试或 CLI 直接引用，保留在工作树中：

- `docs/plans/lessons/`（周度 Agent 教训库）
- `docs/plans/edge-ledger.md`、`docs/plans/edge-ledger-digest.md`、`docs/plans/edge-ledger-verdicts.json`
- `docs/plans/prereg-template.md`、`docs/plans/execution-order-schema.md`、`docs/plans/trusted-paper-handoff.md`
- `docs/plans/strategy-data-atlas-20261121/`（不含二进制导出件）
- `docs/plans/feature-mining-20261115/`、`docs/plans/method-audit-20261114/`、`docs/plans/autoresearch-20261107/`（单测覆盖的研究脚本与报告）

## 验证命令

```bash
task harness-validate   # 校验 .knowledge-policy.toml、skills、链接与 #anchor、harness LOC 上限
task harness-test       # 运行 tooling/agent_harness 单元测试
task check-changed      # 按变更路径单调组合义务并选测
task verify-push        # 推送前 fail-closed 验证
```
