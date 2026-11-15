#!/usr/bin/env python3
"""票 28 · 步骤 1：面构建（三市场三锚+6h 特征+漂移目标→读入面落盘）。

产物：

- ``.scratch/fm28-out/28-e61-faces.jsonl.gz`` 逐场×逐市场读入面行（特征
  标量+目标向量+经济量向量+PIT 证据列；~8.6MB 超仓规 1MB 上限不入
  git——step1 确定性重建+step4 独立样本验证替代 #35 逐行追踪；
  FM28_FACES 可重定向）
- ``reports/28-e61-assembly-audit.json`` 装配审计（恒等式内检+PIT 断言+
  剔除留痕+覆盖粗账，tracked）
- ``.scratch/fm28-out/step1.log``      nohup 长跑日志

fail-loud（读数不外泄，退出码 2）：任何恒等式违例（1x2 逐书 ΣΔπ≡0 /
devig Σπ≡1）/ PIT 违例（特征输入 ts ≤ t_6h < kickoff / 收盘锚 ts ≤
kickoff / 模型 train_window_end < match_date）非零即停。

长跑纪律：1x2 面板事件九千万级——nohup 脱离+日志落盘（prereg §长跑先例）。
"""

from __future__ import annotations

import gzip
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e61_lib as L  # noqa: E402

REPO = HERE.parents[4]
OUT_DIR = Path(os.environ.get("FM28_OUT", REPO / ".scratch" / "fm28-out"))
REPORTS = HERE.parents[1] / "reports"


