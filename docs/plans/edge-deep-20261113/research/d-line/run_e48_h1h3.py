#!/usr/bin/env python3
"""E-48 D 线 · H1 非线性/交互换基 + H3 非英伦切片扩面 跑数驱动
（prereg-e48-route-d.md §1.2/§1.3/§3/§4，2026-11-14 冻结；票 12 跑数段）。

规格=冻结预注册（唯一行为规格）；E-40/EM-1 仪器零改动 import 复用
（build_face/fit_route_a/run_route_a），本驱动只做装配扩展与形式换基。
实现层约定（预注册未显式钉死处）逐一备案于本头：

1. **H1 切片与候选族**：三形式（①交互项/②树族/③非线性 log-odds）×
   E-40 英伦四切片（英伦合并/E1/E0/SC0）=12 候选；基线=①市场 q
   （JC had SP 末笔简单归一，E-40 同锚）；特征集=③a 全集 5 表现类 z
   （②为其子集，形式对比不重复消融——备案）。SC0 验证/确认窗 JC 断供
   （2022/23 起，E-40 先例）→ 三形式 SC0 候选 p=1.0 入族。
2. **H1 形式实现**：
   - ①交互项=5 线性 + 10 两两乘积（原始 z 乘积后按展开名走
     Standardizer/fit_map 全链复用；τ∈{0.05,0.10,0.20} 开发窗 CV）；
   - ③非线性 log-odds=5 线性 + 5 二次项 + 5×3 分位铰链样条（结=开发窗
     25/50/75 分位冻结；τ 同上）；
   - ②树族=softmax(log q + g) 的 L2 梯度提升（g_A=−g_H−g_D 同识别
     约束）：每轮对 −∂NLL/∂g_H、−∂NLL/∂g_D 拟合 CART 回归树（直方图
     分裂），更新 g+=lr·(树输出−均值)（中心化=层位留驻 q）；超参=冻结
     网格深度 {3,4,6}×学习率 {0.03,0.05,0.1} 开发窗 CV 选一（并列取浅树、
     再取小学习率——备案）；轮数=150、min_leaf=40、bin=32 固定不进网格
     （备案：禁大规模搜参红线）。
3. **H3 切片与候选族**：corpus 15−英伦双联=13 赛事切片（杯赛
   stage='main' 限定）× E-40 步进（②vs①、③avs②）=26 候选 +
   hhad/ttg/crs 条件化族各一面（③h/③t/③c vs ③a，面=非英伦 13 合并
   池——池上 ②/③a 仅作前置步不另入族）=3 候选；τ 网格扩档
   {0.05,0.10,0.20,0.30}（§7「τ>0.20 单扩档 0.30」）。逐窗联合供给门槛
   ≥200（搜索/验证/确认各自核 JC SP 末笔∧赛果，E-44 修订）：验证窗供给
   <200 的切片读数不产、p=1.0 入族如实注记（SC0 先例；土超=JC 全窗零
   报价〔2026-11-14 全量实测无土耳其联赛行〕、瑞超=fixtures 全窗零行，
   均机械落账）。
4. **条件化族 z（E-40 通用仪器用法：「市场条件化增量检验」任何候选 z
   的边际信息，E-40 ledger 衍生原文）**：
   - ③h：z=hhad 末笔 goalLine（整数线）+ hhad 条件主胜概率
     P(H|¬D)_hhad−P(H|¬D)_had（2 特征）；
   - ③t：z=ttg 末笔 s0..s7 去水隐含期望进球 + P(T≥3)（2 特征，封盘
     格剔后归一）；
   - ③c：z=crs 末笔格去水聚合三向差 (π_crs,k−q_k)×3（胜其他/平其他/
     负其他按方向归并）。
   全部来自 JC bronze 同一 latest-per-matchId payload（零新表，红线 6）。
5. **BH 族（§4 轮级单家族）**：H1 12 + H3 26 + 条件族 3 = **41 候选**
   合一 BH（α=0.05 单侧）；全阴/样本不足/验证窗无行者 p=1.0 在族；
   分母=41 按轮级如实扩；确认窗族分母仍取 41。
6. **三窗纪律与密封（§3）**：窗=E-32 赛季切分（E-40 同款）；embargo=
   窗界两侧 14 日（中点式，E-40 备案同款）；28 日 expanding refit
   （DEV_START 锚）；两段式：--stage validation 产物先落盘、
   --stage confirmation 读 gate 才消费（GATE=FAIL 确认窗零触碰）；
   确认窗模型=搜索+验证单次 refit、τ/树超参/标准化统计量沿用验证窗
   冻结值。
7. **H3 装配扩展（唯一驱动侧差异，其余全链 import 复用）**：
   fixtures 装配 SQL 联赛域扩 13 赛事（E-40 load_fixtures 英伦字面量
   不可参数化——驱动侧镜像函数）；understat 装配去英伦过滤
   （UNDERSTAT_LEAGUE_MAP 5 联赛天然限界：西甲/德甲/意甲/法甲有 npxG，
   其余 9 切片 ③a 特征留空→零贡献=②，E-40 E1 先例）；JC 联赛映射扩
   11 非英伦名。embargo 界=H3 fixture 池窗界极值中点（E-40 公式同款，
   池不同故界不同——备案）。
8. **次读数与锚臂（§5.2）**：固定选择规则 JC SP 净收益
   （p̂·o>1.00/1.02/1.05，op−1 口径）验证窗可探；Shin/psc 锚敏感性臂
   只报不判（特征不变仅基线 q 换臂，τ/超参沿用主口径冻结值）。
9. **快照纪律**：主库 htft6 回填写中——运行面 sqlite 经 sqlite3 .backup
   快照后 ro（缺省 /tmp/e48-face-snapshot.db，2026-11-14 01:01 快照）；
   corpus duckdb/bronze 只读直开；零写任何库；唯一写出=本目录 JSON/raw
   （build_face JC 缓存写入 docs 树属 E-40 原行为，跑毕清 _cache）。
10. **冒烟**：--stage selftest 只跑 H3 装配+开发窗头部 MAP/树族机械，
    不产读数、不碰验证/确认窗（E-40 --smoke 同款 guard）。

用法（从主 checkout 根）：
  uv run python .scratch/edge-deep-20261113/research/d-line/run_e48_h1h3.py --stage selftest
  uv run python .scratch/edge-deep-20261113/research/d-line/run_e48_h1h3.py --stage validation
  uv run python .scratch/edge-deep-20261113/research/d-line/run_e48_h1h3.py --stage confirmation
"""

from __future__ import annotations

import argparse
import dataclasses
import datetime as dt
import gzip
import json
import math
import sys
import time
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

HERE = Path(__file__).resolve().parent  # .scratch/edge-deep-20261113/research/d-line
E40_RUN = HERE.parents[3] / "docs" / "plans" / "edge-research-20261112" / "research" / "13-route-a-run"
sys.path.insert(0, str(E40_RUN))
sys.path.insert(0, str(E40_RUN.parent / "10-feature-surface"))
sys.path.insert(0, str(E40_RUN.parents[3] / "apps" / "backend" / "src"))

import build_face as bf  # noqa: E402
import fit_route_a as fra  # noqa: E402
import run_route_a as rra  # noqa: E402

FACE_DB = "/tmp/e48-face-snapshot.db"
CORPUS = bf.CORPUS_DEFAULT
BRONZE = bf.BRONZE_JC_DEFAULT
RAW_OUT = HERE / "e48-h1h3-raw-output.txt"
RESULTS_VAL = HERE / "e48-h1h3-validation.json"
RESULTS_CONF = HERE / "e48-h1h3-confirmation.json"

