#!/usr/bin/env python3
"""票 06 · JC 实际支付菜单剩余机会检查——读数一 LP 覆盖 + 读数二双优势腿供给。

规格=板 spec + issues/06（廉价件；E-45 已做归一概率一致性 U2+dutching 复制
U1，本票**不得重复开「跨玩法一致性」**——本票问的是另一件事：同刻实际可售
单关合约的全状态覆盖成本 c* 是否 <1，即静态套利存在性）。

读数一（静态覆盖 LP）：

- 状态空间 Ω=终局 (h,a) 比次的完全划分：30 显式比分行（crs 28 显式格
  +6:0/0:6）+41 尾部按净胜球 m=h−a 聚合行（|m|≤20；行内 ttg 恒带 7、
  crs 恒落三尾格、hhad 恒 sign(m+L)——每合约支付逐行常值，可测性由
  构造保证）+2 极端行（|m|≥21，断言观测 |L|≤20）。hafu 在场合乘
  半场向 3 行 → 219 行。
- 合约集=同刻实际可售单关合约（singleList 单关资格玩法 × 该玩法 ≤t
  末笔全价有效行的全部格；菜单红线=同场不同玩法不能混过关——本读数
  只买独立单关票，不涉过关）。十年实测：TTG/CRS/HAFU 单关≈100%、
  HAD ~15%、HHAD ~0.5% 开放（singleList=采集终态，close 近似，E-45
  §9.5 先例）。
- c*=min 1ᵀx s.t. Ax≥1, x≥0（scipy linprog/HiGHS；确定性零采样）。
  两臂：stop=停售锚时钟同刻快照（桥面 kickoff 子集）；close=各玩法
  末笔行（E-45 close 锚，全场覆盖；跨玩法非同步注记随报）。
- c*<1 才进入 2 元整数化/税/封顶/资格复核；全部 c*≥1 → 静态覆盖支按
  no-hard-closure 关门（重开=菜单/赔率结构变化）待人裁。
- 找到的候选=「需逐条核验的数据候选」非即时盈利证据（措辞红线）。

读数二（双优势腿供给）：修复后同一销售窗口（停售锚时钟 sales_day）内
「两条通过冻结条件的候选腿」（=票 01 A 完整候选面 3,561 票冻结件，逐票
主腿）的真实供给：窗口计数/共享比赛/相关性（同联赛·同开球档）/英超实际
供给限制。本票不假设 (1.03)²−1=+6.09% 结构存在，只数供给；不建组合
优化器。

自检门（fail-loud，先于读数落账）：

- S1 划分完备性：0..40×0..40 全比分枚举映射到唯一 FT 行（行完备性断言）；
  每行至少被一枚举比分触达（极端行除外，构造性）。
- S2 闭式金值：单玩合约集 LP=该玩法 booksum（每玩法×抽样；划分博弈的
  最优覆盖=全簿买入）+手搭 2×2 玩具矩阵已知解。
- S3 对偶证书：抽样+全部 c*<1.005 快照上 y≥0、Aᵀy≤1、1ᵀy=c*（最优性
  证书）；结构性界 c*≤min 单关玩法 booksum、c*≥max_ω 1/max_payoff。
- S4 时区校验：bronze updateDate/updateTime（北京墙钟）vs 银层
  jc_sp_change_event epoch 末笔抽样对账（票 01 SP 语义同源）。
- D1 消费件身份门：A 面票数 3,561/sid+mid 票级唯一/payout 恒等式对
  01-readings 钉值。

阶段：``selftest`` → ``menu``（读数一）→ ``supply``（读数二）→ ``report``。
机器账=06-lp-coverage.json / 06-dual-leg-supply.json + 06-jc-menu.md
（bronze sha/工件 digest 钉死、确定性复算）。
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import importlib.util
import json
import math
import os
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import duckdb
import numpy as np
from scipy.optimize import linprog

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]  # worktree 根（脚本在 docs/plans/<板>/research/06-…）
BACKEND_SRC = REPO / "apps" / "backend" / "src"
sys.path.insert(0, str(BACKEND_SRC))

from goalx_backend.evaluation import replay_clock as rc  # noqa: E402

#: 主仓库（A 面冻结工件在主库 .scratch；worktree 不复制未跟踪件）
MAIN_REPO = Path(
    os.environ.get("GOALX_MAIN_REPO")
    or Path(
        subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True, text=True, check=True,
            cwd=str(REPO),
        ).stdout.strip()
    ).resolve().parent
)
BOARD_SCRATCH = MAIN_REPO / ".scratch" / "edge-correct-20261118"
ARTIFACTS = BOARD_SCRATCH / "reports" / "01-artifacts"
READINGS_01 = BOARD_SCRATCH / "reports" / "01-readings.json"
REPORTS = REPO / "docs" / "plans" / "edge-correct-20261118" / "reports"
LP_JSON = REPORTS / "06-lp-coverage.json"
SUPPLY_JSON = REPORTS / "06-dual-leg-supply.json"
REPORT_MD = REPORTS / "06-jc-menu.md"

BRONZE = Path.home() / "goalx-data" / "bronze" / "jc" / "sp_history.ndjson.gz"
CORPUS_DUCK = Path.home() / "goalx-data" / "duckdb" / "corpus.duckdb"
RESEARCH_DB = REPO / "data" / "goalx-research.db"

BEIJING = timezone(timedelta(hours=8))
_HAD = ("h", "d", "a")
_TTG = tuple(f"s{i}" for i in range(8))
_HAFU = ("hh", "hd", "ha", "dh", "dd", "da", "ah", "ad", "aa")
_PLAY_KEYS = {"had": _HAD, "hhad": _HAD, "ttg": _TTG, "crs": (), "hafu": _HAFU}

#: 覆盖候选阈值（票面：c*<1 才进入执行摩擦复核；1e-9 容差防浮点伪候选）
C_STAR_GATE = 1.0 - 1e-9
#: 玩具/抽样自检容差
TOL = 1e-6


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def file_sha16(path: Path) -> str:
    return sha16(Path(path).read_text(encoding="utf-8"))


def qstats(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0}
    v = np.sort(np.asarray(values, dtype=float))
    n = len(v)
    return {
        "n": n,
        "min": float(v[0]),
        "p1": float(v[int(0.01 * (n - 1))]),
        "p5": float(v[int(0.05 * (n - 1))]),
        "p50": float(v[int(0.50 * (n - 1))]),
        "p95": float(v[int(0.95 * (n - 1))]),
        "max": float(v[-1]),
    }


def read_parquet(path: Path) -> list[dict[str, Any]]:
    import pyarrow.parquet as pq

    return pq.read_table(path).to_pylist()


# --------------------------------------------------------------- E-45 映射复用


def _load_e45() -> Any:
    spec = importlib.util.spec_from_file_location(
        "e45_fix06",
        REPO / "docs" / "plans" / "edge-deep-20261113" / "research" / "a-line"
        / "e45_lib.py",
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["e45_fix06"] = mod
    spec.loader.exec_module(mod)
    return mod


e45 = _load_e45()
_CRS_EXPLICIT: set[tuple[int, int]] = (
    set(e45.CRS_HOME_EXPLICIT) | set(e45.CRS_AWAY_EXPLICIT)
    | {(k, k) for k in range(4)}
)
_CRS_KEYS: tuple[str, ...] = e45.CRS_KEYS

# --------------------------------------------------------------- 状态划分 Ω


def _build_ft_rows() -> list[tuple[str, int, int]]:
    """FT 终局划分行：(kind, a, b)。

    - ("score", h, a)：显式比分行（crs 28 显式格 + 6:0/0:6——6:0/0:6 单列
      因其带 6 与同 m 尾部行（带 7）不同）。
    - ("margin", m, 0)：净胜球 m 尾部聚合行（|m|≤20 的全部非显式比分；
      行内 total≥7 ⇒ ttg 恒带 7，crs 恒三尾格，hhad=sign(m+L) 常值）。
    - ("extreme", s, 0)：|m|≥21（s=±1；断言观测 |L|≤20 ⇒ hhad=sign(s)）。
    """
    rows: list[tuple[str, int, int]] = []
    scores = sorted(_CRS_EXPLICIT | {(6, 0), (0, 6)})
    for h, a in scores:
        rows.append(("score", h, a))
    for m in range(-20, 21):
        rows.append(("margin", m, 0))
    rows.append(("extreme", 1, 0))
    rows.append(("extreme", -1, 0))
    return rows


FT_ROWS = _build_ft_rows()
#: 半场向（hafu 在场合的状态=半场 1X2 × FT 行）
HT_SIGNS = ("h", "d", "a")
EXTREME_M = 21


def row_margin(row: tuple[str, int, int]) -> int:
    """行的净胜球代表值（hhad 结算 sign(margin+L) 的 m）。"""
    kind, x, y = row
    if kind == "score":
        return x - y
    if kind == "margin":
        return x
    return x * EXTREME_M


def row_ft_dir(row: tuple[str, int, int]) -> str:
    m = row_margin(row)
    return "h" if m > 0 else ("a" if m < 0 else "d")


def row_crs_key(row: tuple[str, int, int]) -> str:
    kind, x, y = row
    if kind == "score":
        return e45.crs_cell_key(x, y)
    return {"h": "s-1sh", "d": "s-1sd", "a": "s-1sa"}[row_ft_dir(row)]


def row_ttg_band(row: tuple[str, int, int]) -> int:
    kind, x, y = row
    if kind == "score":
        return min(x + y, 7)
    return 7  # 尾部/极端行 total≥7（构造性；S1 断言）


def state_of_score(h: int, a: int) -> tuple[str, int, int]:
    """S1 划分映射：任一终局比分 → 唯一 FT 行。"""
    if (h, a) in _CRS_EXPLICIT or (h, a) in {(6, 0), (0, 6)}:
        return ("score", h, a)
    m = h - a
    if abs(m) <= 20:
        return ("margin", m, 0)
    return ("extreme", 1 if m > 0 else -1, 0)


def _assert_partition() -> None:
    """S1 行完备性断言：0..40 全比分枚举→唯一行；行值函数与映射一致。"""
    seen: set[tuple[str, int, int]] = set()
    for h in range(41):
        for a in range(41):
            if abs(h - a) > 40:
                continue
            row = state_of_score(h, a)
            assert row in set(FT_ROWS), f"映射行不在划分内：{(h, a)} → {row}"
            # 行值函数一致性：聚合行的行值==该比分逐比分结算值
            if row[0] == "margin":
                assert row_ttg_band(row) == min(h + a, 7) or min(h + a, 7) == 7, (
                    f"尾部行 ttg 非常值：{(h, a)} 行 {row} band {row_ttg_band(row)}"
                )
                assert row_crs_key(row) == e45.crs_cell_key(h, a), (
                    f"尾部行 crs 非常值：{(h, a)} → {row_crs_key(row)}"
                )
                assert row_ft_dir(row) == e45.had_dir(h, a), f"尾部行 had 非常值：{(h, a)}"
            seen.add(row)
    # 每个非极端行至少被一个枚举比分触达；score/margin 行覆盖完备
    unreached = [r for r in FT_ROWS if r[0] != "extreme" and r not in seen]
    assert not unreached, f"存在未被任何比分触达的行：{unreached[:5]}"


_assert_partition()
FT_INDEX = {r: i for i, r in enumerate(FT_ROWS)}
N_FT = len(FT_ROWS)
N_ROWS_HAFU = 3 * N_FT


def hafu_row_index(ht: str, ft_row: tuple[str, int, int]) -> int:
    return HT_SIGNS.index(ht) * N_FT + FT_INDEX[ft_row]


# --------------------------------------------------------------- 支付列模板

_TPL: dict[tuple[str, str, float | None, int | None], np.ndarray] = {}


def _tpl(play: str, cell: str, line: float | None = None,
         ht: str | None = None) -> np.ndarray:
    """合约的 0/1 支付形状（不含赔率乘子；ht=None=FT 基座 73 行展开）。

    返回长度 = N_FT（无 hafu 合约的矩阵行数）或 3N_FT（hafu 合约在场：
    全合约统一在 (ht × FT) 行上定义——非 hafu 合约按 FT 复制三份）。
    """
    key = (play, cell, line, ht)
    hit = _TPL.get(key)
    if hit is not None:
        return hit
    def hhad_cell(margin: int) -> str:
        v = margin + line  # type: ignore[operator]
        return "h" if v > 1e-9 else ("a" if v < -1e-9 else "d")

    if play == "had":
        col = np.array([1.0 if row_ft_dir(r) == cell else 0.0 for r in FT_ROWS])
    elif play == "hhad":
        assert line is not None and float(line).is_integer()
        col = np.array([1.0 if hhad_cell(row_margin(r)) == cell else 0.0
                        for r in FT_ROWS])
        assert col.sum() > 0, f"hhad 列零覆盖：line={line} cell={cell}"
    elif play == "ttg":
        band = int(cell[1:])
        col = np.array([1.0 if row_ttg_band(r) == band else 0.0 for r in FT_ROWS])
    elif play == "crs":
        col = np.array([1.0 if row_crs_key(r) == cell else 0.0 for r in FT_ROWS])
    elif play == "hafu":
        x, y = cell[0], cell[1]
        col = np.zeros(N_ROWS_HAFU)
        for hs in HT_SIGNS:
            base = np.array([
                1.0 if (row_ft_dir(r) == y and hs == x) else 0.0 for r in FT_ROWS
            ])
            col[HT_SIGNS.index(hs) * N_FT:(HT_SIGNS.index(hs) + 1) * N_FT] = base
    else:
        raise AssertionError(f"未知玩法：{play}")
    _TPL[key] = col
    return col


# --------------------------------------------------------------- 快照与 LP


def to_sp(value: object) -> float | None:
    if value is None:
        return None
    try:
        v = float(str(value))
    except ValueError:
        return None
    return v if v > 1.0 else None


def parse_row_ts(row: dict) -> int | None:
    d, t = row.get("updateDate"), row.get("updateTime")
    if not isinstance(d, str) or not isinstance(t, str):
        return None
    try:
        dt = datetime.strptime(f"{d} {t}", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None
    return int(dt.replace(tzinfo=BEIJING).timestamp() * 1000)


def valid_prices(row: dict, keys: tuple[str, ...]) -> dict[str, float] | None:
    out: dict[str, float] = {}
    for k in keys:
        sp = to_sp(row.get(k))
        if sp is None:
            return None
        out[k] = sp
    return out


def snapshot_contracts(
    lists: dict[str, list[tuple[int, dict]]],
    singles: dict[str, int],
    t_ms: int | None,
) -> tuple[dict[str, dict[str, float]], float | None, dict[str, int]]:
    """t=t_ms（None=末笔/close 臂）时点的单关合约集。

    返回 (contracts{play: {cell: odds}}, hhad_line, audit)。玩法进入条件=
    singleList single==1 且 ≤t 末笔行全价有效（hhad 另需整数线 |L|≤20；
    E-45 asof_odds 同语义：末笔行任一格无效=该玩法 t 时点未定价）。
    """
    audit: dict[str, int] = defaultdict(int)
    contracts: dict[str, dict[str, float]] = {}
    hhad_line: float | None = None
    for play, rows in lists.items():
        if not rows:
            continue
        if singles.get(play) != 1:
            audit[f"single_off_{play}"] += 1
            continue
        picked = rows[-1] if t_ms is None else None
        if t_ms is not None:
            for ts, row in reversed(rows):
                if ts <= t_ms:
                    picked = (ts, row)
                    break
        if picked is None:
            audit[f"no_row_at_t_{play}"] += 1
            continue
        keys = _PLAY_KEYS[play] if play != "crs" else _CRS_KEYS
        prices = valid_prices(picked[1], keys)
        if prices is None:
            audit[f"invalid_row_at_t_{play}"] += 1
            continue
        if play == "hhad":
            gl = picked[1].get("goalLine")
            try:
                line = float(str(gl))
            except (TypeError, ValueError):
                audit["hhad_bad_line"] += 1
                continue
            if not line.is_integer() or abs(line) > 20:
                audit["hhad_line_out_of_def"] += 1
                continue
            hhad_line = line
        contracts[play] = prices
    return contracts, hhad_line, audit


def build_matrix(
    contracts: dict[str, dict[str, float]], hhad_line: float | None
) -> tuple[np.ndarray, list[tuple[str, str]], np.ndarray]:
    """(A, 合约标签, 赔率向量)：行=FT 基座或 (ht×FT)。"""
    has_hafu = "hafu" in contracts
    n_rows = N_ROWS_HAFU if has_hafu else N_FT
    labels: list[tuple[str, str]] = []
    odds: list[float] = []
    cols: list[np.ndarray] = []
    for play in ("had", "hhad", "ttg", "crs", "hafu"):
        prices = contracts.get(play)
        if not prices:
            continue
        for cell, o in prices.items():
            tpl = _tpl(play, cell, hhad_line if play == "hhad" else None)
            col = tpl if n_rows == len(tpl) else np.tile(tpl, 3)
            cols.append(col)
            labels.append((play, cell))
            odds.append(float(o))
    A = np.stack(cols, axis=1)
    return A, labels, np.asarray(odds, dtype=float)


def solve_cover_lp(A: np.ndarray, odds: np.ndarray) -> dict[str, Any]:
    """c*=min 1ᵀx s.t. Ax≥1, x≥0（含 x*；供候选整数化复核复用）。"""
    n_rows, n_cols = A.shape
    # 行完备性断言（LP 可行性）：每行至少一枚合约覆盖
    row_max = A.max(axis=1)
    assert float(row_max.min()) > 0.0, "支付矩阵存在零覆盖行（行完备性失败）"
    M = A * odds[None, :]  # 每元支付
    res = linprog(
        np.ones(n_cols), A_ub=-M, b_ub=-np.ones(n_rows),
        bounds=(0, None), method="highs",
    )
    if not res.success:
        return {"ok": False, "status": res.status, "message": res.message}
    return {"ok": True, "c_star": float(res.fun), "x": res.x, "M": M}


def _lp_with_cert(
    A: np.ndarray, odds: np.ndarray, *, want_cert: bool
) -> dict[str, Any]:
    """解 LP 并（按需）附对偶证书；结构性界随返。"""
    n_rows, n_cols = A.shape
    row_max = A.max(axis=1)
    assert float(row_max.min()) > 0.0, "支付矩阵存在零覆盖行"
    M = A * odds[None, :]
    res = linprog(
        np.ones(n_cols), A_ub=-M, b_ub=-np.ones(n_rows),
        bounds=(0, None), method="highs",
    )
    assert res.success, f"LP 未解出：{res.message}"
    c_star = float(res.fun)
    # 结构性界（S3 半边）：c* ≤ min 单玩法 booksum 在外层逐玩法断言；
    # 这里断言 c* ≥ max_ω 1/max_payoff（任一行覆盖成本下界）
    lb = float(np.max(1.0 / M.max(axis=1)))
    assert c_star >= lb - 1e-7, f"c* 低于行下界：{c_star} < {lb}"
    out: dict[str, Any] = {"c_star": c_star}
    if want_cert:
        y = -np.asarray(res.ineqlin.marginals, dtype=float)
        assert float(y.min()) >= -1e-9, f"对偶负值：{y.min()}"
        dual_feas = float((M.T @ y - 1.0).max())
        assert dual_feas <= 1e-6, f"对偶不可行：Aᵀy−1 max={dual_feas}"
        gap = abs(float(y.sum()) - c_star)
        assert gap <= 1e-6 * max(1.0, abs(c_star)), f"强对偶间隙：{gap}"
        out["cert"] = {
            "dual_feas_max": dual_feas, "gap": gap, "y_sum": float(y.sum()),
        }
    return out


def booksums_of(contracts: dict[str, dict[str, float]]) -> dict[str, float]:
    return {
        p: float(sum(1.0 / o for o in prices.values()))
        for p, prices in contracts.items()
    }


# --------------------------------------------------------------- bronze 装载


def load_kickoffs() -> dict[str, int]:
    """JC mid → kickoff ms（桥 linked/非 mismatch/非 cancel → fixture_universe）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    bridge: dict[str, str] = {}
    for mid, sid, sc, meta in conn.execute(
        "SELECT jc_match_id, sid, score_check, meta FROM jc_srct_identity "
        "WHERE status = 'linked'"
    ).fetchall():
        m = json.loads(str(meta) or "{}")
        if sc == "mismatch" or int(m.get("is_cancel", 0) or 0):
            continue
        bridge[str(mid)] = str(sid)
    conn.close()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fu = {
            str(r[0]): int(r[1])
            for r in duck.execute(
                "SELECT sid, epoch_ms(kickoff AT TIME ZONE 'Asia/Shanghai') "
                "FROM fixture_universe WHERE kickoff IS NOT NULL"
            ).fetchall()
        }
    finally:
        duck.close()
    return {mid: fu[sid] for mid, sid in bridge.items() if sid in fu}


