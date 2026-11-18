#!/usr/bin/env python3
"""票 01 · E-69 候选集结果依赖与决策时钟后视修复执行（edge-correct 板，2026-11-18）。

规格=板 spec + issues/01（五判据=裁 1 冻结回归门）+ 两项人裁（2026-11-18
写回票档）：决策时刻=固定截止时刻（JC 停售锚，票 47 先例 probe_sale_stops
——决策锚=竞彩停售非开球；SP=≤t_stop 末笔；赔率/特征/资格/停售状态全部
截断到 t_stop）；「可购性未识别」=双报（主读数剔除+伴随面单列）。修复件=
``goalx_backend.evaluation.replay_clock``（五门单测钉死）；本脚本是数据
装配与重放执行（E-67 Seam 3 先例：承重件入包，装配在研究脚本）。

被修对象=docs/plans/edge-iterate-20261116/research/10-real-sp-replay/
run_10_real_sp_replay.py 的三层实现错误（该件与读数一读不回头不动，旧
读数在总账标失效 append-only）：

- **候选集结果依赖（门 1）**：旧窗直载 push 剔除过的 s1_ah.parquet
  （上游票 23 margin−line=0 走盘删行 6.65%），亚盘二元目标的标签过滤
  迁移进 JC 出票候选。修法=候选面从源表重建：AH 面按 ``keep_push=True``
  重制（t_stop 走盘行 outcome=None 不入训练、仅入候选/预测面；kickoff
  走盘但 t_stop 非走盘的恢复行=正常训练行——训练标签=过去已结算结局，
  fit 时点可知，PIT 合法；训练面 vs 冻结面差=恢复的 t_stop 非走盘行
  +s2' 截断损失行，计数随 faces 审计落账）。
- **决策时钟后视（门 2/3）**：旧决策时点=事后最后一条 JC 变价
  （as_of_ms=停售末笔，追加未来变价即漂移）+ 配腿把「此后无更新」解释
  为停售（前缀反例）。修法=t_stop=sale_stop_ms(kickoff) 固定截止
  （min(开球−1h, 销售日 22:00 收市；凌晨场=前夜日终——票 09 考据/票 47
  两形态），一切消费 ≤t_dec：SP/z2/三向映射=≤t_stop 末笔合格变价，
  z1/q_side=≤t_stop 事件，配腿资格=构造窗+≤t_dec 末笔 had 三价。
- **可购性臆断（门 4）**：旧配腿无更新 ⇒ 默认停售。修法=实际销售状态
  证据（产品 sale_statuses，2026-09-13 起）驱动三分 evidenced_on_sale/
  evidenced_stopped/unidentified，证据按 (mid, market_code) 市场维取数
  （hhad 主腿/had 配腿各取本玩法行，跨玩法状态不串味）；窗
  （2016-01→2026-07）与证据面零交集 ⇒ 全部 unidentified ⇒ 主读数=零入选
  （合法结构读数）+ 伴随面单列全部读数（prereg §6「可购性证不出 ⇒
  记无法识别，不升级」）。
- **特征可得时间（门 5）**：源T 部分报价/序列特征用到开赛前（AH 事件
  流贴着开球，p1-p95=0.00h）——旧读数特征视界=kickoff 而决策自称在
  「最后变价」。修法=特征按每行自身 t_stop 截断重算（AH/hhad 面构建层
  as_of 截断），逐行 feature_time_ms ≤ t_stop 机器断言。

**双分母**（同一固定时钟管线、同一模型跑，只差候选面）：
- A=完整候选面（走盘行恢复）；B=旧过滤面（票键 ∈ 旧窗键集）。旧窗键集
  并非 A 的子集（t_stop 截断旧键不入 A，计数=faces 审计
  ``old_keys_missing_from_face``；键级 A−旧键集除走盘恢复行外还含同 sid
  双 mid 边键）——A−B 读数差=走盘剔除对旧读数的污染幅度（键交集口径）。
- DC 对照臂不随车：DC 周重估工件训练面=match_date<周 cutoff，对周首
  凌晨行 cutoff 可晚于其 t_stop（周日 22:00）——对照臂自带时钟缺陷，
  修复件不引入；市场锚臂（p=q、max-q 格、同结算/SP' 机器）承担链校准
  锚（旧修订 1 同款角色）。
- 注入功效/ΔLL 诊断=票 02 范围，本票不跑。

阶段：``faces``（源表重建三面+审计+digest）→ ``pipeline``（扩面管线
p̂，冻结网格锚/τ=0.05/z 块逐字，特征=截断面）→ ``replay``（双分母
出票+可购性双报+bootstrap，一读不回头）→ ``report``。机器账三件=
01-faces-audit.json / 01-readings.json / 01-e69-fix.md（种子固定可复算）。
"""

from __future__ import annotations

import argparse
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

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

HERE = Path(__file__).resolve().parent
BOARD = HERE.parents[1]


def _resolve_repo() -> Path:
    """REPO 根解析（F2 修复）：GOALX_REPO env 覆盖优先，否则自 HERE 向上
    walk 至含 pyproject.toml 的目录。

    双布局兼容：.scratch/<board>/research/<nnn>/（工作记忆）与
    docs/plans/<board>/research/<nnn>/（提交路径）都解析到仓库根——旧
    ``BOARD.parents[1]`` 只在 .scratch 布局下成立（提交路径解析到
    <repo>/docs）。
    """
    env_repo = os.environ.get("GOALX_REPO")
    if env_repo:
        return Path(env_repo).resolve()
    for cand in HERE.parents:
        if (cand / "pyproject.toml").is_file():
            return cand
    raise RuntimeError("GOALX_REPO 未设且自脚本位置向上未找到 pyproject.toml")


