"""
市场基准同窗冻结（auto-paper-20261106 票 01，prereg A 节）。

决策锚拍点（12:30/16:30/21:00 北京时，与策略层 auto-v2 共用锚集）对
当日全部竞彩场次 write-once 冻结两条 had 基准：

- jc_official：竞彩官方 SP 三向（原始赔率），取有效观测时刻
  （effective_observed_at 语义）≤ cutoff 的最新行——晚收的价不得凭倒填
  的源调盘时刻（sporttery captured_at）混进锚，观测时刻未知的旧行不进
  （未知不伪造）；只落完整三向，缺口不伪造。prereg「归一化」是评分侧
  比较口径，由原始赔率确定性派生，快照存原始值。
- eu_consensus：欧赔完整三向共识 Shin 概率（评分基准口径，与
  forward_validation.market_baseline_asof 同源同窗）。

「各玩法可得者」落地：主库竞彩捕获面只有 had（sporttery 源），hhad/
ttg/crs/hafu 无捕获行可读——基准按可得者=had 冻结，缺口由评分侧
unknown 差值语义兜住（票 02 不变量），不伪造空基准。

证据版本（quant-data-repair-20261128 票 01）：欧赔共识冻结时把**实际读到的
输入**落 ``evidence`` 列——身份版本（``cutoff_at`` 时点已确认的 sid 与确认
时刻）+ 逐书报价行（三价、源发布时刻、本机收到时刻）。Silver 是最新视图：
锚后才发布进 Silver 的报价，按抓取时刻回看会被读进锚前样本（复审 812：
16:30:28 收到、16:39:32 才发布，锚 16:33:20 读到的是上一版 44.48%，事后回看
成了 49.47%）。同一锚从此有两种重放，各有各的用途：
- **实际可见**=按记录的输入重算（:func:`replay_eu_consensus` 的 ``recorded``）
  ——决策当时真正读到的版本，严格回放只认它；
- **源时钟**=按当前语料里 ``published_at``/``observed_at`` ≤ 锚的报价重算
  （``source_clock``）——历史源端研究用，不保证当时已发布。
旧行没有记录=严格重放资格未知，不回填猜测；原件信封能精确解释差异的逐条
给出（``envelopes``）。

market_baseline_snapshots 表归本模块（ADR-0008）；UNIQUE 键吸收同锚重跑
（write-once：重跑只补缺席行，不改既有值）。快照是证据非缓存——
cutoff_at 记录真实读数时点，评分侧以它为同窗口径；锚后到价不倒填
（cutoff 由任务层封顶在锚+ANCHOR_GRACE 窗口内，晚到补跑不扩窗）。
"""

from __future__ import annotations

import json
import math
import sqlite3
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from zoneinfo import ZoneInfo

from goalx_backend import odds_math as om
from goalx_backend.data import (
    decision_supply,
    decision_window,
    far_rows,
    mapping,
    quote_evidence,
)
from goalx_backend.data import fixtures as fx_store
from goalx_backend.db import utc_now_iso
from goalx_backend.markets import SELECTIONS

# prereg B 节冻结锚（改动=新协议版本，历史快照永不改写）
ANCHOR_LABELS: tuple[str, ...] = ("12:30", "16:30", "21:00")
# 锚快照读数窗上限：定拍在锚后 3 分钟，窗留 30 分钟吸收抖动/晚到重跑；
# 补跑再晚也只读到锚+30min 的可见价，锚语义不随补跑时刻漂移
ANCHOR_GRACE = timedelta(minutes=30)
BEIJING = ZoneInfo("Asia/Shanghai")


@dataclass
class BaselineFreezeStats:
    """一次锚冻结的计数面（晨检/日志用）。"""

    business_date: str
    anchor_label: str
    fixtures: int = 0
    jc_frozen: int = 0
    eu_frozen: int = 0
    jc_absent: int = 0  # JC 三向不全（该锚可见价不完整，不伪造）
    eu_absent: int = 0  # 无完整共识（未链/书数不足/降级行源空）
    duplicates: int = 0  # 同锚重跑被 UNIQUE 吸收的行数
    #: 读数时被读侧隔离的远期行数（``far_rows``；逐场合计——某场共识因隔离
    #: 整体缺席时计入 ``eu_absent``，这里留下缺席的原因线索）
    isolated_far: int = 0


def anchor_label_at(now: datetime | None = None) -> str | None:
    """当前北京时之前最近的锚标签；早于首锚（12:30）返回 None。"""
    current = now or datetime.now(BEIJING)
    minutes = current.hour * 60 + current.minute
    label: str | None = None
    for anchor in ANCHOR_LABELS:
        hour, minute = (int(part) for part in anchor.split(":"))
        if hour * 60 + minute <= minutes:
            label = anchor
    return label