# ---- H3 切片字典（prereg §7：corpus 15−英伦双联=13；杯赛 stage=main）----
H3_LEAGUES: tuple[str, ...] = (
    "西甲", "德甲", "意甲", "法甲", "荷甲", "葡超", "土超", "苏超",
    "瑞超", "挪超", "比甲", "欧冠杯", "欧罗巴杯",
)
CUPS = ("欧冠杯", "欧罗巴杯")
H3_SLICES: dict[str, tuple[str, ...]] = {lg: (lg,) for lg in H3_LEAGUES}
H3_POOLED = "非英伦13合并"
JC_MAP_EXT: dict[str, str] = {
    "西班牙甲级联赛": "西甲",
    "德国甲级联赛": "德甲",
    "意大利甲级联赛": "意甲",
    "法国甲级联赛": "法甲",
    "荷兰甲级联赛": "荷甲",
    "葡萄牙超级联赛": "葡超",
    "苏格兰超级联赛": "苏超",  # E-40 原有（SC0 断供背景不变）
    "瑞典超级联赛": "瑞超",
    "挪威超级联赛": "挪超",
    "比利时甲级联赛": "比甲",
    "欧洲冠军联赛": "欧冠杯",
    "欧罗巴联赛": "欧罗巴杯",
    # 土超：JC 全库零报价（2026-11-14 全量 73,968 行实测）——无映射行
}
H3_TAU_GRID = (0.05, 0.10, 0.20, 0.30)  # §7 τ>0.20 单扩档 0.30
H1_TAU_GRID = (0.05, 0.10, 0.20)
SUPPLY_FLOOR = 200  # 逐窗联合供给门槛（E-44 修订）
CONF_N_FLOOR = 100  # E-32 确认窗 n 地板

H1_BASE = rra.STEP_FEATURES["③a"]  # 5 表现类 z
H1_SLICES = bf.SLICES  # 英伦四切片（E-40 零改动）
TREE_GRID_DEPTH = (3, 4, 6)
TREE_GRID_LR = (0.03, 0.05, 0.1)
TREE_ROUNDS = 150
TREE_MIN_LEAF = 40
TREE_BINS = 32
ARMS = rra.ARMS
DAY_MS = rra.DAY_MS
H1_FORMS = ("①交互", "②树族", "③非线性")


# ================================================================ 装配（H3 扩展）

def load_fixtures_d(corpus: Path, leagues: tuple[str, ...]) -> list[bf.FixtureLite]:
    """bf.load_fixtures 镜像：联赛域扩 13 赛事（杯赛 stage=main；E-40 原函数
    SQL 字面量不可参数化——唯一驱动侧装配差异，头注 §7）。"""
    lg_list = ",".join(f"'{lg}'" for lg in leagues)
    cup_list = ",".join(f"'{c}'" for c in CUPS)
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        f"""
        SELECT sid, league, kickoff, season, home, away, home_goals, away_goals
        FROM match_features
        WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
          AND admin_excluded = false AND league IN ({lg_list})
          AND kickoff IS NOT NULL
          AND (league NOT IN ({cup_list}) OR stage = 'main')
        ORDER BY kickoff, sid
        """  # noqa: S608
    ).fetchall()
    con.close()
    out = []
    for sid, league, kickoff, season, home, away, hg, ag in rows:
        ms = bf.bj_ms(kickoff)
        out.append(
            bf.FixtureLite(
                sid=str(sid),
                league=str(league),
                kickoff_ms=ms,
                day=dt.datetime.fromtimestamp(ms / 1000, tz=bf.BEIJING).strftime("%Y-%m-%d"),
                season=str(season),
                home=str(home).replace(" ", ""),
                away=str(away).replace(" ", ""),
                home_goals=int(hg),
                away_goals=int(ag),
            )
        )
    return out


def load_understat_d(face: Any) -> list[bf.UnderstatRow]:
    """bf.load_understat 镜像去英伦过滤（UNDERSTAT_LEAGUE_MAP 5 联赛天然限界）。"""
    rows = face.execute(
        """
        SELECT league, datetime_utc, goals_home, goals_away, npxg_home, npxg_away
        FROM understat_matches
        WHERE npxg_home IS NOT NULL AND npxg_away IS NOT NULL
          AND goals_home IS NOT NULL AND goals_away IS NOT NULL
          AND is_result = 1
        """
    ).fetchall()
    out = []
    for league, d, gh, ga, nh, na in rows:
        league_cn = bf.UNDERSTAT_LEAGUE_MAP.get(str(league))
        if league_cn is None or league_cn not in H3_LEAGUES:
            continue
        out.append(
            bf.UnderstatRow(
                league=league_cn,
                day=str(d)[:10],
                goals_home=int(gh),
                goals_away=int(ga),
                npxg_home=float(nh),
                npxg_away=float(na),
            )
        )
    return out


def _num(v: Any) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f


def load_jc_bronze_d(bronze: Path) -> tuple[list[bf.JcAnchor], dict[str, dict[str, Any]]]:
    """bf.load_jc_bronze 镜像：非英伦映射 + hhad/ttg/crs 末笔 z（同一
    latest-per-matchId payload；append-only 后行胜出=E-40 三轴核语义）。"""
    latest: dict[str, dict[str, Any]] = {}
    with gzip.open(bronze, "rt") as fh:
        for line in fh:
            rec = json.loads(line)
            payload = rec.get("payload") or {}
            if payload.get("isCancel"):
                continue
            latest[str(rec["sid"])] = payload
    anchors: list[bf.JcAnchor] = []
    extras: dict[str, dict[str, Any]] = {}
    for match_id, payload in latest.items():
        oh = payload.get("oddsHistory") or {}
        league = JC_MAP_EXT.get(str(oh.get("leagueAllName") or ""))
        had = oh.get("hadList") or []
        if league is None or not had:
            continue
        close = had[-1]
        try:
            odds = (float(close["h"]), float(close["d"]), float(close["a"]))
            published = dt.datetime.strptime(
                f"{close['updateDate']} {close['updateTime']}", "%Y-%m-%d %H:%M:%S"
            ).replace(tzinfo=bf.BEIJING)
        except (KeyError, TypeError, ValueError):
            continue
        if min(odds) <= 1.0:
            continue
        score = None
        raw_score = payload.get("sectionsNo999")
        if isinstance(raw_score, str) and ":" in raw_score:
            try:
                score = (int(raw_score.split(":")[0]), int(raw_score.split(":")[1]))
            except ValueError:
                score = None
        anchors.append(
            bf.JcAnchor(
                match_id=match_id,
                league=league,
                home=str(oh.get("homeTeamAllName") or "").replace(" ", ""),
                away=str(oh.get("awayTeamAllName") or "").replace(" ", ""),
                day=str(close["updateDate"]),
                score=score,
                odds=odds,
                published_ms=int(published.timestamp() * 1000),
            )
        )
        extras[match_id] = _jc_playtype_extras(oh, odds)
    anchors.sort(key=lambda a: (a.day, a.league, a.home, a.away))
    return anchors, extras


