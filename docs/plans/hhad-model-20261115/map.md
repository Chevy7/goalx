# hhad-model-20261115 — hhad 专用模型：业界调研与自研设计

Label: wayfinder:map

## Destination

一份研究支撑的 **hhad 专用模型设计 spec**：研究综述（学术谱系 / 业界定价
实践 / JC 机制考据 / 本地数据普查）+ 模型设计（模型族 / 特征面 / 输出接口）
+ 数据特征补充清单 + 预冻结验证协议附录——人裁冻结后转正 `docs/plans/`
（保持相对布局），实施票板（补数据执行 / 引擎接线 / 回放执行）另开，不在
本板。

## Notes

- **建图裁定（2026-11-15 两轮人裁，全按推荐）**：
  1. **面域**：JC 让球胜平负（单关+过关，整数线三向）+ 池票 hhad 腿
     （ttt14/pick9）共享同一概率面；**亚盘不入建模面，仅可作特征源**。
  2. **栈位**：并列对照臂——现有 DC-derived hhad 视图（`ScoreMatrix.hhad`）
     与 GBM 融合不动，专用模型过预冻结门后才接线消费。
  3. **判据**：资格门 = 现代窗 RPS 对 DC-derived hhad 非劣→优越；主指标 =
     **E-56 谱系**（对 JC hhad 收盘的条件定价增益）；介质 = 历史回放
     （验证介质=历史回放优先纪律）。
  4. **调研三块**：学术谱系 + 书商/机构定价实践 + JC 机制考据。
  5. **数据边界**：已接源未取面优先 → 免费新源可自主接入；付费源仅留
     需求清单单独人裁。
  6. **E-56 承接为设计输入；E-67 判决 C 维持归档不复审**（防重裁）。
  7. **模型族候选不预圈死**：研究票出推荐清单，设计票人裁圈 2-3 族。
  8. **验证窗**（05 D7 修订，原「2019-03 硬界」的理由被 R3 勘误推翻）：
     主验证面 = 2016-01 起全程，era/赛季分层报告协变量；E-56 谱系主指标
     读数窗在 07 prereg 单独钉死保可比。
  9. **六轴分层**：L1 = 现有 match_features + 线/市场特征（必含）；
     L2 = 六轴占位（接口进 spec，PIT 可回补才入模，由普查票定）。
  10. **prereg 随 spec 附录同人裁一次冻结**，不留「spec 冻结但协议未冻」
      悬窗。
- **技能**：research 票 → `research`；设计票（05/07）→ grilling +
  domain-modeling；原型票（06）→ `prototype`。
- **产物落点**：研究笔记 `.scratch/hhad-model-20261115/research/<name>.md`
  （本仓 `.scratch` 被 gitignore，跳过 wayfinder 的 research 分支惯例；成果
  文件从票内链接）。
- **并发纪律**：研究票并行期间 `map.md` 的 Decisions-so-far 指针由建图
  会话统一收口落账（防并发写冲突）；子代理只解决自己的票文件。
- **库路径**（repo 根相对）：主库 `data/goalx.db`、研究库
  `data/goalx-research.db`；研究票一律**只读**。
- **登记义务**：本板若出正 EV/定价差异读数，按 `docs/plans/edge-ledger.md`
  §6 模板登记（唯一登记处）。

## Decisions so far

<!-- 建图裁定已并入 Notes；随票解决逐条追加 -->

