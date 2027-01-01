"""
策略产物发布账与供应链水位（srct-identity-followup 批 2d）。

身份目录、五玩法 Silver、Gold 与 HHAD Gold 各有各的刷新节奏——「最新
构建器能算出多少」与「盘上实际发布的是哪一版」是两回事（复审：HHAD Gold
停在 11-22 的 v4 桥，现构建器已到 25,843 场；比赛特征 Gold 连续三日因内存
护栏让位）。本模块把每次发布尝试的事实落 ``build_publications``（append-only）：

- ``status``：built / deferred / failed——让位与失败**如实留账**，旧好产物
  仍在盘上可读；
- ``inputs``：实际用到的输入版本（身份面版本与构建戳、Silver 构建戳、
  Bronze 锚等）；
- ``backlog``：该层此刻的积压（具名计数），下一可运行时点由调度面决定。

`supply_chain_report` 汇总各层水位：比赛特征 Gold 缺口、HHAD Gold 相对身份
桥是否陈旧、五玩法 Silver 相对 Bronze 锚是否陈旧及待同步 ID、Elo 水位、
xG 供给、Understat 最后成功日与失败类别、瑞典超身份覆盖 vs 深度覆盖。
只读；SQL 归 data 包（ADR-0008）。
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any, TypedDict, cast

import duckdb

from goalx_backend.data import gold_reader
from goalx_backend.data.corpus_store import (
    GOLD_DATASET,
    GOLD_JC_HHAD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.ingest.jc import JC_PROVIDER, SP_DATASET
from goalx_backend.db import table_exists, utc_now_iso

#: 源T provider 名（=ingest/srct.SRCT_PROVIDER；本模块不 import ingest 取数层）
SRCT_PROVIDER = "srct"

#: 模块公开面（GOLD_DATASET 自 corpus_store 再导出：发布账数据集键单一出处）
__all__ = [
    "GOLD_DATASET",
    "HHAD_GOLD_DATASET",
    "IDENTITY_DATASET",
    "JC_SILVER_DATASET",
    "PLAYER_IMPACT_DATASET",
    "SRCT_DEEP_SILVER_DATASET",
    "SRCT_REMAT_DATASET",
    "STATUS_BUILT",
    "STATUS_DEFERRED",
    "STATUS_FAILED",
    "attempt_details_in_window",
    "attempts_in_window",
    "dataset_meta",
    "gold_backlog",
    "io_count",
    "io_counts",
    "latest_publications",
    "odds_api_attempts",
    "ran_in_window",
    "record_publication",
    "supply_chain_report",
]

STATUS_BUILT = "built"
STATUS_DEFERRED = "deferred"
STATUS_FAILED = "failed"

#: 发布账 ``inputs`` 里的读/新增计数键（quant-data-repair 票 06）：``reads``=这次
#: 读了多少输入、``new``=产生了多少新增。写口约定见 :func:`io_counts`；日账逐拍
#: 据此区分「成功零新增（有读有证）」与「建成但读数未知」。
READS_KEY = "reads"
NEW_KEY = "new"

#: 发布账里的数据集键（=各层产物的稳定名；比赛特征 Gold 的数据集名单一
#: 落点在 corpus_store，此处直接引用）
JC_SILVER_DATASET = "jc_sp_change_event"
HHAD_GOLD_DATASET = GOLD_JC_HHAD_DATASET
IDENTITY_DATASET = "jc_srct_catalog"
PLAYER_IMPACT_DATASET = "srct_player_impact"
SRCT_DEEP_SILVER_DATASET = "srct_deep_silver"
SRCT_REMAT_DATASET = "srct_silver_remat"

#: Understat 供给的联赛（scope 名）；影响面=这些联赛自最后成功日后的完场。
#: 与 data/results.py 的同名常量含义不同，故带下划线区分
_UNDERSTAT_SCOPE_LEAGUES: tuple[str, ...] = ("英超", "西甲", "德甲", "意甲", "法甲")

DuckCon = duckdb.DuckDBPyConnection


def record_publication(
    conn: sqlite3.Connection,
    dataset: str,
    *,
    status: str,
    note: str = "",
    inputs: Mapping[str, object] | None = None,
    backlog: Mapping[str, object] | None = None,
    ran_at: str | None = None,
) -> None:
    """落一行发布账（append-only；每次发布尝试一行，让位/失败同样留痕）。"""
    conn.execute(
        """
        INSERT INTO build_publications
            (dataset, status, ran_at, note, inputs, backlog)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            dataset,
            status,
            ran_at or utc_now_iso(),
            note,
            json.dumps(dict(inputs or {}), ensure_ascii=False, sort_keys=True),
            json.dumps(dict(backlog or {}), ensure_ascii=False, sort_keys=True),
        ),
    )
    conn.commit()


