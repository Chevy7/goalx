"""
jc silver 切片（票 72；批 4 起五玩法全物化）：jc_sp_change_event 变化事件流。

语义与书商层 odds_change_event **同构**（spec 69 story 16——消费端一套
查询口径跨两层）：

- **一行=一次官方 SP 变化**：按 (match_id, playtype, outcome[, goal_line])
  轨迹内 (published_at, source_order) 升序，值组与上一保留行全等丢弃——
  A→B→A 回摆保留、首条自然保留、末条同值心跳丢弃；
- **值组**：had/hhad=三价（hhad 另含 goalLine——**盘口变=事件**，非仅
  SP 变，story 19）；ttg/crs/hafu=长格式 outcome 行（八档/31 档/9 档，
  值组=该档 SP；批 4 接入比分+半全场，档位键单一事实源=``jc.KEYS_BY_PLAY``）；
- **published_at**=updateDate+updateTime 北京钟面固定 UTC+8；**observed_at**
  =bronze fetched_at；source_order=源列表行序（同刻确定性并列规则）；
- **门④记账**：源行 = 事件 + 心跳 + 坏时间行 + 未解释缺口（必须 0）。

输入=bronze sp_history 当前版本 latest-per-matchId（拍/收口行同 sid 共存，
后行胜出=收口全量轨迹）。写入=单 parquet 文件（量级：十年 ≈7 万场 ×
几十事件，单文件有界）；确定性排序 → 幂等重建字节级一致（先例
test_ingest_srct_market）。kickoff/league 冗余列来自 jc_shift 台账与
bronze 身份字段（历史回填场 kickoff 可空）。显式越过「降级的输入不发布」
护栏建出来的银层在 ``_meta.json`` 里自称降级（键
``kickoff_overrides_degraded`` 只在降级时出现——健康产物的 ``_meta`` 字节不变）。

批 4 覆盖对账口 ``sp_coverage_report``：五玩法 bronze 非空面 × silver
物化面逐组差——审计口径（HAD 646/HHAD·TTG 675 缺新区间、CRS 72,193/
HAFU 72,075 整市未物化）的机器复核面。
"""

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false, reportUnknownParameterType=false
# （pyarrow 无官方 stub，同 srct_silver/srct_odds 先例）

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import cast

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from goalx_backend.data import read_manifest, silver
from goalx_backend.data.corpus_store import CorpusStore
from goalx_backend.data.ingest import jc
from goalx_backend.db import utc_now_iso

SP_EVENT_DATASET = "jc_sp_change_event"
SILVER_VERSION = "silver_jc_sp_v2"  # 批 4：CRS/HAFU 并入（事件流语义不变）
_BEIJING = timezone(timedelta(hours=8))
_TTG_OUTCOMES = jc.TTG_KEYS
_CRS_OUTCOMES = jc.CRS_KEYS
_HAFU_OUTCOMES = jc.HAFU_KEYS

_SCHEMA = pa.schema(
    [
        pa.field("match_id", pa.string()),
        pa.field("playtype", pa.string()),  # had / hhad / ttg / crs / hafu
        pa.field(
            "outcome", pa.string()
        ),  # 长格式档位（ttg 0~7；crs 比分码；hafu 双码）；had/hhad 空
        pa.field("goal_line", pa.float64()),  # hhad 盘口（受让为负，源值直读）
        pa.field("published_at", pa.timestamp("ms", tz="UTC")),  # 官方发布钟面
        pa.field("observed_at", pa.timestamp("ms", tz="UTC")),  # bronze fetched_at
        pa.field("source_order", pa.int32()),  # 源列表行序（同刻并列规则）
        pa.field("odds_h", pa.float64()),
        pa.field("odds_d", pa.float64()),
        pa.field("odds_a", pa.float64()),
        pa.field("sp", pa.float64()),  # 长格式档位 SP（ttg/crs/hafu）
        pa.field("kickoff", pa.timestamp("ms", tz="UTC")),  # 冗余列（台账可缺）
        pa.field("league", pa.string()),
    ]
)