- [01 R1 学术文献：让球盘结果建模谱系](issues/01-r1-academic-handicap-modeling.md)：四族谱系（比分聚合/净胜球 Skellam/有序 logit-probit/盘口专用）；推导 vs 直建关键读数=Koopman & Lit 2019 信息压缩单调损失（比分面最优，纯历史模型无人赢书商），EV 正证据只出现在赔率/线进特征方向；European handicap 无专属建模文献（折叠进 1X2）；bake-off 推荐五候选（DC 基线/Skellam/线平移 cutpoint 有序模型/赔率线增强族/AH 贝叶斯网络）。
- [02 R2 业界定价实践：让球盘价格编译与线生成](issues/02-r2-industry-pricing-practice.md)：业界流水线=xG→λ→supremacy→泊松比分矩阵统一派生 1X2/亚盘/欧让/大小球→tissue 加水，线不冻结、市场制造者提前约一周开盘；欧让与亚盘同源（面间一致性由构造保证），0.1 球线移≈3.4pp 隐含概率；亚盘面无 FLB 且预测质量优于 1X2，sharp 收盘=最有效真值代理；特征推荐排序=亚盘收盘线连续化（supremacy 代理）>线+水位联合反推>欧让面仅对照。
- [03 R3 JC 机制考据：体彩让球线设定、分布与结算语义](issues/03-r3-jc-mechanism.md)：让球数由国家体彩中心开售前定且**售中永不变**（十年 71,521 场零线变实证+官方规则原文互证）；线分布 100% 整数无零线（-1 占 64.7%/+1 占 29.4%/-2 占 4.1%），hhad 100% 覆盖 JC 场、单关仅 0.7%；结算口径零违例（69,614 场核对），JC goalLine 负=主让与 `ScoreMatrix.hhad` 同号、cid8 亚盘需翻号；**线恒超调**：median(jc_line+cid8_close)=0 但 -1 线组亚盘中位 +0.75、E[margin] 系统低于 |线|→模态净胜球压进 D 格 24.8%（hhad 平局侧结构性常活）；**勘误**：jc 数据实际 2016-01 起在 ~/goalx-data corpus 树（非两 sqlite 库），「2019-03 起变价」旧口径须在 05 复核。
- [04 R4 本地数据普查：hhad 相关未取面与特征可回补性](issues/04-r4-local-data-census.md)：fdhist 让球侧=avg AH 开/收盘已在库，**未取面=Pinnacle 每商 AH 收盘列（PCAHH/PCAHA，sharp 锚）+B365/Max 系列（2019/20 后 ~27.7k 场）+BetBrain 系（AH 回溯 2005/06）**；欧让三向列 fd 不存在（不可回补）；源T AH 51.2M 行轨迹已在库，referee 列全 NULL；JC sp_history=299,427 事件/71,521 场全程连续，**kickoff 仅 0.2% 填充+jc_srct_identity 桥表 DDL 在迁移但未落地（P0）**；match_features 现 49,239 行 97 列（AH 覆盖 99%/Elo 98%），hhad 缺=JC hhad 列 0/隐含 supremacy/kelly/六轴全缺；六轴可回补=教练（TM 10,950 行）+战意（自建）可回填 2016 全程，阵型 2020-22 死窗无免费修，裁判仅 3 fd 联赛；免费新源唯一=football-data.co.uk（列/联赛/年代矩阵已取）；补充清单 13 项（P0=桥落地+JC hhad 接线+fd 每商 AH 扩列，P1=Bb 回溯/隐含 supremacy/kelly/战意/教练）。
- [05 hhad 专用模型核心设计决策](issues/05-design-decisions.md)（2026-11-15 人裁全按推荐）：**bake-off 三臂=A DC-derived 基线 + B 市场线增强臂（线条件三向 GBM，特征含亚盘收盘 supremacy+JC hhad 收盘三向）+ C Skellam 净胜球臂**（砍有序 cutpoint 与 AH 贝叶斯网络）；线=条件特征不建模生成；L1=match_features+四新特征（线/亚盘 supremacy/JC hhad 三向/线-亚盘 gap，全已在库故 06 零新数据成立），L2=教练+战意二期；E-56=特征+判读基准不设硬锚；输出=并列引擎层缺省 off（三条硬律：并列/过门接线/缺省 off）；数据清单 R4 P0/P1 原样进 spec（付费零采购）；**D7 废除 2019-03 硬界**→主验证面 2016-01 全程 era 分层，E-56 读数窗 prereg 单钉。
- [06 原型对照票 bake-off](issues/06-prototype-bakeoff.md)（2026-11-15 跑通）：面 21,051 场 walk-forward 按季 11 季；**主推排序 C Skellam（RPS 0.21337≈JC 收盘 0.21334，不用 JC 价即收回 incumbent-市场全缺口）> B 线条件 GBM（0.21931，胜 A −0.0081，trajectory era 追近市场）> A DC（0.22665）**；E-56 谱系粗向=无臂平均口径胜 JC 收盘（A −0.0467 与 E-56 +0.0466 互为镜像）→主指标钉条件增量；DC 平局格欠 3pp 复现、B 冷启动反例 2017-18→min-pool 门槛；supremacy 源换 srct 中位收盘线（99.996% vs fd 44%）。读数=research/06-bakeoff-readings.md。
- [07 spec 组装](issues/07-spec-assembly.md)（2026-11-15 人裁三项全过，板收官）：**spec.md 已冻结转正 docs/plans/hhad-model-20261115/**（研究综述/模型设计 C 主推 B fallback/资格面五条/数据清单 13 项/prereg 附录：主指标唯一=E-56 谱系条件定价增益+资格门 RPS vs A（p<0.05）+验证窗 2016-01 全程+E-56 读数窗单独钉死（τ=0.05、m=7、warm-up 28 日）+切片族 12 检验格+判读词 A/B/C+BH 校正+一读不回头）。**本板 01-07 全 resolved；实施票板（数据 P0 三件/并列臂注册/回放执行/L2 二期）另开。**

## Not yet specified

- **原型票若全族死**：目的地是否改写为负结果 spec（设计 = 不建专用模型，
  只留数据补充清单与重开条件）——按「不直接关闭」原则留门待人裁。
- **spec 转正后的实施票板切法**：等 spec 冻结后另议。

## Out of scope

- **亚盘建模面**（亚盘仅可作特征源——第 1 轮 Q2 裁定）。
- **E-67 复审/重开**（判决 C 维持，防重裁）。
- **实施执行**：数据补充回填、引擎接线、回放跑批——spec 转正后另开实施板。
- **真金/六步门通道**。
- **前向验证介质**（历史回放优先系统裁定）。
- **非 hhad 玩法建模**（had/crs/ttg 等现有面不动）。
