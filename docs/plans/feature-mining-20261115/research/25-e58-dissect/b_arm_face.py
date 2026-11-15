"""E-58 B 臂 H-B2 分钟疲劳面装配（票 25；prereg-25 §2「库内先发分钟」）。

供给链（全部只读）：bronze ``match_detail.ndjson.gz``（XI pid，两侧 starters
恰等 11=lineup-edge/E-57 审计口径；sid 去重取最新 fetched_at）× 研究库
``tm_player_links``（pid→player_id，票 08 身份桥）× ``tm_snap_appearances``
（逐员逐场 minutes_played）→ per（场×侧）XI as-of 窗口分钟和（E-57 折叠律
``D=(kickoff−12h).date()``、窗 [D−N, D) 严格；备案 e58_common §4）。

判读面=联赛行主判（首读 H-W2 形态）∩ XI 供给；杯行=注记臂。行级门槛=XI
内 ≥1 链接员（E-57 最小机械读法）；侧级零链接=该侧分钟诚实缺（None）。
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from e58_common import (  # noqa: E402
    FULL_XI_SIZE,
    MINUTES_MAIN_WINDOW,
    MINUTES_WINDOWS,
)
from face_assembly import FaceRow  # noqa: E402

#: 分钟加载批大小（SQLite 流式）
_LOAD_BATCH = 200_000


def asof_cutoff_date(kickoff: datetime) -> int:
    """PIT 折叠截止 D=（kickoff 北京墙钟−12h）的日历日（toordinal 键）。"""
    return (kickoff - timedelta(hours=12)).date().toordinal()


class MinutesStore:
    """链接球员出场分钟 as-of 索引（(pid, date) 全序+逐员日期前缀和）。

    日期键统一 toordinal()（窗口跨月/跨年比较与 searchsorted 兼容）。
    """

    def __init__(self, rows: list[tuple[int, int, float]]) -> None:
        rows.sort()
        self.pid = np.array([r[0] for r in rows], dtype=np.int64)
        self.date = np.array([r[1] for r in rows], dtype=np.int32)
        self.minutes = np.array([r[2] for r in rows], dtype=np.float64)
        self.csum = np.concatenate([[0.0], np.cumsum(self.minutes)])

    def window_minutes(self, player_id: int, d_lo: int, d_hi: int) -> float:
        """窗口 [d_lo, d_hi) 的 Σ分钟（无出场=0）。"""
        i = int(np.searchsorted(self.pid, player_id))
        if i >= self.pid.size or self.pid[i] != player_id:
            return 0.0
        dates = self.date[i:]
        # 逐员切片：同 pid 连续——用相邻边界
        j = int(np.searchsorted(self.pid, player_id, side="right"))
        left = int(np.searchsorted(dates[: j - i], d_lo, side="left"))
        right = int(np.searchsorted(dates[: j - i], d_hi, side="left"))
        if right <= left:
            return 0.0
        return float(self.csum[i + right] - self.csum[i + left])


def build_minutes_store(tm_db: str) -> tuple[MinutesStore, dict[str, int]]:
    """研究库链接员 appearances → 分钟索引（前缀和）。"""
    conn = sqlite3.connect(f"file:{tm_db}?mode=ro", uri=True)
    try:
        linked = [
            int(r[0])
            for r in conn.execute(
                "SELECT DISTINCT CAST(tm_player_id AS INTEGER) FROM tm_player_links"
            )
        ]
        pid_param = ",".join(str(p) for p in linked) or "-1"
        rows: list[tuple[int, int, float]] = []
        cur = conn.execute(
            f"""
            SELECT CAST(player_id AS INTEGER), date, CAST(minutes_played AS REAL)
            FROM tm_snap_appearances
            WHERE CAST(player_id AS INTEGER) IN ({pid_param})
              AND minutes_played IS NOT NULL
            """  # noqa: S608 id 集=研究库桥表常量，非用户输入
        )
        n_app = 0
        while True:
            batch = cur.fetchmany(_LOAD_BATCH)
            if not batch:
                break
            for pid, day, minutes in batch:
                n_app += 1
                rows.append((int(pid), _to_ord(str(day)), float(minutes or 0.0)))
        account = {
            "linked_players": len(linked),
            "appearance_rows_loaded": n_app,
        }
        return MinutesStore(rows), account
    finally:
        conn.close()


def _to_ord(day: str) -> int:
    """ISO 日期串 → toordinal（分钟索引日期键）。"""
    y, m, d = int(day[:4]), int(day[5:7]), int(day[8:10])
    return datetime(y, m, d).date().toordinal()


def load_xi_pids(
    corpus_root: Path, face_sids: dict[str, str]
) -> tuple[dict[str, dict[str, list[str]]], dict[str, int]]:
    """
    bronze match_detail → sid → {home_pids, away_pids}（两侧恰等 11）。

    单遍流式扫 ndjson.gz（只读）；sid 去重取最新 fetched_at（桥同款 >= 规则）。
    face_sids：需装配的 sid→stage（league/cup 分流用）。
    """
    latest: dict[str, str] = {}
    out: dict[str, dict[str, list[str]]] = {}
    xi_all_rows = 0
    xi_sids = 0
    path = corpus_root / "bronze" / "srct" / "match_detail.ndjson.gz"
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        for line in fh:
            row = json.loads(line)
            payload = row.get("payload") or {}
            lineup = payload.get("lineup") or {}
            home = lineup.get("home_starters") or []
            away = lineup.get("away_starters") or []
            full = len(home) == FULL_XI_SIZE and len(away) == FULL_XI_SIZE
            if full:
                xi_all_rows += 1  # 行级（sid×fetch）==11 计数（金值 38,765 口径）
            sid = str(row.get("sid"))
            fetched = str(row.get("fetched_at") or "")
            prev = latest.get(sid)
            if prev is not None and prev >= fetched:
                continue
            latest[sid] = fetched
            if sid in face_sids and full:
                out[sid] = {
                    "home_pids": [str(p.get("pid")) for p in home],
                    "away_pids": [str(p.get("pid")) for p in away],
                }
    account = {
        "xi_all_rows": xi_all_rows,
        "xi_face_sids": len(out),
    }
    return out, account


def _side_window_minutes(
    pids: list[str],
    links: dict[str, int],
    store: MinutesStore,
    d_cut: int,
) -> dict[int, float | None]:
    """单侧 XI → 逐窗分钟和（零链接员侧=None 诚实缺；备案 §4）。"""
    linked = [links[p] for p in pids if p in links]
    if not linked:
        return {n: None for n in MINUTES_WINDOWS}
    out: dict[int, float | None] = {}
    for n in MINUTES_WINDOWS:
        total = 0.0
        for pid in linked:
            total += store.window_minutes(pid, d_cut - n, d_cut)
        out[n] = total
    return out


def assemble_b2(
    tm_db: str,
    corpus_root: Path,
    league_rows: list[FaceRow],
    cup_rows: list[FaceRow],
    *,
    links: dict[str, int] | None = None,
    store: MinutesStore | None = None,
) -> tuple[dict[str, list[FaceRow]], dict[str, Any]]:
    """
    装配 H-B2 分钟疲劳面（主判=21 日窗联赛行；7/14 窗+杯行=只报不判臂）。

    返回 (faces, 账)。faces={"B2": 21 日主判联赛行, "B2_min7": 7 日臂,
    "B2_min14": 14 日臂, "B2_cup_arm": 21 日杯行臂}。
    """
    if store is None or links is None:
        store, store_acc = build_minutes_store(tm_db)
        conn = sqlite3.connect(f"file:{tm_db}?mode=ro", uri=True)
        try:
            links = {
                str(r[0]): int(r[1])
                for r in conn.execute(
                    "SELECT srct_pid, CAST(tm_player_id AS INTEGER) FROM tm_player_links"
                )
            }
        finally:
            conn.close()
    else:
        store_acc = {"linked_players": len(set(links.values()))}

    face_sids = {r.sid: r.stage for r in league_rows}
    face_sids.update({r.sid: r.stage for r in cup_rows})
    xi, xi_acc = load_xi_pids(corpus_root, face_sids)

    account: dict[str, Any] = {
        "minutes_store": store_acc,
        "xi_supply": xi_acc,
        "league_rows_in": len(league_rows),
        "cup_rows_in": len(cup_rows),
        "xi_league_rows": 0,
        "xi_cup_rows": 0,
        "zero_link_dropped": 0,
        "side_zero_link": 0,
    }

    def build(rows: list[FaceRow], stage_key: str) -> list[tuple[FaceRow, dict[int, dict[str, float | None]]]]:
        out_rows: list[tuple[FaceRow, dict[int, dict[str, float | None]]]] = []
        for r in rows:
            sides = xi.get(r.sid)
            if sides is None:
                continue
            account[stage_key] += 1
            d_cut = asof_cutoff_date(r.kickoff)
            mins_h = _side_window_minutes(sides["home_pids"], links, store, d_cut)
            mins_a = _side_window_minutes(sides["away_pids"], links, store, d_cut)
            if mins_h[MINUTES_MAIN_WINDOW] is None and mins_a[MINUTES_MAIN_WINDOW] is None:
                account["zero_link_dropped"] += 1
                continue
            if mins_h[MINUTES_MAIN_WINDOW] is None or mins_a[MINUTES_MAIN_WINDOW] is None:
                account["side_zero_link"] += 1
            out_rows.append((r, {0: mins_h, 1: mins_a}))
        return out_rows

    league_built = build(league_rows, "xi_league_rows")
    cup_built = build(cup_rows, "xi_cup_rows")

    def rows_with_key(
        built: list[tuple[FaceRow, dict[int, dict[str, float | None]]]], n: int
    ) -> list[FaceRow]:
        out: list[FaceRow] = []
        for r, sides in built:
            z = dict(r.z)
            z[f"min{n}_home"] = sides[0][n]
            z[f"min{n}_away"] = sides[1][n]
            z[f"min{n}_diff"] = (
                None
                if sides[0][n] is None or sides[1][n] is None
                else sides[0][n] - sides[1][n]
            )
            out.append(FaceRow(sid=r.sid, league=r.league, season=r.season,
                               kickoff=r.kickoff, stage=r.stage, outcome=r.outcome,
                               q=r.q, q_shin=r.q_shin, n_books=r.n_books, z=z))
        return out

    faces = {
        "B2": rows_with_key(league_built, MINUTES_MAIN_WINDOW),
        "B2_min7": rows_with_key(league_built, 7),
        "B2_min14": rows_with_key(league_built, 14),
        "B2_cup_arm": rows_with_key(cup_built, MINUTES_MAIN_WINDOW),
    }
    account["b2_main_rows"] = len(faces["B2"])
    account["b2_cup_arm_rows"] = len(faces["B2_cup_arm"])
    return faces, account