@dataclass
class SilverJcSpReport:
    """一次 jc_sp_change_event 重物化报告（含门④记账）。"""

    silver_version: str = SILVER_VERSION
    matches: int = 0
    events_had: int = 0
    events_hhad: int = 0
    events_ttg: int = 0
    events_crs: int = 0  # 批 4 接入
    events_hafu: int = 0  # 批 4 接入
    heartbeat_dropped: int = 0
    bad_time_rows: int = 0  # updateDate/Time 不可解（不落事件留痕）
    source_rows: int = 0  # 记账分母（had+hhad 逐行；ttg/crs/hafu 逐行×档数）
    unexplained_gap: int = 0  # 门④：必须为 0
    same_minute_conflicts: int = 0  # 同 published_at 多行组数（并列规则触发面）
    trajectories: int = 0  # 至少一条事件的 (场×玩法×档位) 轨迹数
    built_at: str = ""
    #: 待同步场数（续修批 2d，逐玩法）：最新 bronze 里该玩法有清单、却零事件
    #: 落面的场数——区分「缺数据」与「加工延迟」（具体 ID 清单见身份日账）
    pending_match_counts: dict[str, int] = field(default_factory=dict)
    #: 实际输入的 Bronze 锚（size:mtime）——**先于** Bronze 读取取：读后取锚会把
    #: 读取途中追加的行算成「已消费」，Silver 缺尾而水位显示最新
    bronze_anchor: str = ""
    #: 实际读入清单摘要（quant-data-repair 票 01：读了哪个 Bronze 前缀、目录面
    #: 哪一版；整份清单在产物目录 ``_read_manifest.json``）
    read_manifest: dict[str, object] = field(default_factory=dict)


#: 实际读入清单的标签与数据集键（``_meta`` / 发布账 ``read_manifest`` 里同名）
MANIFEST_LABEL = "silver:jc_sp_change_event"
MANIFEST_BRONZE = "bronze:jc/sp_history"
MANIFEST_CATALOG = "checkpoint:jc_shift_matches"
MANIFEST_OVERRIDES = "overrides:srct_kickoff"


def _table_entry(name: str, digest: tuple[int, str]) -> read_manifest.TableEntry:
    """表类输入的清单条目（(行数, 逻辑摘要) → 条目）。"""
    return read_manifest.TableEntry(name=name, rows=digest[0], sha256=digest[1])


def _published_ms(update_date: object, update_time: object) -> int | None:
    """updateDate('YYYY-MM-DD')+updateTime('HH:MM:SS') 北京钟面 → epoch ms。"""
    try:
        naive = datetime.strptime(f"{update_date} {update_time}", "%Y-%m-%d %H:%M:%S")
    except (TypeError, ValueError):
        return None
    return int(naive.replace(tzinfo=_BEIJING).timestamp() * 1000)


def _iso_ms(raw: object) -> int | None:
    """ISO 串（fetched_at/kickoff_utc）→ epoch ms；不可解 None。"""
    try:
        return int(datetime.fromisoformat(str(raw)).timestamp() * 1000)
    except ValueError:
        return None


def _to_float(value: object) -> float | None:
    """SP 数值化（'2.30'→2.3；≤0 的封盘占位/坏值 None）。"""
    parsed = _to_float_any(value)
    return parsed if parsed is not None and parsed > 0 else None


def _to_float_any(value: object) -> float | None:
    """数值化（负值合法——hhad goalLine 受让为负；空/坏值 None）。"""
    if value is None:
        return None
    try:
        return float(str(value))
    except ValueError:
        return None


def _note_same_minute(
    rows: list[dict[str, object]],
    value_of: Callable[[dict[str, object]], tuple[object, ...]],
    report: SilverJcSpReport,
) -> None:
    """同 published_ms 且组内值组 ≥2 种的组数（同构口径：同值心跳不计）。"""
    groups: dict[int, int] = {}
    distinct: dict[int, set[tuple[object, ...]]] = {}
    for row in rows:
        ms = row["published_ms"]
        if not isinstance(ms, int):  # 坏时间行不进并列口径（bad_time 已另记）
            continue
        groups[ms] = groups.get(ms, 0) + 1
        distinct.setdefault(ms, set()).add(value_of(row))
    report.same_minute_conflicts += sum(
        1 for ms, count in groups.items() if count > 1 and len(distinct[ms]) > 1
    )


