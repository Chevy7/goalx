"""
源T silver 增量物化（票 11，A 线参考链运维）。

2026-10-22 二轮报告裁决顺带诊断的定稿：srct-silver/srct-odds 物化无调度
纯手动（全量 srct-odds ≥3h20m，夜班新采永远进不了语料）。本模块给
fixture_universe + odds_change_event 两条 A 线依赖面接增量 + 定拍
（deployment `srct-remat` 08:10，夜班 01:00-08:00 收口后、23:30 wrap 前）。

增量语义（与全量维护口径的字节级契约）：

- **判据**：checkpoint `raw_artifacts` 提交序高水位（rowid，见
  corpus_store srct_remat_state 注释）——快照后新提交的 raw 工件定
  增量；夜班/当期班拍键（`sid@open` 等）剥后缀归 sid 一并入账。
- **odds 增量**：新工件 sid（含新日页解锁的孤儿 sid，`_unknown` 随新
  日页恒入触及集）按现行 fixture 元数据归 (season, competition) 分区；
  触及分区内的**全部** sid 经前缀扫描过滤账本重导（选取/排序/转换/
  写入与全量同一路径）——触及分区的输出与全量重建逐字节一致，未触及
  分区零改写。分区级记账（门④恒等式等）口径不变、范围=本轮触及集。
- **fixture 全量维持**：build_fixture_universe 实测分钟级以下
  （fixture_rows 0.82s @ 4.8 万行真树），不另做增量（票面"先量后裁"）。
  xg_observation 同为全量但按水位门控（match_stats 有新工件才重建，
  实测读取面 ~2.5 分钟）。
- **护栏→全量兜底**：无状态行（首次）/ bronze sid 计数与水位加账不平
  （无 raw 佐证的 bronze 变动=中断回补/外部重建）/ 解析器版本漂移 /
  夜班摘要报 bronze_repaired——一律走全量（bookmaker+odds 同
  `goalx srct-odds` 现行为），增量只做有判据可解的推进。
- **幂等**：零新工件时秒级返回、silver 树零改写（fixture/xg/odds 全
  门控跳过）；水位仅整轮成功后推进。
- **降级不打断**：单面失败记 degraded 继续其余面；任一面失败不推进
  水位（下轮重做，全路径幂等）。odds 增量中途异常时触及分区可能留
  "部分推进"中间态（单分区文件仍原子完整、树永不损坏，仅本轮未收口，
  ≤一天窗口由下轮重写自愈）。增量面落 `_incremental.json`
  （树侧审计），全量 `_meta.json` 只由全量路径写。

不在本票范围（如实记）：market_quote/match_detail/match_analysis 三面
维持手动全量（非 A 线依赖）；bookmaker 字典增量随全量维护口径刷新；
duckdb 桥视图为路径绑定（分区重写即时可见，无需重建）。
"""

from __future__ import annotations

import json
import shutil
import sqlite3
import uuid
import zlib
from collections.abc import Callable, Generator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import cast

import psutil
from loguru import logger

from goalx_backend.data import publications, silver
from goalx_backend.data.corpus_store import CorpusStore, RawArtifact
from goalx_backend.data.ingest import srct, srct_market, srct_odds, srct_silver
from goalx_backend.db import utc_now_iso
from goalx_backend.errors import GoalxError

# 全量物化内存余量下限（票 13）：16GB+6GB swap 常驻栈 ~4.5GB 的机器上，
# 全量 odds 物化实测峰值 ~4.4GB 且有采样间隙尖峰——无人值守护栏全量低于
# 此余量必被 memorystatus SIGKILL（10-22~24 四次实证，静默断链）；`--full`
# 显式人值守不拦。低于即 deferred 降级（水位不推下轮重做），人按停栈
# 安静全量口径处理。
FULL_REMAT_MIN_HEADROOM_BYTES = 4 * 1024**3
# 单盘无外置 SSD 下的全量 srct_odds_spill 临时分桶磁盘余量下限（2 GiB）
FULL_REMAT_MIN_FREE_DISK_BYTES = 2 * 1024**3
FULL_DEFERRED_POST_BEAT_PREFIX = "full_deferred_post_beat:"


def disk_free_bytes(path: Path) -> int:
    """语料根所在卷当前空闲字节数（全量分桶落盘余量门禁输入）。"""
    return shutil.disk_usage(path).free


def headroom_bytes() -> int:
    """
    系统可挪用内存余量（可用物理 + swap 空闲）。

    公共出口（票 07③）：remat 全量与 gold-rebuild 共用同一余量口径与
    下限常量——重任务预算=1（silver_build_lock）内探测。
    """
    return psutil.virtual_memory().available + psutil.swap_memory().free


def headroom_gib() -> float | None:
    """
    余量护栏判定输入（票 10）：GiB 值；探测 OSError → None。

    None=fail-open 按充足处理（票 13 correctness F1：探测自身不许成为
    无人值守路径的新死因）——调用方 `g is not None and g < 下限` 才让位。
    """
    try:
        return headroom_bytes() / 1024**3
    except OSError:
        return None


