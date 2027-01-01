"""
JC hhad gold 接线面（hhad-impl I-03；spec §3 P0 #2）。

JC hhad 收盘五特征（名源=``jc_hhad_features``）+ 两接线列落语料树
gold parquet——回放/建模免运行时桥重建：

- ``hours_to_stop`` = 距停售时长（kickoff − 末笔 published_at，小时）：
  JC 末笔=**停售价非 kickoff 价**（r3 实证中位早 4.6h，p10=14min），
  特征消费须带时长而非假装 kickoff 价；
- ``jc_single`` = singleList 单关旗（bronze latest ``oddsHistory.singleList``
  的 HHAD 池 ``single='1'``；hhad 单关十年 0.7%——r3 Q5 回测成本模型
  按 ≥2 串过关计约束的资格标记）。

落点 ``gold/goalx/jc_hhad_close``（单分区 all；写 parquet + _meta，
运行面永不写 ADR-0011）。确定性：行序 sid 升序、同输入同字节；
``face_digest`` 与构建审计入 ``_meta`` 钉输入（双跑对勘门）。
PIT 防线继承 ``build_jc_hhad_face_full``（as_of ≤ kickoff 违例炸构建）。
"""

from __future__ import annotations

# pyright: reportMissingTypeStubs=false, reportUnknownMemberType=false, reportUnknownVariableType=false, reportUnknownArgumentType=false
import json
from collections.abc import Callable, Sequence
from pathlib import Path

import duckdb
import pyarrow as pa
from loguru import logger

from goalx_backend.data import read_manifest
from goalx_backend.data.corpus_store import (
    GOLD_JC_HHAD_DATASET,
    GOLD_PROVIDER,
    CorpusStore,
)
from goalx_backend.data.jc_hhad_features import (
    DuckCon,
    bridge_rows_digest,
    build_jc_hhad_face_full,
    face_digest,
    load_kickoffs,
)
from goalx_backend.data.jc_srct_identity import (
    FACE_VERSION_V2,
    JC_PROVIDER,
    JC_SP_DATASET,
)
from goalx_backend.data.silver import write_dataset_meta, write_partition
from goalx_backend.db import utc_now_iso

#: v3=开球回退轻量赛程（只在 day_catalog 的场可入 gold）+ 重复 sid 决胜先剔
#: 弱认领并逐条留名；v2=批 5 读口切目录 strict（v1 桥冻结退役）
GOLD_JC_HHAD_VERSION = "jc_hhad_gold_v3"

#: 面全列（schema 单一事实源；五特征名源=JC_HHAD_FEATURE_KEYS）
JC_HHAD_GOLD_SCHEMA = pa.schema(
    [
        ("sid", pa.string()),
        ("jc_hhad_cover", pa.float64()),
        ("jc_hhad_line", pa.float64()),
        ("jc_hhad_qh", pa.float64()),
        ("jc_hhad_qd", pa.float64()),
        ("jc_hhad_qa", pa.float64()),
        ("as_of_ms", pa.int64()),
        ("kickoff_ms", pa.int64()),
        ("hours_to_stop", pa.float64()),
        ("jc_single", pa.bool_()),
    ]
)

_MS_PER_HOUR = 3_600_000

# ---- 实际读入清单（quant-data-repair 票 01）----
#: 清单标签与各输入的数据集键（``_meta`` / 发布账 ``read_manifest`` 里同名）
MANIFEST_LABEL = "gold:goalx/jc_hhad_close"
MANIFEST_JC_SILVER = "silver:jc/jc_sp_change_event"
MANIFEST_FIXTURES = "silver:srct/fixture_universe"
MANIFEST_CATALOG = "silver:srct/day_catalog"
MANIFEST_BRONZE = "bronze:jc/sp_history"
MANIFEST_BRIDGE = "research:jc_srct_catalog#linked"
#: 五玩法 Silver 数据集名与源T provider 名（与 data.publications 里的同名常量
#: 同值；本模块被 evaluation 直接引用，不能经 publications 把 ingest 依赖带上去）
_JC_SILVER_DATASET = "jc_sp_change_event"
_SRCT_PROVIDER = "srct"
_SILVER_INPUTS: tuple[tuple[str, str, str], ...] = (
    (MANIFEST_JC_SILVER, JC_PROVIDER, _JC_SILVER_DATASET),
    (MANIFEST_FIXTURES, _SRCT_PROVIDER, "fixture_universe"),
    (MANIFEST_CATALOG, _SRCT_PROVIDER, "day_catalog"),
)


