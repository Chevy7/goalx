# 实现缝隙图——票 11（B 线：htft6 回填+功效核算，E-46）

日期 2026-11-13｜只读考据｜上游：issues/11-route-b-supply.md、spec.md B 线节（US7–11，123–145 行）、research/05-supply-side-census.md §a/§b

## 1. zucai_official 消费链全景

主文件 `apps/backend/src/goalx_backend/data/ingest/zucai_official.py`（532 行）：

- **常量与映射**（52–68 行）：`SOURCE="sporttery-official"`、`PARSE_VERSION="zucai_official_v1"`；`CURRENT_URL=getFootBallMatchV1.qry`（54）、`DRAW_INFO_URL=getFootBallDrawInfoByDrawNumV2.qry`（55–57）；`MARKET_SFC="ttt14"/MARKET_JQC="goals4"`（62–63）、`GAME_SFC="90"/GAME_JQC="94"`（64–65）、**`GAME_MARKET={90:ttt14, 94:goals4}`（66 行，htft6 增量的第一落点）**；`BACKFILL_SLEEP_SECONDS=3.2`（68）。游戏号族谱注释 19–21 行：`98=6场半全场（留档不消费——V1 响应原文自带，不建消费链）`。
- **端点调用**：当期 `fetch_current`（83–108）双面合并 + `_fetch_current_face`（111–137，`param={game},0`）；历史 `fetch_draw_info`（140–162，`isVerify=1&lotteryGameNum={g}&lotteryDrawNum={n}`）。请求头 `_headers`（71–80）：**Origin 必带（V2 CORS 闸，缺则空响应）**，键序冻结（WAF 红线），UA 引自 `data/ingest/shell.py` 的 `sporttery_json_headers()`（MAC_CHROME_UA，shell.py:28/50）+ `browser_ssl_context()`。V1 的 `lotteryDrawNum` 参数被端点忽略（docstring 12–13）——历史只能走 V2。
- **解析器**：`_money`（165）、`_cst_naive_to_utc`（178，日期精度落 CST 当日 00:00）、`_tier_rows`（195–211，`prizeLevel/stakeCount/stakeAmountFormat/totalPrizeamount`→归一行，**玩法无关、无需 per-market 变体**）、`_game_state`（214–241，**face 键二元硬编码：`"jqc" if market==MARKET_JQC else "sfc"`**）、`parse_match_list`（258–303，缺 startTime 跳行不造假）、`parse_draw_info`（348–361，无 `lotteryDrawNum`/`matchList` 即 None=空期；V2 任9 面只有金额无奖级→`rj_amounts` 并档）。
- **落表**：`_ingest_period`（375–402）→ `data/pool.py`：`upsert_pool_period`（102，ON CONFLICT (market_code, period_no)）、`replace_pool_matches`（127，DELETE+INSERT）、`upsert_pool_state`（200，同值幂等异值覆盖，**prize_tiers 是 pool_states 上的 JSON 列而非独立表**，migrations.py:119–128）、`record_pool_sync_run`（250，append-only 触发器 migrations.py:781–783）。表族所有权注记 pool.py:4–5。
- **回填循环模式**：`backfill_draws`（471–516）——各玩法**独立期号序列**（`period_no = f"{int(starts[game])-offset:05d}"`，498）；**幂等/断点续传=「该期已有官方 prize_tiers 即跳过」**（`_has_official_state` 405–411，重跑只花 V1 起点请求）；`_backfill_starts`（438–468）显式 `start` 全玩法同序、否则各取自家当期面期号（缺者 `skipped_games` 留痕）。水位=每落一期 `time.sleep(sleeper)`。
- **20/min 护栏**：**不是 rate_limit.py 共享闸门**——`rate_limit.py`（`MovingWindowRateLimiter`，22–35）存在且被其他采集器用，但其 docstring 明言「固定礼貌间距 sleep 是间距参数，窗口只加顶」；zucai_official 不 import 它，护栏=固定 3.2s 间距（68 行 + 508–509 行；commit 638a62f「20/min 统一」）。

## 2. htft6/goals4 增量面