def say(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", flush=True)


EPS = 1e-9


def build_model_divergence(
    anchors_1x2: dict, model: dict[str, dict[str, float]], audit: dict
) -> dict[str, dict | None]:
    """特征③场级面：模型 HAD vs 1x2 市场开盘行去水三元组（头注 §10）。

    逐场单值（不依赖 1x2 面 6h 资格——ah/ou 行共享）；Σ(div)≡0 由两侧
    各自归一保证（内检计数）。
    """
    out: dict[str, dict | None] = {}
    for sid, per in anchors_1x2.items():
        mrow = per.get("open_row")
        mprob = model.get(sid)
        f3: dict | None = None
        if mrow is not None and mprob is not None:
            base = L.devig_simple3(mrow["h"], mrow["d"], mrow["a"])  # type: ignore[arg-type]
            if base is not None:
                if abs(sum(base) - 1.0) > EPS:
                    audit["identity_devig_sum"] = audit.get("identity_devig_sum", 0) + 1
                else:
                    div = tuple(
                        100.0 * (mprob[k] - base[j])
                        for j, k in enumerate(("h", "d", "a"))
                    )
                    sc = L.scalarize_maxleg(div)
                    f3 = None if sc is None else {"leg": sc[0], "v": round(sc[1], 6)}
        out[sid] = f3
    return out


def assemble_market(
    market: str,
    anchors: dict,
    kms_map: dict[str, int],
    model: dict[str, dict[str, float]],
    model_div: dict[str, dict | None],
    audit_m: dict,
) -> list[dict]:
    """一市场全程装配：三锚 → 特征标量/目标向量 → 面行。"""
    rows: list[dict] = []
    for sid, per in anchors.items():
        kms = kms_map.get(sid)
        if kms is None:
            audit_m["fixture_missing"] = audit_m.get("fixture_missing", 0) + 1
            continue
        t_open = int(per["t_open"])
        t_6h = t_open + L.HOUR6_MS
        books: dict[str, dict] = per["books"]
        audit_m["sid_total"] = audit_m.get("sid_total", 0) + 1
        if t_6h >= kms:
            # 6h 窗被收盘锚截断（E-06 泄入面）——整行不入面（覆盖账计数）
            audit_m["invalid_6h"] = audit_m.get("invalid_6h", 0) + 1
            continue

        t_max_feat = t_open  # 市场开盘行（特征③输入）时刻为下界
        # ---- 逐书锚 → 逐腿 π ------------------------------------------------
        legs: dict[str, dict[str, tuple[float, ...] | None]] = {}
        for book, anc in books.items():
            o = L.leg_probs(market, anc["open"]) if anc.get("open") else None
            s = L.leg_probs(market, anc["snap"]) if anc.get("snap") else None
            c = L.leg_probs(market, anc["close"]) if anc.get("close") else None
            legs[book] = {"o": o, "s": s, "c": c}

        # ---- 特征① 早段移动（own-open→6h，AH/OU 同线）-----------------------
        f1_dpi: list[list[float]] = []  # 每书逐腿 Δπ（pp）
        f1_n = 0
        for book, lp in legs.items():
            if lp["o"] is None or lp["s"] is None:
                continue
            if market != "1x2":
                ao, asnap = books[book]["open"], books[book]["snap"]
                if not L.same_line(ao, asnap):
                    audit_m["f1_line_unstable"] = audit_m.get("f1_line_unstable", 0) + 1
                    continue
            dpi = tuple(100.0 * (b - a) for a, b in zip(lp["o"], lp["s"], strict=True))
            if market == "1x2" and abs(sum(dpi)) > EPS:
                audit_m["identity_dpi_sum"] = audit_m.get("identity_dpi_sum", 0) + 1
                continue
            f1_dpi.append(dpi)
            f1_n += 1
            t_max_feat = max(
                t_max_feat, int(books[book]["open"]["t"]), int(books[book]["snap"]["t"])
            )
        if f1_dpi:
            nleg = len(f1_dpi[0])
            med = [
                L.median_plain([d[j] for d in f1_dpi]) for j in range(nleg)  # type: ignore[index]
            ]
            if market == "1x2":
                f1 = L.scalarize_maxleg(med)
                f1 = None if f1 is None else {"leg": f1[0], "v": round(f1[1], 6)}
            else:
                f1 = None if abs(med[0]) < L.EPS else {"leg": 0, "v": round(med[0], 6)}
        else:
            f1 = None
            audit_m["f1_missing"] = audit_m.get("f1_missing", 0) + 1

        # ---- 特征② 6h 时点书间分歧（E-52 LOO；AH/OU 中位线同线面板）---------
        snap_panel: dict[str, tuple[float, ...]] = {}
        for book, lp in legs.items():
            if lp["s"] is not None:
                snap_panel[book] = lp["s"]
        f2_med_line = None
        if market != "1x2" and snap_panel:
            lines = sorted(
                float(books[b]["snap"]["line"])  # type: ignore[index]
                for b in snap_panel
                if books[b]["snap"].get("line") is not None
            )
            f2_med_line = L.median_lower(lines)
            snap_panel = {
                b: lp
                for b, lp in snap_panel.items()
                if books[b]["snap"].get("line") is not None
                and abs(float(books[b]["snap"]["line"]) - f2_med_line) < EPS
            }
        disp = L.loo_dispersion(snap_panel) if snap_panel else None
        if disp is None:
            f2 = None
            f2_n = 0
            audit_m["f2_missing"] = audit_m.get("f2_missing", 0) + 1
        else:
            f2, f2_n = round(disp[0], 6), disp[1]
        for b in snap_panel:
            t_max_feat = max(t_max_feat, int(books[b]["snap"]["t"]))

        # ---- 特征③ 模型-开盘分歧（场级单值，三市场共享；头注 §10）----------
        f3 = model_div.get(sid)
        if f3 is None:
            audit_m["f3_missing"] = audit_m.get("f3_missing", 0) + 1

        # ---- 目标漂移（open→close 同书同线同腿，top-8 中位）------------------
        tgt_dpi: list[tuple[float, ...]] = []
        tgt_n = 0
        t_close_max = 0
        for book, lp in legs.items():
            if lp["o"] is None or lp["c"] is None:
                continue
            if market != "1x2":
                ao, ac = books[book]["open"], books[book]["close"]
                if not L.same_line(ao, ac):
                    audit_m["tgt_line_unstable"] = audit_m.get("tgt_line_unstable", 0) + 1
                    continue
            dpi = tuple(100.0 * (b - a) for a, b in zip(lp["o"], lp["c"], strict=True))
            if market == "1x2" and abs(sum(dpi)) > EPS:
                audit_m["identity_dpi_sum"] = audit_m.get("identity_dpi_sum", 0) + 1
                continue
            tgt_dpi.append(dpi)
            tgt_n += 1
            t_close_max = max(t_close_max, int(books[book]["close"]["t"]))
        if tgt_dpi:
            nleg = len(tgt_dpi[0])
            tvec = [
                L.median_plain([d[j] for d in tgt_dpi]) for j in range(nleg)  # type: ignore[index]
            ]
            if market == "1x2":
                sc = L.scalarize_maxleg(tvec)
                tgt = (
                    None
                    if sc is None
                    else {"leg": sc[0], "sgn": 1 if sc[1] > 0 else -1,
                          "mag": round(abs(sc[1]), 6)}
                )
            else:
                tgt = (
                    None
                    if abs(tvec[0]) < L.EPS
                    else {"leg": 0, "sgn": 1 if tvec[0] > 0 else -1,
                          "mag": round(abs(tvec[0]), 6)}
                )
            tgt_vec = [round(v, 6) for v in tvec]
        else:
            tgt = None
            tgt_vec = None
            audit_m["tgt_missing"] = audit_m.get("tgt_missing", 0) + 1

        # ---- 经济量向量（6h→close 同书同线同腿，top-8 中位）------------------
        d6_dpi: list[tuple[float, ...]] = []
        for book, lp in legs.items():
            if lp["s"] is None or lp["c"] is None:
                continue
            if market != "1x2":
                asnap, ac = books[book]["snap"], books[book]["close"]
                if not L.same_line(asnap, ac):
                    audit_m["d6_line_unstable"] = audit_m.get("d6_line_unstable", 0) + 1
                    continue
            d6_dpi.append(
                tuple(100.0 * (b - a) for a, b in zip(lp["s"], lp["c"], strict=True))
            )
        if d6_dpi:
            nleg = len(d6_dpi[0])
            d6_vec = [
                round(L.median_plain([d[j] for d in d6_dpi]), 6)  # type: ignore[index]
                for j in range(nleg)
            ]
            d6_n = len(d6_dpi)
        else:
            d6_vec, d6_n = None, 0

        # ---- PIT 断言（fail-loud：特征只用 ≤6h 信息；收盘只做目标）---------
        if t_max_feat > t_6h or t_6h >= kms or t_close_max > kms:
            audit_m["pit_violations"] = audit_m.get("pit_violations", 0) + 1
            continue

        rows.append(
            {
                "sid": sid,
                "market": market,
                "kms": kms,
                "t_open": t_open,
                "t_6h": t_6h,
                "f1": f1,
                "f1_n": f1_n,
                "f2": f2,
                "f2_n": f2_n,
                "f2_med_line": f2_med_line,
                "f3": f3,
                "tgt": tgt,
                "tgt_n": tgt_n,
                "tgt_vec": tgt_vec,
                "d6_vec": d6_vec,
                "d6_n": d6_n,
                "t_max_feat": t_max_feat,
                "t_close_max": t_close_max,
                "model": model.get(sid) is not None,
            }
        )
    return rows


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    say("语料桥 + universe + 面板解析 …")
    con = L.connect_corpus(OUT_DIR / "duckdb_tmp")
    kms_map = L.fetch_fixture_kms(con)
    say(f"universe（kickoff 非空+早于分析日，结果盲）: {len(kms_map)} 场")
    panels = {"1x2": L.resolve_panel_1x2(con)}
    panels["ah"] = L.resolve_panel_ahou(con, "ah")
    panels["ou"] = L.resolve_panel_ahou(con, "ou")
    con.close()
    say(f"面板：1x2 具名 top-8；ah={panels['ah']}；ou={panels['ou']}")

    say("ma12 GBM 臂预测面装载（只读；PIT 断言内嵌）…")
    model = L.load_gbm_probs()
    say(f"模型行 {len(model)}")

    audit: dict = {"model_rows": len(model), "universe": len(kms_map)}
    all_rows: list[dict] = []
    anchors_cache: dict[str, dict] = {}
    for market in L.MARKETS:  # 1x2 先行（特征③场级面依赖其开盘行）
        con = L.connect_corpus(OUT_DIR / "duckdb_tmp")
        t0 = time.time()
        say(f"[{market}] 三锚拉取（开盘/6h 快照/收盘）…")
        anchors = L.fetch_market_anchors(con, market, panels[market])
        con.close()
        say(f"[{market}] 锚完成 {len(anchors)} 场（{time.time()-t0:.0f}s）")
        anchors_cache[market] = anchors
        if market == "1x2":
            model_div = build_model_divergence(
                anchors, model, audit.setdefault("1x2_div", {})
            )
            say(f"特征③场级面 {sum(v is not None for v in model_div.values())} 场可得")

    for market in L.MARKETS:
        t0 = time.time()
        rows = assemble_market(
            market,
            anchors_cache[market],
            kms_map,
            model,
            model_div,
            audit.setdefault(market, {}),
        )
        say(f"[{market}] 面行 {len(rows)}（{time.time()-t0:.0f}s）")
        all_rows.extend(rows)
    del anchors_cache

    audit["identity_fail"] = any(
        audit.get(m, {}).get(k, 0) > 0
        for m in (*L.MARKETS, "1x2_div")
        for k in ("identity_dpi_sum", "identity_devig_sum")
    )
    audit["pit_fail"] = any(
        audit.get(m, {}).get("pit_violations", 0) > 0 for m in L.MARKETS
    )

    faces_gz = L.FACES_GZ
    faces_gz.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(faces_gz, "wt") as fh:
        for r in all_rows:
            fh.write(json.dumps(r, separators=(",", ":")) + "\n")
    (REPORTS / "28-e61-assembly-audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=1, sort_keys=True) + "\n"
    )
    say(f"面行 {len(all_rows)} → {faces_gz}")

    if audit["identity_fail"] or audit["pit_fail"]:
        say(f"fail-loud：恒等式/PIT 违例——{ {m: {k: v for k, v in audit.get(m, {}).items() if k.startswith(('identity', 'pit'))} for m in L.MARKETS} }")
        return 2
    say("装配完成：恒等式/PIT 断言全过。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