# remat 消费面（水位快照/门控判据均限此集；shift_entry/夜班台账不是 silver 输入）
REMAT_DATASETS: tuple[str, ...] = (
    srct.DAY_DATASET,
    srct.STATS_DATASET,
    *srct.ODDS_FAMILY,
)
_UNKNOWN_PARTITION = ("_unknown", "_unknown")
# remat 互斥锁过期窗（票 03 F1）：护栏全量实测 ~3h（安静盒 2h56m）；
# 超窗视为持锁进程已死。ponytail: 全量超 6h 会被误夺锁——届时全量分段
# 或锁内心跳再升级
REMAT_LOCK_STALE_SECONDS = 6 * 3600


@dataclass
class RematReport:
    """一轮增量物化摘要（deployment 日志/晨检口径；odds 面另有树侧 _incremental.json）。"""  # noqa: E501

    # odds 面五态：skip=零新工件 | incremental | full（护栏/首跑/强制）|
    # degraded（增量中途异常——触及分区或部分推进，水位不推进下轮重做）|
    # deferred（票 13 护栏全量余量不足——零写入早退，停栈安静全量后人跑）
    mode: str = "skip"
    guard_reason: str = ""  # mode=full 时的护栏命中原因（人读）
    watermark: str = ""  # 本轮起点快照（max fetched_at 审计面）
    last_rowid: int = 0  # 本轮起点提交序高水位
    new_raw: dict[str, int] = field(default_factory=dict)  # 各数据集新工件数
    repaired_raw: dict[str, int] = field(default_factory=dict)  # 本地有证补写键数
    affected_partitions: list[str] = field(default_factory=list)
    target_sids: int = 0
    fixture: dict[str, object] = field(default_factory=dict)  # 全量报告/空=跳过
    apac_fixture: dict[str, object] = field(default_factory=dict)  # 亚太独立完场面
    xg: dict[str, object] = field(default_factory=dict)
    odds: dict[str, object] = field(default_factory=dict)
    market_quote: dict[str, object] = field(default_factory=dict)
    bookmaker: dict[str, object] = field(default_factory=dict)  # 仅全量路径
    degraded: list[str] = field(default_factory=list)  # 失败面留痕（不打断）
    healed_bronze: dict[str, dict[str, object]] = field(default_factory=dict)
    busy: str = ""  # 互斥锁被占（票 03 F1）：持锁行描述，本轮零动作
    built_at: str = ""


def _try_heal_srct_bronze(
    store: CorpusStore,
    report: RematReport,
    datasets: tuple[str, ...] = REMAT_DATASETS,
) -> bool:
    """
    对损坏的源T Bronze 流执行一次零网络隔离自愈（W0-2 规则 R1）。

    返回是否至少修复了一个数据集；自愈本身异常则告警返回 False。
    """
    healed_any = False
    for dataset in datasets:
        if dataset in report.healed_bronze:
            continue
        try:
            ext, replay_fn = srct.srct_bronze_replayer(dataset)
            result = store.heal_corrupt_bronze(
                srct.SRCT_PROVIDER,
                dataset,
                raw_ext=ext,
                replay_fn=replay_fn,
                expected_parser_version=srct.BRONZE_VERSIONS.get(dataset),
            )
        except Exception as exc:
            logger.warning("srct-remat bronze 自愈失败 {}: {}", dataset, exc)
            continue
        if result.healed:
            healed_any = True
            report.healed_bronze[dataset] = asdict(result)
            logger.warning(
                "srct-remat 已隔离并自愈 {} (intact={}, replayed={}, raw_mtime={})",
                dataset,
                result.intact_rows,
                result.replayed_rows,
                result.raw_mtime_fallbacks,
            )
    return healed_any


def _partition_of(sid: str, meta: dict[str, dict[str, object]]) -> tuple[str, str]:
    """Sid → 现行 (season, competition) 分区（无 fixture 元数据归 _unknown）。"""
    fixture = meta.get(sid)
    if fixture is None:
        return _UNKNOWN_PARTITION
    kickoff = cast("datetime", fixture["kickoff"])
    return (silver.season_of(kickoff), str(fixture["league"]))


