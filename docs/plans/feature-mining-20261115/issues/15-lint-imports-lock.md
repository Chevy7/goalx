# 15 lint-imports 入 lock（环境债）

Type: task
Status: open

## Question

lint-imports 未声明于 pyproject/uv.lock（主仓 venv 偶然装有，worktree 离线装不上——票 05 实录借主仓 venv+PYTHONPATH 跑合约）。修：纳入 dev 依赖声明+lock，importlinter 合约进正常门。验收=新 worktree `uv sync` 后 lint-imports 可跑。
