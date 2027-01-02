"""
srct-identity-repair 批 0 对账与冻结（spec §二 批 0 完成证据）。

- :func:`stoploss_report`：止损落地对账——排除名单、解绑状态、错价逐项
  清单（含审计冻结口径之后的增量）、别名/哨兵/join 三读口守卫生效证明、
  逐 ID 基线文件复核（分母复现）与研究桥面对账。
- :func:`freeze_baseline`：冻结完整桥表三件 + 源 T 维表（fixture_universe
  投影）到证据目录，manifest 记 SHA-256/行数/水位/代码版本——足以重跑
  旧链（spec §Problem「实施第 0 批另外冻结完整桥表与源 T 维表」）。

只读生产数据（除冻结写证据目录）；不改任何业务表。
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import sqlite3
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import duckdb

from goalx_backend.data import identity_exclusions as ix_store
from goalx_backend.data import jc_srct_identity as jsi
from goalx_backend.data import quote_evidence
from goalx_backend.data import team_aliases as team_align
from goalx_backend.data.ingest.jc import JC_PROVIDER
from goalx_backend.data.ingest.jc_silver import SP_EVENT_DATASET
from goalx_backend.data.jc_srct_identity import JC_SP_DATASET
from goalx_backend.data.pool import PoolListedPair, PoolOrders
from goalx_backend.db import table_exists, utc_now_iso

#: 审计冻结口径（audit-official L93「45 次观测、135 条 propline:pinnacle
#: 价格」）；修复部署前哨兵仍在采，超出部分=新增增量，逐项列账。
AUDIT_FREEZE_OBSERVATIONS = 45
AUDIT_FREEZE_PRICES = 135

#: 审计坐实的错价对（fixture 722 × propline:pinnacle）——冻结 manifest 的
#: 水位查询直接钉此对（v65 未部署的运行库也能冻结，部署后复查同口径）。
AUDIT_WRONG_PAIR = (722, "propline:pinnacle")

#: 基线逐 ID 底稿的钉死指纹（spec §Problem 冻结表）。
BASELINE_SHA256 = "31b7730e4caf28a6532d6afbba5d2ba38121b2181d15b8ccc9856ef4a8772583"
BASELINE_ROWS = 72_196
BASELINE_OLD_SILVER_IDS = 71_521
BASELINE_LINKED_IN_SILVER = 29_579
BASELINE_LINKED_TOTAL = 29_943
BASELINE_NO_CONFLICT_LINKED = 29_855

DuckCon = duckdb.DuckDBPyConnection


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _wrong_price_ledger(conn: sqlite3.Connection) -> dict[str, Any]:
    """
    错价逐项账（整对排除对 ∪ 已解除改行级隔离对，批 3 起）。

    逐观测（observation_id）列价格行数与首末时刻；观测按首次入库排序，
    超出审计冻结拍数的尾段标 ``after_audit_freeze``（修复部署前哨兵仍在
    采——部署后写侧闸关闭，该段收敛为定值）。已解除（rescind）的对账
    ``quote_snapshot_exclusions`` 登记的错价行——回填入的正确重绑新行
    天然在账外。
    """
    rescinds = ix_store.rescinded_fixture_sources(conn)
    pairs = sorted(ix_store.excluded_fixture_sources(conn) | rescinds)
    by_pair: dict[str, Any] = {}
    for fixture_id, source in pairs:
        rescoped = (fixture_id, source) in rescinds
        rows = conn.execute(
            """
            SELECT id,observation_id,selection_code,odds,captured_at,observed_at,meta
            FROM odds_snapshots
            WHERE fixture_id=? AND source=? ORDER BY observation_id,id
            """,
            (fixture_id, source),
        ).fetchall()
        if rescoped:
            blocks = ix_store.quote_blocks(conn, fixture_id, source)
            rows = [row for row in rows if blocks.covers(row)]
        observations: dict[int, dict[str, Any]] = {}
        unattributed = 0
        for row in rows:
            if row["observation_id"] is None:
                # 旧行无观测身份：单列计数，不并入任何拍（并入会移位
                # 审计冻结边界）——正确性 F4
                unattributed += 1
                continue
            obs = observations.setdefault(
                int(row["observation_id"]),
                {
                    "observation_id": int(row["observation_id"]),
                    "observed_at": row["observed_at"],
                    "prices": {},
                    "snapshot_ids": [],
                    "captured_max": row["captured_at"],
                },
            )
            obs["prices"][str(row["selection_code"])] = float(row["odds"])
            obs["snapshot_ids"].append(int(row["id"]))
            obs["captured_max"] = max(obs["captured_max"], str(row["captured_at"]))
        obs_list = sorted(observations.values(), key=lambda o: o["observation_id"])
        for offset, obs in enumerate(obs_list):
            obs["after_audit_freeze"] = offset >= AUDIT_FREEZE_OBSERVATIONS
        frozen_obs = [o for o in obs_list if not o["after_audit_freeze"]]
        by_pair[f"{fixture_id}:{source}"] = {
            "price_rows": len(rows),
            "rows_without_observation": unattributed,
            "observations": len(obs_list),
            "audit_freeze_reconciliation": {
                # 与审计钉死口径逐数对平（45/135）；差额=审计截点后增量
                "observations_at_freeze": len(frozen_obs),
                "matches_audit_observations": len(frozen_obs)
                == AUDIT_FREEZE_OBSERVATIONS,
                "price_rows_at_freeze": sum(len(o["snapshot_ids"]) for o in frozen_obs),
                "matches_audit_prices": sum(len(o["snapshot_ids"]) for o in frozen_obs)
                == AUDIT_FREEZE_PRICES,
            },
            "after_audit_freeze_observations": sum(
                1 for o in obs_list if o["after_audit_freeze"]
            ),
            "itemized": obs_list,
        }
    return by_pair


def _guard_checks(conn: sqlite3.Connection) -> dict[str, Any]:
    """三读口守卫生效证明（对污染别名/错价当场取数，断言不进消费面）。"""
    alias_checks: list[dict[str, object]] = []
    index = team_align.alias_index(conn)  # 全量索引建一次，循环内只解析
    for team_id, alias, source in sorted(ix_store.excluded_aliases(conn)):
        english = team_align.english_aliases_for_team(conn, team_id)
        odds_api = team_align.odds_api_aliases_for_team(conn, team_id)
        alias_checks.append(
            {
                "team_id": team_id,
                "alias": alias,
                "source": source,
                "raw_rows_retained": team_align.alias_row_count(
                    conn, team_id, alias, source
                ),
                "out_of_english_aliases": alias not in english
                and alias not in odds_api,
                "out_of_alias_index": index.resolve(alias) != team_id,
            }
        )
    sentinel_checks: list[dict[str, object]] = []
    rescinds = ix_store.rescinded_fixture_sources(conn)
    for fixture_id, source in sorted(
        ix_store.excluded_fixture_sources(conn) | rescinds
    ):
        row = conn.execute(
            "SELECT kickoff_utc FROM fixtures WHERE id = ?",
            (fixture_id,),
        ).fetchone()
        triplet = None
        if row is not None:
            triplet = quote_evidence.propline_pinnacle_closing_triplet(
                conn, fixture_id, str(row["kickoff_utc"])
            )
        excluded_rows = (
            conn.execute(
                """
                SELECT COUNT(*) FROM quote_snapshot_exclusions
                WHERE fixture_id = ? AND source = ?
                """,
                (fixture_id, source),
            ).fetchone()[0]
            if (fixture_id, source) in rescinds
            else None
        )
        sentinel_checks.append(
            {
                "fixture_id": fixture_id,
                "source": source,
                "closing_triplet_none": triplet is None,
                # 批 3 起已解除对的哨兵读数=行级隔离后剩余行（正确重绑
                # 回填行）供数；错价行计数并排留档
                "row_scoped": (fixture_id, source) in rescinds,
                "excluded_snapshot_rows": excluded_rows,
            }
        )
    return {
        "aliases": alias_checks,
        "sentinel_reads": sentinel_checks,
        "excluded_propline_pairs": sorted(ix_store.excluded_propline_bindings(conn)),
        "rescinded_fixture_sources": sorted(rescinds),
    }


def _baseline_recheck(baseline_path: Path) -> dict[str, Any]:
    """
    逐 ID 基线文件独立复核（分母复现的机器可验形态）。

    行列依次为官方 ID、是否在旧 Silver、sid、旧桥状态、tier、比分核验、
    未连原因（spec §Problem 冻结表）；复核口径：哈希钉死、行数=Bronze
    分母、in_old_silver 合计=旧 Silver 分母、linked∩silver 与 linked 全量
    −比分冲突=审计两口径。哈希先行：不匹配/不可解析的文件只报
    ``sha256_pinned_ok=false``，不 traceback（漂移信号必须可达）。
    """
    digest = _sha256_file(baseline_path)
    report: dict[str, Any] = {
        "path": str(baseline_path),
        "sha256": digest,
        "sha256_pinned_ok": digest == BASELINE_SHA256,
    }
    try:
        rows = [
            json.loads(line)
            for line in gzip.decompress(baseline_path.read_bytes())
            .decode()
            .splitlines()
        ]
        # 基线文件列位（冻结格式，spec §Problem；错位即文件版本漂移）
        col_silver, col_status, col_score = 1, 3, 5
        linked = [row for row in rows if row[col_status] == "linked"]
    except (
        ValueError,
        TypeError,
        LookupError,  # 列位越界/对象行（IndexError/KeyError 同族）
        gzip.BadGzipFile,
        UnicodeDecodeError,
    ):
        report["parse_ok"] = False
        return report
    report["parse_ok"] = True
    report["checks"] = {
        "bronze_ids": (len(rows), len(rows) == BASELINE_ROWS),
        "old_silver_ids": (
            sum(1 for row in rows if row[col_silver]),
            sum(1 for row in rows if row[col_silver]) == BASELINE_OLD_SILVER_IDS,
        ),
        "linked_in_old_silver": (
            sum(1 for row in linked if row[col_silver]),
            sum(1 for row in linked if row[col_silver]) == BASELINE_LINKED_IN_SILVER,
        ),
        "linked_total": (len(linked), len(linked) == BASELINE_LINKED_TOTAL),
        "no_conflict_linked": (
            sum(1 for row in linked if row[col_score] != "mismatch"),
            sum(1 for row in linked if row[col_score] != "mismatch")
            == BASELINE_NO_CONFLICT_LINKED,
        ),
    }
    return report


def _bridge_account(bridge_conn: sqlite3.Connection) -> dict[str, Any]:
    """研究桥面现账（冻结基线 32,648/29,943 的对账面；v2 旧表已退役降级）。"""
    if not table_exists(bridge_conn, "jc_srct_identity"):
        return {
            "status": "retired_v2",
            "rows": 0,
            "linked": 0,
            "input_fingerprint": None,
            "last_build_at": None,
        }
    total = bridge_conn.execute(
        "SELECT COUNT(*) AS n FROM jc_srct_identity"
    ).fetchone()["n"]
    linked = bridge_conn.execute(
        "SELECT COUNT(*) AS n FROM jc_srct_identity WHERE status = 'linked'"
    ).fetchone()["n"]
    state = bridge_conn.execute(
        """
        SELECT input_fingerprint, last_build_at, stats
        FROM jc_srct_identity_state WHERE id = 1
        """
    ).fetchone()
    return {
        "rows": int(total),
        "linked": int(linked),
        "input_fingerprint": state["input_fingerprint"] if state else None,
        "last_build_at": state["last_build_at"] if state else None,
    }


def stoploss_report(
    conn: sqlite3.Connection,
    *,
    baseline_path: Path | None = None,
    bridge_conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """
    批 0 止损对账报告（CLI ``srct-stoploss-report`` 消费）。

    只读；各分段自证：解绑状态（fixtures 列）、错价逐项账（含审计冻结后
    增量）、守卫生效、基线分母复核、桥面对账。悬案（683467 双侧重验）
    从排除行 reason 透出，不在此裁决。
    """
    exclusions = [
        {
            "kind": row["kind"],
            "fixture_id": int(row["fixture_id"] or 0),
            "event_id": row["event_id"],
            "team_id": int(row["team_id"] or 0),
            "alias": row["alias"],
            "source": row["source"],
            "reason": row["reason"],
            "created_at": row["created_at"],
        }
        for row in conn.execute("SELECT * FROM identity_exclusions ORDER BY id")
    ]
    unbound: list[dict[str, object]] = []
    for fixture_id, event_id in sorted(ix_store.excluded_propline_bindings(conn)):
        row = conn.execute(
            "SELECT propline_event_id FROM fixtures WHERE id = ?",
            (fixture_id,),
        ).fetchone()
        unbound.append(
            {
                "fixture_id": fixture_id,
                "excluded_event_id": event_id,
                "current_propline_event_id": row["propline_event_id"] if row else None,
                "cleared": row is None or row["propline_event_id"] is None,
                "fixture_exists": row is not None,
            }
        )
    report: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "exclusions": exclusions,
        "unbind": unbound,
        "audit_freeze": {
            "observations": AUDIT_FREEZE_OBSERVATIONS,
            "prices": AUDIT_FREEZE_PRICES,
        },
        "wrong_prices": _wrong_price_ledger(conn),
        "guards": _guard_checks(conn),
    }
    if baseline_path is not None:
        report["baseline_recheck"] = _baseline_recheck(baseline_path)
    if bridge_conn is not None:
        report["bridge_account"] = _bridge_account(bridge_conn)
    return report


def _dump_jsonl_gz(rows: list[dict[str, Any]], path: Path) -> dict[str, Any]:
    """行集 → gzip jsonl + {sha256, rows}（manifest 工件口径）。"""
    payload = "\n".join(json.dumps(r, ensure_ascii=False, default=str) for r in rows)
    data = gzip.compress(payload.encode(), mtime=0)
    path.write_bytes(data)
    return {"sha256": hashlib.sha256(data).hexdigest(), "rows": len(rows)}


#: spec §Problem 冻结输入表（钉死值）。bronze 两前缀 + 旧 Silver parquet
#: 冻结时当场重哈希；日页/行情树项目指纹（隔离复建口径）只登记。
_SPEC_INPUT_PINS: dict[str, dict[str, int | str]] = {
    "bronze_prefix_1115": {
        "bytes": 108_671_983,
        "pinned": "9594b8490b907adbc615d7a0f0aaf16bc041eae655cd33f47513b44e2221c843",
    },
    "bronze_prefix_1121": {
        "bytes": 108_925_560,
        "pinned": "69784c4bf9ef9d008b319ca634889276601484ad9c2845e2114dfe583ed581af",
    },
    "old_silver_parquet": {
        "pinned": "498922cefeaa2e9a1b52efc04367c012480c81d2437fe82e782117bf1a293595",
    },
    "srct_daypage_odds_project_fingerprint": {
        "pinned": "b42da9af4bf7e3ff",
    },
}


def _spec_input_pins(corpus_root: Path) -> dict[str, Any]:
    """
    Spec 冻结输入的可复算钉。

    bronze 两前缀（按钉死字节数读前缀）+ 旧 Silver parquet 当场重哈希；
    日页/行情树项目指纹只登记 spec 值不重算。
    """
    bronze = corpus_root / "bronze" / JC_PROVIDER / f"{JC_SP_DATASET}.ndjson.gz"
    silver = corpus_root / "silver" / JC_PROVIDER / SP_EVENT_DATASET / "data.parquet"

    def prefix_sha(path: Path, size: int) -> str | None:
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                remaining = size
                while remaining > 0:
                    chunk = handle.read(min(1 << 20, remaining))
                    if not chunk:
                        return None  # 文件短于钉死窗口=非该版本
                    digest.update(chunk)
                    remaining -= len(chunk)
        except OSError:
            return None
        return digest.hexdigest()

    bronze_1115_bytes = int(_SPEC_INPUT_PINS["bronze_prefix_1115"]["bytes"])
    bronze_1121_bytes = int(_SPEC_INPUT_PINS["bronze_prefix_1121"]["bytes"])
    observed = {
        "bronze_prefix_1115": prefix_sha(bronze, bronze_1115_bytes),
        "bronze_prefix_1121": prefix_sha(bronze, bronze_1121_bytes),
        "old_silver_parquet": _sha256_file(silver) if silver.exists() else None,
        "srct_daypage_odds_project_fingerprint": None,
    }
    pins = {
        name: {**spec, "observed": observed[name]}
        for name, spec in _SPEC_INPUT_PINS.items()
    }
    for pin in pins.values():
        pin["matches"] = (
            None if pin["observed"] is None else pin["observed"] == pin["pinned"]
        )
    return pins


def freeze_baseline(
    bridge_conn: sqlite3.Connection,
    duck_con: DuckCon,
    out_dir: Path,
    *,
    run_conn: sqlite3.Connection | None = None,
    code_version: str = "",
    corpus_root: Path | None = None,
) -> dict[str, Any]:
    """
    冻结起始基线到证据目录（CLI ``srct-freeze-baseline`` 消费）。

    冻结件=完整桥表三件（jc_srct_identity / 变体 / state）+ 源 T 维表
    （fixture_universe 桥投影，与桥构建同 SQL 口径）+ 逐 ID 基线底稿
    （存在则随 manifest 钉指纹）+ spec 输入钉（bronze 前缀/旧 Silver
    parquet 当场重哈希）+ 运行面水位（错价对当前计数）。manifest 为唯一
    索引；重跑覆盖同名工件（确定性 gzip，mtime=0）。重跑先摘旧 manifest
    ——中途断电留下的是「无 manifest」（可察觉），不是描述已换字节的
    陈旧 manifest（正确性 F3）。
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").unlink(missing_ok=True)
    manifest: dict[str, Any] = {
        "created_at": utc_now_iso(),
        "code_version": code_version,
    }
    if corpus_root is not None:
        manifest["spec_input_pins"] = _spec_input_pins(corpus_root)

    bridge_dir = out_dir / "bridge"
    bridge_dir.mkdir(exist_ok=True)
    manifest["bridge"] = {
        "jc_srct_identity": _dump_jsonl_gz(
            [
                dict(row)
                for row in bridge_conn.execute(
                    """
                    SELECT * FROM jc_srct_identity ORDER BY jc_match_id
                    """
                )
            ],
            bridge_dir / "jc_srct_identity.jsonl.gz",
        ),
        "jc_srct_name_variants": _dump_jsonl_gz(
            [
                dict(row)
                for row in bridge_conn.execute(
                    """
                    SELECT * FROM jc_srct_name_variants
                    ORDER BY jc_team_id, jc_name, srct_name
                    """
                )
            ],
            bridge_dir / "jc_srct_name_variants.jsonl.gz",
        ),
        "state": dict(
            bridge_conn.execute(
                """
                SELECT input_fingerprint, last_run_at, last_build_at, stats
                FROM jc_srct_identity_state WHERE id = 1
                """
            ).fetchone()
            or {}
        ),
    }
    manifest["bridge"]["account"] = _bridge_account(bridge_conn)

    dim_dir = out_dir / "srct-dim"
    dim_dir.mkdir(exist_ok=True)
    result = duck_con.execute(
        """
        SELECT sid, league, kickoff, home, away, season, home_goals, away_goals
        FROM fixture_universe ORDER BY sid
        """
    )
    columns = [description[0] for description in result.description]
    universe = [dict(zip(columns, row, strict=True)) for row in result.fetchall()]
    manifest["srct_universe"] = _dump_jsonl_gz(
        universe, dim_dir / "fixture_universe.jsonl.gz"
    )

    baseline_path = out_dir / "official-identity-baseline.jsonl.gz"
    if baseline_path.exists():
        manifest["official_identity_baseline"] = {
            "sha256": _sha256_file(baseline_path),
            "bytes": baseline_path.stat().st_size,
        }

    if run_conn is not None:
        fixture_id, source = AUDIT_WRONG_PAIR
        rows = run_conn.execute(
            """
            SELECT COUNT(*) AS price_rows,
                   COUNT(DISTINCT observation_id) AS observations,
                   MIN(captured_at) AS first_captured,
                   MAX(captured_at) AS last_captured
            FROM odds_snapshots WHERE fixture_id = ? AND source = ?
            """,
            (fixture_id, source),
        ).fetchone()
        manifest["run_watermarks"] = {
            f"{fixture_id}:{source}": dict(rows),
            # v65 部署前运行库无排除表；部署后同查询复查（增量收敛为 0）
            "exclusions_table_present": table_exists(run_conn, "identity_exclusions"),
        }

    manifest_path = out_dir / "manifest.json"
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str) + "\n"
    )
    return manifest


