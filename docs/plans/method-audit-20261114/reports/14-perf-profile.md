# 14 回测调参路径性能画像与根因报告（E0 切片插桩 + byte-match 自证）

- 方法：`research/14-perf-profile/profile.py`——monkeypatch 计时包装（观察者，
  透传一切参数/返回值，零数值路径改动）跑 **E0 单联赛切片**（ma08 run3 params
  逐字段复刻，仅 competitions=("E0",)），gold 面=与 run3 同一构建
  （built_at 2026-11-14T00:45:19 全程未重建）。
- 插桩中性自证：切片 run 3,887 预测行 vs ma08 run3（74min 读数 run）E0 子集
  **byte-match PASS**（五列=match_key+model_fingerprint+had_probs+fair_probs+
  train_window_end，键集全同+共同键值全同，票 12 门语义；`compare.py`）。
- 读数 run：E0 wall **622.2s（10.4min）**——本机（4P+4E）在 ditto 项目进程
  并发（实测 139% CPU）下测得；对照干净机投影 555–564s（74min×E0 成本
  份额 12.5–12.7%，§2），即本跑自身带 ~+11%（+10~12%）环境负载——与
  74→86min 的 +16% 同量级（§3 佐证③）。

## 1. 时间剖面（E0 切片 622.2s；385 个周拟合入口=332 调参+52 回退+1 fit_failed 周〔gbm 池<2 抛错跳周，未产生拟合——与票 08 F2 的 E0@W32 注记一致〕）

| 面 | 秒 | 占比 | 说明 |
| --- | ---: | ---: | --- |
| **9 格 ES lightGBM 训练** | 571.1 | **91.8%** | 2,988 次 lgb.train（=332 周×9 格，全部 ES 提前停，无一撞 500 上限） |
| 胜出复拟合+回退拟合 | 36.6 | 5.9% | 384 次（332 复拟合@best_iter+52 回退@100 轮+…） |
| 数据指纹（repr+sha256） | 5.1 | 0.8% | `_samples_fingerprint` 384 次/周全池 |
| 池/矩阵构建（py 循环） | 3.5 | 0.6% | `_to_matrix` 716 次（tune 332+fit 384）=**每周 2 次而非 9 次** |
| Dataset 分箱构造 | 2.8 | 0.4% | 6,692 次调用（多为已构造短路口），真实分箱每周仅首次 |
| 预测落库+融合+下注 | 0.9 | 0.1% | 3,887 预测行 INSERT 合计 0.08s |
| summary 序列化+落库+metrics | 0.3 | 0.1% | weekly_log（alpha+gbm_tuning）序列化 104KB=0.00s |
| 取数+lag 特征（一次性） | 0.12 | 0.0% | fetch_decade_matches+build_lag_features |
| 其他（walk 循环/池推进余项） | 1.8 | 0.3% | |

逐配置（E0 均值/格）：lr=0.01 三格 240/349/497ms（合计 **63.1%** 的网格面——
慢学习率 ES 晚停，mean best_iter 218/176/149）；lr=0.05 三格 78/120/185ms；
lr=0.2 三格 47/77/128ms（best_iter≤10 秒停）。

## 2. 总账对账（切片 → 86min 全量投影）

- E0 份额：实测 622.2s/5,160s（86min）=**12.06%**；成本模型（数据=ma12
  run2 `ma12-gbm-tuned` summary.gbm_tuning.weekly_log **4,157 条**〔3,533
  调参+624 回退〕；调参周成本=best_iteration×n_pool——ES 每轮扫全池）：
  和式 Σ_tuned=**12.74%** / 和式全周面（回退周按 100 轮折算）=**12.65%** /
  均值积式 n×mean(best_iter)×mean(n_pool)=**12.52%**——公式变体区间
  **12.5–12.7%**，与实测 12.06% 对账**≤0.7pp**（E0 池 2,215/全联均值
  2,045、best_iter 112/92.2 双高）——**剖面代表性成立**；复算：
  `research/14-perf-profile/cost_model.py`（§7）。
- 86min 构成投影（分项=面占比×86）：9 格 ES boosting ≈**78.9min**
  （91.8%×86）；复拟合+回退 ≈5.1min；Python 池/指纹面 ≈1.6min；落库/
  持久化/汇总 ≈0.2min；取数/其他余项 ≈0.3min（精确和 86.0min，分项
  四舍五入）。
- 74min（ma08 run3）同构：同为 boosting 主导，无结构性差异。

## 3. 74→86min（+16%）归因：持久化被实测排除，残余=环境负载

1. **持久化开销实测 ≈0**：票 12 新增面（fusion alpha weekly_log 落 summary+
   gbm_tuning weekly_log）在切片上计 0.00s/104KB——全量 summary 1.1MB 线性
   放大 <0.1s；alpha_log 逐周 append 是 O(1) 列表操作；两者合计 **<1s**，
   无法解释 +12min。
2. **两 run 引擎差异已被票 12 关死**：params diff 仅 run_fingerprint
   （8e4cb8a→0e57225，即 6fc30a6 行为保持前瞻修）；票 12 identity 门已证
   两 run 76,435 预测行逐位一致——计算量无差，差在 wall。
