#!/usr/bin/env python3
# E-47 预注册冻结 · 附录 A2 抽样查询（书记件，非判读数）：从 357 重建全解期
# 按冻结规则确定性抽 16 期，落 A2 清单表。
#
# 357 面定义照 E-43/J3 全解期口径（run_j3.assemble：ttt14 prize_tiers 非空、
# sale>0、名单恰 14 场、14 场全解出且非取消；滚存链顶加规则同 E-39 L383-396）。
# 本脚本经 importlib 复用 run_j3.py 的 load_anchors/open_ro/assemble——零逻辑
# 漂移（run_j3 模块级仅常量与函数定义，E-39 模块已核无副作用）。
#
# 冻结抽样规则（prereg-e47 §2.2 / 附录 A2，2026-11-14 人裁全按推荐）：
#   - 分层轴：滚存/非滚存 × 前/后半时段（时序中位分半），2×2 层各 4 期；
#   - 滚存判定=按 E-39/J3 滚存链规则重算的该期 rollover_in>0（前一期号连续时
#     =前期 pool_after+一级溢流顶加；链断=0）——run_j3 assemble 产出的
#     p["rollover_in"]，与 E-39 支付复算同一机器；
#   - 时序=期号数值升序（assemble 即此序）；中位分半：前半=序位 i < n//2
#     （357//2=178 期），后半=其余（179 期）——奇数 n 的中位期归后半，约定写死；
#   - 层内排序=期号数值序；确定性等距抽样：每层取第 floor(k*n_s/4) 位
#     （k=0..3，0 基序位），禁随机种子；
#   - 层样本 <4 或抽出位数不唯一 → 抽样失败退出（不得改规则重抽）。
#
# 只读纪律：主库 htft6 回填长写事务在跑——sqlite 读取经 `sqlite3 data/goalx.db
# ".backup /tmp/e47-a2-snapshot.db"` 快照后 ro 打开（禁 cp）；bronze/duckdb 只读；
# 零写任何库。唯一写出=本目录旁 raw output 文本。
#
# 用法（从工作树根）：
#   sqlite3 data/goalx.db ".backup /tmp/e47-a2-snapshot.db"
#   uv run python .scratch/edge-deep-20261113/research/e47-a2-sampling.py \
#       /tmp/e47-a2-snapshot.db

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
J3_PATH = HERE.parents[2] / "docs" / "plans" / "edge-frontier-20261113" / \
    "research" / "02-pool-endgame" / "run_j3.py"
RAW_OUT = HERE / "e47-a2-sampling-raw-output.txt"

_spec = importlib.util.spec_from_file_location("run_j3", J3_PATH)
j3 = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(j3)


def main(db_path: str) -> int:
    lines: list[str] = []

    def say(s: str = "") -> None:
        print(s)
        lines.append(s)

    say("=== E-47 A2 抽样查询（冻结件）· %s ===" %
        dt.datetime.now().astimezone().isoformat(timespec="seconds"))
    say("快照：%s（sqlite3 .backup 产物，ro 读取）" % db_path)
    say("J3 模块：%s" % J3_PATH)

    jc, by_day_jc, by_day_mf = j3.load_anchors()
    con = j3.open_ro(db_path)
    sample, meta = j3.assemble(con, jc, by_day_jc, by_day_mf)
    # 16 期入选者的展示列：sales_deadline（快照直查）
    chosen_nos: set[str] = set()
    con.close()

    n = len(sample)
    say("\n[0) 357 面钉账] 重建全解期 n=%d（J3 冻结不变量=357）" % n)
    if n != 357:
        say("*** 面漂移：n=%d ≠ 357——抽样失败退出，不得改规则 ***" % n)
        RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return 2
    say("  剔除账：奖级缺销量 %d | 名单≠14 场 %d | 场未全解/取消 %d" %
        (meta["drop_tier"], meta["drop_list"], meta["drop_unres"]))

    # assemble 返回序=cast(period_no as integer) 升序=时序
    seq = sorted(sample, key=lambda p: int(p["no"]))
    for p in seq:
        p["roll"] = p["rollover_in"] > 0.0

    half = n // 2  # 178；奇数 n 的中位期（第 179 位，1 基）归后半
    n_roll = sum(1 for p in seq if p["roll"])
    say("\n[1) 分层轴] 滚存判定=链规则重算 rollover_in>0；中位分半：前半 i<%d" % half)
    say("  滚存 %d 期 / 非滚存 %d 期" % (n_roll, n - n_roll))

    strata: dict[tuple[str, str], list[dict]] = {}
    for i, p in enumerate(seq):
        strata.setdefault(("滚存" if p["roll"] else "非滚存",
                           "前半" if i < half else "后半"), []).append(p)

    picks: list[dict] = []
    say("\n[2) 层内确定性等距抽样]（0 基序位 floor(k*n_s/4)，k=0..3）")
    for key in (("滚存", "前半"), ("滚存", "后半"), ("非滚存", "前半"), ("非滚存", "后半")):
        members = strata.get(key, [])
        ns = len(members)
        idx = sorted({(k * ns) // 4 for k in range(4)})
        say("  层 %s×%s：n_s=%d，抽位 %s" % (key[0], key[1], ns, idx))
        if ns < 4 or len(idx) != 4:
            say("*** 层样本不足或位数不唯一——抽样失败退出 ***")
            RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return 2
        for i in idx:
            m = members[i]
            m["stratum"] = "%s×%s" % key
            picks.append(m)
            chosen_nos.add(m["no"])

    say("\n[3) 16 期清单]")
    say("  | # | 期号 | 层 | 截止销售(UTC) | 滚存转入(元) | 锚档 |")
    say("  | --- | --- | --- | --- | --- | --- |")
    con = j3.open_ro(db_path)
    dl = {}
    for r in con.execute("select period_no, sales_deadline from pool_periods "
                         "where market_code='ttt14'").fetchall():
        dl[r["period_no"]] = (r["sales_deadline"] or "")[:10]
    con.close()
    picks_sorted = sorted(picks, key=lambda p: int(p["no"]))
    for j, p in enumerate(picks_sorted, 1):
        say("  | %d | %s | %s | %s | %.0f | %s |" %
            (j, p["no"], p["stratum"], dl.get(p["no"], "?"), p["rollover_in"], p["anchor"]))
    by_stratum = {}
    for p in picks_sorted:
        by_stratum.setdefault(p["stratum"], []).append(p["no"])
    say("\n  层清单：" + json.dumps(by_stratum, ensure_ascii=False))
    say("\n抽样查询完成；期次冻结，跑数不得换样。")
    RAW_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")
    say("raw output 落盘：%s" % RAW_OUT)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else "/tmp/e47-a2-snapshot.db"))