__all__ = [
    "AUDIT_FREEZE_OBSERVATIONS",
    "AUDIT_FREEZE_PRICES",
    "freeze_baseline",
    "stoploss_report",
]


# ---------------------------------------------------------------------------
# 方向审计（票 01 路线 C 第一步）：足彩官方名单序 = 竞彩赔率/赛果帧序
#
# 研究件在 ``docs/plans/srct-identity-followup-20261126/research/``：报告
# ``frame-reversed-census.md``、名单序普查脚本 ``pool_census.py``——本节的
# 匹配规则原样移植自后者，不另立规则。

#: 名单序判定的取值；``absent`` = 该 matchId 不在名单
PoolOrder = Literal["same", "reversed", "ambiguous", "other", "absent"]

#: 名单对竞彩名字的序（``absent`` 之外的四值）
_PoolNameRel = Literal["same", "reversed", "ambiguous", "other"]

#: 名单序反序——方向候选的筛选值（取数与出证共用，不各写各的字面量）
_REVERSED: PoolOrder = "reversed"

#: 名字比对前抹掉的字符（pool_census.py 的 norm）
_POOL_NAME_NOISE = re.compile(r"[\s·\-\.()（）]")

#: 缩写包含匹配的最短长度（单字子串会误命中他队）
_POOL_NAME_MIN_CHARS = 2