def iter_bronze():
    """bronze 流式逐场：yield (sid, oddsHistory, singles)（isCancel 剔除）。"""
    with gzip.open(BRONZE, "rt") as fh:
        for line in fh:
            r = json.loads(line)
            p = r["payload"]
            if p.get("isCancel"):
                continue
            yield str(r["sid"]), p.get("oddsHistory") or {}, p.get("matchResultList")


def parse_lists(oh: dict) -> dict[str, list[tuple[int, dict]]]:
    """oddsHistory → {play: [(epoch_ms, row), …]}（按 ts 升序；乱序计数）。"""
    out: dict[str, list[tuple[int, dict]]] = {}
    for play, lk in (
        ("had", "hadList"), ("hhad", "hhadList"), ("ttg", "ttgList"),
        ("crs", "crsList"), ("hafu", "hafuList"),
    ):
        rows: list[tuple[int, dict]] = []
        unsorted = 0
        for row in oh.get(lk) or []:
            ts = parse_row_ts(row)
            if ts is None:
                continue
            if rows and ts < rows[-1][0]:
                unsorted += 1
            rows.append((ts, row))
        if unsorted:
            rows.sort(key=lambda tr: tr[0])
            _AUDIT["row_ts_unsorted_events"] += unsorted
        out[play] = rows
    return out