def _capture_inputs(
    store: CorpusStore, bridge_path: Path, *, taken_at: str
) -> read_manifest.ReadManifest:
    """
    读前清单：三路 Silver parquet、Bronze 前缀、身份面已链行。

    Silver 逐文件字节数/mtime/sha256，Bronze 记读入前缀，身份面记已链行的逻辑
    摘要。目录缺席的数据计进 ``absent``（空读具名）。
    """
    files: list[read_manifest.FileEntry] = []
    absent: list[str] = []
    for label, provider, dataset in _SILVER_INPUTS:
        entries = read_manifest.parquet_entries(
            store.silver_path(provider, dataset), dataset=label
        )
        if entries:
            files.extend(entries)
        else:
            absent.append(label)
    bronze_files = store._bronze_files(JC_PROVIDER, JC_SP_DATASET)
    bronze_entries = [
        e
        for p in bronze_files
        if (e := read_manifest.bronze_entry(p, dataset=MANIFEST_BRONZE)) is not None
    ]
    if not bronze_entries:
        absent.append(MANIFEST_BRONZE)
    else:
        files.extend(bronze_entries)
    rows, digest = bridge_rows_digest(bridge_path)
    return read_manifest.capture(
        MANIFEST_LABEL,
        files,
        tables=[
            read_manifest.TableEntry(name=MANIFEST_BRIDGE, rows=rows, sha256=digest)
        ],
        absent=absent,
        taken_at=taken_at,
    )


def _drift_checks(
    store: CorpusStore,
    bridge_path: Path,
    manifest: read_manifest.ReadManifest,
) -> dict[str, Callable[[], list[str]]]:
    """逐输入的复核函数（读前条目 → 逐项变化；空=未变）：构建器与消费者复核共用。"""
    checks: dict[str, Callable[[], list[str]]] = {}
    for label, provider, dataset in _SILVER_INPUTS:
        root = store.silver_path(provider, dataset)
        before = manifest.files_of(label)
        checks[label] = lambda root=root, before=before, label=label: (
            read_manifest.parquet_drift(root, before, dataset=label)
        )
    bronze_entries = manifest.files_of(MANIFEST_BRONZE)
    parent = store.bronze_path(JC_PROVIDER, JC_SP_DATASET).parent
    checks[MANIFEST_BRONZE] = lambda: (
        []
        if bronze_entries
        and all(
            read_manifest.prefix_unchanged(parent / entry.rel, entry)
            for entry in bronze_entries
        )
        else [f"{MANIFEST_BRONZE}: prefix rewritten during build"]
    )
    recorded = {entry.name: entry for entry in manifest.tables}[MANIFEST_BRIDGE]

    def _bridge() -> list[str]:
        rows, digest = bridge_rows_digest(bridge_path)
        if (rows, digest) == (recorded.rows, recorded.sha256):
            return []
        return [
            f"{MANIFEST_BRIDGE}: changed during build (rows {recorded.rows}->{rows})"
        ]

    checks[MANIFEST_BRIDGE] = _bridge
    return checks


def _verify_inputs(
    store: CorpusStore, bridge_path: Path, inputs: read_manifest.ReadManifest
) -> None:
    """读后复核（写盘之前）：任一输入变了即抛 :class:`read_manifest.InputDrift`。"""
    read_manifest.check_drift(MANIFEST_LABEL, _drift_checks(store, bridge_path, inputs))