#: 方向候选的证据出处（队列 evidence 字段）
_DIRECTION_EVIDENCE = "运行库 pool_matches 足彩官方名单序（名单序=竞彩赔率/赛果帧序）"

#: 方向裁决被物化拒施的出证（队列 orientation_conflicts 族 evidence 字段）
_ORIENTATION_CONFLICT_EVIDENCE = (
    "身份面 jc_srct_catalog.meta.orientation_conflict（方向裁决 confirm 被物化"
    "拒施：名字同向且非对称比分相符——名字与赛果都否认换向，多为 subject 录错）"
)

#: 开球纪元门待裁的出证（队列 league_free_epoch_review 族 evidence 字段）
_LEAGUE_FREE_EPOCH_EVIDENCE = (
    "身份面 jc_srct_catalog.meta.epoch_conflict（league_free 兜底被开球纪元门"
    f"拦下：唯一候选的开球日距末次变价超过 {jsi.LEAGUE_FREE_MAX_DRIFT_DAYS} 天，"
    "不在正常的停售→开球关系内——跨赛事链接待逐项核）"
)

#: 跨标签门待裁的出证（队列 cross_label_review 族 evidence 字段）
_CROSS_LABEL_EVIDENCE = (
    "身份面 jc_srct_catalog.meta.cross_label（v10 跨标签门：(竞彩标签, 源T 标签) 对"
    "不在赛事族登记表 JC_LEAGUE_FAMILIES、或源T stage 与登记阶段不符，不落链——"
    "逐项核赛事归属：确属同一赛事的阶段/变体=登记入表（随重建自动成链）或 "
    "catalog_link force_link 到该 sid，否则 confirm/defer 记账）"
)