- **98→htft6 要动的点**：① `GAME_HTFT6="98"/MARKET_HTFT6="htft6"` 常量 + `GAME_MARKET` 增项（zucai_official.py:62–66）；② `_game_state`（221 行）与 `_period_from_game`（339 行）的 face 键**需第三分支**（现二元 sfc/jqc；htft6 档案键如 `"bqc"` 需定名——下游 E-39 型脚本按 `state.get("sfc")` 读面，见 `docs/plans/edge-research-20261112/reports/11-constructive-upper-bound.py:315`）；③ `_backfill_starts`（454 行）face 键也是二元（`sfcMatch/jqcMatch`）——V1 是否供 98 当期面**未实测**（05 卡诚实边界 #6，research/05:179），最稳增量=回填走显式 `start=`（年段驱动模式，见 §3），完全绕开 V1 面发现；④ 奖级结构：**htft6=单奖级 100% 按注均分（不是九奖级；「九」是每腿 hafu 九码选项空间，markets.py:51–55 `HAFU_SELECTIONS`）**——ingest 侧 `_tier_rows` 玩法无关无需变体，差异只在分析侧支付函数常量（对照 ttt14 一/二级 70/30）。
- **94→goals4 库内已全支持**：`GAME_JQC="94"` 已在 `GAME_MARKET`（65–66），`backfill_draws` 默认 `games=(GAME_SFC, GAME_JQC)`（478），期号按玩法独立（commit 6a1e55f 断供修复）；主库实测 `pool_periods` goals4=123 期、其中官方 `prize_tiers`=113 期（sqlite 只读核验，与账本一致）。B 线「goals4 回填同车」=把 94 加进同一夜跑驱动即可，**零新代码**。
- **htft6 库内现状**：`pool_periods` 零行（sqlite 核验仅 goals4/ttt14）；`markets` 表已 seed `("htft6","六场半全场","pool")`（migrations.py:388）+ selections=hafu 九码（migrations.py:369）——FK 无阻。

## 3. 回填怎么跑

- **CLI**：`uv run --no-sync python -m goalx_backend.cli pool-backfill --periods N`（parser cli.py:2511–2516，`_cmd_pool_backfill` 2037–2043 → `tasks.pool_backfill` tasks.py:1211–1217）。README:49：全部 CLI 以 `-m goalx_backend.cli --help` 为准。**Taskfile 无 pool-backfill 入口**（Taskfile.yml 只有 migrate/ingest-* 等包装，251–288）。
- **大坑：CLI 直线倒查跨年段烧请求**——`goalx-backend pool-backfill` 从当期号直线下倒查，跨年号段（26180→…→25001）烧上千无效请求。**先例驱动脚本 `docs/plans/autoresearch-20261107/pool_backfill_tenyear.py`**（1–52 行）：按年分段 `start=YY180, periods=190`，`games=(GAME_SFC,)`，默认 3.2s sleeper，幂等断点重跑零损耗。htft6 一夜跑法=同款年段驱动（2006/07→2026 约 20 段；htft6 2006-08 试售/2006-09 转正常设，05 卡 §a），≈1,500–2,000 有效请求 ×3.2s ≈ 1.5–2h + 无效号段开销。
- **数据库路径**：主库 `data/goalx.db`（repo 根，config.py:41 `Path("data/goalx.db")` 相对 CWD——**须从仓库根运行**；现 2.1GB）；research 库 `data/goalx-research.db`（config.py:45）。回填写**主库**；分析侧照 J3 先例快照隔离：`cp data/goalx.db /tmp/j3-pool-snapshot.db` 后 ro 打开（run_j3.py:89–90、06-h7 回放头注 sqlite3 .backup）。
- **代码状态要求（前科）**：`docs/plans/goalx-quant/issues/44-official-results-reconciliation.md:104-105`——**「serve 的 Prefect 子进程每次 run 重新 import 工作树代码——切换随分支代码在主库自动生效」**。回填属生产行为变更（票面：三轴 review + PR base=main），**须已合并 main 后再跑**；当前 repo 在 main、ahead origin/main 50、有未跟踪 docs 文件。另注：`pool-snapshot` flow cron `20 10,16,22 * * *`（datasets.py:129–136）与回填并发写主库——两者幂等且 SQLite 串行化，不阻塞，但回填覆盖账应记并发事实。

## 4. 消费侧现状（「零改动」验证）