def io_count(value: object) -> int | None:
    """
    读/新增计数的规范形：非负整数；其余（None/负数/布尔/非整数）一律 ``None``。

    ``None``=这一拍没有这个数（没读、读不到、不适用），**不写 0**——0 只留给
    「确实读到/新增了零个」。计数落账出不了错：坏值降级成未知，不抛、不改写成 0。
    """
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return None


def io_counts(reads: object, new: object) -> dict[str, int | None]:
    """
    发布账 ``inputs`` 的读/新增计数对（``{reads, new}``，坏值=``None``）。

    经 ``tasks._record_publication`` 落的行都带这一对键（没读=NULL）：读者不必
    区分「键缺席」与「值为空」。约定前的旧行没有键——按未知读（:func:`io_count`
    对 ``None`` 同样给 ``None``）。
    """
    return {READS_KEY: io_count(reads), NEW_KEY: io_count(new)}


def latest_publications(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    """各数据集最近一次发布尝试（解析后的行；无记录的数据集不出现）。"""
    out: dict[str, dict[str, Any]] = {}
    for row in conn.execute(
        """
        SELECT p.* FROM build_publications p
        WHERE p.id = (
            SELECT max(id) FROM build_publications WHERE dataset = p.dataset
        )
        ORDER BY p.dataset
        """
    ):
        out[str(row["dataset"])] = {
            "status": str(row["status"]),
            "ran_at": str(row["ran_at"]),
            "note": str(row["note"]),
            "inputs": _loads(row["inputs"]),
            "backlog": _loads(row["backlog"]),
        }
    return out


def _loads(raw: object) -> dict[str, Any]:
    """JSON 列 → dict（NULL/坏体/非对象体一律空 dict）。"""
    if not raw:
        return {}
    try:
        loaded: object = json.loads(str(raw))
    except ValueError:
        return {}
    return cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}


def odds_api_attempts(
    conn: sqlite3.Connection, start: str, end: str, *, store: CorpusStore | None = None
) -> dict[str, int]:
    """
    窗口内 Odds API 的四个对账口径。

    - ``http_attempts``=**HTTP 请求尝试数**：credit 预留行（每次 /odds 请求
      前恰预留一行，失败同样先留后退——只有失败请求而无报价的形态照样
      >0）；预留在请求之前落账，进程在两者之间崩溃会多计一次（保守方向）；
    - ``failed_requests``=退款行；
    - ``raw_artifacts_in_window``=同窗落库的 Odds API raw 工件数——**独立
      证据**：零请求日须两个口径同为 0 才算对平（有工件无预留=未声明外呼）；
    - ``outbound``=max(HTTP 尝试, raw 工件)——日门口径。

    历史备用口径（以旧 Odds API 收盘档案为基准的 CLV 记录，零 HTTP 的本地
    读取）**不在本函数**：取数在 ``evaluation.clv.odds_api_basis_records_between``
    （表归 evaluation），编排层把它并入日账的同一节、与外呼分别对账。
    """
    attempts = int(
        conn.execute(
            """
            SELECT count(*) FROM cost_ledger
            WHERE category = 'odds_api_credit' AND units > 0
              AND occurred_at >= ? AND occurred_at < ?
            """,
            (start, end),
        ).fetchone()[0]
    )
    failed = int(
        conn.execute(
            """
            SELECT count(*) FROM cost_ledger
            WHERE category = 'odds_api_credit' AND units < 0
              AND occurred_at >= ? AND occurred_at < ?
            """,
            (start, end),
        ).fetchone()[0]
    )
    out = {"http_attempts": attempts, "failed_requests": failed}
    if store is not None:
        raw = store.raw_artifact_count_between("odds_api", start, end)
        out["raw_artifacts_in_window"] = raw
        out["outbound"] = max(attempts, raw)
    return out


def ran_in_window(
    conn: sqlite3.Connection, dataset: str, start: str, end: str
) -> str | None:
    """该数据集在 [start, end) 内最近一次发布尝试时刻（无=None）。"""
    row = conn.execute(
        """
        SELECT max(ran_at) FROM build_publications
        WHERE dataset = ? AND ran_at >= ? AND ran_at < ?
        """,
        (dataset, start, end),
    ).fetchone()
    return str(row[0]) if row and row[0] else None


class PublicationAttempt(TypedDict):
    """一次发布尝试（日账逐拍判定的读入形状）：``reads``/``new`` 缺键或坏值=None。"""

    ran_at: str
    status: str
    reads: int | None
    new: int | None


def attempts_in_window(
    conn: sqlite3.Connection, dataset: str, start: str, end: str
) -> list[tuple[str, str]]:
    """[start, end) 内该数据集的逐次发布尝试 ``(时刻, status)``（时间升序）。"""
    return [
        (row["ran_at"], row["status"])
        for row in attempt_details_in_window(conn, dataset, start, end)
    ]