def _pool_name_norm(name: str) -> str:
    """抹掉名字里的空白与标点（研究脚本 pool_census.py 的 norm；路径见本节头注）。"""
    return _POOL_NAME_NOISE.sub("", name or "")


def _pool_name_hit(x: str, y: str) -> bool:
    """缩写包含匹配：相等，或任一侧（够长）是另一侧的子串。"""
    return (
        x == y
        or (len(x) >= _POOL_NAME_MIN_CHARS and x in y)
        or (len(y) >= _POOL_NAME_MIN_CHARS and y in x)
    )


def _pool_name_rel(a_pool: str, b_pool: str, a_jc: str, b_jc: str) -> _PoolNameRel:
    """足彩名单 (a, b) 对竞彩 SP 载荷名字 (a, b) 的序。"""
    ap, bp, aj, bj = (
        _pool_name_norm(a_pool),
        _pool_name_norm(b_pool),
        _pool_name_norm(a_jc),
        _pool_name_norm(b_jc),
    )
    if not (ap and bp and aj and bj):
        return "other"
    same = _pool_name_hit(ap, aj) and _pool_name_hit(bp, bj)
    reversed_ = _pool_name_hit(ap, bj) and _pool_name_hit(bp, aj)
    if same and reversed_:
        return "ambiguous"
    if same:
        return "same"
    return "reversed" if reversed_ else "other"