def _jc_playtype_extras(oh: dict[str, Any], had: tuple[float, float, float]) -> dict[str, Any]:
    """hhad/ttg/crs 末笔 → 条件化族 z（头注 §4；封盘/坏值如实 None）。"""
    ex: dict[str, Any] = {}
    row = None
    for r in reversed(oh.get("hhadList") or []):
        h_, d_, a_ = _num(r.get("h")), _num(r.get("d")), _num(r.get("a"))
        gl = _num(r.get("goalLine"))
        if h_ and d_ and a_ and gl is not None and min(h_, d_, a_) > 1.0:
            row = (gl, h_, a_)
            break
    if row is not None:
        gl, h_, a_ = row
        ph = (1.0 / h_) / (1.0 / h_ + 1.0 / a_)
        had_cond = (1.0 / had[0]) / (1.0 / had[0] + 1.0 / had[2])
        ex["hhad_goal_line"] = gl
        ex["hhad_cond_gap"] = ph - had_cond
    ttg_cells: dict[int, float] | None = None
    for r in reversed(oh.get("ttgList") or []):
        cells: dict[int, float] = {}
        for k in range(8):
            if str(r.get(f"s{k}f") or "") == "1":
                continue  # 封盘格
            v = _num(r.get(f"s{k}"))
            if v is not None and v > 1.0:
                cells[k] = v
        if len(cells) >= 6:
            ttg_cells = cells
            break
    if ttg_cells is not None:
        inv = sum(1.0 / v for v in ttg_cells.values())
        ps = {k: (1.0 / v) / inv for k, v in ttg_cells.items()}
        ex["ttg_expected_goals"] = sum(k * p for k, p in ps.items())
        ex["ttg_p3plus"] = sum(p for k, p in ps.items() if k >= 3)
    crs_cells: dict[str, float] | None = None
    for r in reversed(oh.get("crsList") or []):
        cells: dict[str, float] = {}
        for k, v in r.items():
            if k.endswith("f") or not k.startswith("s"):
                continue
            f = _num(v)
            if f is None or f <= 1.0:
                continue
            if k in ("s-1sh", "s-1sd", "s-1sa"):
                cells[k] = f
            elif len(k) == 6 and k[3] == "s" and k[1:3].isdigit() and k[4:6].isdigit():
                cells[k] = f
        if len(cells) >= 20:
            crs_cells = cells
            break
    if crs_cells is not None:
        ph = pd_ = pa = 0.0
        for k, v in crs_cells.items():
            p = 1.0 / v
            if k == "s-1sh":
                ph += p
            elif k == "s-1sd":
                pd_ += p
            elif k == "s-1sa":
                pa += p
            else:
                hg_i, ag_i = int(k[1:3]), int(k[4:6])
                if hg_i > ag_i:
                    ph += p
                elif hg_i == ag_i:
                    pd_ += p
                else:
                    pa += p
        tot = ph + pd_ + pa
        if tot > 0:
            base = sum(1.0 / o for o in had)
            ex["crs_gap_h"] = ph / tot - (1.0 / had[0]) / base
            ex["crs_gap_d"] = pd_ / tot - (1.0 / had[1]) / base
            ex["crs_gap_a"] = pa / tot - (1.0 / had[2]) / base
    return ex


HHAD_Z = ("hhad_goal_line", "hhad_cond_gap")
TTG_Z = ("ttg_expected_goals", "ttg_p3plus")
CRS_Z = ("crs_gap_h", "crs_gap_d", "crs_gap_a")
COND_STEPS: dict[str, tuple[str, ...]] = {
    "③h": (*rra.STEP_FEATURES["③a"], *HHAD_Z),
    "③t": (*rra.STEP_FEATURES["③a"], *TTG_Z),
    "③c": (*rra.STEP_FEATURES["③a"], *CRS_Z),
}
H3_STEP_FEATURES: dict[str, tuple[str, ...]] = {**rra.STEP_FEATURES, **COND_STEPS}


def attach_extras(
    rows: list[rra.RunRow], anchor_mid_by_sid: dict[str, str], extras: dict[str, dict[str, Any]]
) -> list[rra.RunRow]:
    """条件化族 z 挂行（缺失=None→Standardizer 置零，E-40 §1.3 同款）。"""
    all_z = (*HHAD_Z, *TTG_Z, *CRS_Z)
    out = []
    for r in rows:
        mid = anchor_mid_by_sid.get(r.sid)
        ex = extras.get(mid, {}) if mid else {}
        out.append(dataclasses.replace(r, z={**r.z, **{k: ex.get(k) for k in all_z}}))
    return out


def build_slices_d(
    corpus: Path, face_db: str, bronze: str
) -> tuple[dict[str, list[rra.RunRow]], dict[str, Any]]:
    """rra.build_slices 镜像：13 赛事切片 + 非英伦合并池（条件族挂 z）。"""
    fixtures = load_fixtures_d(corpus, H3_LEAGUES)
    conn = bf.sqlite3.connect(f"file:{face_db}?mode=ro", uri=True)
    understat = load_understat_d(conn)
    conn.close()
    npxg = bf.pair_understat_npxg(
        [bf.UniverseFixture(f.sid, f.league, f.day, f.home_goals, f.away_goals) for f in fixtures],
        understat,
    )
    anchors, extras = load_jc_bronze_d(Path(bronze))
    anchors_by_sid, rounds = bf.pair_jc_anchors(fixtures, anchors)
    psc = rra.load_psc(corpus)
    anchor_mid_by_sid = {sid: a.match_id for sid, a in anchors_by_sid.items()}

    def kickoffs(seasons: tuple[str, ...]) -> list[int]:
        return [f.kickoff_ms for f in fixtures if f.season in seasons]

    boundaries = [
        (max(kickoffs(rra.SEARCH_SEASONS)) + min(kickoffs(rra.VAL_SEASONS))) / 2,
        (max(kickoffs(rra.VAL_SEASONS)) + min(kickoffs(rra.CONF_SEASONS))) / 2,
    ]
    embargo_ms = rra.EMBARGO_DAYS * DAY_MS
    all_features = set(rra.STEP_FEATURES["③a"])
    out: dict[str, list[rra.RunRow]] = {}
    audit: dict[str, Any] = {
        "boundaries_ms": boundaries,
        "pair_rounds": dict(rounds),
        "npxg_paired_sids": len(npxg),
        "understat_rows": len(understat),
        "jc_anchors_non_gb": len(anchors),
        "extras_coverage": {
            z: sum(1 for e in extras.values() if e.get(z) is not None) for z in (*HHAD_Z, *TTG_Z, *CRS_Z)
        },
    }
    for name, leagues in {**H3_SLICES, H3_POOLED: H3_LEAGUES}.items():
        universe = [f for f in fixtures if f.league in leagues]
        rows, _a = bf.build_rows(universe, npxg, anchors_by_sid)
        faces = bf.build_edge_features(sorted(rows, key=lambda r: (r.kickoff_ms, r.sid)))
        slice_rows: list[rra.RunRow] = []
        for row in rows:
            win = rra.window_of(row.season)
            if win is None:
                continue
            if row.sp_h is None or row.sp_d is None or row.sp_a is None:
                continue
            if any(abs(row.kickoff_ms - b) < embargo_ms for b in boundaries):
                continue
            face = faces.get(row.sid)
            if face is None:
                continue
            p = psc.get(row.sid)
            slice_rows.append(
                rra.RunRow(
                    sid=row.sid,
                    league=row.league,
                    season=row.season,
                    kickoff_ms=row.kickoff_ms,
                    window=win,
                    odds=(row.sp_h, row.sp_d, row.sp_a),
                    q=rra.devig_simple(row.sp_h, row.sp_d, row.sp_a),
                    q_shin=rra.shin_probs(row.sp_h, row.sp_d, row.sp_a),
                    q_psc=rra.devig_simple(*p) if p else None,
                    outcome=(
                        0 if row.home_goals > row.away_goals
                        else 1 if row.home_goals == row.away_goals else 2
                    ),
                    z={k: getattr(face, k) for k in all_features},
                )
            )
        if name == H3_POOLED:
            slice_rows = attach_extras(slice_rows, anchor_mid_by_sid, extras)
        slice_rows.sort(key=lambda r: (r.kickoff_ms, r.sid))
        out[name] = slice_rows
        audit[name] = {
            "n_fit": len(slice_rows),
            "n_by_window": {w: sum(1 for r in slice_rows if r.window == w)
                            for w in ("搜索", "验证", "确认")},
        }
    return out, audit