def _emit_trajectory(
    trajectory: list[dict[str, object]],
    playtype: str,
    outcome: str | None,
    report: SilverJcSpReport,
    value_of: Callable[[dict[str, object]], tuple[object, ...]],
) -> list[dict[str, object]]:
    """一条轨迹 → 事件行（had/hhad 与 ttg 档位流共用形状）。"""
    _note_same_minute(trajectory, value_of, report)
    kept = silver.keep_value_changes(
        trajectory,
        report,
        time_of=lambda r: cast("int | None", r["published_ms"]),
        order_of=lambda r: cast("int", r["source_order"]),
        value_of=value_of,
    )
    for _ in kept:
        if playtype == "hhad":
            report.events_hhad += 1
        elif playtype == "had":
            report.events_had += 1
        elif playtype == "ttg":
            report.events_ttg += 1
        elif playtype == "crs":
            report.events_crs += 1
        else:
            report.events_hafu += 1
    return [
        {
            "match_id": source["match_id"],
            "playtype": playtype,
            "outcome": outcome,
            "goal_line": cast("float | None", source.get("goal_line")),
            "published_at": source["published_ms"],
            "observed_at": source.get("observed_ms"),
            "source_order": source["source_order"],
            "odds_h": source.get("h"),
            "odds_d": source.get("d"),
            "odds_a": source.get("a"),
            "sp": source.get("sp"),
            "kickoff": source.get("kickoff_ms"),
            "league": source.get("league") or "",
        }
        for source in kept
    ]


def _parse_had_like(
    playtype: str,
    rows: list[dict[str, object]],
    report: SilverJcSpReport,
) -> list[dict[str, object]]:
    """had/hhad 源行族 → 按 match_id 分轨迹 → 事件行。"""

    def value_of(source: dict[str, object]) -> tuple[object, ...]:
        triple = (source.get("h"), source.get("d"), source.get("a"))
        if playtype == "hhad":
            return (*triple, source.get("goal_line"))
        return triple

    by_match: dict[str, list[dict[str, object]]] = {}
    for source in rows:
        report.source_rows += 1
        by_match.setdefault(str(source["match_id"]), []).append(source)
    out: list[dict[str, object]] = []
    for match_id in sorted(by_match):
        out.extend(
            _emit_trajectory(by_match[match_id], playtype, None, report, value_of)
        )
    return out


def _outcome_code(playtype: str, key: str) -> str:
    """档位键 → outcome 码：s 前缀键剥 s（ttg s3→3、crs s00s01→00s01）。"""
    if playtype in ("ttg", "crs"):
        return key[1:]
    return key  # hafu 双码原样（hh 等，无 s 前缀）


def _parse_outcome_stream(
    playtype: str,
    rows: list[dict[str, object]],
    keys: tuple[str, ...],
    report: SilverJcSpReport,
) -> list[dict[str, object]]:
    """长格式源行族（ttg/crs/hafu）→ (match_id, 档位) 独立轨迹 → 事件行。"""

    def value_of(stream: dict[str, object]) -> tuple[object, ...]:
        return (stream.get("sp"),)

    by_stream: dict[tuple[str, str], list[dict[str, object]]] = {}
    for source in rows:
        for key in keys:
            report.source_rows += 1  # 逐档各记一行（长格式分母口径）
            stream = {**source, "sp": source.get(key)}
            by_stream.setdefault(
                (str(source["match_id"]), _outcome_code(playtype, key)), []
            ).append(stream)
    out: list[dict[str, object]] = []
    for match_id, outcome in sorted(by_stream):
        out.extend(
            _emit_trajectory(
                by_stream[(match_id, outcome)], playtype, outcome, report, value_of
            )
        )
    return out


def _sort_key(row: dict[str, object]) -> tuple[object, ...]:
    """确定性终序（重建字节级一致的前提）。"""

    def as_int(value: object) -> int:
        return int(str(value)) if value is not None else 0

    return (
        str(row["match_id"]),
        str(row["playtype"]),
        str(row["outcome"] or ""),
        as_int(row["published_at"]),
        as_int(row["source_order"]),
    )


