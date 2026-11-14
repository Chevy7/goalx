# 11 工件身份卫生票（审计 Q6：代码卫生打包）

Type: task
Status: resolved

## Question

代码级卫生对标（票 06）两个中危+低危打包：

1. **依赖版本入工件身份**：`implementation_versions()`（dc_model.py:50-58）补 scipy/lightgbm/numpy，或 run params 附完整依赖指纹——消除「依赖升级改变拟合数值但工件身份不变」的重放解释缺口；
2. **GBM 指纹内容寻址化**：`GBMArtifact.data_fingerprint = f"lgbm-{len(samples)}"`（gbm_model.py:142）升级为样本行内容哈希——预测行可倒推训练数据身份。**先行于票 08**（调参重跑的工件溯源依赖它）；
3. 低危三件顺手同车：backtest 模块 docstring「收盘价不进模型特征」过时更新（gbm_model.py:44-46 已含收盘 fair）；walk-forward cutoff 三份同构实现加交叉注记（不强求收敛）；PIT 准入无统一谓词注记（news_pit 单一真相源仅新闻面，价格面各源纪元纪律+读侧重放）。

## 不变量与人裁决项

不变量：
- 改身份函数须保持旧工件可寻址（票 34 先例：v1 公式快照保旧工件）；复载严校验/篡改拒绝测试随车更新；
- 纯卫生零判读影响：不重跑任何已发表读数；task check 全绿+三轴 review。

人裁决项：低危三件是否裁掉只做两中危。
