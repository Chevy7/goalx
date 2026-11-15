#!/usr/bin/env python3
"""票 30 · 步骤 ①：覆盖账（prereg §0/§4——判读前一次性、供给面非读数）。

产出 ``reports/30-e63-coverage.json`` + 装配面落盘 ``.scratch/fm30-out/``（
faces.jsonl/book_rows.jsonl/jc_rows.jsonl/audit.json——02 回放唯一输入，
一读不回头的面冻结件）：

- universe 对账（AH 51.2M 事件 / 1x2 44,386 场粗体锚的已赛面）；
- 恒等面（−0.5/+0.5 欧洲口径=srct ±0.5）场量与联赛/季分布；
- 混合腿（±0.25/±0.75）线场量（描述——平局半结算非严格恒等，只描述）；
- 供给门 200（§4）：五假设级 n 逐项（禁按 p 筛——p 在本步不存在）；
- 构造核验（F1/F5）：逐腿事件同向门 corr(π_AH 腿, π_1x2 腿)>0 fail-loud
  （客腿漏取补≈−0.91 必红）；srct 线符号约定自检 + JC goalLine 语义
  **独立源**实证（HHAD 开奖组合 vs 同结算事件，report-only 透镜）。
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import e63_lib as L  # noqa: E402

REPO = HERE.parents[4]
OUT_DIR = Path(os.environ.get("FM30_OUT", REPO / ".scratch" / "fm30-out"))
REPORTS = REPO / "docs" / "plans" / "feature-mining-20261115" / "reports"


def main() -> int:
    leg_rows, book_rows, jc_rows, audit = L.assemble(REPO / ".scratch" / "tmp")

    # —— 构造核验（fail-loud）——
    # F5：srct 侧=线符号约定自检（同源同式）；独立源对账=JC 侧（下方）。
    if audit["srct_identity_assert_failures"] > 0:
        raise SystemExit(
            "srct 线符号约定自检违例 "
            f"{audit['srct_identity_assert_failures']} 次——约定回归，停止上报"
        )
    # F1 回归门：逐腿事件同向（corr(π_AH 腿, π_1x2 腿)>0）——客腿漏取补时
    # 事件错配 corr≈−0.91 必红（correctness 批修随车钉）
    for leg, corr in (
        ("home", audit["corr_leg_home"]),
        ("away", audit["corr_leg_away"]),
    ):
        if corr is None or corr <= 0.0:
            raise SystemExit(
                f"逐腿事件同向门违例：{leg} 腿 corr(π_AH, π_1x2)={corr}"
                "——恒等面事件错配（F1 形态），停止上报"
            )

    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with (OUT_DIR / "leg_rows.jsonl").open("w", encoding="utf-8") as fh:
        for r in leg_rows:
            fh.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")
    with (OUT_DIR / "book_rows.jsonl").open("w", encoding="utf-8") as fh:
        for r in book_rows:
            fh.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")
    with (OUT_DIR / "jc_rows.jsonl").open("w", encoding="utf-8") as fh:
        for r in jc_rows:
            fh.write(json.dumps(r.__dict__, ensure_ascii=False) + "\n")
    (OUT_DIR / "audit.json").write_text(
        json.dumps(audit, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    # —— 恒等面分布 ——
    by_leg = {"home": [r for r in leg_rows if r.leg == "home"],
              "away": [r for r in leg_rows if r.leg == "away"]}
    league_dist = {
        leg: dict(sorted(Counter(r.league for r in rows).items()))
        for leg, rows in by_leg.items()
    }
    season_dist = {
        leg: dict(sorted(Counter(r.season for r in rows).items()))
        for leg, rows in by_leg.items()
    }
    book_supply = dict(sorted(Counter(r.book for r in book_rows).items()))

    # —— 假设级供给（判读 n；门槛 200 机械对照，与 p 无关） ——
    n_x1 = len(leg_rows)
    n_x2 = sum(1 for r in leg_rows if r.pi_ah_t24 is not None)
    n_x3 = len(book_rows)
    n_x4 = sum(1 for r in jc_rows if r.d_sharp is not None)
    n_x5 = len(by_leg["home"])
    supply = {
        "H-X1_市场腿行": n_x1,
        "H-X2_双锚固定面板行": n_x2,
        "H-X3_逐书行": n_x3,
        "H-X4_JC×世界对照行": n_x4,
        "H-X5_主腿仪器行": n_x5,
    }

    jc_settle = {
        "agree": audit["jc_settlement_agree"],
        "disagree": audit["jc_settlement_disagree"],
        "no_result_or_missing": audit["jc_settlement_no_result"],
        "agree_rate": (
            audit["jc_settlement_agree"]
            / max(audit["jc_settlement_agree"] + audit["jc_settlement_disagree"], 1)
        ),
        "note": "report-only 透镜（999 占位/改判差异不入门；goalLine 语义实证）",
    }

    cov = {
        "ticket": "feature-mining/30-e63-parity",
        "analysis_date": L.ANALYSIS_DATE.isoformat(),
        "universe": {
            "settled_all_seasons": audit["universe_settled_all"],
            "season_2627_excluded_monitor": audit["season_excluded_2627"],
            "face_settled": audit["face_settled"],
            "face_season_min": audit["face_season_min"],
            "face_season_max": audit["face_season_max"],
            "no_ah_stream": audit["no_ah_stream"],
            "no_1x2_stream": audit["no_x2_stream"],
            "no_1x2_consensus_lt5books": audit["no_x2_consensus"],
            "x2_consensus_ok": audit["x2_consensus_ok"],
            "x2_consensus_t24h_ok": audit["x2_consensus_t24_ok"],
        },
        "leg_event_alignment_gate_f1": {
            "corr_home": audit["corr_leg_home"],
            "corr_away": audit["corr_leg_away"],
            "note": "逐腿 corr(π_AH, π_1x2)>0 fail-loud——客腿漏取补（F1）时≈−0.91 必红",
        },
        "close_line_matches_any_book": dict(
            sorted(audit["close_line_matches"].items(), key=lambda kv: -kv[1])
        ),
        "identity_face": {
            "leg_rows_total": len(leg_rows),
            "home_leg_srctp05": len(by_leg["home"]),
            "away_leg_srctm05": len(by_leg["away"]),
            "league_distribution": league_dist,
            "season_distribution": season_dist,
            "ah_identity_book_rows": audit["ah_identity_book_rows"],
        },
        "book_face": {"rows_total": len(book_rows), "per_book": book_supply},
        "h_x2_fixed_panel_rows": audit["leg_rows_t24"],
        "jc_face": {
            "bridge_linked_total": audit["jc_linked_total"],
            "bronze_counts": audit["jc_bronze_counts"],
            "abs1_rows": audit["jc_abs1"],
            "world_joined": audit["jc_world_joined"],
            "fixture_missing": audit["jc_fixture_missing"],
            "settlement_check": jc_settle,
        },
        "supply_gate_200": {
            **supply,
            "floor": L.SUPPLY_FLOOR,
            "all_pass": all(v >= L.SUPPLY_FLOOR for v in supply.values()),
        },
        "construction_redline": {
            "srct_identity_assert_failures": audit["srct_identity_assert_failures"],
            "note": "AH−0.5 主胜⇔1x2 主胜 / AH+0.5 客胜⇔1x2 客胜 逐场对账零违例（fail-loud 已过）",
        },
    }
    REPORTS.mkdir(parents=True, exist_ok=True)
    (REPORTS / "30-e63-coverage.json").write_text(
        json.dumps(cov, ensure_ascii=False, indent=2), encoding="utf-8"
    )

    print("== E-63 覆盖账 ==")
    print(f"已赛 universe（全季）：{audit['universe_settled_all']}（2627 排除 {audit['season_excluded_2627']}）")
    print(f"读数面已赛（1718–2526）：{audit['face_settled']}")
    print(f"1x2 共识可得：{audit['x2_consensus_ok']}（<5 书缺席 {audit['no_x2_consensus']}）")
    print(f"恒等面腿行：{len(leg_rows)}（主腿 +0.5 {len(by_leg['home'])} / 客腿 −0.5 {len(by_leg['away'])}）")
    print("收盘线场量（任意 1 书）：")
    for k, v in sorted(audit["close_line_matches"].items(), key=lambda kv: -kv[1])[:10]:
        print(f"  srct {k}: {v}")
    print(f"逐书行：{len(book_rows)}；X2 固定面板行：{audit['leg_rows_t24']}")
    print(f"JC |L|=1 面：{audit['jc_abs1']}（世界对照 join {audit['jc_world_joined']}）")
    print(f"JC 结算实证：agree {jc_settle['agree']} / disagree {jc_settle['disagree']}"
          f"（rate {jc_settle['agree_rate']:.4f}）")
    print("假设级供给（门 200）：")
    for k, v in supply.items():
        print(f"  {k}: {v} {'PASS' if v >= L.SUPPLY_FLOOR else 'FAIL<200'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
