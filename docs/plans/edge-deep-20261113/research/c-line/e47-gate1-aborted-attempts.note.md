# E-47 闸① bring-up 作废调用存档（append-only 保真，不入判读）
# 原因：max_tokens=1000 对 glm-5.3/glm-5.3-flash 推理模型不足——reasoning 先耗 token，
# content 截断/空（票 08 已知问题，生产先例 llm/scout._MAX_TOKENS=3500）。
# 修正 max_tokens=3500 后全量重跑 640 调用；本档 10 行成本照常入 spool/账。
# 前两行为更早的 glm_chat 逐调用 INSERT 被回填写锁拒绝的记录（API 已消费未入账，
# 估计 ≤¥0.04，报告脚注披露）。

# 续档：max_tokens=3500 仍截断的 3 次（completion_tokens=3500 空 content）；
# 另有 1 次诊断调用（glm-5.3 @8192，finish=stop，ctok=4246，¥0.1228——用于
# 实测 reasoning≈4k 定参，产出一枚合规票但不入判读样本）。作废与诊断成本
# 合计见报告费用脚注。