def pool_order_verdict(
    home_jc: str, away_jc: str, listed_pairs: Sequence[PoolListedPair]
) -> PoolOrder:
    """
    足彩官方名单序对竞彩 SP 载荷名字的序（只读证据，不换向）。

    同一竞彩 matchId 下名单序 = 赔率/赛果帧序（普查 11,128 同序 / 1 反序即
    已知的 1026306，见 ``frame-reversed-census.md``）：``reversed`` 即「名字
    字段与帧相反」的候选——名字判不出、对称比分也测不出的换向靠它显形。
    匹配规则移植自研究脚本
    ``docs/plans/srct-identity-followup-20261126/research/pool_census.py`` 的
    ``norm``/``name_rel``（抹空白/间隔号/连字符/点/括号后做缩写包含匹配）；
    ``other`` = 名字比不上，``ambiguous`` = 两个方向都匹配上（洛里昂/里昂型）。

    ``listed_pairs`` = 该 matchId 在名单里出现过的主客对；空 = 不在名单
    （``absent``）。跨期名单序不一致时各对判定不同，同样归 ``ambiguous``
    （研究里跨期零翻转；不任取其一）。
    """
    verdicts: set[_PoolNameRel] = {
        _pool_name_rel(home, away, home_jc, away_jc) for home, away in listed_pairs
    }
    if not verdicts:
        return "absent"
    if len(verdicts) > 1:
        return "ambiguous"
    return verdicts.pop()


def _mirrored_score(meta: object) -> bool:
    """名字同向而终场比分恰好镜像（meta.score_reversed）。"""
    return bool(json.loads(str(meta or "{}")).get("score_reversed"))


def _listed_pairs_of(
    row: sqlite3.Row, pool_orders: PoolOrders
) -> Sequence[PoolListedPair]:
    """该行（竞彩 matchId）在名单里出现过的主客对；不在名单为空。"""
    return pool_orders.get(str(row["jc_match_id"]), ())


def _pool_order_of(
    row: sqlite3.Row, listed_pairs: Sequence[PoolListedPair]
) -> PoolOrder:
    """该行（竞彩名字）对其名单主客对的序。"""
    return pool_order_verdict(
        str(row["home_jc"] or ""), str(row["away_jc"] or ""), listed_pairs
    )


def _pool_order_field(
    row: sqlite3.Row, pool_orders: PoolOrders | None
) -> dict[str, Any]:
    """冲突条目的名单序字段；调用方没供名单序时不添键（输出保持旧形状）。"""
    if pool_orders is None:
        return {}
    return {"pool_order": _pool_order_of(row, _listed_pairs_of(row, pool_orders))}


def _roster_reversed_rows(
    rconn: sqlite3.Connection, pool_orders: PoolOrders
) -> Iterator[tuple[sqlite3.Row, Sequence[PoolListedPair]]]:
    """已链行里名单序反序者 → (行, 名单主客对)；名单为空时不扫面。"""
    if not pool_orders:
        return
    for row in rconn.execute(
        """
        SELECT jc_match_id, sid, home_jc, away_jc, score_check, meta
        FROM jc_srct_catalog
        WHERE status = 'linked'
        ORDER BY jc_match_id
        """
    ):
        listed_pairs = _listed_pairs_of(row, pool_orders)
        if _pool_order_of(row, listed_pairs) == _REVERSED:
            yield row, listed_pairs


def _direction_candidate(
    row: sqlite3.Row, listed_pairs: Sequence[PoolListedPair]
) -> dict[str, Any]:
    """方向候选条目：名单序反序的已链场，带比分旁证与名单所列主客。"""
    return {
        "subject": str(row["jc_match_id"]),
        "sid": row["sid"],
        "home_jc": row["home_jc"],
        "away_jc": row["away_jc"],
        "score_check": row["score_check"],
        # 比分只是旁证：镜像=帧反转型；相符=证据矛盾；对称或无比分=只有名单序
        "mirrored_score": _mirrored_score(row["meta"]),
        "pool_order": _REVERSED,
        "pool_listed": [list(pair) for pair in listed_pairs],
        "evidence": _DIRECTION_EVIDENCE,
    }


# ---------------------------------------------------------------------------
# 批 5 人工裁决通道：待裁队列出证（活面派生 + 金侧钉死位）


def batch5_observe_path(store_root: Path, business_date: str) -> Path:
    """批 5 观测面证据件路径（写口 tasks/读口晨检共用，单一出处）。"""
    return store_root / "reports" / "batch5-observe" / f"{business_date}.json"


#: 金侧待裁钉死位（批 3 移交批 5 人工通道；gold 域事实，此处只作出证）
XG_PENDING_SUBJECTS: list[dict[str, str]] = [
    {
        "subject": "1915276",
        "kind": "xg_pending",
        "note": "维罗纳–罗马：行政比分 0:0 ≠ 赛场结算 3:0，xG 归属需人工核",
    },
    {
        "subject": "2995512",
        "kind": "xg_pending",
        "note": "雷恩–巴黎：understat 主客顺序待核（批 3 已隔离为 srct 补位）",
    },
    {
        "subject": "2233252",
        "kind": "admin_flag",
        "note": "开塞利–加斯安泰普漏排复核：fdhist 行日期偏移 4 天超名字窗",
    },
]


#: 生效裁决按族的视图（``load_active_adjudications_by_kind`` 的返回形状）
ActiveByKind = Mapping[str, Mapping[str, sqlite3.Row]]

