# 06 原型对照票：fixture 面族间 bake-off

Type: prototype
Status: resolved（2026-11-15 跑通三臂全 11 季；读数=`research/06-bakeoff-readings.md`）
Blocked by: 05
Label: wayfinder:prototype

## Question

**fixture 面便宜族间对照**：对 05 圈定的 2-3 族，在受控小样本（fixture
或主库只读抽样，现代窗）上跑最小可信对照——零新数据、零引擎写入、单
session：

- 每族 vs DC-derived hhad（`ScoreMatrix.hhad`）的 **RPS**；
- 每族对 JC hhad 收盘的**定价增益方向**（E-56 谱系口径的粗向，不追显著
  性）；
- 产物 = 对照读数表 + 设计置信度注记，直接决定 spec（07）里主推族与
  fallback 排序。

**硬范围**：不进主库（只读）、不改引擎、不写生产表、不跑全量十年——
这是抬设计保真度的粗样，不是回放验证（那是实施板过预冻结门的事）。
跑不动就诚实降级为伪代码走查并注明。

## 05 圈定输入（2026-11-15 D1-D3/D7）

- **A 基线臂** = DC-derived hhad（`ScoreMatrix.hhad` 现状，不新建）。
- **B 市场线增强臂** = 线条件三向 GBM：match_features 97 列 + JC 让球线
  （整数）+ 亚盘收盘 supremacy 连续化（fdhist avg AH close，已在库）+
  jc_hhad_features 五特征（JC hhad 收盘三向/cover/line）+ 线-亚盘 gap
  （jc_line+cid8_close）。
- **C Skellam 净胜球臂** = 净胜球分布（Skellam 或经验分布）条件于
  线/supremacy，聚合出三向。
- 指标：各臂 vs A 的 **RPS** + 对 JC hhad 收盘的定价增益方向（E-56 谱系
  粗向，不追显著性）；验证面=2016-01 起全程（05 D7），era 分层报告。
- 特征零新数据（全已在库）；桥表落地不是本票前置。

## Answer（2026-11-15，读数全文见 research/06-bakeoff-readings.md）

面 21,051 场（jc face ∩ match_features）walk-forward 按季全 11 季跑通，
三臂+JC 收盘参照：

- **RPS**：C Skellam 0.21337 ≈ JC 收盘 0.21334 > B GBM 0.21931 > A DC
  0.22665；成对 vs A：C −0.0134、B −0.0081（资格门方向双臂成立）。
- **E-56 谱系粗向**：无臂平均口径胜 JC 收盘（C −0.0004 打平、B −0.0280、
  A −0.0467=与 E-56 首读 +0.0466 互为镜像）→ 主指标钉条件增量口径。
- **主推排序 C > B > A**；era 分层 trajectory B 追近市场；DC 平局格欠
  3pp 复现（R1 预言）；B 冷启动反例 2017-18 → min-pool 门槛进实施板。
- supremacy 源实证换 srct 中位收盘线（99.996% 覆盖）替代票面点名的
  fdhist avg AH close（本面覆盖仅 44%），fd 列降为 B 臂附加特征。