def verify_inputs_unchanged(
    store: CorpusStore,
    bridge_path: Path,
    *,
    provider: str = GOLD_PROVIDER,
    dataset: str = GOLD_JC_HHAD_DATASET,
) -> dict[str, object]:
    """
    消费者复核（只读）：盘上 Gold 记的读入清单与现有输入是否一致。

    「Gold 记的摘要和实际所读 Silver 一致」的机读答案。``consistent=None``=这份
    Gold 没有清单旁车（逐场留痕之前建的），无从核对。
    """
    recorded = read_manifest.read_manifest(store.gold_path(provider, dataset))
    if recorded is None:
        return {"consistent": None, "recorded": None, "diff": {}}
    diff = {
        name: found
        for name, check in _drift_checks(store, bridge_path, recorded).items()
        if (found := check())
    }
    return {
        "consistent": not diff,
        "recorded": recorded.summary(),
        "diff": diff,
    }


def load_single_flags(
    store: CorpusStore, *, limit_bytes: int | None = None
) -> dict[str, bool]:
    """
    Bronze jc/sp_history latest-per-matchId → HHAD 单关旗（match_id → flag）。

    流式口（``iter_bronze_lines``，jc_srct_identity 同款——多 member gzip
    全缓冲近平方慢）；latest=后行胜出。无 singleList/无 HHAD 行/缺
    oddsHistory → False（旗是资格标记，缺=不可单关）。``limit_bytes``=读前
    量定的前缀字节数（实际读入清单，:mod:`goalx_backend.data.read_manifest`）。
    """
    latest: dict[str, dict[str, object]] = {}
    for line in store.iter_bronze_lines(
        JC_PROVIDER, JC_SP_DATASET, limit_bytes=limit_bytes
    ):
        parsed: object = json.loads(line)
        if isinstance(parsed, dict):
            sid = parsed.get("sid")
            if isinstance(sid, str):
                latest[sid] = parsed  # sid=JC matchId（bronze 键域）
    flags: dict[str, bool] = {}
    for match_id, row in latest.items():
        payload = row.get("payload")
        odds = payload.get("oddsHistory") if isinstance(payload, dict) else None
        if not isinstance(odds, dict):
            continue  # 非 JC 对局面（无 oddsHistory）
        entries = odds.get("singleList")
        # 无 singleList / 空表 / 无 HHAD 行 → False（旗是资格标记，缺=不可单关）
        pool = entries if isinstance(entries, list) else []
        flags[match_id] = any(
            isinstance(e, dict)
            and str(e.get("poolCode", "")) == "HHAD"
            and str(e.get("single", "")) == "1"
            for e in pool
        )
    return flags


def build_jc_hhad_gold(
    store: CorpusStore,
    duck_con: DuckCon,
    bridge_path: Path,
    *,
    provider: str = GOLD_PROVIDER,
    dataset: str = GOLD_JC_HHAD_DATASET,
) -> dict[str, object]:
    """
    全量重算并物化 JC hhad gold 面（幂等；确定性排序 → 字节级一致）。

    输入=桥面（tier1/2/4）+ kickoff（fixture_universe，缺席回退轻量赛程
    day_catalog）+ bronze singleList；报告含 face_digest/覆盖账（gold _meta
    与 CLI stdout 同源）。
    """
    built_at = utc_now_iso()
    inputs = _capture_inputs(store, bridge_path, taken_at=built_at)
    bronze_entries = inputs.files_of(MANIFEST_BRONZE)
    total_bytes = sum(e.size for e in bronze_entries) if bronze_entries else None
    face, mid_of_sid, audit = build_jc_hhad_face_full(duck_con, bridge_path)
    kickoffs = load_kickoffs(duck_con, fallback_sids=face)
    flags = load_single_flags(store, limit_bytes=total_bytes)
    rows: list[dict[str, object]] = []
    n_single = 0
    for sid in sorted(face):
        close = face[sid]
        kickoff_ms = kickoffs[sid]
        single = flags.get(mid_of_sid[sid], False)
        n_single += int(single)
        rows.append(
            {
                "sid": sid,
                **close.feature_dict(),
                "as_of_ms": close.as_of_ms,
                "kickoff_ms": kickoff_ms,
                "hours_to_stop": round((kickoff_ms - close.as_of_ms) / _MS_PER_HOUR, 3),
                "jc_single": single,
            }
        )
    root = store.gold_path(provider, dataset)
    prior = root / "all" / "data.parquet"
    if not rows and prior.exists():
        # 空面重建清零旧好面是红线（jc_srct_identity degraded 同款）——
        # 桥缺失/空库不得静默覆盖（correctness F2）
        raise ValueError(
            f"空面（0 行）拒绝覆盖既有 gold 面: {prior}"
            + "——先查桥库路径（jc-srct-identity 是否跑对库）"
        )
    # 读后复核在写盘之前：输入前后不一致就不发布，盘上一份好 Gold 保持可读
    _verify_inputs(store, bridge_path, inputs)
    write_partition(root / "all", rows, JC_HHAD_GOLD_SCHEMA)
    report: dict[str, object] = {
        "gold_version": GOLD_JC_HHAD_VERSION,
        "bridge_face": FACE_VERSION_V2,  # 版本链：准入面=目录面的当前版本（strict 闸）
        "built_at": built_at,
        "rows": len(rows),
        "face_digest": face_digest(face),
        "jc_single_rows": n_single,
        "audit": audit,
        "partitioning": "single",
        # 实际读入清单摘要（整份清单在产物目录 ``_read_manifest.json``）
        "read_manifest": inputs.summary(),
    }
    write_dataset_meta(root, report)
    read_manifest.write_manifest(root, inputs)
    logger.info(
        "jc-hhad-gold: rows={} digest={} single={}",
        len(rows),
        report["face_digest"],
        n_single,
    )
    return report