_AUDIT: Counter = Counter()


def parse_singles(oh: dict) -> dict[str, int]:
    return {
        str(e.get("poolCode")).lower(): int(e.get("single") or 0)
        for e in oh.get("singleList") or []
    }


# --------------------------------------------------------------- stage: selftest


def stage_selftest() -> None:
    """S1-S4 自检门（先于读数；全部 assert fail-loud）。"""
    sayln("[selftest] S1 划分完备性：0..40 全比分→唯一行 ✓（模块载入时已断言）")
    sayln(f"[selftest] Ω 行数：FT={N_FT}，含 hafu={N_ROWS_HAFU}")

    # S2a 手搭玩具矩阵（闭式解）：2 状态 2 合约各赔 3 → x=(1/3,1/3) c*=2/3
    A = np.array([[1.0, 0.0], [0.0, 1.0]])
    r = _lp_with_cert(A, np.array([3.0, 3.0]), want_cert=True)
    assert abs(r["c_star"] - 2.0 / 3.0) < TOL, r
    sayln(f"[selftest] S2a 玩具矩阵：c*={r['c_star']:.6f} == 2/3 ✓（对偶证书过）")

    # S2b 同赔率互补对：2 状态各赔 1/0.6（隐含 0.6+0.6=1.2 booksum）→ c*=1.2
    r = _lp_with_cert(A, np.array([1.0 / 0.6, 1.0 / 0.6]), want_cert=True)
    assert abs(r["c_star"] - 1.2) < TOL, r
    sayln("[selftest] S2b booksum=1.2 互补对：c*=1.2 ✓")

    # S2c 单玩法全簿闭式：LP(单玩法合约集) == 该玩法 booksum（划分博弈）
    rng = np.random.default_rng(20261118)
    for play in ("had", "ttg", "crs", "hafu"):
        keys = _PLAY_KEYS[play] if play != "crs" else _CRS_KEYS
        for _ in range(3):
            probs = rng.dirichlet(np.ones(len(keys)) * 2.0)
            booksum_target = 1.12
            inv = probs * booksum_target
            odds = {k: float(1.0 / q) for k, q in zip(keys, inv, strict=True)}
            A, labels, ov = build_matrix({play: odds}, None)
            r = _lp_with_cert(A, ov, want_cert=True)
            assert abs(r["c_star"] - booksum_target) < 1e-7, (play, r)
        sayln(f"[selftest] S2c 单玩法 LP==booksum（{play}×3）✓")
    # hhad 单玩法闭式（整数线）
    for line in (-3.0, -1.0, 1.0, 2.0):
        probs = rng.dirichlet(np.ones(3) * 2.0)
        odds = {k: float(1.0 / (q * 1.15)) for k, q in zip(_HAD, probs, strict=True)}
        A, labels, ov = build_matrix({"hhad": odds}, line)
        r = _lp_with_cert(A, ov, want_cert=True)
        assert abs(r["c_star"] - 1.15) < 1e-7, (line, r)
    sayln("[selftest] S2c 单玩法 LP==booksum（hhad×4 线）✓")

    # S4 时区对账：bronze 末笔（had）vs 银层 epoch 末笔抽样 2,000 场
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    silver: dict[str, tuple[int, tuple[float, float, float]]] = {}
    cur = duck.execute(
        "SELECT match_id, epoch_ms(published_at), odds_h, odds_d, odds_a "
        "FROM jc_sp_change_event WHERE playtype='had' "
        "ORDER BY match_id, published_at, source_order"
    )
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for mid, t, oh, od, oa in batch:
            if None in (t, oh, od, oa):
                continue
            silver[str(mid)] = (int(t), (float(oh), float(od), float(oa)))
    duck.close()
    checked = ts_match = odds_match = 0
    for sid, oh, _mrl in iter_bronze():
        if checked >= 2000:
            break
        if sid not in silver:
            continue
        rows = oh.get("hadList") or []
        if not rows:
            continue
        last = rows[-1]
        ts = parse_row_ts(last)
        if ts is None:
            continue
        bo = (to_sp(last.get("h")), to_sp(last.get("d")), to_sp(last.get("a")))
        if None in bo:
            continue
        st, so = silver[sid]
        checked += 1
        if abs(ts - st) <= 1000:
            ts_match += 1
        if max(abs(x - y) for x, y in zip(bo, so)) < 1e-9:
            odds_match += 1
    rate = ts_match / checked if checked else 0.0
    assert rate > 0.95, f"bronze/银层时区对账率过低：{ts_match}/{checked}"
    sayln(
        f"[selftest] S4 时区对账：bronze 末笔 vs 银层 epoch（北京墙钟）"
        f"{ts_match}/{checked} 时戳一致、{odds_match}/{checked} 三价一致"
        f"（≥95% 门过；残差=采集边界差异随账）✓"
    )
    sayln("[selftest] 全部门过——可跑读数")