def effective_cutoff(
    anchor_label: str, business_date: str, now: datetime | None = None
) -> str:
    """
    锚快照读数截止：min(当下, 锚时刻+30min 窗)。

    晚到补跑不把补跑时刻当截止——锚后 >30min 才到的价不进该锚
    （write-once 只防改写不防晚到首冻，窗口封顶补这个洞）。
    """
    hour, minute = (int(part) for part in anchor_label.split(":"))
    anchor_at = datetime.fromisoformat(f"{business_date}T00:00:00").replace(
        tzinfo=BEIJING
    ) + timedelta(hours=hour, minutes=minute)
    current = now or datetime.now(BEIJING)
    cutoff = min(current, anchor_at + ANCHOR_GRACE)
    return cutoff.astimezone(UTC).isoformat(timespec="seconds")


def _insert_snapshot(  # noqa: PLR0913 证据列随 source 解释累加（observed/sale_state）
    conn: sqlite3.Connection,
    stats: BaselineFreezeStats,
    *,
    fixture_id: int,
    cutoff_at: str,
    source: str,
    prices: dict[str, Any],
    observed_at: dict[str, str] | None,
    sale_state: str | None,
    evidence: dict[str, Any] | None = None,
) -> bool | None:
    """Write once. A duplicate is False, a different cut for this anchor is absent."""
    cur = conn.execute(
        """
        INSERT OR IGNORE INTO market_baseline_snapshots
        (business_date, fixture_id, anchor_label, cutoff_at, source, market,
         prices, observed_at, sale_state, created_at, evidence)
        SELECT ?, ?, ?, ?, ?, 'had', ?, ?, ?, ?, ?
        WHERE NOT EXISTS (
          SELECT 1 FROM market_baseline_snapshots WHERE business_date=?
          AND fixture_id=? AND anchor_label=? AND market='had' AND cutoff_at<>?
        )
        """,
        (
            stats.business_date,
            fixture_id,
            stats.anchor_label,
            cutoff_at,
            source,
            json.dumps(prices, ensure_ascii=False, sort_keys=True),
            (
                json.dumps(observed_at, ensure_ascii=False, sort_keys=True)
                if observed_at is not None
                else None
            ),
            sale_state,
            utc_now_iso(),
            (
                json.dumps(evidence, ensure_ascii=False, sort_keys=True)
                if evidence is not None
                else None
            ),
            stats.business_date,
            fixture_id,
            stats.anchor_label,
            cutoff_at,
        ),
    )
    if cur.rowcount:
        return True
    existing = conn.execute(
        """SELECT 1 FROM market_baseline_snapshots WHERE business_date=?
           AND fixture_id=? AND anchor_label=? AND market='had' AND source=?""",
        (stats.business_date, fixture_id, stats.anchor_label, source),
    ).fetchone()
    return False if existing else None


#: ``evidence`` 列的形状版本（结构变了换号，读口按号解释）
EVIDENCE_SCHEMA = 1


def eu_evidence(
    identity: mapping.SrctIdentity,
    rows: list[quote_evidence.SnapshotRow] | None,
    silver_built_at: str | None = None,
    *,
    isolated_far: int = 0,
) -> dict[str, Any] | None:
    """
    欧赔共识冻结时实际读到的输入版本（落 ``evidence`` 列）。

    ``books``=逐书 ``[主, 平, 客, 源发布时刻, 本机收到时刻]``（``(sid, 收到时刻)``
    即 bronze 信封指针）；``silver_built_at``=读数时源T 欧赔 Silver 数据集的
    构建戳（产物标识，读不到不伪造）；没有读到行=``None``（旧行语义：严格重放
    资格未知）。``isolated_far``>0 时另记该数：读数时有这么多远期行被读侧隔离
    （:mod:`goalx_backend.data.far_rows`）——``books`` 是隔离后的行，重放按它
    复现；键只在发生隔离时出现，健康行的证据字节不变。
    """
    books = quote_evidence.books_of_rows(rows or [])
    if not books:
        return None
    evidence: dict[str, Any] = {
        "schema": EVIDENCE_SCHEMA,
        "sid": identity.sid,
        "identity_state": identity.state,
        "identity_confirmed_at": identity.confirmed_at,
        "silver_built_at": silver_built_at,
        "books": {book: list(values) for book, values in books.items()},
    }
    if isolated_far > 0:
        evidence["isolated_far"] = isolated_far
    return evidence


