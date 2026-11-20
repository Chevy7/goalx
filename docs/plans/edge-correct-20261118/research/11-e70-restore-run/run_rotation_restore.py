#!/usr/bin/env python3
"""E-70 原预注册实验恢复复跑（edge-correct 票 11 尾项；人裁 2026-11-20「全按推荐」A）。

规格=冻结预注册 docs/plans/edge-iterate-20261116/prereg/08-rotation-state-draft.md
（2026-11-17 人裁批准，唯一规格来源）+ 2026-11-20 人裁：轮换惊喜=**A 原定义复跑**
——原 prereg ①（轮换幅度=首发变动数按出场序列加权）+ τ/std 冻结件，在 11b
重建面（bronze 回补 21,631 行+standings 扩窗 71,352 行后的 41,290 行 XI 面）原
口径复跑，**协议零新自由度**。执行语义=run_rotation.py（11-17 原运行器）逐字，
仅以下适配逐一备案（最小 diff，每处给出理由）：

- **A1 StandingsTable 补 result_pts**：原运行器写于 11a 修复前，当时
  StandingsTable(rows) 单参；11a 修复件 4b 后签名扩为 (rows, result_pts)
  （季末终端=末行 pts_pre+末场战果分，corpus 查表）。不补则重建面 ② 特征
  季末终端静默回退旧口径（缺末场战果分）≠11b 重建面语义。修=与
  brf.build 同式构造（result_pts 由 corpus 赛果派生，零新数据）。
- **A2 ① 冻结 τ/std 复用（人裁 A：不重新调参）**：①步 τ 与 std 不重跑
  CV，原样取 11-17 冻结件（edge-iterate reports/11-rotation-run-validation.json，
  committed；τ*=英伦合并 0.05/E0 0.20/E1 0.05 与总账引文钉值断言 fail-loud，
  文件 sha256 随账）。冻结 std 系 11a 前旧特征语义的开发窗统计——固定仿射
  变换仅被 θ 重拟合**近似**吸收（F3 批修措辞：残差=ridge 惩罚与特征尺度的
  交互+无截距拟合的均值位移，量级界 ~|log(sd_new/sd_frozen)|；本跑冻结
  −0.0531±1.5151 vs 重建开发窗新鲜 −0.108±1.575——均值位移 0.055≈0.036 sd、
  sd 比 1.040⇒界 ~0.039，面内重合良好=本次不实质）；复用=裁定原文
  「std 随账备重开复用」，备案不视为缺陷。
- **A3 ② 首次 τ CV**：②步 11-17 开发窗供给 0=τ 不可选（先例语义）；重建面
  供给恢复（E-70 重开条件②「②进读数族」）⇒ 按原协议执行**首次**选点
  （开发窗 28 日 expanding 月滚 CV+std 开发窗拟合冻结），非重新调参——
  先拟合后读数次序不可倒（validation 读数在选点之后落账）。
- **A4 产物新路径**：读数落 edge-correct reports/11-rotation-restore-*；
  11-17 冻结件（11-rotation-run-validation/confirmation.json）永不覆写
  （append-only）。
- **A5 面钉（PIN_FACE）**：三窗面数=11b 重建面读数（edge-iterate reports/
  11-rotation-face.coverage.json，committed 0e3b01e2）逐切片×逐窗
  (n, xi_ok, anchored, rot, state, four_fold)+universe+锚宇宙钉值断言——
  corpus 为活库（2026-11-20 08:47 又重建过一次，GB 宇宙复核未变），漂移即
  fail-loud（L-32 冻结面数字与执行面逐位核对；重钉先例=PIN_FACE faf06d34，
  须差量账另裁，不在本脚本内静默改钉）。
- **A6 输入 digest 钉死**：五输入（corpus duckdb/bronze srct/bronze jc/
  研究库快照/主库快照）+冻结件 sha256 随账落盘；confirmation 消费前重算
  并断言与 validation 逐位一致（原 TOCTOU n_fit 面守卫之上的输入级血缘）。
  F2 批修后 corpus 通道主键=**消费投影**规范序哈希（load_all_fixtures 行；
  corpus.duckdb 系纯视图文件，文件 sha 只钉 VIEW DDL——gold parquet 覆写
  不改文件字节=旧主键永真盲），文件 sha 降为 sha256_ddl 辅助键；消费前
  守卫 fail-loud（prior 缺任一已知标签/键即 SystemExit，F5）。
- **A7 stage_confirmation 零改动复用**：直接 import 调用
  run_rotation.stage_confirmation（冻结 std/τ 从本跑 validation 产物读，
  产物 schema 与 11-17 同构）。
- **A8 原运行器读数路径潜伏索引错修复**：run_rotation.py 原文
  `val_probs[s][arm]`——val_probs 键=arm（非步），正确为 `val_probs[arm]`；
  11-17 六细胞全部门槛剔除⇒读数循环零执行，该错从未触发（冻结件
  readings={} 与此自洽）；重建面恢复读数首次触达即暴露（首跑红）。机械
  修复不改语义（stage_confirmation 的 probs_by_step[step][arm] 本正确）。
- **A9 批修 2026-11-20（correctness F1-F5；判词/读数/registry 零改动，
  批修附注见报告 §append）**：F1 face_audit 增逐窗
  embargo_dropped_{搜索/验证/确认} 计数+embargo 边界落点记录+边界空窗断言
  （季键错标把窗界中点拖进有赛程区⇒fail-loud）+corpus 级季键自查
  （7 月上一季标签行∧同联赛 8 月下一季 opener——本域实况=11：2022-23 英冠
  揭幕轮 sid 2222070-2222080 错标 '2021-22'，历史账落 face_audit 不改读数）；
  F2 见 A6；F3 见 A2；F4 validation 产物补记规范序面行（sid,kickoff_ms,
  outcome,q,z）sha256+confirmation 消费前断言；F5 digest 守卫 fail-loud。

无采样路径（L-BFGS 确定性拟合、BH/读数统计纯函数）——种子=N/A；可复算性由
输入 digest+面钉+冻结件 digest 三重钉死承担。快照输入=/tmp/rotation-face/
goalx-research-ro.db（11-17 桥快照）+goalx-ro.db（11-18 16:53 主库快照，
=11b 面重建同源输入；live 主库 prematch_standings 71,352 行复核一致）。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
_PLAN_EDGE_ITERATE = HERE.parents[2] / "edge-iterate-20261116"
sys.path.insert(0, str(_PLAN_EDGE_ITERATE / "research" / "11-rotation-run"))

import duckdb  # noqa: E402
import run_rotation as rr  # noqa: E402

brf = rr.brf
fra = rr.fra
rra = rr.rra

REPORTS = HERE.parents[1] / "reports"
RESULTS_VAL = REPORTS / "11-rotation-restore-validation.json"
RESULTS_CONF = REPORTS / "11-rotation-restore-confirmation.json"
RAW_OUT = REPORTS / "11-raw-output-restore.txt"
SELFTEST_OUT = REPORTS / "11-restore-selftest.txt"
FROZEN_1117 = _PLAN_EDGE_ITERATE / "reports" / "11-rotation-run-validation.json"
#: 人裁 A 引文钉值（总账 E-70：英伦合并 τ*=0.05/E0 0.20/E1 0.05）——fail-loud
FROZEN_TAU_PIN: dict[str, float] = {"英伦合并": 0.05, "E0英超": 0.20, "E1英冠": 0.05}
#: 11b 重建面读数（committed coverage.json @0e3b01e2）——A5 面钉
PIN_FACE: dict[str, Any] = {
    "英伦合并": {
        "搜索": (5602, 4829, 1380, 4683, 4711, 1324),
        "验证": (1853, 1853, 323, 1803, 1806, 314),
        "确认": (1864, 1864, 354, 1820, 1820, 340),
    },
    "E0英超": {
        "搜索": (2280, 1981, 637, 1919, 1928, 612),
        "验证": (760, 760, 188, 736, 739, 184),
        "确认": (760, 760, 240, 740, 740, 231),
    },
    "E1英冠": {
        "搜索": (3322, 2848, 743, 2764, 2783, 712),
        "验证": (1093, 1093, 135, 1067, 1067, 130),
        "确认": (1104, 1104, 114, 1080, 1080, 109),
    },
    "universe": {"gb_rows": 10054, "xi_face_rows": 41290, "gb_xi_missing": 773},
    "anchor": {
        "bridge_tier124_linked_sids": 5916,
        "bridge_or_anchor_missing": 4277,
        "pit_dropped_last_ge_kickoff": 4,
        "guard_dropped_gt_75min": 3322,
        "guard_passed": 2451,
    },
}
PIN_KEYS = ("n", "xi_ok", "anchored", "rot", "state", "four_fold")
INPUT_LABELS = (
    ("corpus", "corpus"),
    ("bronze_jc", "bronze-jc"),
    ("bronze_srct", "bronze-srct"),
    ("research", "research-snapshot"),
    ("main", "main-snapshot"),
)


# --------------------------------------------------------------- 输入钉死（A6）


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _fixtures_projection_sha256(corpus: Path) -> tuple[str, int]:
    """F2：corpus 消费投影哈希——load_all_fixtures 行（已按 kickoff,sid 规范序）。

    corpus.duckdb=纯视图文件（274KB，11 个 VIEW 无表）：文件 sha 只钉 VIEW DDL，
    gold parquet 覆写不改文件字节——投影哈希才是「改 gold 数据必改 digest」的主键。
    """
    rows = brf.load_all_fixtures(corpus)
    h = hashlib.sha256()
    for r in rows:
        h.update(
            (
                f"{r['sid']}\x1f{r['league']}\x1f{r['season']}\x1f{r['kickoff_ms']}\x1f"
                f"{r['home']}\x1f{r['away']}\x1f{r['outcome']}\n"
            ).encode("utf-8")
        )
    return h.hexdigest(), len(rows)


def input_digests(args: argparse.Namespace) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for attr, label in INPUT_LABELS:
        p = Path(getattr(args, attr))
        if label == "corpus":
            proj_sha, n_rows = _fixtures_projection_sha256(p)
            out[label] = {
                "path": str(p),
                "size_bytes": p.stat().st_size,
                "sha256_ddl": sha256_file(p),
                "sha256_projection": proj_sha,
                "projection_rows": n_rows,
                "note": "纯视图文件：sha256_ddl 只钉 VIEW DDL（辅助键）；主键=消费投影规范序哈希（F2 批修）",
            }
            continue
        out[label] = {
            "path": str(p),
            "size_bytes": p.stat().st_size,
            "sha256": sha256_file(p),
        }
    out["frozen-1117"] = {
        "path": str(FROZEN_1117),
        "size_bytes": FROZEN_1117.stat().st_size,
        "sha256": sha256_file(FROZEN_1117),
    }
    return out


def digest_projection_mechanism_selftest(say: Any) -> None:
    """F2 机制断言（selftest）：改 gold 数据必改消费投影 digest；DDL sha 不随之变（盲性实证）。

    /tmp 小 fixture 复刻生产形态：duckdb 文件只含一个指向 gold parquet 的
    match_features VIEW——重写 parquet 数据后，duckdb 文件字节不变（DDL sha
    等价旧主键永真）而投影哈希必变。
    """
    import tempfile

    with tempfile.TemporaryDirectory(prefix="goalx-e70-f2-") as td:
        root = Path(td)
        gold = root / "gold.parquet"
        db = root / "corpus.duckdb"

        def write_gold(home_goals_row2: int) -> None:
            con = duckdb.connect()
            con.execute(
                "COPY (SELECT * FROM (VALUES "
                "('9900001','英冠','2021-22',TIMESTAMP '2022-05-07 22:00:00',"
                "'甲','乙',2,1,false),"
                "('9900002','英冠','2021-22',TIMESTAMP '2022-05-08 22:00:00',"
                f"'丙','丁',{home_goals_row2},1,false))"
                " AS t(sid,league,season,kickoff,home,away,home_goals,away_goals,"
                "admin_excluded))"
                f" TO '{gold}' (FORMAT PARQUET)"
            )
            con.close()

        write_gold(0)
        con = duckdb.connect(str(db))
        con.execute(f"CREATE VIEW match_features AS SELECT * FROM read_parquet('{gold}')")
        con.close()
        ddl_sha_v1, proj_v1, n_v1 = sha256_file(db), *_fixtures_projection_sha256(db)
        write_gold(2)  # 改 gold 数据（0:1 客胜→2:1 主胜=outcome 翻转），视图文件一字节不动
        ddl_sha_v2, proj_v2, n_v2 = sha256_file(db), *_fixtures_projection_sha256(db)
        if ddl_sha_v1 != ddl_sha_v2:
            raise SystemExit(
                "F2 机制断言红：fixture 视图文件 sha 随 gold 数据变化——盲性前提不成立，"
                "机制断言设计有误，拒跑"
            )
        if proj_v1 == proj_v2 or n_v1 != n_v2 or n_v1 != 2:
            raise SystemExit(
                "F2 机制断言红：消费投影哈希未随 gold 数据变化——投影通道失效，拒跑"
            )
        say(
            "  F2 机制断言过：改 gold 数据⇒投影 sha 变 "
            f"（{proj_v1[:12]}…→{proj_v2[:12]}…，n={n_v1}），视图文件 sha 不变 "
            f"（{ddl_sha_v1[:12]}…=DDL 盲性实证）"
        )


def season_key_mislabel_scan(corpus: Path) -> dict[str, Any]:
    """F1②corpus 级季键自查（只读自查函数，不写生产表；命中落 face_audit 作历史账）。

    规则：kickoff（北京墙钟）落 7 月 ∧ 行携带上一季标签 ∧ 同联赛同年 8 月存在
    下一季标签行——跨年联赛上一季 5-6 月已收枰，7 月上一季标签行=下一季揭幕轮
    错标候选（会把一切按季键切窗的读数边界拖进有赛程区）。本域（英超+英冠）
    实况=11：2022-23 英冠揭幕轮 sid 2222070-2222080 错标 '2021-22'（correctness
    F1）。全联赛另有命中=源口径常年约定（挪超/欧战资格赛/比甲/苏超等年年复现，
    非孤例错标）——作波及面警示一并落账，不据以改任何读数。
    """
    con = duckdb.connect(str(corpus), read_only=True)
    rows = con.execute(
        "SELECT CAST(sid AS VARCHAR), league, season, kickoff FROM match_features "
        "WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL "
        "AND admin_excluded = false AND kickoff IS NOT NULL"
    ).fetchall()
    con.close()
    parsed: list[tuple[str, str, str, int, int, int]] = []
    for sid, lg, season, k in rows:
        ms = brf.bj_ms(k)
        dt = datetime.fromtimestamp(ms / 1000, tz=rr.BEIJING)
        parsed.append((str(sid), str(lg), str(season), ms, dt.year, dt.month))
    aug_next: set[tuple[str, str]] = set()
    for _sid, lg, season, _ms, y, m in parsed:
        if m == 8 and season == f"{y}-{(y + 1) % 100:02d}":
            aug_next.add((lg, season))
    by_league: dict[str, list[str]] = {}
    for sid, lg, season, _ms, y, m in parsed:
        if m != 7 or season != f"{y - 1}-{y % 100:02d}":
            continue
        if (lg, f"{y}-{(y + 1) % 100:02d}") in aug_next:
            by_league.setdefault(lg, []).append(sid)
    gb_hits = sorted(s for lg in brf.GB_LEAGUES for s in by_league.get(lg, []))
    return {
        "rule": "kickoff(北京墙钟) 落 7 月 ∧ 携带上一季标签 ∧ 同联赛同年 8 月存在下一季"
        "标签行（F1②批修；跨年联赛上一季收枰后 7 月上一季标签行=下一季揭幕错标候选）",
        "hits_gb_domain": len(gb_hits),
        "gb_hit_sids": gb_hits,
        "hits_all_leagues": {lg: len(sids) for lg, sids in sorted(by_league.items())},
        "scanned_rows": len(parsed),
        "note": "本域实况=11（2022-23 英冠揭幕轮 sid 2222070-2222080 错标 '2021-22'，"
        "correctness F1 历史账，不据此改读数）；全联赛其余命中=源口径常年约定"
        "（挪超/欧战资格赛/比甲/苏超年年复现，非孤例）——波及面警示：一切按季键"
        "切窗的读数均系受染候选（报告 §append）",
    }


def load_frozen() -> dict[str, Any]:
    """11-17 冻结件装载+钉值断言（A2：τ 引文钉值+std 键=FEATURES_1）。"""
    frozen = json.loads(FROZEN_1117.read_text(encoding="utf-8"))
    for name, tau_pin in FROZEN_TAU_PIN.items():
        slice_entry = frozen["slices"].get(name)
        if slice_entry is None:
            raise SystemExit(f"冻结件缺切片 {name}——冻结件非 11-17 原件，拒绝")
        tau = slice_entry["tau"].get("①")
        if tau != tau_pin:
            raise SystemExit(
                f"冻结件 τ* 钉值失配：{name} ① τ={tau} ≠ 人裁引文 {tau_pin}——拒绝"
            )
        std_1 = slice_entry["std_frozen"].get("①") or {}
        std_keys = set(std_1.get("mean") or {})
        if std_keys != set(brf.FEATURES_1):
            raise SystemExit(
                f"冻结件 std 键失配：{name} ① {sorted(std_keys)} ≠ {list(brf.FEATURES_1)}"
            )
        if slice_entry["tau"].get("②") is not None:
            raise SystemExit(f"冻结件 {name} ② τ 非 None——非 11-17 原件（② 当时不可选），拒绝")
    return frozen


# --------------------------------------------------------------- 面装配（A1+A5）


def build_slices_restore(
    corpus: Path, research: str, main: str, bronze_jc: str, bronze_srct: str
) -> tuple[dict[str, list[rr.RotationRunRow]], dict[str, Any]]:
    """装配逐切片拟合面——rr.build_slices 逐字+A1（result_pts）+A5（面钉计数）。

    与原版唯一的行为差：行构造先于 embargo/锚滤（面钉需窗口内全 XI 行计数，
    与 brf.coverage_account 同口径）；run 面行集=原版滤序（window→embargo→
    锚∧XI）的交换不变结果。
    """
    all_fixtures = brf.load_all_fixtures(corpus)
    gb = [f for f in all_fixtures if f["league"] in brf.GB_LEAGUES]
    xi = brf.load_xi_face(Path(bronze_srct))
    team_idx = brf.build_team_index(all_fixtures, xi)
    bridge = brf.load_bridge(research)
    standings_by_key = brf.load_standings(main)
    # A1：result_pts（corpus 赛果派生，与 brf.build 同式；11a 修复件 4b 季末终端）
    result_pts: dict[str, dict[str, int]] = {}
    for f in all_fixtures:
        home_pts, away_pts = (
            (3, 0) if f["outcome"] == 0 else ((1, 1) if f["outcome"] == 1 else (0, 3))
        )
        result_pts[f["sid"]] = {f["home"]: home_pts, f["away"]: away_pts}
    tables = {
        key: brf.StandingsTable(rows, result_pts=result_pts)
        for key, rows in standings_by_key.items()
    }

    anchors = brf.load_jc_bronze(Path(bronze_jc))
    anchors_by_jc = {a.match_id: a for a in anchors}
    anchored, _guard_min_list, drops = brf.guarded_anchors(gb, bridge, anchors_by_jc)

    def kickoffs(seasons: tuple[str, ...]) -> list[int]:
        return [f["kickoff_ms"] for f in gb if f["season"] in seasons]

    boundaries = [
        (max(kickoffs(rr.SEARCH_SEASONS)) + min(kickoffs(rr.VAL_SEASONS))) / 2,
        (max(kickoffs(rr.VAL_SEASONS)) + min(kickoffs(rr.CONF_SEASONS))) / 2,
    ]
    embargo_ms = rr.EMBARGO_DAYS * rr.DAY_MS

    # F1①边界落点记录：边界时刻须落 GB 域赛程空窗（夏休）——空窗=14 日 embargo
    # 窗内零 fixture（季键错标会把窗界中点拖进有赛程区，见 assert_embargo_boundaries_in_gap）
    embargo_landing: list[dict[str, Any]] = []
    for b in boundaries:
        within = [f for f in gb if abs(f["kickoff_ms"] - b) < embargo_ms]
        nearest_gap_days = min(abs(f["kickoff_ms"] - b) for f in gb) / rr.DAY_MS
        embargo_landing.append(
            {
                "boundary_ms": b,
                "iso_beijing": datetime.fromtimestamp(
                    b / 1000, tz=rr.BEIJING
                ).isoformat(timespec="seconds"),
                "in_schedule_gap": not within,
                "n_fixtures_within_embargo": len(within),
                "nearest_fixture_gap_days": round(nearest_gap_days, 3),
            }
        )

    out: dict[str, list[rr.RotationRunRow]] = {}
    audit: dict[str, Any] = {
        "universe_rows": len(gb),
        "xi_face_rows": len(xi),
        "gb_xi_missing": sum(1 for f in gb if f["sid"] not in xi),
        "anchor": {
            "bridge_tier124_linked_sids": len(bridge),
            **drops,
            "guard_passed": len(anchored),
        },
        "embargo_boundaries_ms": boundaries,
        "embargo_boundary_landing": embargo_landing,
        "season_key_mislabel_scan": season_key_mislabel_scan(corpus),
        "slices": {},
    }
    for name, leagues in rr.SLICES.items():
        slice_rows: list[rr.RotationRunRow] = []
        per_win: dict[str, dict[str, Any]] = {}
        pin_counts: dict[str, dict[str, int]] = {
            w: dict.fromkeys(PIN_KEYS, 0) for w in ("搜索", "验证", "确认")
        }
        dropped_embargo = 0
        dropped_embargo_by_win: dict[str, int] = dict.fromkeys(("搜索", "验证", "确认"), 0)
        for f in sorted(
            (x for x in gb if x["league"] in leagues), key=lambda x: x["kickoff_ms"]
        ):
            win = rr.window_of(f["season"])
            if win is None:
                continue  # 热身 2015/16 / 未入窗 2026/27
            is_anchored = f["sid"] in anchored
            row = brf.rotation_row(
                f, xi, team_idx, tables.get((f["league"], f["season"])), set()
            )
            # A5 面钉计数（embargo/锚滤前，与 coverage_account 同口径）
            pin = pin_counts[win]
            pin["n"] += 1
            if row is not None:
                pin["xi_ok"] += 1
                pin["anchored"] += int(is_anchored)
                rot_ok = row.z[brf.FEATURES_1[0]] is not None
                state_ok = all(row.z[k] is not None for k in brf.FEATURES_2)
                pin["rot"] += int(rot_ok)
                pin["state"] += int(state_ok)
                pin["four_fold"] += int(is_anchored and rot_ok and state_ok)
            if any(abs(f["kickoff_ms"] - b) < embargo_ms for b in boundaries):
                dropped_embargo += 1
                dropped_embargo_by_win[win] += 1
                continue
            if row is None:
                continue  # XI 缺场（覆盖账已计，不冒充）
            anchor = anchored.get(f["sid"])
            if anchor is None:
                continue  # 基线 q 缺席（覆盖账已计，不冒充）
            covered = {
                step: all(row.z[k] is not None for k in rr.STEP_NEW[step])
                for step in rr.STEP_ORDER
            }
            bucket = per_win.setdefault(
                win, {"fit": 0, **{f"read_{s}": 0 for s in rr.STEP_ORDER}}
            )
            bucket["fit"] += 1
            for step in rr.STEP_ORDER:
                bucket[f"read_{step}"] += int(covered[step])
            slice_rows.append(
                rr.RotationRunRow(
                    sid=row.sid,
                    league=row.league,
                    season=row.season,
                    kickoff_ms=row.kickoff_ms,
                    window=win,
                    odds=anchor.odds,
                    q=rr.devig_simple(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    q_shin=rra.shin_probs(anchor.odds[0], anchor.odds[1], anchor.odds[2]),
                    outcome=f["outcome"],
                    z=dict(row.z),
                    covered=covered,
                )
            )
        slice_rows.sort(key=lambda r: (r.kickoff_ms, r.sid))
        out[name] = slice_rows
        threshold = {
            w: {
                **per_win.get(w, {"fit": 0, **{f"read_{s}": 0 for s in rr.STEP_ORDER}}),
                "met": {
                    s: per_win.get(w, {f"read_{s}": 0})[f"read_{s}"] >= rr.ENTRY_THRESHOLD
                    for s in rr.STEP_ORDER
                },
            }
            for w in ("搜索", "验证", "确认")
        }
        audit["slices"][name] = {
            "n_fit": len(slice_rows),
            "per_window": per_win,
            "embargo_dropped": dropped_embargo,
            "embargo_dropped_搜索": dropped_embargo_by_win["搜索"],
            "embargo_dropped_验证": dropped_embargo_by_win["验证"],
            "embargo_dropped_确认": dropped_embargo_by_win["确认"],
            "pin_counts": pin_counts,
            "entry_threshold_200_post_embargo": threshold,
        }
        print(
            f"[face] {name}: 拟合面 n={len(slice_rows)} "
            f"{ {w: per_win.get(w, {}) for w in ('搜索', '验证', '确认')} } "
            f"embargo 弃用 {dropped_embargo}（逐窗 {dropped_embargo_by_win}，F1①） 门槛复核 "
            + json.dumps(threshold, ensure_ascii=False)
        )
    return out, audit


def assert_embargo_boundaries_in_gap(audit: dict[str, Any]) -> None:
    """F1①边界空窗断言（selftest）：embargo 边界时刻须落在 GB 域赛程空窗（夏休）内。

    季键错标会把窗界中点拖进有赛程区（E-70 实况：2022-23 英冠揭幕轮 11 场错标
    '2021-22' ⇒ 搜索/验证边界 2022-06-26→2022-08-01，14 日 embargo 吞 43 场真
    验证窗行）——边界落入有赛程区（14 日窗内存在 fixture）即 fail-loud。本域
    当前 corpus 即红（历史账=face_audit.season_key_mislabel_scan；已落账读数
    判词不因本断言追溯改写，corpus 修复后重跑方绿）。
    """
    bad = [e for e in audit.get("embargo_boundary_landing", []) if not e["in_schedule_gap"]]
    if bad:
        detail = "；".join(
            f"边界 {e['iso_beijing']} 14 日窗内 {e['n_fixtures_within_embargo']} 场"
            f"（最近 fixture 距 {e['nearest_fixture_gap_days']} 天）"
            for e in bad
        )
        raise SystemExit(
            "embargo 边界落入有赛程区（F1①批修断言）：\n  " + detail
            + "\n季键错标候选——见 face_audit.season_key_mislabel_scan（7 月上一季"
            "标签行自查）；本断言=拒跑信号：按季键切窗的面已受染，修复 corpus 后"
            "重跑（PIN_FACE 面钉将红，重钉须差量账另裁）"
        )


def face_rows_sha256(rows: list[rr.RotationRunRow]) -> str:
    """F4：规范序面行（sid,kickoff_ms,outcome,q,z）序列哈希。

    行按 (kickoff_ms,sid) 排序；q=主口径三元组、z=七特征按 FEATURES_1+FEATURES_2
    固定序（None 原样序列化）——validation 落账、confirmation 消费前重算比对
    （TOCTOU 面行级血缘，n_fit 守卫之上的行内容级守卫）。
    """
    feats = (*brf.FEATURES_1, *brf.FEATURES_2)
    h = hashlib.sha256()
    for r in sorted(rows, key=lambda x: (x.kickoff_ms, x.sid)):
        q = "\x1f".join(repr(v) for v in r.q)
        z = "\x1f".join(repr(r.z[k]) for k in feats)
        h.update(f"{r.sid}\x1f{r.kickoff_ms}\x1f{r.outcome}\x1f{q}\x1f{z}\n".encode("utf-8"))
    return h.hexdigest()


def assert_pin_face(audit: dict[str, Any]) -> None:
    """A5 面钉断言：与 11b 重建面读数逐位核对，漂移即拒跑。"""
    problems: list[str] = []
    uni_got = {
        "gb_rows": audit["universe_rows"],
        "xi_face_rows": audit["xi_face_rows"],
        "gb_xi_missing": audit["gb_xi_missing"],
    }
    for key, want in PIN_FACE["universe"].items():
        if uni_got[key] != want:
            problems.append(f"universe.{key} {uni_got[key]}≠{want}")
    for name in rr.SLICES:
        pins = audit["slices"][name]["pin_counts"]
        for w in ("搜索", "验证", "确认"):
            got = tuple(pins[w][k] for k in PIN_KEYS)
            want = PIN_FACE[name][w]
            if got != want:
                problems.append(f"{name}|{w} {got}≠{want}")
    for key, want in PIN_FACE["anchor"].items():
        got = audit["anchor"].get(key)
        if got != want:
            problems.append(f"anchor.{key} {got}≠{want}")
    if problems:
        raise SystemExit(
            "PIN_FACE 面钉失配（corpus/bronze 演进或装配漂移）——拒绝跑数：\n  "
            + "\n  ".join(problems)
            + "\n（重钉须差量账另裁，先例=PIN_FACE faf06d34；本脚本不静默改钉）"
        )


# --------------------------------------------------------------- stage 1（A2/A3）


def stage_validation_restore(
    slices: dict[str, list[rr.RotationRunRow]],
    audit: dict[str, Any],
    frozen: dict[str, Any],
    say: Any,
) -> dict[str, Any]:
    """开发窗选点（①冻结/A3 ②首次 CV）+验证窗读数一次落账+gate（确认窗不触碰）。

    rr.stage_validation 逐字，唯①步选点段换 A2 冻结复用；②段原路径（11-17
    时开发窗供给 0 不可达，重建面首次执行）。
    """
    results: dict[str, Any] = {
        "stage": "validation",
        "mode": "restore-A（人裁 2026-11-20：原定义复跑+τ/std 冻结件；协议零新自由度）",
        "built_at": datetime.now(tz=rr.BEIJING).isoformat(timespec="seconds"),
        "face_audit": audit,
        "frozen_source": {
            "path": str(FROZEN_1117),
            "tau_pin": FROZEN_TAU_PIN,
            "note": "①τ/std=11-17 冻结件原样复用（A2，不重新调参）；冻结 std 系 "
            "11a 前旧特征语义开发窗统计——固定仿射变换仅被 θ 重拟合近似吸收"
            "（F3 批修：残差=ridge 惩罚×特征尺度交互+无截距均值位移，界 "
            "~|log(sd_new/sd_frozen)|；冻结 −0.0531±1.5151 vs 重建新鲜 −0.108±"
            "1.575 重合良好=本次不实质，纯注记不重跑）",
        },
        "slices": {},
        "threshold_drops": {},
        "face_rows_digest": {
            name: {"n_rows": len(rows), "sha256": face_rows_sha256(rows)}
            for name, rows in slices.items()
        },
    }
    dropped_cells: list[str] = []
    for name, rows in slices.items():
        dev = [r for r in rows if r.window == "搜索"]
        fz = frozen["slices"][name]
        say(
            f"--- 切片 {name}：拟合面 n={len(rows)}"
            + "（搜索 "
            + str(len(dev))
            + " / 验证读数样本 "
            + str(sum(1 for r in rows if r.window == "验证"))
            + " / 确认 "
            + str(sum(1 for r in rows if r.window == "确认"))
            + "）"
        )
        tau_tbl: dict[str, dict[float, float]] = {}
        taus: dict[str, float | None] = {}
        std_stats: dict[str, dict[str, float]] = {}
        tau_source: dict[str, str] = {}
        dev_supply_zero: list[str] = []
        for step in rr.STEP_ORDER:
            if step == "①":
                # A2：冻结复用——不重跑 CV（人裁 A：不重新调参）
                taus[step] = fz["tau"]["①"]
                std_stats[step] = dict(fz["std_frozen"]["①"])
                tau_tbl[step] = {}
                tau_source[step] = "frozen_11-17（11-rotation-run-validation.json）"
                say(
                    f"  τ[{step}] 冻结复用：τ*={taus[step]}（11-17 冻结件；"
                    f"std mean={std_stats[step]['mean']} sd={std_stats[step]['sd']}）"
                    "——不重跑 CV（人裁 A）"
                )
                continue
            # A3：②首次选点（原协议路径逐字；11-17 开发窗供给 0 时不可达）
            new_feats = rr.STEP_NEW[step]
            dev_covered = sum(1 for r in dev if all(r.z[k] is not None for k in new_feats))
            if dev_covered == 0:
                dev_supply_zero.append(step)
                taus[step] = None
                std_stats[step] = {}
                tau_tbl[step] = {}
                say(
                    f"  [开发窗供给剔除] {step}|{name}：搜索窗该步特征可派生 0 场——"
                    "τ 不可选（先拟合后读数次序不可倒），本步全部读数按供给剔除留痕（非阴性）"
                )
                continue
            feats = rr.STEP_FEATURES[step]
            std = fra.Standardizer.fit(dev, feats)
            std_stats[step] = {"mean": dict(std.mean), "sd": dict(std.sd)}
            means, best = rra.tau_cv(dev, std, feats)
            tau_tbl[step] = means
            taus[step] = best
            tau_source[step] = "fresh_cv_rebuilt_dev（重建面开发窗首次 CV，A3）"
            say(
                f"  τ CV[{step}] 逐场合并 mean log-loss："
                f"{ {t: round(v, 6) for t, v in means.items()} } → τ*={best}（首次选点）"
            )
        val_by_step = {
            s: [r for r in rows if r.window == "验证" and r.covered[s]] for s in rr.STEP_ORDER
        }
        step_drops = [
            s for s in rr.STEP_ORDER if taus[s] is None or len(val_by_step[s]) < rr.ENTRY_THRESHOLD
        ]
        cells = [f"{s}|{name}" for s in step_drops]
        dropped_cells.extend(cells)
        for s in step_drops:
            results["threshold_drops"][f"{name}|验证|{s}"] = {
                "reading_n": len(val_by_step[s]),
                "dev_supply_zero": s in dev_supply_zero,
                "rule": "prereg §2/头注 §4：embargo 后逐窗联合供给 <200（含开发窗供给 0 的步）"
                "——读数按覆盖不足剔除留痕（不硬判、不消耗 BH 自由度）",
            }
            say(
                f"  [门槛剔除] {name} 验证窗 {s} 读数样本 {len(val_by_step[s])}<200"
                "——读数剔除留痕（非阴性）"
            )
        readings: dict[str, Any] = {}
        secondary: dict[str, Any] = {}
        for s in rr.STEP_ORDER:
            if s in step_drops:
                continue
            if rr.PREV_STEP[s] != "⓪" and taus.get(rr.PREV_STEP[s]) is None:
                dropped_cells.append(f"{s}|{name}")
                results["threshold_drops"][f"{name}|验证|{s}"] = {
                    "reading_n": len(val_by_step[s]),
                    "rule": "前步开发窗供给 0（τ 缺）——增量读数不可定义，剔除留痕（非阴性）",
                }
                say(f"  [门槛剔除] {name} 验证窗 {s}：前步 τ 缺——读数剔除留痕（非阴性）")
                continue
            val = val_by_step[s]
            std = fra.Standardizer(mean=std_stats[s]["mean"], sd=std_stats[s]["sd"])
            val_probs: dict[str, dict[str, tuple[float, float, float]]] = {
                arm: rra.rolling_predictions(rows, val, std, rr.STEP_FEATURES[s], taus[s], arm)
                for arm in rr.ARMS
            }
            prev = rr.PREV_STEP[s]
            prev_probs: dict[str, dict[str, tuple[float, float, float]]] = (
                {arm: rra.predict_probs(val, None, (), None, arm) for arm in rr.ARMS}
                if prev == "⓪"
                else {
                    arm: rra.rolling_predictions(
                        rows, val, std, rr.STEP_FEATURES[prev], taus[prev], arm
                    )
                    for arm in rr.ARMS
                }
            )
            for arm in rr.ARMS:
                entry: dict[str, Any] = {
                    "primary": rra.paired_reading(
                        rra.logloss_vec(val, prev_probs[arm]),
                        rra.logloss_vec(val, val_probs[arm]),
                    ),
                    "rps": rra.rps_reading(
                        rra.rps_vec(val, prev_probs[arm]),
                        rra.rps_vec(val, val_probs[arm]),
                    ),
                }
                readings[f"{s}|{name}|{arm}"] = entry
                if arm == "main":
                    say(f"  主读数[main] {s}|{name}: {rra.fmt_primary(entry['primary'])}")
            sec_labels = [(s, val_probs)] + ([(prev, prev_probs)] if prev == "⓪" else [])
            for label, probs in sec_labels:
                for thr in (1.00, 1.02, 1.05):
                    secondary[f"{label}|{name}|net>{thr:.2f}"] = rra.secondary_reading(
                        val, probs["main"], thr
                    )
        results["slices"][name] = {
            "n_fit": len(rows),
            "n_by_window": {
                "搜索": len(dev),
                "验证": sum(1 for r in rows if r.window == "验证"),
                "确认": sum(1 for r in rows if r.window == "确认"),
            },
            "tau": taus,
            "tau_source": tau_source,
            "tau_cv": tau_tbl,
            "std_frozen": std_stats,
            "readings": readings,
            "secondary": secondary,
        }
        conf_note = {}
        for s in rr.STEP_ORDER:
            conf_n = sum(1 for r in rows if r.window == "确认" and r.covered[s])
            if conf_n > 0:
                se = rr.SIGMA_D_ANCHOR / (conf_n**0.5)
                conf_note[s] = {
                    "confirmation_reading_n": conf_n,
                    "sigma_d_anchor": rr.SIGMA_D_ANCHOR,
                    "mde80_if_confirmed_read": rr.MDE80_K * se,
                    "note": "log-loss 域功效注记（σ_d=E-40 同族实测锚）；确认窗实际未消费（gate 纪律）",
                }
        results["slices"][name]["power_note"] = conf_note
        for s, note in conf_note.items():
            say(
                f"  功效注记 {s}|{name}：确认窗读数样本 n={note['confirmation_reading_n']}"
                f" σ_d={rr.SIGMA_D_ANCHOR} ⇒ MDE₈₀≈{note['mde80_if_confirmed_read']:.6f}（log-loss 域）"
            )
    pvals = {
        f"{step}|{name}": results["slices"][name]["readings"][f"{step}|{name}|main"]["primary"]["p_t"]
        for name in slices
        for step in rr.STEP_ORDER
        if f"{step}|{name}|main" in results["slices"][name]["readings"]
    }
    family_m = rr.M1_FAMILY - len(dropped_cells)
    adj = rra.bh_adjust(pvals, m=family_m) if pvals else {}
    survivors = sorted(k for k, v in adj.items() if v < rr.ALPHA)
    results["bh"] = {
        "family": (
            f"m₁={rr.STEP_ORDER}×{list(rr.SLICES)}={rr.M1_FAMILY} 写死（prereg §2/头注 §8）；"
            f"门槛/开发窗供给剔除 {len(dropped_cells)} 细胞移出族（不消耗 BH 自由度）"
            f"→ 有效分母 m={family_m}"
        ),
        "pvals": pvals,
        "adj": adj,
        "effective_m": family_m,
        "alpha_one_sided": rr.ALPHA,
    }
    results["gate"] = {
        "pass": bool(survivors),
        "survivors": survivors,
        "rule": "验证窗 BH 校正后单侧 p<0.05 存在存活（prereg §4 方向 A：存活→确认窗一次消费）",
    }
    say(f"== BH（验证窗族，有效 m={family_m}，α=0.05 单侧）==")
    for k, v in sorted(pvals.items(), key=lambda kv: kv[1]):
        say(f"  {k}: p={v:.4g} → adj={adj[k]:.4g}{'  ← 存活' if adj[k] < rr.ALPHA else ''}")
    say(f"== GATE：{'PASS' if survivors else 'FAIL'}（存活：{survivors or '无'}）==")
    if not survivors:
        say("== 确认窗不消费（holdout 纪律：门条件未满足，确认窗保持密封）==")
    return results


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage", choices=("selftest", "validation", "confirmation"), required=True
    )
    parser.add_argument("--corpus", default=os.environ.get("GOALX_CORPUS", str(brf.CORPUS_DEFAULT)))
    parser.add_argument("--research", default=str(brf.RESEARCH_DEFAULT))
    parser.add_argument("--main", default=str(brf.MAIN_DEFAULT))
    parser.add_argument("--bronze-jc", default=str(brf.BRONZE_JC_DEFAULT))
    parser.add_argument("--bronze-srct", default=str(brf.BRONZE_SRCT_DEFAULT))
    args = parser.parse_args()
    corpus = Path(args.corpus)
    for attr, _label in INPUT_LABELS:
        p = Path(getattr(args, attr))
        if not p.exists():
            raise SystemExit(f"输入缺文件：{attr}={p}（快照/bronze/corpus 就位后再跑）")
    frozen = load_frozen()
    lines: list[str] = []
    say = lines.append
    say(
        f"=== E-70 原预注册实验恢复复跑 · stage={args.stage} · "
        f"{datetime.now(tz=rr.BEIJING).isoformat(timespec='seconds')} ==="
    )
    say(f"数据面：corpus={corpus} research={args.research} main={args.main}")
    say(
        "锚=桥 tier1/2/4∧PIT∧守卫（≤75min）；读数样本=锚∧该步新增特征双侧覆盖∧"
        "embargo 幸存；①τ/std=11-17 冻结件（A2）②=重建面首次 CV（A3）"
    )
    digests = input_digests(args)
    say("输入 digest（A6；corpus 主键=消费投影哈希 sha256_projection，F2 批修）：")
    for label, d in digests.items():
        sha = d.get("sha256") or d.get("sha256_projection")
        say(f"  {label}: size={d['size_bytes']} sha256={sha[:16]}…")
    slices, audit = build_slices_restore(
        Path(args.corpus), args.research, args.main, args.bronze_jc, args.bronze_srct
    )
    REPORTS.mkdir(exist_ok=True)
    if args.stage == "selftest":
        say("selftest：面钉断言（A5）+冻结件钉值（已过 load_frozen）+②拟合机械冒烟")
        say("F2 机制断言（corpus 消费投影 digest——/tmp 小 fixture，不触真库）：")
        digest_projection_mechanism_selftest(say)
        assert_pin_face(audit)
        say("PIN_FACE 逐位过（三窗×三切片+universe+锚宇宙=11b 重建面读数）")
        scan = audit["season_key_mislabel_scan"]
        say(
            f"F1② 季键自查：本域命中 {scan['hits_gb_domain']}"
            f"（历史账=11：2022-23 英冠揭幕轮 sid 2222070-2222080 错标 '2021-22'，"
            "不改读数）；全联赛命中 "
            f"{scan['hits_all_leagues']}（源口径常年约定——按季键切窗读数的受染"
            "候选波及面警示）"
        )
        assert_embargo_boundaries_in_gap(audit)
        say("F1① 边界空窗断言过：embargo 边界落 GB 域赛程空窗（夏休）内")
        name = "英伦合并"
        dev = [r for r in slices[name] if r.window == "搜索"]
        for step in rr.STEP_ORDER:
            covered = sum(1 for r in dev if r.covered[step])
            say(f"  {step} 搜索窗可派生 {covered} 场（embargo 后 run 面口径）")
        feats = rr.STEP_FEATURES["②"]
        head = dev[:300]
        std = fra.Standardizer.fit(head, feats)
        theta = rra.fit_theta(head, std, feats, 0.1, "main")
        probs = rra.predict_probs(head[:5], std, feats, theta, "main")
        sums = [sum(p) for p in probs.values()]
        assert len(theta) == len(feats) * 2 and all(abs(s - 1.0) < 1e-9 for s in sums)
        say(
            f"  ② 拟合机械冒烟：θ 维={len(theta)}（{len(feats)} 特征×2）、"
            f"概率和={sums[0]:.12f}——可执行（无读数产出，holdout 纪律）"
        )
        say("selftest ok：面装配+11b 面钉+冻结件钉值+E-40 拟合器机械运转")
        SELFTEST_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print("\n".join(lines))
        return
    if args.stage == "validation":
        if RESULTS_CONF.exists():
            prior = json.loads(RESULTS_CONF.read_text(encoding="utf-8"))
            if prior.get("consumed"):
                raise SystemExit(
                    "确认窗已消费——重跑 validation=违约（L-19；holdout 已终局，"
                    "如需另开周期先归档本周期产物）"
                )
        assert_pin_face(audit)
        results = stage_validation_restore(slices, audit, frozen, say)
        results["input_digests"] = digests
        RESULTS_VAL.write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        say(f"验证窗读数已落账（读前落账：确认窗消费以此为前提）：{RESULTS_VAL.name}")
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    else:
        if not RESULTS_VAL.exists():
            raise SystemExit("缺 validation 产物——确认窗消费必须以先行落账为前提（holdout 纪律）")
        validation = json.loads(RESULTS_VAL.read_text(encoding="utf-8"))
        # A6 输入级血缘：digest 漂移即拒绝消费（corpus/bronze 活库演进防线）；
        # F5 批修 fail-loud——prior 缺任一已知标签/血缘键即 SystemExit（不静默跳过）
        prior_digests = validation.get("input_digests", {})
        for label, d in digests.items():
            prior_entry = prior_digests.get(label)
            if not isinstance(prior_entry, dict):
                raise SystemExit(
                    f"prior input_digests 缺标签 {label}——血缘不可证（F5 fail-loud），拒绝消费"
                )
            for key in (k for k in d if k.startswith("sha256")):
                want = prior_entry.get(key)
                if want is None:
                    raise SystemExit(
                        f"prior input_digests[{label}] 缺血缘键 {key}——键不全"
                        "（F5 fail-loud），拒绝消费"
                    )
                if want != d[key]:
                    raise SystemExit(
                        f"输入 digest 漂移：{label}.{key} validation={str(want)[:16]}…"
                        f" 本刻={str(d[key])[:16]}…——两段式血缘断裂，拒绝消费"
                        "（重跑 validation 另开周期）"
                    )
        # F4 面行级血缘：validation 落账的规范序面行 sha256 须与本刻重建面逐位一致
        prior_face = validation.get("face_rows_digest")
        if not isinstance(prior_face, dict):
            raise SystemExit(
                "validation 产物缺 face_rows_digest（F4 批修后新周期必备）——"
                "面行血缘不可证，拒绝消费"
            )
        for name, rows in slices.items():
            want = prior_face.get(name, {}).get("sha256")
            got = face_rows_sha256(rows)
            if want is None or want != got:
                raise SystemExit(
                    f"面行 digest 漂移：{name} validation={str(want)[:16] if want else '缺'}…"
                    f" 本刻={got[:16]}…——面行级血缘断裂，拒绝消费（重跑 validation 另开周期）"
                )
        results = rr.stage_confirmation(slices, validation, say)
        # A7 备案：原函数 FAIL 分支 reason 字符串写死「供给剔除后无读数」
        # （11-17 实况）——本跑实况=读数存在而 BH 零存活，按实况改写（密封
        # 事实本身不变：consumed=False、确认窗零读数）
        if not results.get("consumed"):
            cells = []
            for key in sorted(validation["bh"]["pvals"]):
                step, name = key.split("|")
                n_read = validation["slices"][name]["readings"][f"{key}|main"]["primary"]["n"]
                cells.append(f"{key} n={n_read}")
            results["reason"] = (
                "gate FAIL（验证窗 BH 零存活：实际读数细胞 "
                + "、".join(cells)
                + "；门槛剔除 4 细胞移出族不消耗 BH 自由度）——确认窗密封"
            )
        results["input_digests_confirmation"] = digests
        RESULTS_CONF.write_text(
            json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        with RAW_OUT.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
