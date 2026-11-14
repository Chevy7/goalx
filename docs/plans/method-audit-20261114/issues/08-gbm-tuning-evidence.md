# 08 GBM 调参证据补强票（E-19 证据链）

Type: task
Status: resolved
Blocked by: 11

## Question

审计票 03 判定 G-1（GBM 六超参全固定、无 early stopping、无搜索）为训练面唯一实质低于常规项，对 E-19 α 存活证据构成边际减弱。本票一次性补强：walk-forward 内验证集 early stopping+小网格（lr/num_leaves/min_data_in_leaf）重跑 G3 α 存活判据，**判决词预注册先行冻结**：

- 「调参后 α 存活仍不活」⇒ E-19 关门升级为「调参后仍不活」更强判决；
- 「α≥0.05 存活过门」⇒ 不自动重开家族 C，按三窗纪律另开验证票走 L-30③ 读数。

预期结果=关门更硬（文献方向：赔率特征是转折点非超参；DC 17.1%/GBM 21.2% 两线对照），但把「边际减弱」变成「已补强」。

## 不变量与人裁决项

不变量：
- 搜索空间+预算预注册冻结后才跑（prereg 先行，判决词两种都写死）；
- α 网格/存活判据/tie-break 逐字沿用 G3（`docs/plans/model-v2/issues/03-g3-gbm-verdict.md`）；DC 对照臂同车；
- walk-forward cutoff/embargo/预注册框架零改动；调参只在开发窗内选（Kapoor L3）；
- L-19 版本纪律：不同超参=不同工件身份（依赖票 11 的 GBM 内容寻址指纹先行）；
- 结果无论方向进 E-50 复盘注记+试验账。

人裁决项：网格大小与算力预算；判决词冻结审。
