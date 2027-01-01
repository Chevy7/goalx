"""
源T 历史时点 as-of 青铜重放（报告审计 2026-11-04 票 04）。

silver odds_change_event 是**最新视图**：每 sid 只保留最新 bronze 信封，
行 observed_at=该信封 fetched_at——再物化（同载荷或变载荷重抓）会把整
段轨迹的观测时刻整体后移，早于最新观测的历史 as-of 查询在 silver 上
"消失"（报告一案例 6：06:00 再物化后查 05:31 从 6 行变 0 行）。

本模块提供读侧最小修复（人裁决 2026-11-04：读侧 as-of bronze 先行，
不引入决策时冻结快照、不做双时态全库改造）：as_of 早于 silver 最新
观测时，从 bronze 选 ``fetched_at <= as_of`` 的**可见信封**（重放语义
=本机当时可见的才进 as-of 决策），走物化同一转换
（srct_odds.kept_1x2_event_rows）产出伪快照行；bronze 追加不删，重放
跨再物化天然稳定。证据回查：伪行 observed_at=可见信封 fetched_at，
(provider, dataset, sid, fetched_at) 即信封指针。

分层（ADR-0008）：本模块在 ingest 层（转换属源T 语料域），产出经
``rows=`` 注入缝进入 data.quote_evidence 的共识/判定——data 层不依赖
ingest，铜/银两路径对消费方同形（SnapshotRow）。

shortcut: 逐 sid 全文件线性扫（GB 级 ~10s 量级）+ 进程内信封缓存
（32 sid FIFO）——检查点/批报告够用；页面热路径恒走 silver 快路径
（as_of ≥ 最新观测不触发本模块）。前瞻评分大批量（票 05）走
batch_asof_rows：wanted sid 集一次扫描摊销。
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from contextlib import AbstractContextManager
from datetime import UTC, datetime, timedelta
from typing import cast

import duckdb
from loguru import logger

from goalx_backend.data import far_rows, silver
from goalx_backend.data import quote_evidence as qe
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import srct, srct_odds
from goalx_backend.db import utc_now_iso

DuckCon = duckdb.DuckDBPyConnection

# 青铜信封进程内缓存：历史重放逐 sid 全文件扫，检查点多时点复用同 sid
# 信封集。键=(语料根, sid, bronze 文件锚 size:mtime)——同根重建/追加
# 都会换锚触发重扫（correctness F2：单调追加下旧缓存本可复用，但非单调
# 回填与同根重建会翻答案，锚判据一视同仁）。
_ENVELOPES_CACHE: dict[tuple[str, str, str], list[dict[str, object]]] = {}
_ENVELOPES_CACHE_MAX = 32


def _cached_envelopes(store: CorpusStore, sid: str) -> list[dict[str, object]]:
    """该 sid 的当前版本 bronze 信封集（文件序=抓取序，带锚键缓存）。"""
    root = str(store.root)
    anchor = store.bronze_anchor(srct.SRCT_PROVIDER, srct.ODDS_DATASET)
    key = (root, sid, anchor)
    cached = _ENVELOPES_CACHE.get(key)
    if cached is None:
        for stale in [k for k in _ENVELOPES_CACHE if k[0] == root and k[1] == sid]:
            _ENVELOPES_CACHE.pop(stale)  # 同根同 sid 旧锚条目不残留
        cached = silver.bronze_envelopes_for_sid(
            store,
            srct.SRCT_PROVIDER,
            srct.ODDS_DATASET,
            srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
            sid,
        )
        if len(_ENVELOPES_CACHE) >= _ENVELOPES_CACHE_MAX:
            _ENVELOPES_CACHE.pop(next(iter(_ENVELOPES_CACHE)))
        _ENVELOPES_CACHE[key] = cached
    return cached


def _ms_to_iso(ms: int | None) -> str | None:
    """毫秒 epoch → UTC iso 秒（与 silver 路径伪行时间格式一致）。"""
    return (
        datetime.fromtimestamp(ms / 1000, UTC).isoformat(timespec="seconds")
        if ms is not None
        else None
    )


def _visible_envelope(
    envelopes: list[dict[str, object]], cutoff: datetime, exclusive: bool
) -> dict[str, object] | None:
    """文件序（=抓取序）里最后一个 fetched_at 满足 cutoff 的信封。"""
    visible: dict[str, object] | None = None
    for env in envelopes:
        try:
            fetched = qe.parse_ts(str(env["fetched_at"]))
        except ValueError:
            # correctness F1：坏 fetched_at 单信封跳过降级，不炸整份报告
            logger.warning(
                "srct asof bronze: 信封 fetched_at 不可解析, 跳过: {!r}",
                env.get("fetched_at"),
            )
            continue
        if (fetched < cutoff) if exclusive else (fetched <= cutoff):
            visible = env
    return visible


def _books_from_event_rows(
    rows: list[dict[str, object]], floor: datetime | None
) -> dict[str, tuple[float, float, float, str, str]]:
    """
    事件行 → 逐书 as-of 三向（ROW_NUMBER 的 python 镜像，与 qe 读桥同改）。

    远期行（``published_at`` 早于行自带 ``kickoff`` 300 天以上）在读侧隔离，
    与 Silver 读桥同一把尺（:mod:`goalx_backend.data.far_rows`）；行没有开球
    （孤儿场信封）判不了，照常参与。
    """
    isolated = 0
    sid: str | None = None

    def rank(row: dict[str, object]) -> tuple[bool, int, int, int]:
        # ROW_NUMBER 的 ORDER BY：published DESC NULLS LAST / observed / order
        pub = cast("int | None", row["published_at"])
        return (
            pub is not None,
            pub or 0,
            int(cast("int", row["observed_at"])),
            int(cast("int | None", row["source_order"]) or 0),
        )

    best: dict[str, dict[str, object]] = {}
    for row in rows:
        observed_ms = cast("int | None", row["observed_at"])
        published_ms = cast("int | None", row["published_at"])
        if observed_ms is None or (
            published_ms is not None and published_ms > observed_ms
        ):
            continue
        if (
            floor is not None
            and datetime.fromtimestamp(observed_ms / 1000, UTC) < floor
        ):
            continue
        if far_rows.is_far(
            cast("int | None", row["published_at"]),
            cast("int | None", row.get("kickoff")),
        ):
            isolated += 1
            sid = str(row["sid"])
            continue
        book = str(row["bookmaker_id"])
        current = best.get(book)
        if current is None or rank(row) > rank(current):
            best[book] = row
    by_book: dict[str, tuple[float, float, float, str, str]] = {}
    for book, row in best.items():
        home, draw, away = row["odds_home"], row["odds_draw"], row["odds_away"]
        if home is None or draw is None or away is None:
            continue
        pub_iso = _ms_to_iso(cast("int | None", row["published_at"]))
        obs_iso = _ms_to_iso(int(cast("int", row["observed_at"])))
        if obs_iso is None:
            continue
        captured = pub_iso if pub_iso is not None else obs_iso
        by_book[book] = (
            float(cast("float", home)),
            float(cast("float", draw)),
            float(cast("float", away)),
            captured,
            obs_iso,
        )
    far_rows.note_isolated(sid, isolated, where="srct_asof bronze replay")
    return by_book


def _utc_from_duck(value: object) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(float(value) / 1000.0, tz=UTC)
    dt = cast("datetime", value)
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def asof_rows(
    store: CorpusStore,
    duck_con: DuckCon,
    sid: str,
    as_of: str,
    *,
    exclusive: bool = False,
    max_age_seconds: float | None = None,
) -> list[qe.SnapshotRow] | None:
    """
    历史时点青铜重放；None=不适用（调用方走 silver 最新视图路径）。

    触发条件：silver 有该 sid 行且 as_of 严格早于其最新观测——此时
    silver 行 observed_at 全部晚于 as_of，最新视图无法回答"当时可见
    什么"。bronze 无信封（版本漂移等）同样返回 None（不劣于修复前）。
    as_of 早于首抓时返回 []（当时本机零可见，空真不冒充）。
    """
    cutoff = qe.parse_ts(as_of)
    try:
        top = duck_con.execute(
            "SELECT epoch_ms(MAX(observed_at)), "
            "epoch_ms(MAX(kickoff)) FROM odds_change_event WHERE sid=?",
            [sid],
        ).fetchone()
    except duckdb.Error as exc:
        logger.warning("srct asof bronze: silver max probe degraded: {}", exc)
        return None
    if top is None or top[0] is None:
        return None  # silver 无该 sid 行：不劣于现状，回退既有路径
    top_obs = _utc_from_duck(top[0])
    if top_obs is None or cutoff >= top_obs:
        return None  # silver 无该 sid 行或 as_of 不早于最新观测（快路径）
    envelopes = _cached_envelopes(store, sid)
    if not envelopes:
        return None
    visible = _visible_envelope(envelopes, cutoff, exclusive)
    if visible is None:
        return []
    kickoff_ms = _kickoff_ms(_utc_from_duck(top[1]))
    scratch = srct_odds.SilverOddsReport(built_at=utc_now_iso())
    rows = srct_odds.kept_1x2_event_rows(visible, kickoff_ms, scratch)
    floor = cutoff - timedelta(seconds=max_age_seconds) if max_age_seconds else None
    return qe.pseudo_rows_capped(duck_con, _books_from_event_rows(rows, floor))


def _kickoff_ms(kickoff: object) -> int | None:
    """Silver 探针的开球标量（None/不可解 → None）。"""
    moment = cast("datetime | None", kickoff)
    return int(moment.timestamp() * 1000) if moment is not None else None


def _envelope_rows(
    env: dict[str, object],
    kickoff_ms: int | None,
    duck_con: DuckCon,
    scratch: srct_odds.SilverOddsReport,
) -> list[qe.SnapshotRow]:
    """Bronze 信封 → 伪快照行（kept 事件行 → 逐书 as-of 三向 → 书集截断）。"""
    return qe.pseudo_rows_capped(
        duck_con,
        _books_from_event_rows(
            srct_odds.kept_1x2_event_rows(env, kickoff_ms, scratch), None
        ),
    )


def envelope_rows_lookup(
    store: CorpusStore,
    duck_con: DuckCon,
    sids: Iterable[str],
    *,
    on_error: Callable[[str], None] | None = None,
) -> Callable[[str, str], list[tuple[str, list[qe.SnapshotRow]]]]:
    """
    锚前收到的各 bronze 信封逐个重放的批查询函数。

    返回 ``(sid, as_of) → [(本机收到时刻, 该信封的伪快照行)]``：一次 bronze 扫描
    建好这些 sid 的信封（文件序=抓取序），调用方按 ``(sid, as_of)`` 反复查。
    与 ``asof_rows`` 同一转换（:func:`_envelope_rows`），只是不只取最后一封：
    冻结基准的重放审计逐封比对，分清「锚后才发布进 Silver」（早一封精确复现
    冻结值）与「现存输入确实解释不了」。没扫到信封的 sid 返回空表。Silver 探针读
    失败时原因交给 ``on_error``（原件照扫——过滤集是要查的 sid，不是探针的结果；
    开球拿不到就按没有开球重放）。

    shortcut: 扫描时就把每封信封换成伪快照行、只留行不留信封（整页载荷不攒
    内存；逐书三向每封几十行），锚后才收到的信封也一并换了——全量审计
    （数百 sid）换的是 CPU；要再省就先把各 sid 最晚的 as_of 传进来跳过换。
    """
    wanted = sorted(set(sids))
    probe = _silver_max_probe_batch(duck_con, wanted, on_error=on_error)
    # (本机收到时刻, 其 ISO 形, 该信封的伪快照行)：时刻按 datetime 比，不按串比
    by_sid: dict[str, list[tuple[datetime, str, list[qe.SnapshotRow]]]] = {}
    scratch = srct_odds.SilverOddsReport(built_at=utc_now_iso())
    for env in silver.iter_bronze_envelopes_for_sids(
        store,
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        set(wanted),
    ):
        sid = str(env["sid"])
        try:
            fetched = qe.parse_ts(str(env["fetched_at"]))
        except ValueError:
            continue
        top = probe.get(sid)
        by_sid.setdefault(sid, []).append(
            (
                fetched,
                fetched.isoformat(timespec="seconds"),
                _envelope_rows(
                    env,
                    _kickoff_ms(top[1] if top is not None else None),
                    duck_con,
                    scratch,
                ),
            )
        )

    def lookup(sid: str, as_of: str) -> list[tuple[str, list[qe.SnapshotRow]]]:
        cutoff = qe.parse_ts(as_of)
        return [
            (fetched_iso, rows)
            for fetched, fetched_iso, rows in by_sid.get(sid, ())
            if fetched <= cutoff
        ]

    return lookup


# IN 绑定分块（duckdb 绑定参数上限独立于 SQLite，取同量级保守值）
_SID_IN_CHUNK = 900


def _silver_max_probe_batch(
    duck_con: DuckCon,
    sids: list[str],
    *,
    on_error: Callable[[str], None] | None = None,
) -> dict[str, tuple[datetime, datetime | None]]:
    """
    Silver 逐 sid (最新观测, 最新开球) 一次批查（分块 IN，探测降级空表）。

    ``on_error`` 给定时把降级原因交给它（空≠无：空表既可能是读失败也可能
    是真没有，调用方要区分时据此具名）。
    """
    probe: dict[str, tuple[datetime, datetime | None]] = {}
    try:
        for i in range(0, len(sids), _SID_IN_CHUNK):
            chunk = sids[i : i + _SID_IN_CHUNK]
            ph = ", ".join("?" for _ in chunk)
            sql = (
                "SELECT sid, epoch_ms(MAX(observed_at)), "  # noqa: S608
                "epoch_ms(MAX(kickoff)) FROM odds_change_event"
                f" WHERE sid IN ({ph}) GROUP BY sid"
            )
            rows = duck_con.execute(sql, chunk).fetchall()
            for r in rows:
                obs = _utc_from_duck(r[1])
                if obs is not None:
                    probe[str(r[0])] = (obs, _utc_from_duck(r[2]))
    except duckdb.Error as exc:
        logger.warning("srct asof bronze: silver max probe (batch) degraded: {}", exc)
        if on_error is not None:
            on_error(f"srct silver max probe: {exc}")
        return {}
    return probe


def _scan_visible_envelopes(
    store: CorpusStore,
    pending_by_sid: dict[str, list[tuple[str, datetime]]],
) -> tuple[dict[tuple[str, str], dict[str, object]], set[str]]:
    """
    单遍 bronze 扫（票 05 摊销主体）：逐 (sid, as_of) 留最后可见信封。

    返回 ((sid, as_of) → 可见信封, 出现过信封的 sid 集)。重放内存 =
    每请求一对信封（文件序后者覆盖前者）。
    """
    visible: dict[tuple[str, str], dict[str, object]] = {}
    seen: set[str] = set()
    for env in silver.iter_bronze_envelopes_for_sids(
        store,
        srct.SRCT_PROVIDER,
        srct.ODDS_DATASET,
        srct.BRONZE_VERSIONS[srct.ODDS_DATASET],
        set(pending_by_sid),
    ):
        sid = str(env["sid"])
        seen.add(sid)
        try:
            fetched = qe.parse_ts(str(env["fetched_at"]))
        except ValueError:
            # correctness F1 同款：坏 fetched_at 单信封跳过降级，不炸整批
            logger.warning(
                "srct asof bronze: 信封 fetched_at 不可解析, 跳过: {!r}",
                env.get("fetched_at"),
            )
            continue
        for as_of, cutoff in pending_by_sid[sid]:
            if fetched <= cutoff:
                visible[(sid, as_of)] = env  # 文件序后者胜=当时最新可见
    return visible, seen


def _pending_replay(
    pairs: list[tuple[str, str]],
    probe: dict[str, tuple[datetime, datetime | None]],
) -> tuple[dict[tuple[str, str], datetime], dict[str, list[tuple[str, datetime]]]]:
    """
    请求分诊：哪些 (sid, as_of) 需要青铜重放。

    返回 (cutoffs, pending_by_sid)。silver 无该 sid 行 / as_of 不早于最新
    观测（silver 快路径）/ 脏 as_of（correctness F2 单对跳过降级）都不进。
    """
    cutoffs: dict[tuple[str, str], datetime] = {}
    pending_by_sid: dict[str, list[tuple[str, datetime]]] = {}
    for sid, as_of in pairs:
        top = probe.get(sid)
        if top is None:
            continue  # silver 无该 sid 行：不劣于现状
        try:
            cutoff = qe.parse_ts(as_of)
        except ValueError:
            # 脏 issued_at 单对降级（不适用→字符串比较口径，与修复前
            # 行为一致），不炸整份报告
            logger.warning("srct asof bronze: as_of 不可解析, 跳过: {!r}", as_of)
            continue
        if cutoff >= top[0]:
            continue  # as_of 不早于最新观测：silver 快路径
        cutoffs[(sid, as_of)] = cutoff
        pending_by_sid.setdefault(sid, []).append((as_of, cutoff))
    return cutoffs, pending_by_sid


def batch_asof_rows(
    store: CorpusStore,
    duck_con: DuckCon,
    requests: list[tuple[str, str]],
) -> list[list[qe.SnapshotRow] | None]:
    """
    批量历史时点青铜重放（票 05 前瞻评分接线）；返回与 requests 对齐。

    与逐条 ``asof_rows`` 的默认口径同语义（None=不适用回退 silver 路径 /
    []=as_of 早于首抓空真 / 行=可见信封重放；exclusive/max_age_seconds
    前瞻调用面不用，本函数不收），差异只在成本：silver 探针与 bronze
    全文件扫各**一次**摊销到整个请求集（前瞻面数百 sid，逐 sid 扫 GB 级
    文件不可行——srct_asof 模块头 shortcut 兑现）。请求对 (sid, as_of)
    去重，返回按原始 requests 序对齐。
    """
    pairs = list(dict.fromkeys(requests))
    if not pairs:
        return []
    probe = _silver_max_probe_batch(duck_con, sorted({sid for sid, _ in pairs}))
    cutoffs, pending_by_sid = _pending_replay(pairs, probe)
    visible: dict[tuple[str, str], dict[str, object]] = {}
    seen: set[str] = set()
    if pending_by_sid:
        visible, seen = _scan_visible_envelopes(store, pending_by_sid)
    by_pair: dict[tuple[str, str], list[qe.SnapshotRow] | None] = {}
    for sid, as_of in pairs:
        if (sid, as_of) not in cutoffs:
            by_pair[(sid, as_of)] = None  # 不适用：silver 快路径/无行/探针降级
            continue
        if sid not in seen:
            by_pair[(sid, as_of)] = None  # bronze 无信封（版本漂移等）：不劣于修复前
            continue
        env = visible.get((sid, as_of))
        if env is None:
            by_pair[(sid, as_of)] = []  # as_of 早于首抓：空真
            continue
        top = probe[sid]
        scratch = srct_odds.SilverOddsReport(built_at=utc_now_iso())
        by_pair[(sid, as_of)] = _envelope_rows(
            env, _kickoff_ms(top[1]), duck_con, scratch
        )
    return [by_pair[pair] for pair in requests]


def _materialize_unlocked_batch(
    pending: list[tuple[str, str]],
    cutoffs: dict[tuple[str, str], datetime],
    visible: dict[tuple[str, str], dict[str, object]],
    seen: set[str],
    probe: dict[str, tuple[datetime, datetime | None]],
    duck_con: DuckCon | None,
) -> dict[tuple[str, str], list[qe.SnapshotRow] | None]:
    """在短 reader 窗口内把已扫出的可见信封物化为 SnapshotRow。"""
    scratch = srct_odds.SilverOddsReport(built_at=utc_now_iso())
    out: dict[tuple[str, str], list[qe.SnapshotRow] | None] = {}
    for sid, as_of in pending:
        if (sid, as_of) not in cutoffs or duck_con is None or sid not in seen:
            out[(sid, as_of)] = None
        elif (env := visible.get((sid, as_of))) is None:
            out[(sid, as_of)] = []
        else:
            out[(sid, as_of)] = _envelope_rows(
                env, _kickoff_ms(probe[sid][1]), duck_con, scratch
            )
    return out


def unlocked_batch_asof_resolver(
    store: CorpusStore,
    open_reader: Callable[[], object],
) -> Callable[[list[tuple[str, str]]], list[list[qe.SnapshotRow] | None]]:
    """
    锁分离的批量历史时点青铜重放解析器（W0-3 Bug 3）。

    在 DuckDB reader 锁外完成 GB 级 Bronze ``.jsonl.gz`` 全文件扫描，仅在
    ``_silver_max_probe_batch`` 与 ``_envelope_rows`` 两个短查询相里打开
    并立即关闭 ``corpus_duckdb.reader()``，杜绝挡住 08:10 remat 写方。
    """
    cache: dict[tuple[str, str], list[qe.SnapshotRow] | None] = {}

    def _open() -> AbstractContextManager[DuckCon | None]:
        return cast("AbstractContextManager[DuckCon | None]", open_reader())

    def resolve(requests: list[tuple[str, str]]) -> list[list[qe.SnapshotRow] | None]:
        pending = [p for p in dict.fromkeys(requests) if p not in cache]
        if pending:
            with _open() as duck_con:
                if duck_con is None:
                    for pair in pending:
                        cache[pair] = None
                    return [cache[p] for p in requests]
                probe = _silver_max_probe_batch(
                    duck_con, sorted({sid for sid, _ in pending})
                )
            cutoffs, pending_by_sid = _pending_replay(pending, probe)
            # 关键：在无任何 DuckDB reader 持锁的状态下扫描磁盘 Bronze 文件
            visible: dict[tuple[str, str], dict[str, object]] = {}
            seen: set[str] = set()
            if pending_by_sid:
                visible, seen = _scan_visible_envelopes(store, pending_by_sid)
            with _open() as duck_con:
                cache.update(
                    _materialize_unlocked_batch(
                        pending, cutoffs, visible, seen, probe, duck_con
                    )
                )
        return [cache[p] for p in requests]

    return resolve


def batch_asof_resolver(
    store: CorpusStore, duck_con: DuckCon
) -> Callable[[list[tuple[str, str]]], list[list[qe.SnapshotRow] | None]]:
    """
    请求域 memo 批解析器（票 05）：同 (sid, as_of) 只解析一次。

    m3 报告内部多次样本构建共享一实例——已解析对免扫，新 sid 集增量走
    batch_asof_rows。shortcut: 生命周期=单次报告生成（API 请求/CLI 一次
    调用）；跨请求进程级缓存不做（bronze 锚失效已有 _ENVELOPES_CACHE
    先例，前瞻面有延迟读数需求时再挂）。
    """
    cache: dict[tuple[str, str], list[qe.SnapshotRow] | None] = {}

    def resolve(requests: list[tuple[str, str]]) -> list[list[qe.SnapshotRow] | None]:
        pending = [p for p in dict.fromkeys(requests) if p not in cache]
        if pending:
            for pair, rows in zip(
                pending, batch_asof_rows(store, duck_con, pending), strict=True
            ):
                cache[pair] = rows
        return [cache[p] for p in requests]

    return resolve