def baseline_probs_asof(
    conn: sqlite3.Connection, fixture_id: int, source: str, as_of: str
) -> tuple[str, tuple[float, float, float]] | None:
    """
    as_of 前最近锚的冻结基准（评分侧同窗口径，auto-paper 票 02）。

    prices 按 source 解释：jc_official=原始 SP（归一化由评分侧确定性派生，
    与冻结语义一致）；eu_consensus=Shin 概率。取该场 cutoff_at ≤ as_of 的
    最新一次冻结截止，只在该拍查找两侧。缺一侧则该侧为 None。
    """
    row = conn.execute(
        """
        WITH anchor AS (
          SELECT business_date,anchor_label,cutoff_at FROM market_baseline_snapshots
          WHERE fixture_id=? AND market='had' AND cutoff_at<=?
            AND source IN ('jc_official','eu_consensus')
          ORDER BY cutoff_at DESC,id DESC LIMIT 1
        )
        SELECT prices,anchor_label FROM market_baseline_snapshots
        JOIN anchor USING (business_date,anchor_label,cutoff_at)
        WHERE fixture_id=? AND market='had' AND source=?
        """,
        (fixture_id, as_of, fixture_id, source),
    ).fetchone()
    if row is None:
        return None
    prices = json.loads(str(row["prices"]))
    try:
        raw = tuple(float(prices[sel]) for sel in SELECTIONS)
    except (KeyError, TypeError, ValueError):
        return None
    if any(value <= 0 for value in raw):
        return None
    if source == "jc_official":
        probs: tuple[float, float, float] = cast(
            "tuple[float, float, float]", om.normalized_implied(raw)
        )
    elif source == "eu_consensus":
        probs = cast("tuple[float, float, float]", raw)
    else:
        return None
    return str(row["anchor_label"]), probs


def _intraday_rows(
    page: decision_supply.Page | None,
) -> list[quote_evidence.SnapshotRow]:
    """Store the original update separately. An unstated source time stays empty."""
    if page is None:
        return []
    return quote_evidence.rows_of_books(
        {
            p.bookmaker: (
                *p.values,
                p.moved.isoformat() if p.moved else "",
                page.received.astimezone(UTC).isoformat(),
            )
            for p in page.prices
        }
    )


def _official_input(
    conn: sqlite3.Connection,
    fixture_id: int,
    cut: str,
    window: decision_window.DecisionWindow | None,
) -> tuple[str | None, dict[str, tuple[float, str]], dict[str, Any] | None]:
    if window is None:
        row = fx_store.latest_sale_status_asof(conn, fixture_id, "had", cut)
        return (
            str(row["sale_state"]) if row is not None else None,
            fx_store.latest_odds_by_selection_asof(
                conn, fixture_id, "had", "sporttery", cut
            ),
            None,
        )
    face = window.faces.get(fixture_id)
    if not face or not (market := face.menu.market("had")):
        return None, {}, None
    page = face.page
    return (
        market.sale_state,
        {s: (price, page.seen.isoformat()) for s, price in market.prices.items()},
        {
            "observation_id": page.oid,
            "digest": page.digest,
            "ready": page.ready.isoformat(),
            "match_id": face.menu.match_id,
            "source_change_ms": market.published_at,
        },
    )