def build_sp_change_events(  # noqa: C901 五玩法流出序逐段累加（含待同步计数，续修批 2d）
    store: CorpusStore,
    *,
    kickoff_overrides: Mapping[str, int] | None = None,
    kickoff_overrides_degraded: str | None = None,
) -> SilverJcSpReport:
    """
    重物化 silver jc_sp_change_event（幂等；bronze sp_history latest 行）。

    latest-per-matchId：拍/收口行同 sid 共存，文件后行胜出（收口全量
    轨迹天然覆盖在售期拍）。had→hhad→ttg→crs→hafu 流出序即文件终序。
    kickoff 冗余列优先用注入的源T canonical 覆写（票 77 映射层
    ``srct_kickoff_overrides``：matchId → epoch ms），jc 台账值兜底；
    不注入时口径与票 72 一致（台账可缺，历史回填场 kickoff 可空）。

    ``kickoff_overrides_degraded`` 是这次覆写**降级**的原因（``None``=覆写
    可信）：只有调用方显式越过「降级的输入不发布」护栏时才传，``_meta.json``
    随之多一个键 ``kickoff_overrides_degraded`` 自称降级——空覆写表建出来的
    银层与健康构建只在 kickoff 列上不同，盘上须留得出血缘。不传时 ``_meta``
    不落这个键（下游按 Bronze 锚等比对 ``_meta``，不让「多出一个值为空的键」
    改变健康产物的字节）。

    实际读入清单（quant-data-repair 票 01）：读**之前**量定 Bronze 此刻的字节数
    为本次读入的前缀（追加不删，读口按它封顶），目录面（台账开球、注入的覆写）
    各记一份逻辑摘要；构建完、写盘之前复核——Bronze 前缀被改写或台账面在构建
    期间变了=输入前后不一致，抛 :class:`read_manifest.InputDrift` 让位、不写盘
    （盘上一份好银层保持可读）。清单摘要进 ``_meta``/报告，整份落
    ``_read_manifest.json``。
    """
    anchor = store.bronze_anchor(jc.JC_PROVIDER, jc.SP_DATASET)
    report = SilverJcSpReport(built_at=utc_now_iso(), bronze_anchor=anchor)
    bronze_files = store._bronze_files(jc.JC_PROVIDER, jc.SP_DATASET)
    prefix_entries = [
        e
        for p in bronze_files
        if (e := read_manifest.bronze_entry(p, dataset=MANIFEST_BRONZE)) is not None
    ]
    kickoffs = _kickoff_ms(store)
    inputs = read_manifest.capture(
        MANIFEST_LABEL,
        prefix_entries,
        tables=[
            _table_entry(
                MANIFEST_CATALOG, read_manifest.mapping_digest(kickoffs.items())
            ),
            _table_entry(
                MANIFEST_OVERRIDES,
                read_manifest.mapping_digest((kickoff_overrides or {}).items()),
            ),
        ],
        absent=[] if prefix_entries else [MANIFEST_BRONZE],
        taken_at=report.built_at,
    )
    total_bytes = sum(e.size for e in prefix_entries) if prefix_entries else None
    latest = _latest_bronze(store, limit_bytes=total_bytes)
    if kickoff_overrides:
        kickoffs.update(kickoff_overrides)
    had_rows: list[dict[str, object]] = []
    hhad_rows: list[dict[str, object]] = []
    ttg_rows: list[dict[str, object]] = []
    crs_rows: list[dict[str, object]] = []
    hafu_rows: list[dict[str, object]] = []
    with_list: dict[str, set[str]] = {play: set() for play in jc.PLAYTYPES}
    for match_id in sorted(latest):
        bronze = latest[match_id]
        report.matches += 1
        payload = bronze.get("payload")
        if not isinstance(payload, dict):
            continue
        odds_history = cast("dict[str, object]", payload.get("oddsHistory") or {})
        for play in jc.PLAYTYPES:
            if odds_history.get(f"{play}List"):
                with_list[play].add(match_id)
        base = {
            "match_id": match_id,
            "league": str(odds_history.get("leagueAbbName") or ""),
            "kickoff_ms": kickoffs.get(match_id),
            "observed_ms": _iso_ms(bronze.get("fetched_at")),
        }
        for playtype, shelf in (("had", had_rows), ("hhad", hhad_rows)):
            for idx, raw in enumerate(
                cast(
                    "list[dict[str, object]]", odds_history.get(f"{playtype}List") or []
                )
            ):
                shelf.append(
                    {
                        **base,
                        "source_order": idx,
                        "published_ms": _published_ms(
                            raw.get("updateDate"), raw.get("updateTime")
                        ),
                        "h": _to_float(raw.get("h")),
                        "d": _to_float(raw.get("d")),
                        "a": _to_float(raw.get("a")),
                        "goal_line": _to_float_any(raw.get("goalLine")),
                    }
                )
        for playtype, shelf, keys in (
            ("ttg", ttg_rows, _TTG_OUTCOMES),
            ("crs", crs_rows, _CRS_OUTCOMES),
            ("hafu", hafu_rows, _HAFU_OUTCOMES),
        ):
            for idx, raw in enumerate(
                cast(
                    "list[dict[str, object]]", odds_history.get(f"{playtype}List") or []
                )
            ):
                shelf.append(
                    {
                        **base,
                        "source_order": idx,
                        "published_ms": _published_ms(
                            raw.get("updateDate"), raw.get("updateTime")
                        ),
                        **{key: _to_float(raw.get(key)) for key in keys},
                    }
                )
    rows_out = [
        *_parse_had_like("had", had_rows, report),
        *_parse_had_like("hhad", hhad_rows, report),
        *_parse_outcome_stream("ttg", ttg_rows, _TTG_OUTCOMES, report),
        *_parse_outcome_stream("crs", crs_rows, _CRS_OUTCOMES, report),
        *_parse_outcome_stream("hafu", hafu_rows, _HAFU_OUTCOMES, report),
    ]
    rows_out.sort(key=_sort_key)
    report.trajectories = len(
        {(r["match_id"], r["playtype"], r["outcome"]) for r in rows_out}
    )
    accounted = (
        report.events_had
        + report.events_hhad
        + report.events_ttg
        + report.events_crs
        + report.events_hafu
        + report.heartbeat_dropped
        + report.bad_time_rows
    )
    report.unexplained_gap = report.source_rows - accounted
    for play in jc.PLAYTYPES:
        emitted = {str(r["match_id"]) for r in rows_out if r["playtype"] == play}
        report.pending_match_counts[play] = len(with_list[play] - emitted)
    root = store.silver_path(jc.JC_PROVIDER, SP_EVENT_DATASET)
    # 读后复核在写盘之前：变了就不发布，盘上一份好银层保持可读
    read_manifest.check_drift(
        MANIFEST_LABEL,
        {
            MANIFEST_BRONZE: lambda: _bronze_drift(store, prefix_entries),
            MANIFEST_CATALOG: lambda: _catalog_drift(store, inputs),
        },
    )
    silver.write_dataset_file(root, rows_out, _SCHEMA)
    meta: dict[str, object] = {
        "silver_version": SILVER_VERSION,
        "bronze_version": jc.BRONZE_VERSION,
        "built_at": report.built_at,
        "matches": report.matches,
        "events_had": report.events_had,
        "events_hhad": report.events_hhad,
        "events_ttg": report.events_ttg,
        "events_crs": report.events_crs,
        "events_hafu": report.events_hafu,
        "heartbeat_dropped": report.heartbeat_dropped,
        "bad_time_rows": report.bad_time_rows,
        "unexplained_gap": report.unexplained_gap,
        "pending_match_counts": report.pending_match_counts,
        # 实际输入的 Bronze 锚（size:mtime，读前取）：供应链水位据此判 Silver 陈旧
        "bronze_anchor": report.bronze_anchor,
    }
    # 读入清单摘要是健康键集的末键（票 01）：记这份银层读了哪个 Bronze 前缀、
    # 目录面哪一版——降级那份的覆写表与健康的不同，在这里看得出来
    report.read_manifest = inputs.summary()
    meta["read_manifest"] = report.read_manifest
    if kickoff_overrides_degraded is not None:
        # 血缘（票 11）：这份银层是显式越过「降级的输入不发布」建出来的。键只在
        # 降级时出现、追加在末尾——健康产物的 _meta 键集与字节不变。判据同护栏
        # 「非 None 即降级」（duckdb 异常的原文可以为空串），读的人看键在不在
        meta["kickoff_overrides_degraded"] = kickoff_overrides_degraded
    silver.write_dataset_meta(root, meta)
    read_manifest.write_manifest(root, inputs)
    return report


