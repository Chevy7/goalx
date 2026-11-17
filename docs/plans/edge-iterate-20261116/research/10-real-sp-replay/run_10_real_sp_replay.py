#!/usr/bin/env python3
"""票 10 · 真实 SP 历史支付回放执行（prereg-04 冻结件执行，2026-11-17）。

规格=冻结预注册 ``docs/plans/edge-iterate-20261116/prereg/04-real-sp-replay.md``
（冻结戳 b1aba815；唯一规格来源，一读不回头）。prereg 字面逐条执行；prereg
未钉死处的实现层约定逐条备案于本头（E-67 头注先例，先于 run 冻结；2026-11-17
人裁问询无应答，按推荐项采纳）：

- **C1 主臂 p̂ 与三向映射**：E-56 存活候选=票 33 臂 (i)（z2=jc_p_static，
  修正后金值 Δ_(i)=+0.046571）——p̂=该臂 step2 二值预测 P(胜|非平)，由
  冻结管线**扩面重放**产出（C2）；三向 ``p=(p̂(1−q_d), q_d, (1−p̂)(1−q_d))``，
  q_d=SP 停售末笔三向简单归一（与面去水同式）——平格市场价、胜/负格模型
  条件价，零新增模型自由度。平格 EV 构造性 <0（q_d·o_d=1/Σ(1/o)<1）。
- **C2 窗行集**：载体面=s1_ah∩s2_hhad 联接全集【**不剔平局结果行**】——
  票 33 s3 构造按结果剔了 5,586 行平局结局行，按结果剔行在投注回放=前视
  （平局结局恰是胜/负注的输注位；DC fail-loud 兜底）。训练流仍剔平局
  （y 冻结语义：扩面管线拟合窗=非平行子集），预测覆盖全窗。**身份门**：
  扩面管线在冻结面行上的 step1/step2 逐场 LL 逐位==票 33 再制
  ``readout_arm_i.parquet``（扩面模型=冻结候选模型的逐位证明，fail-loud）。
  tier1/2/4（E-56 读数面同滤）。
- **C3 DC 对照 p**：DC 周重估 per 联赛工件 ``predict().hhad(jc_line)``（
  I-05 A 臂同款确定性路径：week=match_week_key、cutoff=周内最早 kickoff、
  训练面< cutoff、min_pool=100）；ma08 run1（38,119 行）作 **DC 身份锚**
  （label+count+逐行内容 sha 钉死随账）。
- **C4 DC 对照结构=单注**（每窗场 DC max-EV 格 2 元、无 EV 门）：prereg
  −11%~−13% 带=单市场抽水带；若 DC 走主臂机械配腿结构，模型=市场时构造性
  落合并抽水 ≈1/(v_hhad·v_had)−1≈−21.5% 必越带（配腿再加一层 had 抽水）
  ——校准臂取单注结构使带检可判，主臂结构逐字保留 prereg（配腿+EV≥3% 门）。
- **C5 配腿细则**：候选=与主腿**同北京开球日**（过关两腿同期池的最小确定
  结构）、非同场、决策时点（=主腿停售 as_of）**仍在售**（had 末笔时刻
  ≥ 决策时点且存在 ≤ 决策时点的 had 三价）的 JC 场；选择与定价同一快照=
  决策时点末笔 had 三价简单归一的最大格及其原始价（PIT 单快照；「收盘
  隐含概率」读作决策时点末笔，选择不用后视收盘价）。并列决胜=归一概率
  大者，再并列取 (match_id, 格序 h<d<a) 字典序最小。无候选 ⇒ 该主腿结构
  出局计数。配腿结算=配腿场官方比分 1X2。
- **C6 期级税**：期=(主腿销售日, parlay2)；同人同期同游戏合并、奖金>1 万
  全额 20%（E-22/税务墙口径）——2 元整注构造性不触发（账面如实报触发数），
  机制在链。
- **C7 Bootstrap**：周簇（主腿**开球周**=结果同周聚类；决策时点同周占绝多数，跨越 ISO 周界的销售日按开球周归簇）percentile 95% CI B=10,000、
  seed=20261117（prereg 未钉实现；E-67 同款实现，先于 run 冻结）；注级
  CI 伴随双报。
- **C8 注入**：δ∈{0,1,2,3%}×500 模拟/档；主腿真概率 p*=(1+δ)/o_sel（clip
  ≤1）、配腿按市场概率 q_pair 结算；选择=真实臂同一选择（模型 EV 驱动，
  不随模拟变——注入只改结算真概率，模型 EV 驱动的选择在真概率下不变）；判读支路逐字计数（power=支(i)占比；δ=0 档=false-positive
  率）。模拟 seed=BOOT_SEED+1000+sim 序（确定性）。
- **C9 诊断 ΔLL**：窗内非平行实现结局 LL(模型 p̂) vs LL(jc_p_static)
  （E-56 自谱系读数的窗内版，配对单检，H1: 均值>0=模型更优）；6 格（线组
  {−1,+1,|线|≥2}×era 两段），BH(6)——**只诊断不进门**（prereg「ΔLL/BH
  同步只作诊断」的读法）。

阶段：``rebuild``（票 33 确定性重放+四 digest+读数全量对锚）→ ``window``
（扩面+SP 面+窗冻结）→ ``dc``（DC 周重估工件，长跑）→ ``replay``（DC
fail-loud 先行→主臂→伴随臂→注入→读数一读落账）→ ``report``。读数 JSON
存在即拒跑（一读不回头）；面/工件幂等可重建（digest 门钉身份）。

**修订 1（草案，2026-11-17，未生效待人裁）**：首跑 DC fail-loud 带外停跑
（DC 单注周簇 −8.99% [−10.84%, −7.09%] 不在 −11%~−13% 带）；停跑诊断=链
无 bug——同链市场臂（p=q、max-q 格、同结算/SP 机器）落 −9.84%（与 DC 差
+0.85pp≈1.8 万注噪声内），根因=窗内 JC 收盘平格系统性超定价（实证 0.2280
< 隐含 0.2433）→ 热门选择抽「平格补贴」≈+2.0pp（平价 −11.84%〔窗 booksum
1.134〕），带前提（模型≈市场 ⇒ 落平价抽水带）忽略选择-补贴交互。修订=
``--dc-gate amended``（默认 ``frozen``=prereg 字面带不动）：门改为
|DC − 市场臂| ≤ 1.5pp 且两臂落 (−13%, −6%) 绝对包络；市场臂随读数落账作
校准锚。**修订模式在人裁前不得跑主读数**（一读不回头红线）。
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import importlib.util
import json
import math
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

# 研究票：docs/ 下脚本不入产品 lint（pyproject ruff exclude=docs）
import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy.stats import t as t_dist

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[4]
sys.path.insert(0, str(REPO / "apps" / "backend" / "src"))

# 先定研究库环境再 import 票 33（其模块级 RESEARCH_DB 在 import 时求值）
RESEARCH_DB = Path(
    os.environ.get("GOALX_RESEARCH_DB") or REPO / "data" / "goalx-research.db"
)
os.environ.setdefault("GOALX_RESEARCH_DB", str(RESEARCH_DB))

from goalx_backend.data import jc_hhad_features as jcf  # noqa: E402
from goalx_backend.data import jc_hhad_gold as jcg  # noqa: E402
from goalx_backend.data.corpus_store import CorpusStore  # noqa: E402
from goalx_backend.evaluation import hhad_replay as hr  # noqa: E402
from goalx_backend.evaluation.backtest import match_week_key  # noqa: E402
from goalx_backend.evaluation.metrics import diebold_mariano  # noqa: E402
from goalx_backend.evaluation.multiple_testing import bh_adjusted_p  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
CORPUS_ROOT = Path.home() / "goalx-data"
CORPUS_DUCK = CORPUS_ROOT / "duckdb" / "corpus.duckdb"
MA08_DB = (
    REPO / ".scratch" / "method-audit-20261114" / "run-artifacts"
    / "goalx-research-ma08.db"
)
FM_REPORTS = REPO / "docs" / "plans" / "feature-mining-20261115" / "reports"
FM33_READINGS = FM_REPORTS / "33-e56-carrier-readings.json"
FM33_ARTIFACTS = (
    REPO / ".scratch" / "feature-mining-20261115" / "reports" / "33-artifacts"
)
FM33_FACES_AUDIT = (
    REPO / ".scratch" / "feature-mining-20261115" / "reports" / "33-faces-audit.json"
)
REPORTS = REPO / "docs" / "plans" / "edge-iterate-20261116" / "reports"
BOARD = REPO / ".scratch" / "edge-iterate-20261116"
ARTIFACTS = BOARD / "reports" / "10-artifacts"
REBUILD_AUDIT = REPORTS / "10-rebuild-audit.json"
WINDOW_FREEZE = REPORTS / "10-window-freeze.json"
READINGS_JSON = REPORTS / "10-readings.json"
REPORT_MD = REPORTS / "10-real-sp-replay.md"

#: prereg/约定冻结常数
EV_GATE = 0.03  # prereg §3：整票税前 EV ≥ +3% 单门
STAKE = 2.0  # prereg §3：2 元整注
VIG_BAND = (-0.13, -0.11)  # prereg §4：DC fail-loud 带
BOOT_SEED = 20261117  # C7
BOOT_B = 10_000  # C7
TAX_THRESHOLD = 10_000.0  # C6
TAX_RATE = 0.20  # C6
INJECT_DELTAS = (0.0, 0.01, 0.02, 0.03)  # prereg §5
INJECT_SIMS = 500  # prereg §5
TIERS = ("tier1", "tier2", "tier4")  # E-56 读数面同滤
SP_FACE_DIGEST_GOLDEN = "22b9cc29c71d10e0"  # jc_hhad_gold 同源（I-03/E-67 金值）
MA08_RUN_LABEL = "ma08-dc-era-control"
MA08_RUN_ROWS = 38_119  # prereg §0 字面
#: ma08 run1 内容金值（首跑实测钉值——count+内容双门，correctness F5）
MA08_CONTENT_SHA = "5c8c195e3020d479"
_HAD_CELLS = ("h", "d", "a")
#: 修订 1 草案门常数（头注；人裁前不得用于消费主读数）
AMENDED_MAX_DRIFT = 0.015  # |DC − 市场锚臂| 容差（pp）
AMENDED_ENVELOPE = (-0.13, -0.06)  # 两臂绝对包络（含平格补贴 ≈+2pp）
_ERA_SEASON = "2023-24"  # era 分段界（票 23 ERA_SEASON 同值；格名=hhad_replay LINEAGE_ERAS）


def sayln(line: str = "") -> None:
    print(line, flush=True)


def now_iso() -> str:
    return datetime.now(tz=BEIJING).isoformat(timespec="seconds")


def sha16(payload: str) -> str:
    return hashlib.sha256(payload.encode()).hexdigest()[:16]


def write_parquet(rows: list[dict[str, Any]], path: Path) -> None:
    if not rows:
        raise RuntimeError(f"空面拒写 parquet：{path}")
    cols = list(rows[0])
    table = pa.table({c: pa.array([r.get(c) for r in rows]) for c in cols})
    pq.write_table(table, path)


def read_parquet(path: Path) -> list[dict[str, Any]]:
    return pq.read_table(path).to_pylist()


def bj_day_key(ms: int) -> str:
    """绝对 ms → 北京墙钟日（ISO 日期串）。"""
    return datetime.fromtimestamp(ms / 1000, tz=BEIJING).date().isoformat()


# --------------------------------------------------------------- 冻结件载入


def _load_script(rel: str, name: str) -> Any:
    path = REPO / "docs" / "plans" / "feature-mining-20261115" / "research" / rel
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_e56() -> Any:
    return _load_script("23-e56-replay/run_e56_replay.py", "run_e56_replay_10")


def _load_e33() -> Any:
    return _load_script("33-e56-carrier/run_e56_carrier.py", "run_e56_carrier_10")


# --------------------------------------------------------------- stage: rebuild


def gate_bridge() -> dict[str, Any]:
    """桥 15 金值对账（常设研究库；票 23 BRIDGE_GOLDEN 字面）。"""
    e56 = _load_e56()
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    try:
        total = int(conn.execute("SELECT COUNT(*) FROM jc_srct_identity").fetchone()[0])
        linked = int(
            conn.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE status='linked'"
            ).fetchone()[0]
        )
        ambiguous = int(
            conn.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE status='ambiguous'"
            ).fetchone()[0]
        )
        mismatch = int(
            conn.execute(
                "SELECT COUNT(*) FROM jc_srct_identity WHERE score_check='mismatch'"
            ).fetchone()[0]
        )
        tiers = dict(
            conn.execute(
                "SELECT tier, COUNT(*) FROM jc_srct_identity"
                " WHERE status='linked' GROUP BY tier"
            ).fetchall()
        )
        causes = dict(
            conn.execute(
                "SELECT cause, COUNT(*) FROM jc_srct_identity"
                " WHERE status='miss' AND cause IS NOT NULL GROUP BY cause"
            ).fetchall()
        )
    finally:
        conn.close()
    obs = {
        "total": total, "linked": linked, "ambiguous": ambiguous,
        "miss": total - linked - ambiguous, "mismatch": mismatch,
        "aligned_rate": round(linked / total, 4),
        "tier1_share": round(tiers.get("tier1", 0) / linked, 4),
        **{t: tiers.get(t, 0) for t in ("tier1", "tier2", "tier3", "tier4")},
        **{
            c: causes.get(c, 0)
            for c in ("league_absent", "league_day_empty", "name_unresolved")
        },
    }
    bad = {k: (obs[k], v) for k, v in e56.BRIDGE_GOLDEN.items() if obs.get(k) != v}
    if bad:
        raise RuntimeError(f"[STOP] 桥金值不复现（常设库）：{bad}")
    sayln(f"[rebuild] 桥 15 金值逐位复现 ✓（linked {linked}/{total}）")
    return obs


def _arm_readings_equal(regen: dict[str, Any], tracked: dict[str, Any]) -> list[str]:
    """再制臂读数 vs tracked 读数的统计字段全量比对（时间戳除外）。"""
    diffs: list[str] = []
    for arm in ("replication", "arm_i", "arm_ii", "arm_iii"):
        a, b = regen[arm], tracked["arms"][arm]
        for k in ("n", "n_face", "warmup_n"):
            if a.get(k) != b.get(k):
                diffs.append(f"{arm}.{k}: {a.get(k)} != {b.get(k)}")
        pa, pb = a["primary"], b["primary"]
        for k in ("mean", "se", "t", "p_t", "dm", "p_dm"):
            if pa.get(k) != pb.get(k):
                diffs.append(f"{arm}.primary.{k}: {pa.get(k)} != {pb.get(k)}")
    return diffs


def stage_rebuild() -> None:
    """票 33 确定性重放：faces（四 digest 门内置）+ 四臂读数对锚。"""
    e56 = _load_e56()
    e33 = _load_e33()
    ecl = e33.ecl
    bridge_obs = gate_bridge()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    t0 = time.time()
    try:
        e33.stage_faces(duck)  # 门③四 digest 内置（ecl.GOLDEN_DIGESTS 对锚）
        carrier = read_parquet(FM33_ARTIFACTS / "s3_hhad_carrier.parquet")
        rows = e56._tier_filter(carrier, include_tier3=False)
        sayln(f"[rebuild] 主判面 tier1/2/4 {len(rows)} 行（全量 {len(carrier)}）")
        runs: dict[str, dict[str, Any]] = {}
        specs = {
            "replication": ecl.Z2_ORIG,
            "arm_i": ecl.ARM_I_Z2,
            "arm_ii": ecl.ARM_II_Z2,
            "arm_iii": ecl.ARM_III_Z2,
        }
        for name, z2 in specs.items():
            t1 = time.time()
            runs[name] = e33._run_arm(name, rows, z2)
            rd = runs[name]["reading"]
            sayln(
                f"[rebuild] 臂 {name}: n={rd['n']}"
                f" Δ={rd['primary']['mean']:+.9f}（{time.time() - t1:.0f}s）"
            )
        ecl.assert_step1_alignment({k: runs[k]["run"] for k in runs})
        sayln("[rebuild] 对齐门：四臂 step1 逐场 LL 逐位相等 ✓")
        ecl.replication_gate(
            runs["replication"]["reading"]["primary"],
            runs["replication"]["reading"]["n"],
        )
        sayln("[rebuild] 复制门：复制臂逐位复现票 23 修正后金值 ✓")
        tracked = json.loads(FM33_READINGS.read_text(encoding="utf-8"))
        diffs = _arm_readings_equal({k: runs[k]["reading"] for k in runs}, tracked)
        if diffs:
            raise RuntimeError(f"[STOP] 再制臂读数与 tracked 金值不符：{diffs}")
        sayln("[rebuild] 四臂读数对 tracked 33-e56-carrier-readings.json 全量复现 ✓")
    finally:
        duck.close()
    # 门②（book_close_alignment 8,470,926 行）不可对账：票 05 面未随常设库
    # 物化（0 行）且无下游面消费——E-67 F4 注记同构，本票以桥 15 金值+面
    # 四 digest+复制门+四臂读数全量对锚替代（如实披露，不静默）。
    audit = {
        "built_at": now_iso(),
        "stage": "rebuild",
        "script_sha256_16": sha16((HERE / "run_10_real_sp_replay.py").read_text()),
        "research_db": str(RESEARCH_DB),
        "corpus_duck": str(CORPUS_DUCK),
        "bridge_gate": bridge_obs,
        "gate2_disclosure": (
            "票 33 门② book_close_alignment(8,470,926) 不在对账面：常设库该表"
            " 0 行（票 05 面未物化），无下游面消费；替代=桥 15 金值+面四 digest"
            "+复制门+四臂读数全量对锚（E-67 F4 先例）"
        ),
        "faces_digests": json.loads(FM33_FACES_AUDIT.read_text(encoding="utf-8"))[
            "digests"
        ],
        "arms_all_match_tracked": True,
        "elapsed_s": round(time.time() - t0, 1),
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    REBUILD_AUDIT.write_text(
        json.dumps(audit, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    sayln(f"[rebuild] 工件身份审计落账 {REBUILD_AUDIT.name}（{time.time() - t0:.0f}s）")


# --------------------------------------------------------------- stage: window


def _build_legs_extended(
    s1_ah_rows: list[dict[str, Any]], s2_hhad_rows: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], int, int]:
    """扩面腿构造=票 33 ``_build_hhad_leg`` 逐字+tier1/2/4 预滤（冻结臂跑在
    tier 滤后面上），唯一差异=平局结果行不剔（outcome=None 哨兵：永不入
    训练流，仅入预测面）。返回 (rows, push_kept, tier3_excluded)。"""
    ah_by_sid = {r["sid"]: r for r in s1_ah_rows}
    rows: list[dict[str, Any]] = []
    push_kept = 0
    tier_out = 0
    for s2 in s2_hhad_rows:
        s1 = ah_by_sid.get(s2["sid"])
        if s1 is None:
            continue
        if str(s2["tier"]) not in TIERS:  # 冻结臂面=tier1/2/4（票 33 主判面）
            tier_out += 1
            continue
        if s2["outcome"] == 1:  # 平局结果行：保留（C2），标记不入训练
            push_kept += 1
            outcome: int | None = None
        else:
            outcome = 1 if s2["outcome"] == 0 else 0
        row = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"],
            "kickoff_ms": s1["kickoff_ms"],
            "outcome": outcome,
            "q_side": s1["q_side"],
        }
        for f in (
            "l_slope_1", "l_slope_2", "l_slope_3", "l_tv_1", "l_tv_2", "l_tv_3",
            "l_turn_1", "l_turn_2", "l_turn_3", "dens_centroid", "dens_iqr",
        ):
            row[f"z1_{f}"] = s1[f]
        for f in ("line_migrations", "dw_h", "dw_a"):
            row[f"z2_{f}"] = s2[f]
        rows.append(row)
    return rows, push_kept, tier_out


def run_steps_extended(
    e56: Any,
    ecl: Any,
    rows_ext: list[dict[str, Any]],
    frozen_start_ms: int,
) -> dict[str, Any]:
    """扩面管线（C2）：冻结 28 日网格+非平行训练流，预测覆盖全窗。

    与冻结 run_steps 的唯一差异=训练/标准化样本剔除平局结果行（y=None），
    网格锚=冻结面起点（保证非平行段的段界与训练集逐位同冻结 run——身份门
    在调用方比对）。τ=force 0.05（票 33 臂口径）。
    """
    rows2 = sorted(rows_ext, key=lambda r: (int(r["kickoff_ms"]), str(r["sid"])))
    k = np.array([int(r["kickoff_ms"]) for r in rows2], dtype=np.int64)
    nonpush = np.array([r["outcome"] is not None for r in rows2])
    y_full = np.array(
        [-1 if r["outcome"] is None else int(r["outcome"]) for r in rows2],
        dtype=np.int64,
    )
    q = e56._q_matrix(rows2, ("q_side",))
    dev_mask = (k < e56.DEV_END_MS) & nonpush
    cuts_all = e56.osq.monthly_cut_points(frozen_start_ms, int(k[-1]))
    warmup_end = cuts_all[0] + e56.STEP_MS
    steps = [ecl.Z1_BLOCK, ecl.Z1_BLOCK + ecl.ARM_I_Z2]
    tau = ecl.FORCE_TAU
    probs: list[np.ndarray] = [q]
    lls = [np.full(len(rows2), np.nan)]  # 步 0 占位（身份门只用 step1/step2）
    for feats in steps:
        dev_rows = [rows2[i] for i in np.nonzero(dev_mask)[0]]
        std = e56.osq.Standardizer.fit(dev_rows, feats)
        z = e56.osq.design_matrix(rows2, std, feats)
        p_rows = np.full(len(rows2), np.nan)
        ll = np.full(len(rows2), np.nan)
        for c in cuts_all:
            hi = bisect.bisect_left(k, c)
            hi2 = bisect.bisect_left(k, min(c + e56.STEP_MS, int(k[-1]) + 1))
            if hi == 0 or hi >= hi2:
                continue
            tr = np.nonzero(nonpush[:hi])[0]  # 训练流=非平行（冻结语义）
            theta, ok = e56.osq.fit_map_binary(q[tr, 0], z[tr], y_full[tr], tau)
            if not ok:
                raise RuntimeError(
                    f"扩面 binary MAP 未收敛（seg={c} n={len(tr)} tau={tau}）"
                )
            p = e56.osq.probs_binary(q[hi:hi2, 0], z[hi:hi2], theta)
            p_rows[hi:hi2] = p
            picked = np.where(y_full[hi:hi2] == 1, p, 1.0 - p)
            seg_ll = -np.log(np.clip(picked, 1e-12, None))
            ll[hi:hi2] = np.where(nonpush[hi:hi2], seg_ll, np.nan)
        assert not np.isnan(p_rows[k >= warmup_end]).any(), "扩面网格覆盖异常"
        probs.append(p_rows)
        lls.append(ll)
    return {
        "rows": rows2, "k": k, "y": y_full, "nonpush": nonpush,
        "probs": probs, "lls": lls, "warmup_end": warmup_end,
    }


def _identity_gate(ext: dict[str, Any], readout_arm_i: list[dict[str, Any]]) -> None:
    """身份门（C2）：扩面管线非平行 step1/step2 LL 逐位==冻结再制 readout。"""
    nonpush_idx = np.nonzero(ext["nonpush"])[0]
    if len(nonpush_idx) != len(readout_arm_i):
        raise RuntimeError(
            f"身份门行数不符：扩面非平行 {len(nonpush_idx)} != readout"
            f" {len(readout_arm_i)}"
        )
    ll1 = ext["lls"][1][nonpush_idx]
    ll2 = ext["lls"][2][nonpush_idx]
    ref1 = np.array(
        [np.nan if r["ll_prev"] is None else float(r["ll_prev"]) for r in readout_arm_i]
    )
    ref2 = np.array(
        [np.nan if r["ll_new"] is None else float(r["ll_new"]) for r in readout_arm_i]
    )
    sids_a = [str(ext["rows"][i]["sid"]) for i in nonpush_idx]
    sids_b = [str(r["sid"]) for r in readout_arm_i]
    if sids_a != sids_b:
        raise RuntimeError("身份门行序（sid 序列）与 readout 不一致")
    for name, a, b in (("step1", ll1, ref1), ("step2", ll2, ref2)):
        if a.shape != b.shape or not bool(np.array_equal(a, b, equal_nan=True)):
            n_bad = int(np.sum(~(np.isnan(a) & np.isnan(b) | ~np.isnan(a) & (a == b))))
            raise RuntimeError(
                f"身份门：扩面 {name} LL 与冻结再制不逐位相等（{n_bad} 行漂移）"
            )
    sayln("[window] 身份门：扩面管线 step1/step2 LL 逐位==冻结臂 (i) 再制 ✓")


def _build_sp_face(
    duck: duckdb.DuckDBPyConnection,
) -> tuple[list[dict[str, Any]], dict[str, int]]:
    """SP 面（jc_hhad_gold 同源装配+原始停售三价保留）。"""
    face, mid_of_sid, audit = jcf.build_jc_hhad_face_full(duck, RESEARCH_DB)
    digest = jcf.face_digest(face)
    if digest != SP_FACE_DIGEST_GOLDEN:
        raise RuntimeError(f"SP 面 digest 不复现金值：{digest} != {SP_FACE_DIGEST_GOLDEN}")
    sayln(f"[window] SP 面 digest 复现 {digest}（{len(face)} 行）✓")
    # 原始末笔三价：同选行（资格过滤+末笔）直接取（jcf 私有件=单一事实源）
    ticks_by_mid = jcf.load_hhad_ticks(duck)
    kickoffs = jcf.load_kickoffs(duck)
    store = CorpusStore(CORPUS_ROOT)
    try:
        single_flags = jcg.load_single_flags(store)
    finally:
        store.close()
    rows: list[dict[str, Any]] = []
    for sid in sorted(face):
        close = face[sid]
        mid = mid_of_sid[sid]
        valid = sorted(
            (
                t
                for t in (
                    jcf._qualifying(tk, kickoffs[sid])
                    for tk in ticks_by_mid.get(mid, [])
                )
                if t is not None
            ),
            key=lambda t: (t.t_ms, t.order),
        )
        last = valid[-1]
        if last.goal_line != close.line or last.t_ms != close.as_of_ms:
            raise RuntimeError(f"SP 末笔对不上 gold 面：sid={sid}")
        rows.append(
            {
                "sid": sid, "mid": mid,
                "o_h": float(last.odds_h), "o_d": float(last.odds_d),
                "o_a": float(last.odds_a),
                "line": close.line, "as_of_ms": close.as_of_ms,
                "kickoff_ms": kickoffs[sid],
                "q_h": close.qh, "q_d": close.qd, "q_a": close.qa,
                "jc_single": bool(single_flags.get(mid, False)),
            }
        )
    return rows, audit | {"sp_digest": digest}


def stage_window() -> None:
    """扩面载体面+SP 面+窗冻结（覆盖分域差先于 run 冻结——E-67 先例）。"""
    if WINDOW_FREEZE.exists():
        sayln(f"[window] {WINDOW_FREEZE.name} 已存在，幂等跳过（面可重建、冻结件一写）")
        return
    e56 = _load_e56()
    e33 = _load_e33()
    ecl = e33.ecl
    s1_rows = read_parquet(FM33_ARTIFACTS / "s1_ah.parquet")
    s2_rows = read_parquet(FM33_ARTIFACTS / "s2_hhad.parquet")
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        sp_rows, sp_audit = _build_sp_face(duck)
    finally:
        duck.close()
    # 扩面载体面（C2；tier1/2/4 预滤=冻结臂面口径）
    legs_ext, push_kept, n_tier_out = _build_legs_extended(s1_rows, s2_rows)
    carrier_ext = ecl.build_carrier_face(legs_ext, s2_rows)
    frozen_face = [
        r
        for r in read_parquet(FM33_ARTIFACTS / "s3_hhad_carrier.parquet")
        if str(r["tier"]) in TIERS
    ]
    frozen_start = min(int(r["kickoff_ms"]) for r in frozen_face)
    ext = run_steps_extended(e56, ecl, carrier_ext, frozen_start)
    _identity_gate(ext, read_parquet(FM33_ARTIFACTS / "readout_arm_i.parquet"))
    # 窗=扩面载体面（tier1/2/4）∩ SP 面（(sid, mid) 对键）
    sp_by_pair = {(r["sid"], r["mid"]): r for r in sp_rows}
    window: list[dict[str, Any]] = []
    n_no_sp = 0
    for row, y, p_hat in zip(ext["rows"], ext["y"], ext["probs"][2], strict=True):
        sp = sp_by_pair.get((str(row["sid"]), str(row["jc_match_id"])))
        if sp is None:
            n_no_sp += 1
            continue
        has_pred = not (isinstance(p_hat, float) and math.isnan(p_hat))
        window.append(
            {
                "sid": str(row["sid"]), "mid": str(row["jc_match_id"]),
                "tier": str(row["tier"]), "league": str(row["league"]),
                "season": str(row["season"]), "kickoff_ms": int(row["kickoff_ms"]),
                "is_push_result": bool(y < 0),
                "y": None if y < 0 else int(y),
                "p_hat": float(p_hat) if has_pred else None,
                "jc_p_static": float(row["jc_p_static"]),
                "jc_last_line": float(row["jc_last_line"]),
                **{c: sp[c] for c in (
                    "o_h", "o_d", "o_a", "line", "as_of_ms", "kickoff_ms",
                    "q_h", "q_d", "q_a", "jc_single",
                )},
            }
        )
    # 双 digest 钉死（窗身份；覆盖分域差随账）
    ext_digest = sha16(
        json.dumps(
            [
                {
                    "sid": r["sid"], "mid": r["mid"], "tier": r["tier"],
                    "kickoff_ms": r["kickoff_ms"], "is_push_result": r["is_push_result"],
                    "p_hat": r["p_hat"], "line": r["line"], "as_of_ms": r["as_of_ms"],
                }
                for r in sorted(window, key=lambda r: (r["sid"], r["mid"]))
            ],
            ensure_ascii=False, sort_keys=True,
        )
    )
    cov = {
        "carrier_ext_rows": len(carrier_ext),
        "push_result_rows_kept": push_kept,
        "tier3_excluded_rows": n_tier_out,
        "no_sp_rows": n_no_sp,
        "window_rows": len(window),
        "window_push_result_rows": sum(1 for r in window if r["is_push_result"]),
        "window_with_p_hat": sum(1 for r in window if r["p_hat"] is not None),
        "window_warmup_no_pred": sum(1 for r in window if r["p_hat"] is None),
        "window_jc_single": sum(1 for r in window if r["jc_single"]),
    }
    freeze = {
        "built_at": now_iso(),
        "stage": "window",
        "script_sha256_16": sha16((HERE / "run_10_real_sp_replay.py").read_text()),
        "window_digest": ext_digest,
        "sp_face_digest": sp_audit["sp_digest"],
        "window_rule": (
            "扩面载体面（s1_ah∩s2_hhad 全结局面、tier1/2/4）∩ SP 面"
            "（jc_hhad_gold 同源停售末笔，(sid,mid) 对键）"
        ),
        "coverage": cov,
        "sp_audit": sp_audit,
        "identity_gate": "扩面 step1/step2 LL 逐位==readout_arm_i 再制（已过）",
    }
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    write_parquet(window, ARTIFACTS / "window.parquet")
    REPORTS.mkdir(parents=True, exist_ok=True)
    WINDOW_FREEZE.write_text(
        json.dumps(freeze, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    sayln(f"[window] 窗冻结 {len(window)} 行 digest={ext_digest} → {WINDOW_FREEZE.name}")
    sayln(f"[window] 覆盖账={cov}")


# --------------------------------------------------------------- stage: dc


def _ma08_anchor() -> dict[str, Any]:
    """ma08 run1 身份锚：label/count/逐行内容 sha（C3）。"""
    conn = sqlite3.connect(f"file:{MA08_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        run = conn.execute(
            "SELECT id, label, status FROM backtest_runs WHERE label = ?",
            (MA08_RUN_LABEL,),
        ).fetchone()
        if run is None:
            raise RuntimeError(f"[STOP] ma08 身份锚缺席：{MA08_RUN_LABEL} 不在 {MA08_DB}")
        rows = conn.execute(
            "SELECT match_key, had_probs FROM backtest_predictions"
            " WHERE run_id = ? ORDER BY match_key",
            (int(run["id"]),),
        ).fetchall()
    finally:
        conn.close()
    payload = "\n".join(f"{r['match_key']}|{r['had_probs']}" for r in rows)
    return {
        "run_id": int(run["id"]), "label": MA08_RUN_LABEL,
        "status": str(run["status"]), "rows": len(rows),
        "rows_expected": MA08_RUN_ROWS,
        "content_sha256_16": sha16(payload),
        "db": str(MA08_DB),
    }


def stage_dc() -> None:
    """DC 周重估工件→窗行三向 p（I-05 A 臂同款周纪律；长跑）。"""
    out_path = ARTIFACTS / "dc_probs.parquet"
    # 幂等跳过=全部输出件在盘（parquet+双 audit）；audit 缺件=重拟合确定性
    # 重写（partial-failure 不死锁——correctness F1）
    if (
        out_path.exists()
        and (ARTIFACTS / "dc-audit.json").exists()
        and (REPORTS / "10-dc-audit.json").exists()
    ):
        sayln(f"[dc] {out_path.name}+双 audit 已存在，幂等跳过")
        return
    window = read_parquet(ARTIFACTS / "window.parquet")
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        cur = duck.execute(
            "SELECT sid, league, home, away, CAST(kickoff AS DATE) kick"
            " FROM match_features"
        )
        cols = [d[0] for d in duck.description]
        mf = {str(r[0]): dict(zip(cols, r, strict=True)) for r in cur.fetchall()}
        dc_pools = hr.load_dc_universe(duck)
    finally:
        duck.close()
    # 周分组（I-05 A 臂同款：match_week_key(北京日)；cutoff=周内最早日）
    weeks: dict[str, list[int]] = {}
    for i, r in enumerate(window):
        m = mf.get(str(r["sid"]))
        if m is None:
            continue
        weeks.setdefault(match_week_key(str(m["kick"])), []).append(i)
    preds: list[dict[str, Any]] = []
    audit = {
        "weeks": 0,
        "no_match_features": sum(1 for r in window if str(r["sid"]) not in mf),
        "league_thin": 0, "team_absent": 0, "predicted": 0,
    }
    t0 = time.time()
    for week_key in sorted(weeks):
        idxs = weeks[week_key]
        cutoff = min(str(mf[str(window[i]["sid"])]["kick"]) for i in idxs)
        dc_arts: dict[str, Any] = {}
        for lg in {str(mf[str(window[i]["sid"])]["league"]) for i in idxs}:
            pool = [tr for tr in dc_pools.get(lg, []) if tr.match_date < cutoff]
            if len(pool) < hr.MIN_DC_POOL:
                audit["league_thin"] += 1
                continue
            try:
                dc_arts[lg] = hr.fit_dc_model(pool, competition=lg, half_life_days=365.0)
            except ValueError:
                audit["league_thin"] += 1
        audit["weeks"] += 1
        for i in idxs:
            m = mf[str(window[i]["sid"])]
            art = dc_arts.get(str(m["league"]))
            if art is None:
                continue
            try:
                pa = art.predict(str(m["home"]), str(m["away"])).hhad(
                    float(window[i]["line"])
                )
            except (KeyError, ValueError):
                audit["team_absent"] += 1
                continue
            preds.append(
                {
                    "sid": str(window[i]["sid"]), "mid": str(window[i]["mid"]),
                    "p_h": float(pa["h"]), "p_d": float(pa["d"]),
                    "p_a": float(pa["a"]),
                }
            )
            audit["predicted"] += 1
        if audit["weeks"] % 50 == 0:
            sayln(
                f"[dc] {audit['weeks']} 周 done（predicted={audit['predicted']}"
                f" {time.time() - t0:.0f}s）"
            )
    anchor = _ma08_anchor()
    if anchor["rows"] != MA08_RUN_ROWS:
        raise RuntimeError(f"[STOP] ma08 身份锚行数漂移：{anchor['rows']} != {MA08_RUN_ROWS}")
    if anchor["content_sha256_16"] != MA08_CONTENT_SHA:
        raise RuntimeError(
            f"[STOP] ma08 身份锚内容 sha 漂移：{anchor['content_sha256_16']}"
            f" != {MA08_CONTENT_SHA}（冻结件被改写？）"
        )
    write_parquet(preds, out_path)
    dc_digest = sha16(
        "\n".join(
            f"{r['sid']}|{r['mid']}|{r['p_h']!r}|{r['p_d']!r}|{r['p_a']!r}"
            for r in sorted(preds, key=lambda r: (r["sid"], r["mid"]))
        )
    )
    sayln(
        f"[dc] DC 三向 {len(preds)} 行 → {out_path.name}；ma08 锚"
        f" {anchor['content_sha256_16']}（{anchor['rows']} 行）"
    )
    for target in (ARTIFACTS / "dc-audit.json", REPORTS / "10-dc-audit.json"):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(
                {
                    "built_at": now_iso(), "audit": audit, "ma08_anchor": anchor,
                    "dc_probs_digest": dc_digest,
                },
                ensure_ascii=False, indent=2, default=str,
            ),
            encoding="utf-8",
        )


# --------------------------------------------------------------- 回放链核心


def _settle_main(goals_h: int, goals_a: int, line: float, cell: str) -> bool:
    if not float(line).is_integer():
        raise AssertionError(f"非整数线拒结算（prereg §1）：{line}")
    margin = goals_h - goals_a + int(line)
    if cell == "h":
        return margin > 0
    if cell == "d":
        return margin == 0
    return margin < 0


def _settle_had(goals_h: int, goals_a: int, cell: str) -> bool:
    if cell == "h":
        return goals_h > goals_a
    if cell == "d":
        return goals_h == goals_a
    return goals_h < goals_a


def _load_had_candidates(
    duck: duckdb.DuckDBPyConnection,
) -> dict[str, list[tuple[int, int, float, float, float]]]:
    """银层 had 事件 → mid 行袋（(t, order) 升序；三价全有效行）。"""
    out: dict[str, list[tuple[int, int, float, float, float]]] = {}
    cur = duck.execute(
        """
        SELECT match_id, epoch_ms(published_at), source_order,
               odds_h, odds_d, odds_a
        FROM jc_sp_change_event
        WHERE playtype = 'had'
        ORDER BY match_id, epoch_ms(published_at), source_order
        """
    )
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for mid, t, order, oh, od, oa in batch:
            if t is None or oh is None or od is None or oa is None:
                continue
            if any(not math.isfinite(float(o)) or float(o) <= 1.0 for o in (oh, od, oa)):
                continue
            out.setdefault(str(mid), []).append(
                (int(t), int(order), float(oh), float(od), float(oa))
            )
    return out


def _build_pair_index(
    had: dict[str, list[tuple[int, int, float, float, float]]],
    mid_side: dict[str, str],
    kickoffs: dict[str, int],
) -> dict[str, list[str]]:
    """配腿池按北京开球日分桶（C5；只收桥内有结算权威的场）。"""
    by_day: dict[str, list[str]] = {}
    for mid in sorted(had):
        sid = mid_side.get(mid)
        if sid is None or sid not in kickoffs:
            continue
        by_day.setdefault(bj_day_key(kickoffs[sid]), []).append(mid)
    return by_day


def _pair_leg(
    day_index: dict[str, list[str]],
    had: dict[str, list[tuple[int, int, float, float, float]]],
    day: str,
    t_dec: int,
    own_mid: str,
) -> tuple[str, str, float, float] | None:
    """C5 机械配腿：同北京开球日、非同场、决策时点在售的 had 最大归一格。

    返回 (mid, cell, odds, q)；无候选 None。
    """
    best: tuple[float, str, int, float, str] | None = None  # (q, mid, 格序, odds, cell)
    for mid in day_index.get(day, ()):
        if mid == own_mid:
            continue
        ticks = had[mid]
        if ticks[-1][0] < t_dec:
            continue  # 已停售（不可购）
        i = bisect.bisect_right([tk[0] for tk in ticks], t_dec) - 1
        if i < 0:
            continue
        _, _, oh, od, oa = ticks[i]
        inv = (1.0 / oh, 1.0 / od, 1.0 / oa)
        s = sum(inv)
        for ci, cell in enumerate(_HAD_CELLS):
            qc = inv[ci] / s
            odds = (oh, od, oa)[ci]
            cand = (qc, mid, ci, odds, cell)
            # 并列决胜=归一概率大者，再并列 (match_id, 格序 h<d<a) 字典序最小
            if best is None or (-cand[0], cand[1], cand[2]) < (-best[0], best[1], best[2]):
                best = cand
    if best is None:
        return None
    qc, mid, _ci, odds, cell = best
    return mid, cell, odds, qc


def _cluster_bootstrap(
    weeks: np.ndarray, stakes: np.ndarray, profits: np.ndarray, seed: int
) -> dict[str, float]:
    """C7 周簇重采样 ROI percentile 95% CI（E-67 实现同款）。"""
    rng = np.random.default_rng(seed)
    uniq = np.unique(weeks)
    p_pool = np.array([profits[weeks == c].sum() for c in uniq])
    s_pool = np.array([stakes[weeks == c].sum() for c in uniq])
    idx = rng.integers(0, len(uniq), size=(BOOT_B, len(uniq)))
    draws = p_pool[idx].sum(axis=1) / s_pool[idx].sum(axis=1)
    return {
        "n_clusters": int(len(uniq)),
        "point": float(p_pool.sum() / s_pool.sum()),
        "ci_lo": float(np.percentile(draws, 2.5)),
        "ci_hi": float(np.percentile(draws, 97.5)),
    }


def _bet_bootstrap(
    stakes: np.ndarray, profits: np.ndarray, seed: int
) -> dict[str, float]:
    """注级重采样 CI（伴随双报）。"""
    rng = np.random.default_rng(seed)
    n = len(stakes)
    idx = rng.integers(0, n, size=(BOOT_B, n))
    draws = profits[idx].sum(axis=1) / stakes[idx].sum(axis=1)
    return {
        "n_bets": int(n),
        "point": float(profits.sum() / stakes.sum()),
        "ci_lo": float(np.percentile(draws, 2.5)),
        "ci_hi": float(np.percentile(draws, 97.5)),
    }


def _apply_tax(
    tickets: list[dict[str, Any]], payouts: np.ndarray
) -> tuple[np.ndarray, dict[str, Any]]:
    """C6 期级税：同人同期同游戏合并、奖金>1 万全额 20%（按票比例折算）。"""
    periods: dict[tuple[str, str], float] = {}
    for tk, pay in zip(tickets, payouts, strict=True):
        key = (tk["sales_day"], "parlay2")
        periods[key] = periods.get(key, 0.0) + float(pay)
    taxed = payouts.copy()
    n_hit = 0
    for i, (tk, pay) in enumerate(zip(tickets, payouts, strict=True)):
        if periods[(tk["sales_day"], "parlay2")] > TAX_THRESHOLD and pay > 0:
            taxed[i] = pay * (1.0 - TAX_RATE)
            n_hit += 1
    return taxed, {
        "periods": len(periods),
        "tax_triggered_periods": sum(1 for v in periods.values() if v > TAX_THRESHOLD),
        "taxed_tickets": n_hit,
        "rule": ">1万全额20%（同人同期同游戏合并；2 元整注构造性不触发）",
    }


def _verdict_branch(ci: dict[str, float]) -> dict[str, str]:
    """prereg §4 判读词三支（逐字）。"""
    if ci["ci_lo"] > 0.0:
        return {"branch": "i", "words": "周簇 CI 下界>0 ⇒ 过门 → 人裁谈容量（≠自动开实单）"}
    if ci["ci_hi"] <= 0.0:
        return {
            "branch": "iii",
            "words": "CI 上界≤0 ⇒ 关闭 E-56 变现叙事、保留描述性发现",
        }
    return {
        "branch": "ii",
        "words": "CI 跨零 ⇒ 按点估计方向落账，候选叙事降级「未证实」",
    }


def _main_cells(row: dict[str, Any]) -> tuple[np.ndarray, np.ndarray]:
    """C1 三向 p 向量与 SP 三价。"""
    q_d = float(row["q_d"])
    p_hat = float(row["p_hat"])
    p = np.array([p_hat * (1.0 - q_d), q_d, (1.0 - p_hat) * (1.0 - q_d)])
    o = np.array([float(row["o_h"]), float(row["o_d"]), float(row["o_a"])])
    return p, o


def _bridge_mid_side() -> dict[str, str]:
    """mid→sid（linked/非 mismatch/非 cancel；tier 不滤=市场侧配腿池）。"""
    conn = sqlite3.connect(f"file:{RESEARCH_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        out: dict[str, str] = {}
        for r in conn.execute(
            """
            SELECT jc_match_id, sid, score_check, meta
            FROM jc_srct_identity
            WHERE status = 'linked'
              AND (score_check IS NULL OR score_check <> 'mismatch')
            """
        ).fetchall():
            meta = json.loads(str(r["meta"]) or "{}")
            if int(meta.get("is_cancel", 0) or 0):
                continue
            out[str(r["jc_match_id"])] = str(r["sid"])
        return out
    finally:
        conn.close()


def _diag_delta_ll(window: list[dict[str, Any]]) -> dict[str, Any]:
    """C9 诊断 ΔLL：6 格（线组×era）BH(6)，只诊断不进门。"""
    cells: list[tuple[str, float]] = []
    out: dict[str, Any] = {}
    for lg in hr.LINEAGE_LINE_GROUPS:
        for era in hr.LINEAGE_ERAS:
            sel = []
            for r in window:
                if r["is_push_result"] or r["p_hat"] is None or r["y"] is None:
                    continue
                line = float(r["jc_last_line"])
                grp = (
                    "line_-1" if line == -1.0
                    else ("line_+1" if line == 1.0 else "line_|>=2")
                )
                er = "psc_proxy" if str(r["season"]) < _ERA_SEASON else "trajectory"
                if grp == lg and er == era:
                    sel.append(r)
            key = f"{lg}|{era}"
            if not sel:
                cells.append((key, 1.0))
                continue
            # d = LL(静态) − LL(模型)：>0=模型更优（E-56 方向）
            d = np.array(
                [
                    -math.log(
                        max(float(r["jc_p_static"]) if r["y"] == 1 else 1.0 - float(r["jc_p_static"]), 1e-12)
                    )
                    - (-math.log(max(r["p_hat"] if r["y"] == 1 else 1.0 - r["p_hat"], 1e-12)))
                    for r in sel
                ]
            )
            t_stat = float(d.mean() / (d.std(ddof=1) / math.sqrt(len(d))))
            p_one = float(t_dist.sf(t_stat, df=len(d) - 1))  # H1: mean>0
            dm, dm_p = diebold_mariano([-float(x) for x in d], lag=1)
            out[key] = {
                "n": len(sel), "delta_ll_mean": float(d.mean()),
                "t": t_stat, "p_one_sided": p_one,
                "dm": float(dm), "dm_p": float(dm_p),
            }
            cells.append((key, p_one))
    adj = bh_adjusted_p(cells)
    for key, entry in out.items():
        entry["bh_adj_p"] = adj.get(key)
    return out


def stage_replay(dc_gate: str = "frozen") -> None:
    """回放链：DC fail-loud 先行→主臂→伴随臂→注入→读数一读落账。

    ``dc_gate``：``frozen``=prereg §4 字面带（缺省）；``amended``=修订 1
    草案门（头注；人裁前不得用于消费主读数）。
    """
    if READINGS_JSON.exists():
        raise SystemExit(f"一读不回头：{READINGS_JSON} 已存在，拒跑")
    window = read_parquet(ARTIFACTS / "window.parquet")
    dc_rows = {
        (r["sid"], r["mid"]): r for r in read_parquet(ARTIFACTS / "dc_probs.parquet")
    }
    # 消费前身份复核（correctness F3）：窗 digest 对冻结件逐位、dc digest
    # 对 audit 钉值——工件被改写即拒跑
    freeze_doc = json.loads(WINDOW_FREEZE.read_text(encoding="utf-8"))
    obs_w = sha16(
        json.dumps(
            [
                {
                    "sid": r["sid"], "mid": r["mid"], "tier": r["tier"],
                    "kickoff_ms": r["kickoff_ms"],
                    "is_push_result": r["is_push_result"],
                    "p_hat": r["p_hat"], "line": r["line"], "as_of_ms": r["as_of_ms"],
                }
                for r in sorted(window, key=lambda r: (r["sid"], r["mid"]))
            ],
            ensure_ascii=False, sort_keys=True,
        )
    )
    if obs_w != freeze_doc["window_digest"]:
        raise SystemExit(
            f"[STOP] 窗工件 digest 漂移：{obs_w} != 冻结 {freeze_doc['window_digest']}"
        )
    dc_audit_doc = json.loads((REPORTS / "10-dc-audit.json").read_text(encoding="utf-8"))
    obs_dc = sha16(
        "\n".join(
            f"{r['sid']}|{r['mid']}|{r['p_h']!r}|{r['p_d']!r}|{r['p_a']!r}"
            for r in sorted(
                dc_rows.values(), key=lambda r: (r["sid"], r["mid"])
            )
        )
    )
    if obs_dc != dc_audit_doc["dc_probs_digest"]:
        raise SystemExit(
            f"[STOP] dc 工件 digest 漂移：{obs_dc} != audit 钉值"
            f" {dc_audit_doc['dc_probs_digest']}"
        )
    sayln("[replay] 工件身份复核：窗/dc digest 对冻结钉值 ✓")
    e56 = _load_e56()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fixtures = e56.load_fixtures(duck)
        had = _load_had_candidates(duck)
        kickoffs = jcf.load_kickoffs(duck)
    finally:
        duck.close()
    mid_side = _bridge_mid_side()
    day_index = _build_pair_index(had, mid_side, kickoffs)
    audit: dict[str, int] = {
        "window": len(window), "no_pred_warmup": 0, "no_pair": 0,
        "pair_missing_side": 0, "main_missing_side": 0, "below_gate": 0,
        "tickets": 0,
    }
    # ---- DC 对照臂先行（fail-loud；C4 单注结构）+ 市场校准锚臂 ----
    dc_stakes: list[float] = []
    dc_profits: list[float] = []
    dc_weeks: list[str] = []
    mk_stakes: list[float] = []
    mk_profits: list[float] = []
    mk_weeks: list[str] = []
    mkg_stakes: list[float] = []  # 市场锚·门版（DC 行交集——correctness F2）
    mkg_profits: list[float] = []
    mkg_weeks: list[str] = []
    emp_cells = [0, 0, 0]
    imp_sum = [0.0, 0.0, 0.0]
    for r in window:
        fx = fixtures.get(str(r["sid"]))
        if fx is None:
            continue
        o = np.array([r["o_h"], r["o_d"], r["o_a"]])
        # 市场锚臂：p=q、max-q 格（同结算/SP 机器——链校准锚，随账）
        q = np.array([r["q_h"], r["q_d"], r["q_a"]])
        for i in range(3):
            imp_sum[i] += float(q[i])
        msel = int(np.argmax(q))
        mhit = _settle_main(
            fx.home_goals, fx.away_goals, float(r["line"]), _HAD_CELLS[msel]
        )
        emp_cells[
            0
            if fx.home_goals - fx.away_goals + int(r["line"]) > 0
            else (1 if fx.home_goals - fx.away_goals + int(r["line"]) == 0 else 2)
        ] += 1
        mk_stakes.append(STAKE)
        mk_profits.append(STAKE * float(o[msel]) - STAKE if mhit else -STAKE)
        mk_weeks.append(match_week_key(bj_day_key(int(r["kickoff_ms"]))))
        dc = dc_rows.get((r["sid"], r["mid"]))
        if dc is None:
            continue
        mkg_stakes.append(mk_stakes[-1])
        mkg_profits.append(mk_profits[-1])
        mkg_weeks.append(mk_weeks[-1])
        p = np.array([dc["p_h"], dc["p_d"], dc["p_a"]])
        sel = int(np.argmax(p * o))
        hit = _settle_main(
            fx.home_goals, fx.away_goals, float(r["line"]), _HAD_CELLS[sel]
        )
        dc_stakes.append(STAKE)
        dc_profits.append(STAKE * float(o[sel]) - STAKE if hit else -STAKE)
        dc_weeks.append(match_week_key(bj_day_key(int(r["kickoff_ms"]))))
    if not dc_stakes or not mk_stakes:
        raise SystemExit("[STOP] 对照臂零注——窗/工件装配异常，停跑修链")
    dc_ci = _cluster_bootstrap(
        np.array(dc_weeks), np.array(dc_stakes), np.array(dc_profits), BOOT_SEED
    )
    mk_ci = _cluster_bootstrap(
        np.array(mk_weeks), np.array(mk_stakes), np.array(mk_profits), BOOT_SEED
    )
    mkg_ci = _cluster_bootstrap(
        np.array(mkg_weeks), np.array(mkg_stakes), np.array(mkg_profits), BOOT_SEED
    )
    sayln(
        f"[replay] DC 对照（单注 {len(dc_stakes)} 注）周簇 ROI"
        f" {dc_ci['point']:.2%} CI [{dc_ci['ci_lo']:.2%}, {dc_ci['ci_hi']:.2%}]；"
        f"市场锚臂 {len(mk_stakes)} 注 {mk_ci['point']:.2%}"
        f" CI [{mk_ci['ci_lo']:.2%}, {mk_ci['ci_hi']:.2%}]"
    )
    n_settled = sum(emp_cells)
    flat_parity = float(
        np.mean(
            [1.0 / (1.0 / r["o_h"] + 1.0 / r["o_d"] + 1.0 / r["o_a"]) for r in window]
        )
        - 1.0
    )
    gate_event = {
        "built_at": now_iso(),
        "dc_gate_mode": dc_gate,
        "script_sha256_16": sha16((HERE / "run_10_real_sp_replay.py").read_text()),
        "dc_week_cluster_ci": dc_ci,
        "market_anchor_week_cluster_ci": mk_ci,
        "market_anchor_gate_week_cluster_ci": mkg_ci,
        "flat_parity_mean": flat_parity,
        # 停跑诊断的机器账（平格补贴分解；empirical vs implied 同窗同结算）
        "subsidy_account": {
            "n_settled": n_settled,
            "empirical_freq_hda": [round(e / n_settled, 6) for e in emp_cells],
            "market_implied_mean_hda": [round(v / n_settled, 6) for v in imp_sum],
            "draw_subsidy_pp": round((imp_sum[1] - emp_cells[1]) / n_settled * 100, 4),
            "favorite_selection_gain_pp": round(
                (mk_ci["point"] - flat_parity) * 100, 4
            ),
        },
    }
    # 门事件件语义（F4 append-only + 重跑死锁消除）：fail=独立落盘
    # （write-if-missing，frozen 事件永不被覆盖）；pass=不独立写，数字随
    # readings.dc_control 携带（读数件才是唯一一读对象）
    def _write_gate_event_once() -> Path:
        target = REPORTS / f"10-dc-gate-event-{dc_gate}.json"
        if not target.exists():
            target.write_text(
                json.dumps(gate_event, ensure_ascii=False, indent=2, default=str),
                encoding="utf-8",
            )
        return target

    if dc_gate == "frozen":
        if not (VIG_BAND[0] <= dc_ci["point"] <= VIG_BAND[1]):
            event_path = _write_gate_event_once()
            raise SystemExit(
                f"[STOP] DC fail-loud：对照臂周簇 ROI {dc_ci['point']:.2%} 不在"
                f" −11%~−13% 带内（CI [{dc_ci['ci_lo']:.2%}, {dc_ci['ci_hi']:.2%}]；"
                f"市场锚臂 {mk_ci['point']:.2%}）——prereg §4 停跑；带外事件账="
                f"{event_path}（修订 1 见 prereg §8）"
            )
        sayln("[replay] DC fail-loud 门过（frozen 带）：对照臂落抽水线带内 ✓")
    else:  # amended（修订 1 草案；人裁生效后使用）
        drift = abs(dc_ci["point"] - mkg_ci["point"])
        envelope = AMENDED_ENVELOPE
        ok_rel = drift <= AMENDED_MAX_DRIFT
        ok_env = (
            envelope[0] <= dc_ci["point"] <= envelope[1]
            and envelope[0] <= mk_ci["point"] <= envelope[1]
        )
        if not (ok_rel and ok_env):
            event_path = _write_gate_event_once()
            raise SystemExit(
                f"[STOP] DC fail-loud（amended）：|DC−市场|={drift:.2%}"
                f"（≤1.5pp={'✓' if ok_rel else '✗'}）DC {dc_ci['point']:.2%} /"
                f" 市场（DC 行交集）{mkg_ci['point']:.2%}（包络 (−13%,−6%)"
                f" {'✓' if ok_env else '✗'}）——判链 bug，停跑修链；事件账="
                f"{event_path}"
            )
        sayln(
            f"[replay] DC fail-loud 门过（amended）：|DC−市场|={drift:.2%} ≤1.5pp ✓"
            " 且两臂落包络 ✓"
        )
    # ---- 主臂（机械配腿 2 串 1；prereg §2/§3 逐字 + C1/C5/C6）----
    ev_dist: list[float] = []
    tickets: list[dict[str, Any]] = []
    for r in window:
        if r["p_hat"] is None:
            audit["no_pred_warmup"] += 1
            continue
        p, o = _main_cells(r)
        evs = p * o - 1.0
        ev_dist.extend(float(e) for e in evs)
        sel = int(np.argmax(evs))
        pair = _pair_leg(
            day_index, had, bj_day_key(int(r["kickoff_ms"])), int(r["as_of_ms"]),
            str(r["mid"]),
        )
        if pair is None:
            audit["no_pair"] += 1
            continue
        pair_mid, pair_cell, pair_odds, pair_q = pair
        pair_fx = fixtures.get(mid_side.get(pair_mid, ""))
        if pair_fx is None:
            audit["pair_missing_side"] += 1
            continue
        ev_ticket = float(p[sel]) * pair_q * float(o[sel]) * pair_odds - 1.0
        if ev_ticket < EV_GATE:
            audit["below_gate"] += 1
            continue
        fx = fixtures.get(str(r["sid"]))
        if fx is None:
            audit["main_missing_side"] += 1  # 主侧结算权威缺席（结构出局）
            continue
        main_hit = _settle_main(
            fx.home_goals, fx.away_goals, float(r["line"]), _HAD_CELLS[sel]
        )
        pair_hit = _settle_had(pair_fx.home_goals, pair_fx.away_goals, pair_cell)
        payout = STAKE * float(o[sel]) * pair_odds if (main_hit and pair_hit) else 0.0
        tickets.append(
            {
                "sid": str(r["sid"]), "mid": str(r["mid"]),
                "sales_day": bj_day_key(int(r["as_of_ms"])),
                "week": match_week_key(bj_day_key(int(r["kickoff_ms"]))),
                "cell": _HAD_CELLS[sel], "o_main": float(o[sel]),
                "p_main": float(p[sel]), "ev_ticket": ev_ticket,
                "pair_mid": pair_mid, "pair_cell": pair_cell,
                "pair_odds": pair_odds, "pair_q": pair_q,
                "main_hit": bool(main_hit), "pair_hit": bool(pair_hit),
                "payout": payout, "profit": payout - STAKE, "stake": STAKE,
                "is_push_result": bool(r["is_push_result"]),
            }
        )
        audit["tickets"] += 1
    main_block: dict[str, Any]
    if tickets:
        stakes = np.array([t["stake"] for t in tickets])
        payouts_raw = np.array([t["payout"] for t in tickets])
        payouts_taxed, tax_acct = _apply_tax(tickets, payouts_raw)
        profits_taxed = payouts_taxed - stakes
        weeks = np.array([t["week"] for t in tickets])
        ci_week = _cluster_bootstrap(weeks, stakes, profits_taxed, BOOT_SEED)
        ci_bet = _bet_bootstrap(stakes, profits_taxed, BOOT_SEED)
        verdict = _verdict_branch(ci_week)
        main_block = {
            "tickets": len(tickets),
            "roi_point": ci_week["point"],
            "week_cluster_ci": ci_week,
            "bet_ci": ci_bet,
            "tax": tax_acct,
            "hits": int(sum(1 for t in tickets if t["payout"] > 0)),
            "verdict": verdict,
        }
        sayln(
            f"[replay] 主臂 {len(tickets)} 票：税后周簇 ROI {ci_week['point']:.2%}"
            f" CI [{ci_week['ci_lo']:.2%}, {ci_week['ci_hi']:.2%}]"
            f"（注级 [{ci_bet['ci_lo']:.2%}, {ci_bet['ci_hi']:.2%}]）"
            f" ⇒ 支 {verdict['branch']}"
        )
        write_parquet(tickets, ARTIFACTS / "tickets.parquet")
    else:
        main_block = {
            "tickets": 0,
            "note": "零入选=合法结构读数（按容量关闭落账，不降门硬凑；prereg §4）",
            "verdict": {
                "branch": "zero",
                "words": "零入选=合法结构读数（按容量关闭落账，不降门硬凑）",
            },
        }
        sayln("[replay] 主臂零入选（合法结构读数）")
    # ---- 伴随臂（免配腿假设；只报不判）----
    comp: dict[str, Any] = {"note": "纯定价残差检验，全程「不可购假设」，只报不判"}
    singles = [r for r in window if r["jc_single"] and r["p_hat"] is not None]
    comp["eligible_rows"] = len(singles)
    if singles:
        c_stakes, c_profits, c_weeks2 = [], [], []
        for r in singles:
            p, o = _main_cells(r)
            sel = int(np.argmax(p * o))
            fx = fixtures.get(str(r["sid"]))
            if fx is None:
                continue
            hit = _settle_main(
                fx.home_goals, fx.away_goals, float(r["line"]), _HAD_CELLS[sel]
            )
            c_stakes.append(STAKE)
            c_profits.append(STAKE * float(o[sel]) - STAKE if hit else -STAKE)
            c_weeks2.append(match_week_key(bj_day_key(int(r["kickoff_ms"]))))
        if c_stakes:
            comp["week_cluster_ci"] = _cluster_bootstrap(
                np.array(c_weeks2), np.array(c_stakes), np.array(c_profits), BOOT_SEED
            )
    # ---- 注入臂（prereg §5 + C8）----
    inject_block: dict[str, Any] = {
        "deltas": {},
        "note": "power=支(i)占比；δ=0 档=false-positive 率；选择=真实臂同一选择",
    }
    if tickets:
        wks = np.array([t["week"] for t in tickets])
        stk = np.array([t["stake"] for t in tickets])
        o_main = np.array([t["o_main"] for t in tickets])
        o_pair = np.array([t["pair_odds"] for t in tickets])
        q_pair = np.array([t["pair_q"] for t in tickets])
        for delta in INJECT_DELTAS:
            branch_counts = {"i": 0, "ii": 0, "iii": 0}
            roi_pts: list[float] = []
            for sim in range(INJECT_SIMS):
                rng = np.random.default_rng(BOOT_SEED + 1000 + sim)
                p_star = np.minimum((1.0 + delta) / o_main, 1.0)
                main_win = rng.random(len(tickets)) < p_star
                pair_win = rng.random(len(tickets)) < q_pair
                pay = np.where(main_win & pair_win, stk * o_main * o_pair, 0.0)
                ci_sim = _cluster_bootstrap(wks, stk, pay - stk, BOOT_SEED)
                branch_counts[_verdict_branch(ci_sim)["branch"]] += 1
                roi_pts.append(ci_sim["point"])
            inject_block["deltas"][f"{delta:.2f}"] = {
                "power_branch_i": branch_counts["i"] / INJECT_SIMS,
                "branch_ii": branch_counts["ii"] / INJECT_SIMS,
                "branch_iii": branch_counts["iii"] / INJECT_SIMS,
                "roi_point_mean": float(np.mean(roi_pts)),
            }
            sayln(
                f"[inject] δ={delta:.0%}: 支(i) {branch_counts['i'] / INJECT_SIMS:.1%}"
                f" / 支(ii) {branch_counts['ii'] / INJECT_SIMS:.1%}"
                f" / 支(iii) {branch_counts['iii'] / INJECT_SIMS:.1%}"
            )
    # ---- 诊断 ΔLL（C9）----
    diag = _diag_delta_ll(window)
    # ---- 读数落账（一读不回头）----
    freeze = json.loads(WINDOW_FREEZE.read_text(encoding="utf-8"))
    readings = {
        "built_at": now_iso(),
        "stage": "replay",
        "prereg": "docs/plans/edge-iterate-20261116/prereg/04-real-sp-replay.md@b1aba815",
        "conventions": "C1-C9（脚本头注；先于 run 冻结）",
        "window": dict(freeze["coverage"]) | {
            "window_digest": freeze["window_digest"],
            "sp_face_digest": freeze["sp_face_digest"],
        },
        "dc_control": {
            "structure": "单注（C4）；ma08 锚见 dc-audit.json",
            "gate_mode": dc_gate,
            "n_bets": len(dc_stakes),
            "week_cluster_ci": dc_ci,
            "market_anchor_week_cluster_ci": mk_ci,
            "market_anchor_gate_week_cluster_ci": mkg_ci,
            "flat_parity_mean": flat_parity,
            "subsidy_account": gate_event["subsidy_account"],
            "fail_loud": (
                "PASS（frozen −11%~−13% 带内）"
                if dc_gate == "frozen"
                else "PASS（amended：|DC−市场|≤1.5pp 且两臂∈(−13%,−6%)）"
            ),
        },
        "main_arm": main_block,
        "companion_arm": comp,
        "ev_descriptive": {
            "n_cells_scored": len(ev_dist),
            "ev_gt0_cells": sum(1 for e in ev_dist if e > 0),
            "ev_max": max(ev_dist) if ev_dist else None,
            "ev_p50": float(np.median(ev_dist)) if ev_dist else None,
            "note": "全 EV 分布与 EV>0 计数=伴随描述，只报不判（prereg §3）",
        },
        "structural_out": audit,
        "injection": inject_block,
        "diagnostics_delta_ll": diag | {"note": "只诊断不进门（C9；BH(6)）"},
    }
    READINGS_JSON.write_text(
        json.dumps(readings, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    sayln(f"[replay] 读数一读落账 {READINGS_JSON}")


# --------------------------------------------------------------- stage: report


def stage_report() -> None:
    """10-real-sp-replay.md（读数报告；readings 缺席=停跑事件账模式）。"""
    freeze = json.loads(WINDOW_FREEZE.read_text(encoding="utf-8"))
    audit = json.loads(REBUILD_AUDIT.read_text(encoding="utf-8"))
    dc_audit_path = REPORTS / "10-dc-audit.json"
    gate_event_path = next(
        (
            REPORTS / name
            for name in ("10-dc-gate-event-frozen.json", "10-dc-gate-event.json")
            if (REPORTS / name).exists()
        ),
        REPORTS / "10-dc-gate-event-frozen.json",
    )
    if not READINGS_JSON.exists():
        # 停跑事件账模式：DC fail-loud 带外停跑（prereg §4），主读数未消费。
        # 输入件缺席=fail-loud（不静默降级产 NaN 报告—— Standards 审 S2）
        if not gate_event_path.exists() or not dc_audit_path.exists():
            raise SystemExit(
                f"[STOP] 停跑事件账输入件缺席：{gate_event_path} / {dc_audit_path}"
                "——先跑 --stage replay（写门事件账）与 --stage dc"
            )
        ge = json.loads(gate_event_path.read_text(encoding="utf-8"))
        da = json.loads(dc_audit_path.read_text(encoding="utf-8"))
        dc_ci = ge["dc_week_cluster_ci"]
        mk_ci = ge["market_anchor_week_cluster_ci"]
        sub = ge["subsidy_account"]
        anchor = da["ma08_anchor"]
        dca = da["audit"]
        lines = [
            "# 10 真实 SP 历史支付回放——停跑事件账（DC fail-loud 带外）",
            "",
            "- prereg：`docs/plans/edge-iterate-20261116/prereg/04-real-sp-replay.md`"
            "（冻结 b1aba815；一读不回头——**主读数未消费**，readings 未落账）",
            f"- 执行：{now_iso()}；实现层约定 C1-C9（脚本头注，先于 run 冻结）",
            "",
            "## 0 工件身份链（已完成的机器账）",
            "",
            f"- rebuild ✓：桥 15 金值+面四 digest+复制门+四臂读数对锚全过"
            f"（script {audit['script_sha256_16']}；门②披露见 10-rebuild-audit.json）",
            f"- window ✓：窗 {freeze['coverage']['window_rows']} 行 digest"
            f" {freeze['window_digest']}；SP 面 digest {freeze['sp_face_digest']}；"
            "身份门（扩面 LL 逐位==冻结臂）过；覆盖分域差先于 run 冻结",
            f"- dc ✓：DC 三向 {dca['predicted']} 行（周 {dca['weeks']}；"
            f"league_thin {dca['league_thin']}/team_absent {dca['team_absent']}"
            f"/no_match_features {dca['no_match_features']}）；ma08 锚"
            f" {anchor['content_sha256_16']}（{anchor['rows']} 行钉）——"
            "10-dc-audit.json。**ma08 逐位复现的构造边界**：ma08=引擎 1X2"
            " had_probs（ma08 run1 逐位复现件），本链 DC=同族 DC 工件在 JC 整数线"
            "上的三向现算（结局空间不同，逐位复现构造性不可比）——锚证 DC 工件"
            "族身份+冻结件在盘，非预测逐位等值（C3 备案）",
            f"- 单关计数账（prereg §1）：窗内 jc_single"
            f" {freeze['coverage']['window_jc_single']}/"
            f"{freeze['coverage']['window_rows']} 行；hhad 十年单关参照 0.7%"
            "（r3 实证，主臂机械配腿的结构动因）",
            "",
            "## 1 DC fail-loud 停跑事件（prereg §4 逐字执行）",
            "",
            f"- DC 对照（单注，C4）周簇 ROI {dc_ci['point']:.2%} CI"
            f" [{dc_ci['ci_lo']:.2%}, {dc_ci['ci_hi']:.2%}]"
            f"（{dc_ci['n_clusters']} 周簇）——不在 −11%~−13% 带 ⇒ 停跑",
            f"- 市场锚臂（同链 p=q max-q 格）：{mk_ci['point']:.2%} CI"
            f" [{mk_ci['ci_lo']:.2%}, {mk_ci['ci_hi']:.2%}]；平价（1/Σ(1/o) 均值）"
            f" {ge['flat_parity_mean']:.2%}",
            "",
            "## 2 停跑诊断（链无 bug；带前提缺陷）——机器账 10-dc-gate-event.json",
            "",
            f"- 同链市场锚臂 {mk_ci['point']:.2%} ≈ DC {dc_ci['point']:.2%}"
            f"（差 {abs(dc_ci['point'] - mk_ci['point']) * 100:.2f}pp，"
            f"{sub['n_settled']:,} 结算行噪声内）⇒ 结算/SP 价/周簇机器共享且自洽，"
            "**链无 bug**",
            f"- 根因=窗内 JC 收盘**平格系统性超定价**：实证"
            f" {sub['empirical_freq_hda'][1]:.4f} < 隐含"
            f" {sub['market_implied_mean_hda'][1]:.4f}（平格补贴"
            f" {sub['draw_subsidy_pp']:.2f}pp）；热门选择收割"
            f" {sub['favorite_selection_gain_pp']:.2f}pp"
            f"（平价 {ge['flat_parity_mean']:.2%} → 热门选择"
            f" {mk_ci['point']:.2%}）=E-56「JC 结算线收盘定价」信号的变现形态",
            "- prereg 带按平价抽水标定、忽略选择-补贴交互——**带前提缺陷，"
            "修订须人裁（append-only；E-67 修订 1 先例）**",
            "",
            "## 3 重开条件（留门）",
            "",
            "- 人裁采纳修订 1（脚本头注草案；`--dc-gate amended`）⇒ 一命令重跑：",
            "  `uv run python <script> --stage replay --dc-gate amended`",
            "  （dc 工件幂等缓存，重跑分钟级；主读数仍待一读）",
            "- 人裁不采纳 ⇒ 票 10 挂起，E-56 变现叙事按「带内不可判读」关闭留门",
            "  （重开=下次预注册以补贴感知带重标）",
        ]
        REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
        sayln(f"[report] 停跑事件账 → {REPORT_MD}")
        return
    readings = json.loads(READINGS_JSON.read_text(encoding="utf-8"))
    lines = [
        "# 10 真实 SP 历史支付回放——读数报告",
        "",
        "- prereg：`docs/plans/edge-iterate-20261116/prereg/04-real-sp-replay.md`"
        "（冻结 b1aba815；一读不回头）",
        f"- 执行：{readings['built_at']}；实现层约定 C1-C9（脚本头注，先于 run 冻结）",
        "",
        "## 0 工件身份链（机器账三件）",
        "",
        "- rebuild：桥 15 金值+面四 digest+复制门+四臂读数对锚全过"
        f"（script {audit['script_sha256_16']}；门②披露见 10-rebuild-audit.json）",
        f"- window：窗 {freeze['coverage']['window_rows']} 行 digest"
        f" {freeze['window_digest']}；SP 面 digest {freeze['sp_face_digest']}；"
        "覆盖分域差先于 run 冻结",
        f"- readings：{READINGS_JSON.name}（判决唯一来源）",
        "",
        "## 1 窗与覆盖",
        "",
        "```json",
        json.dumps(freeze["coverage"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 2 DC 对照（fail-loud）",
        "",
        f"- 结构=单注（C4）：{readings['dc_control']['n_bets']} 注；周簇 ROI"
        f" {readings['dc_control']['week_cluster_ci']['point']:.2%} CI"
        f" [{readings['dc_control']['week_cluster_ci']['ci_lo']:.2%},"
        f" {readings['dc_control']['week_cluster_ci']['ci_hi']:.2%}]；"
        f"{readings['dc_control']['fail_loud']}",
        "",
        "## 3 主臂（机械配腿 2 串 1）",
        "",
    ]
    m = readings["main_arm"]
    if m.get("tickets"):
        lines += [
            f"- 票数 {m['tickets']}（中奖 {m['hits']}）；税后周簇 ROI"
            f" {m['roi_point']:.2%} CI"
            f" [{m['week_cluster_ci']['ci_lo']:.2%}, {m['week_cluster_ci']['ci_hi']:.2%}]"
            f"（周簇数 {m['week_cluster_ci']['n_clusters']}）；注级 CI"
            f" [{m['bet_ci']['ci_lo']:.2%}, {m['bet_ci']['ci_hi']:.2%}]",
            f"- 期级税：{json.dumps(m['tax'], ensure_ascii=False)}",
            f"- **判读词（支 {m['verdict']['branch']}，逐字）**：{m['verdict']['words']}",
        ]
    else:
        lines += [f"- {m['note']}"]
    lines += [
        "",
        "## 4 伴随臂 / EV 分布 / 结构出局",
        "",
        f"- 伴随臂（免配腿假设，只报不判）："
        f"{json.dumps(readings['companion_arm'], ensure_ascii=False)}",
        f"- EV 描述：{json.dumps(readings['ev_descriptive'], ensure_ascii=False)}",
        f"- 结构出局：{json.dumps(readings['structural_out'], ensure_ascii=False)}",
        "",
        "## 5 经济功效注入（δ×500）",
        "",
        "```json",
        json.dumps(readings["injection"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 6 诊断 ΔLL（只诊断不进门）",
        "",
        "```json",
        json.dumps(readings["diagnostics_delta_ll"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 7 边界与重开",
        "",
        "- 载体面覆盖不足/尾部无法识别 ⇒ 如实报；可购性证不出 ⇒ 记无法识别，"
        "不升级为任何正向表述（prereg §6）。",
        "- 重开条件随读数落账（L-30 五类同构）；零策略收益推断禁外推。",
        "- (i) 支过门 → 转 05 容量人裁，不触发任何实单动作（裁 1 红线）。",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sayln(f"[report] → {REPORT_MD}")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=("rebuild", "window", "dc", "replay", "report"),
        required=True,
    )
    parser.add_argument(
        "--dc-gate",
        choices=("frozen", "amended"),
        default="frozen",
        help="DC fail-loud 门：frozen=prereg §4 字面带（缺省）；"
        "amended=修订 1 草案（人裁前不得用于消费主读数）",
    )
    args = parser.parse_args()
    sayln(f"=== 票 10 真实 SP 回放 · stage={args.stage} · {now_iso()} ===")
    sayln(f"[env] research_db={RESEARCH_DB} dc_gate={args.dc_gate}")
    if args.stage == "rebuild":
        stage_rebuild()
    elif args.stage == "window":
        stage_window()
    elif args.stage == "dc":
        stage_dc()
    elif args.stage == "replay":
        stage_replay(dc_gate=args.dc_gate)
    else:
        stage_report()


if __name__ == "__main__":
    main()
