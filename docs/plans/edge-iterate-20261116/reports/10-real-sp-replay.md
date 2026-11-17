# 10 真实 SP 历史支付回放——读数报告

- prereg：`docs/plans/edge-iterate-20261116/prereg/04-real-sp-replay.md`（冻结 b1aba815；一读不回头）
- 执行：2026-11-17T08:20:04+08:00；实现层约定 C1-C9（脚本头注，先于 run 冻结）

## 0 工件身份链（机器账三件）

- rebuild：桥 15 金值+面四 digest+复制门+四臂读数对锚全过（script c1f15af14612d3ea；门②披露见 10-rebuild-audit.json）
- window：窗 18679 行 digest 34ef887d1551b775；SP 面 digest 22b9cc29c71d10e0；覆盖分域差先于 run 冻结
- readings：10-readings.json（判决唯一来源）

## 1 窗与覆盖

```json
{
  "carrier_ext_rows": 18680,
  "push_result_rows_kept": 4259,
  "tier3_excluded_rows": 5837,
  "no_sp_rows": 1,
  "window_rows": 18679,
  "window_push_result_rows": 4259,
  "window_with_p_hat": 18534,
  "window_warmup_no_pred": 145,
  "window_jc_single": 185
}
```

## 2 DC 对照（fail-loud）

- 结构=单注（C4）：17872 注；周簇 ROI -8.99% CI [-10.84%, -7.09%]；PASS（amended：|DC−市场|≤1.5pp 且两臂∈(−13%,−6%)）

## 3 主臂（机械配腿 2 串 1）

- 票数 3442（中奖 527）；税后周簇 ROI -7.13% CI [-15.32%, 1.11%]（周簇数 405）；注级 CI [-14.44%, 0.37%]
- 期级税：{"periods": 1222, "tax_triggered_periods": 0, "taxed_tickets": 0, "rule": ">1万全额20%（同人同期同游戏合并；2 元整注构造性不触发）"}
- **判读词（支 ii，逐字）**：CI 跨零 ⇒ 按点估计方向落账，候选叙事降级「未证实」

## 4 伴随臂 / EV 分布 / 结构出局

- 伴随臂（免配腿假设，只报不判）：{"note": "纯定价残差检验，全程「不可购假设」，只报不判", "eligible_rows": 161, "week_cluster_ci": {"n_clusters": 65, "point": -0.15559006211180124, "ci_lo": -0.3281377424990963, "ci_hi": 0.04155148176291786}}
- EV 描述：{"n_cells_scored": 55602, "ev_gt0_cells": 9364, "ev_max": 1.9599529068415702, "ev_p50": -0.1147749508278858, "note": "全 EV 分布与 EV>0 计数=伴随描述，只报不判（prereg §3）"}
- 结构出局：{"window": 18679, "no_pred_warmup": 145, "no_pair": 2001, "pair_missing_side": 0, "main_missing_side": 0, "below_gate": 13091, "tickets": 3442}

## 5 经济功效注入（δ×500）

```json
{
  "deltas": {
    "0.00": {
      "power_branch_i": 0.0,
      "branch_ii": 0.15,
      "branch_iii": 0.85,
      "roi_point_mean": -0.1151912751888437
    },
    "0.01": {
      "power_branch_i": 0.0,
      "branch_ii": 0.198,
      "branch_iii": 0.802,
      "roi_point_mean": -0.10658834259151656
    },
    "0.02": {
      "power_branch_i": 0.0,
      "branch_ii": 0.262,
      "branch_iii": 0.738,
      "roi_point_mean": -0.09800185305055202
    },
    "0.03": {
      "power_branch_i": 0.0,
      "branch_ii": 0.346,
      "branch_iii": 0.654,
      "roi_point_mean": -0.08921799418942476
    }
  },
  "note": "power=支(i)占比；δ=0 档=false-positive 率；选择=真实臂同一选择"
}
```

## 6 诊断 ΔLL（只诊断不进门）

```json
{
  "line_-1|psc_proxy": {
    "n": 6377,
    "delta_ll_mean": -0.011046798852147603,
    "t": -4.862938498053598,
    "p_one_sided": 0.9999994078549834,
    "dm": 4.893282155635158,
    "dm_p": 9.916807225263506e-07,
    "bh_adj_p": 0.9999994078549834
  },
  "line_-1|trajectory": {
    "n": 2181,
    "delta_ll_mean": -0.008252740587663857,
    "t": -3.4306421677010435,
    "p_one_sided": 0.9996933153389987,
    "dm": 3.3145464265289304,
    "dm_p": 0.0009179193539290708,
    "bh_adj_p": 0.9999994078549834
  },
  "line_+1|psc_proxy": {
    "n": 3174,
    "delta_ll_mean": -0.0009030806759472503,
    "t": -0.31959034019843335,
    "p_one_sided": 0.6253500310677245,
    "dm": 0.308321016815172,
    "dm_p": 0.7578380753998071,
    "bh_adj_p": 0.9999994078549834
  },
  "line_+1|trajectory": {
    "n": 1235,
    "delta_ll_mean": 0.0026866132922416294,
    "t": 1.1658179349697206,
    "p_one_sided": 0.12195667189911667,
    "dm": -1.1887434629964357,
    "dm_p": 0.2345406318949207,
    "bh_adj_p": 0.7317400313947
  },
  "line_|>=2|psc_proxy": {
    "n": 973,
    "delta_ll_mean": -0.004860793672185045,
    "t": -1.713943037224528,
    "p_one_sided": 0.9565709980499494,
    "dm": 1.672214608853485,
    "dm_p": 0.09448201076774794,
    "bh_adj_p": 0.9999994078549834
  },
  "line_|>=2|trajectory": {
    "n": 367,
    "delta_ll_mean": -0.007889829543625902,
    "t": -2.0138285560923794,
    "p_one_sided": 0.977620543153544,
    "dm": 2.0794800185518127,
    "dm_p": 0.03757325248663164,
    "bh_adj_p": 0.9999994078549834
  },
  "note": "只诊断不进门（C9；BH(6)）"
}
```

## 7 边界与重开

- 载体面覆盖不足/尾部无法识别 ⇒ 如实报；可购性证不出 ⇒ 记无法识别，不升级为任何正向表述（prereg §6）。
- 重开条件随读数落账（L-30 五类同构）；零策略收益推断禁外推。
- (i) 支过门 → 转 05 容量人裁，不触发任何实单动作（裁 1 红线）。