def _bronze_drift(
    store: CorpusStore, prefixes: list[read_manifest.FileEntry]
) -> list[str]:
    """读后复核 Bronze 前缀：读前有文件而今前缀被改写/变短才算变（追加不算）。"""
    if not prefixes:
        return []
    parent = store.bronze_path(jc.JC_PROVIDER, jc.SP_DATASET).parent
    for prefix in prefixes:
        if not read_manifest.prefix_unchanged(parent / prefix.rel, prefix):
            return [f"{MANIFEST_BRONZE}: prefix rewritten during build ({prefix.rel})"]
    return []


def _catalog_drift(store: CorpusStore, inputs: read_manifest.ReadManifest) -> list[str]:
    """读后复核目录面：台账开球重读一份逻辑摘要，与读前不同=构建期间被改。"""
    before = {entry.name: entry for entry in inputs.tables}
    recorded = before.get(MANIFEST_CATALOG)
    if recorded is None:
        return []
    rows, digest = read_manifest.mapping_digest(_kickoff_ms(store).items())
    if (rows, digest) == (recorded.rows, recorded.sha256):
        return []
    return [f"{MANIFEST_CATALOG}: changed during build (rows {recorded.rows}->{rows})"]


def _latest_bronze(
    store: CorpusStore, *, limit_bytes: int | None = None
) -> dict[str, dict[str, object]]:
    """
    Bronze sp_history 当前版本 latest-per-matchId（build 同口径，后行胜出）。

    ``limit_bytes``=读前量定的前缀字节数（``CorpusStore.read_bronze``）。
    """
    latest: dict[str, dict[str, object]] = {}
    for row in store.read_bronze(
        jc.JC_PROVIDER, jc.SP_DATASET, limit_bytes=limit_bytes
    ):
        if row.get("parser_version") != jc.BRONZE_VERSION:
            continue
        latest[str(row["sid"])] = row
    return latest