def freeze_anchor_baselines(
    conn: sqlite3.Connection,
    *,
    anchor_label: str,
    cutoff_at: str,
    business_date: str | None = None,
    duck_con: quote_evidence.DuckCon | None = None,
    silver_built_at: str | None = None,
) -> BaselineFreezeStats:
    """
    对一个业务日的全部竞彩场次冻结一个锚的 JC SP + 欧赔共识基准。

    ``silver_built_at``=读数时源T 欧赔 Silver 数据集的构建戳（组合根读盘上
    ``_meta`` 供入），随证据落账。定拍准点跑时读到的就是锚时已发布的版本；
    让位后晚跑或补跑读到的可能含锚后才发布的报价——那是「这次真正读到的
    版本」，如实记录，重放时按读数时刻另标晚读。

    纯读无采集副作用：cutoff_at 由调用方给（定拍任务=当下；补跑=显式），
    启用逐拍记录后，两侧均取当时已发布的整页。仅旧锚使用 corpus 批量预取或
    历史快照。sale_state 附锚时最新观测（可缺），
    供评分/策略侧按可购过滤，不在本层裁决。
    """
    if anchor_label not in ANCHOR_LABELS:
        raise ValueError(f"未知锚 {anchor_label!r}（冻结锚集 {ANCHOR_LABELS}）")
    stats = BaselineFreezeStats(
        business_date=business_date or fx_store.beijing_business_date(),
        anchor_label=anchor_label,
    )
    fixtures = fx_store.fixtures_for_business_date(conn, stats.business_date)
    stats.fixtures = len(fixtures)
    # 身份按锚的读数时点判资格（复审 Spec P1）：锚后才确认的链在锚时不可用——
    # 补跑不得拿此刻的确认把晚到的身份写进老锚
    identity_by_fixture = {
        int(f["id"]): mapping.srct_identity(conn, int(f["id"]), as_of=cutoff_at)
        for f in fixtures
    }
    sid_by_fixture = {
        fid: identity.sid for fid, identity in identity_by_fixture.items()
    }
    # 读数期间的远期行隔离记账（读口默认隔离，这里接住随证据落账）
    window = decision_window.read_window(
        conn, set(sid_by_fixture), datetime.fromisoformat(cutoff_at)
    )
    with far_rows.isolation_ledger() as isolation:
        prefetched = (
            quote_evidence.srct_snapshot_rows_bulk(
                duck_con,
                sorted({s for s in sid_by_fixture.values() if s}),
                cutoff_at,
            )
            if window is None and duck_con is not None
            else {}
        )
    stats.isolated_far = isolation.rows
    for fixture in fixtures:
        fixture_id = int(fixture["id"])
        sale_state, jc, receipt = _official_input(conn, fixture_id, cutoff_at, window)
        if all(sel in jc for sel in SELECTIONS):
            frozen = _insert_snapshot(
                conn,
                stats,
                fixture_id=fixture_id,
                cutoff_at=cutoff_at,
                source="jc_official",
                prices={sel: jc[sel][0] for sel in SELECTIONS},
                observed_at={sel: jc[sel][1] for sel in SELECTIONS},
                evidence=receipt,
                sale_state=sale_state,
            )
        else:
            frozen = None
        stats.jc_absent += int(frozen is None)
        stats.jc_frozen += int(frozen is True)
        stats.duplicates += int(frozen is False)
        sid = sid_by_fixture[fixture_id]
        page = window.pages.get(fixture_id, {}).get("1x2") if window else None
        rows = prefetched.get(sid) if sid is not None else None
        if window is not None:
            rows = _intraday_rows(page)
        probs = quote_evidence.eu_consensus_asof(
            conn, fixture_id, cutoff_at, duck_con=duck_con, sid=sid, rows=rows
        )
        if probs is not None:
            evidence = eu_evidence(
                identity_by_fixture[fixture_id],
                rows,
                silver_built_at if window is None else None,
                isolated_far=(isolation.by_sid.get(sid, 0) if sid is not None else 0),
            )
            if page and evidence:
                evidence["intraday"] = page.model_dump(mode="json", exclude={"prices"})
            frozen = _insert_snapshot(
                conn,
                stats,
                fixture_id=fixture_id,
                cutoff_at=cutoff_at,
                source="eu_consensus",
                prices=probs,
                observed_at=None,  # 共识是派生态：窗口=cutoff_at，无逐源时刻可记
                sale_state=sale_state,
                evidence=evidence,
            )
        else:
            frozen = None
        stats.eu_absent += int(frozen is None)
        stats.eu_frozen += int(frozen is True)
        stats.duplicates += int(frozen is False)
    conn.commit()
    return stats


# ---- 重放（quant-data-repair-20261128 票 01）----
#: 重放分类（``replay_eu_consensus`` 的 ``classification``）
REPLAY_RECORDED = "recorded"  # 按记录的输入重算=冻结值（实际可见重放成立）
REPLAY_RECORDED_MISMATCH = "recorded_mismatch"  # 记录在而重算不上：冻结或重放有 bug
REPLAY_LEGACY_MATCH = "legacy_source_clock_match"  # 旧行无记录；按源时钟重算=冻结值
#: 旧行无记录；Silver 当前视图对锚已读不出价（最新视图的观测时刻整体后移），
#: 原件信封按收到时钟（锚前最后一封）复现冻结值
REPLAY_LEGACY_CAPTURE = "legacy_capture_clock_match"
REPLAY_LEGACY_LAG = (
    "legacy_publication_lag_explained"  # 旧行无记录；锚后发布的报价解释差异
)
REPLAY_LEGACY_UNKNOWN = "legacy_unknown"  # 旧行无记录；现存输入解释不了
#: 严格重放资格（``strict_replay``）
STRICT_RECORDED = "recorded"  # 冻结时读到的输入有记录，且读数就在锚的读数窗内
#: 有记录，但读数时刻比截止晚得多（让位后晚跑/补跑）——读到的那版如实留档，
#: 只是它可能含锚后才发布进 Silver 的报价，不冒充锚时可见
STRICT_RECORDED_LATE = "recorded_late_read"
STRICT_UNKNOWN = "unknown"  # 旧行没有记录实际读到的输入
#: 读数时刻与截止相差超过它=晚读（定拍在锚后 3 分钟、窗 30 分钟）
LATE_READ_TOLERANCE = timedelta(minutes=10)

