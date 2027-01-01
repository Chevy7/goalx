"""GoalX CLI parser registration group: parser_research."""

from __future__ import annotations

import argparse

from goalx_backend.data import (
    srct_tenure_reconcile,
)
from goalx_backend.data.coverage_types import DEFAULT_MIN_DAYS
from goalx_backend.data.ingest import (
    corpus_diff,
    srct,
)
from goalx_backend.evaluation import (
    menu_baseline,
)


def register_parser_research(  # noqa: PLR0915
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register this group of CLI subcommands onto ``sub``."""
    backfill_parser = sub.add_parser(
        "propline-backfill-verified",
        help="批3 已验证绑定归档回填入哨兵面(683467承接;--apply才落库)",
    )
    backfill_parser.add_argument(
        "--apply",
        action="store_true",
        help="回填落库(缺省 dry-run 只盘点)",
    )
    settlement_parser = sub.add_parser(
        "jc-settlement-audit",
        help="批2 JC终态与官方结算四节证据170/88/24/23(srct-identity-repair)",
    )
    settlement_parser.add_argument(
        "--baseline",
        default="",
        help="批0冻结逐ID底稿 jsonl.gz(88另表段依赖;缺省跳过该段验收)",
    )
    settlement_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path)",
    )
    settlement_parser.add_argument(
        "--out",
        default="",
        help="报告 JSON 落盘路径(缺省仅 stdout)",
    )
    goals4_parser = sub.add_parser(
        "zucai-goals4-heal",
        help="批2 GOALS4错键22期game=94原证核验+治愈/隔离(srct-identity-repair)",
    )
    goals4_parser.add_argument(
        "--evidence-dir",
        default="",
        help="原证 JSON 归档目录(缺省不落盘)",
    )
    goals4_parser.add_argument(
        "--apply",
        action="store_true",
        help="核验通过期重落 jqc 键+失败期隔离登记(缺省 dry-run)",
    )
    jc_gold_parser = sub.add_parser(
        "jc-hhad-gold",
        help="JC hhad gold 接线面物化(hhad-impl I-03:五特征+距停售时长+singleList 旗)",
    )
    jc_gold_parser.add_argument(
        "--db",
        default="",
        help="桥研究库路径(缺省 settings.research_db_path;须先跑 jc-srct-identity)",
    )
    hhad_replay_parser = sub.add_parser(
        "hhad-replay",
        help="hhad 并列臂回放(hhad-impl I-05:prereg 冻结口径,一读不回头)",
    )
    hhad_replay_parser.add_argument(
        "--out",
        default=".scratch/hhad-impl-20261115/i05-hhad-replay.json",
        help="report JSON 落盘路径(单次落盘,重跑仅限复现门失败)",
    )
    signal_parser = sub.add_parser(
        "signal-attribution-report",
        help="信号级归因(票 21:残差×收盘族特征分桶,观察性探索)",
    )
    signal_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;十年报告建议显式指定)",
    )
    news_parser = sub.add_parser(
        "guardian-news-pilot",
        help="NewsShock P0 抽取器试点(票 04:卫报→事件silver,有界)",
    )
    news_parser.add_argument(
        "--competition", default="E0", help="fd 联赛码(缺省 E0 英超)"
    )
    news_parser.add_argument(
        "--seasons",
        nargs="*",
        default=["2024-25", "2025-26"],
        help="试点赛季(缺省 2024-25+2025-26;注意 E0 轨迹收盘自 2024-25 起,"
        + "2023-24 无引擎预测面)",
    )
    news_parser.add_argument(
        "--limit",
        type=int,
        default=400,
        help="LLM 抽取文章上限(成本护栏)",
    )
    news_parser.add_argument(
        "--fixture-budget",
        type=int,
        default=None,
        help="按独立场次的有界预算(票07;预算在 --limit 文章池内生效)",
    )
    funnel_parser = sub.add_parser(
        "guardian-news-funnel",
        help="扩样收敛表(票07:候选→独立场次→可检验;表先行预算另裁)",
    )
    funnel_parser.add_argument(
        "--competition",
        type=str,
        default="E0",
        help="联赛码(缺省 E0)",
    )
    funnel_parser.add_argument(
        "--seasons",
        type=str,
        nargs="+",
        default=["2024-25", "2025-26"],
        help="赛季(缺省 2024-25+2025-26 两季,票07 裁决)",
    )
    bucket_reaudit_parser = sub.add_parser(
        "bucket-reaudit",
        help="错价桶方向映射限定复核(票03:严格正侧+等量分层对照,一次性)",
    )
    bucket_reaudit_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="源 run(须与 signal-attribution 报告同 run;缺省=最新 done)",
    )
    news_signal_parser = sub.add_parser(
        "news-signal-report",
        help="事件信号PIT回放(票 05:事件×残差×price-in,观察性)",
    )
    news_signal_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="预测 run(残差来源;缺省=最新 done)",
    )
    model_layers_parser = sub.add_parser(
        "model-layers-report",
        help="模型层对照(model-iterate 票 01:校准变体 vs 基线)",
    )
    model_layers_parser.add_argument(
        "--baseline-run-id",
        type=int,
        required=True,
        help="基线 run(通常=十年基线 run=5)",
    )
    model_layers_parser.add_argument(
        "--treatment",
        action="append",
        required=True,
        help="变体 label:run_id(可重复,如 t01-iso:6)",
    )
    sub.add_parser("calibrate-haircut", help="haircut 配对样本校准(票 30)")
    sub.add_parser("clv-reconcile", help="已结算注单 CLV 对账+报表(票 32)")
    elo_query = sub.add_parser(
        "clubelo-elo",
        help="点时 Elo 按中文 canonical 队名查询(票 77 别名桥)",
    )
    elo_query.add_argument("--team", required=True, help="canonical 中文队名")
    elo_query.add_argument("--date", required=True, help="查询日 YYYY-MM-DD")
    sub.add_parser(
        "tm-coach-report",
        help="TM教练层联赛×赛季覆盖报告(autoresearch票18;只读)",
    )
    tm_cross = sub.add_parser(
        "tm-coach-crosscheck",
        help="srct教练名交叉核验(autoresearch票18;只读,诚实小样本)",
    )
    tm_cross.add_argument(
        "--window-days", type=int, default=45, help="边界前后观察窗(默认 45 日)"
    )
    tm_snap = sub.add_parser(
        "tm-snapshot-sync",
        help="A1冻结快照→研究库bronze(feature-mining票08;校验+落库,可重跑)",
    )
    tm_snap.add_argument(
        "--downloads-dir",
        required=True,
        help="下载档独立目录(已存在且校验过的档零网络复用)",
    )
    tm_snap.add_argument(
        "--db", default="", help="研究库路径(缺省 Settings.research_db_path)"
    )
    tm_snap.add_argument("--base-url", default="", help="R2 基 URL(缺省内置冻结基线桶)")
    tm_bridge = sub.add_parser(
        "tm-player-bridge",
        help="身份桥v1:源Tpid×中文名锚→快照player_id(feature-mining票08)",
    )
    tm_bridge.add_argument(
        "--corpus-root", default="", help="语料树根(缺省 Settings.corpus_root;只读)"
    )
    tm_bridge.add_argument(
        "--db", default="", help="研究库路径(缺省 Settings.research_db_path)"
    )
    tm_bridge.add_argument(
        "--samples", type=int, default=10, help="输出锚核对样例行数(默认 10)"
    )
    sub.add_parser(
        "srct-tenure-silver",
        help="源T任期/队籍silver两表重建(mining-loop票09;语料→v61,幂等)",
    )
    tenure_recon = sub.add_parser(
        "srct-tenure-reconcile",
        help="源T×TM任期两源对账(mining-loop票09;只读,报告不硬配)",
    )
    tenure_recon.add_argument(
        "--db-path",
        default=None,
        help="TM侧库路径覆盖(缺省settings.db_path;只读URI打开)",
    )
    tenure_replay = sub.add_parser(
        "srct-tenure-replay",
        help=("教练面映射率内存重放(mining-loop票11;只读,hist窗→双侧/任一侧率)"),
    )
    tenure_replay.add_argument(
        "--db-path",
        default=None,
        help="hist侧库路径覆盖(缺省settings.db_path;只读URI打开)",
    )
    tenure_replay.add_argument(
        "--season-from",
        default=srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[0],
        help=f"hist起始季码(默认{srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[0]}=S7搜索窗)",
    )
    tenure_replay.add_argument(
        "--season-to",
        default=srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[1],
        help=f"hist结束季码(默认{srct_tenure_reconcile.REPLAY_DEFAULT_WINDOW[1]}=S7搜索窗)",
    )
    tenure_replay.add_argument(
        "--competitions",
        nargs="*",
        default=["E0", "E1"],
        help="fd联赛域(默认E0 E1=GB双联赛)",
    )
    sub.add_parser(
        "prematch-standings",
        help="赛前积分榜派生面重建(edge-deep票12/E-48 H13;构造性PIT,幂等)",
    )
    decade_parser = sub.add_parser(
        "decade-context",
        help="十年as-of四件套重建(feature-mining票07;榜/轮/密集度/赛程,研究库,幂等)",
    )
    decade_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省settings.research_db_path;worktree本地新建即隔离)",
    )
    decade_parser.add_argument(
        "--crosscheck",
        action="store_true",
        help="追加与主库prematch_standings 2023+段交叉对账偏差账(主库只读)",
    )
    decade_parser.add_argument(
        "--main-db",
        default="",
        help="对账主库路径(缺省settings.db_path;只读)",
    )
    sub.add_parser(
        "six-axes-derive",
        help="六轴②阵型族条件面+④底蕴硬层重建(vision-build票09;幂等)",
    )
    sub.add_parser(
        "six-axes-report",
        help="六轴只读报告(票09验收:②覆盖英超/英冠切片+④派生现态)",
    )
    sub.add_parser(
        "mapping-sync",
        help="跨源映射同步:sid 链+kickoff 校准+别名补源(含 srct_en 英文活水与普查)",
    )
    sub.add_parser(
        "mapping-audit",
        help="映射审计:分桶未映射/歧义率+起步门(票 77)",
    )
    idaudit = sub.add_parser(
        "identity-audit",
        help="存量身份复核(续修批 1):逐链判定+srct 别名出证+影响读口",
    )
    idaudit.add_argument(
        "--apply", action="store_true", help="先全量重解析+独立结算核验(写链面)"
    )
    idaudit.add_argument("--out", help="完整报告落盘路径(JSON)")
    sub.add_parser(
        "identity-closure",
        help="七日结案窗读数(续修批 3):连续绿日/周末覆盖/生命周期/重起日",
    )
    breplay = sub.add_parser(
        "baseline-replay-audit",
        help="冻结基准逐条重放(只读):同一锚在记录/源时钟/原件信封各版本下的值",
    )
    breplay.add_argument("--business-date", help="只看这个业务日(如 2026-11-28)")
    breplay.add_argument("--anchor-label", help="只看这个锚(12:30/16:30/21:00)")
    breplay.add_argument(
        "--by-day",
        action="store_true",
        help="按业务日分批跑完缩域内的全部冻结行(控内存;进度逐批写 stderr)",
    )
    breplay.add_argument(
        "--db", default="", help="运行库路径(给绝对路径;缺省 Settings.db_path)"
    )
    breplay.add_argument("--out", help="完整报告落盘路径(JSON)")
    breplay.add_argument("--quiet", action="store_true", help="只出汇总,不逐条列")
    impact = sub.add_parser(
        "identity-impact",
        help="错链已传播的逐条定位(只读):旧链有效窗内可能引用它的下游事实",
    )
    impact.add_argument("--sid", help="旧版本指向这个源T sid 的全部链版本终点")
    impact.add_argument("--fixture-id", type=int, help="只看这一场竞彩场次")
    impact.add_argument("--official-id", help="体彩官方 MatchCode → 竞彩场次")
    impact.add_argument("--from", dest="record_from", help="终点事件记录时刻下界(ISO)")
    impact.add_argument(
        "--to", dest="record_to", help="终点事件记录时刻上界(ISO, 开区间)"
    )
    impact.add_argument(
        "--db", default="", help="运行库路径(给绝对路径;缺省 Settings.db_path)"
    )
    impact.add_argument(
        "--research-db",
        default="",
        help="研究库路径(给绝对路径;缺省 Settings.research_db_path)",
    )
    impact.add_argument("--out", help="完整报告落盘路径(JSON)")
    impact.add_argument("--quiet", action="store_true", help="只出汇总,不逐条列")
    core15 = sub.add_parser(
        "core15-coverage-audit",
        help="15 项赛事硬验收审计(只读):赛历母体×源T 赛前欧赔×官方 ID 同场确认",
    )
    core15.add_argument("--out", help="完整报告含逐键去向落盘路径(JSON)")
    core15.add_argument(
        "--skip-raw", action="store_true", help="不重解析归档日页(不扫非完赛成员)"
    )
    dpt = sub.add_parser(
        "draw-results-publish-time",
        help="DrawResult 源发布时刻证据提取(票 05;只读试跑):各来源可取数与精度分布",
    )
    dpt.add_argument("--out", help="完整报告含逐键拟回填值落盘路径(JSON)")
    held = sub.add_parser(
        "srct-held-classify",
        help="已持有项逐键分类(票 04;只读):转正/未解析/有冲突/只适合赛后/缺原件",
    )
    held.add_argument(
        "--out-dir", required=True, help="汇总 json、逐键 jsonl、缺原件 jsonl 落此目录"
    )
    swm = sub.add_parser(
        "standings-watermark",
        help="逐联赛积分榜水位(票 04;只读):应有/现有/仍缺及原因",
    )
    swm.add_argument("--out", help="报告落盘路径(JSON)")
    odiff = sub.add_parser(
        "srct-odds-silver-diff",
        help="两层语料前后差分(票 04;只读):--layer odds|gold|elo",
    )
    odiff.add_argument("--layer", default="odds", choices=list(corpus_diff.LAYERS))
    odiff.add_argument("--before", required=True, help="重算前的数据集目录")
    odiff.add_argument("--after", required=True, help="重算后的数据集目录")
    odiff.add_argument(
        "--out",
        required=True,
        help="汇总落盘路径(JSON，建议绝对路径)；逐 sid/键明细另落同名 .detail.jsonl",
    )
    odiff.add_argument(
        "--chunk-sids",
        type=int,
        default=corpus_diff.DEFAULT_CHUNK_SIDS,
        help="行级差分每块的 sid 数(odds 层)",
    )
    census = sub.add_parser(
        "srct-endpoint-census",
        help="单项赛事端点盘点(票 05;只读):亚盘/大小/技统/xG 的声明→原件→bronze→银层",
    )
    census.add_argument("--competition", required=True, help="赛事规范名(如 瑞超)")
    census.add_argument(
        "--out", required=True, help="汇总 json 落盘路径(逐 sid 另落同名 jsonl)"
    )
    census.add_argument(
        "--expected-missing",
        type=int,
        help="规格冻结的每端点缺项数(给了才做对账，如瑞超 2631)",
    )
    dpt.add_argument(
        "--apply",
        action="store_true",
        help="带上才回填发布时刻/精度/证据引用三列元数据(事实列不动)",
    )
    otime = sub.add_parser(
        "srct-odds-time-audit",
        help="源T 欧赔时点审计(只读):距开球异常远的变价事件与下游暴露面",
    )
    otime.add_argument(
        "--min-days",
        type=int,
        default=DEFAULT_MIN_DAYS,
        help="距开球天数阈值",
    )
    otime.add_argument("--replay", action="store_true", help="再按当前转换重放这些 sid")
    otime.add_argument("--out", help="完整报告落盘路径(JSON)")
    jmenu = sub.add_parser(
        "jc-menu", help="同锚菜单(只读):--fixture-id 或 --match-id 配 --anchor"
    )
    jmenu.add_argument("--fixture-id", type=int, help="运行面场次(前向归档回放)")
    jmenu.add_argument("--match-id", help="官方 matchId(历史 Silver 源时钟)")
    jmenu.add_argument("--anchor", help="锚时刻(ISO;北京时间写 +08:00)")
    jmenu.add_argument(
        "--anchor-ms", type=int, help="锚时刻(epoch 毫秒;优先于 --anchor)"
    )
    jmenu.add_argument("--out", help="完整菜单落盘路径(JSON)")
    jbase = sub.add_parser(
        "jc-menu-baseline", help="同拍完整菜单基线(只读):名义停售锚回放"
    )
    jbase.add_argument(
        "--window-minutes",
        type=int,
        default=menu_baseline.DEFAULT_WINDOW_MS // 60_000,
        help="锚前窗口(分钟)",
    )
    jbase.add_argument("--fixture-id", type=int, action="append", help="只看这些场次")
    jbase.add_argument(
        "--as-of",
        help="测量时点(ISO;北京时间写 +08:00):晚于它的抓取不算证据",
    )
    jbase.add_argument("--out", help="完整报告含逐场明细落盘路径(JSON)")
    tfunnel = sub.add_parser("ticket-funnel", help="整票逐级减量与税后报告(只读)")
    tfunnel.add_argument(
        "--all-history",
        action="store_true",
        help="全历史逐级减量与复审 69,559 对账(分批;此时不填窗口)",
    )
    tfunnel.add_argument("--from-day", help="窗口起(北京日 YYYY-MM-DD)")
    tfunnel.add_argument("--to-day", help="窗口止(北京日,含)")
    tfunnel.add_argument("--out", required=True, help="报告落盘路径(JSON)")
    tfunnel.add_argument(
        "--no-status-overlay",
        action="store_true",
        help="不叠前向原文的销售证据(纯源时钟口径)",
    )
    jtimeline = sub.add_parser(
        "jc-sale-timeline", help="销售状态时间线(只读):--fixture-id 配 --market"
    )
    jtimeline.add_argument("--fixture-id", type=int, required=True, help="运行面场次")
    jtimeline.add_argument(
        "--market", required=True, help="玩法(had/hhad/ttg/crs/hafu)"
    )
    jtimeline.add_argument("--until", help="测量时点(ISO;之后的抓取不算)")
    jtimeline.add_argument("--out", help="时间线落盘路径(JSON)")
    jcov = sub.add_parser("jc-raw-coverage", help="归档原文覆盖面(只读)")
    jcov.add_argument("--out", help="摘要落盘路径(JSON)")
    orecollect = sub.add_parser(
        "srct-odds-recollect", help="源T 1X2 欧赔定向核取(留痕)"
    )
    orecollect.add_argument(
        "--sids-file", help="每行一个 sid（与 --from-census 二选一）"
    )
    orecollect.add_argument(
        "--from-census",
        help="原件普查产物(JSONL：sid/state 逐行)替代 --sids-file",
    )
    orecollect.add_argument(
        "--classes",
        help="--from-census 的分类名(逗号分隔，如 empty_page,summary_only)",
    )
    orecollect.add_argument("--reason", required=True, help="核取原因(入账)")
    orecollect.add_argument(
        "--apply", action="store_true", help="不带=只列清单不发请求"
    )
    orecollect.add_argument(
        "--request-cap",
        type=int,
        default=srct.NIGHT_REQUEST_CAP,
        help="本次请求上限(超出即让位；缺省同夜班)",
    )
    orecollect.add_argument("--out", help="报告落盘路径(JSON)")
    irecompute = sub.add_parser(
        "identity-recompute",
        help="期末隔离全量复算(续修批 3):快照上强制全量重建+逐ID对账",
    )
    irecompute.add_argument("--out", help="完整报告落盘路径(JSON)")
    idat = sub.add_parser(
        "identity-at",
        help="时点身份查询(续修批 3):按 SaleStop/决策时刻查当时有效链接与可见报价",
    )
    idat.add_argument("--fixture", type=int, help="运行面 fixture_id")
    idat.add_argument("--jc", help="官方 MatchCode")
    idat.add_argument("--at", help="决策时刻(ISO)；缺省=现在")
    irecompute.add_argument(
        "--isolate",
        action="store_true",
        help=" ".join(
            (
                "未对平时把运行面上发布为已确认、复算不再确认的链降回候选(显式运维动作);",
                "复算读的是当下的语料输入,",
                "只在生产 mapping_sync 定拍刚跑完、且没有重建在跑的静默窗内用",
                "(输入在上一拍之后又变了,正确的链也会显示成差异)",
            )
        ),
    )
    cutover = sub.add_parser(
        "cutover-recompute",
        help=" ".join(
            (
                "期末同输入隔离复算(quant-data-repair 票 06;只读):",
                "固定输入指纹,逐键对平身份/价格/决策/回测/训练/漏斗估值成员;",
                "回测重跑期间持有语料桥只读锁(约十余分钟),避开写语料树的定拍",
            )
        ),
    )
    cutover.add_argument(
        "--through", required=True, help="截至日(YYYY-MM-DD;北京时须已结束)"
    )
    cutover.add_argument(
        "--out",
        help="完整报告落盘路径(JSON);缺省落语料树 reports/batch5-observe/"
        + "cutover-{截至日}.json(结案门读这一份)",
    )
    cutover.add_argument(
        "--reference-rerun",
        action="store_true",
        help="观测窗外的生产回测也整跑一次作参考(约占十余分钟语料桥只读锁;"
        + "结果只进 out_of_window 参考分布,不进判定)",
    )
    cutover.add_argument(
        "--work-dir",
        help="隔离重跑临时文件(研究库备份/重训工件/成员清单)的父目录;"
        + "缺省系统临时目录;用完即删",
    )