def load_jc_replay_rows(
    duck_con: duckdb.DuckDBPyConnection,
    jc_gold_parquet: Path,
    mf_feature_cols: Sequence[str],
) -> list[dict[str, object]]:
    """
    回放面原始行（match_features ∩ jc gold，sid 键；ADR-0008 SQL 归属）.

    过滤=admin 剔除/比分齐/整数线；mf_feature_cols=调用方特征清单原样随行
    （命名的 match_features 列）；行序 sid 升序（确定性）。evaluation 消费
    本函数，不直查 match_features。
    """
    mf_cols = ", ".join("m." + c for c in mf_feature_cols)
    # 列名来自调用方常量、路径=本地 gold parquet（非用户输入）
    query = f"""
        SELECT m.sid, m.league, CAST(m.kickoff AS DATE) kick, m.season, m.era,
               m.home, m.away, m.home_goals, m.away_goals,
               m.ah_close_line_med, m.ou_close_line_med, m.fd_ahc_line,
               {mf_cols},
               j.jc_hhad_line, j.jc_hhad_qh, j.jc_hhad_qd, j.jc_hhad_qa,
               j.jc_hhad_cover
        FROM match_features m
        JOIN read_parquet('{jc_gold_parquet}') j USING (sid)
        WHERE m.home_goals IS NOT NULL AND m.away_goals IS NOT NULL
          AND COALESCE(m.admin_excluded, false) = false
          AND j.jc_hhad_line = floor(j.jc_hhad_line)
        ORDER BY m.sid
    """  # noqa: S608
    rows_raw = duck_con.execute(query).fetchall()
    cols = [d[0] for d in duck_con.description]
    return [dict(zip(cols, raw, strict=True)) for raw in rows_raw]


def load_gold_match_rows(
    duck_con: duckdb.DuckDBPyConnection,
) -> list[dict[str, object]]:
    """
    全量 gold 比分行（league/home/away/比分/北京日；ADR-0008 SQL 归属）.

    incumbent DC 训练面（不限 JC 面）。行序 sid 升序（确定性）。
    """
    rows = duck_con.execute(
        """
        SELECT league, home, away, home_goals, away_goals,
               CAST(kickoff AS DATE) kick
        FROM match_features
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND COALESCE(admin_excluded, false) = false
        ORDER BY sid
        """
    ).fetchall()
    cols = [d[0] for d in duck_con.description]
    return [dict(zip(cols, raw, strict=True)) for raw in rows]