#: 原件信封重放注入缝（实现在 ingest.srct_asof，分层位于本包之上；组合根注入）
EnvelopeRows = Callable[[str, str], list[tuple[str, list[quote_evidence.SnapshotRow]]]]


def _same(probs: dict[str, float] | None, frozen: dict[str, Any]) -> bool | None:
    """重算值与冻结值是否逐位相同（重算不出=None，不冒充相同或不同）。"""
    if probs is None:
        return None
    return all(
        math.isclose(probs[sel], float(frozen[sel]), rel_tol=0, abs_tol=1e-12)
        for sel in SELECTIONS
    )


def _snapshot_row(
    conn: sqlite3.Connection, fixture_id: int, source: str, as_of: str
) -> sqlite3.Row | None:
    """按来源复现单条冻结记录，不参与评分时的跨来源配对。"""
    return conn.execute(
        """
        SELECT * FROM market_baseline_snapshots
        WHERE fixture_id = ? AND source = ? AND market = 'had' AND cutoff_at <= ?
        ORDER BY cutoff_at DESC, id DESC LIMIT 1
        """,
        (fixture_id, source, as_of),
    ).fetchone()


def _load_object(raw: object) -> dict[str, Any]:
    """JSON 文本列 → dict（NULL/坏体/非对象体一律空 dict）。"""
    try:
        loaded: object = json.loads(str(raw)) if raw else None
    except ValueError:
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def _consensus(
    conn: sqlite3.Connection,
    fixture_id: int,
    cutoff_at: str,
    sid: str | None,
    rows: list[quote_evidence.SnapshotRow] | None,
) -> dict[str, float] | None:
    """同一批行 → 共识概率（与冻结同一函数，行只来自调用方指定的版本）。"""
    return quote_evidence.eu_consensus_asof(
        conn, fixture_id, cutoff_at, sid=sid, rows=rows
    )


def _envelope_replays(
    conn: sqlite3.Connection,
    fixture_id: int,
    cutoff_at: str,
    sid: str | None,
    frozen: dict[str, Any],
    envelope_rows: EnvelopeRows | None,
) -> tuple[list[dict[str, Any]], list[quote_evidence.SnapshotRow] | None]:
    """
    锚前收到的原件信封逐封重算：(逐封结果, 锚前最后一封的行)。

    逐封结果标出哪一封精确复现冻结值；最后一封=收到时钟口径的输入（与
    ``srct_asof.asof_rows`` 选的是同一封）。没有信封可重放=``([], None)``。
    """
    if sid is None or envelope_rows is None:
        return [], None
    replayed = envelope_rows(sid, cutoff_at)
    if not replayed:
        return [], None
    out: list[dict[str, Any]] = []
    for fetched_at, rows in replayed:
        probs = _consensus(conn, fixture_id, cutoff_at, sid, rows)
        out.append(
            {
                "fetched_at": fetched_at,
                "matches_frozen": _same(probs, frozen),
                "home": probs["h"] if probs else None,
            }
        )
    return out, replayed[-1][1]