- **pool 表族**（migrations.py）：`pool_periods`（110–117，market_code FK→markets）、`pool_states`（119–128，含 prize_tiers JSON/rollover_in/published_at）、`public_shares`（128–）、`pool_matches`（v10，736–753）、`pool_sync_runs`（759–783）。仓储全在 `data/pool.py`，**market 无关**（无按 market 分支的读写）。
- **htft6 消费面已就绪**：markets/selections 种子（migrations.py:369/388）；`LEG_MARKETS`/`LEG_SELECTIONS["htft6"]=HAFU_SELECTIONS`（markets.py:59–69）；结算 `settlement.py:132-135`（`_hafu_code` 判定，缺半场分记 `missing_half_score`）；`modelling/score_matrix.py:268-271` `pool_margin("htft6")→self.hafu()`；goals4 侧 `goals4_bands/goals4_joint`（228–262）+ `settlement._goals4_band_code`（140–163）。**结论：htft6 数据落库走全通用路径，消费侧零改动成立**——唯一「合同面」是 prize_tiers JSON 里的 face 键命名（§2②），由 ingest 增量与 U4/U5 分析脚本共同约定。
- 边缘消费者（不受影响）：`morning_check.check_pool_drift`（morning_check.py:908–940）只盯 ttt14/goals4（htft6 不监测=可接受）；`api/pool.py:424` 硬编码 `MARKET_SFC`（AI 代采入口，无关）。

## 5. 功效核算与同构复用面

- **E-23 n≥400 与 MDE 先例**：`docs/plans/edge-frontier-20261113/prereg-e23-reeval.md` P4（73–84 行）——n=400、s≈0.5 ⇒ SE=0.0250、**MDE₅₀=4.9pp、MDE₈₀=(1.960+0.842)×SE=7.0pp**；期内相关敏感性（ICC 使 n_eff 折半→9.9pp）必须随报告；P3-5 灰带条款（66–69，z∈[1.5,1.96) ⇒「无法识别（功效不足附数）」）。**MDE 通用计算器先例=`docs/plans/edge-audit-20261109/research/03-power-audit-calc.py`**：`MDE80_K=Z975+norm.ppf(0.80)=2.8016`（22 行）、`mde80(se)`（29–30）、闭式正态近似——功效脚本直接复用此式。
- **E-25 协议（滚存 vs 非滚存税后返账差）**：`docs/plans/autoresearch-20261107/reports/06-h7-rollover-ev-replay.py`（头注 1–35 + `welch` 51–56）——滚存期⟺前驱期 `pool_after>0`（期号数值序，跨年天然单调）；随机票 EV=P14×(一级金/注数)+P13×(二级金/注数)÷2 元注金；期次级 Welch；派彩率=Σ奖金/销量硬账对照；快照隔离 ro。独立复算版 `edge-audit-20261109/research/02-recompute/e25_rollover_ev.py`（头注记：**源口径无 20% 偶然所得税项，「税后」前缀与源措辞不符——B 线预注册须先钉税项口径**）。htft6 同构注意：单奖级⇒P(hit)=∏六腿 hafu 概率、无二级项。
- **E-39 复算器（支付函数+注数三面）**：本体 `docs/plans/edge-research-20261112/reports/11-constructive-upper-bound.py`——支付常量 85–94 行（`CURRENT_PRIZE_RATE=0.64`、`TIER1_SHARE_14=0.70`、`TIER2_SHARE_14=0.30`、`CAP_PER_NOTE=500万`、`POOL_RETURN_RATE=0.65`）；支付函数逐期复算节 418–452（任9 fund=0.64×rj_sale+封顶、14场二级=0.192×sale）；T0 无假设上界 533–542；数据装载 240–256（直接 SQL 读 `pool_states.prize_tiers`，market_code='ttt14'/'goals4'）。**复用范式=J3**：`docs/plans/edge-frontier-20261113/research/02-pool-endgame/run_j3.py`——`E39_PATH`（118）+ `importlib.util.spec_from_file_location` 装载（123–126）、不可 import 的函数**最小拷贝并以「[E-39 L…]」注记逐行保真**（头注 70–78）、`--stage {selftest,run,s5count}`、selftest=钉值表 234/234 逐位复现。**B 线功装算/同构脚本照 J3 模式：importlib 复用 + htft6 面新增 assemble 分支 + 单奖级支付常量（htft6 一级=100% 当期奖金+奖池转入，官方规则页见 05 卡 §a；500 万封顶是否适用 htft6 需引规则原文核）。**
- **账面条款**：`docs/plans/edge-ledger.md` E-46（354 行起）——功效核算先行、判决词分立、**派奖注入入支付函数账=「调节基金/派奖注入不暴露」的已知残差带如实注记**（E-39 已知仪器缺口）；E-43（343 行）S5 现值 233/400。

