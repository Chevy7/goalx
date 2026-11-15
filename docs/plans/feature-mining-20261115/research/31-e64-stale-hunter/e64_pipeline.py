"""E-64 陈盘猎手——数据面装配（抽取 parquet → 轨迹/移动事件/下注发射）。

02_coverage（n 账，盲于赛果）与 03_replay（唯一一次读数）共用此装配：
同一段代码产 n 与读数，杜绝两脚本口径漂移。装配确定性：同输入逐字节
同输出（排序键全序：sid/jc_match_id/时刻/行序）。
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq

import e64_lib as L

JcFaceAlias = L.JcFace


@dataclass(frozen=True)
class MatchFace:
    """一场 linked 面行（赛果字段只在 03_replay 侧并入——02 盲于赛果）。"""

    jc_match_id: str
    sid: str
    tier: str
    score_check: str | None
    season: str
    league_jc: str
    kickoff_ms: int


def load_faces(
    extract_dir: Path,
) -> tuple[
    dict[str, list[MatchFace]],
    dict[str, list[tuple[int, str, float, float, float]]],
    dict[str, JcFaceAlias],
]:
    """读抽取件 →（sid→faces / sid→sharp 事件 / jc_match_id→JC had 面）。"""
    linked = pq.read_table(extract_dir / "linked.parquet").to_pydict()
    faces_by_sid: dict[str, list[MatchFace]] = {}
    for i in range(len(linked["jc_match_id"])):
        kickoff_ms = linked["kickoff_ms"][i]
        face = MatchFace(
            jc_match_id=str(linked["jc_match_id"][i]),
            sid=str(linked["sid"][i]),
            tier=str(linked["tier"][i]),
            score_check=linked["score_check"][i],
            season=str(linked["season"][i]),
            league_jc=str(linked["league_jc"][i]),
            kickoff_ms=int(kickoff_ms),
        )
        faces_by_sid.setdefault(face.sid, []).append(face)

    sharp_tbl = pq.read_table(
        extract_dir / "sharp_events.parquet",
        columns=["sid", "bookmaker_id", "t_ms", "odds_home", "odds_draw", "odds_away"],
    ).to_pydict()
    sharp_by_sid: dict[str, list[tuple[int, str, float, float, float]]] = {}
    for i in range(len(sharp_tbl["sid"])):
        sharp_by_sid.setdefault(str(sharp_tbl["sid"][i]), []).append(
            (
                int(sharp_tbl["t_ms"][i]),
                str(sharp_tbl["bookmaker_id"][i]),
                float(sharp_tbl["odds_home"][i]),
                float(sharp_tbl["odds_draw"][i]),
                float(sharp_tbl["odds_away"][i]),
            )
        )

    jc_tbl = pq.read_table(
        extract_dir / "jc_had.parquet",
        columns=["match_id", "t_ms", "source_order", "odds_h", "odds_d", "odds_a"],
    ).to_pydict()
    jc_rows: dict[str, list[tuple[int, int, float, float, float]]] = {}
    for i in range(len(jc_tbl["match_id"])):
        jc_rows.setdefault(str(jc_tbl["match_id"][i]), []).append(
            (
                int(jc_tbl["t_ms"][i]),
                int(jc_tbl["source_order"][i]),
                float(jc_tbl["odds_h"][i]),
                float(jc_tbl["odds_d"][i]),
                float(jc_tbl["odds_a"][i]),
            )
        )
    jc_faces = {
        mid: L.build_jc_face(mid, rows) for mid, rows in jc_rows.items()
    }
    return faces_by_sid, sharp_by_sid, jc_faces


@dataclass(frozen=True)
class AssemblyResult:
    """装配输出：全部下注（PIT 已断言）+ 覆盖账计数 + 信号刻度校准池。

    signal_pool：陈盘确认面（JC 未变+确认点+可售护栏全过、未套信号门的
    评估集），逐例 (p_new, o_leg, p_jc_devig_leg)——四读数供给校准与
    信号刻度裁定的第一手账（n 面、盲于赛果）。
    """

    bets: list[L.Bet]
    account: dict[str, object]
    signal_pool: list[tuple[float, float, float]]


def assemble(
    faces_by_sid: dict[str, list[MatchFace]],
    sharp_by_sid: dict[str, list[tuple[int, str, float, float, float]]],
    jc_faces: dict[str, JcFaceAlias],
) -> AssemblyResult:
    """逐 sid 建 top-8 中位轨迹 → 逐 linked face 发射猎手注 + 计数。"""
    bets: list[L.Bet] = []
    acc: dict[str, object] = {
        "linked_sid": len(faces_by_sid),
        "linked_faces": sum(len(v) for v in faces_by_sid.values()),
        "sid_with_sharp_events": 0,
        "sid_with_traj_point_in_window": 0,
        "sid_with_move_event": 0,
        "faces_with_jc_had": 0,
        "move_events_up_by_bin": dict.fromkeys(L.MAG_BINS, 0),
        "move_events_up_total": 0,
        "funnel": dict.fromkeys(
            (
                "confirm_point_missing",
                "past_deadline",
                "jc_pre_missing",
                "jc_changed",
                "jc_odds_invalid",
                "signal_not_passed",
                "bets",
            ),
            0,
        ),
        "bets_by_cell": {},
        "traj_prev_gap_min": {},  # 移动事件 t_move−t_prev 分布（口径探明附属）
    }
    cell_counts: dict[tuple[str, str], int] = {}
    prev_gaps: list[int] = []
    signal_pool: list[tuple[float, float, float]] = []

    for sid, faces in sorted(faces_by_sid.items()):
        events = sharp_by_sid.get(sid)
        if not events:
            continue
        acc["sid_with_sharp_events"] = int(acc["sid_with_sharp_events"]) + 1
        kickoff = faces[0].kickoff_ms
        traj = L.build_trajectory(events)
        w_start = kickoff - int(L.WINDOW_START_HOURS * L.MS_HOUR)
        w_end = kickoff - int(L.WINDOW_END_MINUTES * L.MS_MIN)
        window_points = [p for p in traj if w_start <= p.t <= w_end]
        if window_points:
            acc["sid_with_traj_point_in_window"] = int(acc["sid_with_traj_point_in_window"]) + 1
        # 逐面发射（同 sid 多 JC 面=双挂面各自发射，账面单列）
        moves_all = L.detect_moves(traj, kickoff)
        for mv in moves_all:
            prev_gaps.append(traj[mv.idx_move].t - traj[mv.idx_prev].t)
        if moves_all:
            acc["sid_with_move_event"] = int(acc["sid_with_move_event"]) + 1
        for mv in moves_all:
            acc["move_events_up_by_bin"][mv.mag_bin] = (
                acc["move_events_up_by_bin"][mv.mag_bin] + 1
            )
            acc["move_events_up_total"] = int(acc["move_events_up_total"]) + 1
        for face in faces:
            jc = jc_faces.get(face.jc_match_id)
            if jc is None or not jc.times:
                continue
            acc["faces_with_jc_had"] = int(acc["faces_with_jc_had"]) + 1
            face_stats: dict[str, int] = {}
            face_bets = L.emit_bets(
                sid, traj, jc, kickoff, stats=face_stats, pool=signal_pool
            )
            for k, v in face_stats.items():
                acc["funnel"][k] = acc["funnel"].get(k, 0) + v
            for bet in face_bets:
                key = L.cell_key(bet)
                cell_counts[key] = cell_counts.get(key, 0) + 1
            bets.extend(face_bets)

    bets.sort(key=lambda b: (b.jc_match_id, b.t_move, b.leg))
    acc["bets_by_cell"] = {
        f"{lag}|{mag}": n
        for (lag, mag), n in sorted(cell_counts.items())
    }
    if prev_gaps:
        gaps_min = np.array(prev_gaps, dtype=np.float64) / L.MS_MIN
        acc["traj_prev_gap_min"] = {
            "n": int(gaps_min.size),
            "p50": float(np.median(gaps_min)),
            "p90": float(np.percentile(gaps_min, 90)),
            "share_gt_360min": float((gaps_min > 360.0).mean()),
        }
    return AssemblyResult(bets=bets, account=acc, signal_pool=signal_pool)


def load_goals(extract_dir: Path) -> dict[str, tuple[int, int]]:
    """sid→(home_goals, away_goals)（03_replay 侧赛果并入；02 不调用）。"""
    linked = pq.read_table(
        extract_dir / "linked.parquet",
        columns=["sid", "home_goals", "away_goals"],
    ).to_pydict()
    goals: dict[str, tuple[int, int]] = {}
    for i in range(len(linked["sid"])):
        goals[str(linked["sid"][i])] = (
            int(linked["home_goals"][i]),
            int(linked["away_goals"][i]),
        )
    return goals


def write_bets_parquet(bets: list[L.Bet], path: Path) -> None:
    """下注面落盘（审计可复核：逐字段含 PIT 时点三元组）。"""
    import pyarrow as pa

    schema = pa.schema(
        [
            pa.field("jc_match_id", pa.string()),
            pa.field("sid", pa.string()),
            pa.field("leg", pa.string()),
            pa.field("t_prev_ms", pa.int64()),
            pa.field("t_move_ms", pa.int64()),
            pa.field("t_bet_ms", pa.int64()),
            pa.field("odds", pa.float64()),
            pa.field("q_implied", pa.float64()),
            pa.field("p_new", pa.float64()),
            pa.field("edge_ret_pct", pa.float64()),
            pa.field("delta_pp", pa.float64()),
            pa.field("mag_bin", pa.string()),
            pa.field("lag_ms", pa.int64()),
        ]
    )
    table = pa.table(
        {
            "jc_match_id": [b.jc_match_id for b in bets],
            "sid": [b.sid for b in bets],
            "leg": [b.leg for b in bets],
            "t_prev_ms": [b.t_prev for b in bets],
            "t_move_ms": [b.t_move for b in bets],
            "t_bet_ms": [b.t_bet for b in bets],
            "odds": [b.odds for b in bets],
            "q_implied": [b.q_implied for b in bets],
            "p_new": [b.p_new for b in bets],
            "edge_ret_pct": [b.edge_ret_pct for b in bets],
            "delta_pp": [b.delta_pp for b in bets],
            "mag_bin": [b.mag_bin for b in bets],
            "lag_ms": [b.lag_ms for b in bets],
        },
        schema=schema,
    )
    pq.write_table(table, path)


def json_dump(obj: object, path: Path) -> None:
    path.write_text(
        json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False) + "\n",
        encoding="utf-8",
    )
