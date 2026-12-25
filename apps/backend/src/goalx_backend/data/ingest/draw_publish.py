"""
DrawResult 源发布时刻的证据提取（票 05：官方开奖保留精度、时点与证据引用）。

规格口径：以官方 MatchCode 对齐正式开奖，保留原件、最早可靠观测、发布时间精度和
修订；只到日期或无法核定源发布时间时保留状态和首见时刻。

归档现状（2026-11-30 逐来源看归档原件，见 ``SOURCE_ARCHIVE_NOTES``）：四个来源的
归档里都**没有源端的开奖/比分发布时刻**——体彩 uniform 赛果响应体未归档（只落了解析
后的观测行，带本机 observed_at）；SP 历史原件有官方 ``matchResultList``/
``sectionsNo999``，但 ``updateDate``/``updateTime`` 是 SP 变价时刻，不是开奖时刻；
500.com 比分页票 44 起退役且从未归档；源T 日页只有开球钟面与「完」状态。因此
``published_at`` 保持空、精度标 ``local_first_seen_only``，证据引用记「最早可靠
观测」：

- 官方侧逐次观测里最早一条终态且与**现行**开奖一致的（修订后即对应修订版本）；
- 最早一条官方派彩（``poolStatus=Payout``）——期后开奖，与真实停售分开记；
- 含官方开奖内容的 SP 历史原件及其台账抓取时刻；
- 落事实那个来源的归档页（源T 日页最早一版「完」）。

:func:`resolve_publish_time` 是唯一提取口：入库入口（uniform / 源T 物化）与存量重放
（CLI ``draw-results-publish-time``，零外呼）共用。本模块只读；回填写口在
:mod:`goalx_backend.data.results`。
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field, replace
from typing import cast

from goalx_backend import models
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc, srct
from goalx_backend.settlement import ResultFacts

#: 发布时间精度取值（单一定义点在 models.PublishPrecision；此处再导出便于按名用）
PUBLISH_PRECISIONS: tuple[str, ...] = models.PUBLISH_PRECISIONS
PRECISION_SECOND = "second"
PRECISION_MINUTE = "minute"
PRECISION_DAY = "day"
#: 源发布时刻无法核定，只有本机首见（``first_seen_at``）可用
PRECISION_LOCAL_FIRST_SEEN_ONLY = "local_first_seen_only"

#: 逐来源「归档里有没有源发布时刻」的核查结论（代码看不出的实证）
SOURCE_ARCHIVE_NOTES: dict[str, str] = {
    "sporttery.cn": (
        "uniform 赛果端点响应体未归档，只有解析后的 uniform_result_observations"
        "（本机 observed_at）；SP 历史原件的 updateDate/updateTime 是 SP 变价时刻，"
        "不是开奖时刻"
    ),
    "500.com": "比分页响应体未归档（票 44 起退役，未采过原件）",
    "srct": "日页只有开球钟面与「完」状态，无比分发布时刻",
    "manual": "人工录入，无源端原件",
}

# uniform 状态码（与 data/ingest/uniform.py 的端点枚举实证同义）
_STATUS_FINISHED = "2"
_STATUS_CANCELLED = "0"
_POOL_PAYOUT = "Payout"
_POOL_REFUND = "Refund"


@dataclass(frozen=True)
class OfficialObservation:
    """体彩官方赛果的一次本机观测（``uniform_result_observations`` 一行投影）。"""

    observed_at: str
    result_status: str
    pool_status: str
    final: bool  # 终态：完场且比分可读，或官方取消/无效
    matches: bool  # 终态且与现行开奖一致


@dataclass(frozen=True)
class SpHistoryEvidence:
    """一份含官方开奖内容的 SP 历史原件（``jc/sp_history`` 归档）。"""

    key: str  # raw 键（官方 matchId 或其拍键）
    fetched_at: str | None  # 台账抓取时刻（本机首见该原件）
    score_raw: str  # sectionsNo999 原文（取消场为空）
    cancelled: bool
    matches: bool | None = None  # 与现行开奖一致；无可比内容 None


@dataclass(frozen=True)
class SourcePageEvidence:
    """落事实那个来源的归档页（源T 日页）最早一版的记录。"""

    dataset: str
    key: str
    fetched_at: str | None
    status: str
    score: str | None
    matches: bool | None = None


@dataclass(frozen=True)
class PublishTime:
    """一条 DrawResult 的发布时刻 + 精度 + 证据引用。"""

    published_at: str | None
    precision: str
    evidence: dict[str, object]

    def as_dict(self) -> dict[str, object]:
        """→ 报告字典。"""
        return asdict(self)


def observation_state(
    *,
    result_status: str,
    pool_status: str,
    home_goals: int | None,
    away_goals: int | None,
    void_flag: bool,
    want: ResultFacts,
) -> tuple[bool, bool]:
    """（是否终态，是否与现行开奖一致）。终态判据与 uniform 的 final/void 同义。"""
    void = (
        void_flag or pool_status == _POOL_REFUND or result_status == _STATUS_CANCELLED
    )
    if not (void or (result_status == _STATUS_FINISHED and home_goals is not None)):
        return False, False
    if want.void:
        return True, void
    if void:
        return True, False
    return True, home_goals == want.home_goals and away_goals == want.away_goals


def earliest_consistent(
    observations: Sequence[OfficialObservation],
) -> OfficialObservation | None:
    """最早一条终态且与现行开奖一致的官方观测（入参须按观测先后给）。"""
    return next((obs for obs in observations if obs.final and obs.matches), None)


def earliest_payout(
    observations: Sequence[OfficialObservation],
) -> OfficialObservation | None:
    """最早一条官方派彩且与现行开奖一致的观测（期后开奖的本机首见）。"""
    return next(
        (
            obs
            for obs in observations
            if obs.matches and obs.pool_status == _POOL_PAYOUT
        ),
        None,
    )


def parse_sp_history(
    body: bytes, *, key: str, fetched_at: str | None
) -> SpHistoryEvidence | None:
    """
    SP 历史原件 → 官方开奖证据；响应无官方结果（未开奖/空位）返回 None。

    坏体（非 JSON / success=false）上抛 ValueError，由调用方决定跳过还是失败。
    """
    payload = cast("dict[str, object]", json.loads(body))
    if not payload.get("success"):
        raise ValueError(f"jc {key}: 端点返回失败或非成功体")
    value = cast("dict[str, object]", payload.get("value") or {})
    if not value.get("matchResultList"):
        return None
    return SpHistoryEvidence(
        key=key,
        fetched_at=fetched_at,
        score_raw=str(value.get("sectionsNo999") or ""),
        cancelled=bool(value.get("isCancel")),
    )


def _score_matches(score_raw: str, want: ResultFacts, *, sep: str) -> bool | None:
    """``H:A`` / ``H-A`` 原文与现行比分比对；无法比对 None。"""
    home, sep_found, away = score_raw.partition(sep)
    if not sep_found:
        return None
    try:
        return int(home) == want.home_goals and int(away) == want.away_goals
    except ValueError:
        return None


def resolve_publish_time(
    *,
    source: str,
    want: ResultFacts | None = None,
    official: Sequence[OfficialObservation] = (),
    sp_history: SpHistoryEvidence | None = None,
    source_page: SourcePageEvidence | None = None,
) -> PublishTime:
    """
    一条 DrawResult 的（源发布时刻, 精度, 证据引用）——入库入口与存量重放共用。

    现有归档里取不到源发布时刻（见模块头）：``published_at`` 为空、精度
    ``local_first_seen_only``，证据引用给出各侧「最早可靠观测」。日后某来源的
    归档里真有源端时刻，在此按原精度（秒/分/日）落到 ``published_at`` 与精度，
    两个入口自然同值。``want`` 给现行开奖（修订后的版本）：入库入口只带得到
    的那几侧证据，其余键不出现。
    """
    evidence: dict[str, object] = {
        "source_archive": SOURCE_ARCHIVE_NOTES.get(source, "未知来源，未核归档"),
    }
    first_final = earliest_consistent(official)
    if first_final is not None:
        evidence["official_first_final_observed_at"] = first_final.observed_at
    first_payout = earliest_payout(official)
    if first_payout is not None:
        evidence["official_first_payout_observed_at"] = first_payout.observed_at
    if sp_history is not None and want is not None:
        evidence["sp_history"] = asdict(
            replace(
                sp_history,
                matches=(
                    sp_history.cancelled
                    if want.void
                    else _score_matches(sp_history.score_raw, want, sep=":")
                ),
            )
        )
    if source_page is not None and want is not None:
        evidence["source_page"] = asdict(
            replace(
                source_page,
                matches=(
                    None
                    if want.void or source_page.score is None
                    else _score_matches(source_page.score, want, sep="-")
                ),
            )
        )
    return PublishTime(
        published_at=None,
        precision=PRECISION_LOCAL_FIRST_SEEN_ONLY,
        evidence=evidence,
    )


# ---- 读口（全部只读；表 SQL 归 data 域） ----


def load_draw_results(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    """
    全部开奖事实（只取提取要用的列：事实、来源、发布时刻元数据、本机首见）。

    v78 之前的库没有精度/证据两列：按 NULL 读出，试跑照常出「拟回填值」。
    """
    columns = {str(row[1]) for row in conn.execute("PRAGMA table_info(draw_results)")}
    has_v78 = {"published_precision", "publish_evidence"} <= columns
    return conn.execute(
        f"""
        SELECT fixture_id, void, home_goals, away_goals, source, published_at,
               {"published_precision, publish_evidence" if has_v78 else "NULL, NULL"},
               created_at, first_seen_at
        FROM draw_results
        ORDER BY fixture_id
        """  # noqa: S608 列清单是二选一的常量，无输入拼接
    ).fetchall()


def official_match_id(conn: sqlite3.Connection, fixture_id: int) -> str | None:
    """这场竞彩场次的官方 matchId（``match_codes.source_match_id`` 一跳键）。"""
    row = conn.execute(
        """
        SELECT source_match_id FROM match_codes
        WHERE fixture_id = ? AND kind = 'jingcai' AND source_match_id IS NOT NULL
        ORDER BY id LIMIT 1
        """,
        (fixture_id,),
    ).fetchone()
    return None if row is None else str(row[0])


def official_observations(
    conn: sqlite3.Connection, fixture_id: int, want: ResultFacts
) -> tuple[OfficialObservation, ...]:
    """这场在官方侧的全部观测（按写入先后），带终态/一致标记。"""
    rows = conn.execute(
        """
        SELECT observed_at, result_status, pool_status, home_goals, away_goals,
               void_flag
        FROM uniform_result_observations WHERE fixture_id = ? ORDER BY id
        """,
        (fixture_id,),
    ).fetchall()
    out: list[OfficialObservation] = []
    for (
        observed_at,
        result_status,
        pool_status,
        home_goals,
        away_goals,
        void_flag,
    ) in rows:
        final, matches = observation_state(
            result_status=str(result_status),
            pool_status=str(pool_status or ""),
            home_goals=cast("int | None", home_goals),
            away_goals=cast("int | None", away_goals),
            void_flag=bool(void_flag),
            want=want,
        )
        out.append(
            OfficialObservation(
                observed_at=str(observed_at),
                result_status=str(result_status),
                pool_status=str(pool_status or ""),
                final=final,
                matches=matches,
            )
        )
    return tuple(out)


def sp_history_keys(store: CorpusStore) -> dict[str, list[str]]:
    """SP 历史归档按官方 matchId 归组（拍键 ``{mid}@open`` 等剥后缀归 mid；抓取序）。"""
    groups: dict[str, list[str]] = defaultdict(list)
    for key in store.raw_keys(jc.JC_PROVIDER, jc.SP_DATASET):
        groups[key.partition("@")[0]].append(key)
    fetched = {
        key: (store.raw_fetched_at(jc.JC_PROVIDER, jc.SP_DATASET, key) or "")
        for keys in groups.values()
        for key in keys
    }
    for keys in groups.values():
        keys.sort(key=lambda k: (fetched[k], k))
    return groups


def sp_history_evidence(
    store: CorpusStore,
    match_id: str,
    keys: Sequence[str] | None = None,
) -> SpHistoryEvidence | None:
    """
    这场最早一份含官方开奖内容的 SP 历史原件（按台账抓取时刻取最早）。

    ``keys`` 给该 matchId 的归档键（批查先走 :func:`sp_history_keys` 一次摊销）；
    缺省现查台账。原件坏体/不可读跳过——证据缺席如实留空，不中断整批。
    """
    candidates = (
        list(keys) if keys is not None else sp_history_keys(store).get(match_id, [])
    )
    for key in candidates:
        try:
            parsed = parse_sp_history(
                store.read_raw(jc.JC_PROVIDER, jc.SP_DATASET, key, ext=".json"),
                key=key,
                fetched_at=store.raw_fetched_at(jc.JC_PROVIDER, jc.SP_DATASET, key),
            )
        except (OSError, EOFError, ValueError):
            continue
        if parsed is not None:
            return parsed
    return None


def srct_linked_sids(
    conn: sqlite3.Connection, fixture_ids: Sequence[int]
) -> dict[int, str]:
    """这些场次当前确认到的源T sid（``source_match_links``，只认 linked）。"""
    ids = sorted({int(fid) for fid in fixture_ids})
    if not ids:
        return {}
    placeholders = ", ".join("?" for _ in ids)
    rows = conn.execute(
        f"""
        SELECT fixture_id, source_match_id FROM source_match_links
        WHERE source = 'srct' AND status = 'linked'
          AND fixture_id IN ({placeholders})
        """,  # noqa: S608 placeholders 数量即参数
        ids,
    ).fetchall()
    return {int(row[0]): str(row[1]) for row in rows}


def srct_finished_pages(
    store: CorpusStore, sids: Iterable[str]
) -> dict[str, SourcePageEvidence]:
    """
    这些 sid 在归档日页里最早一版「完」的记录（按台账抓取时刻）。

    零外呼：逐页读放（日页全集 ~4K 页），先按 sid 字面量预筛再解析行，内存=单页。
    """
    wanted = set(sids)
    out: dict[str, SourcePageEvidence] = {}
    if not wanted:
        return out
    provider, dataset = srct.SRCT_PROVIDER, srct.DAY_DATASET
    for key in store.raw_keys(provider, dataset):
        html = srct.decode_day_page(store.read_raw(provider, dataset, key, ext=".htm"))
        # 预筛用解析器取 sid 的同一记号（analysis(sid)），口径不另立
        if not any(f"analysis({sid})" in html for sid in wanted):
            continue
        fetched_at = store.raw_fetched_at(provider, dataset, key)
        for row in srct.parse_schedule_rows(html):
            if row.sid not in wanted or row.status != "完":
                continue
            seen = out.get(row.sid)
            if seen is not None and (str(seen.fetched_at), seen.key) <= (
                str(fetched_at),
                key,
            ):
                continue
            out[row.sid] = SourcePageEvidence(
                dataset=dataset,
                key=key,
                fetched_at=fetched_at,
                status=row.status,
                score=row.score,
            )
    return out


def audit_publish_times(
    conn: sqlite3.Connection, store: CorpusStore, rows: Sequence[sqlite3.Row]
) -> list[dict[str, object]]:
    """
    逐条 DrawResult 提取发布时刻证据（零外呼；只读试跑与 ``--apply`` 回填共用这一步）。

    官方侧按 MatchCode 对齐（``match_codes.source_match_id``）；源T 日页只对
    source=srct 的事实找最早一版「完」。逐键结果分「库内现值」与「拟回填值」，
    回填只动后者与前者不同的元数据列；事实列随行带出，供回填时乐观核对
    （读与写之间被更正的场次不落旧版本的证据）。
    """
    keys_by_match = sp_history_keys(store)
    srct_rows = [row for row in rows if str(row["source"]) == srct.SRCT_PROVIDER]
    links = srct_linked_sids(conn, [int(row["fixture_id"]) for row in srct_rows])
    pages = srct_finished_pages(store, links.values())
    items: list[dict[str, object]] = []
    for row in rows:
        fixture_id = int(row["fixture_id"])
        want = ResultFacts(
            home_goals=int(row["home_goals"]),
            away_goals=int(row["away_goals"]),
            void=bool(row["void"]),
        )
        match_id = official_match_id(conn, fixture_id)
        sp = (
            sp_history_evidence(store, match_id, keys_by_match.get(match_id))
            if match_id is not None
            else None
        )
        sid = links.get(fixture_id)
        page = pages.get(sid) if sid is not None else None
        resolved = resolve_publish_time(
            source=str(row["source"]),
            want=want,
            official=official_observations(conn, fixture_id, want),
            sp_history=sp,
            source_page=page,
        )
        items.append(
            {
                "fixture_id": fixture_id,
                "source": str(row["source"]),
                "void": want.void,
                "home_goals": want.home_goals,
                "away_goals": want.away_goals,
                "official_match_id": match_id,
                "srct_sid": sid,
                "stored": {
                    "published_at": row["published_at"],
                    "first_seen_at": row["first_seen_at"],
                    "precision": row["published_precision"],
                    "evidence": _load_evidence(row["publish_evidence"]),
                },
                "proposed": resolved.as_dict(),
            }
        )
    return items


@dataclass
class _SourceCell:
    """报告里一个来源的计数格。"""

    rows: int = 0
    published_at_present: int = 0
    source_time_extracted: int = 0
    official_aligned: int = 0
    official_consistent: int = 0
    official_payout_seen: int = 0
    sp_history_with_result: int = 0
    sp_history_consistent: int = 0
    source_page_found: int = 0
    precision: Counter[str] = field(default_factory=Counter[str])

    def as_dict(self) -> dict[str, object]:
        return {**asdict(self), "precision": dict(sorted(self.precision.items()))}


def _load_evidence(raw: object) -> dict[str, object] | None:
    """库内 ``publish_evidence``（JSON 文本）→ 字典；空/坏体 None（如实按未落处理）。"""
    if not isinstance(raw, str) or not raw:
        return None
    try:
        loaded: object = json.loads(raw)
    except ValueError:
        return None
    return cast("dict[str, object]", loaded) if isinstance(loaded, dict) else None


def _stored(item: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", item["stored"])


def _proposed(item: dict[str, object]) -> dict[str, object]:
    return cast("dict[str, object]", item["proposed"])


def needs_backfill(item: dict[str, object]) -> bool:
    """
    拟回填的发布时刻元数据与库内现值不同（回填只动这类行）。

    发布时刻只认「库内空而拟回填有值」——已有的非空值不被覆盖（对现有记录
    有证明的才回填）；精度与证据引用按现行版本整体比对，更正后失效的证据
    （被置空）与重放补全两种情形都算不同。
    """
    stored = _stored(item)
    proposed = _proposed(item)
    return (
        (stored["published_at"] is None and proposed["published_at"] is not None)
        or stored["precision"] != proposed["precision"]
        or stored["evidence"] != proposed["evidence"]
    )


def summarize_publish_times(items: Sequence[dict[str, object]]) -> dict[str, object]:
    """逐键结果 → 报告汇总（纯计算）：各来源可取数、精度分布、证据面。"""
    per_source: dict[str, _SourceCell] = defaultdict(_SourceCell)
    precision: Counter[str] = Counter()
    for item in items:
        cell = per_source[str(item["source"])]
        proposed = _proposed(item)
        evidence = cast("dict[str, object]", proposed["evidence"])
        cell.rows += 1
        cell.published_at_present += _stored(item)["published_at"] is not None
        cell.source_time_extracted += proposed["published_at"] is not None
        cell.precision[str(proposed["precision"])] += 1
        precision[str(proposed["precision"])] += 1
        cell.official_aligned += item["official_match_id"] is not None
        cell.official_consistent += "official_first_final_observed_at" in evidence
        cell.official_payout_seen += "official_first_payout_observed_at" in evidence
        sp = evidence.get("sp_history")
        if isinstance(sp, dict):
            sp_map = cast("dict[str, object]", sp)
            cell.sp_history_with_result += 1
            cell.sp_history_consistent += sp_map.get("matches") is True
        cell.source_page_found += "source_page" in evidence
    return {
        "total": len(items),
        "by_source": {name: per_source[name].as_dict() for name in sorted(per_source)},
        "precision": dict(sorted(precision.items())),
        "source_archive_notes": dict(SOURCE_ARCHIVE_NOTES),
        "proposed_fill": {
            "published_at": sum(
                1
                for item in items
                if _stored(item)["published_at"] is None
                and _proposed(item)["published_at"] is not None
            ),
            "rows": sum(1 for item in items if needs_backfill(item)),
        },
    }