REPO = _resolve_repo()
#: 修复件在 worktree 分支直至合入：GOALX_BACKEND_SRC 可覆盖（缺省=ec01 worktree）
BACKEND_SRC = Path(
    os.environ.get("GOALX_BACKEND_SRC")
    or REPO / ".scratch" / "worktrees" / "ec01" / "apps" / "backend" / "src"
)
sys.path.insert(0, str(BACKEND_SRC))

from goalx_backend.evaluation import replay_clock as rc  # noqa: E402

BEIJING = timezone(timedelta(hours=8))
CORPUS_ROOT = Path.home() / "goalx-data"
CORPUS_DUCK = CORPUS_ROOT / "duckdb" / "corpus.duckdb"
RESEARCH_DB = Path(
    os.environ.get("GOALX_RESEARCH_DB") or REPO / "data" / "goalx-research.db"
)
MAIN_DB = REPO / "data" / "goalx.db"  # 只读（sale_statuses 证据面）
FM_RESEARCH = REPO / "docs" / "plans" / "feature-mining-20261115" / "research"
FM33_ARTIFACTS = (
    REPO / ".scratch" / "feature-mining-20261115" / "reports" / "33-artifacts"
)
OLD_WINDOW = (
    REPO / ".scratch" / "edge-iterate-20261116" / "reports" / "10-artifacts"
    / "window.parquet"
)
REPORTS = BOARD / "reports"
ARTIFACTS = REPORTS / "01-artifacts"
FACES_AUDIT = REPORTS / "01-faces-audit.json"
PIPELINE_AUDIT = REPORTS / "01-pipeline-audit.json"
READINGS_JSON = REPORTS / "01-readings.json"
REPORT_MD = REPORTS / "01-e69-fix.md"

#: 原 prereg 冻结常数（票 04 字面；重放其余部分不动）
EV_GATE = 0.03
STAKE = 2.0
BOOT_SEED = 20261118
BOOT_B = 10_000
TAX_THRESHOLD = 10_000.0
TAX_RATE = 0.20
TIERS = ("tier1", "tier2", "tier4")
_HAD_CELLS = ("h", "d", "a")

SALE_EVIDENCE_NOTE = (
    "产品 sale_statuses（2026-09-13 起）与窗（2016-01→2026-07）零交集——"
    "窗内全部 unidentified（双报：主读数=零入选合法结构读数，伴随面单列）"
)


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
    return datetime.fromtimestamp(ms / 1000, tz=BEIJING).date().isoformat()


def digest_rows(rows: list[dict[str, Any]], cols: tuple[str, ...]) -> str:
    canon = json.dumps(
        [{c: r.get(c) for c in cols} for r in sorted(rows, key=lambda r: str(r["sid"]))],
        ensure_ascii=False,
        sort_keys=True,
        default=str,
    )
    return sha16(canon)


# --------------------------------------------------------------- 冻结件载入


