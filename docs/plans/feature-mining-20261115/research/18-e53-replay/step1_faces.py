#!/usr/bin/env python3
"""票 18 · 步骤 1：面构建（AH/OU 轨道+四窗界锚+1x2 共识锚→读入面落盘）。

产物（worktree .scratch/fm18-out/，#35 轨迹持久化——读数可复算）：

- ``ahou_faces.jsonl``  逐场×逐窗读入行（结算二值面+A/B z+续漂面+护栏计数）
- ``ahou_tracks.jsonl`` 逐场逐市场跨跃事件表（t, delta_steps, support_n）+强度派生
- ``x2_faces.jsonl``    1x2 逐场×逐窗读入行（B 定义主面）
- ``assembly_audit.json`` 装配审计（恒等式内检计数+剔除留痕+覆盖粗账）

恒等式内检（#31，fail-loud）：Σπ≡1 / 净跨阶≡Δ中位线/0.25（锚径 vs 跨跃径
双路对账）/ 中位线在阶梯上 / ΣΔπ≡0——任何违例非零=退出码 2（读数不外泄）。

长跑纪律：预计 >10 分钟——nohup 脱离+PID 落盘（prereg §6）。
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e53_lib as L  # noqa: E402

OUT_DIR = Path(os.environ.get("FM18_OUT", HERE.parents[4] / ".scratch" / "fm18-out"))


def build_ahou(market: str, fixtures: dict, audit: dict, say) -> tuple[list, list]:
    """一市场全程：锚+变点流→轨道→面行。返回 (face_rows, track_rows)。"""
    con = L.connect_corpus(OUT_DIR / "duckdb_tmp")
    t0 = time.time()
    say(f"[{market}] 拉取四窗界锚 …")
    anchors = L.fetch_ahou_anchors(con, market)
    say(f"[{market}] 锚完成 {len(anchors)} 场（{time.time()-t0:.0f}s）——拉取变点流 …")
    cur = L.stream_ahou_changepoints(con, market)

    # 流式分场：变点按 (sid, t, book, source_order) 有序
    per_sid: dict[str, list[tuple[str, int, float]]] = defaultdict(list)
    n_cp = 0
    while True:
        batch = cur.fetchmany(500_000)
        if not batch:
            break
        for sid, book, tms, line, _so in batch:
            per_sid[str(sid)].append((str(book), int(tms), float(line)))
            n_cp += 1
    say(f"[{market}] 变点 {n_cp} 行 / {len(per_sid)} 场（{time.time()-t0:.0f}s）——轨道+面 …")
    con.close()

    face_rows: list[dict] = []
    track_rows: list[dict] = []
    audit_m = audit.setdefault(market, {})

    for sid, cps in per_sid.items():
        fx = fixtures.get(sid)
        if fx is None:
            audit_m["fixtures_missing"] = audit_m.get("fixtures_missing", 0) + 1
            continue
        kms = fx["kms"]
        boundaries = {name: kms + off for name, off in L.BOUNDARY_OFFSETS_MS}
        track = L.build_median_track(cps, kms)
        track_rows.append(
            {
                "sid": sid,
                "market": market,
                "crossings": [
                    [t, d, s] for t, d, s in track.crossings
                ],
                "n_supported": track.n_supported,
                "n_total": track.n_total,
                "reversals": track.reversals,
                "span_days": track.span_days,
            }
        )
        a = anchors.get(sid, {})
        # 各窗读入行
        for wname, b_start, b_end in L.WINDOWS:
            books_start = a.get(b_start, {})
            books_end = a.get(b_end, {})
            books_close = a.get("close", {})
            line_start, _p_start, nb_start, _ = L.consensus_line_and_prob(books_start)
            line_end, p_end, nb_end, nw_end = L.consensus_line_and_prob(books_end)
            line_close, _p_close, _nb_close, _ = L.consensus_line_and_prob(books_close)
            if line_start is None or line_end is None:
                audit_m.setdefault("anchor_missing_windows", 0)
                audit_m["anchor_missing_windows"] = (
                    audit_m.get("anchor_missing_windows", 0) + 1
                )
                continue
            # 恒等式：锚径净跨阶 vs 跨跃径和（双路对账，#31）
            net_anchor = (line_end - line_start) / L.LINE_STEP
            wsum = L.window_crossing_summary(track, boundaries[b_start], boundaries[b_end])
            if abs(net_anchor - wsum["net_steps_all"]) > 1e-6:
                audit_m["identity_net_steps_violations"] = (
                    audit_m.get("identity_net_steps_violations", 0) + 1
                )
                continue
            # 护栏（头注 §4）：净方向≠0 须 ≥K 书自家线净变同号
            same = 0
            if net_anchor > 1e-9 or net_anchor < -1e-9:
                for bk, ve in books_end.items():
                    vs = books_start.get(bk)
                    if vs is None or vs["line"] is None or ve["line"] is None:
                        continue
                    if (ve["line"] - vs["line"]) * net_anchor > 0:
                        same += 1
            supported = (abs(net_anchor) <= 1e-9) or (same >= L.GUARDRAIL_K)
            if not supported:
                audit_m["guardrail_filtered"] = audit_m.get("guardrail_filtered", 0) + 1
            # 续漂面（H-M2）：窗末→收盘净跨阶+护栏
            cont_raw = (
                (line_close - line_end) / L.LINE_STEP if line_close is not None else None
            )
            cont_supported = False
            if cont_raw is not None and abs(cont_raw) > 1e-9:
                cont_same = 0
                for bk, vc in books_close.items():
                    ve2 = books_end.get(bk)
                    if ve2 is None or ve2["line"] is None or vc["line"] is None:
                        continue
                    if (vc["line"] - ve2["line"]) * cont_raw > 0:
                        cont_same += 1
                cont_supported = cont_same >= L.GUARDRAIL_K
            # 结算二值面：窗末锚中位线=半线（头注 §1）；push（整数线命中）剔除留痕
            y = None
            if line_end is not None and L.is_half_line(line_end):
                if market == "ah":
                    y = L.ah_home_covered(fx["hg"], fx["ag"], line_end)
                else:
                    y = L.ou_over_hit(fx["hg"], fx["ag"], line_end)
                if y is None:
                    audit_m["push_settled_excluded"] = (
                        audit_m.get("push_settled_excluded", 0) + 1
                    )
            else:
                audit_m["non_half_line_excluded"] = (
                    audit_m.get("non_half_line_excluded", 0) + 1
                )
            if p_end is None:
                audit_m["no_valid_water_books"] = (
                    audit_m.get("no_valid_water_books", 0) + 1
                )
            face_rows.append(
                {
                    "sid": sid,
                    "league": fx["league"],
                    "season": fx["season"],
                    "kms": kms,
                    "market": market,
                    "window": wname,
                    # 结算二值面（半线窗末锚+有效水位书才非空）
                    "q": p_end if (y is not None and p_end is not None) else None,
                    "y": y,
                    "z_steps": net_anchor if supported else 0.0,
                    "z_dpi": (p_end - _p_start)
                    if (p_end is not None and _p_start is not None)
                    else None,
                    "net_steps_raw": net_anchor,
                    "supported": supported,
                    "guardrail_same": same,
                    "n_books_end": nb_end,
                    "n_books_start": nb_start,
                    "n_water_books_end": nw_end,
                    "line_end": line_end,
                    "line_start": line_start,
                    "cont_steps_raw": cont_raw,
                    "cont_supported": cont_supported,
                    "w_crossings": wsum["n_crossings"],
                    "w_supported": wsum["n_supported"],
                    "span_days": track.span_days,
                    "n_supported_total": track.n_supported,
                    "reversals": track.reversals,
                }
            )
    say(
        f"[{market}] 面行 {len(face_rows)}（恒等式违例 "
        f"{audit_m.get('identity_net_steps_violations', 0)}）"
        f"（{time.time()-t0:.0f}s）"
    )
    return face_rows, track_rows


def build_x2(fixtures: dict, audit: dict, say) -> list[dict]:
    """1x2 B 定义主面（top-8 中位共识；哨兵价读侧过滤=close_alignment 消费红线）。"""
    con = L.connect_corpus(OUT_DIR / "duckdb_tmp")
    resolved = L.resolve_top8(con)
    book_ids = sorted(resolved.values())
    say(f"[1x2] top-8 解析：{resolved}")
    t0 = time.time()
    anchors = L.fetch_1x2_anchors(con, book_ids)
    con.close()
    say(f"[1x2] 锚完成 {len(anchors)} 场（{time.time()-t0:.0f}s）——面构造 …")
    audit_x = audit.setdefault("1x2", {})
    face_rows: list[dict] = []

    def consensus(books: dict) -> tuple[tuple[float, float, float] | None, int]:
        # 哨兵价（≤1.0）/缺腿过滤（红线），逐向中位→简单归一
        valid = {
            b: t for b, t in books.items() if L.devig_simple3(*t) is not None
        }
        if len(valid) < L.MIN_CONSENSUS_BOOKS:
            return None, len(valid)
        hs = sorted(t[0] for t in valid.values())
        ds = sorted(t[1] for t in valid.values())
        as_ = sorted(t[2] for t in valid.values())
        n = len(valid)
        med = lambda arr: (  # noqa: E731
            arr[(n - 1) // 2] if n % 2 else 0.5 * (arr[n // 2 - 1] + arr[n // 2])
        )
        p = L.devig_simple3(med(hs), med(ds), med(as_))
        assert p is not None
        return p, n

    for sid, per in anchors.items():
        fx = fixtures.get(sid)
        if fx is None:
            audit_x["fixtures_missing"] = audit_x.get("fixtures_missing", 0) + 1
            continue
        cons = {name: consensus(per.get(name, {})) for name, _ in L.BOUNDARY_OFFSETS_MS}
        for wname, b_start, b_end in L.WINDOWS:
            p_start, nb_s = cons[b_start]
            p_end, nb_e = cons[b_end]
            p_close, _ = cons["close"]
            if p_start is None or p_end is None:
                audit_x["consensus_floor_unmet"] = (
                    audit_x.get("consensus_floor_unmet", 0) + 1
                )
                continue
            dpi = tuple(p_end[i] - p_start[i] for i in range(3))
            if abs(sum(dpi)) > 1e-9:
                audit_x["dpi_sum_violations"] = audit_x.get("dpi_sum_violations", 0) + 1
                continue
            cont = (
                (p_close[0] - p_end[0]) if p_close is not None else None
            )
            face_rows.append(
                {
                    "sid": sid,
                    "league": fx["league"],
                    "season": fx["season"],
                    "kms": fx["kms"],
                    "window": wname,
                    "q": list(p_end),
                    "z": list(dpi),
                    "y": L.outcome_1x2(fx["hg"], fx["ag"]),
                    "n_books_end": nb_e,
                    "n_books_start": nb_s,
                    "dpi_home": dpi[0],
                    "cont_dpi_home": cont,
                }
            )
    say(f"[1x2] 面行 {len(face_rows)}（ΣΔπ 违例 {audit_x.get('dpi_sum_violations', 0)}）")
    return face_rows


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "duckdb_tmp").mkdir(exist_ok=True)
    pid_file = OUT_DIR / "step1.pid"
    pid_file.write_text(str(os.getpid()))
    lines: list[str] = []
    say = lines.append
    t_start = time.time()
    say(f"=== 票 18 步骤 1 · 面构建 · {time.strftime('%F %T')} ===")

    con = L.connect_corpus(OUT_DIR / "duckdb_tmp")
    fixtures = L.fetch_fixtures(con)
    say(f"已赛 universe（kickoff < {L.ANALYSIS_DATE.isoformat()}）：{len(fixtures)} 场")
    con.close()

    audit: dict = {"universe_settled": len(fixtures)}
    all_rows: list[dict] = []
    all_tracks: list[dict] = []
    for market in ("ah", "ou"):
        faces, tracks = build_ahou(market, fixtures, audit, say)
        all_tracks.extend(tracks)
        all_rows.extend(faces)
        audit[f"{market}_face_rows"] = len(faces)
    # I5：落盘前 sid 定序——面行字节级确定（不依赖锚查询输出序/dict 迭代序）
    all_rows.sort(key=lambda r: (r["sid"], r["market"], r["window"]))
    all_tracks.sort(key=lambda r: (r["sid"], r["market"]))
    with (OUT_DIR / "ahou_tracks.jsonl").open("w", encoding="utf-8") as fh:
        for r in all_tracks:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    with (OUT_DIR / "ahou_faces.jsonl").open("w", encoding="utf-8") as fh:
        for r in all_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    x2_rows = build_x2(fixtures, audit, say)
    x2_rows.sort(key=lambda r: (r["sid"], r["window"]))
    with (OUT_DIR / "x2_faces.jsonl").open("w", encoding="utf-8") as fh:
        for r in x2_rows:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")

    # Σπ≡1 内检（面构造期逐行已由 devig 保证=1；此处对落盘行复扫）
    sum_pi_bad = 0
    for r in x2_rows:
        if abs(sum(r["q"]) - 1.0) > 1e-9:
            sum_pi_bad += 1
    audit["sum_pi_violations"] = sum_pi_bad
    audit["built_at"] = time.strftime("%F %T")

    failures = L.identity_checks(audit)
    audit["identity_failures"] = failures
    if failures:
        (OUT_DIR / "assembly_audit.json").write_text(
            json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        (OUT_DIR / "step1.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"恒等式内检失败：{failures}——停止上报（读数不外泄）", file=sys.stderr)
        return 2
    audit["identity_result"] = "全过（Σπ≡1 / 净跨阶≡Δ中位线/0.25 双路对账 / 阶梯 / ΣΔπ≡0）"
    (OUT_DIR / "assembly_audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    say(f"=== 步骤 1 完成（{time.time()-t_start:.0f}s）恒等式内检全过 ===")
    (OUT_DIR / "step1.log").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
