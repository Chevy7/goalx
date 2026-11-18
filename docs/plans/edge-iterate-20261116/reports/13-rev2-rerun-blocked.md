# 票 03（E-71 修订 2）重跑阻塞报告——面级钉门 fail-loud 拦截（2026-11-18）

修复 commit=`d6105fc7`（本 worktree 分支 edge-correct/03-e71-unit-fix）；
金值一致门（独立结算器 vs 解析 faces，冻结判据裁 1）全绿
（`apps/backend/tests/unit/test_e71_unit_fix.py` 7/7，selftest 同过）。
重跑按原协议启动后被**面级钉门**拦截——判读面身份漂移，按 E-39/E-55
读前崩溃纪律退出，零读数外泄。本报告=阻塞点诊断与呈裁件。

## 1. 失败现场（run 句柄）

- 命令：`uv run python docs/plans/edge-iterate-20261116/research/13-route-c-parlay/run_route_c.py --stage run`
  （两阶段 wrapper `/tmp/e71-route-c/rev2-run.sh`，nohup 脱离，PID=36980
  已落 `/tmp/e71-route-c/rev2-run.pid`，日志 `/tmp/e71-route-c/rev2-run.log`）。
- 面级钉核对（`PIN_FACE`，硬门）：

```
复现[FAIL] n_sample   got 358   exp 357
复现[PASS] train_n    got 173   exp 173
复现[FAIL] test_n     got 185   exp 184
复现[PASS] train_sumN got 2.77752e+09 exp 2.77752e+09
复现[FAIL] test_sumN  got 2.70133e+09 exp 2.68821e+09
*** 判读面漂移——退出（E-39/E-55 纪律：读前崩溃）***
```

- 输入面：SNAPSHOT=/tmp/e71-route-c/goalx-ro.db（2026-11-17 19:46 快照，
  与在案两跑同源同文件——非快照侧漂移）；BRONZE=~/goalx-data/bronze/jc/
  sp_history.ndjson.gz（2026-11-18 11:30 更新）；DUCK=~/goalx-data/duckdb/
  corpus.duckdb（**2026-11-18 08:48 重建**，gold_features_v2，49,239 行）。
  （任务单提及的 .hhad(jc_line)/ma08 工件为 E-69（run_10）输入，不入本票。）

## 2. 根因诊断（逐项排除，诊断脚本只读、不改装配代码）

新增期=**26078**（2026 年，sale=26,234,258 ⇒ test_sumN 差值
2,701,328,570−2,688,211,441=13,117,129 恰=其 sale/2；14 腿=英超/欧罗巴/
瑞超/挪超/芬超/解放者杯，kickoff 2026-05-17~20）。排除链：

1. **非本修复引入**：钉核对先于一切核子计算（main_run 阶段 [0]）；纯
   j3.assemble（未触碰代码）同样得 358。
2. **非 bronze 今日行**：按 fetched_at 把 bronze 截到 2026-11-17 21:16
   （旧跑开跑时点）重装配——仍 358；26078 的 14 腿 scored bronze 行
   fetched_at 全部=2026-09-25、文件位置 1253-1291（远古区）。
3. **非 corpus 新增近期行**：corpus 按 kickoff<2026-11-03 / <2026-10-27
   截断重装配——仍 358。
4. **26078 只经 mf 名字路径解析**（corps 名+联赛匹配器）：jc-only
   （by_day_mf 置空）面 n=177 **不含** 26078 ⇒ 其腿的 sid 档不在 jc
   可用态（末笔 hadList 赔率退化/缺），靠 corpus 行名配。
5. **结论**：2026-11-18 08:45Z（08:45+08）corpus 重建（single 分区覆写，
   `_meta.json` built_at=2026-11-18T00:45:40+00:00，maturity_today=
   2026-11-18）对 **kickoff 2026-05 的旧行**做了内容变更/回填（26078
   的北欧/解放者杯腿由此可名配），判读面 +1 期。

## 3. 为什么不能就地继续（纪律）

- 面级钉=判别面身份硬门（E-39/E-47 冻结面 357/173/184+双 sumN）；基线 B
  分母复现对 DEN_FROZEN（66.8/1005.7/4269.5/4025.6）也在该 184 期 test
  面上注册。放宽/改钉=移动冻结判据——裁 1 明令不为过线移动，须人裁。
- Nov-17 时点 corpus 不可复原：gold match_features 为单分区覆写重建、
  无前一版工件、无 as-of 时间列（input_digests 只钉现态）；上游
  silver/srct 同为活数据。as-of 重建=管线级工程，非本票裁量。

## 4. 呈裁件（二选一，解冻后重跑即一键）

- **A. 面演进重钉（推荐）**：人裁批准 PIN_FACE 重钉为演进面
  （358/173/185/2.77752e9/2.70133e9）+ 注记 corpus 重建事件；基线 B
  分母复现仍对 E-47 冻结数（|Δ|≤2% 容差，+1/184 期预期远小于容差），
  过则读数合法。代价：与在案读数的面身份差 1 期（26078），报告随车
  注记。
- **B. as-of corpus 复原**：按 Nov-17 时点重建 corpus（管线工程，
  需另开票）；保 357 面逐位身份。

重读预算已按长跑纪律预留（主跑 ~45min+分离 ~35min+一次重跑余量）；
解冻后 wrapper 原样可用（`/tmp/e71-route-c/rev2-run.sh`）。

## 5. 随车约束（不变）

- 旧读数标失效（修复证明其单位/奖级核算错误，L-37：已知测量错误的
  读数不得消费）：主跑对抗档 +9.59%、修订 1 对抗档 +8.24%（及各自
  随行均匀档 +14.64%/+13.44%、z 读数、λ̂ 语义）——在修订 2 重读落账前
  **全部不得引用**。
- 判读约束随行：k≥2 拟合质量合计 ~2.14e-6——重读后不得声称「同票多腿
  双选共现机制坐实」；CRPS 改善≠ROI。