def replay_eu_consensus(
    conn: sqlite3.Connection,
    fixture_id: int,
    as_of: str,
    *,
    duck_con: quote_evidence.DuckCon | None = None,
    envelope_rows: EnvelopeRows | None = None,
    source_rows: list[quote_evidence.SnapshotRow] | None = None,
) -> dict[str, Any] | None:
    """
    重放一条欧赔共识冻结（``as_of`` 前最近锚）：同一锚在几个输入版本下的值。

    ``source_rows``=当前语料里该场 ≤ 锚的报价行，调用方已批量取好时传入（同一
    截止时刻的行一次批查——逐行单查是对全表的一次扫描）；不给且给了 ``duck_con``
    才在此单查。

    - ``recorded``：按冻结时实际读到的输入（``evidence`` 列）重算——实际可见
      重放。``strict_replay`` 只认它；旧行没有记录=``unknown``，不回填猜测。
    - ``source_clock``：按当前语料里源发布/本机收到时刻 ≤ 锚的报价重算
      （``eu_consensus_asof`` 的缺省读法）——历史源端研究口径，锚后才发布进
      Silver 的报价会进来。身份同样按锚时点判。
    - ``bronze_capture``：按原件信封（本机收到时刻 ≤ 锚的最后一封）重算——
      收到时钟口径；``envelopes``：锚前收到的每一封各算一遍，标出哪一封精确
      复现冻结值、哪一封改变了它（``envelope_rows`` 给定时才有）。

    ``classification`` 见 :data:`REPLAY_RECORDED` 起的六个词；``strict_replay``
    只认按记录的重算，且读数时刻须在截止附近（晚读另标）。
    """
    row = _snapshot_row(conn, fixture_id, "eu_consensus", as_of)
    if row is None:
        return None
    cutoff_at = str(row["cutoff_at"])
    frozen: dict[str, Any] = json.loads(str(row["prices"]))
    # 证据列坏体（非对象 JSON）按没有记录处理，不炸读口
    evidence: dict[str, Any] = _load_object(row["evidence"])
    identity = mapping.srct_identity(conn, fixture_id, as_of=cutoff_at)
    sid = identity.sid
    recorded_rows: list[quote_evidence.SnapshotRow] | None = None
    if evidence.get("schema") == EVIDENCE_SCHEMA and evidence.get("books"):
        recorded_rows = quote_evidence.rows_of_books(
            {
                book: (float(v[0]), float(v[1]), float(v[2]), str(v[3]), str(v[4]))
                for book, v in evidence["books"].items()
            }
        )
    # 没有记录就不重算「按记录」——rows=None 会让共识读口静默回落旧 Odds API 快照
    recorded = (
        _consensus(
            conn, fixture_id, cutoff_at, evidence.get("sid") or sid, recorded_rows
        )
        if recorded_rows is not None
        else None
    )
    if source_rows is None and duck_con is not None and sid is not None:
        source_rows = quote_evidence.srct_snapshot_rows_bulk(
            duck_con, [sid], cutoff_at
        ).get(sid)
    # 三种口径不混源：当前语料/原件里没有行就是没有值，不回落旧 Odds API 快照
    source_clock = _consensus(conn, fixture_id, cutoff_at, sid, source_rows or [])
    envelopes, capture_rows = _envelope_replays(
        conn, fixture_id, cutoff_at, sid, frozen, envelope_rows
    )
    bronze = _consensus(conn, fixture_id, cutoff_at, sid, capture_rows or [])
    recorded_match = _same(recorded, frozen) if recorded_rows is not None else None
    source_match = _same(source_clock, frozen)
    last_matches = envelopes[-1]["matches_frozen"] if envelopes else None
    reproducing = [e["fetched_at"] for e in envelopes if e["matches_frozen"]]
    if recorded_match is not None:
        classification = REPLAY_RECORDED if recorded_match else REPLAY_RECORDED_MISMATCH
    elif last_matches is False and reproducing:
        # 早一封精确复现冻结值，而锚前最后一封不是它：冻结时 Silver 还没发布
        # 那一封——差异由发布时差解释
        classification = REPLAY_LEGACY_LAG
    elif source_match:
        classification = REPLAY_LEGACY_MATCH
    elif last_matches:
        # Silver 当前视图对锚已读不出价（每 sid 只留最新信封、观测时刻整体后移
        # 到锚后）；原件按收到时钟复现冻结值
        classification = REPLAY_LEGACY_CAPTURE
    else:
        classification = REPLAY_LEGACY_UNKNOWN
    late_read = (
        datetime.fromisoformat(str(row["created_at"]))
        - datetime.fromisoformat(cutoff_at)
        > LATE_READ_TOLERANCE
    )
    if recorded_rows is None:
        strict_replay = STRICT_UNKNOWN
    elif late_read:
        strict_replay = STRICT_RECORDED_LATE
    else:
        strict_replay = STRICT_RECORDED
    return {
        "fixture_id": fixture_id,
        "anchor_label": str(row["anchor_label"]),
        "cutoff_at": cutoff_at,
        "created_at": str(row["created_at"]),
        "frozen": {sel: float(frozen[sel]) for sel in SELECTIONS},
        "identity_state": identity.state,
        "identity_confirmed_at": identity.confirmed_at,
        "sid": sid,
        "strict_replay": strict_replay,
        "recorded": recorded,
        "recorded_match": recorded_match,
        "source_clock": source_clock,
        "source_clock_match": source_match,
        # False=Silver 当前视图对锚读不出价（最新视图观测时刻已整体后移）
        "source_clock_readable": bool(source_rows),
        "bronze_capture": bronze,
        "bronze_capture_match": _same(bronze, frozen),
        "envelopes": envelopes,
        "classification": classification,
    }


def snapshot_rows(
    conn: sqlite3.Connection,
    *,
    business_date: str | None = None,
    anchor_label: str | None = None,
) -> list[sqlite3.Row]:
    """冻结的欧赔共识行（可按业务日/锚缩域；组合根据此一次取齐要重放的 sid）。"""
    sql = (
        "SELECT fixture_id, cutoff_at FROM market_baseline_snapshots"
        " WHERE source = 'eu_consensus' AND market = 'had'"
    )
    params: list[str] = []
    if business_date is not None:
        sql += " AND business_date = ?"
        params.append(business_date)
    if anchor_label is not None:
        sql += " AND anchor_label = ?"
        params.append(anchor_label)
    return conn.execute(sql + " ORDER BY cutoff_at, fixture_id", params).fetchall()