#: 对方向候选算了结的链裁决 decision：物化里只有这两个动链（withdraw 撤链、
#: force_link 重接）；confirm / defer 只记账、不动行
_LINK_DECISIONS_MOVING_CHAIN = frozenset({"withdraw", "force_link"})


def _is_decided(active: ActiveByKind, subject: str, *kinds: str) -> bool:
    """
    既有三族（结算冲突/双挂/金侧）的队列摘除判定。

    该 subject 有本族任一 decision 的生效行，或有生效的 catalog_link 行（链
    裁决是各族共解：对这三族，catalog_link confirm 的语义是对链本身的裁定）
    即摘。生效行按族取，不看「该 subject 最新一条生效行」：后落的别族行（含
    记账族 xg_pending/defer）不得遮蔽在先的生效裁决，否则已裁项会重新回到
    队列，而物化（同样按族取）照常施加。decision 语义在裁决账本体。

    批 5 correctness F2：裸 subject 跨 kind/跨 ID 命名空间摘除=数字撞号
    静默丢复核项——摘除必须同族；catalog_link 裁定动的是链本身，视为各族
    共解。
    """
    return any(
        subject in active.get(kind, ()) for kind in (*kinds, jsi.KIND_CATALOG_LINK)
    )


def _direction_is_decided(active: ActiveByKind, subject: str) -> bool:
    """
    方向候选的队列摘除判定：方向族任一 decision 的生效行，或**动链**的链裁决。

    catalog_link 的 confirm / defer 在物化里只记账、不动行：对既有三族它们是
    对链本身的裁定，照摘；对方向候选，链没动、方向族也没有生效裁决，名单序
    指出的问题原样留着——不算了结，候选留在队列。只有 withdraw / force_link
    才摘：它们动的是链本身（撤链后不再是已链行；强制重接=人工认领了这条链）。
    """
    if subject in active.get(jsi.KIND_CATALOG_ORIENTATION, ()):
        return True
    link = active.get(jsi.KIND_CATALOG_LINK, {}).get(subject)
    return link is not None and str(link["decision"]) in _LINK_DECISIONS_MOVING_CHAIN


def _orientation_conflict_rows(rconn: sqlite3.Connection) -> list[sqlite3.Row]:
    """身份面里 ``meta.orientation_conflict`` 为真的已链行（物化拒施了方向裁决）。"""
    return rconn.execute(
        """
        SELECT jc_match_id, sid, home_jc, away_jc, score_check
        FROM jc_srct_catalog
        WHERE status = 'linked' AND json_extract(meta, '$.orientation_conflict') = 1
        ORDER BY jc_match_id
        """
    ).fetchall()


def _orientation_conflict(
    row: sqlite3.Row, active: ActiveByKind, pool_orders: PoolOrders
) -> dict[str, Any]:
    """只读族条目：被拒施的那场 + 当前生效的方向裁决行 id（撤回时 --supersedes 用）。"""
    subject = str(row["jc_match_id"])
    ruling = active.get(jsi.KIND_CATALOG_ORIENTATION, {}).get(subject)
    return {
        "subject": subject,
        "sid": row["sid"],
        "home_jc": row["home_jc"],
        "away_jc": row["away_jc"],
        "score_check": row["score_check"],
        "orientation_ruling_id": int(ruling["id"]) if ruling is not None else None,
        "pool_order": _pool_order_of(row, _listed_pairs_of(row, pool_orders)),
        "evidence": _ORIENTATION_CONFLICT_EVIDENCE,
    }


def _league_free_epoch_rows(rconn: sqlite3.Connection) -> list[sqlite3.Row]:
    """开球纪元门拦下的行（ambiguous ∧ cause=league_free_epoch_conflict）。"""
    return rconn.execute(
        """
        SELECT jc_match_id, league_jc, last_change_date, meta
        FROM jc_srct_catalog
        WHERE status = ? AND cause = ?
        ORDER BY jc_match_id
        """,
        (jsi.STATUS_AMBIGUOUS, jsi.CAUSE_LEAGUE_FREE_EPOCH_CONFLICT),
    ).fetchall()


def _league_free_epoch_item(row: sqlite3.Row) -> dict[str, Any]:
    """
    开球纪元门条目：被拦的官方 ID 与候选的源T 联赛/开球日/位移。

    证据取自物化写进的 ``meta.epoch_conflict``（队列不必回查 universe）；
    老面没有该键时退回裸候选 sid。
    """
    meta: dict[str, Any] = json.loads(str(row["meta"]) or "{}")
    candidates: list[dict[str, Any]] = meta.get("epoch_conflict") or [
        {"sid": sid} for sid in meta.get("candidates", ())
    ]
    return {
        "subject": str(row["jc_match_id"]),
        "league_jc": row["league_jc"],
        "last_change_date": row["last_change_date"],
        "candidates": candidates,
        "evidence": _LEAGUE_FREE_EPOCH_EVIDENCE,
    }


def _cross_label_rows(rconn: sqlite3.Connection) -> list[sqlite3.Row]:
    """跨标签门拦下的行（ambiguous ∧ cause=cross_label_unverified）。"""
    return rconn.execute(
        """
        SELECT jc_match_id, league_jc, last_change_date, meta
        FROM jc_srct_catalog
        WHERE status = ? AND cause = ?
        ORDER BY jc_match_id
        """,
        (jsi.STATUS_AMBIGUOUS, jsi.CAUSE_CROSS_LABEL_UNVERIFIED),
    ).fetchall()


def _cross_label_item(row: sqlite3.Row) -> dict[str, Any]:
    """跨标签门条目：被拦的官方 ID 与候选的两侧标签/源T stage/位移/未通过原因。"""
    meta: dict[str, Any] = json.loads(str(row["meta"]) or "{}")
    candidates: list[dict[str, Any]] = meta.get("cross_label") or [
        {"sid": sid} for sid in meta.get("candidates", ())
    ]
    return {
        "subject": str(row["jc_match_id"]),
        "league_jc": row["league_jc"],
        "last_change_date": row["last_change_date"],
        "candidates": candidates,
        "evidence": _CROSS_LABEL_EVIDENCE,
    }