def attempt_details_in_window(
    conn: sqlite3.Connection, dataset: str, start: str, end: str
) -> list[PublicationAttempt]:
    """
    [start, end) 内该数据集的逐次发布尝试及其读/新增计数（时间升序）。

    计数取自该行 ``inputs`` 的 :data:`READS_KEY`/:data:`NEW_KEY`；约定前的旧行
    没有这两键=``None``（未知，不读成 0）。
    """
    out: list[PublicationAttempt] = []
    for row in conn.execute(
        """
        SELECT ran_at, status, inputs FROM build_publications
        WHERE dataset = ? AND ran_at >= ? AND ran_at < ?
        ORDER BY ran_at, id
        """,
        (dataset, start, end),
    ):
        inputs = _loads(row["inputs"])
        out.append(
            {
                "ran_at": str(row["ran_at"]),
                "status": str(row["status"]),
                READS_KEY: io_count(inputs.get(READS_KEY)),
                NEW_KEY: io_count(inputs.get(NEW_KEY)),
            }
        )
    return out


def dataset_meta(store: CorpusStore, provider: str, dataset: str) -> dict[str, Any]:
    """silver/gold 数据集的 ``_meta.json``（缺席/坏体=空 dict，如实入档）。"""
    try:
        meta: object = json.loads(
            (store.silver_path(provider, dataset) / "_meta.json").read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError):
        return {}
    return cast("dict[str, Any]", meta) if isinstance(meta, dict) else {}


def _rows(
    duck_con: DuckCon | None, sql: str, params: Sequence[object] = ()
) -> list[tuple[Any, ...]]:
    """只读查询；桥缺席=空（调用方据 ``degraded`` 如实标注），查询失败上抛。"""
    if duck_con is None:
        return []
    return [tuple(row) for row in duck_con.execute(sql, list(params)).fetchall()]


def gold_backlog(duck_con: DuckCon | None) -> dict[str, object]:
    """深度完场（fixture_universe）尚未进 match_features 的场：计数/区间/样例。"""
    rows = _rows(
        duck_con,
        """
        SELECT count(*), min(u.kickoff), max(u.kickoff),
               list(u.sid ORDER BY u.kickoff) FILTER (u.sid IS NOT NULL)
        FROM fixture_universe u ANTI JOIN match_features g USING (sid)
        """,
    )
    if not rows:
        return {"degraded": duck_con is None}
    count, first, last, sids = rows[0]
    ordered = list(cast("list[str]", sids or []))
    return {
        "count": int(count),
        "kickoff_min": str(first) if first is not None else None,
        "kickoff_max": str(last) if last is not None else None,
        "sample_sids": ordered[:20],
        "missing_deep_sids": ordered,
    }


def _elo_watermark(duck_con: DuckCon | None) -> dict[str, object]:
    rows = _rows(
        duck_con,
        """
        SELECT count(*), count(elo_home_pre),
               max(kickoff) FILTER (WHERE elo_home_pre IS NOT NULL)
        FROM match_features
        """,
    )
    if not rows:
        return {"degraded": True}
    total, with_elo, last = rows[0]
    return {
        "rows": int(total),
        "rows_without_elo": int(total) - int(with_elo),
        "last_kickoff_with_elo": str(last) if last is not None else None,
    }


def _xg_supply(duck_con: DuckCon | None) -> dict[str, int]:
    return {
        str(source): int(n)
        for source, n in _rows(
            duck_con,
            " ".join(
                (
                    "SELECT COALESCE(xg_source, 'none'), count(*)",
                    "FROM match_features GROUP BY 1",
                )
            ),
        )
    }


def _league_coverage(
    store: CorpusStore, duck_con: DuckCon | None, deep_datasets: Sequence[str]
) -> dict[str, object]:
    """
    瑞典超三层覆盖分别可查（续修规格：已有轻量赛程不充当深度覆盖）。

    ``identity_sids``=目录里的场（轻量日页）；``finalized_sids``=已进
    fixture_universe 的完场行（日页重解析恢复的即此层）；``deep_raw_sids``=
    **深端点原件在位**的场——且逐数据集、逐月列出真正缺的原件。
    """
    labels: tuple[str, ...] = ("瑞典超", "瑞超")
    identity = _rows(
        duck_con,
        "SELECT count(DISTINCT sid) FROM day_catalog WHERE league IN (?, ?)",
        labels,
    )
    deep = _rows(
        duck_con,
        "SELECT count(DISTINCT sid) FROM fixture_universe WHERE league IN (?, ?)",
        labels,
    )
    if not identity or not deep:
        return {"degraded": True}
    finalized = [
        (str(row[0]), str(row[1])[:7])
        for row in _rows(
            duck_con,
            "SELECT sid, kickoff FROM fixture_universe WHERE league IN (?, ?)",
            labels,
        )
    ]
    present = {
        dataset: {sid for sid, _ in finalized if store.has(SRCT_PROVIDER, dataset, sid)}
        for dataset in deep_datasets
    }
    months = Counter(month for _sid, month in finalized)
    missing_by_month: dict[str, int] = {}
    for sid, month in finalized:
        if any(sid not in present[dataset] for dataset in deep_datasets):
            missing_by_month[month] = missing_by_month.get(month, 0) + 1
    return {
        "identity_sids": int(identity[0][0]),
        "finalized_sids": int(deep[0][0]),
        # 深度覆盖=全部深端点原件在位
        "deep_raw_sids": sum(
            all(sid in present[dataset] for dataset in deep_datasets)
            for sid, _ in finalized
        ),
        "missing_raw_by_dataset": {
            dataset: len(finalized) - len(present[dataset]) for dataset in deep_datasets
        },
        "finalized_by_month": dict(sorted(months.items())),
        "matches_missing_any_raw_by_month": dict(sorted(missing_by_month.items())),
    }