def _count_guard_reason(
    store: CorpusStore,
    new_raw: dict[str, list[RawArtifact]],
    recorded: dict[str, dict[str, object]],
    *,
    repaired_keys: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """
    Bronze 计数护栏：任一 odds 族数据集出现水位无法解释的 bronze 变动。

    判据（每数据集独立）：版本漂移 / 计数倒退（外部重建）/ 增量超过新
    工件数与有 raw 原件佐证的本地补写键并集上限（"无 raw 佐证"的新 bronze
    sid——正常写径每个新 bronze sid 至少占一个新 raw 键或一条已登记的有证
    本地补写键；按 key 取并集防止同窗同键双计）。命中即返回人读原因，
    调用方落全量兜底。
    """
    for dataset in srct.ODDS_FAMILY:
        rec = recorded.get(dataset)
        if rec is None:
            continue  # 该数据集无前账（首跑整体已走全量，此处不重复拦）
        version = srct.BRONZE_VERSIONS[dataset]
        count = store.bronze_sid_count(srct.SRCT_PROVIDER, dataset, version)
        rec_version = str(rec.get("version"))
        rec_count = int(cast("int", rec.get("count", -1)))
        explained_keys = {art.key for art in new_raw.get(dataset, [])} | set(
            (repaired_keys or {}).get(dataset, ())
        )
        new_keys = len(explained_keys)
        if rec_version != version:
            return f"{dataset}: 解析器版本 {rec_version}→{version}"
        if count < rec_count:
            return f"{dataset}: bronze sid 计数倒退 {rec_count}→{count}（外部重建？）"
        if count > rec_count + new_keys:
            return (
                f"{dataset}: bronze 增量 {count - rec_count} 超新工件 {new_keys}"
                "（无 raw 佐证的回补/重建）"
            )
    return ""


def _night_repaired_since(store: CorpusStore, since: str) -> bool:
    """
    快照窗内有夜班 bronze 回补（回补不吃新 raw 键，水位判据结构性不可见）。

    窗判据=摘要 ended_at > 上次状态行 updated_at：跨过上次 remat 的夜班
    （started_at 在前、ended_at 在后）也入窗——started_at 判据会漏掉
    overrun 过 08:10 的夜班回补（correctness-review F4），误触发方向
    只是多跑一次全量，无害。limit=30 夜对日拍节奏余量充足；超长缺勤窗
    内更早的回补可能漏看（罕见；残留由全量维护口径兜底）。
    """
    for summary in store.night_summaries(limit=30):
        if since and not str(summary["ended_at"]) > since:
            continue
        if cast("int", summary["bronze_repaired"]) > 0:
            return True
    return False


def _write_incremental_meta(
    store: CorpusStore, report: RematReport, odds_report: srct_odds.SilverOddsReport
) -> None:
    """增量运行面 `_incremental.json`（树侧审计；全量 `_meta.json` 不在此写）。"""
    root = store.silver_path(srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
    payload: dict[str, object] = {
        "mode": report.mode,
        "built_at": report.built_at,
        "watermark": report.watermark,
        "last_rowid": report.last_rowid,
        "new_raw": report.new_raw,
        "repaired_raw": report.repaired_raw,
        "affected_partitions": report.affected_partitions,
        "target_sids": report.target_sids,
        "odds": asdict(odds_report),
    }
    (root / "_incremental.json").write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _writeback_live_partitions(
    store: CorpusStore,
    meta: dict[str, dict[str, object]],
    live_only: dict[str, dict[str, object]],
) -> None:
    """Sidecar 写回（票 03 F2）：live 锚定 sid 的现行发射分区（成功轮后）。"""
    live_emit = {sid: _partition_of(sid, meta) for sid in live_only if sid in meta}
    if live_emit:
        store.upsert_live_sid_partitions(live_emit)


def _merged_meta_or_none(
    store: CorpusStore, report: RematReport
) -> (
    tuple[
        dict[str, dict[str, object]],
        dict[str, dict[str, object]],
        dict[str, dict[str, object]],
    ]
    | None
):
    """
    合并元数据三件套（meta/live_only/当期班全量行）。

    日页 bronze 撕裂读 → 降级记账返 None（票 03 C5 同族：无锁读撞夜班
    overrun 半写 member，降级不炸 08:10 班——水位未推，下轮重做）。
    """
    try:
        meta, live_only = srct_silver.merged_odds_meta(store)
        shift_rows_all = {str(r["sid"]): r for r in srct_silver.shift_live_rows(store)}
    except (OSError, EOFError, zlib.error, UnicodeDecodeError, ValueError) as exc:
        logger.warning("srct-remat meta 读降级：{}", exc)
        report.degraded.append(f"odds_meta: {type(exc).__name__}")
        report.mode = "degraded"
        return None
    return meta, live_only, shift_rows_all


def _build_full_odds_with_heal(store: CorpusStore, report: RematReport) -> None:
    """执行全量 bookmaker+odds 物化；首轮若撞损坏 Bronze 则自愈后重试一次。"""
    report.mode = "full"
    for attempt in range(2):
        try:
            report.bookmaker = asdict(srct_odds.build_bookmakers(store))
            report.odds = asdict(srct_odds.build_odds_change_events(store))
            return
        except (
            EOFError,
            OSError,
            zlib.error,
            UnicodeDecodeError,
            ValueError,
        ) as exc:
            if attempt == 0 and _try_heal_srct_bronze(store, report, srct.ODDS_FAMILY):
                continue
            logger.warning("srct-remat odds 全量降级：{}", exc)
            report.degraded.append(f"odds_full: {type(exc).__name__}")
            report.mode = "degraded"
            return
        except Exception as exc:
            logger.warning("srct-remat odds 全量降级：{}", exc)
            report.degraded.append(f"odds_full: {type(exc).__name__}")
            report.mode = "degraded"
            return


def _run_odds_face(  # noqa: PLR0913
    store: CorpusStore,
    report: RematReport,
    new_raw: dict[str, list[RawArtifact]],
    meta: dict[str, dict[str, object]],
    live_sids: set[str],
    shift_rows_all: dict[str, dict[str, object]],
    *,
    repaired_keys: Mapping[str, Sequence[str]] | None = None,
    full: bool = False,
    allow_full: bool = True,
    headroom_fn: Callable[[], int] | None = None,
    disk_free_fn: Callable[[Path], int] | None = None,
) -> None:
    """Odds 面（增量主路径 / 全量兜底 / 零新工件跳过）分派。"""
    day_new = bool(new_raw.get(srct.DAY_DATASET))
    odds_new = any(
        new_raw.get(dataset) or (repaired_keys or {}).get(dataset)
        for dataset in srct.ODDS_FAMILY
    )
    if report.guard_reason:
        _build_full_odds_with_heal(store, report)
        return
    if not (odds_new or day_new):
        return
    report.mode = "incremental"
    _run_incremental_odds(
        store,
        report,
        new_raw,
        meta,
        live_sids=live_sids,
        shift_rows=shift_rows_all,
        repaired_keys=repaired_keys,
    )
    if not (
        any(d.startswith("odds_incremental:") for d in report.degraded)
        and _try_heal_srct_bronze(store, report, (srct.DAY_DATASET, *srct.ODDS_FAMILY))
    ):
        return
    # 自愈会清空 bronze_sids 索引表：先触发重扫回填，再按真实计数判护栏
    for dataset in srct.ODDS_FAMILY:
        store.bronze_sids(srct.SRCT_PROVIDER, dataset, srct.BRONZE_VERSIONS[dataset])
    report.degraded = [
        d for d in report.degraded if not d.startswith("odds_incremental:")
    ]
    state = store.remat_state()
    recorded: dict[str, dict[str, object]] = (
        json.loads(str(state["bronze_sid_counts"])) if state else {}
    )
    post_heal_guard = _count_guard_reason(
        store, new_raw, recorded, repaired_keys=repaired_keys
    )
    if post_heal_guard:
        report.guard_reason = post_heal_guard
        if _should_defer_guard_full(
            store,
            report,
            full=full,
            allow_full=allow_full,
            headroom_fn=headroom_fn,
            disk_free_fn=disk_free_fn,
        ):
            return
        _build_full_odds_with_heal(store, report)
        return
    report.mode = "incremental"
    _run_incremental_odds(
        store,
        report,
        new_raw,
        meta,
        live_sids=live_sids,
        shift_rows=shift_rows_all,
        repaired_keys=repaired_keys,
    )


def _run_incremental_odds(
    store: CorpusStore,
    report: RematReport,
    new_raw: dict[str, list[RawArtifact]],
    meta: dict[str, dict[str, object]],
    *,
    live_sids: set[str] | None = None,
    shift_rows: dict[str, dict[str, object]] | None = None,
    repaired_keys: Mapping[str, Sequence[str]] | None = None,
) -> None:
    """触及集推导 + 过滤账本 + 分区重写（字节级=全量切片；异常记降级）。"""
    live_sids = live_sids if live_sids is not None else set()
    shift_rows = shift_rows if shift_rows is not None else {}
    new_day_dates = {art.key for art in new_raw.get(srct.DAY_DATASET, [])}
    repaired_odds_sids = {
        key.split("@", 1)[0]
        for dataset in srct.ODDS_FAMILY
        for key in (repaired_keys or {}).get(dataset, ())
    }
    new_odds_sids = {
        art.key.split("@", 1)[0]
        for dataset in srct.ODDS_FAMILY
        for art in new_raw.get(dataset, [])
    } | repaired_odds_sids
    day_sids = {sid for sid, row in meta.items() if str(row["day"]) in new_day_dates}
    partitions = {_partition_of(sid, meta) for sid in new_odds_sids | day_sids}
    # live 锚漂移（票 03 F2）：当期班行跨拍改档（league/kickoff 修正）时
    # 旧分区无从从现行数据推导——sidecar 记末次发射分区，差分并入触及
    # （sqlite 读，无 bronze 面——与下方日页 bronze 读分流）
    last_live = store.live_sid_partitions()
    for sid in new_odds_sids:
        previous = last_live.get(sid)
        if previous is not None and previous != _partition_of(sid, meta):
            partitions.add(previous)
    ledgers: dict[str, dict[str, int]] = {}
    try:
        # 票 03 C5：日页 bronze 读与扫描/读账、重建同 try——无锁读者撞
        # 拍班/夜班并发追加的撕裂 gzip member（EOFError）降级+下轮重试，
        # 不炸整轮；读者不加 LOCK_SH（会卡追加数分钟，审计裁决）
        if day_sids:
            # 新日页解锁孤儿：_unknown 必须重写（迁出行驻留），与迁入分区
            # 成对；重挂场次的"迁移出分区"（旧页联赛/开球界）同并入——排除
            # 新日页复算旧元数据可得其原分区（correctness-review F1：真实↔
            # 真实迁移无 _unknown 式特判，漏触及=旧分区残留该 sid 行）
            day_rows = silver.latest_bronze_rows(
                store,
                srct.SRCT_PROVIDER,
                srct.DAY_DATASET,
                srct.BRONZE_VERSIONS[srct.DAY_DATASET],
            )
            old_meta = {
                str(row["sid"]): row
                for row in srct_silver.fixture_rows_from(
                    {k: v for k, v in day_rows.items() if k not in new_day_dates}
                )[0]
            }
            partitions.update(_partition_of(sid, old_meta) for sid in day_sids)
            # live 锚→日页接管（票 03）：旧分区在当期班侧而非旧日页——
            # old_meta 无此 sid 行（此前无日页），漏触及=live 旧分区残留该
            # sid 行，树与全量分叉。从当期班全量行推导（接管后 live_only
            # 已不含该 sid）
            partitions.update(
                _partition_of(sid, shift_rows) for sid in day_sids if sid in shift_rows
            )
        if day_sids or (new_odds_sids & live_sids):
            # _unknown 成对重写（票 11 F1 语义 + 票 03 扩充）：新日页解锁或
            # 当期班兜底锚定的迁出同样要求 _unknown 清驻留——漏触及=旧分区
            # 残留该 sid 行，树与全量分叉
            partitions.add(_UNKNOWN_PARTITION)
        report.affected_partitions = sorted(
            f"season={season}/competition={competition}"
            for season, competition in partitions
        )
        for dataset in srct.ODDS_FAMILY:
            version = srct.BRONZE_VERSIONS[dataset]
            bronze_set = store.bronze_sids(srct.SRCT_PROVIDER, dataset, version)
            targets = {
                sid for sid in bronze_set if _partition_of(sid, meta) in partitions
            }
            report.target_sids += len(targets)
            ledgers[dataset] = silver.latest_bronze_ledger_filtered(
                store, srct.SRCT_PROVIDER, dataset, version, targets
            )
        odds_report = srct_odds.build_odds_change_events(
            store, ledgers=ledgers, clean_stale=False, write_meta=False, meta=meta
        )
        _prune_drained_partitions(store, partitions, odds_report.partition_keys)
        # Ticket 11 Fix E: targeted live market_quote refresh for touched partitions.
        market_touched = (
            {
                art.key.split("@", 1)[0]
                for dataset in (srct.ASIANODDS_DATASET, srct.OVERDOWN_DATASET)
                for art in new_raw.get(dataset, [])
            }
            | {
                key.split("@", 1)[0]
                for dataset in (srct.ASIANODDS_DATASET, srct.OVERDOWN_DATASET)
                for key in (repaired_keys or {}).get(dataset, ())
            }
            | day_sids
        )
        if market_touched:
            market_partitions = {_partition_of(sid, meta) for sid in market_touched}
            if day_sids or (market_touched & live_sids):
                market_partitions.add(_UNKNOWN_PARTITION)
            mq_report = srct_market.refresh_market_quotes_for_partitions(
                store, market_partitions, meta=meta
            )
            report.market_quote = asdict(mq_report)
    except Exception as exc:
        logger.warning("srct-remat odds 增量降级：{}", exc)
        report.degraded.append(f"odds_incremental: {type(exc).__name__}")
        report.mode = "degraded"
        return
    report.odds = asdict(odds_report)
    _write_incremental_meta(store, report, odds_report)


def _prune_drained_partitions(
    store: CorpusStore,
    affected: set[tuple[str, str]],
    written_keys: list[str],
) -> None:
    """
    触及集内零行分区的定向清理（全量 remove_stale 语义的增量切片）。

    触及=本轮判定需要重导的分区；产出零行（孤儿全部迁出/联赛面清空）时
    全量重建不会留下该分区目录，增量同样必须删——未触及分区绝不动。
    删除核=silver.delete_partition_dir（与 remove_stale 一份语义）。
    """
    drained: set[tuple[str, str]] = set()
    for key in written_keys:
        season_w, _, competition_w = key.partition("/")
        drained.add((season_w, competition_w))
    root = store.silver_path(srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
    for season, competition in affected - drained:
        silver.delete_partition_dir(
            root / f"season={season}" / f"competition={competition}"
        )


def _odds_version_reason(store: CorpusStore) -> str:
    """
    盘上欧赔 Silver 的版本戳与现行转换不一致 → 全量（空串=一致或尚无产物）。

    增量只重写触及分区：转换版本升了而不全量，未触及分区会留着旧定年
    （correctness V2：v4 修的回推一年在历史分区里原样留存）。
    """
    meta = publications.dataset_meta(store, srct.SRCT_PROVIDER, srct_odds.ODDS_DATASET)
    on_disk = str(meta.get("silver_version") or "")
    if not on_disk or on_disk == srct_odds.ODDS_SILVER_VERSION:
        return ""
    current = srct_odds.ODDS_SILVER_VERSION
    return f"欧赔 Silver 版本 {on_disk}≠{current}（转换已变，全量重定年）"


def _guard_reason(
    store: CorpusStore,
    *,
    full: bool,
    state: dict[str, object] | None,
    new_raw: dict[str, list[RawArtifact]],
    recorded: dict[str, dict[str, object]],
    repaired_keys: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """全量兜底触发原因（空串=增量可解）。"""
    if full:
        return "强制全量（--full）"
    if state is None:
        return "无状态行（首次运行）"
    version_reason = _odds_version_reason(store)
    if version_reason:
        return version_reason
    count_reason = _count_guard_reason(
        store, new_raw, recorded, repaired_keys=repaired_keys
    )
    if count_reason:
        return count_reason
    if _night_repaired_since(store, str(state["updated_at"])):
        return "夜班摘要报 bronze_repaired"
    return ""


def _deferred_low_headroom(
    store: CorpusStore,
    report: RematReport,
    *,
    full: bool,
    headroom_fn: Callable[[], int] | None,
    disk_free_fn: Callable[[Path], int] | None = None,
) -> bool:
    """票 13 + 单盘磁盘护栏：护栏全量前内存与磁盘余量探测（--full 不拦）。"""
    if full or not report.guard_reason:
        return False
    try:
        headroom = headroom_fn() if headroom_fn is not None else headroom_bytes()
    except OSError:
        # 探测自身不许成为 08:10 无人值守路径的新死因（票 13 correctness
        # F1）——fail-open 照走全量，宁可回到护栏前行为也不静默断链
        logger.warning("srct-remat 余量探测失败（OSError），跳过余量检查照走全量")
        headroom = FULL_REMAT_MIN_HEADROOM_BYTES
    if headroom < FULL_REMAT_MIN_HEADROOM_BYTES:
        report.mode = "deferred"
        report.degraded.append(
            f"full_deferred_low_headroom: {headroom / 1024**3:.1f}GiB"
        )
        logger.warning(
            "srct-remat 护栏全量推迟：余量 {:.1f}GiB < {}GiB（停栈安静全量；水位不推下轮重做）",  # noqa: E501
            headroom / 1024**3,
            FULL_REMAT_MIN_HEADROOM_BYTES // 1024**3,
        )
        return True
    try:
        free_disk = (
            disk_free_fn(store.root)
            if disk_free_fn is not None
            else disk_free_bytes(store.root)
        )
    except OSError:
        logger.warning("srct-remat 磁盘余量探测失败（OSError），跳过磁盘检查照走全量")
        return False
    if free_disk >= FULL_REMAT_MIN_FREE_DISK_BYTES:
        return False
    report.mode = "deferred"
    report.degraded.append(f"full_deferred_low_disk: {free_disk / 1024**3:.1f}GiB")
    logger.warning(
        "srct-remat 护栏全量推迟：磁盘空闲 {:.1f}GiB < {}GiB（防 spill 撑爆单盘；水位不推下轮重做）",  # noqa: E501
        free_disk / 1024**3,
        FULL_REMAT_MIN_FREE_DISK_BYTES // 1024**3,
    )
    return True


def _should_defer_guard_full(
    store: CorpusStore,
    report: RematReport,
    *,
    full: bool,
    allow_full: bool,
    headroom_fn: Callable[[], int] | None,
    disk_free_fn: Callable[[Path], int] | None,
) -> bool:
    """护栏升级全量前的统一让位门禁（拍后钩子禁全量 + 内存/磁盘余量熔断）。"""
    if not report.guard_reason:
        return False
    if not allow_full:
        report.mode = "deferred"
        report.degraded.append(
            f"{FULL_DEFERRED_POST_BEAT_PREFIX} {report.guard_reason}"
        )
        logger.warning(
            "srct-remat 拍后增量让位（需全量，留待定时 srct-remat 子进程执行）：{}",
            report.guard_reason,
        )
        return True
    return _deferred_low_headroom(
        store,
        report,
        full=full,
        headroom_fn=headroom_fn,
        disk_free_fn=disk_free_fn,
    )


def run_remat(
    store: CorpusStore,
    *,
    full: bool = False,
    allow_full: bool = True,
    lock_held: bool = False,
    headroom_fn: Callable[[], int] | None = None,
    disk_free_fn: Callable[[Path], int] | None = None,
) -> RematReport:
    """
    一轮增量物化：水位快照 → 门控重建（fixture/xg/odds）→ 成功才推水位。

    full=True 强制全量（维护口径；护栏命中自动同路）。store 由调用方开合
    （cli/flow 共用；测试注入临时树）。lock_held=True 时调用方已持有
    ``silver_build_lock``（如早间六段编排流），跳过重复抢锁避免自撞。
    headroom_fn / disk_free_fn 注入内存与磁盘余量探测（测试用；护栏场景余量不足
    全量直接 deferred，见票 13）。
    """
    report = RematReport(built_at=utc_now_iso())
    if lock_held:
        return _run_remat_locked(
            store,
            report,
            full=full,
            allow_full=allow_full,
            headroom_fn=headroom_fn,
            disk_free_fn=disk_free_fn,
        )
    run_token = uuid.uuid4().hex
    holder = store.try_acquire_remat_lock(
        stale_after_seconds=REMAT_LOCK_STALE_SECONDS, run_token=run_token
    )
    if holder is not None:
        # 拍后增量钩子与 08:10 全量并发（F1）：锁被占零动作早退——全量
        # 整轮成功推水位后，下一拍自然回增量
        report.busy = f"pid={holder['holder_pid']} since={holder['started_at']}"
        logger.warning("srct-remat 锁被占，本轮跳过：{}", report.busy)
        return report
    try:
        return _run_remat_locked(
            store,
            report,
            full=full,
            allow_full=allow_full,
            headroom_fn=headroom_fn,
            disk_free_fn=disk_free_fn,
        )
    finally:
        _release_quietly(store, run_token)


def _release_quietly(store: CorpusStore, run_token: str) -> None:
    """
    释放锁但不让释放故障掩盖正体异常（correctness F1，票 02）。

    释放侧 sqlite 故障只告警：锁行留驻由 6h 过期兜底（fail-safe 方向，
    互斥性不破），根因异常原样上抛。
    """
    try:
        store.release_remat_lock(run_token)
    except sqlite3.Error as exc:
        logger.warning(
            "remat 锁释放失败（留驻由 {}h 过期兜底）：{}",
            REMAT_LOCK_STALE_SECONDS // 3600,
            exc,
        )


class RematLockBusy(GoalxError):
    """Silver 树构建锁被占（票 02）：holder=持锁行（人读早退信息）。"""

    default_http_status = 409

    def __init__(self, holder: dict[str, object]) -> None:
        self.holder = holder
        super().__init__(f"pid={holder['holder_pid']} since={holder['started_at']}")


@contextmanager
def silver_build_lock(store: CorpusStore) -> Generator[None]:
    """
    Silver 树构建互斥（票 02）：与 run_remat 同一把 srct_remat_lock。

    定时（srct-remat 08:10 / gold-rebuild 08:40）与手工（cli srct-odds /
    srct-market / srct-silver）写入口共用——并发重建同一 silver 面会
    StreamingPartitions 互相覆盖（P1-2）。被占即 raise RematLockBusy（调用
    方裁决行为：手工=立即退出报持锁信息，定拍=deferred 让位）。
    """
    run_token = uuid.uuid4().hex
    holder = store.try_acquire_remat_lock(
        stale_after_seconds=REMAT_LOCK_STALE_SECONDS, run_token=run_token
    )
    if holder is not None:
        raise RematLockBusy(holder)
    try:
        yield
    finally:
        _release_quietly(store, run_token)


def _run_with_bronze_heal(
    store: CorpusStore,
    report: RematReport,
    *,
    label: str,
    datasets: tuple[str, ...],
    fn: Callable[[], dict[str, object]],
) -> dict[str, object]:
    """执行单个构建面；遇压缩损坏先隔离自愈并当轮重试一次。"""
    for attempt in range(2):
        try:
            return fn()
        except (EOFError, OSError, zlib.error, UnicodeDecodeError, ValueError) as exc:
            if attempt == 0 and _try_heal_srct_bronze(store, report, datasets):
                continue
            logger.warning("srct-remat {} 降级：{}", label, exc)
            report.degraded.append(f"{label}: {type(exc).__name__}")
            report.mode = "degraded"
            return {}
        except Exception as exc:
            logger.warning("srct-remat {} 降级：{}", label, exc)
            report.degraded.append(f"{label}: {type(exc).__name__}")
            report.mode = "degraded"
            return {}
    return {}


def _resolve_guard_or_heal(
    store: CorpusStore,
    report: RematReport,
    *,
    full: bool,
    state: dict[str, object] | None,
    new_raw: dict[str, list[RawArtifact]],
    recorded: dict[str, dict[str, object]],
    repaired_keys: Mapping[str, Sequence[str]] | None = None,
) -> bool:
    """计算全量兜底护栏；遇损坏 Bronze 自动隔离自愈后重试一次。"""
    try:
        report.guard_reason = _guard_reason(
            store,
            full=full,
            state=state,
            new_raw=new_raw,
            recorded=recorded,
            repaired_keys=repaired_keys,
        )
        return True
    except (EOFError, OSError, zlib.error, UnicodeDecodeError, ValueError):
        if not _try_heal_srct_bronze(store, report, REMAT_DATASETS):
            report.mode = "degraded"
            report.degraded.append("guard_bronze_corrupt")
            return False
        try:
            report.guard_reason = _guard_reason(
                store,
                full=full,
                state=state,
                new_raw=new_raw,
                recorded=recorded,
                repaired_keys=repaired_keys,
            )
            return True
        except (EOFError, OSError, zlib.error, UnicodeDecodeError, ValueError) as exc:
            logger.warning("srct-remat 护栏自愈后仍失败：{}", exc)
            report.mode = "degraded"
            report.degraded.append(f"guard_bronze_corrupt: {type(exc).__name__}")
            return False


def _run_remat_locked(
    store: CorpusStore,
    report: RematReport,
    *,
    full: bool,
    allow_full: bool = True,
    headroom_fn: Callable[[], int] | None,
    disk_free_fn: Callable[[Path], int] | None = None,
) -> RematReport:
    state = store.remat_state()
    recorded: dict[str, dict[str, object]] = (
        json.loads(str(state["bronze_sid_counts"])) if state else {}
    )
    last_rowid = cast("int", state["last_rowid"]) if state else 0
    repaired_keys, consumed_repair_seq = CorpusStore.extract_pending_repairs(
        state, provider=srct.SRCT_PROVIDER, datasets=REMAT_DATASETS
    )
    report.repaired_raw = {
        dataset: len(keys) for dataset, keys in repaired_keys.items()
    }
    report.last_rowid, report.watermark = store.raw_artifacts_high_water(
        srct.SRCT_PROVIDER
    )
    new_raw = store.raw_artifacts_since(srct.SRCT_PROVIDER, REMAT_DATASETS, last_rowid)
    report.new_raw = {dataset: len(rows) for dataset, rows in new_raw.items()}
    if not _resolve_guard_or_heal(
        store,
        report,
        full=full,
        state=state,
        new_raw=new_raw,
        recorded=recorded,
        repaired_keys=repaired_keys,
    ):
        return report
    if _should_defer_guard_full(
        store,
        report,
        full=full,
        allow_full=allow_full,
        headroom_fn=headroom_fn,
        disk_free_fn=disk_free_fn,
    ):
        return report
    day_new = bool(new_raw.get(srct.DAY_DATASET))
    stats_new = bool(new_raw.get(srct.STATS_DATASET))
    if day_new or full:
        report.fixture = _run_with_bronze_heal(
            store,
            report,
            label="fixture",
            datasets=(srct.DAY_DATASET,),
            fn=lambda: asdict(srct_silver.build_fixture_universe(store)),
        )
        report.apac_fixture = _run_with_bronze_heal(
            store,
            report,
            label="apac_fixture",
            datasets=(srct.DAY_DATASET,),
            fn=lambda: asdict(
                srct_silver.build_apac_fixture_universe(store, full=full)
            ),
        )
    merged = _merged_meta_or_none(store, report)
    if merged is None and _try_heal_srct_bronze(store, report, (srct.DAY_DATASET,)):
        report.degraded = [d for d in report.degraded if not d.startswith("odds_meta:")]
        report.mode = "skip"
        merged = _merged_meta_or_none(store, report)
    if merged is None:
        return report
    meta, live_only, shift_rows_all = merged
    if stats_new or full:
        report.xg = _run_with_bronze_heal(
            store,
            report,
            label="xg",
            datasets=(srct.STATS_DATASET,),
            fn=lambda: asdict(srct_silver.build_xg_observations(store)),
        )
    _run_odds_face(
        store,
        report,
        new_raw,
        meta,
        set(live_only),
        shift_rows_all,
        repaired_keys=repaired_keys,
        full=full,
        allow_full=allow_full,
        headroom_fn=headroom_fn,
        disk_free_fn=disk_free_fn,
    )
    if report.mode == "deferred" or report.degraded:
        if report.degraded:
            logger.warning(
                "srct-remat 未推进水位（mode={}，明细={}）",
                report.mode,
                report.degraded,
            )
        return report
    counts: dict[str, dict[str, object]] = {
        dataset: {
            "version": srct.BRONZE_VERSIONS[dataset],
            "count": store.bronze_sid_count(
                srct.SRCT_PROVIDER, dataset, srct.BRONZE_VERSIONS[dataset]
            ),
        }
        for dataset in srct.ODDS_FAMILY
    }
    _writeback_live_partitions(store, meta, live_only)
    store.upsert_remat_state(
        report.watermark,
        report.last_rowid,
        json.dumps(counts, ensure_ascii=False),
        consumed_repair_seq=consumed_repair_seq,
    )
    return report
