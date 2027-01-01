"""GoalX CLI parser registration group: parser_corpus."""

from __future__ import annotations

import argparse
from pathlib import Path

from goalx_backend import (
    datasets,
)
from goalx_backend.betting import versioning
from goalx_backend.data.ingest import (
    archive538,
    news_pit,
    srct,
)
from goalx_backend.evaluation import (
    contraction,
    edge_scan,
    hypothesis_registry,
)


def register_parser_corpus(  # noqa: PLR0915
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register this group of CLI subcommands onto ``sub``."""
    xgcmp = sub.add_parser(
        "xg-compare", help="xG 融合实证对比报告(票 45;语料先 understat-sync)"
    )
    xgcmp.add_argument("--seasons", nargs="+", required=True, help="目标赛季起始年")
    xgcmp.add_argument(
        "--leagues", nargs="*", default=[], help="understat slug(默认五大)"
    )
    xgcmp.add_argument(
        "--train-seasons", type=int, default=3, help="训练窗赛季数(默认 3)"
    )
    xgcmp.add_argument(
        "--shrink-k", nargs="*", default=["6"], help="收缩先验 k 值列表(默认 6)"
    )
    pbo_parser = sub.add_parser(
        "pbo-feasibility",
        help="CSCV-PBO 可行性核验(票 33;试验账只读,verdict JSON)",
    )
    pbo_parser.add_argument(
        "--ledger", required=True, help="EM 试验账 CSV 路径(轮 1 冻结档)"
    )
    corpus = sub.add_parser(
        "corpus-report", help="十年语料报表(票 46;完整性+可选交叉验证)"
    )
    corpus.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    corpus.add_argument(
        "--cross-check",
        action="store_true",
        help="附 openfootball 比分对 fdhist 交叉验证(拉重叠联赛赛季文件)",
    )
    backfill = sub.add_parser(
        "pool-backfill",
        help="彩池历史彩果回填(票68;官方V2逐期倒查,已有官方面跳过)",
    )
    backfill.add_argument("--periods", type=int, default=20, help="回溯期数(默认 20)")
    replay = sub.add_parser(
        "pool-replay-report",
        help="彩池v2搏冷十年复验报告(票 51;冷门EV分布/分期/早期镜,只读)",
    )
    replay.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    drift = sub.add_parser(
        "drift-replay-report",
        help="开→收漂移复验报告(票 54;早锁vs等待/价值蒸发/实测ROI,只读)",
    )
    drift.add_argument("--seasons", nargs="*", help="fd 季键(默认 1617..2627)")
    srct_collect = sub.add_parser(
        "srct-collect",
        help="源T轨迹语料按日采集(票55切片11;端点模板须进本地.env,断点可续)",
    )
    srct_collect.add_argument("--date", required=True, help="业务日 YYYY-MM-DD")
    srct_results_parser = sub.add_parser(
        "srct-results",
        help="源T日页赛果物化+覆盖差集报告(票76;零新请求,--coverage-only只读)",
    )
    srct_results_parser.add_argument(
        "--coverage-only",
        action="store_true",
        help="只出竞彩待出×源T覆盖差集报告,不落事实",
    )
    sub.add_parser(
        "elo-build",
        help="自算Elo全量重算+silver物化(票78;fd热身+配对桥+语料折叠,幂等)",
    )
    sub.add_parser(
        "multiline-bounds-report",
        help="OU 端点敏感性分析+AH 联合一致性(measure-10:B线可行性,抽样口径)",
    )
    sub.add_parser(
        "frozen-reconcile",
        help="冻结决策对账批跑(measure-01:结算+收盘回填,已结算缺收盘行独立补齐,幂等)",
    )
    sub.add_parser(
        "funnel-report",
        help="机会漏斗日拍(票04:五级分母+轨一估值;判活=漏斗表最新业务日)",
    ).add_argument(
        "--as-of",
        type=str,
        default=None,
        help="冻结时点 ISO(缺省=当前时刻;重放历史日拍用)",
    )
    sub.add_parser(
        "freshness-shadow-day",
        help="新鲜度双口径影子日拍(票08:五时钟+规则/观测双结论,仅记录不改规则)",
    ).add_argument(
        "--date",
        type=str,
        default=None,
        help="业务日 北京日期(缺省=今天;仅当日/未来日——过去日无冻结回放会销毁原始快照)",
    )
    sub.add_parser(
        "gold-build",
        help="gold特征面全量重算(票03起=market_quote保鲜+gold重建同一实现,幂等)",
    )
    sub.add_parser(
        "srct-silver",
        help="源T silver 重物化+DuckDB 只读桥(票56切片14/16;fixture+xg 幂等重建)",
    )
    gold_diff = sub.add_parser(
        "gold-repair-diff",
        help="批3 Gold重接前后差分(逐sid/滚动/回测输入+understat溯源账,重建后刷桥)",
    )
    gold_diff.add_argument(
        "--out",
        type=str,
        default="",
        help="差分证据 JSON 路径（缺省=板 evidence 目录；'-' 只打印摘要）",
    )
    sub.add_parser(
        "srct-odds",
        help="源T 赔率事件重物化(票56切片15;bookmaker 字典+odds_change_event 幂等重建)",
    )
    sub.add_parser(
        "srct-market",
        help="重物化 market_quote/detail/analysis silver + duckdb 桥（票 64）",
    )
    sub.add_parser(
        "srct-gate",
        help="Phase1 五门报告(票56切片17;三对账+转换完整性+管线健康,JSON/MD 两视图)",
    )
    lineup_backfill = sub.add_parser(
        "srct-backfill-lineup",
        help="E-70死区空starters行raw零网络重解析回补(edge-correct票11;"
        + "缺省dry-run只读对账,--apply写bronze,账目含逐队覆盖行)",
    )
    lineup_backfill.add_argument(
        "--apply",
        action="store_true",
        help="执行写入(缺省dry-run零写入);生产写入走PR+三轴review纪律",
    )
    lineup_backfill.add_argument(
        "--sids",
        nargs="*",
        default=None,
        help="限定sid子集(缺省全目标集=空starters行;与目标集取交)",
    )
    delay_audit = sub.add_parser(
        "delay-audit",
        help="延迟生存率Stage1到达率审计(票07;四层分母+主指标Wilson CI,预注册口径)",
    )
    delay_audit.add_argument(
        "--date-from", required=True, help="回看窗起始日 YYYY-MM-DD(含)"
    )
    delay_audit.add_argument(
        "--date-to", required=True, help="回看窗截止日 YYYY-MM-DD(含)"
    )
    delay_audit.add_argument(
        "--skip-close",
        action="store_true",
        help="跳过收盘面(无语料环境口径冒烟;主指标收盘列如实置空)",
    )
    price_edge = sub.add_parser(
        "price-edge-audit",
        help="价格存活检查点读数(票09;确认价EV中位数+簇bootstrap,预注册口径)",
    )
    price_edge.add_argument(
        "--date-from",
        required=True,
        help="协议窗起始日 YYYY-MM-DD(含;累计销售日门槛自该日起算)",
    )
    price_edge.add_argument(
        "--date-to", required=True, help="读数截止日 YYYY-MM-DD(含)"
    )
    price_edge.add_argument(
        "--no-corpus",
        action="store_true",
        help="不开语料duckdb(参考仅legacy欧赔行可算;冒烟用,生产勿用)",
    )
    rag_embed_parser = sub.add_parser(
        "rag-embed",
        help=(
            "RAG增量嵌入(票06;幂等content_hash跳过;"
            "--namespace lessons|guardian [--limit N];首跑拉模型约0.22GB)"
        ),
    )
    rag_embed_parser.add_argument(
        "--namespace",
        required=True,
        choices=("lessons", "guardian"),
        help="索引命名空间（教训条目/卫报语料）",
    )
    rag_embed_parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="最多嵌 N 条新条目(过滤已嵌后计数,同参重跑可推进分段回填;缺省全量)",
    )
    sub.add_parser(
        "morning-check",
        help="09:05晨检代码化(ingest-orchestration票01/05;31项只读红绿面,任何fail退出1)",
    )
    watchdog_parser = sub.add_parser(
        "watchdog",
        help="serve栈守护手动/演练触发(票15;--probe只读报栈态;定拍*/30在栈内)",
    )
    watchdog_parser.add_argument(
        "--probe",
        action="store_true",
        help="只读：报栈三态与进程清单，不拉起",
    )
    cal_refresh = sub.add_parser(
        "calibration-refresh",
        help="开发集受控滚动重算折外校准工件（不改写生产配置）",
    )
    cal_refresh.add_argument(
        "--samples", type=Path, required=True, help="开发集样本 JSON"
    )
    cal_refresh.add_argument(
        "--output", type=Path, required=True, help="候选签名工件输出路径"
    )
    cal_refresh.add_argument(
        "--touch-id", required=True, help="非空接触登记号 (touch_registration_id)"
    )
    cal_refresh.add_argument(
        "--train-until", required=True, help="训练截止 UTC ISO-8601（严格早于封存窗）"
    )
    cal_refresh.add_argument(
        "--policy-version", default="strict_change_5m", help="准入策略版本"
    )
    cal_refresh.add_argument(
        "--valid-days", type=int, default=60, help="候选工件有效天数"
    )
    cal_refresh.add_argument(
        "--sealed-start", default=None, help="可选覆盖封存窗起点 UTC ISO-8601"
    )
    cal_refresh.add_argument(
        "--report-output",
        type=Path,
        default=None,
        help="ECE/LogLoss 审计报告 JSON 路径",
    )
    cal_refresh.add_argument("--min-matches", type=int, default=1, help="桶最小场次数")
    cal_refresh.add_argument("--min-weeks", type=int, default=1, help="桶最小周数")
    cal_refresh.add_argument("--n-folds", type=int, default=3, help="滚动折数")
    cal_refresh.add_argument(
        "--validated", action="store_true", help="标记已核验（默认未核验候选）"
    )
    news_pit_parser = sub.add_parser(
        "news-pit-beat",
        help="新闻/伤停 PIT 前向夜拍手动触发(票17;定拍面挂 daily-wrap 23:30)",
    )
    news_pit_parser.add_argument(
        "--request-cap",
        type=int,
        default=None,
        help=f"单拍请求上限(默认 {news_pit.BEAT_REQUEST_CAP})",
    )
    sub.add_parser(
        "guardian-status",
        help="卫报双轨报告(autoresearch票17;回填存量清单+增量通道夜拍,只读)",
    )
    edge_parser = sub.add_parser(
        "edge-scan",
        help="探索轨扫描器阵列(autoresearch票01/04;S1校准/S4陈盘/S5滚存,发现台账+周报)",
    )
    edge_parser.add_argument(
        "--scanner",
        choices=("all", *edge_scan.SCANNERS),
        default="all",
        help="单扫描器重跑(默认全部在册)",
    )
    edge_parser.add_argument(
        "--window-end",
        help="观察日 YYYY-MM-DD(默认北京业务日昨日;回填用)",
    )
    edge_parser.add_argument(
        "--face",
        choices=("runtime", "decade"),
        default="runtime",
        help="s1 数据面:运行面滚动窗/研究库十年回放(口径验证)",
    )
    edge_parser.add_argument(
        "--digest",
        action="store_true",
        help="出周报 digest(窗口统计+新台账行+晋升建议,两视图落语料树)",
    )
    edge_parser.add_argument(
        "--mark",
        help="台账状态人裁: scanner,segment,status(promoted|dead)",
    )
    edge_parser.add_argument(
        "--no-corpus",
        action="store_true",
        help="不开语料duckdb(S4 drift记零;冒烟用,生产勿用)",
    )
    repair_parser = sub.add_parser(
        "repair-sale-status",
        help="历史销售态语义修正(票09;旧映射在售误记停售,dry-run默认)",
    )
    repair_parser.add_argument(
        "--apply",
        action="store_true",
        help="实改(前置v32迁移;UPDATE防线触发器摘除后按原文重建)",
    )
    jc_audit_parser = sub.add_parser(
        "jc-audit",
        help="JC audit 面(票67;TTG 按年密度+存档最早年限+官方vs cid1129 对账)",
    )
    jc_audit_parser.add_argument(
        "--date", action="append", help="对账抽样日 YYYY-MM-DD(可多次)"
    )
    jc_audit_parser.add_argument(
        "--probe-archive", action="store_true", help="二分探存档最早年限(~10 请求)"
    )
    jc_audit_parser.add_argument(
        "--pending-sync", action="store_true", help="已采未进 Silver 的官方 ID 逐键清单"
    )
    jc_backfill_parser = sub.add_parser(
        "jc-backfill",
        help="JC 历史回填批(票67;uniform 按日反查→逐场,done 日零成本跳过)",
    )
    jc_backfill_parser.add_argument(
        "--date-to", required=True, help="起始日(新) YYYY-MM-DD"
    )
    jc_backfill_parser.add_argument(
        "--date-from", required=True, help="截止日(旧) YYYY-MM-DD"
    )
    jc_backfill_parser.add_argument(
        "--request-cap", type=int, default=srct.NIGHT_REQUEST_CAP
    )
    jc_backfill_parser.add_argument(
        "--day-cap", type=int, default=None, help="单日 mid 上限(抽样冒烟)"
    )
    jc_silver_parser = sub.add_parser(
        "jc-silver",
        help="jc_sp_change_event silver 重物化(票72;与书商层事件流同构,幂等)",
    )
    jc_silver_parser.add_argument(
        "--allow-degraded-kickoff",
        action="store_true",
        help=(
            "开球覆写降级(语料桥缺席/全集读空)时仍按台账开球构建(缺省拒绝:降级的输入不发布;"
            + "产物_meta.json带kickoff_overrides_degraded自称降级)"
        ),
    )
    jc_collect = sub.add_parser(
        "jc-collect",
        help="竞彩官方SP历史采集(票70;jc provider 独立落,HAD/HHAD/TTG+CRS/HAFU 留档)",
    )
    jc_collect.add_argument(
        "--match-id", action="append", required=True, help="uniform matchId(可多次)"
    )
    archive = sub.add_parser(
        "archive-538",
        help="538 终版档案一次性入库(票56切片16;原档进raw+CorpusScope silver 小表)",
    )
    archive.add_argument(
        "--csv",
        type=Path,
        default=archive538.DEFAULT_CSV_PATH,
        help="原档 CSV 路径(默认 research/21 留档)",
    )
    sub.add_parser(
        "seed-demo", help="写入演示/E2E 种子(只允许隔离库, 拒绝写主库伪造实采)"
    )
    sub.add_parser(
        "e2e-corpus",
        help="生成 corpus 主链 e2e 夹具(四场制式, 只允许隔离库; 票 06)",
    )
    version_register_parser = sub.add_parser(
        "version-register",
        help="策略版本注册(vision票01;三元组幂等落账,人CLI)",
    )
    version_register_parser.add_argument(
        "--estimator", required=True, help="估计器版本标识(dc 工件身份)"
    )
    version_register_parser.add_argument(
        "--calibration", required=True, help="校准口径标识"
    )
    version_register_parser.add_argument(
        "--params", required=True, help="参数指纹(auto_strategy 参数内容寻址)"
    )
    version_register_parser.add_argument(
        "--label", required=True, help="人读标签(如 auto-v2)"
    )
    version_promote_parser = sub.add_parser(
        "version-promote",
        help="策略版本晋升/转移(vision票01;恒人审写transitions,非法转移拒)",
    )
    version_promote_parser.add_argument("--id", type=int, required=True)
    version_promote_parser.add_argument(
        "--to",
        required=True,
        choices=tuple(state.value for state in versioning.StrategyState),
        help="目标状态",
    )
    version_promote_parser.add_argument(
        "--reason", required=True, help="转移理由(落 transitions 审计)"
    )
    quality_gate_parser = sub.add_parser(
        "quality-gate-evaluate",
        help="challenger质量门评估(vision票11;回放窗校准对比,落账+报告)",
    )
    quality_gate_parser.add_argument(
        "--challenger-version", type=int, required=True, help="challenger 策略版本 id"
    )
    quality_gate_parser.add_argument(
        "--champion-run", type=int, required=True, help="champion 回放 run id(研究库)"
    )
    quality_gate_parser.add_argument(
        "--challenger-run",
        type=int,
        required=True,
        help="challenger 回放 run id(研究库)",
    )
    quality_gate_parser.add_argument(
        "--champion-version",
        type=int,
        default=None,
        help="champion 策略版本 id(缺省=当前 live 态版本)",
    )
    hypothesis_mark_parser = sub.add_parser(
        "hypothesis-mark",
        help="假设注册表状态翻转(vision票02;终态恒人审,agent不自动定生死)",
    )
    hypothesis_mark_parser.add_argument(
        "--h-id", required=True, help="假设 id（如 H1）"
    )
    hypothesis_mark_parser.add_argument(
        "--to",
        required=True,
        choices=tuple(state.value for state in hypothesis_registry.HypothesisState),
        help="目标状态（supported|refuted=终态，仅人审）",
    )
    hypothesis_mark_parser.add_argument(
        "--reason", required=True, help="翻转理由(落账审计)"
    )
    contraction_set_parser = sub.add_parser(
        "contraction-set",
        help="收缩级别切换(vision票08;恒人CLI写transitions,相邻一级)",
    )
    contraction_set_parser.add_argument(
        "--level",
        required=True,
        choices=tuple(level.value for level in contraction.ContractionLevel),
        help="目标收缩级别(L0 全速…L4 全停只留漂移监测)",
    )
    contraction_set_parser.add_argument(
        "--reason", required=True, help="切换理由(落账审计)"
    )
    sub.add_parser(
        "contraction-read",
        help="收缩双钟读数+落账(vision票08;首读/月读口,每次读每钟一行观测流水)",
    )
    proposal_register_parser = sub.add_parser(
        "proposal-register",
        help="周批提案人审注册(vision票03;缺省=checklist清单,--proposal-id/--h-id=freeze进注册表)",
    )
    proposal_register_parser.add_argument(
        "proposal_file", help="提案文件路径（周拍 JSON，语料树 reports/proposals/）"
    )
    proposal_register_parser.add_argument(
        "--proposal-id", help="要注册的提案 id（如 P-20261116-01）"
    )
    proposal_register_parser.add_argument(
        "--h-id", help="注册用的假设 id（新 h_id，改预测=新 h_id）"
    )
    proposal_register_parser.add_argument(
        "--family", help="假设族（缺省=h_id；家族复试继承 attempt 计数）"
    )
    quant = sub.add_parser("quant-audit", help="开发接触账、隔离快照与只读盘点")
    reports = quant.add_subparsers(dest="report", required=True)
    intake = reports.add_parser("register", help="导入已接触的隔离资料")
    for path_arg in ("journal", "database", "attempts", "edge", "menu"):
        intake.add_argument("--" + path_arg, type=Path, required=True)
    capacity = reports.add_parser("menu-capacity", help="仅已登记的开发菜单，不读赛果")
    capacity.add_argument("--journal", type=Path, required=True)
    capacity.add_argument("--menu", type=Path, required=True)
    backup_ledger = reports.add_parser("ledger-backup", help="新建接触账的独立副本")
    backup_ledger.add_argument("--journal", type=Path, required=True)
    backup_ledger.add_argument("--out", type=Path, required=True)
    inventory = reports.add_parser("inventory", help="只读存储与资源核验")
    inventory.add_argument("--root", type=Path, required=True)
    inventory.add_argument("--lake", type=Path)
    queue = reports.add_parser("queue", help="隔离历史目录待裁基线")
    queue.add_argument("--database", type=Path, required=True)
    queue.add_argument("--prior", type=Path)
    reopen = reports.add_parser(
        "reopen-gate", help="四重前瞻重开门禁只读核验（不接触留出确认窗）"
    )
    reopen.add_argument("--since-utc", default=None, help="前瞻起算 UTC ISO 时刻")
    reopen.add_argument("--out", type=Path, default=None, help="可选 JSON 报告落盘路径")
    cid177 = reports.add_parser(
        "cid177-diagnosis", help="在售 cid177 尖锐锚五环只读断供诊断"
    )
    cid177.add_argument("--days", type=int, default=3, help="在售前瞻天数（缺省 3）")
    cid177.add_argument("--out", type=Path, default=None, help="可选 JSON 报告落盘路径")
    pricing_confirm_parser = sub.add_parser(
        "pricing-confirm",
        help="开发集同刻定价诊断（严格按证据等级分表，不揭封）",
    )
    pricing_confirm_parser.add_argument(
        "--ledger", type=Path, help="开发接触账，未指定时不读样本"
    )
    pricing_confirm_parser.add_argument(
        "--out", help="输出 JSON 报告路径（缺省打印到 stdout）"
    )
    pricing_confirm_parser.add_argument(
        "--limit", type=int, default=None, help="符合证据的开发样本上限"
    )
    pricing_confirm_parser.add_argument(
        "--source-clock-research",
        action="store_true",
        help="显式启用 B 级源端时钟探索，禁晋级",
    )
    sub.add_parser(
        "venues-extract",
        help="零网络从本地源T detail 归档原件提取球场覆盖报告",
    )
    datasets.add_cli_subparsers(sub)
