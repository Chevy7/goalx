# 05 教练轴运行票（E-44 判读执行）

Type: task
Status: claimed

## Question

prereg-coach.md 已冻结（2026-11-13，三裁量采纳，40cc288）——本票逐字执行，
按 §10 接口清单：

1. **教练面消费**：build_coach_face.py 装配面（CoachRow.z 五特征+覆盖账）→
   拟合面（FitFace 同型：q=配对锚 devig_simple、z=五特征、y=1X2）；读数
   样本=锚∧双侧覆盖∧embargo 幸存。
2. **两段式 holdout**：run_route_a.py 模式（validation 产物先行落盘、
   confirmation 读 gate 才消费；窗口 guard 越窗抛错）。
3. **embargo 切分**：窗界两侧 14 日中点式（E-40 同款）；切分后逐窗机械
   复核联合供给 ≥200（§4.3），剔除留痕——E1 留出窗 201 贴线如实入账。
4. **读数产出**：配对 log-loss 差（单侧 t+DM(1)+RPS 共报）×{①,②,③}×{E0,E1}；
   BH m₁=6/m₂ 同分母；MDE₈₀ 随报；次读数固定选择规则净收益（op−1）；
   Shin 臂复读；append-only 报告 `reports/05-coach-run.md`。
5. **不实现**（prereg 冻结）：③' srct 战绩臂读数（注册不判读）、④ 式门控步、
   SC0/英伦合并面。

判读=E-40 同款（τ 网格开发窗 CV、验证窗 BH、停止条件 §6.3、确认窗不消费
机械结果化）；只读快照纪律；产出含总账 E-44 读数 append 文案草案（落票不
直接改总账/git）。