def _load_script(path: Path, name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def _load_e56() -> Any:
    return _load_script(FM_RESEARCH / "23-e56-replay" / "run_e56_replay.py", "e56_fix01")


def _load_ecl() -> Any:
    sys.path.insert(0, str(FM_RESEARCH / "33-e56-carrier"))
    try:
        return _load_script(
            FM_RESEARCH / "33-e56-carrier" / "e56_carrier_lib.py", "ecl_fix01"
        )
    finally:
        sys.path.remove(str(FM_RESEARCH / "33-e56-carrier"))


def _load_run10() -> Any:
    return _load_script(
        REPO / "docs" / "plans" / "edge-iterate-20261116" / "research"
        / "10-real-sp-replay" / "run_10_real_sp_replay.py",
        "run10_fix01",
    )


# --------------------------------------------------------------- stage: faces


def stage_faces() -> None:
    """源表重建：AH 面（keep-push、as-of t_stop）+ hhad 面（as-of t_stop）。"""
    if FACES_AUDIT.exists():
        sayln(f"[faces] {FACES_AUDIT.name} 已存在，幂等跳过")
        return
    e56 = _load_e56()
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    t0 = time.time()
    fixtures = e56.load_fixtures(duck)
    bridge = e56.load_bridge(RESEARCH_DB, fixtures)
    sayln(f"[faces] universe {len(fixtures)} 场；桥 {len(bridge)} 行")

    def fx_dict(sid: str) -> dict[str, Any]:
        fx = fixtures[sid]
        return {
            "sid": sid, "league": fx.league, "season": fx.season,
            "kickoff_ms": fx.kickoff_ms,
            "home_goals": fx.home_goals, "away_goals": fx.away_goals,
        }

    t_stop_by_sid = {sid: rc.sale_stop_ms(fx.kickoff_ms) for sid, fx in fixtures.items()}

    # ---- s1'（AH 面）：流式按 sid 分组，逐场 as-of t_stop 重制（keep-push）
    audit: dict[str, int] = {
        "s1_rows": 0, "s1_push_kept": 0, "s1_no_usable_events_at_stop": 0,
        "s1_thin_lt5_books": 0, "s1_tv_identity_violations": 0,
        "s1_would_exist_at_kickoff": 0,
    }
    s1_rows: list[dict[str, Any]] = []
    events: list[tuple[int, str, float, float, float]] = []
    cur_sid: str | None = None

    def flush_s1(sid: str) -> None:
        if sid not in fixtures:
            return
        row = rc.ah_face_row(fx_dict(sid), events, as_of_ms=t_stop_by_sid[sid])
        kickoff_row = rc.ah_face_row(fx_dict(sid), events)  # 不截断（对照计数）
        if row is None:
            # F7 修复：拆「t_stop 前无可用事件」与「有事件但收盘书 <5」
            # （旧 s1_no_events 看原始流——raw 有事件而 ≤t_stop 无，会被
            # 错记进 thin_lt5_books 桶）
            usable_at_stop = [e for e in events if e[0] <= t_stop_by_sid[sid]]
            if not usable_at_stop:
                audit["s1_no_usable_events_at_stop"] += 1
            else:
                audit["s1_thin_lt5_books"] += 1
            if kickoff_row is not None:
                audit["s1_would_exist_at_kickoff"] += 1  # 截断致可得性损失
            return
        s1_rows.append(row)
        audit["s1_rows"] += 1
        if row["outcome"] is None:
            audit["s1_push_kept"] += 1
        track = e56.osq.build_median_track(
            [(t, b, ln) for t, b, ln, _, _ in events if t <= t_stop_by_sid[sid]]
        )
        if not e56.osq.tv_line_steps_identity(track):
            audit["s1_tv_identity_violations"] += 1

    cur = e56.stream_ah_ou(duck, "ah")
    while True:
        batch = cur.fetchmany(200_000)
        if not batch:
            break
        for sid, t, book, _order, line, hw, aw in batch:
            if str(sid) != cur_sid:
                if cur_sid is not None:
                    flush_s1(cur_sid)
                cur_sid = str(sid)
                events = []
            events.append((int(t), str(book), float(line), float(hw), float(aw)))
    if cur_sid is not None:
        flush_s1(cur_sid)
    sayln(f"[faces] s1'(as-of t_stop, keep-push) {audit['s1_rows']} 行（{time.time() - t0:.0f}s）")

    # ---- s2'（hhad 面）：桥行逐场 as-of t_stop
    from goalx_backend.data import jc_hhad_features as jcf  # noqa: E402

    ticks_by_mid = jcf.load_hhad_ticks(duck)
    duck.close()
    audit |= {
        "s2_rows": 0, "s2_push_outcome": 0, "s2_no_events": 0, "s2_lt2_ticks_at_stop": 0,
    }
    s2_rows: list[dict[str, Any]] = []
    for br in bridge:
        raw = ticks_by_mid.get(br.jc_match_id)
        if not raw:
            audit["s2_no_events"] += 1
            continue
        fx = fx_dict(br.sid)
        hhad_ticks = [
            (tk.t_ms, tk.order, tk.odds_h, tk.odds_d, tk.odds_a, tk.goal_line)
            for tk in raw
        ]
        row = rc.hhad_face_row(
            fx, hhad_ticks, jc_match_id=br.jc_match_id, tier=br.tier,
            as_of_ms=t_stop_by_sid[br.sid],
        )
        if row is None:
            audit["s2_lt2_ticks_at_stop"] += 1
            continue
        s2_rows.append(row)
        audit["s2_rows"] += 1
        if row["outcome"] == 1:
            audit["s2_push_outcome"] += 1
    sayln(f"[faces] s2'(as-of t_stop) {audit['s2_rows']} 行（push 结局 {audit['s2_push_outcome']}）")

    # ---- 载体腿面：s1'∩s2'（tier1/2/4；走盘标签哨兵=不入训练）+ 静态列
    ecl = _load_ecl()
    ah_by_sid = {r["sid"]: r for r in s1_rows}
    legs: list[dict[str, Any]] = []
    leg_audit = {"legs": 0, "tier_out": 0, "ah_push_legs": 0, "jc_push_legs": 0}
    for s2 in s2_rows:
        s1 = ah_by_sid.get(s2["sid"])
        if s1 is None:
            continue  # s1 赛前可得性不足（t_stop 口径）——非比分依赖
        if str(s2["tier"]) not in TIERS:
            leg_audit["tier_out"] += 1
            continue
        if s2["outcome"] == 1:  # JC 整数线平格（C2 哨兵语义保留）
            outcome: int | None = None
            leg_audit["jc_push_legs"] += 1
        elif s1["outcome"] is None:  # AH 走盘恢复行：训练集=旧窗语义，预测面保留
            outcome = None
            leg_audit["ah_push_legs"] += 1
        else:
            outcome = 1 if s2["outcome"] == 0 else 0
        row = {
            "sid": s1["sid"], "jc_match_id": s2["jc_match_id"], "tier": s2["tier"],
            "league": s1["league"], "season": s1["season"],
            "kickoff_ms": s1["kickoff_ms"], "outcome": outcome,
            "q_side": s1["q_side"],
        }
        for f in (
            "l_slope_1", "l_slope_2", "l_slope_3", "l_tv_1", "l_tv_2", "l_tv_3",
            "l_turn_1", "l_turn_2", "l_turn_3", "dens_centroid", "dens_iqr",
        ):
            row[f"z1_{f}"] = s1[f]
        for f in ("line_migrations", "dw_h", "dw_a"):
            row[f"z2_{f}"] = s2[f]
        row["t_stop_ms"] = t_stop_by_sid[s1["sid"]]
        row["s1_feature_time_ms"] = s1["feature_time_ms"]
        row["s2_sp_time_ms"] = s2["sp_time_ms"]
        legs.append(row)
        leg_audit["legs"] += 1
    carrier = ecl.build_carrier_face(legs, s2_rows)
    # build_carrier_face 只落核心列+静态列——时钟/时点证明列按腿键并回
    leg_extras = {
        (str(l["sid"]), str(l["jc_match_id"])): l
        for l in legs
    }
    for c_row in carrier:
        leg = leg_extras[(str(c_row["sid"]), str(c_row["jc_match_id"]))]
        c_row["t_stop_ms"] = leg["t_stop_ms"]
        c_row["s1_feature_time_ms"] = leg["s1_feature_time_ms"]
        c_row["s2_sp_time_ms"] = leg["s2_sp_time_ms"]
    # 门 5 机器断言：一切特征消费 ≤ t_stop（构建层 as-of 截断的复核）
    bad_time = [
        r for r in carrier
        if max(int(r["s1_feature_time_ms"]), int(r["s2_sp_time_ms"])) > int(r["t_stop_ms"])
    ]
    if bad_time:
        raise RuntimeError(f"[STOP] 门 5 违例：{len(bad_time)} 行特征消费晚于 t_stop")
    # 门 1 机器断言（全量赛果替换不变性）：换任意比分只改标签不改键集
    s1_index = {r["sid"]: r for r in s1_rows}
    keys_actual = rc.candidate_keys(s1_rows, s2_rows, tiers=TIERS)
    for hg, ag in ((0, 0), (1, 0), (3, 3)):
        flipped = []
        for sid, r in s1_index.items():
            alt = dict(r)
            alt["outcome"] = e56.osq.settle_binary(hg - ag, float(r["close_line"]))
            flipped.append(alt)
        if rc.candidate_keys(flipped, s2_rows, tiers=TIERS) != keys_actual:
            raise RuntimeError(f"[STOP] 门 1 违例：比分替换 ({hg},{ag}) 下候选集改变")
    n_push_flip = sum(
        1 for r in s1_rows
        if e56.osq.settle_binary(0, float(r["close_line"])) is None
    )
    sayln(
        f"[faces] 门 1/门 5 机器断言过：候选键集比分替换不变（走盘翻转行 "
        f"{n_push_flip}）；特征消费 ≤t_stop 全行"
    )

    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    write_parquet(s1_rows, ARTIFACTS / "s1_ah_asof.parquet")
    write_parquet(s2_rows, ARTIFACTS / "s2_hhad_asof.parquet")
    write_parquet(carrier, ARTIFACTS / "carrier_asof.parquet")
    # F4：旧窗键集对 A 的真实关系落账（旧 docstring「旧窗键集⊆A」为假——
    # t_stop 截断旧键不入 A；键级 A−旧键集含同 sid 双 mid 边键）
    old_keys_set = {
        (str(r["sid"]), str(r["mid"])) for r in read_parquet(OLD_WINDOW)
    }
    doc = {
        "built_at": now_iso(),
        "stage": "faces",
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "clock_rule": (
            "t_stop=sale_stop_ms(kickoff)=min(开球−1h, 销售日 22:00 收市)；"
            "销售日=北京墙钟≥11:30 当日、否则前一日（凌晨场前夜日终）"
        ),
        "face_rule": (
            "s1'=AH 面源表重制（keep_push=True，as-of t_stop）；s2'=hhad 面"
            "（as-of t_stop，<2 合格变价剔）；腿面=tier1/2/4∩s1'∩s2'，走盘"
            "行（AH 或 JC）outcome=None 不入训练"
        ),
        "audit": audit | leg_audit,
        "digests": {
            "s1_ah_asof": digest_rows(s1_rows, ("sid", "q_side", "close_line", "outcome")),
            "s2_hhad_asof": digest_rows(
                s2_rows, ("sid", "jc_match_id", "o_h", "o_d", "o_a", "last_line", "sp_time_ms")
            ),
            "carrier_asof": digest_rows(
                carrier,
                ("sid", "jc_match_id", "outcome", "q_side", "jc_p_static", "t_stop_ms"),
            ),
        },
        "old_window_keys": len(old_keys_set),
        "old_keys_missing_from_face": len(old_keys_set - keys_actual),
        "elapsed_s": round(time.time() - t0, 1),
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    FACES_AUDIT.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(f"[faces] 审计落账 {FACES_AUDIT.name}（{time.time() - t0:.0f}s）")


# --------------------------------------------------------------- stage: pipeline


def stage_pipeline() -> None:
    """扩面管线 p̂（冻结网格锚/τ/z 块；特征=as-of 截断面）。"""
    if PIPELINE_AUDIT.exists():
        sayln(f"[pipeline] {PIPELINE_AUDIT.name} 已存在，幂等跳过")
        return
    e56 = _load_e56()
    run10 = _load_run10()
    carrier = read_parquet(ARTIFACTS / "carrier_asof.parquet")
    frozen_face = [
        r
        for r in read_parquet(FM33_ARTIFACTS / "s3_hhad_carrier.parquet")
        if str(r["tier"]) in TIERS
    ]
    frozen_start = min(int(r["kickoff_ms"]) for r in frozen_face)
    t0 = time.time()
    ext = run10.run_steps_extended(e56, _load_ecl(), carrier, frozen_start)
    rows = ext["rows"]
    p_hat = ext["probs"][2]
    out = [
        {
            "sid": str(r["sid"]), "jc_match_id": str(r["jc_match_id"]),
            "tier": str(r["tier"]), "season": str(r["season"]),
            "kickoff_ms": int(r["kickoff_ms"]), "t_stop_ms": int(r["t_stop_ms"]),
            "outcome": r["outcome"],
            "p_hat": None
            if (isinstance(p, float) and math.isnan(p))
            else float(p),
        }
        for r, p in zip(rows, p_hat, strict=True)
    ]
    write_parquet(out, ARTIFACTS / "p_hat_asof.parquet")
    doc = {
        "built_at": now_iso(),
        "stage": "pipeline",
        "script_sha256_16": sha16(Path(__file__).read_text()),
        "pipeline": (
            "run_steps_extended 逐字复用（冻结 28 日网格/τ=0.05/z1+z2(jc_p_static)"
            "/非平行训练流；网格锚=冻结面起点）——唯一差异=输入特征面为 as-of "
            "t_stop 截断面（身份门不适用：特征语义即修复对象）"
        ),
        "rows": len(out),
        "with_p_hat": sum(1 for r in out if r["p_hat"] is not None),
        "warmup_no_pred": sum(1 for r in out if r["p_hat"] is None),
        "digest": digest_rows(
            out, ("sid", "jc_match_id", "p_hat", "t_stop_ms")
        ),
        "elapsed_s": round(time.time() - t0, 1),
    }
    PIPELINE_AUDIT.write_text(
        json.dumps(doc, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )
    sayln(
        f"[pipeline] p̂ {doc['with_p_hat']}/{doc['rows']} 行 digest={doc['digest']}"
        f"（{time.time() - t0:.0f}s）"
    )


# --------------------------------------------------------------- stage: replay


def _load_sale_evidence() -> dict[tuple[str, str], list[tuple[int, str]]]:
    """实际销售状态证据（产品库只读）：(jc mid, market_code) → [(observed_ms, state)]。

    F1 修复=市场维：只收 market_code IS NOT NULL 的玩法级行（比赛级 NULL
    行不作特定玩法证据）；hhad 主腿/had 配腿经 ``rc.market_purchasability_at``
    各取本玩法观测——crs/ttg 等其它玩法状态不再串入 mid 单键。
    """
    if not MAIN_DB.exists():
        return {}
    conn = sqlite3.connect(f"file:{MAIN_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            """
            SELECT mc.source_match_id AS mid, ss.market_code,
                   ss.observed_at, ss.sale_state
            FROM sale_statuses ss
            JOIN match_codes mc ON mc.fixture_id = ss.fixture_id
            WHERE mc.kind = 'jingcai' AND mc.source_match_id IS NOT NULL
              AND ss.market_code IS NOT NULL
            """
        ).fetchall()
    except sqlite3.OperationalError:
        return {}
    finally:
        conn.close()
    out: dict[tuple[str, str], list[tuple[int, str]]] = {}
    for r in rows:
        ts = datetime.fromisoformat(str(r["observed_at"]))
        out.setdefault((str(r["mid"]), str(r["market_code"])), []).append(
            (int(ts.timestamp() * 1000), str(r["sale_state"]))
        )
    return out


def _cluster_bootstrap(
    weeks: np.ndarray, stakes: np.ndarray, profits: np.ndarray, seed: int
) -> dict[str, float]:
    """周簇重采样 ROI percentile 95% CI（票 10 C7 同款实现）。"""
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
    """注级重采样 CI（伴随双报；票 10 C7 同款）。"""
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
    """期级税（票 10 C6 同款：同人同期同游戏合并、>1 万全额 20%）。"""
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
    }


def _settle_main(goals_h: int, goals_a: int, line: float, cell: str) -> bool:
    if not float(line).is_integer():
        raise AssertionError(f"非整数线拒结算：{line}")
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


def _ticket_reading(
    tickets: list[dict[str, Any]], label: str
) -> dict[str, Any]:
    """一面票集的读数（税后周簇+注级；零票=结构读数）。"""
    if not tickets:
        return {
            "face": label,
            "tickets": 0,
            "note": "零入选=合法结构读数（prereg §4 语义；不降门硬凑）",
        }
    stakes = np.array([t["stake"] for t in tickets])
    payouts = np.array([t["payout"] for t in tickets])
    taxed, tax_acct = _apply_tax(tickets, payouts)
    profits = taxed - stakes
    weeks = np.array([t["week"] for t in tickets])
    return {
        "face": label,
        "tickets": len(tickets),
        "hits": int(sum(1 for t in tickets if t["payout"] > 0)),
        "roi_point": float(profits.sum() / stakes.sum()),
        "week_cluster_ci": _cluster_bootstrap(weeks, stakes, profits, BOOT_SEED),
        "bet_ci": _bet_bootstrap(stakes, profits, BOOT_SEED),
        "tax": tax_acct,
    }


def stage_replay() -> None:
    """双分母回放：A=完整候选面 / B=旧过滤面（同管线同模型）；可购性双报。"""
    if READINGS_JSON.exists():
        raise SystemExit(f"一读不回头：{READINGS_JSON} 已存在，拒跑")
    e56 = _load_e56()
    run10 = _load_run10()
    carrier = {
        (str(r["sid"]), str(r["jc_match_id"])): r
        for r in read_parquet(ARTIFACTS / "carrier_asof.parquet")
    }
    s2_by_mid = {str(r["jc_match_id"]): r for r in read_parquet(ARTIFACTS / "s2_hhad_asof.parquet")}
    p_hat_face = read_parquet(ARTIFACTS / "p_hat_asof.parquet")
    old_keys = {(str(r["sid"]), str(r["mid"])) for r in read_parquet(OLD_WINDOW)}
    duck = duckdb.connect(str(CORPUS_DUCK), read_only=True)
    try:
        fixtures = e56.load_fixtures(duck)
        had = run10._load_had_candidates(duck)
        kickoffs = run10.jcf.load_kickoffs(duck)
    finally:
        duck.close()
    mid_side = run10._bridge_mid_side()
    evidence = _load_sale_evidence()
    # 消费前身份复核（票 10 correctness F3 同款）：面/管线工件 digest 对
    # 各 audit 钉值——工件被改写即拒跑
    faces_doc0 = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    pipe_doc0 = json.loads(PIPELINE_AUDIT.read_text(encoding="utf-8"))
    s1_rows0 = read_parquet(ARTIFACTS / "s1_ah_asof.parquet")
    s2_rows0 = read_parquet(ARTIFACTS / "s2_hhad_asof.parquet")
    carrier_rows0 = read_parquet(ARTIFACTS / "carrier_asof.parquet")
    obs_digests = {
        "s1_ah_asof": digest_rows(
            s1_rows0, ("sid", "q_side", "close_line", "outcome")
        ),
        "s2_hhad_asof": digest_rows(
            s2_rows0,
            ("sid", "jc_match_id", "o_h", "o_d", "o_a", "last_line", "sp_time_ms"),
        ),
        "carrier_asof": digest_rows(
            carrier_rows0,
            ("sid", "jc_match_id", "outcome", "q_side", "jc_p_static", "t_stop_ms"),
        ),
        "p_hat_asof": digest_rows(
            p_hat_face, ("sid", "jc_match_id", "p_hat", "t_stop_ms")
        ),
    }
    for key, obs in obs_digests.items():
        pinned = (
            pipe_doc0["digest"] if key == "p_hat_asof" else faces_doc0["digests"][key]
        )
        if obs != pinned:
            raise SystemExit(
                f"[STOP] 工件 digest 漂移：{key} {obs} != 钉值 {pinned}"
            )
    sayln("[replay] 工件身份复核：s1'/s2'/carrier/p̂ digest 对 audit 钉值 ✓")

    # 配腿池：同北京开球日 + 构造停售锚（票 10 C5 行集规则保留：kickoffs 键域）
    stops: dict[str, int] = {}
    day_index: dict[str, list[str]] = {}
    for mid, sid in mid_side.items():
        ko = kickoffs.get(sid)
        if ko is None:
            continue
        stops[mid] = rc.sale_stop_ms(ko)
        day_index.setdefault(bj_day_key(ko), []).append(mid)

    audit: dict[str, int] = {
        "face_rows": len(p_hat_face), "no_pred_warmup": 0, "no_sp": 0,
        "no_pair": 0, "pair_missing_side": 0, "below_gate": 0,
        "main_missing_side": 0, "tickets": 0,
    }
    ev_dist: list[float] = []
    tickets: list[dict[str, Any]] = []
    for ph in p_hat_face:
        key = (str(ph["sid"]), str(ph["jc_match_id"]))
        if ph["p_hat"] is None:
            audit["no_pred_warmup"] += 1
            continue
        s2 = s2_by_mid.get(str(ph["jc_match_id"]))
        if s2 is None:
            audit["no_sp"] += 1
            continue
        t_dec = int(ph["t_stop_ms"])
        q_d = float(s2["q_d"])
        p = np.array(
            [
                float(ph["p_hat"]) * (1.0 - q_d),
                q_d,
                (1.0 - float(ph["p_hat"])) * (1.0 - q_d),
            ]
        )
        o = np.array([float(s2["o_h"]), float(s2["o_d"]), float(s2["o_a"])])
        evs = p * o - 1.0
        ev_dist.extend(float(e) for e in evs)
        sel = int(np.argmax(evs))
        pair = rc.pair_leg(
            day_index, had, stops, bj_day_key(int(ph["kickoff_ms"])), t_dec,
            own_mid=str(ph["jc_match_id"]),
        )
        if pair is None:
            audit["no_pair"] += 1
            continue
        pair_mid, pair_cell, pair_odds, pair_q = pair
        pair_tick = rc.sp_tick_at_or_before(had[pair_mid], t_dec)
        pair_fx = fixtures.get(mid_side.get(pair_mid, ""))
        if pair_fx is None:
            audit["pair_missing_side"] += 1
            continue
        ev_ticket = float(p[sel]) * pair_q * float(o[sel]) * pair_odds - 1.0
        if ev_ticket < EV_GATE:
            audit["below_gate"] += 1
            continue
        fx = fixtures.get(str(ph["sid"]))
        if fx is None:
            audit["main_missing_side"] += 1
            continue
        main_hit = _settle_main(
            fx.home_goals, fx.away_goals, float(s2["last_line"]), _HAD_CELLS[sel]
        )
        pair_hit = _settle_had(pair_fx.home_goals, pair_fx.away_goals, pair_cell)
        payout = (
            STAKE * float(o[sel]) * pair_odds if (main_hit and pair_hit) else 0.0
        )
        purch_main = rc.market_purchasability_at(
            evidence, str(ph["jc_match_id"]), "hhad", t_dec
        )
        purch_pair = rc.market_purchasability_at(evidence, pair_mid, "had", t_dec)
        if "evidenced_stopped" in (purch_main, purch_pair):
            ticket_purch = "evidenced_stopped"
        elif "unidentified" in (purch_main, purch_pair):
            ticket_purch = "unidentified"
        else:
            ticket_purch = "evidenced_on_sale"
        tickets.append(
            {
                "sid": str(ph["sid"]), "mid": str(ph["jc_match_id"]),
                "in_old_face": key in old_keys,
                "sales_day": bj_day_key(t_dec),
                "week": run10.match_week_key(bj_day_key(int(ph["kickoff_ms"]))),
                "cell": _HAD_CELLS[sel], "o_main": float(o[sel]),
                "p_main": float(p[sel]), "ev_ticket": ev_ticket,
                "pair_mid": pair_mid, "pair_cell": pair_cell,
                "pair_odds": pair_odds, "pair_q": pair_q,
                "main_hit": bool(main_hit), "pair_hit": bool(pair_hit),
                "payout": payout, "profit": payout - STAKE, "stake": STAKE,
                "t_dec_ms": t_dec,
                "inputs_time_max_ms": max(
                    int(s2["sp_time_ms"]),
                    int(carrier[key]["s1_feature_time_ms"]),
                    pair_tick[0] if pair_tick else 0,
                ),
                "purchasability": ticket_purch,
                "purchasability_main": purch_main,
                "purchasability_pair": purch_pair,
            }
        )
        audit["tickets"] += 1
    if tickets:  # 零入选=合法结构读数（prereg §4）——空面拒写是防线不是崩点
        write_parquet(tickets, ARTIFACTS / "tickets.parquet")

    # 门 5 消费端防线：出票行逐行证明（修复管线应恒全过）
    clean_t, excluded_t = rc.partition_time_proven(tickets)
    if excluded_t:
        raise RuntimeError(
            f"[STOP] 门 5 违例：{len(excluded_t)} 票消费晚于 t_dec（修复管线不可有）"
        )

    # 双分母 × 可购性双报
    faces: dict[str, Any] = {}
    for denom, sel_rows in (
        ("A_full_candidate_face", clean_t),
        ("B_old_filtered_face", [t for t in clean_t if t["in_old_face"]]),
    ):
        main_f, companion_f, dropped_f = rc.split_by_purchasability(sel_rows)
        faces[denom] = {
            "candidate_tickets": len(sel_rows),
            "main_reading": _ticket_reading(main_f, f"{denom}·主读数（证据可购面）"),
            "companion_reading": _ticket_reading(
                companion_f, f"{denom}·伴随面（可购性未识别单列）"
            ),
            "evidenced_stopped_dropped": len(dropped_f),
        }
    faces["restored_subset_reading"] = _ticket_reading(
        [t for t in clean_t if not t["in_old_face"]],
        "恢复行走盘子集（A−B：kickoff 走盘剔除行）",
    )

    # 市场锚臂（链校准锚：p=q、max-q 格、同结算/SP' 机器）
    mk_stakes: list[float] = []
    mk_profits: list[float] = []
    mk_weeks: list[str] = []
    for ph in p_hat_face:
        s2 = s2_by_mid.get(str(ph["jc_match_id"]))
        fx = fixtures.get(str(ph["sid"]))
        if s2 is None or fx is None:
            continue
        q = np.array([float(s2["q_h"]), float(s2["q_d"]), float(s2["q_a"])])
        o = np.array([float(s2["o_h"]), float(s2["o_d"]), float(s2["o_a"])])
        msel = int(np.argmax(q))
        mhit = _settle_main(
            fx.home_goals, fx.away_goals, float(s2["last_line"]), _HAD_CELLS[msel]
        )
        mk_stakes.append(STAKE)
        mk_profits.append(STAKE * float(o[msel]) - STAKE if mhit else -STAKE)
        mk_weeks.append(run10.match_week_key(bj_day_key(int(ph["kickoff_ms"]))))
    market_anchor = (
        _cluster_bootstrap(
            np.array(mk_weeks), np.array(mk_stakes), np.array(mk_profits), BOOT_SEED
        )
        if mk_stakes
        else None
    )

    faces_doc = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    pipe_doc = json.loads(PIPELINE_AUDIT.read_text(encoding="utf-8"))
    readings = {
        "built_at": now_iso(),
        "stage": "replay",
        "ticket": "edge-correct/01-e69-candidate-clock-fix（五判据=回归门）",
        "clock_rule": faces_doc["clock_rule"],
        "seeds": {"bootstrap": BOOT_SEED, "B": BOOT_B},
        "sale_evidence": {
            "note": SALE_EVIDENCE_NOTE,
            "evidence_mids_total": len({mid for mid, _ in evidence}),
            # F3 修复：真交集口径（旧同名字段实计「有判别票数」——名实不符）
            "evidence_mids_in_window": len(
                {mid for mid, _ in evidence}
                & {str(r["jc_match_id"]) for r in p_hat_face}
            ),
            "tickets_with_identified_purchasability": sum(
                1 for t in tickets
                if t["purchasability_main"] != "unidentified"
                or t["purchasability_pair"] != "unidentified"
            ),
        },
        "digests": {
            "s1_ah_asof": faces_doc["digests"]["s1_ah_asof"],
            "s2_hhad_asof": faces_doc["digests"]["s2_hhad_asof"],
            "carrier_asof": faces_doc["digests"]["carrier_asof"],
            "p_hat_asof": pipe_doc["digest"],
        },
        "coverage": faces_doc["audit"] | {
            "p_hat_rows": pipe_doc["rows"],
            "old_window_keys": len(old_keys),
            "restored_in_A_not_B": sum(1 for t in clean_t if not t["in_old_face"]),
        },
        "structural_out": audit,
        "dual_denominators": faces,
        "market_anchor_week_cluster_ci": market_anchor,
        "ev_descriptive": {
            "n_cells_scored": len(ev_dist),
            "ev_gt0_cells": sum(1 for e in ev_dist if e > 0),
            "ev_max": max(ev_dist) if ev_dist else None,
            "ev_p50": float(np.median(ev_dist)) if ev_dist else None,
        },
        "old_reading_invalidated": {
            "note": (
                "旧读数（3,442 票税后周簇 ROI −7.13% CI [−15.32%,+1.11%]，"
                "reports/10-real-sp-replay.md）随本修复标失效：候选集结果依赖"
                "+决策时钟后视+特征视界=kickoff 三缺陷读数不可消费（总账 "
                "append-only 勘误）"
            ),
            "source": "docs/plans/edge-iterate-20261116/reports/10-readings.json",
        },
    }
    READINGS_JSON.write_text(
        json.dumps(readings, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    sayln(f"[replay] 读数一读落账 {READINGS_JSON}")
    for denom in ("A_full_candidate_face", "B_old_filtered_face"):
        block = faces[denom]
        sayln(
            f"[replay] {denom}: 候选 {block['candidate_tickets']} 票 | 主读数 "
            f"{block['main_reading'].get('tickets', 0)} 票 | 伴随面 "
            f"{block['companion_reading'].get('tickets', 0)} 票"
        )
    sayln(
        "[replay] 恢复行走盘子集："
        f"{faces['restored_subset_reading'].get('tickets', 0)} 票（中奖 "
        f"{faces['restored_subset_reading'].get('hits', 0)}）"
    )


# --------------------------------------------------------------- stage: report


def stage_report() -> None:
    """01-e69-fix.md（双分母读数报告）。"""
    faces_doc = json.loads(FACES_AUDIT.read_text(encoding="utf-8"))
    pipe_doc = json.loads(PIPELINE_AUDIT.read_text(encoding="utf-8"))
    readings = json.loads(READINGS_JSON.read_text(encoding="utf-8"))
    r = readings["dual_denominators"]

    def face_lines(block: dict[str, Any]) -> list[str]:
        out = [f"- 候选票数 {block['candidate_tickets']}（证据可购 {block['main_reading'].get('tickets', 0)} / 未识别 {block['companion_reading'].get('tickets', 0)} / evidenced_stopped 剔除 {block['evidenced_stopped_dropped']}）"]
        for kind in ("main_reading", "companion_reading"):
            rd = block[kind]
            if rd.get("tickets"):
                ci = rd["week_cluster_ci"]
                bet = rd["bet_ci"]
                out.append(
                    f"- {rd['face']}：{rd['tickets']} 票（中奖 {rd['hits']}）；"
                    f"税后周簇 ROI {ci['point']:.2%} CI [{ci['ci_lo']:.2%},"
                    f" {ci['ci_hi']:.2%}]（{ci['n_clusters']} 周簇）；注级 CI"
                    f" [{bet['ci_lo']:.2%}, {bet['ci_hi']:.2%}]"
                )
            else:
                out.append(f"- {rd['face']}：{rd.get('note', '零票')}")
        return out

    lines = [
        "# 01 E-69 候选集与决策时钟修复——双分母读数报告",
        "",
        "- 票：edge-correct 票 01（两项人裁 2026-11-18 已写回票档：固定截止"
        "时刻/JC 停售锚；可购性未识别=双报）",
        f"- 执行：{readings['built_at']}；机器账=01-faces-audit.json / "
        "01-pipeline-audit.json / 01-readings.json（种子固定可复算）",
        "- 修复件：`goalx_backend.evaluation.replay_clock`（五门单测 "
        "`apps/backend/tests/unit/test_replay_clock.py`，含修复前红对照）",
        "",
        "## 0 修复摘要（三层缺陷 → 五判据）",
        "",
        "- 候选集结果依赖：AH 面 keep-push 源表重制（走盘行恢复，标签哨兵"
        "不入训练）；门 1 机器断言=换任意比分候选键集不变。",
        "- 决策时钟后视：t_stop=min(开球−1h, 销售日 22:00 收市) 固定截止；"
        "SP/z2/q_d=≤t_stop 末笔合格变价；z1/q_side=≤t_stop 事件；配腿资格"
        "=构造窗+≤t_dec 数据（「此后无更新=停售」废止）。",
        "- 可购性：实际销售状态证据三分（窗与证据面零交集 ⇒ 全部未识别）。",
        "- 特征视界：特征按每行 t_stop 截断重算（AH 事件流贴开球 p95=0.00h，"
        "旧读数特征视界=kickoff），feature_time ≤ t_stop 全行断言。",
        "",
        "## 1 面与覆盖账",
        "",
        "```json",
        json.dumps(readings["coverage"], ensure_ascii=False, indent=2),
        "```",
        "",
        "## 2 双分母读数（同一固定时钟管线，只差候选面）",
        "",
        "### A 完整候选面（走盘行恢复）",
        "",
        *face_lines(r["A_full_candidate_face"]),
        "",
        "### B 旧过滤面（旧窗键集）",
        "",
        *face_lines(r["B_old_filtered_face"]),
        "",
        "### 恢复行走盘子集（A−B 分解）",
        "",
        *(
            [
                "- "
                + r["restored_subset_reading"]["face"]
                + "："
                + str(r["restored_subset_reading"]["tickets"])
                + " 票（中奖 "
                + str(r["restored_subset_reading"].get("hits", 0))
                + "）；税后周簇 ROI "
                + f"{r['restored_subset_reading']['roi_point']:.2%} CI ["
                + f"{r['restored_subset_reading']['week_cluster_ci']['ci_lo']:.2%},"
                + f" {r['restored_subset_reading']['week_cluster_ci']['ci_hi']:.2%}]"
            ]
            if r["restored_subset_reading"].get("tickets")
            else ["- " + str(r["restored_subset_reading"].get("note", "零票"))]
        ),
        "",
        "- 结构注记：恢复行=上游 kickoff 视界 AH 走盘行（最终分差恰落盘口）；"
        "其 EV 门存活票集中于让球方长赔格（giving side），赛果落盘 ⇒ 让球方"
        "格系统性输——旧读数被走盘剔除系统性美化（结果依赖方向=利好旧读数）。",
        "",
        "## 3 校准与结构",
        "",
        f"- 市场锚臂（p=q max-q 格同结算/SP' 机器）：{json.dumps(readings['market_anchor_week_cluster_ci'], ensure_ascii=False)}",
        f"- EV 描述：{json.dumps(readings['ev_descriptive'], ensure_ascii=False)}",
        f"- 结构出局：{json.dumps(readings['structural_out'], ensure_ascii=False)}",
        f"- 可购性证据：{json.dumps(readings['sale_evidence'], ensure_ascii=False)}",
        "",
        "## 4 旧读数失效（append-only）",
        "",
        f"- {readings['old_reading_invalidated']['note']}",
        "",
        "## 5 边界与移交",
        "",
        "- DC 对照臂不随车（周重估工件 cutoff 可晚于周首凌晨行 t_stop——对照"
        "臂自带时钟缺陷）；市场锚臂承担链校准。",
        "- 注入功效（整票口径）/主腿归因/ΔLL=票 02 范围。",
        "- 修复判据即回归门（板 spec 裁 1）：不为过线移动。",
    ]
    REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
    sayln(f"[report] → {REPORT_MD}")


# --------------------------------------------------------------- main


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--stage",
        choices=("faces", "pipeline", "replay", "report"),
        required=True,
    )
    args = parser.parse_args()
    sayln(f"=== 票 01 E-69 修复 · stage={args.stage} · {now_iso()} ===")
    sayln(f"[env] backend_src={BACKEND_SRC} research_db={RESEARCH_DB}")
    if args.stage == "faces":
        stage_faces()
    elif args.stage == "pipeline":
        stage_pipeline()
    elif args.stage == "replay":
        stage_replay()
    else:
        stage_report()


if __name__ == "__main__":
    main()