def _parse_goal_pair(raw: object) -> tuple[int, int] | None:
    if not isinstance(raw, str) or ":" not in raw:
        return None
    parts = raw.strip().split(":")
    if len(parts) != 2:  # noqa: PLR2004
        return None
    try:
        return int(parts[0]), int(parts[1])
    except ValueError:
        return None


def _linked_catalog_by_jc_id(
    rconn: sqlite3.Connection, jc_ids: Iterable[str]
) -> dict[str, sqlite3.Row]:
    if not table_exists(rconn, "jc_srct_catalog"):
        return {}
    keys_json = json.dumps(sorted(jc_ids))
    return {
        str(row["jc_match_id"]): row
        for row in rconn.execute(
            """
            SELECT jc_match_id, sid, home_jc, away_jc, home_srct, away_srct, meta
            FROM jc_srct_catalog
            WHERE status = 'linked'
              AND jc_match_id IN (SELECT value FROM json_each(?))
            """,
            (keys_json,),
        )
    }


def _evaluate_live_frame_item(
    jc_id: str,
    fixture_pair: tuple[str, str],
    *,
    cat: sqlite3.Row | None,
    pool_orders: PoolOrders | None,
    uniform_scores: Mapping[str, str] | None,
    srct_scores: Mapping[str, tuple[int, int]] | None,
) -> dict[str, Any] | None:
    home_fx, away_fx = fixture_pair
    pairs = pool_orders.get(jc_id, ()) if pool_orders else ()
    pool_verdict = pool_order_verdict(home_fx, away_fx, pairs)
    meta: dict[str, Any] = (
        json.loads(str(cat["meta"]) or "{}") if cat is not None else {}
    )
    sid = str(cat["sid"]) if cat is not None and cat["sid"] is not None else None
    home_srct = (
        str(cat["home_srct"])
        if cat is not None and cat["home_srct"] is not None
        else None
    )
    away_srct = (
        str(cat["away_srct"])
        if cat is not None and cat["away_srct"] is not None
        else None
    )
    srct_name_rev = bool(
        cat is not None
        and home_srct
        and away_srct
        and (
            pool_order_verdict(home_fx, away_fx, [(home_srct, away_srct)]) == _REVERSED
            or bool(meta.get("orientation_swap"))
        )
    )
    u_raw = uniform_scores.get(jc_id) if uniform_scores else None
    u_pair = _parse_goal_pair(u_raw)
    srct_pair = (
        srct_scores[sid]
        if sid and srct_scores and sid in srct_scores
        else _parse_goal_pair(meta.get("srct_score"))
    )
    mirrored = False
    if cat is not None and u_pair is not None and srct_pair is not None:
        swapped = bool(meta.get("orientation_swap"))
        expected = (srct_pair[1], srct_pair[0]) if swapped else srct_pair
        counter = srct_pair if swapped else (srct_pair[1], srct_pair[0])
        mirrored = u_pair != expected and u_pair == counter

    signals = [
        sig
        for flag, sig in (
            (pool_verdict == _REVERSED, "pool_order_reversed"),
            (srct_name_rev, "srct_name_reversed"),
            (mirrored, "uniform_srct_score_mirrored"),
        )
        if flag
    ]
    if not signals:
        return None
    return {
        "subject": jc_id,
        "sid": sid,
        "home_fixture": home_fx,
        "away_fixture": away_fx,
        "home_srct": home_srct,
        "away_srct": away_srct,
        "uniform_score": u_raw,
        "srct_score": (
            f"{srct_pair[0]}:{srct_pair[1]}" if srct_pair is not None else None
        ),
        "pool_order": pool_verdict,
        "mirrored_score": mirrored,
        "signals": signals,
        "evidence": (
            "live_frame_guard: 运行面 fixtures/uniform/pool_matches"
            " × 研究面 jc_srct_catalog 方向与镜像只读核对"
        ),
    }


def live_frame_candidates(
    rconn: sqlite3.Connection,
    live_fixtures: Mapping[str, tuple[str, str]],
    *,
    pool_orders: PoolOrders | None = None,
    uniform_scores: Mapping[str, str] | None = None,
    srct_scores: Mapping[str, tuple[int, int]] | None = None,
    active: ActiveByKind | None = None,
) -> list[dict[str, Any]]:
    """
    实盘护栏（04-live-frame-guard）：运行面在售场消费研究面源T链接与足彩名单序。

    只读出证进人工通道，零自动换向、不动定价与结算：
    1. 开售首见比对 ``fixtures`` 主客 vs ``pool_matches`` 名单序；
    2. 在售场比对 ``fixtures`` 主客 vs ``jc_srct_catalog`` 源T 名字序；
    3. 完场后比对 ``uniform``（竞彩帧）vs 源T goals 是否镜像。
    """
    if not live_fixtures:
        return []
    resolved_active = (
        active if active is not None else jsi.load_active_adjudications_by_kind(rconn)
    )
    linked_by_jc = _linked_catalog_by_jc_id(rconn, live_fixtures.keys())
    candidates: list[dict[str, Any]] = []
    for jc_id, fixture_pair in sorted(live_fixtures.items()):
        if _direction_is_decided(resolved_active, jc_id) or (
            jc_id in resolved_active.get("settlement_conflict", ())
        ):
            continue
        item = _evaluate_live_frame_item(
            jc_id,
            fixture_pair,
            cat=linked_by_jc.get(jc_id),
            pool_orders=pool_orders,
            uniform_scores=uniform_scores,
            srct_scores=srct_scores,
        )
        if item is not None:
            candidates.append(item)
    return candidates