def _kickoff_ms(store: CorpusStore) -> dict[str, int]:
    """jc_shift 台账 → matchId → 开球 ms（历史回填场缺档不在表）。"""
    out: dict[str, int] = {}
    for match_id, row in store.jc_shift_matches().items():
        raw = row.get("kickoff_utc")
        if raw:
            ms = _iso_ms(raw)
            if ms is not None:
                out[str(match_id)] = ms
    return out


#: 审计冻结基线（audit-official 2026-11-21：三市缺 09-30 后新区间 + 两市
#: 整市未物化的 bronze-only 数）——引用锚，恢复后差集应归零
AUDIT_SP_BASELINE: dict[str, int] = {
    "had": 646,
    "hhad": 675,
    "ttg": 675,
    "crs": 72_193,
    "hafu": 72_075,
}


def silver_play_ids(duck_con: duckdb.DuckDBPyConnection | None) -> dict[str, set[str]]:
    """已发布 Silver 里各玩法的官方 ID 集（日账待同步核对的 silver 侧；属主读口）。"""
    if duck_con is None:
        return {}
    try:
        rows = duck_con.execute(
            "SELECT DISTINCT playtype, match_id FROM jc_sp_change_event"
        ).fetchall()
    except duckdb.Error:
        return {}
    out: dict[str, set[str]] = {}
    for playtype, match_id in rows:
        out.setdefault(str(playtype), set()).add(str(match_id))
    return out