3. **环境负载佐证**：①DC 臂平价（9min vs 8m53s，-1%）——负载非全程均匀，
   短臂受曝窗口小；②86min 长臂受曝窗口大，间歇负载/热节流累积；③**本票
   同机同窗观测**：本机当日 ditto 进程并发（139% CPU 实测在跑）与 E0 切片
   测量窗口重合，切片 wall 较干净投影区间高 +10~12%——并发现象同窗观测
   到、与 +16% 量级吻合；此为**推断而非控制变量复现**（未做进程隔离对照
   跑），后续画像脚本建议记录环境采样（ps 快照入 profile.json）以支撑
   受控复测。
   结论：+12min 归因**同机并发环境负载**（含调度/内存带宽/热），非代码面。

## 4. 可修面裁定（票面候选逐项）

- **候选 a（周内 9 格共享池/特征构建）：反证，无需修**。剖面实证
  `_to_matrix@tune` n=332=**每周恰 1 次**（矩阵在 9 格间共享、Dataset 分箱
  首格后短路复用）——「9 格重复构建 9 次」不存在；实现已是共享形态。
- **候选 c（周循环常数）：收益 1.8%<5% 门，不动**。全部 Python 面
  （矩阵 0.6%+指纹 0.8%+分箱 0.4%+落库 0.2%）合计 2.0%——每项修复的
  收益上限都低于票面 5% 动手门，如实不动。
- **无其他数值保持可修面**：热点是协议本身的 9 格 ES boosting（91.8%），
  缩轮数/缩格=改判读协议（红线外）。

## 5. 候选 b（配置并行）——只评估不实现，留人裁

- **确定性机理**：默认 `deterministic=false` 下，num_threads 变化会改
  直方图分段归约序（浮点加法结合律随分段边界变化）→ 位级漂移风险。
  本引擎 `_base_params` 已钉 `deterministic=true`+`force_row_wise=true`
  （钉确定性的正是这两键；num_threads=1 是其上的保守缺省，非确定性来源）
  ——此参数面下多线程按官方文档 **should** 保持位级稳定（correctness
  审查实测：lightgbm 4.7.0、ES 路径、6 组配置 num_threads=1/4/8 预测与
  best_iteration 逐位相同）。文档措辞是 should 而非保证，任何落地仍须过
  byte-match 门。**进程级并行**（每 worker 同库同 seed、仍钉确定性键）
  单拟合浮点环境与串行相同，byte-match 预期保持——同样须过门实证后
  才能落。
- **收益投影（本机 4P+4E 实测核数）**：
  - 单拟合多线程（num_threads>1）：确定性参数面下属合规候选，但**提速
    幅度未测**、位级稳定是 should 级非保证——落地前须实测提速并过
    byte-match 门；
  - 周内 9 路进程池（周栅栏=最慢格）：格面加速 ≈Σ/ max(Σ/4, 497ms)
    ≈ **3.5×** → 86min → **~30min**（+进程池常驻摊销）——**不达 ≤25min 目标**；
  - 跨周批处理（tune+复拟合按（联赛×周）为独立单元全量入池——各周池快照
    是数据的确定函数，与预测/融合层无数值耦合；串行面只剩融合/结算 2%）：
    格+复拟合 84min/有效 ~4.5 核 ≈ **~21min**——达标，但属引擎重构级
    （提取纯调参前置相位），工程量与失败传播面显著大于周内版。
- 风险共面：并发暴露下的 wall 方差（本票同窗观测 +10~12%，推断非复现）；
  机器繁忙时收益缩水；
  内存（每 worker 持池矩阵副本，~MB 级×9，可忽略）。
- **建议**：若人裁放行，走跨周批处理版（已评估路径中唯一达标；单拟合
  多线程提速未测不参与比较），先另票写 byte-match
  门进 PR 验收（对照 ma08 run1/run3 或 ma12 两臂全量）。

## 6. 86→X 投影汇总

| 动作 | 投影 | 状态 |
| --- | --- | --- |
| 本票落地（a 反证+c<5% 不动） | 86min 不变 | 已裁定 |
| b-单拟合多线程 | 未测（should 级稳定，须过门） | 未实施，留人裁 |
| b-周内 9 路 | ~30min（不达标） | 未实施，留人裁 |
| b-跨周批处理 | ~21min（达标，余量随机器负载收窄） | 未实施，留人裁 |

## 7. 复现

```bash
# worktree 根（docs/ 下 .py 为转正研究证据，ruff/basedpyright 豁免面）
uv run python docs/plans/method-audit-20261114/research/14-perf-profile/profile.py --competition E0
uv run python docs/plans/method-audit-20261114/research/14-perf-profile/compare.py   # 退出码 0=门过
uv run python docs/plans/method-audit-20261114/research/14-perf-profile/cost_model.py # §2 成本模型份额复算（只读 ma12 run2）
# 产物：data/ma14-perf.db + data/ma14-perf.profile.json（逐 lgb.train 调用明细）
```

## 8. 落账

- 试验账/总账：无新试验行（本票=画像+裁定，无 run 级假设检验）；**§3 教训
  提案留协调者裁**（edge-ledger 人维护纪律，agent 只提案）：
  > 性能票先插桩画像再动手——本票三个直觉热点（9 格重复构建/周循环常数/
  > 持久化开销）全部被剖面否决，真实热点是协议本身的 boosting（91.8%）；
  > 插桩切片+byte-match 自证让「不动」裁定有证据而非直觉。
- 票 14 状态：可收官（画像+归因+裁定交付；b 案评估留人裁）。
