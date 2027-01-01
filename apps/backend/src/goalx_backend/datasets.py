"""
定拍数据集注册表（票 02 建，票 03 全量）：一份声明推导 cli/flow/deployment。

新增定拍数据集只摊两处：tasks.py 落任务实现 + 本模块加一条 DatasetSpec——
cli 子命令、Prefect flow、serve deployment、恢复/判死清单（resume_names/
dead_names）、（语料数据集的）checkpoint 表核对全部由声明推导。任务实现
唯一住所仍是 tasks（ADR-0005）：本模块持引用不持实现。

vision-build 票 03 后注册面 = 全部单 cron 定拍数据集（19 条，含两个
判死面 resume=False）；票 04 加 monthly-read（月定拍先例：cron 日-of-
月位 1，每月 1 日 09:35）；票 07 加 shadow-retrain（日拍承载漂移即时+
月度兜底双触发面）成 21 条；
留在 flows.py 手写的非同构形状：组合面（daily-capture/weekly-refresh/
daily-wrap 多 flow 编排）与 draw-results-sync（单 flow 双 deployment 双 cron）。
cli=False 的记录不派生 cli（official-reconcile 的手写 handler 带 pending_manual
告警走查，纯 schedule 面无命令）；checkpoint 表登记是规格核对（corpus_store
单处建表，记录表名交叉断言），不是运行时推导——checkpoint 库 SQL 自持在
corpus_store（ADR-0008）。

ponytail: 记录形状从简（frozen dataclass 元组），不搞插件系统/装饰器注册
魔法；非同构 flow 不硬塞，留在 flows.py 手写。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Protocol

from loguru import logger

from goalx_backend import tasks
from goalx_backend.data.ingest import srct, srct_shift, srct_tenure

_DEPLOYMENT_NAME = "protocol-v1"
_TIMEZONE = "Asia/Shanghai"


@dataclass(frozen=True)
class CliArg:
    """一个 cli 子命令参数（add_argument 的声明式形状；覆盖现有用法，够用即止）。"""

    flag: str
    help: str
    type: Callable[[str], object] | None = None  # int 等（None=flag 型）
    default: object = None
    action: str | None = None  # "store_true" 时 default 恒 False
    nargs: str | None = None  # "*" 等（understat 回填参数形态）
    transform: Callable[[object], object] | None = None  # 解析值 → task 形参值

    def __post_init__(self) -> None:
        """守互斥：nargs 分支不传 type（组合会让 type 被静默丢弃）。"""
        if self.nargs is not None and self.type is not None:
            msg = f"CliArg {self.flag}: nargs 与 type 互斥（transform 做值归一）"
            raise ValueError(msg)

    @property
    def dest(self) -> str:
        """目标属性名（--request-cap → request_cap，同 argparse 官方规则）。"""
        return self.flag.lstrip("-").replace("-", "_")

    def add_to(self, parser: argparse.ArgumentParser) -> None:
        """按声明挂到子 parser（分支直传避开 add_argument 的联合重载）。"""
        if self.action is not None:
            parser.add_argument(self.flag, help=self.help, action=self.action)
        elif self.nargs is not None:
            parser.add_argument(
                self.flag, help=self.help, nargs=self.nargs, default=self.default
            )
        elif self.type is not None:
            parser.add_argument(
                self.flag, help=self.help, type=self.type, default=self.default
            )
        else:
            parser.add_argument(self.flag, help=self.help, default=self.default)


def _tuple_or_none(value: object) -> tuple[str, ...] | None:
    """Nargs 列表 → tuple；空/None 归一 None（understat seasons/leagues 形态）。"""
    if not isinstance(value, Iterable) or isinstance(value, (str, bytes)):
        return None
    items = tuple(str(item) for item in value)
    return items or None


@dataclass(frozen=True)
class ScheduledJob:
    """One cron job declaration served by the embedded APScheduler 3.11 runtime."""

    key: str
    name: str
    job_name: str
    cron: str
    timezone: str
    func: Callable[[], Mapping[str, object]]
    entrypoint: str
    heavy: bool = False
    catchup: bool = True
    catchup_after: tuple[str, ...] = ()


_HEAVY_DATASETS: frozenset[str] = frozenset(
    {
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "gold-rebuild",
        "jc-silver-rebuild",
        "identity-reconcile",
        "shadow-retrain",
        "weekly-agent",
        "fotmob-sync",
    }
)
# PIT intraday/high-frequency observation jobs must NOT stampede on startup/wakeup.
_NO_CATCHUP_DATASETS: frozenset[str] = frozenset(
    {
        "pool-snapshot",
        "odds-anchor-dense",
        "track2-snapshots",
        "anchor-sentinel-capture",
        "srct-shift",
        "srct-pre-salestop-fastlane",
        "polymarket-shadow",
        "fotmob-sync",
        "weather-sync",
    }
)


@dataclass(frozen=True)
class DatasetSpec:
    """一条定拍数据集声明：名字、cron、任务函数、cli 参数、checkpoint 表。"""

    name: str  # 调度键 = 作业名（kebab-case）
    cron: str  # Asia/Shanghai
    task: Callable[..., dict[str, object]]  # 住所是 tasks；此处持引用不持实现
    cli_help: str
    flow_help: str
    cli_command: str | None = None  # 缺省 = name（pool/closing 命令名历史上与键不同）
    cli_args: tuple[CliArg, ...] = ()
    cli_renames: tuple[tuple[str, str], ...] = ()  # cli dest → task 形参名（缺省同名）
    checkpoint_tables: tuple[str, ...] = ()  # 语料 checkpoint 表名（规格核对面）
    cli: bool = True  # False = 不派生 cli（纯 schedule 面/手写 handler 保留）
    resume: bool = True  # False = 默认停用，可显式 --only 注册
    heavy: bool = False  # True = 隔离到有界 spawn 子进程池执行
    catchup: bool = True  # True = 启动/唤醒对比水位补跑
    catchup_after: tuple[str, ...] = ()  # 拓扑补跑前置作业键

    @property
    def command(self) -> str:
        """子命令名（cli 子命令与 dispatch 共用，勿再手抄 or 表达式）。"""
        return self.cli_command or self.name


_GUARDIAN = DatasetSpec(
    name="guardian-sync",
    cron="40 9 * * *",
    task=tasks.guardian_sync,
    resume=False,  # D-2: 停排例行泛英文媒体新闻定时抓取（保留 CLI/--only）
    cli_help="卫报新闻语料同步(票79;回填~2日@500/日,断点续跑幂等)",
    flow_help="卫报新闻语料同步（票 79）：回填翻页/日增量，断点续跑幂等。",
    cli_args=(
        CliArg(
            "--request-cap",
            help="单次请求上限(默认=当日剩余预算全部)",
            type=int,
        ),
    ),
    checkpoint_tables=("guardian_sync_state", "guardian_request_days"),
)

_POOL_SNAPSHOT = DatasetSpec(
    name="pool-snapshot",
    cron="20 10,16,22 * * *",
    task=tasks.pool_snapshot,
    cli_command="pool-sync",
    cli_help="手动拉一次彩池期次/对阵/人气分布(票 43)",
    flow_help="彩池同步（票 68 官方化）：体彩官方在售对阵+上期彩果（幂等）。",
)

_SRCT_NIGHT = DatasetSpec(
    name="srct-night",
    cron="0 1 * * *",
    task=tasks.srct_night_run,
    cli_help="源T夜班推进Phase1回填(票55切片13;预算/熔断/断点续传,摘要落库)",
    flow_help=(
        "源T夜班（票 55 切片 13）：Phase1 回填批自动推进。\n"
        "01:00 deployment 触发；窗口/预算/熔断在任务体内裁（窗口外零成本）。\n"
        "每夜摘要落语料树 checkpoint 库，`goalx srct-night --list` 晨检。"
    ),
    cli_args=(
        CliArg(
            "--request-cap",
            help=f"当夜请求预算上限(默认 {srct.NIGHT_REQUEST_CAP})",
            type=int,
            default=srct.NIGHT_REQUEST_CAP,
        ),
        CliArg(
            "--no-window",
            help="跳过 01:00-08:00 窗口判断(白天冒烟/手工回补用)",
            action="store_true",
        ),
        CliArg("--list", help="只读查最近夜班摘要(不发请求)", action="store_true"),
        CliArg("--limit", help="--list 行数(默认 20)", type=int, default=20),
        CliArg(
            "--apac-lookback-days",
            help=(
                "亚太五赛事赛后两页滚动回看天数"
                f"(默认 {srct.APAC_POSTMATCH_LOOKBACK_DAYS}，0=关闭)"
            ),
            type=int,
            default=srct.APAC_POSTMATCH_LOOKBACK_DAYS,
        ),
    ),
    cli_renames=(("list", "list_mode"),),
    checkpoint_tables=("srct_night_summaries",),
)

_OFFICIAL_RECONCILE = DatasetSpec(
    name="official-reconcile",
    cron="30 8 * * *",
    task=tasks.official_results_reconcile,
    cli_help="赛果日终审计+清单报告(源D+openfootball,票 44)",
    flow_help="赛果日终审计（票 44）：源D 页面 + openfootball 双参照源，不落事实。",
    cli=False,  # 手写 _cmd_official_reconcile 带 pending_manual 告警走查，保留
)

_UNDERSTAT = DatasetSpec(
    name="understat-sync",
    cron="20 9 * * *",
    task=tasks.understat_sync,
    resume=False,  # 上游持续离线（text/html），停排保留 CLI/--only
    cli_help="Understat xG 特征同步(票 45;默认当前季)",
    flow_help="Understat xG 特征同步（票 45）：五大当前季，幂等。",
    cli_args=(
        CliArg(
            "--seasons",
            help="回填赛季起始年(如 2021 2022 …,默认当前季)",
            nargs="*",
            transform=_tuple_or_none,
        ),
        CliArg(
            "--leagues",
            help="understat slug(默认五大;俄超按需传 rfpl)",
            nargs="*",
            default=[],
            transform=_tuple_or_none,
        ),
    ),
)

_CLUBELO = DatasetSpec(
    name="clubelo-sync",
    cron="10 9 * * *",
    task=tasks.clubelo_sync,
    cli_help="clubelo Elo 评级日拍(票 74;--backfill 全历史回填)",
    flow_help="Clubelo Elo 评级日拍（票 74）：当日全量快照单请求，幂等。",
    cli_args=(
        CliArg(
            "--backfill",
            help="当日快照后逐队拉全历史区间(一次性,约 600 请求)",
            action="store_true",
        ),
    ),
    # 默认停排（2026-11-23）：api.clubelo.com 全网不可达（票 74 终局「API
    # 服务端死亡」，Elo 唯一通路=票 78 elo_self），日拍自 11-11 起每天必败，
    # 红面成噪音。留门：接口恢复可达后翻回 resume=True 并重启 serve；
    # ``--only clubelo-sync`` 与 CLI 子命令仍可显式调用。
    resume=False,
)

_TM_COACH = DatasetSpec(
    name="tm-coach-sync",
    cron="20 3 * * 1",
    task=tasks.tm_coach_sync,
    cli_help="TM教练任职周拍(autoresearch票18;--seasons回填2016起十年窗)",
    flow_help=(
        "TM 教练任职周拍（autoresearch 票 18）：当前季 11 联赛保鲜 +\n"
        "换帅事件/样本派生面重建。十年回填 = --seasons 2016..2026（一次性\n"
        "运维步，约 11×N 联赛页 + 逐俱乐部 2 页，2s 礼貌间距）。"
    ),
    cli_args=(
        CliArg(
            "--seasons",
            help="回填赛季起始年(如 2016 2017 …,默认当前季)",
            nargs="*",
            transform=_tuple_or_none,
        ),
        CliArg(
            "--leagues",
            help="fd 联赛码(默认 CorpusScope 11 联赛)",
            nargs="*",
            default=[],
            transform=_tuple_or_none,
        ),
    ),
)

_SRCT_TENURE = DatasetSpec(
    name="srct-tenure-sync",
    cron="30 4 * * 1",
    task=tasks.srct_tenure_sync,
    cli_help=(
        "源T任期/队籍班(票08;matchResult逐季+tdl现任+coach两步,raw键幂等"
        "--seasons回填指定季)"
    ),
    flow_help=(
        "源T 任期/队语料班（票 08，spec-srct-cutover）：周一 08:05 一班，\n"
        "三相位 matchResult→tdl→coach 两步（锚点种子离线重放零网络）。\n"
        "GB 双联赛 12 季；首班回填 ≈450-700 请求，其后周末班纯增量。\n"
        "语料 raw+bronze only；TM 既有面不动（对账源保留）。"
    ),
    cli_args=(
        CliArg(
            "--seasons",
            help="回填赛季(如 2015-2016 2016-2017 …,默认全窗 2015-16→)",
            nargs="*",
            transform=_tuple_or_none,
        ),
        CliArg(
            "--request-cap",
            help=f"当次请求预算上限(默认 {srct_tenure.TENURE_REQUEST_CAP})",
            type=int,
            default=srct_tenure.TENURE_REQUEST_CAP,
        ),
        CliArg(
            "--no-window",
            help="跳过 01:00-08:00 夜窗让位判断(白天手工回补用)",
            action="store_true",
        ),
    ),
)

_ODDS_ANCHOR = DatasetSpec(
    name="odds-anchor-dense",
    cron="*/2 * * * *",
    task=tasks.odds_anchor_dense,
    cli_help="停售加密探测+开售轮询(票 47/04)",
    flow_help=(
        "停售加密探测+开售锚轮询（票 47/04；feed-cutover 票 01 拔"
        " odds_api 锚拉取腿、候选面切广义已链）。"
    ),
    cli=False,  # 纯 schedule 面，无 cli 命令
)

_TRACK2 = DatasetSpec(
    name="track2-snapshots",
    cron="*/10 * * * *",
    task=tasks.track2_snapshots,
    cli_help="轨二拍点采样(票05)",
    flow_help="轨二拍点采样（票 05）：开球前 24h/12h 两源快照，零候选零请求。",
    cli=False,
)

_SRCB = DatasetSpec(
    name="srcb-collect",
    cron="40 10,22 * * *",
    task=tasks.srcb_collect,
    cli_help="源B变化时序采集(票 49)",
    flow_help="源B变化时序采集（票 49 采集先行）：低频回溯式攒语料。",
    cli=False,
    resume=False,  # 判死面：三源停采留备用（2026-09-26 终局）
)

_EU_CLOSING = DatasetSpec(
    name="eu-odds-closing",
    cron="*/30 * * * *",
    task=tasks.eu_odds_closing,
    cli_command="closing-snapshot",
    cli_help="收盘窗口尽力快照(票 32)",
    flow_help="收盘窗口快照（票 32/35）：与常规采集共享月预算（同一记账路径）。",
    resume=False,  # 判死面：国际赔率全走源T（2026-09-25 裁决）
)

_INTEL = DatasetSpec(
    name="intel-collect",
    cron="40 10,22 * * *",
    task=tasks.intel_collection,
    cli_help="情报采集(票 09)",
    flow_help="情报采集（票 09）：当期彩池场次内部推导情报（幂等，零外部请求）。",
    cli=False,
)

_SCOUT = DatasetSpec(
    name="scout-line",
    cron="50 10,22 * * *",
    task=tasks.scout_line,
    resume=False,  # D-2: 停排例行全量 GLM-5.3-Flash 扫盘（改事件触发）
    cli_help="Scout 线(票 10)",
    flow_help="Scout 线（票 10）：读已存证情报出三项概率（跟 intel-collect 后）。",
    cli=False,
)

_SRCT_SHIFT = DatasetSpec(
    name="srct-shift",
    cron="*/15 * * * *",
    task=tasks.srct_shift_run,
    cli_help=(
        "源T当期班四类拍+赛前拍相位(票65/14/13;24/7全天候动态扩围+"
        "JC赛前结构化统计快照 -75/-45/-20m,拍键幂等)"
    ),
    flow_help=(
        "源T 当期班（票 65）：*/30 拍，竞彩在售场四类拍决策。\n\n"
        "夜窗让位零成本；拍键幂等（漏拍重试自愈）。赛前拍相位（票 14）："
        "JC 板上场 −150/−90/−60/−30min detail 快照挂主班循环后（E-15 前向"
        "真值；主库候选解析降级不炸拍班）。"
    ),
    cli_args=(
        CliArg(
            "--request-cap",
            help=f"当次运行请求预算上限(默认 {srct_shift.SHIFT_REQUEST_CAP})",
            type=int,
            default=srct_shift.SHIFT_REQUEST_CAP,
        ),
        CliArg(
            "--no-window",
            help="跳过 01:00-08:00 夜窗让位判断(冒烟/手工回补用)",
            action="store_true",
        ),
    ),
    checkpoint_tables=("srct_shift_matches",),
)

_SRCT_PRE_SALESTOP_FASTLANE = DatasetSpec(
    name="srct-pre-salestop-fastlane",
    cron="5,10,20,25,35,40,50,55 * * * *",
    task=tasks.srct_pre_salestop_fastlane,
    cli_help="临 SaleStop 60 分钟快车道尖锐盘 5 分钟错峰微批采样（零候选零请求）",
    flow_help=(
        "临 SaleStop 60 分钟快车道（非整刻 5 分钟错峰拍，避开 srct-shift 整刻双抓）："
        "仅筛选距有效 SaleStop (0, 60]m ∧ on_sale ∧ confirmed ∧ 核心三市场 "
        "(1x2/ah/ou) 未全齐或最老收件 ≥4m 的在售场，经共享 PRIORITY_LIVE "
        "令牌桶刷新 1X2 与 AH/OU 决策页。"
    ),
    cli=False,
    resume=True,
    heavy=False,
    catchup=False,
)

_SRCT_REMAT = DatasetSpec(
    name="srct-remat",
    cron="5 8 * * *",
    task=tasks.srct_remat_run,
    resume=False,  # 已并入 08:05 morning-materialize 六段顺序流（保留 CLI/--only）
    cli_help="源T silver增量物化(票11;水位+触及分区重写,零新工件秒级返回)",
    flow_help=(
        "源T silver 增量物化（票 11）：夜班收口后 08:05 定拍，A 线参考链"
        "（fixture_universe + odds_change_event）保鲜。\n\n"
        "odds 水位增量（触及分区重写，字节级=全量切片）；fixture/xg 门控"
        "全量；护栏命中（首跑/计数不平/版本漂移/夜班回补）自动全量兜底。"
        "降级不打断，水位仅整轮成功推进。"
    ),
    cli_args=(
        CliArg(
            "--full",
            help="强制全量(维护口径:bookmaker+odds 全量+fixture+xg)",
            action="store_true",
        ),
    ),
    checkpoint_tables=("srct_remat_state",),
)

_GOLD_REBUILD = DatasetSpec(
    name="gold-rebuild",
    cron="5 8 * * *",
    task=tasks.gold_rebuild,
    resume=False,  # 已并入 08:05 morning-materialize 六段顺序流（保留 --only）
    catchup_after=(
        "morning-materialize",
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "identity-reconcile",
    ),
    cli_help="gold日频重算(misprice票03;market_quote保鲜+gold全量,晨检面兜底)",
    flow_help=(
        "gold 日频重算（misprice 票 03①）：market_quote 保鲜 + gold 全量。\n\n"
        "已并入 08:05 morning-materialize 六段顺序流：银段先重物化 market_quote "
        "再重建 gold，赶在 09:05 晨检 gold 新鲜度面前。"
    ),
    cli=False,  # 手动路径走既有 gold-build/srct-market 命令（分步可控）
)

_JC_SILVER_REBUILD = DatasetSpec(
    name="jc-silver-rebuild",
    cron="40 3 * * 2",
    task=tasks.jc_silver_rebuild,
    cli_help="五玩法silver周重建(续修批2d;新bronze进silver+发布账)",
    flow_help=(
        "五玩法 Silver 周定拍（srct-identity-followup 批 2d）：新 Bronze 进\n"
        "jc_sp_change_event。全量重读 Bronze（十分钟级）在 spawn 子进程内跑，\n"
        "与 remat/gold 共用 silver_build_lock 与内存护栏（锁内测余量）。发布账\n"
        "带待同步 ID（最新 Bronze 里该玩法有清单却零事件的场）与实际输入的\n"
        "Bronze 锚；让位/失败同样留账——开球覆写降级（语料桥缺席 / 全集读不出、\n"
        "读空）这一拍让位不发布。周二 03:40（夜班采集窗内、无锚拍冲突）。"
    ),
    cli=False,  # 手动路径走既有 jc-silver 命令
)

_IDENTITY_RECONCILE = DatasetSpec(
    name="identity-reconcile",
    cron="15 13 * * *",
    task=tasks.identity_reconcile_run,
    catchup_after=("morning-materialize", "srct-remat", "srct-deep-silver"),
    cli_help="日页目录+身份面定拍(批4;在售发现进待核队列,指纹noop零写入)",
    flow_help=(
        "身份面定拍（srct-identity-repair 批 4 在售发现接线，spec story 6）：\n"
        "day_catalog 重建 → 目录身份面物化 → 运行侧佐证核。新销售比赛当日\n"
        "进待核队列（在售 league_day_empty → 完赛日页到达自然收编）；\n"
        "早间拍已并入 08:05 morning-materialize，13:15 保留午间开售波。silver 构建\n"
        "互斥共用 silver_build_lock，被占=deferred 让位（指纹面下次收敛）。"
    ),
    cli=False,  # 手动全量口径走既有 srct-day-catalog + srct-identity-reconcile
)

_IDENTITY_OBSERVE = DatasetSpec(
    name="identity-observe",
    cron="50 8 * * *",
    task=tasks.identity_observe_run,
    resume=False,  # 已并入 08:05 morning-materialize 六段顺序流（保留 CLI/--only）
    catchup_after=(
        "morning-materialize",
        "srct-remat",
        "srct-deep-silver",
        "player-impact-remat",
        "identity-reconcile",
        "gold-rebuild",
    ),
    cli_help="批5观测面:三道日门+队列账证据件(gold 08:40后晨检09:05前)",
    flow_help=(
        "批 5 观测面（结案门）：每日证据件写语料树 reports/batch5-observe/。\n"
        "三道日门：新 ID 处置差额=0、已知不可信链进严格消费者=0、常规\n"
        "Odds API 外呼=0（轨二闸关时窗口内新 odds_api 观测>0 即未声明\n"
        "备用调用）；另附待裁/歧义队列账与 understat 台账。7 连续完整\n"
        "自然日全绿=期末隔离全量复算后结案（spec Testing 上线后观测）。"
    ),
)

# :02/:32 错开 daily-capture 等整半点大拍：同秒起跑时对方持写锁，这一拍记账撞锁
_ANCHOR_SENTINEL_CAPTURE = DatasetSpec(
    name="anchor-sentinel-capture",
    cron="2-59/30 * * * *",
    task=tasks.anchor_sentinel_capture,
    cli_help="断点哨兵采集(propline:pinnacle窄化,票34;零候选零请求空转)",
    flow_help=(
        "断点哨兵采集面（票 34，设计稿 13-sentinel-design）：仅 pinnacle\n"
        "（服务端 bookmakers 过滤）仅活跃 sport（已链 36h ∪ JC FD 待链\n"
        "7d，零请求选择）——~50-200 请求/日，护栏 900 原样复用。滚中行\n"
        "只入观察不入对账；本机睡眠漏拍按 ponytail 纪律如实记（覆盖轴\n"
        "显形，不静默）。"
    ),
    cli=False,  # 纯 schedule 面；手动冒烟走 propline-capture
)

_ANCHOR_SENTINEL_WEEKLY = DatasetSpec(
    name="anchor-sentinel-weekly",
    cron="50 8 * * 1",
    task=tasks.anchor_sentinel_weekly,
    catchup_after=("morning-materialize",),
    cli_command="anchor-sentinel",
    cli_help="断点哨兵周对账重算(票34;缺省=最近完整ISO周,幂等追加留痕)",
    flow_help=(
        "断点哨兵对账面（票 34）：周一 08:50（gold-rebuild 08:40 后、\n"
        "晨检 09:05 前）srct（cid177 第一锚，只读）× propline:pinnacle\n"
        "（第二源）三轴周级对账+留痕+周报 md。alert=留痕+晨检红面，\n"
        "不自动处置（不换轨/不补采/不触发付费兜底）。"
    ),
    cli_args=(
        CliArg("--iso-year", help="目标 ISO 年(缺省=最近完整周)", type=int),
        CliArg("--iso-week", help="目标 ISO 周(缺省=最近完整周)", type=int),
    ),
)

_H8_DRIFT_WEEKLY = DatasetSpec(
    name="h8-drift-weekly",
    cron="10 9 * * 1",
    task=tasks.h8_drift_weekly,
    catchup_after=("morning-materialize",),
    cli_command="h8-drift",
    cli_help="H8漂移监测周读(edge-frontier票01;缺省=最近完整ISO周,三读数位移+RW/BH,幂等)",
    flow_help=(
        "H8 漂移监测周读（edge-frontier-20261113 票 01，prereg-h8）：周一\n"
        "09:10（anchor-sentinel 08:50 后）三读数位移——R1 S1 桶 21 段（RW\n"
        "α=0.05）/R2 srct 共识收盘 3 向（BH α=0.05）/R3 FLB 长赔池（单检验）\n"
        "vs 窗前全部已结算史基线带；任一族内校正后越门=H8 漂移事件（红态，\n"
        "触发预注册重扫协议=人裁执行）。覆盖不足=供给不足-黄（比赛周间歇\n"
        "勿虚警）；桥缺席 deferred 不落行。注册检验总数 25，判据先于读数\n"
        "冻结（prereg-h8 冻结待人裁批准）。"
    ),
    cli_args=(
        CliArg("--iso-year", help="目标 ISO 年(缺省=最近完整周)", type=int),
        CliArg("--iso-week", help="目标 ISO 周(缺省=最近完整周)", type=int),
    ),
)

_LOTTERY_ANN_WEEKLY = DatasetSpec(
    name="lottery-ann-weekly",
    cron="30 9 * * 2",
    task=tasks.lottery_ann_weekly,
    cli_command="lottery-ann",
    cli_help=(
        "U11监测周拍(edge-deep票13;信号②③读数+lottery.gov.cn公告爬拍,"
        "缺省=最近完整ISO周,幂等)"
    ),
    flow_help=(
        "U11 监测周拍（edge-deep-20261113 票 13，E-49，非 EV 面）：周二\n"
        "09:30（避开周一 09 点晨检拥挤带）三件套——① jc-overround 分玩法\n"
        "overround 周读（bronze 十年面末笔 Σ1/SP，滚动 90 日 vs 紧邻前 90 日\n"
        "位移，E-36 信号②自动腿；2019-02-11/2020-11-01 断点为回溯校验锚，\n"
        "2014-10 早于 bronze 面不可复检）；② league-mix 联赛构成周读\n"
        "（JC∩CorpusScope 15 联赛，13 ISO 周窗 vs corpus 基期类别 PSI，\n"
        "信号③）；③ lottery.gov.cn tzgg/zctz 列表页最小爬拍（字节快照落\n"
        "语料树 raw+新条目 diff，薄面不进详情页；E-14 2026 停售新规原文\n"
        "补核锚随车）。读数落 edge_observations 不落 findings（红线：监测\n"
        "不作搜索手段，不产候选）；爬拍产物只进语料树。"
    ),
    cli_args=(
        CliArg("--iso-year", help="目标 ISO 年(缺省=最近完整周)", type=int),
        CliArg("--iso-week", help="目标 ISO 周(缺省=最近完整周)", type=int),
    ),
    checkpoint_tables=("lottery_gov_beats", "lottery_gov_entries"),
)

_QUARTERLY_SWEEP = DatasetSpec(
    name="quarterly-sweep",
    cron="30 9 1 1,4,7,10 *",
    task=tasks.quarterly_light_sweep,
    cli_help=(
        "U11信号④轻扫载体(edge-deep票13;季度定拍跑四信号读数并记"
        "rescan_signal_events,幂等)"
    ),
    flow_help=(
        "U11 信号④轻扫执行载体（edge-deep-20261113 票 13，E-49）：\n"
        "1/4/7/10 月 1 日 09:30（月读 09:35 前）跑一次四信号读数并\n"
        "contraction.record_rescan_signals 记 signal①②③④ 到\n"
        "rescan_signal_events（UNIQUE(signal,period) 吸收同季重跑，period=\n"
        "{YYYY}Q{q} 北京墙钟）——E-36 四信号脱离纸面的落点（载体断裂\n"
        "前科 L-25）。信号触发只告警不自动恢复（人裁执行重扫；红线：监测\n"
        "不作搜索手段）。①=H8 周读载体②=jc-overround③=league_mix/类别\n"
        "PSI，月读（monthly-read）同账月频互补。"
    ),
)

_WEEKLY_AGENT = DatasetSpec(
    name="weekly-agent",
    cron="0 6 * * 1",
    task=tasks.weekly_agent_batch,
    resume=False,
    cli_help="周批agent循环(vision票03;读台账/注册表/教训库→LLM提案≤5条+对抗质疑;空转守卫)",
    flow_help=(
        "周批 agent 循环（vision-build 票 03）：周一 06:00（TM 周拍后/\n"
        "晨检前），agent=心跳内函数非长驻。收缩 ≥L2 只留心跳；台账/教训库\n"
        "无新料只报心跳不烧 LLM；真跑=读面（edge_findings 全量含阴性+注册表\n"
        "+教训注入+周报 digest）→ LLM 提案（≤5 条，引用 id 必带，管线层\n"
        "拒收缺引用/伪新颖）→ 每条 fresh-context 对抗质疑附反驳 → 提案落\n"
        "语料树 reports/proposals/（append-only）→ 花费落 llm_proposal_costs。\n"
        "人审注册：goalx proposal-register <file> --proposal-id … --h-id …"
    ),
)

_MONTHLY_READ = DatasetSpec(
    name="monthly-read",
    cron="35 9 1 * *",
    task=tasks.monthly_read_run,
    cli_help=(
        "月读报告生成器(vision票04;八节只读报告+双锚审计+四信号账落账;"
        "人裁定走CLI,报告不写决策状态)"
    ),
    flow_help=(
        "月读报告生成器（vision-build 票 04）：每月 1 日 09:35（晨检\n"
        "09:05 后），人的裁定面。八节固定：六门进度（DSR/BH 校正框架）/\n"
        "CLV 双锚审计（主锚 srct Pinnacle+副锚欧共识，同注两锚差超界告警）/\n"
        "champion-challenger 影子窗（票 07 占位）/版本状态机事件流/强制\n"
        "失败视图/双钟读数（含四信号面评估落账 v55+B.3 到期读数——票 08\n"
        "缝回填）/教训库视图/下月预算建议。报告落语料树 reports/monthly/\n"
        "（JSON+MD，append-only 拍次）；纯只读：裁定动作全人 CLI 留痕。\n"
        "首读 2026-12-01：部署注册后自然到点，覆盖 11 月（半月数据，\n"
        "跑通优先于完整）。"
    ),
)

_SHADOW_RETRAIN = DatasetSpec(
    name="shadow-retrain",
    cron="35 10 * * *",
    task=tasks.shadow_retrain_beat,
    resume=False,  # v4 Ticket 03: retire legacy DC ml-track scheduled retrain
    cli_help=(
        "影子重训拍(vision票07;漂移PSI即时+月度兜底→重训独立目录→注册"
        "shadow→同流量双写;永无自动晋升)"
    ),
    flow_help=(
        "影子重训拍（vision-build 票 07）：每日 10:35（daily-capture\n"
        "10:00 首拍后——champion 当日 ml 流量就位，双算有同流量可对）。\n"
        "漂移=模型输出分布 PSI（had 三选向，当前 30 日 vs 前 90 日，接\n"
        "票 08 contraction.psi）越阈即时触发（日粒度；同月已响应节流）+\n"
        "月度兜底（本期无真重训落账则补拍）；L2+ 收缩停拍留痕。重训走\n"
        "既有 fit 管线写独立 challenger 模型目录（生产 ml 轨工件不动）；\n"
        "challenger 三元组注册 shadow 态（genesis 行，永无自动晋升）；\n"
        "champion/challenger 同 fixture 集双写 forecasts（影子轨带版本\n"
        "标签，月读③对比窗消费）；触发落账 shadow_retrain_events（月读⑤）。"
    ),
)

_CORE_BACKUP = DatasetSpec(
    name="core-backup",
    cron="45 23 * * *",
    task=tasks.core_backup,
    cli_help="D-6: 每日盘后 core 档在线热备（workstation + reference）",
    flow_help=(
        "每日盘后 23:45（Asia/Shanghai）执行 core 档 SQLite Online Backup + GFS 热备。"
    ),
    cli=False,
    resume=True,
    catchup=True,
)

_SRCT_DEEP_SILVER = DatasetSpec(
    name="srct-deep-silver",
    cron="5 8 * * *",
    task=tasks.srct_deep_silver_run,
    cli_help="源T深层8表Silver零网络重物化（半场npxG/红牌分钟/首发身价/伤停等）",
    flow_help="源T 深层 8 张 Silver Parquet 零网络重物化（水位门控，子进程隔离）。",
    cli_args=(
        CliArg(
            "--force",
            help="忽略水位强制全量重算",
            action="store_true",
        ),
    ),
    heavy=True,
    resume=False,  # 已并入 08:05 morning-materialize 六段顺序流（保留 CLI/--only）
    catchup=True,
    catchup_after=("morning-materialize", "srct-remat"),
)

_PLAYER_IMPACT_REMAT = DatasetSpec(
    name="player-impact-remat",
    cron="5 8 * * *",
    task=tasks.player_impact_remat_run,
    cli_help="对手强度校正球员在场冲击物化（catalog.srct_player_impact，写锁极小化）",
    flow_help=(
        "源T 对手强度校正球员在场冲击表物化（DuckDB 读取与残差计算在写事务外完成）。"
    ),
    cli_args=(
        CliArg(
            "--lookback-days",
            help="滚动窗口天数(默认 90)",
            type=int,
            default=90,
        ),
    ),
    cli=True,
    heavy=True,
    resume=False,  # 已并入 08:05 morning-materialize 六段顺序流（保留 CLI/--only）
    catchup=True,
    catchup_after=("morning-materialize", "srct-deep-silver"),
)

_POLYMARKET_SHADOW = DatasetSpec(
    name="polymarket-shadow",
    cron="*/15 * * * *",
    task=tasks.polymarket_shadow_sync,
    cli_help="Polymarket 公开只读目录与 L2 五档影子录制（零钱包/零签名/GET only）",
    flow_help="Polymarket 公开只读足球与 L2 五档影子录制（严守 90m_3way 隔离）。",
    cli_args=(
        CliArg(
            "--limit",
            help="单次拉取活跃市场上限（默认 30）",
            type=int,
            default=30,
        ),
    ),
    resume=True,
    catchup=False,
)

_FOTMOB_SYNC = DatasetSpec(
    name="fotmob-sync",
    cron="25 11,17,21 * * *",
    task=tasks.fotmob_sync,
    cli_help="FotMob 补充预计首发/伤停/xG 采集与 Silver 物化",
    flow_help="FotMob 补充预计首发、伤停与 xG 采集及 Silver 重建（限流自动降级）。",
    resume=True,
    catchup=False,
)

_WEATHER_SYNC = DatasetSpec(
    name="weather-sync",
    cron="20 11,17,21 * * *",
    task=tasks.weather_sync,
    cli_help="Open-Meteo 未来 48h 严格赛前球场气象预报采集",
    flow_help="Open-Meteo 未来 48h 严格赛前球场气象预报（开球前 issued_at 门禁）。",
    resume=True,
    catchup=False,
)

_SILVER_COMPACT = DatasetSpec(
    name="compact-silver",
    cron="40 4 * * *",
    task=tasks.compact_silver,
    cli_help=(
        "Polars 高频银层历史日分区原子 Compaction"
        "（仅合并 obs_date < today_utc 多碎片分区）"
    ),
    flow_help=("每日低谷对历史高频银层日分区执行 Polars Zstd 原子合并并刷新视图代数。"),
    heavy=True,
    resume=True,
    catchup=True,
)

#: 注册面（Wave A 新增 4 条：srct-deep-silver / polymarket-shadow / fotmob / weather）
#: 单 cron 定拍数据集；组合面/双 cron 另见 flows/schedules
DATASETS: tuple[DatasetSpec, ...] = (
    _GUARDIAN,
    _POOL_SNAPSHOT,
    _SRCT_NIGHT,
    _OFFICIAL_RECONCILE,
    _UNDERSTAT,
    _CLUBELO,
    _TM_COACH,
    _ODDS_ANCHOR,
    _TRACK2,
    _SRCB,
    _EU_CLOSING,
    _INTEL,
    _SCOUT,
    _SRCT_SHIFT,
    _SRCT_PRE_SALESTOP_FASTLANE,
    _SRCT_REMAT,
    _IDENTITY_RECONCILE,
    _IDENTITY_OBSERVE,
    _SRCT_TENURE,
    _GOLD_REBUILD,
    _JC_SILVER_REBUILD,
    _ANCHOR_SENTINEL_CAPTURE,
    _ANCHOR_SENTINEL_WEEKLY,
    _H8_DRIFT_WEEKLY,
    _LOTTERY_ANN_WEEKLY,
    _QUARTERLY_SWEEP,
    _WEEKLY_AGENT,
    _MONTHLY_READ,
    _SHADOW_RETRAIN,
    _CORE_BACKUP,
    _SRCT_DEEP_SILVER,
    _PLAYER_IMPACT_REMAT,
    _POLYMARKET_SHADOW,
    _FOTMOB_SYNC,
    _WEATHER_SYNC,
    _SILVER_COMPACT,
)


def resume_names() -> tuple[str, ...]:
    """恢复清单推导（resume=True 记录）。"""
    return tuple(spec.name for spec in DATASETS if spec.resume)


def dead_names() -> tuple[str, ...]:
    """默认停用的数据集，保留显式 --only 注册入口。"""
    return tuple(spec.name for spec in DATASETS if not spec.resume)


def _job_attr(name: str) -> str:
    """数据集名 → 模块级作业函数属性名（非法字符转下划线）。"""
    return "_" + re.sub(r"[^0-9a-zA-Z_]", "_", name) + "_job"


def build_job_fn(spec: DatasetSpec) -> Callable[[], dict[str, object]]:
    """
    同构作业壳工厂：调 tasks 函数、记日志、回 stats（非同构的留 flows.py）。

    __qualname__ 指向模块级物化属性（_REGISTRY_JOBS）——spawn 子进程池按
    `module:attr` 导入执行，闭包 qualname 不可导入。
    """

    def _recorded_job() -> dict[str, object]:
        stats = spec.task()
        logger.info("{}: {}", spec.name, stats)
        return stats

    _recorded_job.__doc__ = spec.flow_help
    _recorded_job.__name__ = _job_attr(spec.name)
    _recorded_job.__qualname__ = _job_attr(spec.name)
    return _recorded_job


# 模块级物化：spawn 子进程池按 entrypoint 字符串导入的就是这些属性
_REGISTRY_JOBS: dict[str, Callable[[], dict[str, object]]] = {
    spec.name: build_job_fn(spec) for spec in DATASETS
}
for _name, _built in _REGISTRY_JOBS.items():
    globals()[_job_attr(_name)] = _built


def build_scheduled_jobs() -> dict[str, ScheduledJob]:
    """注册表 → APScheduler 作业声明表（name=protocol-v1，与手写面同形）。"""
    return {
        spec.name: ScheduledJob(
            key=spec.name,
            name=_DEPLOYMENT_NAME,
            job_name=spec.name,
            cron=spec.cron,
            timezone=_TIMEZONE,
            func=_REGISTRY_JOBS[spec.name],
            entrypoint=f"goalx_backend.datasets:{_job_attr(spec.name)}",
            heavy=spec.heavy or spec.name in _HEAVY_DATASETS,
            catchup=spec.catchup and spec.name not in _NO_CATCHUP_DATASETS,
            catchup_after=spec.catchup_after,
        )
        for spec in DATASETS
    }


build_deployments = build_scheduled_jobs


class _SubParserAdder(Protocol):
    """argparse 子命令注册面的结构类型（_SubParsersAction 私有不可注）。"""

    def add_parser(
        self,
        name: str,
        *,
        help: str | None = None,  # noqa: A002 与 argparse 同名 kwarg
    ) -> argparse.ArgumentParser: ...


def cli_specs() -> tuple[DatasetSpec, ...]:
    """派生 cli 的记录（cli=False 的纯 schedule 面/手写 handler 面单列）。"""
    return tuple(spec for spec in DATASETS if spec.cli)


def add_cli_subparsers(sub: _SubParserAdder) -> None:
    """注册表 → cli 子命令（help 文案与参数默认值逐字保留手写时代）。"""
    for spec in cli_specs():
        parser = sub.add_parser(spec.command, help=spec.cli_help)
        for arg in spec.cli_args:
            arg.add_to(parser)


def run_cli(spec: DatasetSpec, args: argparse.Namespace) -> None:
    """注册表 → cli handler：本子命令参数映射为 task 形参，载荷打印 JSON。"""
    renames = dict(spec.cli_renames)
    kwargs: dict[str, object] = {}
    for arg in spec.cli_args:
        value = getattr(args, arg.dest)
        kwargs[renames.get(arg.dest, arg.dest)] = (
            arg.transform(value) if arg.transform is not None else value
        )
    payload = spec.task(**kwargs)
    sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
