"""
DrawResult 导入接口（票 23）：官方开奖是系统唯一事实源（ADR 0001）。

三个上游共用本落库接口：API 手工导入（M1 起）、官方 uniform 自动同步
（票 44 切换后事实源，data/ingest/uniform）、更正冲正（betting 域经
validate_correction_targets 复用同一原子语义）。
"""

from __future__ import annotations

import sqlite3

from goalx_backend.betting.settle import (
    resettle_corrected_results,
    validate_correction_targets,
)
from goalx_backend.data import results as rs_store
from goalx_backend.data.ingest import draw_publish
from goalx_backend.db import atomic
from goalx_backend.models import DrawResultInput
from goalx_backend.settlement import ResultFacts


def with_publish_time(
    result: DrawResultInput, conn: sqlite3.Connection
) -> DrawResultInput:
    """
    入库入口的发布时刻提取——与存量重放（CLI draw-results-publish-time）同一函数。

    发布时间精度未带的输入按官方侧观测现取（uniform 观测表在库内，入库时即在手）；
    入口带了自己的精度则原样尊重（API/人工载荷）。现有归档取不到源发布时刻，
    所以这里得到的是 ``local_first_seen_only``，不改 ``published_at``。
    """
    if result.published_precision is not None:
        return result
    want = ResultFacts(
        home_goals=result.home_goals, away_goals=result.away_goals, void=result.void
    )
    resolved = draw_publish.resolve_publish_time(
        source=result.source,
        want=want,
        official=draw_publish.official_observations(conn, result.fixture_id, want),
    )
    return result.model_copy(
        update={
            "published_precision": resolved.precision,
            "published_at": result.published_at or resolved.published_at,
        }
    )


def import_draw_results(
    conn: sqlite3.Connection, results: list[DrawResultInput]
) -> int:
    """批量导入开奖并原子重算更正; 相同事实幂等, 返回输入数。"""
    with atomic(conn):
        before = int(
            conn.execute(
                "SELECT COALESCE(MAX(id), 0) FROM draw_result_revisions"
            ).fetchone()[0]
        )
        changed: set[int] = set()
        # 三个上游（API/uniform/源T 物化）在此统一走发布时刻提取，逐入口不必各自接
        prepared = [with_publish_time(raw, conn) for raw in results]
        for raw in prepared:
            previous = rs_store.get_draw_result(conn, raw.fixture_id)
            # 票 09：null 半场=保持现值——changed 探测与 upsert 同语义
            kept = rs_store.with_kept_halves(raw, previous)
            values = kept.model_dump(exclude={"correction_reason"})
            if previous is not None and any(
                previous[key] != value for key, value in values.items()
            ):
                changed.add(raw.fixture_id)
        validate_correction_targets(conn, changed)
        for result in prepared:
            rs_store.upsert_draw_result(conn, result)
        revisions = conn.execute(
            "SELECT id, fixture_id FROM draw_result_revisions WHERE id > ?", (before,)
        ).fetchall()
        if revisions:
            resettle_corrected_results(
                conn,
                {int(row["fixture_id"]) for row in revisions},
                reason="draw_result_revisions:"
                + ",".join(str(row["id"]) for row in revisions),
            )
    return len(results)
