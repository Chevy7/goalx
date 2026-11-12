Status: resolved
Type: task
Blocked by: —

## 批一 c：质量门非劣 Δ 预注册文档模板（文档先行）

预注册模板新增非劣与晋升两节（quality_gate.py 代码随批二带上）：

1. 非劣判定：给定可接受差距 Δ（=当前基线损失的相对百分比，数值随各次
   预注册填入），要求 UpperCI(D) < Δ（D=新模型损失−基线损失）；「未检出
   更差」只作退化报警表述。
2. 晋升检查单（与质量门分离）：被选样本概率校准 / 真实报价下经济效果 /
   收益集中度 / 延迟改价单关资格串关条件；串关 EV 面含 2串1 判据单列
   （例：+3% 腿 × −10% 腿 = 1.03×0.90−1 = −7.3%）。
3. 模板落 docs/plans/（预注册模板文件），并在质量门现有 docstring/晨检
   文案标注「非劣≠未检出更差」一行口径。

## 不变量与人裁决项

- 本票不动 quality_gate.py 逻辑（05 号裁决=文档先行）。
- Δ 数值不写死在模板里，逐次预注册填。

## Answer

已实现并合入集成分支 `edge-research-20261112`（commit `f57b3e3`，2026-11-12）：

- 新建 `docs/plans/prereg-template.md`：§1 冻结面骨架（填空表格式，对齐 quality_gate_specs 冻结面）+ §2 非劣判定节（Δ=基线损失相对百分比留空逐次填，UpperCI(D)<Δ，D=新−基线损失；「未检出更差」只作退化报警表述红线；含 Δ 相对→绝对换算说明）+ §3 优势晋升检查单节（四项+串关 2串1 判据单列，多腿按整票 EV=∏(1+EV腿)−1 判）。
- `quality_gate.py` 模块 docstring 不变量追加「非劣≠未检出更差」一行（指向模板，注明代码对齐随批二）；`morning_check.py` check_quality_gate（项 26）docstring 同口径一行。零行为变化：test_quality_gate 26 passed + test_morning_check 31 passed，lint/type 全绿。
- 未动 quality_gate.py 判定逻辑（05 裁决=文档先行）；Δ 数值未写死。