## 6. 测试与门

- **既有单测** `apps/backend/tests/unit/test_ingest_zucai_official.py`（416 行）：fixture 惯例=**实测响应裁剪成模块级 dict**（`_CURRENT_VALUE` 20–83 含 lastPoolDraw/lastPoolDrawRj/空 jqcMatch；`_DRAW_VALUE` 85–114）+ `_mock_client`（117–162，httpx.MockTransport 按 URL path+params 分发，draw 键=`"{game}|{draw}"`）；纯函数测试 + `db` fixture（conftest.py:66–72，每测新建内存库跑 migrate）入库闭环；回填测试一律 `sleeper=0`；断言 Origin/Referer 头（309–330）、jqc 硬失败降级（333–349）、幂等重跑 `pages==1`（296–306）、期号按玩法独立（253–272）。**htft6 增量照此加：98 面 mock + 新 face 键解析断言 + 年段 start 回填用例。**
- **覆盖率门**：`task test`（Taskfile.yml:64–70）= `pytest --cov=goalx_backend`；`fail_under=90`（pyproject.toml:329）。**研究/功装算脚本不进 task test**（spec Testing Decisions 224–231）；**ingest 生产改动进**（241–243：域内纯函数/解析器惯例）。
- **三轴 review 入口**：`/implement` 收尾内嵌 code-review + correctness-review skill + PR（spec.md:218–220；先例 edge-audit-20261109/spec.md:40「三轴审查全走」）。correctness-review skill 本体在 `/Users/chevy/.zcode/skills/correctness-review/SKILL.md`；PR base=main（票 11 明文）。

## 7. 坑清单

git log（zucai_official.py，8 commit）：d1d3acb 官方化起源 → 638a62f code-review 修正（20/min 统一/诚实开球）→ d3eb04c 采集壳 seam → **6a1e55f goals4 断供修复（当期按 game 双请求+空面缺账+期号按玩法独立回填）** → 13b51af empty_markets 落库 v34 → ec8570a correctness F1/F2 → d8de491 静默面收口 → d2ef6c6 审计批D kickoff 双代读口。

1. **goals4 静默断供 4 个月前科**（2026-07 官方改按 game 下发、90,0 的 jqcFace 恒空）——htft6 任何「当期面」假设必须实测；回填走显式 start 可免疫；缺账计数（empty_markets/empty_periods/skipped_games）惯例必须随新面带上。
2. **期号序列按玩法独立**（26155/26225 并行实测）——htft6 自有序列，绝不吃 sfc/goals4 起点。
3. **跨年号段直线倒查烧请求**——必须年段驱动（pool_backfill_tenyear.py 先例）。
4. **V2 Origin 头必带**（CORS 闸，缺则 200 空响应）；出网头字节序/UA 冻结红线（shell.py 头注）。
5. **V1 的 lotteryDrawNum 被端点忽略**——历史只能在 V2。
6. **kickoff 日期精度 + 缺 startTime 跳行不造假**（parse_match_list 262–303；假 kickoff 会击穿 pool±2 天映射守卫）。
7. **幂等判据=「已有官方 prize_tiers」**（`_has_official_state`）——htft6 复跑零损耗依赖此口径不变。
8. **「封顶溢出不入 pool_after」端点语义**（ledger E-39 衍生注记，340 行：应回写 zucai_official 消费侧注记的小票尚未开）——B 线支付函数复算对 pool_after 的使用须带此注记。
9. **测试污染真实库前科**（conftest.py:18–33 注记「goals4 测试污染真实库前科」→ 全量 env 钉隔离目录）——新测试不得绕过 conftest。
10. **V2 任9 面历史无奖级**（只有 totalSaleAmountRj 金额）——同构跑数别期待 rj tiers。
11. 总账 §3 相关教训：#1 税后口径纪律（E-25 面）、#14 小样本宿命（U5 n=113）、#23 点估计≠排除性判决（U5 判决词须带 CI/MDE）、#18 停机认识论（「已搜索空间内未发现」）、#30 重开纪律（E-46 属新开票非重开）。
12. **调度进程每 flow run 重导工作树**（goalx-quant/issues/44:104）——回填代码未合 main 前不得跑；分支切换会让 serve 进程行为即时漂移。