# ================================================================ 树族（形式②）

class HistTree:
    """直方图 CART 回归树（L2 损失；heap 节点编号；min_leaf/深度帽）。"""

    __slots__ = ("max_depth", "min_leaf", "edges", "splits", "n_slots", "leaf_vals")

    def __init__(self, max_depth: int, min_leaf: int) -> None:
        self.max_depth = max_depth
        self.min_leaf = min_leaf
        self.edges: list[np.ndarray] = []
        self.splits: list[tuple[int, float] | None] = []
        self.n_slots = 0
        self.leaf_vals: dict[int, float] = {}

    def fit(self, x: np.ndarray, y: np.ndarray) -> HistTree:
        n, f = x.shape
        n_slots = 2 ** (self.max_depth + 1) - 1
        self.n_slots = n_slots
        self.splits = [None] * n_slots
        self.leaf_vals = {}
        self.edges = []
        for j in range(f):
            qs = np.quantile(x[:, j], np.linspace(0.0, 1.0, TREE_BINS + 1)[1:-1])
            self.edges.append(np.unique(qs))
        bins = np.empty_like(x, dtype=np.int32)
        for j in range(f):
            bins[:, j] = np.searchsorted(self.edges[j], x[:, j], side="right")
        stack = [(np.arange(n), 0, 0)]
        while stack:
            rows, slot, dep = stack.pop()
            yr = y[rows]
            if dep >= self.max_depth or len(rows) < 2 * self.min_leaf or yr.var() <= 0.0:
                self.leaf_vals[slot] = float(yr.mean())
                continue
            s_tot = float(yr.sum())
            nn = float(len(rows))
            best_gain = 0.0
            best: tuple[int, float] | None = None
            base_gain = s_tot * s_tot / nn
            for j in range(f):
                b = bins[rows, j]
                cnt = np.bincount(b, minlength=TREE_BINS + 2).astype(np.float64)
                sm = np.bincount(b, weights=yr, minlength=TREE_BINS + 2)
                csum = np.cumsum(cnt)
                ssum = np.cumsum(sm)
                cl = csum[:-1]  # t=1..B+1 的左计数
                sl = ssum[:-1]
                cr = nn - cl
                sr = s_tot - sl
                ok = (cl >= self.min_leaf) & (cr >= self.min_leaf)
                if not ok.any():
                    continue
                gain = np.where(ok, sl * sl / np.maximum(cl, 1e-9)
                                + sr * sr / np.maximum(cr, 1e-9), -math.inf)
                t = int(np.argmax(gain))  # 0 基：split 于 bin t 与 t+1 之间
                if gain[t] > best_gain and gain[t] > base_gain:
                    best_gain = float(gain[t])
                    thr = self.edges[j][t] if t < len(self.edges[j]) else math.inf
                    best = (j, float(thr))
            if best is None:
                self.leaf_vals[slot] = float(yr.mean())
                continue
            j, thr = best
            mask = x[rows, j] <= thr
            left, right = rows[mask], rows[~mask]
            if len(left) == 0 or len(right) == 0:
                self.leaf_vals[slot] = float(yr.mean())
                continue
            self.splits[slot] = (j, thr)
            stack.append((left, 2 * slot + 1, dep + 1))
            stack.append((right, 2 * slot + 2, dep + 1))
        return self

    def predict(self, x: np.ndarray) -> np.ndarray:
        vals = np.zeros(self.n_slots)
        for k, v in self.leaf_vals.items():
            vals[k] = v
        node = np.zeros(x.shape[0], dtype=np.int64)
        for slot, sp in enumerate(self.splits):
            if sp is None:
                continue
            j, thr = sp
            at = node == slot
            if not at.any():
                continue
            m = at & (x[:, j] <= thr)
            node[m] = 2 * slot + 1
            node[at & ~m] = 2 * slot + 2
        return vals[node]