def adjudication_queue(
    rconn: sqlite3.Connection,
    pool_orders: PoolOrders | None = None,
    *,
    live_fixtures: Mapping[str, tuple[str, str]] | None = None,
    uniform_scores: Mapping[str, str] | None = None,
    srct_scores: Mapping[str, tuple[int, int]] | None = None,
) -> dict[str, Any]:
    """
    待人工裁决队列（批 5 结案材料组件；发布负责人=用户）。

    活面派生族：结算真冲突（linked ∧ score_check=mismatch——批 2 移交
    22 复核族+2 行政判罚）与双挂（多 JC ID 认领同 sid——23 例中 8 例
    复核族）；金侧钉死位（xg_pending/admin_flag）静态出证。已裁 subject 从
    队列摘除，按族取（:func:`_is_decided`）：该 subject 有本族任一 decision
    的生效行，或有生效的 catalog_link 行（链裁决是各族共解）即摘；后落的
    别族行（含记账族）不遮蔽在先的生效裁决。decision 语义在裁决账本体。

    ``pool_orders``（足彩官方名单序，:func:`pool_order_verdict` 的输入）给了
    才评方向：结算冲突族每条带 ``pool_order``，名单反序且未裁的已链场另成
    ``direction_candidates`` 族——只读出证，不换向；它的摘除口径只认方向族
    生效行与**动链**的链裁决（:func:`_direction_is_decided`），比既有三族
    窄一档。不给时输出仍是旧五键加 ``league_free_epoch_review``、不评方向；
    与名单序接入前的差别只有已裁项不再被别族行遮蔽后复现这一处。

    给了名单序另出只读族 ``orientation_conflicts``：身份面里
    ``meta.orientation_conflict`` 为真的已链行——对它落的方向 confirm 被物化
    拒施（名字同向且非对称比分相符），裁决没生效。不入摘除口径：行上旗在
    就在（链撤了、或裁决撤回并重建后才离开），不「裁了就消失」。

    ``league_free_epoch_review``（恒在，与名单序无关）：开球纪元门拦下的
    行——league_free 兜底的唯一候选开球日距末次变价超过
    ``LEAGUE_FREE_MAX_DRIFT_DAYS`` 天，物化不落链（ambiguous +
    ``league_free_epoch_conflict``）。只读列出候选的源T 联赛/开球日/位移，
    供人工裁决（确认同场=``catalog_link`` force_link 到该 sid，否则
    confirm/defer 记账）；摘除口径同既有三族（链裁决是各族共解）。

    ``cross_label_review``（恒在，v10）：跨标签门拦下的行——(竞彩标签, 源T
    标签) 对不在赛事族登记表、或源T stage 与登记阶段不符，物化不落链
    （ambiguous + ``cross_label_unverified``）。只读列出候选的两侧标签/源T
    stage/位移/未通过原因；摘除口径同上。
    """
    active = jsi.load_active_adjudications_by_kind(rconn)

    conflicts = [
        {
            "subject": str(r["jc_match_id"]),
            "sid": r["sid"],
            "home_jc": r["home_jc"],
            "away_jc": r["away_jc"],
            "score_check": r["score_check"],
            # 名字同向而比分恰好镜像：可能是竞彩盘口/赛果帧反序（经人工方向
            # 裁决归一），也可能是行政改判——先对外核实再裁
            "mirrored_score": _mirrored_score(r["meta"]),
            "evidence": "evidence/settlement-batch2.json (settled_mismatches)",
            **_pool_order_field(r, pool_orders),
        }
        for r in rconn.execute(
            """
            SELECT jc_match_id, sid, home_jc, away_jc, score_check, meta
            FROM jc_srct_catalog
            WHERE status = 'linked' AND score_check = 'mismatch'
            ORDER BY jc_match_id
            """
        )
        if not _is_decided(active, str(r["jc_match_id"]), "settlement_conflict")
    ]
    dual_rows = rconn.execute(
        """
        SELECT sid, jc_match_id, home_jc, away_jc, score_check
        FROM jc_srct_catalog
        WHERE status = 'linked' AND sid IS NOT NULL
        ORDER BY sid, jc_match_id
        """
    ).fetchall()
    by_sid: dict[str, list[dict[str, Any]]] = {}
    for r in dual_rows:
        by_sid.setdefault(str(r["sid"]), []).append(
            {
                "subject": str(r["jc_match_id"]),
                "home_jc": r["home_jc"],
                "away_jc": r["away_jc"],
                "score_check": r["score_check"],
            }
        )
    dual_claims = [
        {
            "sid": sid,
            "claims": claims,
            "evidence": "evidence/settlement-batch2.json (dual_claims)",
        }
        for sid, claims in sorted(by_sid.items())
        if len(claims) > 1
        and not any(
            _is_decided(active, str(c["subject"]), "dual_claim") for c in claims
        )
    ]
    gold_pending = [
        item
        for item in XG_PENDING_SUBJECTS
        if not _is_decided(active, item["subject"], item["kind"])
    ]
    league_free_epoch = [
        _league_free_epoch_item(row)
        for row in _league_free_epoch_rows(rconn)
        if not _is_decided(active, str(row["jc_match_id"]))
    ]
    cross_label = [
        _cross_label_item(row)
        for row in _cross_label_rows(rconn)
        if not _is_decided(active, str(row["jc_match_id"]))
    ]
    queue: dict[str, Any] = {
        "generated_at": utc_now_iso(),
        "settlement_conflict_review": conflicts,
        "dual_claim_review": dual_claims,
        "gold_pending": gold_pending,
        "league_free_epoch_review": league_free_epoch,
        "cross_label_review": cross_label,
        "channel": (
            "jc_identity_adjudications（研究库 v9 起 append-only；CLI "
            "identity-adjudicate 落账——catalog_link 裁决随重建入面，"
            "catalog_orientation 方向裁决随重建入面）"
        ),
    }
    if pool_orders is not None:
        queue["direction_candidates"] = [
            _direction_candidate(row, listed_pairs)
            for row, listed_pairs in _roster_reversed_rows(rconn, pool_orders)
            if not _direction_is_decided(active, str(row["jc_match_id"]))
        ]
        # 只读族：不参与摘除口径，行上旗在就在
        queue["orientation_conflicts"] = [
            _orientation_conflict(row, active, pool_orders)
            for row in _orientation_conflict_rows(rconn)
        ]
    if live_fixtures is not None:
        queue["live_frame_candidates"] = live_frame_candidates(
            rconn,
            live_fixtures,
            pool_orders=pool_orders,
            uniform_scores=uniform_scores,
            srct_scores=srct_scores,
            active=active,
        )
    return queue