def snapshots_for_sids(conn: sqlite3.Connection, sids: set[str]) -> list[sqlite3.Row]:
    """证据里引用了这些源T sid 的冻结行（时点审计的下游暴露面；空集=空）。"""
    if not sids:
        return []
    sql = (
        "SELECT business_date, anchor_label, fixture_id, cutoff_at"
        " FROM market_baseline_snapshots"
        " WHERE source = 'eu_consensus' AND market = 'had'"
        " AND json_extract(evidence, '$.sid') IN (SELECT value FROM json_each(?))"
        " ORDER BY cutoff_at, fixture_id"
    )
    return conn.execute(sql, (json.dumps(sorted(sids)),)).fetchall()


def replay_audit(
    conn: sqlite3.Connection,
    *,
    duck_con: quote_evidence.DuckCon | None = None,
    business_date: str | None = None,
    anchor_label: str | None = None,
    envelope_rows: EnvelopeRows | None = None,
) -> dict[str, Any]:
    """
    冻结的欧赔共识逐条重放（只读）：每条的几个版本值 + 分类汇总。

    ``business_date`` / ``anchor_label`` 缩到某个锚（如复审的 11-28 16:30 档）；
    都不给=全部。每条重放以冻结行自己的 ``cutoff_at`` 为 as_of（取到的就是
    那一行），逐条对上 ``replay_eu_consensus``。当前语料的报价行按截止时刻
    分组、每组一次批查（sid 无索引，逐行单查=逐行全表扫）。

    ``isolated_far``：重放期间被读侧隔离的远期行（行数 / sid 总数 / 有界 sid
    清单——零隔离也落显式的 0）；每条重放带自己 sid 名下的行数。调用方在外层
    再套一层 :func:`far_rows.isolation_ledger` 的话，这里逐笔上报，原件信封
    换算时的隔离也一并入外层的账。
    """
    rows = snapshot_rows(conn, business_date=business_date, anchor_label=anchor_label)
    # (冻结行, 锚时点已确认的 sid)：同一截止时刻的 sid 一次批查
    by_cutoff: dict[str, list[tuple[sqlite3.Row, str | None]]] = {}
    for row in rows:
        sid = mapping.srct_identity(
            conn, int(row["fixture_id"]), as_of=str(row["cutoff_at"])
        ).sid
        by_cutoff.setdefault(str(row["cutoff_at"]), []).append((row, sid))
    # corpus 读失败具名带出（空≠无）：读不出的那几路按「没有值」算，汇总里可辨
    degraded: list[str] = []
    replays: list[dict[str, Any]] = []
    with far_rows.isolation_ledger() as isolation:
        for cutoff_at, group in by_cutoff.items():
            batch = (
                quote_evidence.srct_snapshot_rows_bulk(
                    duck_con,
                    sorted({sid for _row, sid in group if sid is not None}),
                    cutoff_at,
                    on_error=degraded.append,
                )
                if duck_con is not None
                else {}
            )
            for row, sid in group:
                # 空表=当前语料里该场 ≤ 锚没有报价（与「没取过」的 None 区分开）
                replay = replay_eu_consensus(
                    conn,
                    int(row["fixture_id"]),
                    cutoff_at,
                    envelope_rows=envelope_rows,
                    source_rows=(batch.get(sid) or []) if sid is not None else [],
                )
                if replay is not None:
                    replays.append(replay)
    for replay in replays:
        sid = replay["sid"]
        replay["isolated_far"] = (
            isolation.by_sid.get(str(sid), 0) if sid is not None else 0
        )
    return {
        "total": len(replays),
        # 非空=有一步读失败，分类按「没有值」算——这份审计不作数
        "degraded": degraded,
        "classification": dict(Counter(r["classification"] for r in replays)),
        "strict_replay": dict(Counter(r["strict_replay"] for r in replays)),
        "identity_state": dict(Counter(r["identity_state"] for r in replays)),
        "isolated_far": isolation.report(),
        # 逐 sid 全量（未截断）：按日分批汇总时跨批求并集用
        "isolated_far_by_sid": dict(isolation.by_sid),
        "replays": replays,
    }


def snapshot_days(
    conn: sqlite3.Connection,
    *,
    business_date: str | None = None,
    anchor_label: str | None = None,
) -> list[str]:
    """
    有欧赔共识冻结行的业务日（升序；缩域参数同 :func:`snapshot_rows`）。

    全量重放审计的批次清单：一次跑完全部冻结行要把所有 sid 的原件信封换算结果
    攒在内存里，按业务日分批后每批只持有当日的场。
    """
    sql = (
        "SELECT DISTINCT business_date FROM market_baseline_snapshots"
        " WHERE source = 'eu_consensus' AND market = 'had'"
    )
    params: list[str] = []
    for clause, value in (
        (" AND business_date = ?", business_date),
        (" AND anchor_label = ?", anchor_label),
    ):
        if value is not None:
            sql += clause
            params.append(value)
    sql += " ORDER BY business_date"
    return [str(row[0]) for row in conn.execute(sql, params)]