def _softmax_shift(logq: np.ndarray, gh: np.ndarray, gd: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """softmax(log q + g)，g=(gh, gd, −gh−gd)——**g 才带和零约束，log q 全三向
    原样保留**（fit_map 同参数化；修 bug 2026-11-14：初版误把约束加在完整
    logit 和上=第三向基线被改写，训练 NLL 起点即 2.28≫基线 0.99——E-41
    驱动内修正先例，修正留痕本行）。"""
    s_h = logq[:, 0] + gh
    s_d = logq[:, 1] + gd
    s_a = logq[:, 2] - gh - gd
    m = np.maximum(np.maximum(s_h, s_d), s_a)
    eh = np.exp(s_h - m)
    ed = np.exp(s_d - m)
    ea = np.exp(s_a - m)
    z = eh + ed + ea
    return eh / z, ed / z, ea / z


class Booster:
    """L2 梯度提升（g_A=−g_H−g_D 识别约束；中心化更新=层位留驻 q）。"""

    def __init__(self, depth: int, lr: float) -> None:
        self.depth = depth
        self.lr = lr
        self.trees_h: list[HistTree] = []
        self.trees_d: list[HistTree] = []
        self.cent_h: list[float] = []
        self.cent_d: list[float] = []

    def fit(self, logq: np.ndarray, z: np.ndarray, y: np.ndarray) -> Booster:
        n = len(y)
        ind = np.zeros((n, 3))
        ind[np.arange(n), y] = 1.0
        gh = np.zeros(n)
        gd = np.zeros(n)
        for _ in range(TREE_ROUNDS):
            ph, pd_, pa = _softmax_shift(logq, gh, gd)
            th = (ind[:, 0] - ph) - (ind[:, 2] - pa)
            td = (ind[:, 1] - pd_) - (ind[:, 2] - pa)
            tree_h = HistTree(self.depth, TREE_MIN_LEAF).fit(z, th)
            tree_d = HistTree(self.depth, TREE_MIN_LEAF).fit(z, td)
            ph_pred = tree_h.predict(z)
            pd_pred = tree_d.predict(z)
            ch, cd = float(ph_pred.mean()), float(pd_pred.mean())
            self.trees_h.append(tree_h)
            self.trees_d.append(tree_d)
            self.cent_h.append(ch)
            self.cent_d.append(cd)
            gh = gh + self.lr * (ph_pred - ch)
            gd = gd + self.lr * (pd_pred - cd)
        return self

    def predict_g(self, z: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        gh = np.zeros(z.shape[0])
        gd = np.zeros(z.shape[0])
        for tree, c in zip(self.trees_h, self.cent_h, strict=True):
            gh += tree.predict(z) - c
        for tree, c in zip(self.trees_d, self.cent_d, strict=True):
            gd += tree.predict(z) - c
        return self.lr * gh, self.lr * gd


def _boost_probs(
    rows: list[rra.RunRow], std: fra.Standardizer, features: tuple[str, ...],
    booster: Booster, arm: str
) -> dict[str, tuple[float, float, float]]:
    rs = rra.arm_rows(rows, arm)
    q = np.array([rra.q_of(r, arm) for r in rs])
    z = np.array([std.row_vector(r, features) for r in rs])
    logq = np.log(q)
    gh, gd = booster.predict_g(z)
    ph, pd_, pa = _softmax_shift(logq, gh, gd)
    return {r.sid: (float(a), float(b), float(c))
            for r, a, b, c in zip(rs, ph, pd_, pa, strict=True)}


def fit_boost(
    train: list[rra.RunRow], std: fra.Standardizer, features: tuple[str, ...],
    depth: int, lr: float, arm: str
) -> Booster:
    tr = rra.arm_rows(train, arm)
    if not tr:
        raise RuntimeError("训练面为空——口径外")
    q = np.array([rra.q_of(r, arm) for r in tr])
    z = np.array([std.row_vector(r, features) for r in tr])
    y = np.array([r.outcome for r in tr])
    return Booster(depth, lr).fit(np.log(q), z, y)


def tree_cv(
    dev: list[rra.RunRow], std: fra.Standardizer, features: tuple[str, ...], say: Any
) -> tuple[dict[str, float], tuple[int, float]]:
    """冻结网格 depth×lr 开发窗月滚 CV 选一（逐场合并 mean log-loss；
    并列取浅树、再取小学习率——备案）。"""
    end = dt.datetime.fromtimestamp(max(r.kickoff_ms for r in dev) / 1000 + 3600, tz=bf.BEIJING)
    folds = fra.monthly_folds(dev, fra.DEV_START, end)
    scores: dict[str, float] = {}
    for depth in TREE_GRID_DEPTH:
        for lr in TREE_GRID_LR:
            losses: list[float] = []
            t0 = time.time()
            for fold in folds:
                train, evals = fold["train"], fold["eval"]  # type: ignore[index]
                if not train or not evals:
                    continue
                booster = fit_boost(train, std, features, depth, lr, "main")
                probs = _boost_probs(evals, std, features, booster, "main")
                by_sid = {r.sid: r for r in evals}
                for sid, p in probs.items():
                    losses.append(-math.log(max(p[by_sid[sid].outcome], 1e-12)))
            key = f"d{depth}_lr{lr}"
            scores[key] = float(np.mean(losses)) if losses else math.inf
            say(f"    树 CV[{key}] mean log-loss={scores[key]:.6f}（{time.time() - t0:.0f}s）")
    best_key = min(scores, key=lambda k: (scores[k], int(k.split("_")[0][1:]), float(k.split("_lr")[1])))
    return scores, (int(best_key.split("_")[0][1:]), float(best_key.split("_lr")[1]))


def boost_rolling(
    rows: list[rra.RunRow], target: list[rra.RunRow], std: fra.Standardizer,
    features: tuple[str, ...], depth: int, lr: float, arm: str
) -> dict[str, tuple[float, float, float]]:
    """28 日 refit 网格出 target 预测（rra.rolling_predictions 树版镜像）。"""
    if not target:
        return {}
    target_last = max(r.kickoff_ms for r in target)
    dev_start_ms = int(fra.DEV_START.timestamp() * 1000)
    if min(r.kickoff_ms for r in target) < dev_start_ms:
        raise RuntimeError("target 行早于 DEV_START 网格锚——口径外")
    pool = rra.arm_rows(rows, arm)
    expected = rra.arm_rows(target, arm)
    probs_all: dict[str, tuple[float, float, float]] = {}
    point_ms = dev_start_ms
    while point_ms <= target_last:
        nxt_ms = point_ms + rra.REFIT_DAYS * DAY_MS
        seg = [r for r in expected if point_ms <= r.kickoff_ms < nxt_ms]
        if seg:
            booster = fit_boost([r for r in pool if r.kickoff_ms < point_ms],
                                std, features, depth, lr, arm)
            probs_all.update(_boost_probs(seg, std, features, booster, arm))
        point_ms = nxt_ms
    missing = [r.sid for r in expected if r.sid not in probs_all]
    if missing:
        raise RuntimeError(f"target 行未获预测（{len(missing)} 行）——网格覆盖异常")
    return probs_all


# ================================================================ 形式展开（H1 ①③）

def expand_interact(rows: list[rra.RunRow]) -> tuple[list[rra.RunRow], tuple[str, ...]]:
    pair_names = [f"{a}×{b}" for i, a in enumerate(H1_BASE) for b in H1_BASE[i + 1:]]
    out = []
    for r in rows:
        z = dict(r.z)
        for i, a in enumerate(H1_BASE):
            for b in H1_BASE[i + 1:]:
                va, vb = r.z.get(a), r.z.get(b)
                z[f"{a}×{b}"] = None if va is None or vb is None else va * vb
        out.append(dataclasses.replace(r, z=z))
    return out, (*H1_BASE, *pair_names)


def expand_nonlin(
    rows: list[rra.RunRow], dev: list[rra.RunRow]
) -> tuple[list[rra.RunRow], tuple[str, ...]]:
    """二次项+分位铰链样条（结=开发窗 25/50/75 分位冻结，PIT）。"""
    knots: dict[str, tuple[float, float, float]] = {}
    for fname in H1_BASE:
        vals = np.array([r.z[fname] for r in dev if r.z.get(fname) is not None])
        if len(vals) < 8:
            knots[fname] = (0.0, 0.0, 0.0)
        else:
            q = np.quantile(vals, (0.25, 0.50, 0.75))
            knots[fname] = (float(q[0]), float(q[1]), float(q[2]))
    sq = [f"{f}²" for f in H1_BASE]
    hn = [f"{f}|h{k}" for f in H1_BASE for k in (1, 2, 3)]
    out = []
    for r in rows:
        z = dict(r.z)
        for fname in H1_BASE:
            v = r.z.get(fname)
            z[f"{fname}²"] = None if v is None else v * v
            for k, kn in enumerate(knots[fname], start=1):
                z[f"{fname}|h{k}"] = None if v is None else max(0.0, v - kn)
        out.append(dataclasses.replace(r, z=z))
    return out, (*H1_BASE, *sq, *hn)


# ================================================================ 供给门槛/读数工具

def supply_table(slices: dict[str, list[rra.RunRow]]) -> dict[str, dict[str, int]]:
    return {name: {w: sum(1 for r in rows if r.window == w) for w in ("搜索", "验证", "确认")}
            for name, rows in slices.items()}


def gate_note(supply: dict[str, int]) -> str | None:
    if supply["搜索"] < SUPPLY_FLOOR:
        return f"搜索窗供给 {supply['搜索']}<{SUPPLY_FLOOR}——CV 不可跑（p=1.0 入族）"
    if supply["验证"] < SUPPLY_FLOOR:
        return (f"验证窗供给 {supply['验证']}<{SUPPLY_FLOOR}"
                f"（断供/未达注册门槛——p=1.0 入族，SC0 先例）")
    return None


def readings_for(
    val: list[rra.RunRow],
    probs_prev: dict[str, dict[str, tuple[float, float, float]]],
    probs_new: dict[str, dict[str, tuple[float, float, float]]],
    label: str,
    say: Any,
) -> dict[str, Any]:
    entry: dict[str, Any] = {}
    for arm in ARMS:
        rs = rra.arm_rows(val, arm)
        entry[arm] = rra.paired_reading(
            rra.logloss_vec(rs, probs_prev[arm]),
            rra.logloss_vec(rs, probs_new[arm]),
        )
        say(f"  主读数[{arm}] {label}: {rra.fmt_primary(entry[arm])}")
    entry["rps_main"] = rra.rps_reading(
        rra.rps_vec(rra.arm_rows(val, "main"), probs_prev["main"]),
        rra.rps_vec(rra.arm_rows(val, "main"), probs_new["main"]),
    )
    return entry


# ================================================================ stage：validation

def stage_validation(say: Any) -> dict[str, Any]:
    results: dict[str, Any] = {
        "stage": "validation",
        "built_at": dt.datetime.now(tz=bf.BEIJING).isoformat(timespec="seconds"),
        "h1": {"slices": {}}, "h3": {"slices": {}, "audit": {}},
        "supply": {}, "candidates": {},
    }
    pvals: dict[str, float] = {}
    notes: dict[str, str] = {}

    # ---------------- H3 ----------------
    say("== H3 非英伦切片扩面（13 赛事 + τ 扩档 0.30 + hhad/ttg/crs 条件化族）==")
    h3_slices, h3_audit = build_slices_d(CORPUS, FACE_DB, str(BRONZE))
    results["h3"]["audit"] = h3_audit
    supply = supply_table(h3_slices)
    results["supply"]["h3"] = supply
    for name in (*H3_LEAGUES, H3_POOLED):
        say(f"[H3 供给] {name}: {supply[name]}")
    say(f"[H3 条件族 z 覆盖（JC 锚内）] {h3_audit['extras_coverage']}")
    fra.TAU_GRID = H3_TAU_GRID  # §7 τ>0.20 单扩档（H3 段内生效）
    for name in H3_LEAGUES:
        rows = h3_slices[name]
        dev = [r for r in rows if r.window == "搜索"]
        val = [r for r in rows if r.window == "验证"]
        conf_n = sum(1 for r in rows if r.window == "确认")
        say(f"--- H3 切片 {name}: n={len(rows)}（搜索 {len(dev)} / 验证 {len(val)} / 确认 {conf_n}）")
        entry: dict[str, Any] = {"n_fit": len(rows),
                                 "n_by_window": {"搜索": len(dev), "验证": len(val), "确认": conf_n}}
        steps = ("②", "③a")
        gate = gate_note(supply[name])
        if gate:
            say(f"  {gate}")
            entry["gate_note"] = gate
            entry["readings"] = {}
            for st in steps:
                key = f"H3|{st}|{name}"
                pvals[key] = 1.0
                notes[key] = gate
                entry["readings"][st] = {"n": 0, "p_t": 1.0, "note": gate}
            results["h3"]["slices"][name] = entry
            continue
        entry.update(_linear_steps(rows, dev, val, steps, say))
        for st in steps:
            pvals[f"H3|{st}|{name}"] = entry["readings"][st]["main"]["p_t"]
        entry["secondary"] = _secondary(val, entry["val_probs"], ("①", *steps), say, name, "H3")
        del entry["val_probs"]
        results["h3"]["slices"][name] = entry
    # 合并池：仅条件化族三面入族（池上 ②/③a=前置步不另入族，头注 §3）
    rows = h3_slices[H3_POOLED]
    dev = [r for r in rows if r.window == "搜索"]
    val = [r for r in rows if r.window == "验证"]
    say(f"--- H3 条件族面 {H3_POOLED}: n={len(rows)}（搜索 {len(dev)} / 验证 {len(val)}）")
    pooled_entry: dict[str, Any] = {"n_fit": len(rows),
                                    "n_by_window": {"搜索": len(dev), "验证": len(val),
                                                    "确认": sum(1 for r in rows if r.window == "确认")}}
    gate = gate_note(supply[H3_POOLED])
    if gate:
        say(f"  {gate}")
        pooled_entry["gate_note"] = gate
        pooled_entry["readings"] = {}
        for st in COND_STEPS:
            key = f"H3|{st}|{H3_POOLED}"
            pvals[key] = 1.0
            notes[key] = gate
            pooled_entry["readings"][st] = {"n": 0, "p_t": 1.0, "note": gate}
    else:
        pooled_entry.update(
            _linear_steps(rows, dev, val, ("②", "③a", *COND_STEPS), say))
        for st in COND_STEPS:
            pvals[f"H3|{st}|{H3_POOLED}"] = pooled_entry["readings"][st]["main"]["p_t"]
        pooled_entry["secondary"] = _secondary(
            val, pooled_entry["val_probs"], ("①", "②", "③a", *COND_STEPS), say, H3_POOLED, "H3")
        del pooled_entry["val_probs"]
    results["h3"]["slices"][H3_POOLED] = pooled_entry

    # ---------------- H1 ----------------
    say("\n== H1 非线性/交互换基（三形式 × 英伦四切片）==")
    fra.TAU_GRID = H1_TAU_GRID  # H1 τ 三档（§7）
    h1_slices = rra.build_slices(CORPUS, FACE_DB, str(BRONZE))
    supply_h1 = supply_table(h1_slices)
    results["supply"]["h1"] = supply_h1
    for name in h1_slices:
        say(f"[H1 供给] {name}: {supply_h1[name]}")
    for name, rows in h1_slices.items():
        dev = [r for r in rows if r.window == "搜索"]
        val = [r for r in rows if r.window == "验证"]
        say(f"--- H1 切片 {name}: n={len(rows)}（搜索 {len(dev)} / 验证 {len(val)}）")
        entry = {"n_fit": len(rows),
                 "n_by_window": {"搜索": len(dev), "验证": len(val),
                                 "确认": sum(1 for r in rows if r.window == "确认")}}
        gate = gate_note(supply_h1[name])
        base_probs = {arm: rra.predict_probs(val, None, (), None, arm) for arm in ARMS}
        if gate:
            say(f"  {gate}")
            entry["gate_note"] = gate
            entry["readings"] = {}
            for form in H1_FORMS:
                key = f"H1|{form}|{name}"
                pvals[key] = 1.0
                notes[key] = gate
                entry["readings"][form] = {"n": 0, "p_t": 1.0, "note": gate}
            results["h1"]["slices"][name] = entry
            continue
        probs_by_form: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
        # ①交互
        rows_i, feats_i = expand_interact(rows)
        dev_i = [r for r in rows_i if r.window == "搜索"]
        val_i = [r for r in rows_i if r.window == "验证"]
        std_i = fra.Standardizer.fit(dev_i, feats_i)
        means_i, tau_i = rra.tau_cv(dev_i, std_i, feats_i)
        say(f"  τ CV[①交互] → τ*={tau_i}（{ {t: round(v, 6) for t, v in means_i.items()} }）")
        probs_i = {arm: rra.rolling_predictions(rows_i, val_i, std_i, feats_i, tau_i, arm)
                   for arm in ARMS}
        probs_by_form["①交互"] = probs_i
        entry["readings"] = {"①交互": readings_for(val, base_probs, probs_i, f"H1 ①交互|{name}", say)}
        entry["tau"] = {"①交互": tau_i}
        entry["std_frozen"] = {"①交互": {"mean": dict(std_i.mean), "sd": dict(std_i.sd)}}
        # ③非线性
        rows_n, feats_n = expand_nonlin(rows, dev)
        dev_n = [r for r in rows_n if r.window == "搜索"]
        val_n = [r for r in rows_n if r.window == "验证"]
        std_n = fra.Standardizer.fit(dev_n, feats_n)
        means_n, tau_n = rra.tau_cv(dev_n, std_n, feats_n)
        say(f"  τ CV[③非线性] → τ*={tau_n}（{ {t: round(v, 6) for t, v in means_n.items()} }）")
        probs_n = {arm: rra.rolling_predictions(rows_n, val_n, std_n, feats_n, tau_n, arm)
                   for arm in ARMS}
        probs_by_form["③非线性"] = probs_n
        entry["readings"]["③非线性"] = readings_for(val, base_probs, probs_n, f"H1 ③非线性|{name}", say)
        entry["tau"]["③非线性"] = tau_n
        entry["std_frozen"]["③非线性"] = {"mean": dict(std_n.mean), "sd": dict(std_n.sd)}
        # ②树族
        std_t = fra.Standardizer.fit(dev, H1_BASE)
        scores_t, (depth_t, lr_t) = tree_cv(dev, std_t, H1_BASE, say)
        say(f"  树族 CV → depth*={depth_t} lr*={lr_t}")
        probs_t = {arm: boost_rolling(rows, val, std_t, H1_BASE, depth_t, lr_t, arm)
                   for arm in ARMS}
        probs_by_form["②树族"] = probs_t
        entry["readings"]["②树族"] = readings_for(val, base_probs, probs_t, f"H1 ②树族|{name}", say)
        entry["tree_config"] = {"depth": depth_t, "lr": lr_t, "cv": scores_t,
                                "rounds": TREE_ROUNDS, "min_leaf": TREE_MIN_LEAF, "bins": TREE_BINS}
        entry["std_frozen"]["②树族"] = {"mean": dict(std_t.mean), "sd": dict(std_t.sd)}
        for form in H1_FORMS:
            pvals[f"H1|{form}|{name}"] = entry["readings"][form]["main"]["p_t"]
        sec: dict[str, Any] = {}
        for label in ("①", *H1_FORMS):
            probs = base_probs if label == "①" else probs_by_form[label]
            for thr in (1.00, 1.02, 1.05):
                sec[f"{label}|net>{thr:.2f}"] = rra.secondary_reading(val, probs["main"], thr)
        entry["secondary"] = sec
        results["h1"]["slices"][name] = entry

    # ---------------- BH 轮级单家族 ----------------
    fam_note = ("D 线一轮轮级单家族（E-32 修订 C）：H1 三形式×4 英伦切片=12 "
                "+ H3 {②,③a}×13 切片=26 + 条件化族 3 = 41；全阴/断供/供给未达 "
                "p=1.0 在族；H5 无候选不入族（红线 4）；H13 甲案不入族（人裁）")
    adj = rra.bh_adjust(pvals)
    survivors = sorted(k for k, v in adj.items() if v < rra.ALPHA)
    results["candidates"] = {"pvals": pvals, "notes": notes, "family": fam_note}
    results["bh"] = {"family": fam_note, "pvals": pvals, "adj": adj,
                     "alpha_one_sided": rra.ALPHA}
    results["gate"] = {
        "pass": bool(survivors), "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存在存活（prereg §1.2/§1.3 门；存活→确认窗一次消费）",
    }
    say("\n== BH（D 线轮级单家族 m=41，α=0.05 单侧）==")
    for k, v in sorted(pvals.items(), key=lambda kv: kv[1]):
        extra = f"（{notes[k]}）" if k in notes else ""
        say(f"  {k}: p={v:.4g} → adj={adj[k]:.4g}{'  ← 存活' if adj[k] < rra.ALPHA else ''}{extra}")
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（存活：{survivors or '无'}）==")
    if not survivors:
        say("== 确认窗不消费（holdout 纪律：门条件未满足，确认窗保持密封）==")
    return results


def _linear_steps(
    rows: list[rra.RunRow], dev: list[rra.RunRow], val: list[rra.RunRow],
    steps: tuple[str, ...], say: Any
) -> dict[str, Any]:
    """E-40 线性步进（τ CV→冻结→28 日 rolling 验证窗读数）——复用 rra 全链。"""
    out: dict[str, Any] = {"tau": {}, "std_frozen": {}, "tau_cv": {}, "readings": {}}
    val_probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {}
    for st in steps:
        feats = H3_STEP_FEATURES[st]
        std = fra.Standardizer.fit(dev, feats)
        out["std_frozen"][st] = {"mean": dict(std.mean), "sd": dict(std.sd)}
        means, best = rra.tau_cv(dev, std, feats)
        out["tau"][st] = best
        out["tau_cv"][st] = means
        say(f"  τ CV[{st}] → τ*={best}（{ {t: round(v, 6) for t, v in means.items()} }）")
        val_probs[st] = {arm: rra.rolling_predictions(rows, val, std, feats, best, arm)
                         for arm in ARMS}
    val_probs["①"] = {arm: rra.predict_probs(val, None, (), None, arm) for arm in ARMS}
    for st in steps:
        prev = "①" if st == "②" else ("②" if st == "③a" else "③a")
        say(f"  读数 {st} vs {prev}：")
        out["readings"][st] = readings_for(val, val_probs[prev], val_probs[st], f"{st}", say)
    out["val_probs"] = val_probs
    return out


def _secondary(
    val: list[rra.RunRow],
    val_probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]],
    labels: tuple[str, ...], say: Any, name: str, line: str
) -> dict[str, Any]:
    sec: dict[str, Any] = {}
    for label in labels:
        for thr in (1.00, 1.02, 1.05):
            sec[f"{label}|net>{thr:.2f}"] = rra.secondary_reading(val, val_probs[label]["main"], thr)
    for label in labels:
        nets = [f">{thr:.2f}: n_sel={sec[f'{label}|net>{thr:.2f}']['n_sel']}"
                f" mean={sec[f'{label}|net>{thr:.2f}'].get('mean', float('nan')):+.4f}"
                for thr in (1.00, 1.02, 1.05)]
        say(f"  次读数[{label}] {line}|{name}: " + " | ".join(nets))
    return sec


