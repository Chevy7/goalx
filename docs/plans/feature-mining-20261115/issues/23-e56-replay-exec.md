# 23 E-56 赔率序列特征族·历史回放执行（冻结协议首跑）

Type: task
Status: closed

## Question
按冻结 prereg（research/20-odds-sequence-prereg-draft.md §1-§8）执行：读侧建面（事件流+06 桥重建）→fail-loud 复现门（桥账金值）→覆盖账+σ_d/ttg σ 情景带补齐→H-S1/S2/S3 单次历史回放（m_full=7，tier1/2/4 主判）→总账 E-56 append。与票 18 互不等待。

## Answer（2026-11-15 执行完毕）
- fail-loud 门①②③全过（桥 15 金值逐位复现 91.71%/0.3248/2,705；票 05 面 8,470,926/64/0.9874；Σπ≡1 与 0.125 网格 TV 零违例）。
- m_full=7 逐格：**H-S3 池化存活**（n=51,250 Δ=+0.000627 p=0.00074 BH adj=0.0052；信号全部来自 hhad 腿 Δ=+0.002946 p=1.9e-07）；其余六格不存活（1x2/OU 恶化方向如实报告）。
- 判决=方向 A「赔率序列形态含市场收盘未承载的预测信息，为可复现特征候选」；毕业去向=特征面建模集成票；不触发下注面。tier3 臂零分歧；τ* 全格 0.05。
- Shin 臂（§1 去水协议补齐，只报不判、τ 冻结复用）：五赔率向量格全阴同构（`reports/23-e56-replay-shin-arm.json`）。
- 报告 `reports/23-e56-replay.md`；读数 `reports/23-e56-replay-readings.json`；总账 E-56 已 append dated 结果块。
- correctness 批修 F1-F6 落账（同日）：聚类稳健 adj≤0.0113 存活不动/era 表述更正/机制归因限定（三臂静态对照入毕业票 intake 第一门，候选读作载体待判）/tau_key 审计缺口注记——判决数字零改动。