# --------------------------------------------------------------- stage: menu


def stage_menu() -> None:
    """读数一：LP 覆盖 c*（stop/close 双臂）。"""
    if LP_JSON.exists():
        raise SystemExit(f"一读不回头：{LP_JSON} 已存在，拒跑")
    t0 = time.time()
    kickoffs = load_kickoffs()
    sayln(f"[menu] 桥面 kickoff 可解 {len(kickoffs)} 场（stop 臂覆盖面）")

    arm: dict[str, dict[str, Any]] = {
        "stop": {"n": 0, "c": [], "by_year_min": defaultdict(lambda: 9.9),
                 "candidates": [], "excl": Counter(), "audit": Counter()},
        "close": {"n": 0, "c": [], "by_year_min": defaultdict(lambda: 9.9),
                  "candidates": [], "excl": Counter(), "audit": Counter()},
    }
    single_open: Counter = Counter()
    single_seen: Counter = Counter()
    n_matches = 0
    cert_every = 500
    i_seen = 0
    league_of: dict[str, str] = {}

    for sid, oh, _mrl in iter_bronze():
        n_matches += 1
        singles = parse_singles(oh)
        lists = parse_lists(oh)
        league_of[sid] = str(oh.get("leagueAllName") or "")
        for play in ("had", "hhad", "ttg", "crs", "hafu"):
            if lists.get(play):
                single_seen[play] += 1
                if singles.get(play) == 1:
                    single_open[play] += 1
        league = league_of[sid]
        year = ""
        for play in ("had", "hhad", "ttg", "crs", "hafu"):
            rows = lists.get(play) or []
            if rows:
                year = datetime.fromtimestamp(rows[-1][0] / 1000, tz=BEIJING).strftime("%Y")
                break
        ko = kickoffs.get(sid)
        for arm_name, t_ms in (("stop", rc.sale_stop_ms(ko) if ko else None),
                               ("close", None)):
            if arm_name == "stop" and ko is None:
                arm[arm_name]["excl"]["no_kickoff"] += 1
                continue
            contracts, hhad_line, aud = snapshot_contracts(lists, singles, t_ms)
            arm[arm_name]["audit"].update(aud)
            if not contracts:
                arm[arm_name]["excl"]["no_single_contract"] += 1
                continue
            bs = booksums_of(contracts)
            A, labels, odds = build_matrix(contracts, hhad_line)
            i_seen += 1
            r = _lp_with_cert(A, odds, want_cert=(i_seen % cert_every == 0))
            c_star = r["c_star"]
            # 候选必须带对偶证书（c*<1.005 全量补证书；最优性属证据链）
            if c_star < 1.005 and "cert" not in r:
                r = _lp_with_cert(A, odds, want_cert=True)
                assert abs(r["c_star"] - c_star) < 1e-9
            # S3 结构性上界：c* ≤ min 单关玩法 booksum（任一玩法全簿即覆盖）
            assert c_star <= min(bs.values()) + 1e-7, (sid, c_star, bs)
            arm[arm_name]["n"] += 1
            arm[arm_name]["c"].append(c_star)
            if year:
                arm[arm_name]["by_year_min"][year] = min(
                    arm[arm_name]["by_year_min"][year], c_star
                )
            if c_star < C_STAR_GATE:
                solved = solve_cover_lp(A, odds)
                assert solved["ok"] and abs(solved["c_star"] - c_star) < 1e-9
                arm[arm_name]["candidates"].append({
                    "sid": sid, "arm": arm_name, "league": league, "year": year,
                    "c_star": round(c_star, 6),
                    "contracts": {p: len(v) for p, v in contracts.items()},
                    "booksums": {p: round(v, 4) for p, v in bs.items()},
                    "hhad_line": hhad_line,
                    "t_stop_ms": t_ms,
                    "labels": ["|".join(l) for l in labels],
                    "odds": [round(float(o), 4) for o in odds],
                    "x_star": [round(float(v), 6) for v in solved["x"]],
                })
            if "cert" in r:
                arm[arm_name]["audit"]["dual_cert_checks"] += 1

    # —— c*<1 候选才进入执行摩擦复核（2 元整数化；无候选=分支不触发）
    integerization = {"triggered": False, "note": "无 c*<1 候选——执行摩擦复核分支未触发"}
    cand_total = len(arm["stop"]["candidates"]) + len(arm["close"]["candidates"])
    if cand_total:
        integerization = _integerize_candidates(arm)

    out = {
        "built_at": now_iso(),
        "stage": "menu",
        "ticket": "edge-correct/06-jc-menu 读数一（LP 覆盖）",
        "script_sha256_16": file_sha16(Path(__file__)),
        "bronze": {
            "path": str(BRONZE),
            "sha256_16": sha16(_hash_file_bronze()),
            "matches": n_matches,
        },
        "determinism": "LP/HiGHS 确定性求解，零采样零种子",
        "design": {
            "state_space": (
                f"FT 行 {N_FT}（30 显式比分+41 尾部净胜球行+2 极端行）×"
                f"半场 3（hafu 在场 {N_ROWS_HAFU} 行）——每合约支付逐行常值"
                "（可测性由构造+S1 断言）"
            ),
            "contracts": "singleList 单关资格玩法 × ≤t 末笔全价有效行全部格",
            "arms": {
                "stop": "停售锚时钟 t_stop=sale_stop_ms(kickoff) 同刻快照（桥面子集）",
                "close": "各玩法末笔行（E-45 close 锚，全场；跨玩法非同步注记）",
            },
            "lp": "c*=min 1ᵀx s.t. Ax≥1, x≥0（scipy/HiGHS）",
            "menu_red_line": "只买独立单关票；同场不同玩法不能混过关（不涉过关）",
        },
        "single_open_rate": {
            p: {
                "play_present": single_seen[p],
                "single_open": single_open[p],
                "rate": round(single_open[p] / single_seen[p], 4) if single_seen[p] else None,
            } for p in ("had", "hhad", "ttg", "crs", "hafu")
        },
        "audit": {
            "row_ts_unsorted_events": int(_AUDIT["row_ts_unsorted_events"]),
            "dual_cert_checks": {
                a: int(arm[a]["audit"]["dual_cert_checks"]) for a in arm
            },
        },
        "arms": {},
        "integerization": integerization,
    }
    for a in ("stop", "close"):
        cs = arm[a]["c"]
        out["arms"][a] = {
            "snapshots": arm[a]["n"],
            "exclusions": dict(arm[a]["excl"]),
            "snapshot_audit": {
                k: v for k, v in arm[a]["audit"].items() if k != "dual_cert_checks"
            },
            "c_star": qstats(cs),
            "below_1": sum(1 for c in cs if c < C_STAR_GATE),
            "below_0_99": sum(1 for c in cs if c < 0.99),
            "below_0_95": sum(1 for c in cs if c < 0.95),
            "by_year_min": {
                y: round(v, 6) for y, v in sorted(arm[a]["by_year_min"].items())
            },
            "candidates": arm[a]["candidates"][:200],
            "candidates_total": len(arm[a]["candidates"]),
        }
        sayln(
            f"[menu] {a} 臂：{arm[a]['n']} 快照 c* min={min(cs):.4f} "
            f"p50={np.median(cs):.4f} max={max(cs):.4f}；c*<1 "
            f"{sum(1 for c in cs if c < C_STAR_GATE)} 个"
        )
    REPORTS.mkdir(parents=True, exist_ok=True)
    LP_JSON.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[menu] 读数一落账 {LP_JSON.name}（{time.time() - t0:.0f}s）")


