#!/usr/bin/env python3
# E-47 cost_ledger 对账补账：闸①全部成本行的确定性对账。
# 背景：采样中途进程被杀，其内存 spool 未及落账（实测 640 协议调用仅 559 行在账）；
# bring-up 作废调用 13 行也未入账。对账源=append-only JSONL/存档（逐调用全字段），
# 按 (model, surface, prompt_tokens, completion_tokens, amount_cny) 多重集合作差，
# 差集逐行补录（occurred_at=该调用 ts 转 UTC；note 同构 + 标识）。幂等：重跑无差集。
# 用法（从工作树根）：
#   uv run python .scratch/edge-deep-20261113/research/c-line/e47-reconcile-costs.py

from __future__ import annotations

import collections
import datetime as dt
import json
import sqlite3
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
MAIN = HERE / "e47-gate1-tickets-raw.jsonl"
ARCHIVE = HERE / "e47-gate1-aborted-attempts.jsonl"


def key(r) -> tuple:
    return (r["model"], r["surface"], r["prompt_tokens"], r["completion_tokens"],
            round(r["cost_cny"], 6))


def main() -> int:
    from goalx_backend.data.results import record_cost
    from goalx_backend.db import atomic
    from goalx_backend.llm import client as llm_client

    # 1) 应在账行（主协议 + bring-up 存档）
    wanted: list[dict] = []
    for path, tag in ((MAIN, "e47-gate1"), (ARCHIVE, "e47-gate1/bringup")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            if "cost_cny" in r:
                t = dt.datetime.fromisoformat(r["ts"]).astimezone(dt.UTC).replace(microsecond=0)
                wanted.append({**r, "_note_tag": tag, "_occurred_at": t.isoformat()})

    # 2) 已在账行（e47-gate1 前缀）
    ro = sqlite3.connect("file:data/goalx.db?mode=ro", uri=True)
    ro.row_factory = sqlite3.Row
    have = collections.Counter()
    for row in ro.execute(
            "select note, meta, amount_cny, units from cost_ledger"
            " where category='llm_call' and note like '%e47-gate1%'").fetchall():
        meta = json.loads(row["meta"]) if row["meta"] else {}
        have[(meta.get("model"), meta.get("surface"),
              int(meta.get("prompt_tokens") or 0), int(meta.get("completion_tokens") or 0),
              round(row["amount_cny"], 6))] += 1
    ro.close()

    # 3) 多重集合作差 → 差集行
    want_ctr = collections.Counter((r["model"], r["surface"], r["prompt_tokens"],
                                    r["completion_tokens"], round(r["cost_cny"], 6))
                                   for r in wanted)
    missing_keys = want_ctr - have
    missing = []
    for r in wanted:
        k = (r["model"], r["surface"], r["prompt_tokens"], r["completion_tokens"],
             round(r["cost_cny"], 6))
        if missing_keys[k] > 0:
            missing.append(r)
            missing_keys[k] -= 1
    total = sum(r["cost_cny"] for r in missing)
    print("对账：应在账 %d 行（¥%.4f）| 已在账 %d 行 | 缺 %d 行（¥%.4f）"
          % (len(wanted), sum(r["cost_cny"] for r in wanted), sum(have.values()),
             len(missing), total))
    if not missing:
        print("账实一致，无需补录。")
        return 0
    for r in missing[:5]:
        print("  缺例：%s %s ptok=%d ctok=%d ¥%.6f" %
              (r["model"], r["surface"], r["prompt_tokens"], r["completion_tokens"], r["cost_cny"]))

    for attempt in range(1, 121):
        try:
            rw = sqlite3.connect("data/goalx.db", timeout=120.0)
            rw.row_factory = sqlite3.Row
            with atomic(rw):
                for r in missing:
                    record_cost(
                        rw, llm_client.COST_CATEGORY,
                        units=float(r["prompt_tokens"] + r["completion_tokens"]),
                        amount_cny=r["cost_cny"],
                        note="%s/%s/%s/%s" % (r["model"], r["surface"], "scout", r["_note_tag"]),
                        meta={"model": r["model"], "surface": r["surface"], "purpose": "scout",
                              "prompt_tokens": r["prompt_tokens"],
                              "completion_tokens": r["completion_tokens"]},
                        occurred_at=r["_occurred_at"],
                    )
            rw.close()
            print("补录完成（attempt=%d）：%d 行 ¥%.4f" % (attempt, len(missing), total))
            return 0
        except sqlite3.OperationalError:
            print("写锁仍占用（attempt=%d/120），60s 后重试" % attempt, flush=True)
            time.sleep(60.0)
    print("120 次未得写锁——稍后重跑本脚本（幂等）")
    return 1


if __name__ == "__main__":
    sys.exit(main())