#: 「可解释」的重放分类：按记录重算成立，或旧行的差能由源时钟 / 收到时钟 /
#: 发布时差解释。不在集里的两类分列——记录在而重算不上（重放或冻结有 bug）、
#: 现存输入解释不了。
EXPLAINED_CLASSIFICATIONS = frozenset(
    {REPLAY_RECORDED, REPLAY_LEGACY_MATCH, REPLAY_LEGACY_CAPTURE, REPLAY_LEGACY_LAG}
)


def _batch_summary(day: str, report: Mapping[str, Any]) -> dict[str, Any]:
    """一批的汇总档：计数 + 分类 + 读失败（不含逐条重放——那些平铺进总表）。"""
    classification: Counter[str] = Counter(
        cast("dict[str, int]", report["classification"])
    )
    return {
        "business_date": day,
        "total": int(report["total"]),
        "explained": sum(
            count
            for key, count in classification.items()
            if key in EXPLAINED_CLASSIFICATIONS
        ),
        "classification": dict(classification),
        "strict_replay": dict(report["strict_replay"]),
        "identity_state": dict(report["identity_state"]),
        "isolated_far": report["isolated_far"],
        "degraded": list(report["degraded"]),
    }


def merge_replay_audit(
    batches: Sequence[tuple[str, Mapping[str, Any]]],
) -> dict[str, Any]:
    """
    按日分批的逐条重放汇总（每批=一次 :func:`replay_audit` 的报告，带业务日名）。

    计数相加、重放逐条带上业务日平铺进总表、读失败按批具名（``<业务日>: <原因>``，
    哪一批不作数一目了然）、隔离行跨批按 sid 求并。与单批报告同形（``total`` /
    ``degraded`` / ``classification`` / ``strict_replay`` / ``identity_state`` /
    ``isolated_far`` / ``replays``），另多 ``explained`` / ``unexplained`` /
    ``recorded_mismatch`` / ``batches``。
    """
    classification: Counter[str] = Counter()
    strict: Counter[str] = Counter()
    identity: Counter[str] = Counter()
    isolated: dict[str, int] = {}
    degraded: list[str] = []
    replays: list[dict[str, Any]] = []
    summaries: list[dict[str, Any]] = []
    for day, report in batches:
        classification.update(report["classification"])
        strict.update(report["strict_replay"])
        identity.update(report["identity_state"])
        isolated.update(report["isolated_far_by_sid"])
        degraded.extend(f"{day}: {reason}" for reason in report["degraded"])
        replays.extend({"business_date": day, **replay} for replay in report["replays"])
        summaries.append(_batch_summary(day, report))
    explained = sum(
        count
        for key, count in classification.items()
        if key in EXPLAINED_CLASSIFICATIONS
    )
    return {
        "total": len(replays),
        "explained": explained,
        "unexplained": classification.get(REPLAY_LEGACY_UNKNOWN, 0),
        "recorded_mismatch": classification.get(REPLAY_RECORDED_MISMATCH, 0),
        "degraded": degraded,
        "classification": dict(classification),
        "strict_replay": dict(strict),
        "identity_state": dict(identity),
        "isolated_far": {
            "rows": sum(isolated.values()),
            "sids_total": len(isolated),
            "sids": sorted(isolated)[: far_rows.MAX_REPORT_SIDS],
        },
        "batches": summaries,
        "replays": replays,
    }


def frozen_rows(
    conn: sqlite3.Connection,
    *,
    through_day: str,
    business_date: str | None = None,
    anchor_label: str | None = None,
    source: str | None = None,
) -> list[sqlite3.Row]:
    """
    截至 ``through_day``（含）的冻结基准行（整行；期末隔离复算的成员取数口，只读）。

    ``business_date``/``anchor_label``/``source`` 进一步缩域。两个来源（jc_official/
    eu_consensus）都取，价格、可购状态与证据列原样带出。按业务日、截止时刻、场次、
    来源排序（稳定）。
    """
    sql = "SELECT * FROM market_baseline_snapshots WHERE business_date <= ?"
    params: list[str] = [through_day]
    for clause, value in (
        (" AND business_date = ?", business_date),
        (" AND anchor_label = ?", anchor_label),
        (" AND source = ?", source),
    ):
        if value is not None:
            sql += clause
            params.append(value)
    sql += " ORDER BY business_date, cutoff_at, fixture_id, source"
    return conn.execute(sql, params).fetchall()