def sp_coverage_report(store: CorpusStore) -> dict[str, object]:
    """
    五玩法覆盖对账（批 4）：bronze latest 非空玩法面 × silver 物化面逐组差。

    恢复后 bronze_only 应=0（=官方有价而 silver 无——残差须具名）；
    silver_only>0 指示 silver 面较 bronze 回缩（不应发生，对账红旗）。
    """
    latest = _latest_bronze(store)
    bronze_face: dict[str, set[str]] = {p: set() for p in jc.PLAYTYPES}
    for match_id, bronze in latest.items():
        payload = bronze.get("payload")
        odds = payload.get("oddsHistory") if isinstance(payload, dict) else None
        if not isinstance(odds, dict):
            continue
        for playtype in jc.PLAYTYPES:
            if odds.get(f"{playtype}List"):
                bronze_face[playtype].add(match_id)
    root = store.silver_path(jc.JC_PROVIDER, SP_EVENT_DATASET)
    silver_matches = _silver_match_sets(store)
    meta = {}
    meta_path = root / "_meta.json"
    if meta_path.exists():
        meta = cast("dict[str, object]", json.loads(meta_path.read_text()))
    plays_out: dict[str, dict[str, object]] = {}
    for playtype in jc.PLAYTYPES:
        bronze_only = bronze_face[playtype] - silver_matches[playtype]
        silver_only = silver_matches[playtype] - bronze_face[playtype]
        plays_out[playtype] = {
            "bronze_nonempty": len(bronze_face[playtype]),
            "silver_matches": len(silver_matches[playtype]),
            "bronze_only": len(bronze_only),
            "silver_only": len(silver_only),
            "bronze_only_sample": sorted(bronze_only)[:5],
            "audit_baseline_bronze_only": AUDIT_SP_BASELINE[playtype],
        }
    return {
        "matches": len(latest),
        "plays": plays_out,
        "silver_built_at": str(meta.get("built_at", "")),
        "silver_version": str(meta.get("silver_version", "")),
    }


def _silver_match_sets(store: CorpusStore) -> dict[str, set[str]]:
    """已发布 Silver 里各玩法的官方 ID 集（无 parquet=全空）。"""
    sets: dict[str, set[str]] = {p: set() for p in jc.PLAYTYPES}
    parquet = store.silver_path(jc.JC_PROVIDER, SP_EVENT_DATASET) / "data.parquet"
    if parquet.exists():
        table = pq.read_table(parquet, columns=["match_id", "playtype"])
        for playtype, mid in zip(
            table.column("playtype").to_pylist(),
            table.column("match_id").to_pylist(),
            strict=True,
        ):
            sets.setdefault(str(playtype), set()).add(str(mid))
    return sets


def pending_sync_detail(store: CorpusStore) -> list[dict[str, object]]:
    """
    已采（Bronze 有该玩法变价表）而未进 Silver 的官方 ID 逐键清单。

    每条给：缺的玩法、各玩法源行数与其中时间不可解的行数（未发射的直接原因）、
    Bronze 首见时刻、开球是否已知。下一次可跑时点由调用方按周定拍补。
    """
    latest = _latest_bronze(store)
    silver_sets = _silver_match_sets(store)
    kickoffs = _kickoff_ms(store)  # 循环不变量：只读一次
    out: list[dict[str, object]] = []
    for match_id in sorted(latest):
        payload = latest[match_id].get("payload")
        odds = payload.get("oddsHistory") if isinstance(payload, dict) else None
        if not isinstance(odds, dict):
            continue
        rows_by_play: dict[str, dict[str, int]] = {}
        for playtype in jc.PLAYTYPES:
            rows = cast("list[dict[str, object]]", odds.get(f"{playtype}List") or [])
            if not rows or match_id in silver_sets[playtype]:
                continue
            bad_time = sum(
                1
                for raw in rows
                if _published_ms(raw.get("updateDate"), raw.get("updateTime")) is None
            )
            rows_by_play[playtype] = {"rows": len(rows), "bad_time_rows": bad_time}
        if rows_by_play:
            out.append(
                {
                    "match_id": match_id,
                    "plays": rows_by_play,
                    "first_seen_at": latest[match_id].get("fetched_at"),
                    "kickoff_known": match_id in kickoffs,
                }
            )
    return out
