"""GoalX CLI parser registration group: parser_core."""

from __future__ import annotations

import argparse

from goalx_backend import (
    ops_deploy,
)
from goalx_backend.cli.ops import _add_migrate_storage_v2_args
from goalx_backend.data import (
    jc_srct_identity,
)
from goalx_backend.evaluation import backtest as bt
from goalx_backend.modelling.calibration import CALIBRATION_KINDS
from goalx_backend.modelling.dc_model import TIER1_COMPETITIONS
from goalx_backend.modelling.fusion import FUSION_MODES
from goalx_backend.modelling.residual_layer import RESIDUAL_MODES


def register_parser_core(  # noqa: PLR0915
    sub: argparse._SubParsersAction[argparse.ArgumentParser],
) -> None:
    """Register this group of CLI subcommands onto ``sub``."""
    """CLI 参数。"""
    sub.add_parser("migrate", help="执行 schema 迁移")
    sub.add_parser("ingest-jingcai", help="手动拉一次竞彩快照")
    sub.add_parser(
        "reprocess-sporttery",
        help="重解析 sporttery 原始证据入库(票 38 存量单固修正,幂等)",
    )
    sub.add_parser("ingest-odds", help="手动拉一次欧赔(走 credit 护栏)")
    sub.add_parser(
        "propline-capture", help="手动拉一次 PropLine 快照(备用源重启入口,票 06)"
    )
    sub.add_parser("ingest-hist", help="导入五大三季历史底座")
    sub.add_parser("audit-ledger", help="只读核查旧账与更正历史")
    ledger_digest_parser = sub.add_parser(
        "ledger-digest",
        help="「当前有效裁决」digest 渲染(edge-iterate 票 03:陈旧门 fail-loud)",
    )
    ledger_digest_parser.add_argument(
        "--check",
        action="store_true",
        help="只跑陈旧/指针门校验,不写 digest",
    )
    ledger_digest_parser.add_argument(
        "--allow-stale",
        action="store_true",
        help="陈旧时仍输出草稿到 stdout(不写盘),仅供检查",
    )
    sub.add_parser("settle", help="手动结算批跑")
    sub.add_parser(
        "sync-draw-results",
        help="手动跑一次赛果自动同步(官方源,票 44)",
    )
    sub.add_parser(
        "official-reconcile",
        help="赛果日终审计+清单报告(源D+openfootball,票 44)",
    )
    train = sub.add_parser("train-models", help="训练五大 DC 模型(票 26)")
    train.add_argument(
        "--competitions",
        nargs="*",
        default=list(TIER1_COMPETITIONS),
        help="fd 联赛代码(默认五大,可加 N1 荷甲)",
    )
    train.add_argument(
        "--half-life", type=float, default=365.0, help="时间衰减半衰期(天)"
    )
    train.add_argument(
        "--bootstrap", type=int, default=50, help="bootstrap 重采样数(0 关闭)"
    )
    forecast = sub.add_parser("forecast", help="生成一个业务日的 ML Forecast(票 27)")
    forecast.add_argument("--date", help="业务日 YYYY-MM-DD(默认今天,北京时间)")
    sub.add_parser("align-report", help="hist 队名对齐覆盖率报告(票 25)")
    sub.add_parser(
        "accuracy-score",
        help="前瞻准确率评分(已结算ML覆盖场,幂等,auto-paper票02)",
    )
    alias = sub.add_parser("set-alias", help="人工覆盖球队别名(票 25)")
    alias.add_argument("team", help="canonical 球队名(中文)")
    alias.add_argument("alias", help="外部别名(如 fd 英文名)")
    backtest = sub.add_parser(
        "backtest", help="跑一次十年回测(gold 消费,walk-forward,票 13)"
    )
    sub.add_parser(
        "research-backfill",
        help="运行面库 backtest 历史一次性搬入研究库(票 07②,幂等)",
    )
    backtest.add_argument("--label", default="manual", help="run 标签")
    backtest.add_argument(
        "--haircut",
        type=float,
        default=None,
        help="auto=校准值(不足回落默认) 或直接给数值(如 0.10)；缺省=auto",
    )
    backtest.add_argument(
        "--competitions",
        nargs="*",
        default=list(bt.DECADE_COMPETITIONS),
        help="fd 联赛代码(缺省=11 重叠联赛全量)",
    )
    backtest.add_argument(
        "--start",
        default=bt.DECADE_START,
        help="窗口起点(北京墙钟日,含端点;此前场次只进训练池)",
    )
    backtest.add_argument(
        "--end",
        default=None,
        help="窗口终点(北京墙钟日,含端点;缺省=数据尾)",
    )
    backtest.add_argument("--no-parlay", action="store_true", help="关闭 2串1 模拟")
    backtest.add_argument(
        "--markets",
        nargs="*",
        default=["had", "hhad", "ttg"],
        help="下注玩法(2026-10-10 解锁裁决后缺省三玩法)",
    )
    backtest.add_argument(
        "--min-train",
        type=int,
        default=100,
        help="每周最小训练样本",
    )
    backtest.add_argument(
        "--fair-source",
        choices=("auto", "psc", "avgc"),
        default="auto",
        help="公允基准来源: auto=时代感知正典链; psc/avgc=只用该源(票 34)",
    )
    backtest.add_argument(
        "--bet-filter",
        choices=list(bt.VALID_BET_FILTERS),
        default="off",
        help="下注过滤(票 04):off=缺省;buckets=错价桶门控;random=同接受率安慰剂",
    )
    backtest.add_argument(
        "--model",
        choices=list(bt.VALID_MODELS),
        default="dc",
        help="模型线(票 02):dc=缺省 Dixon-Coles;gbm=lightgbm had-only",
    )
    backtest.add_argument(
        "--gbm-tuning",
        choices=list(bt.VALID_GBM_TUNINGS),
        default="off",
        help=(
            "GBM 调参(method-audit 票 08):off=缺省不调参;"
            "grid=prereg 冻结 9 格小网格+窗内验证 early stopping(仅 model=gbm)"
        ),
    )
    backtest.add_argument(
        "--calibration",
        choices=list(CALIBRATION_KINDS),
        default="off",
        help="校准层(票 01):off=缺省不变;temperature/isotonic=按联赛walk-forward",
    )
    backtest.add_argument(
        "--calibration-min-samples",
        type=int,
        default=200,
        help="校准冷启动阈值(联赛内历史不足即透传)",
    )
    backtest.add_argument(
        "--calibration-window",
        type=int,
        default=1000,
        help="校准拟合尾随窗样本数(0=全历史)",
    )
    backtest.add_argument(
        "--fusion",
        choices=list(FUSION_MODES),
        default="off",
        help="市场融合层(票 02):off=缺省不变;global/era=α 尾随窗网格学习",
    )
    backtest.add_argument(
        "--fusion-min-samples",
        type=int,
        default=200,
        help="融合冷启动阈值(联赛内历史不足即不融合)",
    )
    backtest.add_argument(
        "--fusion-window",
        type=int,
        default=1000,
        help="α 学习尾随窗样本数(0=全历史)",
    )
    backtest.add_argument(
        "--residual",
        choices=list(RESIDUAL_MODES),
        default="off",
        help="判别层(票 03):off=缺省不变;on=错价桶特征残差调整;"
        + "placebo=特征错位安慰剂对照",
    )
    backtest.add_argument(
        "--residual-min-samples",
        type=int,
        default=300,
        help="判别层冷启动阈值(联赛内历史不足即透传)",
    )
    backtest.add_argument(
        "--residual-window",
        type=int,
        default=1000,
        help="判别层拟合尾随窗样本数(0=全历史)",
    )
    sub.add_parser("baseline-compare", help="基准分期质检+psc/avgc 对照新 run(票 34)")
    guardrail = sub.add_parser(
        "guardrail-report",
        help="护栏十年复验(票 18:触发面+被拦结局,只描述不改参数)",
    )
    guardrail.add_argument(
        "--haircut",
        type=float,
        default=0.10,
        help="护栏阈值用的 haircut(与引擎 run 同值复验;默认 0.10)",
    )
    sub.add_parser(
        "haircut-decade",
        help="haircut 十年重估(票 17:JC SP×gold 收盘,sp-close:* 行,引擎默认不动)",
    )
    sub.add_parser(
        "market-lambda-report",
        help="market-λ 联合反推 P1(票 16:1X2+OU 联合 vs 单反推,不接引擎)",
    )
    sub.add_parser(
        "unlock-report",
        help="hhad/ttg 解锁判定报告(票 15:真实线 vs 反推,分era×联赛,不改动引擎)",
    )
    decade_skill_parser = sub.add_parser(
        "decade-skill-report",
        help="十年分时代技能报告(票 19:era×联赛×玩法,预测面+下注面)",
    )
    decade_skill_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;冒烟 run 会顶替同名报告,"
        + "十年报告建议显式指定 run-id)",
    )
    clv_decade_parser = sub.add_parser(
        "clv-decade-report",
        help="CLV 十年仪表盘(票 20:结构校验+早锁价值+线漂移,观察性)",
    )
    clv_decade_parser.add_argument(
        "--run-id",
        type=int,
        default=None,
        help="目标 run(缺省=最新 done run;十年报告建议显式指定)",
    )
    book_close_parser = sub.add_parser(
        "book-close-align",
        help="书商×每场收盘对齐件物化(fm 票 05:研究库面,增量+覆盖率账)",
    )
    book_close_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path;worktree 跑传本地路径)",
    )
    book_close_parser.add_argument(
        "--full", action="store_true", help="全量重建(缺省按水位增量)"
    )
    book_close_parser.add_argument(
        "--coverage-only",
        action="store_true",
        help="跳物化只出 top-8×14 联赛覆盖率账",
    )
    jc_srct_parser = sub.add_parser(
        "jc-srct-identity",
        help="JC SP↔源T sid 历史身份对齐件(fm 票 06:研究库面,增量+对齐率账)",
    )
    jc_srct_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path;worktree 跑传本地路径)",
    )
    jc_srct_parser.add_argument(
        "--full",
        action="store_true",
        help="全量重建(缺省输入指纹不变则零动作)",
    )
    jc_srct_parser.add_argument(
        "--account-only",
        action="store_true",
        help="跳物化只出按季对齐率账",
    )
    stoploss_parser = sub.add_parser(
        "srct-stoploss-report",
        help="批0止损对账:排除名单/解绑/错价逐项账/读口守卫/基线分母复核(srct-identity-repair)",
    )
    stoploss_parser.add_argument(
        "--baseline",
        default="",
        help="逐ID基线底稿路径(缺省不复核分母)",
    )
    stoploss_parser.add_argument(
        "--bridge-db",
        default="",
        help="桥研究库路径(缺省不对账桥面)",
    )
    freeze_parser = sub.add_parser(
        "srct-freeze-baseline",
        help="批0冻结:完整桥表+源T维表+manifest 落证据目录(srct-identity-repair)",
    )
    freeze_parser.add_argument(
        "--out",
        required=True,
        help="证据输出目录(板内 evidence/)",
    )
    freeze_parser.add_argument(
        "--bridge-db",
        default="",
        help="桥研究库路径(缺省 settings.research_db_path)",
    )
    sub.add_parser(
        "srct-day-catalog",
        help="批1全赛事日页目录 day_catalog 重物化(srct-identity-repair:无scope过滤)",
    )
    reconcile_parser = sub.add_parser(
        "srct-identity-reconcile",
        help="批1 v2目录身份面物化+全官方ID对平报告(srct-identity-repair)",
    )
    reconcile_parser.add_argument(
        "--baseline",
        default="",
        help="批0冻结逐ID底稿 jsonl.gz(缺省跳过新旧对照段)",
    )
    reconcile_parser.add_argument(
        "--db",
        default="",
        help="研究库路径(缺省 settings.research_db_path)",
    )
    reconcile_parser.add_argument(
        "--out",
        default="",
        help="报告 JSON 落盘路径(附 .detail.jsonl.gz 逐ID明细;缺省仅 stdout)",
    )
    reconcile_parser.add_argument(
        "--full",
        action="store_true",
        help="绕过输入指纹强制全量重建",
    )
    reconcile_parser.add_argument(
        "--league-free-census",
        default="",
        help="高风险官方ID普查JSONL落盘路径(一行一ID;计数入报告;缺省不出)",
    )
    alerts_parser = sub.add_parser(
        "ops-alert-check",
        help="W0-2: 常开单机健康巡检与 macOS/SMTP 双通道去重告警",
    )
    ops_parser = sub.add_parser(
        "ops",
        help=(
            "D-5/D-6: 运维命令组（deploy-macos / migrate-storage-v2 / "
            "backup-core / restore-core / verify-backup）"
        ),
    )
    ops_sub = ops_parser.add_subparsers(dest="ops_command", required=True)
    deploy_parser = ops_sub.add_parser(
        "deploy-macos",
        help="D-5: 单进程 Granian+APScheduler macOS LaunchAgent 预检/安装/卸载",
    )
    deploy_parser.add_argument(
        "--mode",
        choices=("precheck", "install", "uninstall"),
        default="precheck",
    )
    deploy_parser.add_argument(
        "--plist-path",
        default=str(ops_deploy.DEFAULT_LAUNCHAGENT_PLIST),
    )
    deploy_parser.add_argument("--host", default="127.0.0.1")
    deploy_parser.add_argument("--port", type=int, default=8000)
    deploy_parser.add_argument("--log-dir", default=None)
    deploy_parser.add_argument("--db-path", default=None)
    deploy_parser.add_argument("--research-db-path", default=None)
    deploy_parser.add_argument(
        "--storage-mode", choices=("auto", "legacy", "v2"), default=None
    )
    deploy_parser.add_argument("--only", default=None)
    deploy_parser.add_argument("--web-dist", default=None)
    deploy_parser.add_argument("--load", action="store_true")
    deploy_parser.add_argument("--yes", action="store_true")
    migrate_top_parser = sub.add_parser(
        "migrate-storage-v2",
        help="D-6: 停服迁移旧三库至五域三纯净 STRICT SQLite 基线",
    )
    _add_migrate_storage_v2_args(migrate_top_parser)
    ops_migrate_parser = ops_sub.add_parser(
        "migrate-storage-v2",
        help="D-6: 停服迁移旧三库至五域三纯净 STRICT SQLite 基线",
    )
    _add_migrate_storage_v2_args(ops_migrate_parser)
    ops_relocate_rag = ops_sub.add_parser(
        "relocate-rag-embeddings",
        help="停服低峰值迁出 rag_embeddings 至 catalog 并压缩 workstation",
    )
    ops_relocate_rag.add_argument("--state-root", default=None)
    relocate_mode = ops_relocate_rag.add_mutually_exclusive_group()
    relocate_mode.add_argument(
        "--dry-run", action="store_true", help="仅检查并输出迁出计划"
    )
    relocate_mode.add_argument(
        "--yes", action="store_true", help="确认停服执行低峰值迁出"
    )
    backup_parser = ops_sub.add_parser(
        "backup-core",
        help="D-6: 执行 SQLite Online Backup API + SHA-256 + GFS 热备",
    )
    backup_parser.add_argument("--profile", choices=("core", "full"), default="core")
    backup_parser.add_argument("--state-root", default=None)
    backup_parser.add_argument("--dest", default=None)
    backup_parser.add_argument("--dbs", default=None)
    backup_parser.add_argument("--max-dir-bytes", type=int, default=None)
    backup_parser.add_argument("--min-free-bytes", type=int, default=None)
    backup_parser.add_argument("--force", action="store_true")
    restore_parser = ops_sub.add_parser(
        "restore-core",
        help="D-6: 校验并安全恢复热备归档（活跃锁 fail-closed）",
    )
    restore_parser.add_argument("--archive", required=True)
    restore_parser.add_argument("--state-root", default=None)
    restore_parser.add_argument("--dbs", default=None)
    verify_parser = ops_sub.add_parser(
        "verify-backup",
        help="D-6: 校验热备归档或单库 SQLite 完整性",
    )
    verify_target = verify_parser.add_mutually_exclusive_group(required=True)
    verify_target.add_argument("--archive", default=None)
    verify_target.add_argument("--database", default=None)
    alerts_parser.add_argument(
        "--dry-run", action="store_true", help="只检查并打印，不发通知不落账"
    )
    alerts_parser.add_argument(
        "--anchor-coverage",
        type=float,
        default=None,
        help="当日在售尖锐锚覆盖率 [0, 1]（不传则该项保持未评估，不触发误恢复）",
    )
    alerts_parser.add_argument(
        "--json", action="store_true", dest="as_json", help="输出 JSON 报告"
    )
    dispositions_parser = sub.add_parser(
        "srct-identity-dispositions",
        help="票02第三批:研究目录非strict官方ID逐项处置+15项阶段归属复核(只读)",
    )
    dispositions_parser.add_argument(
        "--db", required=True, help="研究库路径(只读打开,不迁移)"
    )
    dispositions_parser.add_argument(
        "--out", required=True, help="处置 JSONL 落盘路径(一行一ID)"
    )
    dispositions_parser.add_argument(
        "--day-catalog-parquet",
        default="",
        help="源T 日页目录 parquet(内存视图;缺省开语料桥只读)",
    )
    dispositions_parser.add_argument(
        "--corpus-root",
        default="",
        help="语料树根(读竞彩 bronze 官方终态;缺省 settings)",
    )
    dispositions_parser.add_argument(
        "--no-official",
        action="store_true",
        help="不读竞彩 bronze(不判无效/取消、不核结算比分)",
    )
    dispositions_parser.add_argument(
        "--phase-review", default="", help="阶段归属复核 JSONL 落盘路径(缺省不出)"
    )
    dispositions_parser.add_argument(
        "--summary", default="", help="计数 JSON 落盘路径(缺省仅 stdout)"
    )
    dispositions_parser.add_argument(
        "--as-of", default="", help="待源窗基准日 YYYY-MM-DD(缺省取面的最近构建日)"
    )
    restore_parser = sub.add_parser(
        "srct-restore-audit",
        help="批4恢复对账:五玩法/首发/Elo/Understat四面只读复算(srct-identity-repair)",
    )
    restore_parser.add_argument(
        "--out", default="", help="证据 JSON 落盘路径(缺省仅 stdout)"
    )
    adjudicate_parser = sub.add_parser(
        "identity-adjudicate",
        help="批5人工裁决通道:--queue 待裁队列/落账须 --apply(append-only)",
    )
    adjudicate_parser.add_argument(
        "--db", default="", help="研究库路径(缺省 settings.research_db_path)"
    )
    adjudicate_parser.add_argument(
        "--queue", action="store_true", help="只出待裁队列(默认行为的显式位)"
    )
    adjudicate_parser.add_argument(
        "--subject", default="", help="裁决对象键(jc_match_id 等)"
    )
    adjudicate_parser.add_argument(
        "--kind",
        default="",
        choices=list(jc_srct_identity.ADJUDICATION_KINDS),
        help="裁决族",
    )
    adjudicate_parser.add_argument(
        "--decision",
        default="",
        choices=list(jc_srct_identity.ADJUDICATION_DECISIONS),
        help="裁定",
    )
    adjudicate_parser.add_argument("--sid", default="", help="force_link 目标 sid")
    adjudicate_parser.add_argument("--reason", default="", help="裁定理由(必填)")
    adjudicate_parser.add_argument("--evidence", default="", help="证据引用(必填)")
    adjudicate_parser.add_argument("--by", default="", help="裁决人(必填)")
    adjudicate_parser.add_argument(
        "--supersedes", type=int, default=None, help="修订旧行 id(append-only 修订链)"
    )
    adjudicate_parser.add_argument(
        "--apply", action="store_true", help="显式落账(不带则拒绝写)"
    )
    variant_parser = sub.add_parser(
        "identity-variant",
        help="手动名变体通道(v10):--list 全表/落账须 --apply(append-only)",
    )
    variant_parser.add_argument(
        "--db", default="", help="研究库路径(缺省 settings.research_db_path)"
    )
    variant_parser.add_argument(
        "--list", action="store_true", help="列出全部变体行(默认行为的显式位)"
    )
    variant_parser.add_argument("--jc", default="", help="JC 侧名(必填)")
    variant_parser.add_argument("--srct", default="", help="源T 侧名(必填)")
    variant_parser.add_argument("--evidence", default="", help="证据引用(必填)")
    variant_parser.add_argument("--by", default="", help="裁决人(必填)")
    variant_parser.add_argument("--note", default="", help="注记(可选)")
    variant_parser.add_argument(
        "--apply", action="store_true", help="显式落账(不带则拒绝写)"
    )
    verify_bind_parser = sub.add_parser(
        "propline-verify-bind",
        help="批1 PropLine事件双侧重验+显式绑定(srct-identity-repair;--apply才落库)",
    )
    verify_bind_parser.add_argument("--by", default="", help="裁决人（--apply 必填）")
    verify_bind_parser.add_argument(
        "--evidence", default="", help="双方独立证据来源（--apply 必填）"
    )
    verify_bind_parser.add_argument("--fixture", required=True, help="fixtures.id")
    verify_bind_parser.add_argument("--event", required=True, help="PropLine event_id")
    verify_bind_parser.add_argument(
        "--apply",
        action="store_true",
        help="验证通过后执行绑定(缺省 dry-run)",
    )