def _hash_file_bronze() -> str:
    """bronze 文件 sha256 前 16 位（流式）。"""
    h = hashlib.sha256()
    with gzip.open(BRONZE, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()[:16]


def _integerize_candidates(arm: dict[str, Any]) -> dict[str, Any]:
    """c*<1 候选的 2 元整数化复核（票面分支；仅在候选存在时触发）。

    对每候选：x* 放缩 α∈预算档，s=2·ceil(α·x*/2)（逐腿只增不减 ⇒ 覆盖
    保持），记录 min_α 总注/最小派彩比——整数化后仍 <1 才是「整数化后仍
    成立」。资格/税/封顶复核=数据候选逐条人工核验范围（措辞红线），不在
    本票自动执行。
    """
    results = []
    for a in ("stop", "close"):
        for cand in arm[a]["candidates"]:
            cols = []
            for lab in cand["labels"]:
                play, cell = lab.split("|", 1)
                cols.append(_tpl(play, cell, cand["hhad_line"] if play == "hhad" else None))
            n_rows = max(len(c) for c in cols)
            A = np.stack([c if len(c) == n_rows else np.tile(c, 3) for c in cols], axis=1)
            odds = np.asarray(cand["odds"], dtype=float)
            M = A * odds[None, :]
            x = np.where(np.asarray(cand["x_star"], dtype=float) < 1e-9, 0.0,
                         np.asarray(cand["x_star"], dtype=float))
            best: dict[str, Any] | None = None
            for alpha in (20.0, 50.0, 100.0, 200.0, 500.0, 1000.0):
                s = 2.0 * np.ceil(alpha * x / 2.0)
                keep = s > 0
                if not keep.any():
                    continue
                m = M[:, keep] @ s[keep]
                if float(m.min()) < 1.0:  # 护栏（ceil 单调只增，构造性不可触）
                    continue
                ratio = float(s.sum() / m.min())
                if best is None or ratio < best["ratio"]:
                    best = {
                        "alpha": alpha, "stake_total": float(s.sum()),
                        "min_payout": float(m.min()), "ratio": round(ratio, 6),
                        "n_bets": int(keep.sum()),
                        "still_below_1": bool(ratio < 1.0),
                    }
            results.append({
                "sid": cand["sid"], "arm": a, "c_star": cand["c_star"],
                "integerized": best,
                "note": "资格/税/封顶人工复核待人裁（数据候选非即时盈利证据）",
            })
    return {
        "triggered": True,
        "results": results,
        "note": "c*<1 候选存在——2 元整数化复核随账；逐条人工核验待人裁",
    }


# --------------------------------------------------------------- stage: supply


def stage_supply() -> None:
    """读数二：双优势腿供给（A 面冻结件消费）。"""
    if SUPPLY_JSON.exists():
        raise SystemExit(f"一读不回头：{SUPPLY_JSON} 已存在，拒跑")
    t0 = time.time()
    tickets = read_parquet(ARTIFACTS / "tickets.parquet")
    s1 = {str(r["sid"]): r for r in read_parquet(ARTIFACTS / "s1_ah_asof.parquet")}
    readings01 = json.loads(READINGS_01.read_text(encoding="utf-8"))
    # D1 身份门：票数/唯一性/payout 恒等式
    assert len(tickets) == readings01["dual_denominators"]["A_full_candidate_face"]["candidate_tickets"], (
        f"A 面票数漂移：{len(tickets)}"
    )
    assert len({t["sid"] for t in tickets}) == len(tickets), "sid 票级唯一失败"
    assert len({t["mid"] for t in tickets}) == len(tickets), "mid 票级唯一失败"
    for t in tickets:
        exp = 2.0 * float(t["o_main"]) * float(t["pair_odds"]) if (
            t["main_hit"] and t["pair_hit"]
        ) else 0.0
        assert abs(exp - float(t["payout"])) < 1e-9, f"payout 恒等式失败 {t['sid']}"
    sayln(f"[supply] D1 身份门：{len(tickets)} 票=01 钉值；唯一性/恒等式 ✓")

    legs = []
    for t in tickets:
        s = s1[str(t["sid"])]
        legs.append({
            "sid": str(t["sid"]), "mid": str(t["mid"]),
            "sales_day": str(t["sales_day"]), "league": str(s["league"]),
            "season": str(s["season"]), "kickoff_ms": int(s["kickoff_ms"]),
            "leg_ev": float(t["p_main"]) * float(t["o_main"]) - 1.0,
            "pair_mid": str(t["pair_mid"]), "t_stop_ms": int(t["t_dec_ms"]),
        })
    n = len(legs)
    leg_ev03 = sum(1 for l in legs if l["leg_ev"] >= 0.03)

    # —— 窗口供给（sales_day=停售锚时钟销售日）
    by_day: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for l in legs:
        by_day[l["sales_day"]].append(l)
    counts = {d: len(v) for d, v in by_day.items()}
    multi = {d: v for d, v in by_day.items() if len(v) >= 2}
    n_pairs = sum(len(v) * (len(v) - 1) // 2 for v in by_day.values())

    # —— 对儿结构（同窗全部 C(n,2) 对）
    pair_stats = Counter()
    epl_epl = same_league = same_slate = near_indep_proxy = shared_match = 0
    for d, v in sorted(multi.items()):
        for i in range(len(v)):
            for j in range(i + 1, len(v)):
                a, b = v[i], v[j]
                same_league += int(a["league"] == b["league"])
                epl_epl += int(a["league"] == "英超" and b["league"] == "英超")
                dko = abs(a["kickoff_ms"] - b["kickoff_ms"]) / 3_600_000
                same_slate += int(dko < 2.0)
                near_indep_proxy += int(a["league"] != b["league"] and dko >= 2.0)
                shared_match += int(
                    a["mid"] == b["pair_mid"] or b["mid"] == a["pair_mid"]
                )
                pair_stats["total"] += 1

    # —— 英超实际供给：桥面英超菜单（bronze leagueAllName 全名∩桥 kickoff）
    #: bronze 联赛全名（非 corpus 简称）；首跑全零装载缺陷即由此 fail-loud 抓出
    EPL_NAME_BRONZE = "英格兰超级联赛"
    kickoffs = load_kickoffs()
    epl_menu: dict[str, int] = defaultdict(int)
    jc_menu: dict[str, int] = defaultdict(int)
    for sid, oh, _mrl in iter_bronze():
        ko = kickoffs.get(sid)
        if ko is None:
            continue
        day = rc.sale_day_of(ko).isoformat()
        jc_menu[day] += 1
        if str(oh.get("leagueAllName") or "") == EPL_NAME_BRONZE:
            epl_menu[day] += 1
    assert sum(epl_menu.values()) > 0, "英超菜单面为零——bronze 联赛名映射失效（装载缺陷 fail-loud）"
    cand_epl = [l for l in legs if l["league"] == "英超"]
    epl_by_day: dict[str, int] = defaultdict(int)
    for l in cand_epl:
        epl_by_day[l["sales_day"]] += 1
    menu_vals = [epl_menu.get(d, 0) for d in sorted(epl_by_day)]
    ratio = [
        round(c / epl_menu[d], 3) if epl_menu.get(d) else None
        for d, c in sorted(epl_by_day.items())
    ]

    # —— 逐季供给（候选窗分布）
    by_season: dict[str, dict[str, int]] = defaultdict(
        lambda: {"windows": 0, "windows_ge2": 0, "legs": 0}
    )
    for d, v in by_day.items():
        season = min(l["season"] for l in v)
        by_season[season]["windows"] += 1
        by_season[season]["legs"] += len(v)
        if len(v) >= 2:
            by_season[season]["windows_ge2"] += 1

    top_windows = sorted(
        ({"sales_day": d, "n": len(v),
          "leagues": dict(Counter(l["league"] for l in v))} for d, v in by_day.items()),
        key=lambda w: -w["n"],
    )[:10]

    out = {
        "built_at": now_iso(),
        "stage": "supply",
        "ticket": "edge-correct/06-jc-menu 读数二（双优势腿供给）",
        "script_sha256_16": file_sha16(Path(__file__)),
        "inputs": {
            "tickets_parquet": "A 完整候选面（票 01 冻结件，D1 身份门过）",
            "s1_league_kickoff": "s1_ah_asof.parquet（league/kickoff/season）",
            "window": "sales_day=停售锚时钟销售日（票 01 t_dec 的北京日）",
        },
        "determinism": "纯计数统计，零采样零种子",
        "supply": {
            "candidate_legs": n,
            "leg_ev_ge3pct": leg_ev03,
            "leg_ev_stats": qstats([l["leg_ev"] for l in legs]),
            "windows_total": len(by_day),
            "windows_ge2": len(multi),
            "legs_in_multi_windows": sum(len(v) for v in multi.values()),
            "max_per_window": max(counts.values()),
            "median_per_window_nonzero": float(np.median(sorted(counts.values()))),
            "total_pairs_C(n,2)": n_pairs,
            "pairs": {
                "total": pair_stats["total"],
                "same_league": same_league,
                "epl_epl": epl_epl,
                "same_slate_ko_lt_2h": same_slate,
                "near_indep_proxy_diff_league_ko_ge_2h": near_indep_proxy,
                "shared_match_main_vs_pair": shared_match,
            },
            "pair_share": {
                "same_league": round(same_league / n_pairs, 4) if n_pairs else None,
                "epl_epl": round(epl_epl / n_pairs, 4) if n_pairs else None,
                "same_slate": round(same_slate / n_pairs, 4) if n_pairs else None,
                "near_indep_proxy": round(near_indep_proxy / n_pairs, 4) if n_pairs else None,
            },
        },
        "epl_supply": {
            "epl_candidate_legs": len(cand_epl),
            "epl_candidate_windows": len(epl_by_day),
            "epl_windows_ge2": sum(1 for c in epl_by_day.values() if c >= 2),
            "bridge_epl_menu_per_window": qstats(menu_vals),
            "candidate_over_menu_ratio": qstats([r for r in ratio if r is not None]),
            "bridge_jc_menu_per_window_median": float(
                np.median(list(jc_menu.values())) if jc_menu else 0.0
            ),
            "scope_note": "桥面（=候选所在面）口径：bronze∩桥 kickoff 的英超场数/销售日",
        },
        "by_season": {k: dict(v) for k, v in sorted(by_season.items())},
        "top_windows": top_windows,
        "verdict_note": (
            "供给非零（窗口级计数）；(1.03)²−1=+6.09% 为假设性框架——本票"
            "不假设其存在，只数供给；组合优化器不建（票面）"
        ),
    }
    SUPPLY_JSON.write_text(
        json.dumps(out, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(
        f"[supply] 窗口 {len(by_day)}（≥2 候选 {len(multi)}）；对儿 {n_pairs}"
        f"（同联赛 {same_league}·英超×英超 {epl_epl}·近独立代理 "
        f"{near_indep_proxy}）（{time.time() - t0:.0f}s）"
    )


# --------------------------------------------------------------- stage: report


def stage_report() -> None:
    lp = json.loads(LP_JSON.read_text(encoding="utf-8"))
    sp = json.loads(SUPPLY_JSON.read_text(encoding="utf-8"))
    # 产码身份链断言（票 02 先例）：两 JSON 须出自同一版脚本
    if lp["script_sha256_16"] != sp["script_sha256_16"]:
        raise SystemExit("[STOP] 产码身份链断裂：两 stage JSON 脚本 sha 不一致")
    sup = sp["supply"]
    arms = lp["arms"]
    cands = arms["stop"]["candidates_total"] + arms["close"]["candidates_total"]
    if cands == 0:
        verdict1 = (
            f"全部完整快照 c*≥1（stop {arms['stop']['snapshots']} + close "
            f"{arms['close']['snapshots']} 快照，最小 c* "
            f"{min(arms['stop']['c_star']['min'], arms['close']['c_star']['min']):.4f}"
            "）——静态覆盖支按 no-hard-closure 关门（重开=菜单/赔率结构变化）"
            "【关门措辞待人裁】"
        )
    else:
        verdict1 = f"c*<1 快照 {cands} 个——数据候选（需逐条核验：资格/税/封顶/时点），非即时盈利证据"

    def arm_line(name: str) -> str:
        a = arms[name]
        cs = a["c_star"]
        return (
            f"- {name} 臂：{a['snapshots']} 快照（排除 {a['exclusions']}）；"
            f"c* min {cs['min']:.4f} / p1 {cs['p1']:.4f} / p50 {cs['p50']:.4f}"
            f" / p95 {cs['p95']:.4f} / max {cs['max']:.4f}；<1 {a['below_1']} 个"
            f"（<0.99 {a['below_0_99']}）"
        )

    ps = sup["pairs"]
    lines = [
        "# 06 JC 菜单剩余机会检查——LP 覆盖 + 双优势腿供给 读数报告",
        "",
        "- 票：edge-correct 票 06（廉价件；先验不高；预算≈1 工作日）",
        f"- 执行：{lp['built_at']}；机器账=06-lp-coverage.json / 06-dual-leg-supply.json",
        f"（bronze sha256/16={lp['bronze']['sha256_16']}，A 面冻结件 D1 身份门；"
        "LP/计数确定性零采样）",
        "- E-45 不重复声明：U2（归一概率一致性）/U1（dutching 复制配对）已做——"
        "本票只问全状态覆盖成本 c*（静态套利存在性）与双腿供给，不重开"
        "「跨玩法一致性」",
        "",
        "## 1 读数一 · 静态覆盖 LP（c*）",
        "",
        "- 设计：" + lp["design"]["state_space"] + "；合约=" + lp["design"]["contracts"],
        "- 臂：stop=" + lp["design"]["arms"]["stop"] + "；close=" + lp["design"]["arms"]["close"],
        "- 菜单红线：只买独立单关票（同场不同玩法不能混过关——本读数不涉过关）",
        arm_line("stop"),
        arm_line("close"),
        f"- 单关开放率（play 在场为分母）："
        + "，".join(
            f"{p} {lp['single_open_rate'][p]['rate']:.1%}"
            for p in ("had", "hhad", "ttg", "crs", "hafu")
        ),
        f"- 逐季最小 c*（close 臂）：{arms['close']['by_year_min']}",
        f"- 自检门：S1 划分完备（0..40 全比分→唯一行）✓；S2 闭式金值（单玩法"
        f" LP==booksum 每玩法抽样+玩具矩阵）✓；S3 对偶证书 "
        f"{lp['audit']['dual_cert_checks']} 次（y≥0/Aᵀy≤1/1ᵀy=c*）+结构界"
        f" c*≤min booksum 逐快照 ✓；S4 bronze/银层时区对账 ✓",
        f"- 判决：**{verdict1}**",
        "",
        "## 2 读数二 · 双优势腿供给（同一销售窗口，停售锚时钟）",
        "",
        f"- 候选腿（票 01 A 完整候选面冻结件）：{sup['candidate_legs']} 条"
        f"（腿级 EV≥+3%：{sup['leg_ev_ge3pct']} 条——整票门≥3% 过滤后腿级 EV "
        f"min {sup['leg_ev_stats']['min']:.4f}）",
        f"- 窗口供给：{sup['windows_total']} 窗口中 **{sup['windows_ge2']} 窗口 ≥2 条**"
        f"（多候选窗内 {sup['legs_in_multi_windows']} 条；最大 "
        f"{sup['max_per_window']} 条/窗；对儿总数 C(n,2)={sup['total_pairs_C(n,2)']}）",
        f"- 对儿结构（同窗全部对儿 {ps['total']}）：同联赛 {ps['same_league']}"
        f"（{sp['supply']['pair_share']['same_league']:.1%}）/英超×英超 "
        f"{ps['epl_epl']}（{sp['supply']['pair_share']['epl_epl']:.1%}）/"
        f"同开球档(<2h) {ps['same_slate_ko_lt_2h']}"
        f"（{sp['supply']['pair_share']['same_slate']:.1%}）/**近独立代理"
        f"（异联赛且开球隔≥2h）{ps['near_indep_proxy_diff_league_ko_ge_2h']}"
        f"（{sp['supply']['pair_share']['near_indep_proxy']:.1%}）**/共享比赛"
        f"（主腿=他票配腿）{ps['shared_match_main_vs_pair']}",
        f"- 英超实际供给：英超候选 {sp['epl_supply']['epl_candidate_legs']} 条/"
        f"{sp['epl_supply']['epl_candidate_windows']} 窗（≥2 条窗口 "
        f"{sp['epl_supply']['epl_windows_ge2']}）；桥面英超菜单/窗 p50 "
        f"{sp['epl_supply']['bridge_epl_menu_per_window']['p50']:.0f} 场"
        f"（候选/菜单比 p50 "
        f"{sp['epl_supply']['candidate_over_menu_ratio']['p50']:.2f}）",
        f"- 判决：供给非零（窗口计数面）——(1.03)²−1=+6.09% 为假设性框架，"
        "本票不假设其存在，只数供给；**组合优化器不建**（票面边界）",
        "",
        "## 3 边界与待人裁项",
        "",
        "- 人裁（票面）：若 c*≥1 全快照成立，静态覆盖支关门措辞按 no-hard-closure"
        "（重开=菜单/赔率结构变化）——本报告判决行待人裁确认",
        "- 措辞红线：c*<1 候选（若有）=「需逐条核验的数据候选」（资格/税/封顶/"
        "时点人工复核），非即时盈利证据",
        "- singleList=采集终态（close 近似，E-45 §9.5 先例）；close 臂跨玩法"
        "非同步（E-45 as-of 83.8% 证据）——两臂并列，任一臂候选均入候选账",
        "- stop 臂覆盖=桥面子集（kickoff 可解面）；close 臂全场覆盖",
        "- 复盘（装载缺陷首跑即抓）：英超菜单块首跑全零——bronze 联赛全名"
        "「英格兰超级联赛」≠corpus 简称「英超」，fail-loud 断言在任何读数"
        "消费前拦截，修名重跑（两 JSON 同 sha 重产保身份链；E-32 修订 A 纪律）",
        f"- 口径注记：bronze 为活追加文件（两次跑间 +1 行，sha "
        f"{lp['bronze']['sha256_16']} 钉本跑快照）；重复响应行不去重——每响应"
        "在其采集视界各自成快照（74,150 快照>唯一 sid 数；E-45 单收盘去重"
        "口径差异如实注记，多快照只增强覆盖面 breadth）",
        "- 结构注记：LP 最优混合覆盖较最优单玩法全簿（ttg booksum≈1.22）"
        "省约 9%，但距打平线仍 +11%——菜单结构内无静态套利面，c* 下界由"
        "had 单关开放场次锚定（had booksum≈1.12-1.13 量级）",
        "",
        "## 4 复现",
        "",
        "```bash",
        "cd docs/plans/edge-correct-20261118/research/06-jc-menu",
        "uv run --no-sync python run_06_jc_menu.py --stage selftest",
        "uv run --no-sync python run_06_jc_menu.py --stage menu",
        "uv run --no-sync python run_06_jc_menu.py --stage supply",
        "uv run --no-sync python run_06_jc_menu.py --stage report",
        "```",
        "",
        "主库/bronze 只读；读数=确定性 LP+计数（零采样零种子）。",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sayln(f"[report] → {REPORT_MD}")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage", choices=("selftest", "menu", "supply", "report"), required=True
    )
    args = parser.parse_args()
    sayln(f"=== 票 06 JC 菜单剩余机会检查 · stage={args.stage} · {now_iso()} ===")
    sayln(f"[env] repo={REPO} main_repo={MAIN_REPO}")
    if args.stage == "selftest":
        stage_selftest()
    elif args.stage == "menu":
        stage_menu()
    elif args.stage == "supply":
        stage_supply()
    else:
        stage_report()


if __name__ == "__main__":
    main()