def _understat(conn: sqlite3.Connection, duck_con: DuckCon | None) -> dict[str, object]:
    """最后成功日、失败类别（source_coverage 最新态）与受影响完场数。"""
    if not table_exists(conn, "understat_sync_runs"):
        return {
            "last_success_at": None,
            "statuses": {},
            "affected_finished_matches": 0,
        }
    last = conn.execute(
        """
        SELECT max(observed_at) FROM understat_sync_runs
        WHERE failed = 0 AND results > 0
        """
    ).fetchone()
    last_ok = str(last[0]) if last and last[0] else None
    statuses: dict[str, str] = {}
    for row in conn.execute(
        """
        SELECT league_key, coverage_status, observed_at FROM source_coverage
        WHERE source = 'understat' ORDER BY observed_at
        """
    ):
        statuses[str(row["league_key"])] = str(row["coverage_status"])
    affected = 0
    if last_ok is not None:
        sql = (
            "SELECT count(*) FROM fixture_universe"
            " WHERE league IN (?, ?, ?, ?, ?) AND kickoff > CAST(? AS TIMESTAMP)"
        )
        since = f"{last_ok[:10]} 00:00:00"
        rows = _rows(duck_con, sql, (*_UNDERSTAT_SCOPE_LEAGUES, since))
        affected = int(rows[0][0]) if rows else 0
    return {
        "last_success_at": last_ok,
        "failure_categories": statuses,
        "affected_finalized_matches": affected,
    }


def supply_chain_report(
    store: CorpusStore,
    conn: sqlite3.Connection,
    duck_con: DuckCon | None,
    *,
    bridge: Mapping[str, object] | None = None,
    deep_datasets: Sequence[str] = (),
) -> dict[str, Any]:
    """
    各层发布事实与水位（只读）。

    ``bridge``=研究库身份面状态、``deep_datasets``=源T 深端点数据集名——均
    由编排层供入（本模块不 import ingest 的取数函数）。
    """
    publications = latest_publications(conn)
    gold = gold_reader.read_gold_meta(store)
    silver = dataset_meta(store, JC_PROVIDER, "jc_sp_change_event")
    hhad_path = store.gold_path(GOLD_PROVIDER, HHAD_GOLD_DATASET) / "_meta.json"
    try:
        loaded: object = json.loads(hhad_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        loaded = None
    hhad: dict[str, Any] = (
        cast("dict[str, Any]", loaded) if isinstance(loaded, dict) else {}
    )
    bridge_state: dict[str, Any] = dict(bridge or {})
    hhad_stale = (
        bool(hhad)
        and bool(bridge_state)
        and (
            str(hhad.get("bridge_face")) != str(bridge_state.get("face_version"))
            or str(bridge_state.get("built_at") or "") > str(hhad.get("built_at") or "")
        )
    )
    current_anchor = store.bronze_anchor(JC_PROVIDER, SP_DATASET)
    silver_stale = (
        bool(silver) and str(silver.get("bronze_anchor") or "") != current_anchor
    )
    return {
        "generated_at": utc_now_iso(),
        "degraded": duck_con is None,
        "publications": publications,
        "gold": {**gold, "backlog": gold_backlog(duck_con)},
        "jc_silver": {
            **silver,
            "bronze_anchor_current": current_anchor,
            "stale": silver_stale,
            "pending_match_counts": silver.get("pending_match_counts"),
        },
        "hhad_gold": {**hhad, "stale_vs_bridge": hhad_stale},
        "identity_bridge": bridge_state,
        "elo": _elo_watermark(duck_con),
        "xg_supply": _xg_supply(duck_con),
        "sweden": _league_coverage(store, duck_con, deep_datasets),
        "understat": _understat(conn, duck_con),
    }