# ================================================================ stage：confirmation

def stage_confirmation(validation: dict[str, Any], say: Any) -> dict[str, Any]:
    gate = validation["gate"]
    if not gate["pass"]:
        say("== --stage confirmation：GATE=FAIL——确认窗未消费（本行即落账）==")
        return {"stage": "confirmation", "consumed": False, "reason": "gate FAIL"}
    say("== --stage confirmation：GATE=PASS（依据=e48-h1h3-validation.json 先行落账）=="
        " 确认窗一次性消费开始 ==")
    results: dict[str, Any] = {"stage": "confirmation", "consumed": True, "cells": {}}
    pvals: dict[str, float] = {}
    survivors = sorted(gate["survivors"])
    # 重装装配面（与 validation 同一装配器；τ 网格状态无涉——超参全部沿用冻结值）
    fra.TAU_GRID = H3_TAU_GRID
    h3_slices, _ = build_slices_d(CORPUS, FACE_DB, str(BRONZE))
    fra.TAU_GRID = H1_TAU_GRID
    h1_slices = rra.build_slices(CORPUS, FACE_DB, str(BRONZE))
    slices_all = {"H3": h3_slices, "H1": h1_slices}
    val_store = {"H3": validation["h3"]["slices"], "H1": validation["h1"]["slices"]}
    by_slice: dict[tuple[str, str], list[str]] = {}
    for k in survivors:
        line, form, name = k.split("|")
        by_slice.setdefault((line, name), []).append(k)
    for (line, name), keys in by_slice.items():
        rows = slices_all[line][name]
        vm = val_store[line][name]
        train = [r for r in rows if r.window in ("搜索", "验证")]
        conf = [r for r in rows if r.window == "确认"]
        if len(conf) < CONF_N_FLOOR:
            say(f"--- {line} 切片 {name}：确认窗供给 {len(conf)}<{CONF_N_FLOOR}——"
                f"确认读数 n=0 落账（E-32 n 地板）")
            for k in keys:
                pvals[k] = 1.0
                results["cells"][k] = {"n": 0, "note": f"确认窗供给 {len(conf)}<{CONF_N_FLOOR}"}
            continue
        say(f"--- {line} 切片 {name}（确认 n={len(conf)}，训练=搜索+验证 n={len(train)}）")
        probs: dict[str, dict[str, dict[str, tuple[float, float, float]]]] = {
            "①": {arm: rra.predict_probs(conf, None, (), None, arm) for arm in ARMS},
            "②": {}, "③a": {},
        }
        # 需要 prev 步的确认窗概率（存活键的 prev 链）
        need_forms = set()
        for k in keys:
            _, form, _ = k.split("|")
            need_forms.add(form)
            if line == "H1" or form == "②":
                continue
            need_forms.add("②" if form == "③a" else "③a")  # ③x prev=③a；③a prev=②
        for form in sorted(need_forms):
            if form == "①" or probs.get(form):
                continue
            if line == "H1" and form == "②树族":
                std_t = fra.Standardizer(mean=vm["std_frozen"]["②树族"]["mean"],
                                         sd=vm["std_frozen"]["②树族"]["sd"])
                cfg = vm["tree_config"]
                booster = fit_boost(train, std_t, H1_BASE, cfg["depth"], cfg["lr"], "main")
                probs[form] = {arm: _boost_probs(conf, std_t, H1_BASE, booster, arm)
                               for arm in ARMS}
                continue
            rows_x, feats = rows, H3_STEP_FEATURES[form]
            if line == "H1":
                if form == "①交互":
                    rows_x, feats = expand_interact(rows)
                elif form == "③非线性":
                    rows_x, feats = expand_nonlin(
                        rows, [r for r in rows if r.window == "搜索"])
                train_x = [r for r in rows_x if r.window in ("搜索", "验证")]
            else:
                train_x = train
            std = fra.Standardizer(mean=vm["std_frozen"][form]["mean"],
                                   sd=vm["std_frozen"][form]["sd"])
            theta = rra.fit_theta(train_x, std, feats, vm["tau"][form], "main")
            probs[form] = {arm: rra.predict_probs(conf, std, feats, theta, arm)
                           for arm in ARMS}
        for k in keys:
            _, form, _ = k.split("|")
            prev = "①" if (line == "H1" or form == "②") else ("②" if form == "③a" else "③a")
            cells: dict[str, Any] = {}
            for arm in ARMS:
                rs = rra.arm_rows(conf, arm)
                cells[arm] = rra.paired_reading(
                    rra.logloss_vec(rs, probs[prev][arm]),
                    rra.logloss_vec(rs, probs[form][arm]),
                )
                say(f"  确认主读数[{arm}] {k}: {rra.fmt_primary(cells[arm])}")
            for thr in (1.00, 1.02, 1.05):
                cells[f"net>{thr:.2f}"] = rra.secondary_reading(conf, probs[form]["main"], thr)
            results["cells"][k] = cells
            pvals[k] = cells["main"]["p_t"]
    adj_m2 = rra.bh_adjust(pvals, m=41)
    results["bh_m2"] = {
        "denominator": "m₂ 分母=m₁ 全集=41（prereg §4：防确认窗选择性读数，保守）",
        "pvals": pvals, "adj_m2": adj_m2, "alpha_one_sided": rra.ALPHA,
    }
    say("== BH（确认窗族 m₂，分母=41）==")
    for k, v in sorted(adj_m2.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={pvals[k]:.4g} → adj_m2={v:.4g}{'  ← 存活' if v < rra.ALPHA else ''}")
    return results


# ================================================================ main

def main() -> None:
    global FACE_DB  # noqa: PLW0603
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", choices=("selftest", "validation", "confirmation"), required=True)
    parser.add_argument("--face", default=FACE_DB)
    parser.add_argument("--corpus", default=str(CORPUS))
    parser.add_argument("--bronze", default=str(BRONZE))
    args = parser.parse_args()
    FACE_DB = args.face
    lines: list[str] = []

    def say(s: str = "") -> None:
        print(s, flush=True)
        lines.append(s)

    say(f"=== E-48 H1+H3 跑数 · stage={args.stage} · "
        f"{dt.datetime.now(tz=bf.BEIJING).isoformat(timespec='seconds')} ===")
    say(f"数据面：corpus={args.corpus} face={args.face} bronze={args.bronze}（sqlite=.backup 快照 ro）")
    say("BH=D 线轮级单家族 m=41（H1 12+H3 26+条件族 3）；embargo 14 日；28 日 expanding refit")

    if args.stage == "selftest":
        say("selftest：H3 装配+开发窗头部 MAP/树族机械运转（不产读数、不碰验证/确认窗）")
        h3_slices, audit = build_slices_d(Path(args.corpus), args.face, args.bronze)
        say(f"H3 装配（n_by_window）：{ {k: v['n_by_window'] for k, v in audit.items() if isinstance(v, dict) and 'n_by_window' in v} }")
        rows = h3_slices["西甲"]
        dev = [r for r in rows if r.window == "搜索"]
        say(f"selftest 西甲: n={len(rows)}（搜索 {len(dev)}）——线性 MAP 头折+树族 2000 行")
        std = fra.Standardizer.fit(dev, rra.STEP_FEATURES["②"])
        end = fra.DEV_START + dt.timedelta(days=150)
        folds = fra.monthly_folds([r for r in dev
                                   if r.kickoff_ms < int(end.timestamp() * 1000)],
                                  fra.DEV_START, end)
        t0 = time.time()
        fitted = 0
        for fold in folds:
            train, evals = fold["train"], fold["eval"]
            if not train or not evals:
                continue
            q = np.array([r.q for r in train])
            z = np.array([std.row_vector(r, rra.STEP_FEATURES["②"]) for r in train])
            y = np.array([r.outcome for r in train])
            theta, ok = fra.fit_map(q, z, y, 0.10)
            fitted += 1
            if not ok:
                raise RuntimeError("selftest fit_map 未收敛")
        say(f"  线性 MAP {fitted} 折全收敛（{time.time() - t0:.1f}s）")
        sub = dev[:2000]
        std5 = fra.Standardizer.fit(dev, H1_BASE)
        z5 = np.array([std5.row_vector(r, H1_BASE) for r in sub])
        q5 = np.array([r.q for r in sub])
        y5 = np.array([r.outcome for r in sub])
        booster = Booster(3, 0.05).fit(np.log(q5), z5, y5)
        p = _boost_probs(sub, std5, H1_BASE, booster, "main")
        ll = -np.mean([math.log(max(p[r.sid][r.outcome], 1e-12)) for r in sub])
        say(f"  树族 2000 行×{TREE_ROUNDS} 轮 ok：mean log-loss={ll:.6f}（{time.time() - t0:.1f}s）")
        say("selftest ok：装配+线性 MAP+树族机械运转；验证/确认窗未触碰")
        (HERE / "e48-h1h3-selftest.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return

    if args.stage == "validation":
        results = stage_validation(say)
        RESULTS_VAL.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str),
                               encoding="utf-8")
        say(f"验证窗读数已落账（读前落账：确认窗消费以此为前提）：{RESULTS_VAL.name}")
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        if not RESULTS_VAL.exists():
            raise SystemExit("缺 validation 产物——确认窗消费必须以先行落账为前提（holdout 纪律）")
        validation = json.loads(RESULTS_VAL.read_text(encoding="utf-8"))
        results = stage_confirmation(validation, say)
        RESULTS_CONF.write_text(json.dumps(results, ensure_ascii=False, indent=2, default=str),
                                encoding="utf-8")
        with RAW_OUT.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
